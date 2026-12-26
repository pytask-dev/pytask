"""Experimental interface between the build scheduler and execution backends."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Protocol

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Future

    from _pytask.node_protocols import PTask
    from _pytask.session import Session
    from _pytask.task_result import TaskResult


@dataclass(frozen=True)
class Resources:
    """Worker slots. Only the total may be unknown."""

    n_workers: int | None


@dataclass(frozen=True)
class Capacity:
    """A consistent snapshot accounting for all accepted submissions."""

    total: Resources
    available: Resources

    def __post_init__(self) -> None:
        available = self.available.n_workers
        total = self.total.n_workers
        if (
            available is None
            or available < 0
            or (total is not None and available > total)
        ):
            msg = f"Invalid worker capacity: {available} available out of {total}."
            raise ValueError(msg)


class Executor(Protocol):
    """Experimental executor. Only the coordinator calls these methods."""

    def capacity(self) -> Capacity:
        """Return a cheap snapshot without provisioning workers."""

    def submit(self, task: PTask) -> Future[TaskResult]:
        """Execute a task and resolve its future, including on worker failure."""

    def shutdown(self, *, cancel: bool) -> None:
        """Release owned resources and request cancellation on early exit."""


class ExecutorRegistry:
    """Factories registered during configuration of one build."""

    def __init__(self) -> None:
        self._factories: dict[str, Callable[[Session], Executor]] = {}

    def register(self, name: str, factory: Callable[[Session], Executor]) -> None:
        """Register a factory without constructing its executor."""
        if not name or name == "none" or name in self._factories:
            msg = f"Executor name {name!r} is reserved or already registered."
            raise ValueError(msg)
        self._factories[name] = factory

    def resolve(self, name: str) -> Callable[[Session], Executor]:
        """Resolve the selected name after all plugins have registered."""
        if name not in self._factories:
            names = ", ".join(sorted(self._factories))
            msg = f"Unknown executor {name!r}. Available executors: {names}."
            raise ValueError(msg)
        return self._factories[name]
