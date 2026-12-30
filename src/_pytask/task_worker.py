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
from _pytask.worker_session import add_worker_error_notes
from _pytask.worker_session import combine_worker_errors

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


@dataclass(frozen=True)
class TaskWorker:
    """Serializable call policy for experimental executors.

    :meth:`run` and :meth:`run_async` use a fresh short-lived
    :class:`~pytask.WorkerSession`; reuse one from :meth:`session` for persistent
    state, hooks and resources::

        with worker.session() as session:
            session.run(task_a)
            await session.run_async(task_b)

    Workers stay pickle-safe because sessions are created in the worker.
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
        """Create an independent worker-local lifecycle session."""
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
        teardown_error = session._call_task_teardown(task, result)
        if uncaught is not None:
            if teardown_error is not None:
                add_worker_error_notes(uncaught, [teardown_error], "task teardown")
            raise uncaught
        if teardown_error is None:
            return
        if body_error is not None:
            add_worker_error_notes(body_error, [teardown_error], "task teardown")
            result.exc_info = self._make_exc_info(body_error)
            return
        result.carry_over_products = None
        result.exc_info = self._make_exc_info(teardown_error)

    def _classify_task_error(
        self, result: TaskResult, error: BaseException
    ) -> tuple[BaseException | None, BaseException | None]:
        result.exc_info = self._make_exc_info(error)
        if isinstance(error, (Exception, KeyboardInterrupt, SystemExit)):
            return error, None
        return None, error

    def _execute_task_sync(
        self, session: WorkerSession, task: PTask, result: TaskResult
    ) -> None:
        body_error = uncaught = None
        try:
            session._call_task_setup(task)
            kwargs = load_task_arguments(task)
            out = invoke_task(task, kwargs)
            result.carry_over_products = collect_task_products(task, out)
        except BaseException as error:  # noqa: BLE001
            body_error, uncaught = self._classify_task_error(result, error)
        self._finish_task_teardown(
            session, task, result, body_error=body_error, uncaught=uncaught
        )

    async def _execute_task_async(
        self, session: WorkerSession, task: PTask, result: TaskResult
    ) -> None:
        body_error = uncaught = None
        try:
            session._call_task_setup(task)
            kwargs = await _offload(lambda: load_task_arguments(task))
            out = await invoke_task_async(task, kwargs)
            result.carry_over_products = await _offload(
                lambda: collect_task_products(task, out), saving=True
            )
        except BaseException as error:  # noqa: BLE001
            body_error, uncaught = self._classify_task_error(result, error)
        self._finish_task_teardown(
            session, task, result, body_error=body_error, uncaught=uncaught
        )

    @contextmanager
    def _short_lived_session(
        self,
        result: TaskResult,
        plugin_manager: PluginManager | None,
        hook_modules: Iterable[str] | None,
    ) -> Generator[WorkerSession, None, None]:
        session = self.session(plugin_manager, hook_modules=hook_modules)
        try:
            yield session.start()
        except BaseException as error:
            add_worker_error_notes(error, session._close(), "teardown")
            raise
        errors = session._close()
        if not errors:
            return
        if result.exc_info is not None:
            original = result.exc_info[1]
            add_worker_error_notes(original, errors, "teardown")
            result.exc_info = self._make_exc_info(original)
            return
        result.carry_over_products = None
        result.exc_info = self._make_exc_info(
            combine_worker_errors("Errors during worker teardown", errors)
        )

    def run(
        self,
        task: PTask,
        *,
        capture_manager: CaptureManager | None = None,
        plugin_manager: PluginManager | None = None,
        hook_modules: Iterable[str] | None = None,
    ) -> TaskResult:
        """Load, invoke and save on the calling thread using a fresh session."""
        __tracebackhide__ = True
        with (
            self._execution_context(capture_manager) as result,
            self._warnings(task, result),
            self._short_lived_session(result, plugin_manager, hook_modules) as session,
        ):
            self._execute_task_sync(session, task, result)
        return result

    async def run_async(
        self,
        task: PTask,
        *,
        plugin_manager: PluginManager | None = None,
        hook_modules: Iterable[str] | None = None,
    ) -> TaskResult:
        """Run on an existing event loop using a fresh session."""
        __tracebackhide__ = True
        with (
            self._execution_context() as result,
            self._warnings(task, result),
            self._short_lived_session(result, plugin_manager, hook_modules) as session,
        ):
            await self._execute_task_async(session, task, result)
        return result
