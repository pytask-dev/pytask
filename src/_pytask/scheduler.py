"""Contains scheduler protocols and implementations."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from fractions import Fraction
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
from _pytask.resource_requests import get_task_resources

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


_Group = tuple[str, int]  # Name and resolved limit on this executor.


_Amount = int | Fraction
_Request = tuple[tuple[str, _Amount], ...]


def _exact(value: float) -> _Amount:
    return value if isinstance(value, int) else Fraction(str(value))


@dataclass
class ResourceTracker:
    """Account for a single route using exact quantities."""

    limits: dict[str, _Amount]
    used: dict[str, _Amount] = field(default_factory=dict)

    def fits(self, request: _Request) -> bool:
        return all(
            self.used.get(key, 0) + value <= self.limits[key] for key, value in request
        )

    def reserve(self, request: _Request) -> None:
        for key, value in request:
            self.used[key] = self.used.get(key, 0) + value

    def release(self, request: _Request) -> None:
        for key, value in request:
            self.used[key] -= value


@dataclass
class _RouteQueue:
    """Group equal requests within each priority and exclusive group."""

    tracker: ResourceTracker
    ready: dict[int, dict[_Group | None, dict[_Request, deque[str]]]] = field(
        default_factory=dict
    )
    active: _Group | None = None
    running: dict[str, _Request] = field(default_factory=dict)

    def push(
        self, priority: int, group: _Group | None, node: str, request: _Request
    ) -> None:
        bucket = self.ready.setdefault(priority, {}).setdefault(group, {})
        bucket.setdefault(request, deque()).append(node)

    def candidate(
        self, limit: int | None
    ) -> tuple[int, _Group | None, _Request] | None:
        """Check each distinct request once at the highest priority."""
        if not self.ready or (limit is not None and len(self.running) >= limit):
            return None
        if self.active is not None and len(self.running) >= self.active[1]:
            return None
        priority = max(self.ready)
        bucket = self.ready[priority]
        groups = (self.active,) if self.running else bucket.keys()
        for group in groups:
            for request in bucket.get(group, {}):
                if not request or self.tracker.fits(request):
                    return priority, group, request
        return None

    def pop(self, priority: int, group: _Group | None, request: _Request) -> str:
        bucket = self.ready[priority]
        requests = bucket[group]
        nodes = requests[request]
        node = nodes.popleft()
        if not nodes:
            del requests[request]
        if not requests:
            del bucket[group]
        if not bucket:
            del self.ready[priority]
        self.start(group, node, request)
        return node

    def start(self, group: _Group | None, node: str, request: _Request) -> None:
        self.active = group
        self.running[node] = request
        self.tracker.reserve(request)

    def finish(self, node: str) -> None:
        self.tracker.release(self.running.pop(node))
        if not self.running:
            self.active = None


@dataclass
class SimpleScheduler:
    """The default scheduler based on topological sorting."""

    dag: DAG
    priorities: dict[str, int] = field(default_factory=dict)
    _nodes_processing: set[str] = field(default_factory=set)
    _nodes_done: set[str] = field(default_factory=set)

    resource_limits: dict[str, dict[str, int | float]] = field(default_factory=dict)
    _routes: dict[str, _RouteQueue] = field(init=False, default_factory=dict)

    def _queue_request(self, route: str, node: str) -> tuple[_RouteQueue, _Request]:
        if route not in self._routes:
            limits = {
                k: _exact(v) for k, v in self.resource_limits.get(route, {}).items()
            }
            self._routes[route] = _RouteQueue(ResourceTracker(limits))
        queue = self._routes[route]
        if not queue.tracker.limits:
            return queue, ()
        task = self.dag.nodes[node]
        assert isinstance(task, PTask)
        values = get_task_resources(task)
        request = tuple(
            sorted(
                (k, _exact(v))
                for k, v in values.items()
                if v and k in queue.tracker.limits
            )
        )
        return queue, request

    def __post_init__(self) -> None:
        # Restore claims before queueing anything so a DAG rebuild never
        # queues completed or in-flight tasks.
        self.dag.remove_nodes_from(self._nodes_done)
        for node, degree in self.dag.in_degree():
            if node in self._nodes_processing:
                route, group = self._placement(node)
                queue, request = self._queue_request(route, node)
                queue.start(group, node, request)
            elif not degree:
                self._enqueue(node)

    def _placement(self, node: str) -> tuple[str, _Group | None]:
        attrs = getattr(self.dag.nodes[node], "attributes", {})
        return attrs.get("_executor", "default"), attrs.get("_exclusive_group")

    def _enqueue(self, node: str) -> None:
        route, group = self._placement(node)
        queue, request = self._queue_request(route, node)
        queue.push(self.priorities.get(node, 0), group, node, request)

    @classmethod
    def from_dag(
        cls,
        dag: DAG,
        *,
        previous: SimpleScheduler | None = None,
        resource_limits: dict[str, dict[str, int | float]] | None = None,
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
            resource_limits=previous.resource_limits
            if previous
            else resource_limits or {},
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

    def is_running(self, signature: str) -> bool:
        return signature in self._nodes_processing

    def _iter_ready(self, capacities: Mapping[str, Capacity] | None) -> Iterator[str]:
        """Claim eligible work in priority order for one capacity snapshot."""
        while True:
            candidate = max(
                (
                    (choice, name)
                    for name, queue in self._routes.items()
                    if (
                        choice := queue.candidate(
                            None
                            if capacities is None
                            else capacities[name].limit.n_workers
                        )
                    )
                    is not None
                ),
                key=lambda item: item[0][0],
                default=None,
            )
            if candidate is None:
                return
            selected, route = candidate
            node = self._routes[route].pop(*selected)
            self._nodes_processing.add(node)
            yield node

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
                self._routes[route].finish(node)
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
        return type(self).from_dag(dag, previous=self)


def _extract_priorities_from_tasks(tasks: list[PTask]) -> dict[str, int]:
    """Assign one of three priorities from try_first and try_last markers."""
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
