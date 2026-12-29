"""Own worker-local lifecycle, hooks, state and cleanup resources."""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Generator
from functools import partial
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal
from typing import NoReturn
from typing import Self
from typing import TypeVar
from typing import cast

from _pytask import hookspecs
from _pytask import pluginmanager
from _pytask.task_result import TaskResult

if TYPE_CHECKING:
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
_CAPTURED_EXCEPTIONS = (Exception, KeyboardInterrupt, SystemExit)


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


def _invoke_hookimpl(impl: HookImpl, kwargs: dict[str, Any]) -> None:
    """Call one hook implementation with pluggy's argument selection."""
    args = [kwargs[name] for name in impl.argnames]
    keywords = {name: kwargs[name] for name in impl.kwargnames if name in kwargs}
    function = cast("Callable[..., Any]", impl.function)
    if not (impl.wrapper or impl.hookwrapper):
        if keywords:
            function(*args, **keywords)
        else:
            function(*args)
        return

    generator = cast(
        "Generator[Any, Any, Any]",
        function(*args, **keywords) if keywords else function(*args),
    )
    try:
        next(generator)
        try:
            generator.send(None)
        except StopIteration:
            pass
        else:
            msg = "Worker hook wrapper yielded more than once."
            raise RuntimeError(msg)
    finally:
        generator.close()


def _call_all_hookimpls(
    plugin_manager: PluginManager,
    hook_name: str,
    kwargs: dict[str, Any],
) -> list[BaseException]:
    """Call every implementation in pluggy order, collecting all failures."""
    caller = getattr(plugin_manager.hook, hook_name)
    errors: list[BaseException] = []
    for impl in reversed(caller.get_hookimpls()):
        try:
            _invoke_hookimpl(impl, kwargs)
        except BaseException as error:  # noqa: BLE001
            errors.append(error)
    return errors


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
        """Enter a context manager and register its exit as cleanup."""
        if self._closed:
            msg = "Cannot enter a context manager on closed worker resources."
            raise RuntimeError(msg)
        result = context_manager.__enter__()
        callback = context_manager.__exit__
        self._callbacks.append(lambda: callback(None, None, None))
        return result

    def push(self, exit: Callable[..., object]) -> Callable[..., object]:
        """Register an ``ExitStack``-style cleanup callback.

        The callback receives ``(None, None, None)``. Return values are ignored because
        worker cleanup errors are always surfaced.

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

    ``start()`` and ``close()`` are idempotent. Setup runs once; a failed setup is
    cached and raised again by later ``start()`` calls, while ``run()`` and
    ``run_async()`` return a failed :class:`~pytask.TaskResult` without retrying or
    executing tasks. Closing runs teardown hooks and resources exactly once, in LIFO
    order for resources, and raises a single error or aggregates failures in a
    :class:`BaseExceptionGroup`. Closing a session that was never started only cleans
    resources. A closed session rejects ``start()``, ``run()``, and ``run_async()``
    with :class:`RuntimeError`.

    Short-lived lifecycle: :meth:`TaskWorker.run` and ``TaskWorker.run_async`` create a
    fresh session per call and close it before returning. Their intentional exception
    handling matches task execution: worker teardown failures are surfaced on the
    result while a successful task's ``carry_over_products`` are preserved and an
    existing task or setup failure is preserved with teardown errors attached as
    notes. In a ``with session:`` block, a teardown failure never masks an exception
    raised by the body; it is attached as a note instead.

    ``state`` is a dictionary (also usable with attribute access) unique to the
    session. ``resources`` registers cleanup callbacks and context managers whose
    callbacks run in LIFO order, even when some fail. Use these objects instead of
    module globals to share state and resources between hooks and tasks.

    Sessions own live plugin managers and resources and cannot be pickled; serialize
    :class:`~pytask.TaskWorker` and create the session inside the worker. Inject a
    plugin manager with ``plugin_manager`` to supply test plugins; otherwise a fresh
    worker-local manager is built from cached entry-point discovery.

    """

    def __init__(
        self,
        worker: TaskWorker,
        plugin_manager: PluginManager | None = None,
    ) -> None:
        self.worker = worker
        if plugin_manager is None:
            plugin_manager = get_worker_plugin_manager()
        else:
            caller = getattr(plugin_manager.hook, "pytask_worker_setup", None)
            if caller is None or not caller.has_spec():
                plugin_manager.add_hookspecs(hookspecs)
        self.plugin_manager = plugin_manager
        self.state: dict[str, Any] = _WorkerState()
        self.resources = WorkerResources()
        self._started = False
        self._closed = False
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
    def closed(self) -> bool:
        """Whether the session has been closed."""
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

    def start(self) -> Self:
        """Run worker setup hooks once; return the session.

        Raises the original setup exception on failure and caches it, so later calls
        raise the same error without retrying setup.

        """
        __tracebackhide__ = True
        if self._closed:
            msg = "Cannot start a closed WorkerSession."
            raise RuntimeError(msg)
        if self._started:
            if self._setup_error is not None:
                raise self._setup_error.with_traceback(self._setup_traceback)
            return self
        self._started = True
        try:
            self.hook.pytask_worker_setup(session=self)
        except _CAPTURED_EXCEPTIONS as error:
            self._setup_error = error
            self._setup_traceback = error.__traceback__
            self._setup_exc_info = self.worker._make_exc_info(error)
            raise
        return self

    def close(self) -> None:
        """Run worker teardown hooks and resource cleanup once.

        Raises a single failure directly and aggregates multiple failures in a
        :class:`BaseExceptionGroup`. Repeated calls are no-ops.

        """
        errors = self._close()
        if errors:
            msg = "Errors during worker teardown"
            raise combine_worker_errors(msg, errors)

    def _close(self) -> list[BaseException]:
        """Close once and return every teardown or cleanup failure."""
        if self._closed:
            return []
        self._closed = True
        errors: list[BaseException] = []
        if self._started:
            errors.extend(
                _call_all_hookimpls(
                    self.plugin_manager,
                    "pytask_worker_teardown",
                    {"session": self},
                )
            )
        errors.extend(self.resources._close_errors())
        return errors

    def __enter__(self) -> Self:
        __tracebackhide__ = True
        try:
            self.start()
        except BaseException as error:
            for close_error in self._close():
                add_worker_error_note(
                    error,
                    f"Additional worker teardown error: {format_worker_error(close_error)}",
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
        if self._closed:
            msg = "Cannot use a closed WorkerSession."
            raise RuntimeError(msg)

    def _ensure_started(self) -> bool:
        """Start if needed and return whether setup succeeded."""
        if not self._started:
            try:
                self.start()
            except _CAPTURED_EXCEPTIONS as error:
                if self._setup_error is not error:
                    raise
        return self._setup_exc_info is None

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
        if not self._ensure_started():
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
        if not self._ensure_started():
            return self._setup_failure_result()
        with (
            self.worker._execution_context() as result,
            self.worker._warnings(task, result),
        ):
            await self.worker._execute_task_async(self, task, result)
        return result
