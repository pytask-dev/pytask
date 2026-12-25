"""Contains scheduler protocols and implementations."""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from dataclasses import field
from typing import Protocol

from _pytask.dag_graph import DAG
from _pytask.dag_graph import NoCycleError
from _pytask.dag_graph import find_cycle
from _pytask.dag_utils import immediate_task_predecessors
from _pytask.mark_utils import has_mark
from _pytask.node_protocols import PTask
from _pytask.typing import is_task_generator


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

    def get_ready(self, n: int = 1) -> list[str]:
        """Get up to ``n`` tasks which are ready."""

    def is_active(self) -> bool:
        """Indicate whether there are still tasks left."""

    def done(self, *nodes: str) -> None:
        """Mark some tasks as done."""

    def rebuild(self, dag: DAG) -> PScheduler:
        """Rebuild the scheduler from an updated DAG while preserving state."""


@dataclass
class SimpleScheduler:
    """The default scheduler based on topological sorting."""

    dag: DAG
    priorities: dict[str, int] = field(default_factory=dict)
    _nodes_processing: set[str] = field(default_factory=set)
    _nodes_done: set[str] = field(default_factory=set)

    _ready: list[tuple[int, str]] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        for node, degree in self.dag.in_degree():
            if not degree:
                self._enqueue(node)

    def _enqueue(self, node: str) -> None:
        heapq.heappush(self._ready, (-self.priorities.get(node, 0), node))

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

    def get_ready(self, n: int = 1) -> list[str]:
        """Get up to ``n`` tasks which are ready."""
        if not isinstance(n, int) or n < 1:
            msg = "'n' must be an integer greater or equal than 1."
            raise ValueError(msg)

        batch = []
        while self._ready and len(batch) < n:
            _, node = heapq.heappop(self._ready)
            # Rebuilding can queue tasks already dispatched or completed.
            if node in self.dag.nodes and node not in self._nodes_processing:
                # A generator can change the readiness of the rest of the batch.
                task = self.dag.nodes[node]
                generator = isinstance(task, PTask) and is_task_generator(task)
                if generator and batch:
                    self._enqueue(node)
                    break
                batch.append(node)
                self._nodes_processing.add(node)
                if generator:
                    break

        # Callers consume the highest priority task from the end of the batch.
        batch.reverse()
        return batch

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
        self._nodes_processing.difference_update(nodes)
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
        _check_dispatched_tasks(dag, self._nodes_processing, self._nodes_done)
        new_scheduler.done(*self._nodes_done)
        new_scheduler._nodes_processing = self._nodes_processing.copy()
        return new_scheduler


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
