"""Experimental synchronous scheduler shared by all execution backends."""

from __future__ import annotations

import sys
from concurrent.futures import FIRST_COMPLETED
from concurrent.futures import wait
from typing import TYPE_CHECKING

from _pytask.execute import decide_task
from _pytask.executors import SequentialExecutor
from _pytask.explain import TaskExplanation
from _pytask.node_protocols import PTask
from _pytask.reports import ExecutionReport
from _pytask.task_result import apply_task_products
from _pytask.traceback import remove_traceback_from_exc_info
from _pytask.typing import is_task_generator

if TYPE_CHECKING:
    from concurrent.futures import Future

    from _pytask.executors import Executor
    from _pytask.scheduler import PScheduler
    from _pytask.session import Session
    from _pytask.task_result import TaskResult


class Scheduler:
    """Own task lifecycle and dependency release on the coordinator thread."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.pending: dict[Future[TaskResult], PTask] = {}
        self.executor: Executor | None = None
        self._available: int | None = None

    @property
    def queue(self) -> PScheduler:
        """Generators and provisional nodes can replace the dependency queue."""
        assert self.session.scheduler is not None
        return self.session.scheduler

    def run(self) -> None:
        """Fill free slots, then wait for a completion without polling workers."""
        try:
            while self.queue.is_active() and not self.session.should_stop:
                self._schedule_ready()
                if self.session.should_stop or not self.queue.is_active():
                    break
                if not self.pending:
                    msg = "No worker can accept a ready task and no work is pending."
                    raise RuntimeError(msg)
                done, _ = wait(self.pending, return_when=FIRST_COMPLETED)
                for future in done:
                    self._finish(future)
        finally:
            self._shutdown()

    def _shutdown(self) -> None:
        if self.executor is None:
            return
        cancel = self.session.should_stop or bool(self.pending)
        try:
            self.executor.shutdown(cancel=cancel)
        finally:
            # Preserve results of tasks which finished while draining.
            for future in list(self.pending):
                if future.done() and not future.cancelled():
                    self._finish(future)

    def _schedule_ready(self) -> None:
        """Claim in priority order, taking one capacity snapshot per pass."""
        if self.executor is not None:
            self._available = self.executor.capacity().available.n_workers
        while not self.session.should_stop and self._available != 0:
            ready = self.queue.get_ready()
            if not ready:
                break
            task = self.session.dag.nodes[ready[0]]
            assert isinstance(task, PTask)
            future = self._dispatch(task)
            if future is None:
                continue
            self.pending[future] = task
            if future.done():
                # Inline completion leaves the slot available for the next task.
                self._finish(future)
            elif self._available is not None:
                self._available -= 1

    def _get_executor(self) -> Executor:
        if self.executor is None:
            self.executor = self.session.config["_executor_factory"](self.session)
            self._available = self.executor.capacity().available.n_workers
            if not self._available:
                self.session.should_stop = True
                msg = "The executor has no available workers at startup."
                raise RuntimeError(msg)
        return self.executor

    def _dispatch(self, task: PTask) -> Future[TaskResult] | None:
        """Decide before opening a pool. Run generators on the coordinator."""
        session = self.session
        if session.config["explain"]:
            task.attributes["explanation"] = TaskExplanation(reasons=[])
        session.hook.pytask_execute_task_log_start(session=session, task=task)
        try:
            decide_task(session, task)
            if is_task_generator(task):
                executor = SequentialExecutor(session)
            else:
                executor = self._get_executor()
            session.hook.pytask_execute_task_setup(session=session, task=task)
            return executor.submit(task)
        except BaseException:  # noqa: BLE001
            self._record(self._failure(task))
            return None

    def _finish(self, future: Future[TaskResult]) -> None:
        """Apply transferred products and run teardown only on success."""
        task = self.pending.pop(future)
        try:
            result = future.result()
            self.session.warnings.extend(result.warning_reports)
            if result.stdout:
                task.report_sections.append(("call", "stdout", result.stdout))
            if result.stderr:
                task.report_sections.append(("call", "stderr", result.stderr))
            if result.exc_info is not None:
                report = result.failure_report(task)
            else:
                apply_task_products(task, result.carry_over_products)
                self.session.hook.pytask_execute_task_teardown(
                    session=self.session, task=task
                )
                report = ExecutionReport.from_task(task)
        except BaseException:  # noqa: BLE001
            report = self._failure(task)
        self._record(report)

    def _failure(self, task: PTask) -> ExecutionReport:
        """Keep interrupts distinct from ordinary task failures."""
        info = sys.exc_info()
        if isinstance(info[1], KeyboardInterrupt):
            self.session.should_stop = True
            info = remove_traceback_from_exc_info(info)
        return ExecutionReport.from_task_and_exception(task, info)

    def _record(self, report: ExecutionReport) -> None:
        """Publish the processed outcome before releasing dependents."""
        session = self.session
        session.hook.pytask_execute_task_process_report(session=session, report=report)
        session.hook.pytask_execute_task_log_end(
            session=session, task=report.task, report=report
        )
        session.execution_reports.append(report)
        self.queue.done(report.task.signature)
