"""Experimental interface between the build scheduler and execution backends."""

from __future__ import annotations

import inspect
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING
from typing import Any
from typing import Protocol

from _pytask.config_utils import is_experimental_execution
from _pytask.task_result import TaskResult
from _pytask.task_worker import TaskWorker

if TYPE_CHECKING:
    from collections.abc import Callable

    from _pytask.node_protocols import PTask
    from _pytask.session import Session


@dataclass(frozen=True)
class Resources:
    """Submission slots. None means unlimited and zero prevents admission."""

    n_workers: int | None

    def __post_init__(self) -> None:
        # The scheduler decrements finite counts until they reach exactly zero.
        if self.n_workers is not None and (
            isinstance(self.n_workers, bool) or not isinstance(self.n_workers, int)
        ):
            msg = f"Expected an integer worker count or None, got {self.n_workers!r}."
            raise TypeError(msg)


@dataclass(frozen=True)
class Capacity:
    """A consistent snapshot accounting for all accepted submissions."""

    total: Resources
    available: Resources

    def __post_init__(self) -> None:
        available = self.available.n_workers
        total = self.total.n_workers
        if (available is not None and available < 0) or (
            total is not None and (available is None or available > total)
        ):
            msg = f"Invalid worker capacity: {available} available out of {total}."
            raise ValueError(msg)


class Executor(Protocol):
    """Experimental executor. Only the coordinator calls these methods.

    Instances are created at build startup. Defer worker provisioning until
    the first submission and support shutdown without a submission.
    """

    def capacity(self) -> Capacity:
        """Return a cheap snapshot without provisioning workers."""

    def submit(self, task: PTask) -> Future[TaskResult]:
        """Return a future that settles even on worker failure.

        Its cancel() requests cancellation without waiting for completion.
        If cancellation fails, keep the eventual result available.
        """

    def shutdown(self) -> None:
        """Wait for outstanding work to settle and release owned resources."""


class SequentialExecutor:
    """Run on the coordinator so capture, debugging and task hooks still apply."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def capacity(self) -> Capacity:
        """One task can run immediately."""
        return Capacity(Resources(1), Resources(1))

    def submit(self, task: PTask) -> Future[TaskResult]:
        """Run synchronously and return an already settled future."""
        future: Future[TaskResult] = Future()
        try:
            self.session.hook.pytask_execute_task(session=self.session, task=task)
        except Exception as error:  # noqa: BLE001
            # Preserve the task's traceback without adding Future.result frames.
            exc_info = (type(error), error, error.__traceback__)
        else:
            exc_info = None
        future.set_result(
            TaskResult(
                carry_over_products=None,
                warning_reports=[],
                exc_info=exc_info,
                stdout="",
                stderr="",
            )
        )
        return future

    def shutdown(self) -> None:
        """There are no background workers to stop."""


class ExecutorRegistry:
    """Factories registered during configuration of one build."""

    def __init__(self) -> None:
        self._factories: dict[str, Callable[..., Executor]] = {}
        self._environments: dict[str, tuple[bool, bool]] = {}

    def register(
        self,
        name: str,
        factory: Callable[..., Executor],
        *,
        shared_memory: bool | None = None,
        exclusive_process: bool | None = None,
    ) -> None:
        """Declare both properties to receive a configured worker keyword.

        Shared memory lets a call update the coordinator's Python nodes directly.
        Exclusive process access allows redirecting process-wide descriptors.
        """
        if not name or name == "none" or name in self._factories:
            msg = f"Executor name {name!r} is reserved or already registered."
            raise ValueError(msg)
        if shared_memory is not None and exclusive_process is not None:
            self._environments[name] = shared_memory, exclusive_process
        elif shared_memory is not None or exclusive_process is not None:
            msg = "Declare both shared_memory and exclusive_process."
            raise ValueError(msg)
        self._factories[name] = factory

    def resolve(self, name: str) -> Callable[..., Executor]:
        """Resolve the selected name after all plugins have registered."""
        if name not in self._factories:
            names = ", ".join(sorted(self._factories))
            msg = f"Unknown executor {name!r}. Available executors: {names}."
            raise ValueError(msg)
        return self._factories[name]

    def bind(self, config: dict[str, Any]) -> dict[str, Callable[[Session], Executor]]:
        """Bind instance-specific options without starting workers."""
        specs = config["_named_executors"]
        if not isinstance(specs, dict):
            msg = "executors must be a table of named configurations."
            raise TypeError(msg)
        if not specs:
            specs = {"default": {"type": config.get("executor", "sequential")}}
        elif "default_executor" not in config:
            if "default" in specs:
                msg = (
                    "Set default_executor explicitly when naming an executor 'default'."
                )
                raise ValueError(msg)
            specs = {**specs, "default": {"type": "threads", "n_workers": 1}}

        default = config.setdefault("default_executor", "default")
        if not isinstance(default, str) or default not in specs:
            msg = (
                f"Unknown default_executor {default!r}. Available names: {list(specs)}."
            )
            raise ValueError(msg)

        async_default = config.get("default_async_executor")
        if async_default is not None and (
            not isinstance(async_default, str) or async_default not in specs
        ):
            msg = f"Unknown default_async_executor {async_default!r}."
            raise ValueError(msg)
        return self._bind_instances(specs, config)

    def _bind_instances(
        self, specs: dict[str, Any], config: dict[str, Any]
    ) -> dict[str, Callable[[Session], Executor]]:
        factories = {}
        for name, spec in specs.items():
            if not isinstance(name, str) or not name or not isinstance(spec, dict):
                msg = f"Invalid executor configuration for {name!r}."
                raise ValueError(msg)
            options = spec.copy()
            kind = options.pop("type", None)
            if not isinstance(kind, str):
                msg = f"Executor {name!r} requires a string type."
                raise TypeError(msg)
            if kind == "sequential" and config["_named_executors"]:
                msg = (
                    "Sequential execution is standalone. Use threads with n_workers=1."
                )
                raise ValueError(msg)
            if kind in self._environments:
                shared, exclusive = self._environments[kind]
                logging_manager = (
                    config["pm"].get_plugin("loggingmanager")
                    if "pm" in config
                    else None
                )
                options["worker"] = TaskWorker(
                    log_level=logging_manager.worker_level if logging_manager else None,
                    shared_memory=shared,
                    exclusive_process=exclusive,
                    capture=config["capture"],
                    show_locals=config["show_locals"],
                    filterwarnings=tuple(config["filterwarnings"]),
                    disable_warnings=config["disable_warnings"],
                )
                if shared and not exclusive:
                    config["_shared_capture"] = True
            factories[name] = partial(self.resolve(kind), **options)
        return factories


def resolve_route(task: PTask, config: dict[str, Any]) -> None:
    """Resolve explicit and default routes for collected and generated tasks."""
    explicit = task.attributes.get("executor")
    if not is_experimental_execution(config):
        # A task object can be reused across builds with different engines.
        task.attributes.pop("_executor", None)
        if explicit is not None:
            msg = "Task routing requires experimental.execution-engine = true."
            raise ValueError(msg)
        return
    name = explicit
    if name is None and inspect.iscoroutinefunction(task.function):
        name = config.get("default_async_executor")
    if name is None:
        name = config["default_executor"]
    if not isinstance(name, str) or name not in config["_executor_factories"]:
        msg = f"Unknown executor {name!r} for task {task.name!r}."
        raise ValueError(msg)
    task.attributes["_executor"] = name
