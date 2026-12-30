"""Own worker-local lifecycle, hooks, state and cleanup resources."""

from __future__ import annotations

import asyncio
import importlib
import threading
from collections.abc import Callable
from collections.abc import Generator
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

try:
    from pluggy import Result
except ImportError:  # pragma: no cover - compatibility with older pluggy
    from pluggy._result import _Result as Result

from _pytask import hookspecs
from _pytask import pluginmanager
from _pytask.path import import_path
from _pytask.task_result import TaskResult

if TYPE_CHECKING:
    from collections.abc import Iterable
    from contextlib import AbstractContextManager
    from types import TracebackType

    from pluggy import HookImpl
    from pluggy import HookRelay
    from pluggy import PluginManager

    from _pytask.capture import CaptureManager
    from _pytask.node_protocols import PTask
    from _pytask.task_worker import TaskWorker


_CallbackT = TypeVar("_CallbackT", bound=Callable[..., Any])
_ContextT = TypeVar("_ContextT")
_WORKER_HOOK_NAMES = (
    "pytask_worker_setup",
    "pytask_worker_teardown",
    "pytask_worker_task_setup",
    "pytask_worker_task_teardown",
)


def format_worker_error(error: BaseException) -> str:
    """Format an exception for notes without losing its type."""
    detail = str(error)
    return f"{type(error).__name__}: {detail}" if detail else type(error).__name__


def combine_worker_errors(message: str, errors: list[BaseException]) -> BaseException:
    """Return one error unchanged or aggregate several into an exception group."""
    if len(errors) == 1:
        return errors[0]
    return BaseExceptionGroup(message, errors)


def add_worker_error_note(target: BaseException, message: str) -> None:
    target.add_note(message)


def get_worker_plugin_manager() -> PluginManager:
    """Return a fresh worker plugin manager from cached discovery."""
    return pluginmanager.get_worker_plugin_manager()


def _has_spec(plugin_manager: PluginManager, hook_name: str) -> bool:
    caller = getattr(plugin_manager.hook, hook_name, None)
    has_spec = getattr(caller, "has_spec", None)
    if not callable(has_spec):
        return False
    try:
        return bool(has_spec())
    except Exception:  # noqa: BLE001
        return False


def _prepare_plugin_manager(plugin_manager: PluginManager) -> None:
    """Validate an injected plugin manager and add missing worker hookspecs."""
    if getattr(plugin_manager, "project_name", None) != "pytask":
        msg = (
            "Worker plugin_manager must be a pluggy PluginManager for the "
            "'pytask' project."
        )
        raise TypeError(msg)
    if (
        not all(
            callable(getattr(plugin_manager, name, None))
            for name in ("add_hookspecs", "get_plugins", "register")
        )
        or getattr(plugin_manager, "hook", None) is None
    ):
        msg = (
            "Worker plugin_manager must be a pluggy PluginManager for the "
            "'pytask' project."
        )
        raise TypeError(msg)
    missing = [
        name for name in _WORKER_HOOK_NAMES if not _has_spec(plugin_manager, name)
    ]
    if missing:
        namespace = SimpleNamespace(
            **{name: getattr(hookspecs, name) for name in missing}
        )
        try:
            plugin_manager.add_hookspecs(cast("Any", namespace))
        except BaseException as error:
            names = ", ".join(missing)
            msg = (
                f"Could not add missing worker hook specifications ({names}) to "
                f"the injected plugin manager: {error}"
            )
            raise TypeError(msg) from error
    still_missing = [
        name for name in _WORKER_HOOK_NAMES if not _has_spec(plugin_manager, name)
    ]
    if still_missing:
        names = ", ".join(still_missing)
        msg = (
            f"Injected worker plugin manager is missing required pytask hook "
            f"specifications: {names}."
        )
        raise TypeError(msg)


class _WorkerState(dict[str, Any]):
    """Worker-local mapping that also exposes keys as attributes."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as error:
            raise AttributeError(name) from error

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value

    def __delattr__(self, name: str) -> None:
        try:
            del self[name]
        except KeyError as error:
            raise AttributeError(name) from error


def _invoke_hookimpl(impl: HookImpl, kwargs: dict[str, Any]) -> Any:
    """Call one hook implementation with pluggy's argument selection."""
    args = [kwargs[name] for name in impl.argnames]
    keywords = {name: kwargs[name] for name in impl.kwargnames if name in kwargs}
    function = cast("Callable[..., Any]", impl.function)
    if keywords:
        return function(*args, **keywords)
    return function(*args)


def _old_style_wrapper(
    impl: HookImpl, kwargs: dict[str, Any]
) -> Generator[None, Any, Any]:
    """Wrap an old-style ``hookwrapper`` in pluggy's wrapper protocol."""
    old_wrapper = cast(
        "Generator[Any, Any, Any]",
        _invoke_hookimpl(impl, kwargs),
    )
    result: Result[Any] = Result(None, None)
    try:
        try:
            next(old_wrapper)
        except StopIteration:
            msg = "Worker hook wrapper did not yield."
            raise RuntimeError(msg) from None
        try:
            value = yield
        except BaseException as error:  # noqa: BLE001
            result = Result(None, error)
        else:
            result = Result(value, None)
        try:
            old_wrapper.send(result)
        except StopIteration:
            pass
        else:
            msg = "Worker hook wrapper yielded more than once."
            raise RuntimeError(msg)
    finally:
        old_wrapper.close()
    return result.get_result()


def _start_wrapper(impl: HookImpl, kwargs: dict[str, Any]) -> Generator[Any, Any, Any]:
    """Start a wrapper generator and advance it to its first yield."""
    if impl.hookwrapper:
        generator = _old_style_wrapper(impl, kwargs)
    else:
        generator = cast(
            "Generator[Any, Any, Any]",
            _invoke_hookimpl(impl, kwargs),
        )
    try:
        next(generator)
    except StopIteration:
        generator.close()
        msg = "Worker hook wrapper did not yield."
        raise RuntimeError(msg) from None
    except BaseException:
        generator.close()
        raise
    return generator


def _drive_wrapper(
    wrapper: Generator[Any, Any, Any],
    *,
    error: BaseException | None,
    value: Any,
) -> tuple[bool, Any, BaseException | None]:
    """Send a result or throw an error into a wrapper generator."""
    try:
        if error is not None:
            wrapper.throw(error)
        else:
            wrapper.send(value)
    except StopIteration as stop:
        return True, stop.value, None
    except BaseException as raised:  # noqa: BLE001
        return False, None, raised
    return False, None, RuntimeError("Worker hook wrapper yielded more than once.")


def _append_unique_error(
    errors: list[BaseException],
    error: BaseException,
    *,
    current: BaseException | None = None,
) -> None:
    if error is not current and not any(error is existing for existing in errors):
        errors.append(error)


def _run_hookimpls(
    hookimpls: list[HookImpl],
    kwargs: dict[str, Any],
) -> tuple[
    list[Generator[Any, Any, Any]],
    list[Any],
    list[BaseException],
]:
    wrappers: list[Generator[Any, Any, Any]] = []
    results: list[Any] = []
    errors: list[BaseException] = []
    for impl in reversed(hookimpls):
        try:
            if impl.wrapper or impl.hookwrapper:
                wrappers.append(_start_wrapper(impl, kwargs))
            else:
                result = _invoke_hookimpl(impl, kwargs)
                if result is not None:
                    results.append(result)
        except BaseException as error:  # noqa: BLE001
            errors.append(error)
    return wrappers, results, errors


def _finish_wrappers(
    wrappers: list[Generator[Any, Any, Any]],
    results: list[Any],
    errors: list[BaseException],
    hook_name: str,
) -> list[BaseException]:
    current_result: Any = results
    current_errors = list(errors)
    current_error: BaseException | None = (
        combine_worker_errors(f"Errors during {hook_name}", current_errors)
        if current_errors
        else None
    )
    for wrapper in reversed(wrappers):
        close_errors: list[BaseException] = []
        try:
            finished, value, raised = _drive_wrapper(
                wrapper, error=current_error, value=current_result
            )
        finally:
            try:
                wrapper.close()
            except BaseException as close_error:  # noqa: BLE001
                close_errors.append(close_error)
        if finished:
            current_result = value
            current_errors = list(close_errors)
            current_error = (
                combine_worker_errors(f"Errors during {hook_name}", current_errors)
                if current_errors
                else None
            )
            continue
        if (
            raised is not None
            and raised is not current_error
            and not any(raised is existing for existing in current_errors)
        ):
            current_errors.append(raised)
        for close_error in close_errors:
            _append_unique_error(current_errors, close_error)
        current_error = (
            raised
            if raised is not None
            else combine_worker_errors(f"Errors during {hook_name}", current_errors)
            if current_errors
            else None
        )
    return current_errors


def _call_all_hookimpls(
    plugin_manager: PluginManager,
    hook_name: str,
    kwargs: dict[str, Any],
) -> list[BaseException]:
    """Call every implementation in pluggy order, preserving wrapper semantics.

    Wrappers surround all non-wrapper implementations. Every non-wrapper
    implementation is attempted even when another fails. Failures are collected
    instead of stopping the hook call.

    """
    caller = getattr(plugin_manager.hook, hook_name)
    wrappers, results, errors = _run_hookimpls(caller.get_hookimpls(), kwargs)
    return _finish_wrappers(wrappers, results, errors, hook_name)


class WorkerResources:
    """LIFO cleanup callbacks owned by one :class:`WorkerSession`.

    Resources are closed exactly once when the session closes. Every callback is
    attempted even when an earlier one fails. Errors from cleanup are surfaced in
    registration-reverse order: a single error is raised unchanged and multiple
    errors are aggregated in a :class:`BaseExceptionGroup`.

    """

    def __init__(self) -> None:
        self._callbacks: list[Callable[[], Any]] = []
        self._closed = False

    @property
    def closed(self) -> bool:
        """Whether cleanup has started."""
        return self._closed

    def __len__(self) -> int:
        return len(self._callbacks)

    def callback(
        self,
        callback: _CallbackT,
        /,
        *args: Any,
        **kwargs: Any,
    ) -> _CallbackT:
        """Register a cleanup callback called with ``args`` and ``kwargs``."""
        if self._closed:
            msg = "Cannot register a cleanup callback on closed worker resources."
            raise RuntimeError(msg)
        self._callbacks.append(partial(callback, *args, **kwargs))
        return callback

    def enter_context(
        self, context_manager: AbstractContextManager[_ContextT]
    ) -> _ContextT:
        """Enter a context manager immediately and register its exit as cleanup.

        If ``__enter__`` raises, nothing is registered and the error propagates.
        Cleanup later calls ``__exit__(None, None, None)``. Return values from
        ``__exit__`` are ignored, so suppressing worker cleanup errors is not
        supported; errors are raised or aggregated when the session closes.

        """
        if self._closed:
            msg = "Cannot enter a context manager on closed worker resources."
            raise RuntimeError(msg)
        result = context_manager.__enter__()
        callback = context_manager.__exit__
        self._callbacks.append(lambda: callback(None, None, None))
        return result

    def push(self, exit: Callable[..., object]) -> Callable[..., object]:  # noqa: A002
        """Register an ``ExitStack``-style cleanup callback.

        The callback receives ``(None, None, None)``. Return values are ignored because
        worker cleanup errors are always surfaced. Registering after cleanup raises
        :class:`RuntimeError`.

        """
        if self._closed:
            msg = "Cannot register a cleanup callback on closed worker resources."
            raise RuntimeError(msg)
        self._callbacks.append(lambda: exit(None, None, None))
        return exit

    def _close_errors(self) -> list[BaseException]:
        """Attempt every cleanup callback once in LIFO order."""
        if self._closed:
            return []
        self._closed = True
        errors: list[BaseException] = []
        while self._callbacks:
            callback = self._callbacks.pop()
            try:
                callback()
            except BaseException as error:  # noqa: BLE001
                errors.append(error)
        return errors

    def close(self) -> None:
        """Run all cleanup callbacks in LIFO order and surface every error."""
        errors = self._close_errors()
        if errors:
            msg = "Errors during worker resource cleanup"
            raise combine_worker_errors(msg, errors)


async def _acquire_async(lock: threading.Lock) -> None:
    """Acquire a thread lock without blocking the event loop or leaking on cancel."""
    # Poll a non-blocking acquire instead of parking executor threads on
    # ``lock.acquire``. Cancelled waiters never own the lock, loop shutdown cannot
    # strand a late acquisition, and many waiters cannot exhaust the shared default
    # executor needed by the active worker task.
    delay = 0.001
    while not lock.acquire(blocking=False):
        await asyncio.sleep(delay)
        delay = min(delay * 2, 0.02)


class WorkerSession:
    """A worker-local lifecycle session for :class:`~pytask.TaskWorker`.

    A session owns one fresh plugin manager, worker-local ``state``, and managed
    cleanup ``resources``. It runs ``pytask_worker_setup`` hooks once on start,
    per-task ``pytask_worker_task_setup`` and ``pytask_worker_task_teardown`` hooks
    around each call, and ``pytask_worker_teardown`` hooks once on close. Worker hooks
    are synchronous and run in the worker process or thread that calls the session.

    Persistent lifecycle::

        with worker.session() as session:
            first = session.run(task_a)
            second = await session.run_async(task_b)

    Calls to ``start()``, ``run()``, ``run_async()`` and ``close()`` on one session
    are serialized. A sync task running in another thread does not block the event
    loop when an async caller waits for the session. ``state`` and ``resources`` are
    shared sequentially across its hooks and tasks; independent concurrent workers
    should still use independent sessions. A close request prevents new work from
    starting and waits for an active task before running teardown exactly once.
    Cancelling an async waiter before it acquires the session never leaks the lock.

    ``start()`` and ``close()`` are idempotent. Setup runs once; a failed setup from
    any exception (including custom ``BaseException`` subclasses) is cached and raised
    again by later ``start()`` calls, while ``run()`` and ``run_async()`` return a
    failed :class:`~pytask.TaskResult` without retrying or executing tasks. Closing
    runs teardown hooks and resources exactly once, in LIFO order for resources, and
    raises a single error or aggregates failures in a :class:`BaseExceptionGroup`.
    Closing a session that was never started only cleans resources. A closed session
    rejects ``start()``, ``run()``, and ``run_async()`` with :class:`RuntimeError`.

    Short-lived lifecycle: :meth:`TaskWorker.run` and ``TaskWorker.run_async`` create a
    fresh session per call and close it before returning. Their intentional exception
    handling matches task execution: a worker teardown failure marks the result failed
    and clears ``carry_over_products``, as with every failed task result. Shared-memory
    nodes and files written before teardown may already have been committed by the
    worker; the coordinator does not apply carried products for a failed result. An
    existing task or setup failure is preserved with teardown errors attached as notes.
    In a ``with session:`` block, a teardown failure never masks an exception raised
    by the body; it is attached as a note instead.

    ``state`` is a dictionary (also usable with attribute access) unique to the
    session. ``resources`` registers cleanup callbacks and context managers whose
    callbacks run in LIFO order, even when some fail. Use these objects instead of
    module globals to share state and resources between hooks and tasks: worker plugin
    modules and plugin objects discovered through entry points are process-global and
    may be shared by sessions in the same process.

    Sessions own live plugin managers and resources and cannot be pickled; serialize
    :class:`~pytask.TaskWorker` and create the session inside the worker. Inject a
    plugin manager with ``plugin_manager`` to supply test plugins; otherwise a fresh
    worker-local manager is built from cached entry-point discovery. ``hook_modules``
    names modules (for example from ``hook_module`` configuration or
    ``--hook-module``) to import and register before worker setup runs; they must be
    importable in the worker process.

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
            plugin_manager = get_worker_plugin_manager()
        else:
            _prepare_plugin_manager(plugin_manager)
        self.plugin_manager = plugin_manager
        worker_modules = tuple(getattr(worker, "hook_modules", ()))
        extra_modules = tuple(hook_modules) if hook_modules is not None else ()
        self.hook_modules = tuple(dict.fromkeys((*worker_modules, *extra_modules)))
        self.state: dict[str, Any] = _WorkerState()
        self.resources = WorkerResources()
        self._gate = threading.Lock()
        self._state_lock = threading.Lock()
        self._gate_owner: int | None = None
        self._close_requested = False
        self._started = False
        self._closed = False
        self._setup_failed = False
        self._setup_error: BaseException | None = None
        self._setup_traceback: TracebackType | None = None
        self._setup_exc_info: Any = None

    @property
    def pm(self) -> PluginManager:
        """Alias for :attr:`plugin_manager`."""
        return self.plugin_manager

    @property
    def hook(self) -> HookRelay:
        """Hook relay of this session's worker-local plugin manager."""
        return self.plugin_manager.hook

    @property
    def started(self) -> bool:
        """Whether setup has been attempted."""
        return self._started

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

    @property
    def setup_exc_info(self) -> Any:
        """Cached setup exception info using the worker's traceback mode."""
        return self._setup_exc_info

    def __reduce__(self) -> NoReturn:
        msg = (
            "WorkerSession owns worker-local plugin state and resources and cannot "
            "be pickled. Serialize TaskWorker and create a session in the worker."
        )
        raise TypeError(msg)

    def _acquire_gate_sync(self) -> None:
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

    def _release_gate(self) -> None:
        with self._state_lock:
            self._gate_owner = None
        self._gate.release()

    @contextmanager
    def _operation(self) -> Generator[None, None, None]:
        self._acquire_gate_sync()
        try:
            yield
        finally:
            self._release_gate()

    def start(self) -> Self:
        """Run worker setup hooks once; return the session.

        Raises the original setup exception on failure and caches it, so later calls
        raise the same error without retrying setup.

        """
        __tracebackhide__ = True
        with self._operation():
            self._start_locked()
        return self

    def _start_locked(self) -> Self:
        __tracebackhide__ = True
        if self.closing:
            msg = "Cannot start a closed WorkerSession."
            raise RuntimeError(msg)
        if self._started:
            if self._setup_error is not None:
                raise self._setup_error.with_traceback(self._setup_traceback)
            return self
        self._started = True
        try:
            self._load_hook_modules()
            self.hook.pytask_worker_setup(session=self)
        except BaseException as error:
            self._setup_failed = True
            self._setup_error = error
            self._setup_traceback = error.__traceback__
            try:
                self._setup_exc_info = self.worker._make_exc_info(error)
            except BaseException:  # noqa: BLE001
                self._setup_exc_info = (type(error), error, error.__traceback__)
            raise
        return self

    def _load_hook_modules(self) -> None:
        if not self.hook_modules:
            return
        existing = set(self.plugin_manager.get_plugins())
        for module_name in self.hook_modules:
            if module_name.endswith(".py"):
                module = import_path(Path(module_name).resolve(), Path.cwd())
            else:
                module = importlib.import_module(module_name)
            if module not in existing:
                self.plugin_manager.register(module)
                existing.add(module)

    def close(self) -> None:
        """Run worker teardown hooks and resource cleanup once.

        Raises a single failure directly and aggregates multiple failures in a
        :class:`BaseExceptionGroup`. Repeated calls are no-ops. A concurrent close
        waits for the first close to finish and does not repeat teardown.

        """
        errors = self._close()
        if errors:
            msg = "Errors during worker teardown"
            raise combine_worker_errors(msg, errors)

    def _close(self) -> list[BaseException]:
        """Close once and return every teardown or cleanup failure."""
        with self._state_lock:
            self._close_requested = True
        with self._operation():
            return self._close_locked()

    def _close_locked(self) -> list[BaseException]:
        """Run teardown under the operation lock at most once."""
        with self._state_lock:
            if self._closed:
                return []
            self._close_requested = True
            self._closed = True
        errors: list[BaseException] = []
        if self._started:
            try:
                errors.extend(
                    _call_all_hookimpls(
                        self.plugin_manager,
                        "pytask_worker_teardown",
                        {"session": self},
                    )
                )
            except BaseException as error:  # noqa: BLE001
                errors.append(error)
        try:
            errors.extend(self.resources._close_errors())
        except BaseException as error:  # noqa: BLE001
            errors.append(error)
        return errors

    def __enter__(self) -> Self:
        __tracebackhide__ = True
        with self._operation():
            try:
                self._start_locked()
            except BaseException as error:
                for close_error in self._close_locked():
                    add_worker_error_note(
                        error,
                        "Additional worker teardown error: "
                        f"{format_worker_error(close_error)}",
                    )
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
            for error in errors:
                add_worker_error_note(
                    exc_value,
                    f"Additional worker teardown error: {format_worker_error(error)}",
                )
        return False

    def _ensure_usable(self) -> None:
        if self.closing:
            msg = "Cannot use a closed WorkerSession."
            raise RuntimeError(msg)

    def _ensure_started_locked(self) -> bool:
        """Start if needed under the operation lock; return setup success."""
        if not self._started:
            try:
                self._start_locked()
            except BaseException as error:
                if self._setup_error is not error:
                    raise
        return not self._setup_failed

    def _setup_failure_result(self) -> TaskResult:
        assert self._setup_exc_info is not None
        return TaskResult(
            carry_over_products=None,
            warning_reports=[],
            exc_info=self._setup_exc_info,
            stdout="",
            stderr="",
        )

    def _call_task_setup(self, task: PTask) -> None:
        self.hook.pytask_worker_task_setup(session=self, task=task)

    def _call_task_teardown(
        self, task: PTask, result: TaskResult
    ) -> list[BaseException]:
        return _call_all_hookimpls(
            self.plugin_manager,
            "pytask_worker_task_teardown",
            {"session": self, "task": task, "result": result},
        )

    def run(
        self,
        task: PTask,
        *,
        capture_manager: CaptureManager | None = None,
    ) -> TaskResult:
        """Run one task on the calling thread inside this session."""
        __tracebackhide__ = True
        self._ensure_usable()
        with self._operation():
            self._ensure_usable()
            if not self._ensure_started_locked():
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
            if not self._ensure_started_locked():
                return self._setup_failure_result()
            with (
                self.worker._execution_context() as result,
                self.worker._warnings(task, result),
            ):
                await self.worker._execute_task_async(self, task, result)
            return result
        finally:
            self._release_gate()
