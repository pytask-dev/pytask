"""Contains scheduler protocols and implementations."""

from __future__ import annotations

from collections import OrderedDict
from collections import defaultdict
from collections import deque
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
from _pytask.typing import is_task_generator

if TYPE_CHECKING:
    from collections.abc import Iterator

    from _pytask.executors import Capacity


class LateDependencyError(ValueError):
    """An unfinished producer was discovered after dispatching its consumer."""


def _check_dispatched_tasks(dag: DAG, running: set[str], done: set[str]) -> None:
    """Every dispatched consumer must already have all its producers behind it."""
    for consumer in dag.nodes:
        if consumer not in running and consumer not in done:
            continue
        for producer in immediate_task_predecessors(consumer, dag):
            if producer in done:
                continue
            dependency = _connecting_dependency(dag, consumer, producer)
            status = "finished" if consumer in done else "been dispatched"
            msg = (
                f"Task {dag.nodes[consumer].name!r} has already {status}, but "
                f"its dependency {dependency!r} requires unfinished task "
                f"{dag.nodes[producer].name!r}."
            )
            raise LateDependencyError(msg)


def _connecting_dependency(dag: DAG, consumer: str, producer: str) -> str:
    """Identify the input on the consumer side, including wrapped Python nodes."""
    for key in dag.predecessors(consumer):
        if key == producer:
            return f"after={dag.nodes[producer].name}"
        node = dag.nodes[key]
        if isinstance(node, PTask):
            continue
        if producer in immediate_task_predecessors(key, dag):
            return node.name
    raise AssertionError


class PScheduler(Protocol):
    """Protocol for schedulers that dispatch ready tasks."""

    @overload
    def get_ready(self, n: int = 1) -> list[str]: ...

    @overload
    def get_ready(self, capacities: Mapping[str, Capacity], /) -> Iterator[str]: ...

    def is_active(self) -> bool:
        """Indicate whether there are still tasks left."""

    def done(self, *nodes: str) -> None:
        """Mark some tasks as done."""

    def rebuild(self, dag: DAG) -> PScheduler:
        """Rebuild the scheduler from an updated DAG while preserving state."""


_Group = tuple[str, int]  # Name and resolved limit on this executor.


@dataclass
class _RouteQueue:
    """Each ready task belongs to one priority bucket and one group queue."""

    ready: dict[int, OrderedDict[_Group | None, deque[str]]] = field(
        default_factory=lambda: defaultdict(OrderedDict)
    )
    active: _Group | None = None
    running: int = 0

    def push(self, priority: int, group: _Group | None, node: str) -> None:
        bucket = self.ready[priority]
        if group not in bucket:
            bucket[group] = deque()
        bucket[group].append(node)

    def priority(self) -> int | None:
        """Only consider the highest ready priority, even while draining."""
        if not self.ready:
            return None
        priority = max(self.ready)
        if self.running and self.active not in self.ready[priority]:
            return None
        if self.active is not None and self.running >= self.active[1]:
            return None
        return priority

    def next_group(self, priority: int) -> _Group | None:
        return self.active if self.running else next(iter(self.ready[priority]))

    def pop(self, priority: int) -> str:
        bucket = self.ready[priority]
        group = self.next_group(priority)
        node = bucket[group].popleft()
        if not bucket[group]:
            del bucket[group]
        if not bucket:
            del self.ready[priority]
        self.start(group)
        return node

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
        # Restore claims before queueing anything so a DAG rebuild never
        # queues completed or in-flight tasks.
        self.dag.remove_nodes_from(self._nodes_done)
        for node, degree in self.dag.in_degree():
            if node in self._nodes_processing:
                route, group = self._placement(node)
                self._routes[route].start(group)
            elif not degree:
                self._enqueue(node)

    def _placement(self, node: str) -> tuple[str, _Group | None]:
        attrs = getattr(self.dag.nodes[node], "attributes", {})
        return attrs.get("_executor", "default"), attrs.get("_exclusive_group")

    def _enqueue(self, node: str) -> None:
        route, group = self._placement(node)
        self._routes[route].push(self.priorities.get(node, 0), group, node)

    @classmethod
    def from_dag(
        cls, dag: DAG, *, previous: SimpleScheduler | None = None
    ) -> SimpleScheduler:
        """Instantiate from a DAG, retaining execution state during rebuilds."""
        cls.check_dag(dag)
        tasks = [node for node in dag.nodes.values() if isinstance(node, PTask)]
        task_dag = DAG()
        for task in tasks:
            task_dag.add_node(task.signature, task)
        for task in tasks:
            for producer in immediate_task_predecessors(task.signature, dag):
                task_dag.add_edge(producer, task.signature)

        return cls(
            dag=task_dag,
            priorities=_extract_priorities_from_tasks(tasks),
            _nodes_processing=previous._nodes_processing.copy() if previous else set(),
            _nodes_done=previous._nodes_done.copy() if previous else set(),
        )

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
        claimed = False
        while True:
            candidate = max(
                (
                    (priority, name)
                    for name, queue in self._routes.items()
                    if (remaining is None or remaining[name] != 0)
                    and (priority := queue.priority()) is not None
                ),
                key=lambda item: item[0],
                default=None,
            )
            if candidate is None:
                return
            priority, route = candidate
            queue = self._routes[route]
            generator = False
            if remaining is None:
                # A legacy batch cannot be invalidated once handed to the caller.
                group = queue.next_group(priority)
                task = self.dag.nodes[queue.ready[priority][group][0]]
                generator = isinstance(task, PTask) and is_task_generator(task)
                if generator and claimed:
                    return
            node = queue.pop(priority)
            self._nodes_processing.add(node)
            yield node
            if remaining is None:
                if generator:
                    return
                claimed = True
                continue

            # Inline completion, skipping and submission failures call done()
            # before resumption. Only outstanding work consumes a slot.
            if node in self._nodes_processing:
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
                and child not in self._nodes_processing
                and next(self.dag.predecessors(child), None) is None
            ):
                self._enqueue(child)

    def rebuild(self, dag: DAG) -> SimpleScheduler:
        """Rebuild the scheduler from an updated DAG while preserving state."""
        rebuilt = type(self).from_dag(dag, previous=self)
        _check_dispatched_tasks(dag, self._nodes_processing, self._nodes_done)
        return rebuilt


def _extract_priorities_from_tasks(tasks: list[PTask]) -> dict[str, int]:
    """Prefer generators within each explicit priority tier."""
    priorities = {}
    for task in tasks:
        first = has_mark(task, "try_first")
        last = has_mark(task, "try_last")
        tier = 1 if first else -1 if last else 0
        # Reserve the upper slot in every tier for discovery.
        priorities[task.signature] = 2 * tier + int(is_task_generator(task))
    return priorities
