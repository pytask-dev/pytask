"""Run a single experimental task without coordinator state."""

from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from typing import TYPE_CHECKING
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

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Generator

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

    Shared-memory workers save directly into the original Python nodes.
    Other workers extract filtered Rich frames before leaving the worker.
    """

    shared_memory: bool = False
    show_locals: bool = False
    exclusive_process: bool = True
    capture: CaptureMethod = CaptureMethod.NO
    filterwarnings: tuple[str, ...] = ()
    disable_warnings: bool = False
    log_level: int | None = None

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
                info = (type(error), error, error.__traceback__)
                if self.shared_memory:
                    result.exc_info = info
                else:
                    trace = Traceback(info, show_locals=self.show_locals).extract()
                    result.exc_info = (type(error), error, trace)
        result.stdout, result.stderr = output.out, output.err
        if self.shared_memory:
            result.carry_over_products = None

    def run(
        self,
        task: PTask,
        *,
        capture_manager: CaptureManager | None = None,
    ) -> TaskResult:
        """Load, invoke and save on the calling thread."""
        __tracebackhide__ = True
        with (
            self._execution_context(capture_manager) as result,
            self._warnings(task, result),
        ):
            kwargs = load_task_arguments(task)
            out = invoke_task(task, kwargs)
            result.carry_over_products = collect_task_products(task, out)
        return result

    async def run_async(self, task: PTask) -> TaskResult:
        """Run on an existing event loop, keeping blocking I/O off it."""
        __tracebackhide__ = True
        with self._execution_context() as result, self._warnings(task, result):
            kwargs = await _offload(lambda: load_task_arguments(task))
            out = await invoke_task_async(task, kwargs)
            result.carry_over_products = await _offload(
                lambda: collect_task_products(task, out), saving=True
            )
        return result
