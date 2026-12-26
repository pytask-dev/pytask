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


class PScheduler(Protocol):
    """Protocol for schedulers that dispatch ready tasks."""

    def get_ready(self, n: int = 1) -> list[str]:
        """Get up to ``n`` tasks which are ready."""

    def is_running(self, signature: str) -> bool:
        """Return whether a task has been dispatched and has no result yet."""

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
                batch.append(node)
                self._nodes_processing.add(node)

        # Callers consume the highest priority task from the end of the batch.
        batch.reverse()
        return batch

    def is_running(self, signature: str) -> bool:
        return signature in self._nodes_processing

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
        new_scheduler.done(*self._nodes_done)
        new_scheduler._nodes_processing = self._nodes_processing.copy()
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
