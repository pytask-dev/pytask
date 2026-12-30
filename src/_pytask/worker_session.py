"""Own worker-local lifecycle, hooks, state and cleanup resources."""

from __future__ import annotations

import asyncio
import importlib
import threading
from collections.abc import Callable
from collections.abc import Generator
from contextlib import AbstractContextManager
from contextlib import ExitStack
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal
from typing import NoReturn
from typing import Self
from typing import TypeVar
from typing import cast

from _pytask import hookspecs
from _pytask import pluginmanager
from _pytask.path import import_path
from _pytask.task_result import TaskResult

if TYPE_CHECKING:
    from collections.abc import Iterable
    from types import TracebackType

    from pluggy import HookRelay
    from pluggy import PluginManager

    from _pytask.capture import CaptureManager
    from _pytask.node_protocols import PTask
    from _pytask.task_worker import TaskWorker


_CallbackT = TypeVar("_CallbackT", bound=Callable[..., Any])
_ContextT = TypeVar("_ContextT")


def format_worker_error(error: BaseException) -> str:
    """Format an exception for notes without losing its type."""
    detail = str(error)
    return f"{type(error).__name__}: {detail}" if detail else type(error).__name__


def combine_worker_errors(message: str, errors: list[BaseException]) -> BaseException:
    """Return one error unchanged or aggregate several into an exception group."""
    if len(errors) == 1:
        return errors[0]
    return BaseExceptionGroup(message, errors)


def add_worker_error_notes(
    target: BaseException, errors: list[BaseException], stage: str
) -> None:
    """Attach cleanup failures as notes without masking the original error."""
    for error in errors:
        target.add_note(
            f"Additional worker {stage} error: {format_worker_error(error)}"
        )


def _has_spec(plugin_manager: PluginManager, hook_name: str) -> bool:
    try:
        return bool(getattr(plugin_manager.hook, hook_name).has_spec())
    except Exception:  # noqa: BLE001
        return False


def _prepare_plugin_manager(plugin_manager: PluginManager) -> None:
    """Validate an injected plugin manager and add missing worker hookspecs."""
    if (
        getattr(plugin_manager, "project_name", None) != "pytask"
        or getattr(plugin_manager, "hook", None) is None
        or not all(
            callable(getattr(plugin_manager, name, None))
            for name in ("add_hookspecs", "get_plugins", "register")
        )
    ):
        msg = "Worker plugin_manager must be a pytask pluggy PluginManager."
        raise TypeError(msg)
    names = pluginmanager.WORKER_HOOK_NAMES
    missing = [n for n in names if not _has_spec(plugin_manager, n)]
    if missing:
        namespace = SimpleNamespace(**{n: getattr(hookspecs, n) for n in missing})
        try:
            plugin_manager.add_hookspecs(cast("Any", namespace))
        except BaseException as error:
            msg = f"Could not add worker hook specifications: {error}"
            raise TypeError(msg) from error
    still_missing = [n for n in names if not _has_spec(plugin_manager, n)]
    if still_missing:
        msg = f"Worker plugin manager is missing hook specs: {still_missing}."
        raise TypeError(msg)


class _WorkerState(dict[str, Any]):
    """Worker-local mapping that also exposes keys as attributes."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as error:
            raise AttributeError(name) from error

    __setattr__ = dict.__setitem__  # type: ignore[assignment]
    __delattr__ = dict.__delitem__  # type: ignore[assignment]


class WorkerResources:
    """ExitStack-style LIFO cleanup resources for one :class:`WorkerSession`.

    Attempts every callback even if one fails; closes with one error or a group.
    """

    def __init__(self) -> None:
        self._stack = ExitStack()
        self._errors: list[BaseException] = []
        self._pending = 0
        self._closed = False

    @property
    def closed(self) -> bool:
        """Whether cleanup has started."""
        return self._closed

    def __len__(self) -> int:
        return self._pending

    def _push(self, exit_: Callable[[], Any]) -> None:
        if self._closed:
            msg = "Cannot register a cleanup callback on closed worker resources."
            raise RuntimeError(msg)

        def guarded(*_args: Any) -> bool:
            self._pending -= 1
            try:
                exit_()
            except BaseException as error:  # noqa: BLE001
                self._errors.append(error)
            return False

        self._stack.push(guarded)
        self._pending += 1

    def callback(
        self, callback: _CallbackT, /, *args: Any, **kwargs: Any
    ) -> _CallbackT:
        """Register a cleanup callback called with ``args`` and ``kwargs``."""
        self._push(partial(callback, *args, **kwargs))
        return callback

    def enter_context(
        self, context_manager: AbstractContextManager[_ContextT]
    ) -> _ContextT:
        """Enter a context manager and register ``__exit__(None, None, None)``."""
        if self._closed:
            msg = "Cannot enter a context manager on closed worker resources."
            raise RuntimeError(msg)
        result = context_manager.__enter__()
        self._push(lambda: context_manager.__exit__(None, None, None))
        return result

    def push(self, exit: Callable[..., object]) -> Callable[..., object]:  # noqa: A002
        """Register an ``ExitStack``-style cleanup receiving ``(None, None, None)``."""
        self._push(lambda: exit(None, None, None))
        return exit

    def _close_errors(self) -> list[BaseException]:
        if self._closed:
            return []
        self._closed = True
        self._stack.close()
        errors, self._errors = self._errors, []
        return errors

    def close(self) -> None:
        """Run all cleanup callbacks in LIFO order and surface every error."""
        errors = self._close_errors()
        if errors:
            msg = "Errors during worker resource cleanup"
            raise combine_worker_errors(msg, errors)


async def _acquire_async(lock: threading.Lock) -> None:
    """Acquire a thread lock without blocking the event loop or leaking on cancel."""
    delay = 0.001
    while not lock.acquire(blocking=False):
        await asyncio.sleep(delay)
        delay = min(delay * 2, 0.02)


class WorkerSession:
    """A worker-local lifecycle session for :class:`~pytask.TaskWorker`.

    Owns a fresh plugin manager, worker-local ``state`` and cleanup ``resources``.
    Synchronous worker hooks use normal pluggy dispatch: setup once on start, task
    hooks around each task, and teardown once on close. Register cleanup with
    ``session.resources.callback(...)`` or ``enter_context(...)`` for LIFO cleanup.

    The persistent lifecycle reuses one session::

        with worker.session() as session:
            first = session.run(task_a)
            second = await session.run_async(task_b)

    Calls are serialized without blocking the event loop. ``start()`` and ``close()``
    are idempotent; setup failures are cached and prevent tasks. Closing raises one
    failure or aggregates failures in a :class:`BaseExceptionGroup`, and closed sessions
    reject new work. The short-lived :meth:`TaskWorker.run` and ``run_async`` close a
    fresh session per call and record teardown failures on the task result. Sessions
    cannot be pickled; ``hook_modules`` names modules to import before setup.
    """

    def __init__(
        self,
        worker: TaskWorker,
        plugin_manager: PluginManager | None = None,
        *,
        hook_modules: Iterable[str] | None = None,
    ) -> None:
        self.worker = worker
        if plugin_manager is None:
            plugin_manager = pluginmanager.get_worker_plugin_manager()
        else:
            _prepare_plugin_manager(plugin_manager)
        self.plugin_manager = plugin_manager
        self.pm = plugin_manager
        self.hook: HookRelay = plugin_manager.hook
        worker_modules = tuple(getattr(worker, "hook_modules", ()))
        extra_modules = tuple(hook_modules) if hook_modules is not None else ()
        self.hook_modules = tuple(dict.fromkeys((*worker_modules, *extra_modules)))
        self.state: dict[str, Any] = _WorkerState()
        self.resources = WorkerResources()
        self._gate = threading.Lock()
        self._state_lock = threading.Lock()
        self._gate_owner: int | None = None
        self._close_requested = False
        self.started = False
        self._closed = False
        self._setup_error: BaseException | None = None
        self._setup_traceback: TracebackType | None = None
        self.setup_exc_info: Any = None

    @property
    def closing(self) -> bool:
        """Whether close has been requested or completed."""
        with self._state_lock:
            return self._close_requested or self._closed

    @property
    def closed(self) -> bool:
        """Whether teardown has completed or is in progress."""
        with self._state_lock:
            return self._closed

    @property
    def setup_error(self) -> BaseException | None:
        """The original exception raised by worker setup, if any."""
        return self._setup_error

    def __reduce__(self) -> NoReturn:
        msg = "WorkerSession cannot be pickled; create it in the worker."
        raise TypeError(msg)

    @contextmanager
    def _operation(self) -> Generator[None, None, None]:
        ident = threading.get_ident()
        with self._state_lock:
            if self._gate_owner == ident:
                msg = (
                    "Cannot re-enter a WorkerSession operation from a hook or task "
                    "running in the same session."
                )
                raise RuntimeError(msg)
        self._gate.acquire()
        with self._state_lock:
            self._gate_owner = ident
        try:
            yield
        finally:
            with self._state_lock:
                self._gate_owner = None
            self._gate.release()

    def start(self) -> Self:
        """Run worker setup hooks once and return the session."""
        __tracebackhide__ = True
        with self._operation():
            self._start_locked()
        return self

    def _start_locked(self, *, for_run: bool = False) -> bool:
        __tracebackhide__ = True
        if self.closing:
            msg = "Cannot start a closed WorkerSession."
            raise RuntimeError(msg)
        if self.started:
            if self._setup_error is not None:
                if for_run:
                    return False
                raise self._setup_error.with_traceback(self._setup_traceback)
            return True
        self.started = True
        try:
            self._load_hook_modules()
            self.hook.pytask_worker_setup(session=self)
        except BaseException as error:
            self._setup_error = error
            self._setup_traceback = error.__traceback__
            try:
                self.setup_exc_info = self.worker._make_exc_info(error)
            except BaseException:  # noqa: BLE001
                self.setup_exc_info = (type(error), error, error.__traceback__)
            if for_run:
                return False
            raise
        return True

    def _load_hook_modules(self) -> None:
        if not self.hook_modules:
            return
        existing = set(self.plugin_manager.get_plugins())
        for name in self.hook_modules:
            module = (
                import_path(Path(name).resolve(), Path.cwd())
                if name.endswith(".py")
                else importlib.import_module(name)
            )
            if module not in existing:
                self.plugin_manager.register(module)
                existing.add(module)

    def close(self) -> None:
        """Run worker teardown hooks and resource cleanup once."""
        errors = self._close()
        if errors:
            msg = "Errors during worker teardown"
            raise combine_worker_errors(msg, errors)

    def _close(self) -> list[BaseException]:
        with self._state_lock:
            self._close_requested = True
        with self._operation():
            return self._close_locked()

    def _close_locked(self) -> list[BaseException]:
        with self._state_lock:
            if self._closed:
                return []
            self._close_requested = True
            self._closed = True
        errors: list[BaseException] = []
        if self.started:
            try:
                self.hook.pytask_worker_teardown(session=self)
            except BaseException as error:  # noqa: BLE001
                errors.append(error)
        errors.extend(self.resources._close_errors())
        return errors

    def __enter__(self) -> Self:
        __tracebackhide__ = True
        with self._operation():
            try:
                self._start_locked()
            except BaseException as error:
                add_worker_error_notes(error, self._close_locked(), "teardown")
                raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        __tracebackhide__ = True
        errors = self._close()
        if errors:
            if exc_value is None:
                msg = "Errors during worker teardown"
                raise combine_worker_errors(msg, errors)
            add_worker_error_notes(exc_value, errors, "teardown")
        return False

    def _ensure_usable(self) -> None:
        if self.closing:
            msg = "Cannot use a closed WorkerSession."
            raise RuntimeError(msg)

    def _setup_failure_result(self) -> TaskResult:
        assert self.setup_exc_info is not None
        return TaskResult(
            carry_over_products=None,
            warning_reports=[],
            exc_info=self.setup_exc_info,
            stdout="",
            stderr="",
        )

    def _call_task_setup(self, task: PTask) -> None:
        self.hook.pytask_worker_task_setup(session=self, task=task)

    def _call_task_teardown(
        self, task: PTask, result: TaskResult
    ) -> BaseException | None:
        try:
            self.hook.pytask_worker_task_teardown(
                session=self, task=task, result=result
            )
        except BaseException as error:  # noqa: BLE001
            return error
        return None

    def run(
        self, task: PTask, *, capture_manager: CaptureManager | None = None
    ) -> TaskResult:
        """Run one task on the calling thread inside this session."""
        __tracebackhide__ = True
        self._ensure_usable()
        with self._operation():
            self._ensure_usable()
            if not self._start_locked(for_run=True):
                return self._setup_failure_result()
            with (
                self.worker._execution_context(capture_manager) as result,
                self.worker._warnings(task, result),
            ):
                self.worker._execute_task_sync(self, task, result)
            return result

    async def run_async(self, task: PTask) -> TaskResult:
        """Run one task on the current event loop inside this session."""
        __tracebackhide__ = True
        self._ensure_usable()
        await _acquire_async(self._gate)
        with self._state_lock:
            self._gate_owner = threading.get_ident()
        try:
            self._ensure_usable()
            if not self._start_locked(for_run=True):
                return self._setup_failure_result()
            with (
                self.worker._execution_context() as result,
                self.worker._warnings(task, result),
            ):
                await self.worker._execute_task_async(self, task, result)
            return result
        finally:
            with self._state_lock:
                self._gate_owner = None
            self._gate.release()
