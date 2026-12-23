"""Contains scheduler protocols and implementations."""

from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from itertools import islice
from typing import TYPE_CHECKING
from typing import Protocol
from typing import overload

from _pytask.dag_graph import DAG
from _pytask.dag_graph import NoCycleError
from _pytask.dag_graph import find_cycle
from _pytask.dag_utils import immediate_task_predecessors
from _pytask.mark_utils import has_mark
from _pytask.node_protocols import PTask

if TYPE_CHECKING:
    from collections.abc import Iterator

    from _pytask.executors import Capacity


class PScheduler(Protocol):
    """Protocol for schedulers that dispatch ready tasks."""

    @overload
    def get_ready(self, n: int = 1) -> list[str]: ...

    @overload
    def get_ready(self, capacities: Mapping[str, Capacity], /) -> Iterator[str]: ...

    def is_running(self, signature: str) -> bool:
        """Return whether a task has been dispatched and has no result yet."""

    def is_active(self) -> bool:
        """Indicate whether there are still tasks left."""

    def done(self, *nodes: str) -> None:
        """Mark some tasks as done."""

    def rebuild(self, dag: DAG) -> PScheduler:
        """Rebuild the scheduler from an updated DAG while preserving state."""


_Entry = tuple[int, str]
_Group = tuple[str, int]


@dataclass
class _RouteQueue:
    """Track one executor's ready work and current admission constraint."""

    ready: list[_Entry] = field(default_factory=list)
    groups: dict[str, list[_Entry]] = field(default_factory=dict)
    active: _Group | None = None
    running: int = 0

    def push(self, entry: _Entry, group: _Group | None) -> None:
        heapq.heappush(self.ready, entry)
        if group is not None:
            # Find equally prioritized members without scanning the entire queue.
            heapq.heappush(self.groups.setdefault(group[0], []), entry)

    def start(self, group: _Group | None) -> None:
        self.active = group
        self.running += 1

    def finish(self) -> None:
        self.running -= 1
        if not self.running:
            self.active = None


@dataclass
class SimpleScheduler:
    """The default scheduler based on topological sorting."""

    dag: DAG
    priorities: dict[str, int] = field(default_factory=dict)
    _nodes_processing: set[str] = field(default_factory=set)
    _nodes_done: set[str] = field(default_factory=set)

    _routes: dict[str, _RouteQueue] = field(
        init=False, default_factory=lambda: defaultdict(_RouteQueue)
    )

    def __post_init__(self) -> None:
        for node, degree in self.dag.in_degree():
            if not degree:
                self._enqueue(node)

    def _placement(self, node: str) -> tuple[str, _Group | None]:
        attrs = getattr(self.dag.nodes[node], "attributes", {})
        return attrs.get("_executor", "default"), attrs.get("_exclusive_group")

    def _enqueue(self, node: str) -> None:
        route, group = self._placement(node)
        self._routes[route].push((-self.priorities.get(node, 0), node), group)

    def _peek(self, heap: list[_Entry]) -> _Entry | None:
        # A claim invalidates both heap entries. Rebuilds can also enqueue
        # running or completed work. Discard these entries lazily.
        while heap:
            node = heap[0][1]
            if node in self.dag.nodes and node not in self._nodes_processing:
                return heap[0]
            heapq.heappop(heap)
        return None

    def _candidate(self, queue: _RouteQueue) -> _Entry | None:
        head = self._peek(queue.ready)
        if head is None or not queue.running:
            return head
        if queue.active is None:
            # Drain ordinary work once an exclusive task reaches the front.
            return head if self._placement(head[1])[1] is None else None
        name, limit = queue.active
        if queue.running >= limit:
            return None
        member = self._peek(queue.groups.get(name, []))
        # Prefer the active group on ties, but never backfill past a
        # higher-priority incompatible task.
        return member if member and member[0] == head[0] else None

    def _claim(self, node: str) -> None:
        route, group = self._placement(node)
        self._routes[route].start(group)
        self._nodes_processing.add(node)

    @classmethod
    def from_dag(cls, dag: DAG) -> SimpleScheduler:
        """Instantiate from a DAG."""
        cls.check_dag(dag)

        tasks = [node for node in dag.nodes.values() if isinstance(node, PTask)]
        priorities = _extract_priorities_from_tasks(tasks)

        task_dag = DAG()
        for task in tasks:
            task_dag.add_node(task.signature, task)
        for task in tasks:
            for producer in immediate_task_predecessors(task.signature, dag):
                task_dag.add_edge(producer, task.signature)

        return cls(dag=task_dag, priorities=priorities)

    @staticmethod
    def check_dag(dag: DAG) -> None:
        try:
            find_cycle(dag)
        except NoCycleError:
            pass
        else:
            msg = "The DAG contains cycles."
            raise ValueError(msg)

    @overload
    def get_ready(self, n: int = 1) -> list[str]: ...

    @overload
    def get_ready(self, capacities: Mapping[str, Capacity], /) -> Iterator[str]: ...

    def get_ready(
        self, n: int | Mapping[str, Capacity] = 1
    ) -> list[str] | Iterator[str]:
        """Start a scheduling pass, or return a legacy count-based batch."""
        if isinstance(n, Mapping):
            return self._iter_ready(n)
        if not isinstance(n, int) or n < 1:
            msg = "'n' must be an integer greater or equal than 1."
            raise ValueError(msg)

        # Legacy consumers pop the highest priority task from the end.
        batch = list(islice(self._iter_ready(None), n))
        batch.reverse()
        return batch

    def is_running(self, signature: str) -> bool:
        return signature in self._nodes_processing

    def _iter_ready(self, capacities: Mapping[str, Capacity] | None) -> Iterator[str]:
        """Claim eligible work in priority order for one capacity snapshot."""
        remaining = (
            None
            if capacities is None
            else {
                name: capacity.available.n_workers
                for name, capacity in capacities.items()
            }
        )
        while True:
            candidate = min(
                (
                    (entry, name)
                    for name, queue in self._routes.items()
                    if (remaining is None or remaining[name] != 0)
                    and (entry := self._candidate(queue)) is not None
                ),
                default=None,
            )
            if candidate is None:
                return
            (_, node), route = candidate
            self._claim(node)
            yield node

            # Inline completion, skipping and submission failures call done()
            # before resumption. Only outstanding work consumes a slot.
            if remaining is not None and node in self._nodes_processing:
                count = remaining[route]
                if count is not None:
                    remaining[route] = count - 1

    def is_active(self) -> bool:
        """Indicate whether there are still tasks left."""
        return bool(self.dag.nodes)

    def done(self, *nodes: str) -> None:
        """Mark some tasks as done."""
        affected = {
            child
            for node in nodes
            if node in self.dag.nodes
            for child in self.dag.successors(node)
        }
        for node in nodes:
            if node in self._nodes_processing:
                route, _ = self._placement(node)
                self._routes[route].finish()
                self._nodes_processing.remove(node)
        self.dag.remove_nodes_from(nodes)
        self._nodes_done.update(nodes)
        for child in affected:
            if (
                child in self.dag.nodes
                and next(self.dag.predecessors(child), None) is None
            ):
                self._enqueue(child)

    def rebuild(self, dag: DAG) -> SimpleScheduler:
        """Rebuild the scheduler from an updated DAG while preserving state."""
        new_scheduler = type(self).from_dag(dag)
        new_scheduler.done(*self._nodes_done)
        for node in self._nodes_processing:
            new_scheduler._claim(node)
        return new_scheduler


def _extract_priorities_from_tasks(tasks: list[PTask]) -> dict[str, int]:
    """Extract priorities from tasks.

    Priorities are set via the [`pytask.mark.try_first`][] and
    [`pytask.mark.try_last`][] markers. We recode these markers to numeric values to
    sort all available by priorities. ``try_first`` is assigned the highest value such
    that it has the rightmost position in the list. Then, we can simply call `list.pop`
    on the list which is far more efficient than ``list.pop(0)``.

    """
    priorities = {
        task.signature: {
            "try_first": has_mark(task, "try_first"),
            "try_last": has_mark(task, "try_last"),
        }
        for task in tasks
    }

    numeric_mapping = {(True, False): 1, (False, False): 0, (False, True): -1}
    return {
        name: numeric_mapping[(p["try_first"], p["try_last"])]
        for name, p in priorities.items()
    }
