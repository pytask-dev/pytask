"""Run an experimental task without coordinator state."""

from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any
from typing import TypeVar

from _pytask.capture import CaptureManager
from _pytask.capture_utils import CaptureMethod
from _pytask.execute_utils import invoke_task
from _pytask.execute_utils import invoke_task_async
from _pytask.execute_utils import load_task_arguments
from _pytask.task_result import TaskResult
from _pytask.task_result import collect_task_products
from _pytask.traceback import Traceback
from _pytask.warnings_utils import capture_task_warnings
from _pytask.worker_logging import capture_logs
from _pytask.worker_session import WorkerSession
from _pytask.worker_session import add_worker_error_note
from _pytask.worker_session import combine_worker_errors
from _pytask.worker_session import format_worker_error

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Generator
    from collections.abc import Iterable

    from pluggy import PluginManager

    from _pytask.node_protocols import PTask


T = TypeVar("T")


async def _offload(function: Callable[[], T], *, saving: bool = False) -> T:
    """Drain blocking node I/O before releasing a cancelled call's resources."""
    # A child Task re-raises KeyboardInterrupt and SystemExit on the shared loop.
    io = asyncio.get_running_loop().run_in_executor(None, copy_context().run, function)
    try:
        return await asyncio.shield(io)
    except asyncio.CancelledError:
        while not io.done():
            try:
                await asyncio.shield(io)
            except asyncio.CancelledError:
                continue
        # A cancelled load must not start a task. A write that finished still
        # needs teardown and reporting, including any error from the writer.
        outcome = io.result()
        if saving:
            return outcome
        raise


def _apply_short_lived_teardown(
    worker: TaskWorker,
    result: TaskResult,
    errors: list[BaseException],
) -> None:
    """Surface short-lived session teardown errors on its task result.

    A teardown failure marks an otherwise successful task failed and clears
    ``carry_over_products`` so failed results never carry products. An existing
    setup or task failure is preserved and annotated with teardown errors instead.
    Shared-memory writes and files saved before teardown may already be committed.

    """
    if not errors:
        return
    if result.exc_info is not None:
        original = result.exc_info[1]
        for error in errors:
            add_worker_error_note(
                original,
                f"Additional worker teardown error: {format_worker_error(error)}",
            )
        result.exc_info = worker._make_exc_info(original)
        return
    combined = combine_worker_errors("Errors during worker teardown", errors)
    result.carry_over_products = None
    result.exc_info = worker._make_exc_info(combined)


@dataclass(frozen=True)
class TaskWorker:
    """Serializable call policy for experimental executors.

    Shared-memory workers save directly into the original Python nodes.
    Other workers extract filtered Rich frames before leaving the worker.

    Workers remain pickle-safe and can run tasks through :meth:`run` and
    :meth:`run_async` without managing a lifecycle. Those methods create a
    short-lived :class:`~pytask.WorkerSession` for each call. For persistent worker
    state, hooks and resources, create one session with :meth:`session` and reuse it
    for multiple tasks::

        with worker.session() as session:
            session.run(task_a)
            await session.run_async(task_b)

    ``hook_modules`` lists module names imported and registered in the worker before
    worker setup hooks run. Configured ``hook_module`` values are propagated here;
    modules must be importable in the worker process.

    """

    shared_memory: bool = False
    show_locals: bool = False
    exclusive_process: bool = True
    capture: CaptureMethod = CaptureMethod.NO
    filterwarnings: tuple[str, ...] = ()
    disable_warnings: bool = False
    log_level: int | None = None
    hook_modules: tuple[str, ...] = ()

    def __setstate__(self, state: dict[str, Any]) -> None:
        """Restore workers pickled before ``hook_modules`` existed."""
        state = {"hook_modules": (), **state}
        for name, value in state.items():
            object.__setattr__(self, name, value)

    def session(
        self,
        plugin_manager: PluginManager | None = None,
        *,
        hook_modules: Iterable[str] | None = None,
    ) -> WorkerSession:
        """Create an independent worker-local lifecycle session.

        Parameters
        ----------
        plugin_manager
            Optional plugin manager for worker hooks. By default a fresh manager is
            built locally from installed pytask entry points and pytask's hook
            specifications. The manager is not serialized with the worker.
        hook_modules
            Additional module names to import and register for this session before
            worker setup hooks run.

        """
        return WorkerSession(self, plugin_manager, hook_modules=hook_modules)

    @contextmanager
    def _warnings(self, task: PTask, result: TaskResult) -> Generator[None, None, None]:
        if self.disable_warnings:
            yield
            return
        with capture_task_warnings(
            task,
            self.filterwarnings,
            result.warning_reports,
            exclusive_process=self.exclusive_process,
        ):
            yield

    def _make_exc_info(
        self, error: BaseException
    ) -> tuple[type[BaseException], BaseException, Any]:
        """Store raw tracebacks for shared memory and filtered Rich traces otherwise."""
        info = (type(error), error, error.__traceback__)
        if self.shared_memory:
            return info
        trace = Traceback(info, show_locals=self.show_locals).extract()
        return (type(error), error, trace)

    @contextmanager
    def _execution_context(
        self, manager: CaptureManager | None = None
    ) -> Generator[TaskResult, None, None]:
        result = TaskResult(
            carry_over_products=None,
            warning_reports=[],
            exc_info=None,
            stdout="",
            stderr="",
        )
        manager = manager or CaptureManager(
            self.capture, shared=not self.exclusive_process
        )
        with (
            manager.capture() as output,
            capture_logs(
                result.logs,
                self.log_level,
                local=self.shared_memory,
                exclusive=self.exclusive_process,
            ),
        ):
            try:
                start = time.perf_counter()
                try:
                    yield result
                finally:
                    result.duration = time.perf_counter() - start
            except (Exception, KeyboardInterrupt, SystemExit) as error:  # noqa: BLE001
                result.exc_info = self._make_exc_info(error)
        result.stdout, result.stderr = output.out, output.err
        if self.shared_memory:
            result.carry_over_products = None

    def _finish_task_teardown(
        self,
        session: WorkerSession,
        task: PTask,
        result: TaskResult,
        *,
        body_error: BaseException | None,
        uncaught: BaseException | None,
    ) -> None:
        teardown_errors = session._call_task_teardown(task, result)
        if uncaught is not None:
            for error in teardown_errors:
                add_worker_error_note(
                    uncaught,
                    f"Additional worker task teardown error: "
                    f"{format_worker_error(error)}",
                )
            raise uncaught
        if not teardown_errors:
            return
        if body_error is None:
            result.carry_over_products = None
            combined = combine_worker_errors(
                "Errors during worker task teardown", teardown_errors
            )
            result.exc_info = self._make_exc_info(combined)
            return
        for error in teardown_errors:
            add_worker_error_note(
                body_error,
                f"Additional worker task teardown error: {format_worker_error(error)}",
            )
        result.exc_info = self._make_exc_info(body_error)

    def _execute_task_sync(
        self, session: WorkerSession, task: PTask, result: TaskResult
    ) -> None:
        body_error: BaseException | None = None
        uncaught: BaseException | None = None
        try:
            session._call_task_setup(task)
            kwargs = load_task_arguments(task)
            out = invoke_task(task, kwargs)
            result.carry_over_products = collect_task_products(task, out)
        except (Exception, KeyboardInterrupt, SystemExit) as error:  # noqa: BLE001
            body_error = error
            result.exc_info = self._make_exc_info(error)
        except BaseException as error:  # noqa: BLE001
            uncaught = error
            result.exc_info = self._make_exc_info(error)
        self._finish_task_teardown(
            session,
            task,
            result,
            body_error=body_error,
            uncaught=uncaught,
        )

    async def _execute_task_async(
        self, session: WorkerSession, task: PTask, result: TaskResult
    ) -> None:
        body_error: BaseException | None = None
        uncaught: BaseException | None = None
        try:
            session._call_task_setup(task)
            kwargs = await _offload(lambda: load_task_arguments(task))
            out = await invoke_task_async(task, kwargs)
            result.carry_over_products = await _offload(
                lambda: collect_task_products(task, out), saving=True
            )
        except (Exception, KeyboardInterrupt, SystemExit) as error:  # noqa: BLE001
            body_error = error
            result.exc_info = self._make_exc_info(error)
        except BaseException as error:  # noqa: BLE001
            uncaught = error
            result.exc_info = self._make_exc_info(error)
        self._finish_task_teardown(
            session,
            task,
            result,
            body_error=body_error,
            uncaught=uncaught,
        )

    def run(
        self,
        task: PTask,
        *,
        capture_manager: CaptureManager | None = None,
        plugin_manager: PluginManager | None = None,
        hook_modules: Iterable[str] | None = None,
    ) -> TaskResult:
        """Load, invoke and save on the calling thread using a short-lived session.

        Worker hooks and resources run in a fresh session around this call. Pass
        ``plugin_manager`` to inject a worker-local plugin manager. For a persistent
        lifecycle, use :meth:`session` instead.

        """
        __tracebackhide__ = True
        session = self.session(plugin_manager, hook_modules=hook_modules)
        with (
            self._execution_context(capture_manager) as result,
            self._warnings(task, result),
        ):
            try:
                session.start()
                if session.setup_error is None:
                    self._execute_task_sync(session, task, result)
            except BaseException as error:
                for close_error in session._close():
                    add_worker_error_note(
                        error,
                        f"Additional worker teardown error: "
                        f"{format_worker_error(close_error)}",
                    )
                raise
            else:
                _apply_short_lived_teardown(self, result, session._close())
        return result

    async def run_async(
        self,
        task: PTask,
        *,
        plugin_manager: PluginManager | None = None,
        hook_modules: Iterable[str] | None = None,
    ) -> TaskResult:
        """Run on an existing event loop using a short-lived session.

        Blocking node I/O stays off the event loop. Worker hooks are synchronous and
        run on the calling thread. For a persistent lifecycle, use :meth:`session`.

        """
        __tracebackhide__ = True
        session = self.session(plugin_manager, hook_modules=hook_modules)
        with self._execution_context() as result, self._warnings(task, result):
            try:
                session.start()
                if session.setup_error is None:
                    await self._execute_task_async(session, task, result)
            except BaseException as error:
                for close_error in session._close():
                    add_worker_error_note(
                        error,
                        f"Additional worker teardown error: "
                        f"{format_worker_error(close_error)}",
                    )
                raise
            else:
                _apply_short_lived_teardown(self, result, session._close())
        return result
