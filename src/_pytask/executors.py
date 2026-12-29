"""Experimental interface between the build scheduler and execution backends."""

from __future__ import annotations

import inspect
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import Protocol

from _pytask.config_utils import is_experimental_execution
from _pytask.debugging import debug_result
from _pytask.debugging import trace_task
from _pytask.mark_utils import get_marks
from _pytask.path import import_path
from _pytask.resource_requests import normalize
from _pytask.resource_requests import resolve_resources
from _pytask.task_worker import TaskWorker
from _pytask.typing import is_task_generator

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Collection

    from _pytask.node_protocols import PTask
    from _pytask.session import Session
    from _pytask.task_result import TaskResult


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
    """Maximum and current admission ceilings, including outstanding tasks."""

    total: Resources
    limit: Resources

    def __post_init__(self) -> None:
        limit = self.limit.n_workers
        total = self.total.n_workers
        if (limit is not None and limit < 0) or (
            total is not None and (limit is None or limit > total)
        ):
            msg = f"Invalid worker capacity: {limit} limit out of {total}."
            raise ValueError(msg)

    @classmethod
    def fixed(cls, n_workers: int) -> Capacity:
        """Admit up to a constant number of tasks."""
        return cls(Resources(n_workers), Resources(n_workers))

    @classmethod
    def unlimited(cls) -> Capacity:
        """Let the backend manage its own queue."""
        return cls(Resources(None), Resources(None))


COORDINATOR = "__pytask_coordinator__"
SINGLE_SLOT = Capacity(Resources(1), Resources(1))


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

    def shutdown(self, pending: Collection[Future[TaskResult]], /) -> None:
        """Drain this route's unfinished futures and release owned resources."""


def _resolve_hook_modules(config: dict[str, Any]) -> tuple[str, ...]:
    """Resolve configured hook modules or paths to importable module names."""
    value = config.get("hook_module", ())
    if value is None:
        value = ()
    elif isinstance(value, str) or not isinstance(value, (list, tuple)):
        value = (value,)
    modules = []
    root = Path(config.get("root", Path.cwd()))
    config_path = config.get("config")
    for item in value:
        if not isinstance(item, str):
            continue
        if item.endswith(".py"):
            path = Path(item)
            if not path.is_absolute():
                base = Path(config_path).parent if config_path is not None else root
                path = base / path
            modules.append(import_path(path.resolve(), root).__name__)
        else:
            modules.append(item)
    return tuple(dict.fromkeys(modules))


def _make_worker(
    config: dict[str, Any], *, shared: bool, exclusive: bool
) -> TaskWorker:
    manager = config["pm"].get_plugin("loggingmanager") if "pm" in config else None
    return TaskWorker(
        log_level=manager.worker_level if manager else None,
        shared_memory=shared,
        exclusive_process=exclusive,
        capture=config["capture"],
        show_locals=config["show_locals"],
        filterwarnings=tuple(config["filterwarnings"]),
        disable_warnings=config["disable_warnings"],
        hook_modules=_resolve_hook_modules(config),
    )


class SequentialExecutor:
    """Bind the session capture manager only on the coordinator."""

    def __init__(
        self,
        session: Session,
        *,
        notify_capacity_changed: Callable[[], None] | None = None,  # noqa: ARG002
    ) -> None:
        self.session = session
        config = session.config
        worker = _make_worker(
            config, shared=True, exclusive=not config.get("_shared_capture", False)
        )
        self.run = partial(
            worker.run,
            capture_manager=config["pm"].get_plugin("capturemanager"),
        )

    def capacity(self) -> Capacity:
        """One task can run immediately."""
        return SINGLE_SLOT

    def submit(self, task: PTask) -> Future[TaskResult]:
        """Run synchronously and return an already settled future."""
        future: Future[TaskResult] = Future()
        with trace_task(self.session, task):
            result = self.run(task)
        debug_result(self.session, result)
        future.set_result(result)
        return future

    def shutdown(self, pending: Collection[Future[TaskResult]], /) -> None:
        """There are no background workers to stop."""


class ExecutorRegistry:
    """Factories registered during configuration of one build."""

    def __init__(self) -> None:
        self._factories: dict[str, Callable[..., Executor]] = {}
        self._progress: set[str] = set()
        self._environments: dict[str, tuple[bool, bool]] = {}

    def register(
        self,
        name: str,
        factory: Callable[..., Executor],
        *,
        shared_memory: bool | None = None,
        exclusive_process: bool | None = None,
        progress_notifications: bool = False,
    ) -> None:
        """Declare both properties to receive a configured worker keyword.

        Shared memory lets a call update the coordinator's Python nodes directly.
        Exclusive process access allows redirecting process-wide descriptors.

        Declare a notify_capacity_changed parameter to receive a thread-safe,
        zero-argument callback. Call it after publishing additional
        capacity while work is pending. Repeated notifications may coalesce.
        Task completions already wake the coordinator.

        Set progress_notifications to receive report_progress(signature, progress).
        Publish complete TaskProgress snapshots from any thread during submission
        or execution. Only the latest observation is retained. Progress never
        signals completion or reserves capacity.
        """
        if not name or name == "none" or name in self._factories:
            msg = f"Executor name {name!r} is reserved or already registered."
            raise ValueError(msg)
        if shared_memory is not None and exclusive_process is not None:
            self._environments[name] = shared_memory, exclusive_process
        elif shared_memory is not None or exclusive_process is not None:
            msg = "Declare both shared_memory and exclusive_process."
            raise ValueError(msg)
        if progress_notifications:
            self._progress.add(name)
        self._factories[name] = factory

    def resolve(self, name: str) -> Callable[..., Executor]:
        """Resolve the selected name after all plugins have registered."""
        if name not in self._factories:
            names = ", ".join(sorted(self._factories))
            msg = f"Unknown executor {name!r}. Available executors: {names}."
            raise ValueError(msg)
        return self._factories[name]

    def bind(self, config: dict[str, Any]) -> dict[str, Callable[..., Executor]]:
        """Bind instance-specific options without starting workers."""
        specs = config["_named_executors"]
        if not isinstance(specs, dict):
            msg = "executors must be a table of named configurations."
            raise TypeError(msg)
        if COORDINATOR in specs:
            msg = f"Executor name {COORDINATOR!r} is reserved for task generators."
            raise ValueError(msg)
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
    ) -> dict[str, Callable[..., Executor]]:
        factories = {}
        for name, spec in specs.items():
            if not isinstance(name, str) or not name or not isinstance(spec, dict):
                msg = f"Invalid executor configuration for {name!r}."
                raise ValueError(msg)
            options = spec.copy()
            config.setdefault("_resource_settings", {})[name] = (
                normalize(options.pop("resources", {})),
                normalize(options.pop("default_resources", {})),
            )
            kind = options.pop("type", None)
            if not isinstance(kind, str):
                msg = f"Executor {name!r} requires a string type."
                raise TypeError(msg)
            if kind == "sequential" and config["_named_executors"]:
                msg = (
                    "Sequential execution is standalone. Use threads with n_workers=1."
                )
                raise ValueError(msg)
            if kind in self._progress:
                config.setdefault("_progress_routes", set()).add(name)
            if kind in self._environments:
                shared, exclusive = self._environments[kind]
                options["worker"] = _make_worker(
                    config, shared=shared, exclusive=exclusive
                )
                if shared and not exclusive:
                    config["_shared_capture"] = True
            factories[name] = partial(self.resolve(kind), **options)
        return factories


def resolve_route(task: PTask, config: dict[str, Any]) -> None:
    """Resolve explicit and default routes for collected and generated tasks."""
    if "resources" in task.attributes and (
        not is_experimental_execution(config) or is_task_generator(task)
    ):
        msg = "Use resources on ordinary tasks with experimental execution."
        raise ValueError(msg)
    explicit = task.attributes.get("executor")
    if not is_experimental_execution(config):
        # A task object can be reused across builds with different engines.
        task.attributes.pop("_executor", None)
        if explicit is not None:
            msg = "Task routing requires experimental.execution-engine = true."
            raise ValueError(msg)
        return
    if is_task_generator(task):
        if explicit is not None or get_marks(task, "exclusive_group"):
            msg = (
                f"Task generator {task.name!r} runs on the coordinator. "
                "Set executor or exclusive_group on its generated tasks instead."
            )
            raise ValueError(msg)
        task.attributes["_executor"] = COORDINATOR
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
    resolve_resources(task.attributes, config, name)
