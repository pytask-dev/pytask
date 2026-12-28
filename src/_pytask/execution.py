"""Experimental synchronous execution loop shared by all execution backends."""

from __future__ import annotations

import inspect
import sys
import time
from contextlib import ExitStack
from threading import Condition
from typing import TYPE_CHECKING

from _pytask.exceptions import ExecutionStateUnknownError
from _pytask.execute import decide_task
from _pytask.executors import COORDINATOR
from _pytask.executors import SINGLE_SLOT
from _pytask.executors import SequentialExecutor
from _pytask.explain import TaskExplanation
from _pytask.node_protocols import PTask
from _pytask.provisional import run_generator
from _pytask.reports import ExecutionReport
from _pytask.task_result import apply_task_products
from _pytask.traceback import remove_traceback_from_exc_info
from _pytask.warnings_utils import catch_configured_warnings
from _pytask.warnings_utils import context_aware_warnings
from _pytask.worker_logging import session_logs

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Future

    from _pytask.executors import Executor
    from _pytask.logging import LoggingManager
    from _pytask.scheduler import PScheduler
    from _pytask.session import Session
    from _pytask.task_result import TaskResult


def _accepts_capacity_notifications(factory: Callable[..., Executor]) -> bool:
    """Keep factories without an explicit callback parameter compatible."""
    try:
        parameter = inspect.signature(factory).parameters.get("notify_capacity_changed")
    except (TypeError, ValueError):
        return False
    return parameter is not None and parameter.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


class CoordinatorInbox:
    """Collect completions and coalesce notifications for a single consumer."""

    def __init__(self) -> None:
        self._condition = Condition()
        self._completed: list[Future[TaskResult]] = []
        self._schedule = True
        self._logs = False

    def complete(self, future: Future[TaskResult]) -> None:
        with self._condition:
            self._completed.append(future)
            self._condition.notify()

    def capacity_changed(self) -> None:
        with self._condition:
            self._schedule = True
            self._condition.notify()

    def logs_ready(self) -> None:
        with self._condition:
            self._logs = True
            self._condition.notify()

    def has_completions(self) -> bool:
        with self._condition:
            return bool(self._completed)

    def _wait(self) -> None:
        self._condition.wait_for(
            lambda: self._completed or self._schedule or self._logs
        )

    def receive(self) -> tuple[list[Future[TaskResult]], bool, bool]:
        """Take one snapshot. Producers can publish while the loop processes it."""
        with self._condition:
            if not (self._completed or self._schedule or self._logs):
                self._wait()
            completed, self._completed = self._completed, []
            schedule, self._schedule = self._schedule, False
            logs, self._logs = self._logs, False
            return completed, schedule or bool(completed), logs


class ExecutionLoop:
    """Own task lifecycle and dependency release on the coordinator thread."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.inbox = CoordinatorInbox()
        self.live_logs: LoggingManager | None = None
        self.pending: dict[Future[TaskResult], tuple[PTask, float]] = {}
        self.executors: dict[str, Executor] = {}

    @property
    def queue(self) -> PScheduler:
        """Generators and provisional nodes can replace the dependency queue."""
        assert self.session.scheduler is not None
        return self.session.scheduler

    def run(self) -> None:
        """Fill free slots, then wait for a completion without polling workers."""
        config = self.session.config
        with ExitStack() as stack:
            if "pm" in config and (logs := config["pm"].get_plugin("loggingmanager")):
                stack.enter_context(session_logs(logs))
                if logs.live_log_handler is not None:
                    self.live_logs = logs
                    stack.enter_context(logs.wake_on_log(self.inbox.logs_ready))
            if config.get("_shared_capture") and not (
                config["dry_run"] or config["explain"]
            ):
                manager = config["pm"].get_plugin("capturemanager")
                stack.enter_context(manager.shared_execution())
                if not config["disable_warnings"] and not context_aware_warnings():
                    stack.enter_context(catch_configured_warnings(config, record=False))
            # Shutdown and reconciliation must finish before restoring shared streams.
            self._run()

    def _run(self) -> None:
        try:
            config = self.session.config
            for name, factory in config["_executor_factories"].items():
                # Adapters are cheap. Only submit may provision a worker pool.
                if config["dry_run"] or config["explain"]:
                    self.executors[name] = SequentialExecutor(self.session)
                elif _accepts_capacity_notifications(factory):
                    self.executors[name] = factory(
                        self.session,
                        notify_capacity_changed=self.inbox.capacity_changed,
                    )
                else:
                    self.executors[name] = factory(self.session)
            self._schedule()
        except BaseException as error:
            self._shutdown(error)
            raise
        else:
            self._shutdown()

    def _schedule(self) -> None:
        while self.queue.is_active() and not self.session.should_stop:
            completed, schedule, logs = self.inbox.receive()
            for future in completed:
                self._finish(future)
            if logs and self.live_logs is not None:
                self.live_logs.drain(limit=100)
            if not schedule or self.session.should_stop or not self.queue.is_active():
                continue
            self._dispatch_ready()

    def _dispatch_ready(self) -> None:
        scheduler = self.queue
        capacities = {
            name: executor.capacity() for name, executor in self.executors.items()
        }
        # Generators finish inline, independently of executor availability.
        capacities[COORDINATOR] = SINGLE_SLOT
        if self.inbox.has_completions():
            return
        for signature in scheduler.get_ready(capacities):
            task = self.session.dag.nodes[signature]
            assert isinstance(task, PTask)
            self._dispatch(task)
            if (
                self.session.should_stop
                or self.queue is not scheduler
                or self.inbox.has_completions()
            ):
                break

        # Never advance an iterator tied to a replaced DAG. Generated
        # work may be ready even when no future has completed.
        if self.queue is not scheduler:
            self.inbox.capacity_changed()
            return
        if self.session.should_stop or not scheduler.is_active():
            return
        if not self.pending:
            msg = "No worker can accept a ready task and no work is pending."
            raise RuntimeError(msg)

    def _shutdown(self, primary: BaseException | None = None) -> None:
        """Request cancellation everywhere before any adapter starts waiting."""
        errors: list[BaseException] = []
        # A normal build has no pending work. An early stop or exception can
        # leave futures from several executors in flight.
        for future, (task, _) in self.pending.items():
            if not future.done():
                try:
                    future.cancel()
                except BaseException as error:  # noqa: BLE001
                    error.add_note(f"While cancelling {task.name!r}")
                    errors.append(error)

        for name, executor in reversed(self.executors.items()):
            try:
                executor.shutdown()
            except BaseException as error:  # noqa: BLE001
                error.add_note(f"While shutting down executor {name!r}")
                errors.append(error)

        self._reconcile(errors)
        if errors:
            if primary is None:
                msg = "Errors during execution cleanup"
                raise BaseExceptionGroup(msg, errors)
            for error in errors:
                primary.add_note(f"Additional cleanup error: {error!r}")

    def _reconcile(self, errors: list[BaseException]) -> None:
        # A worker may have finished during shutdown despite cancellation.
        for future in list(self.pending):
            if future.cancelled():
                del self.pending[future]
            elif future.done():
                try:
                    self._finish(future)
                except BaseException as error:  # noqa: BLE001
                    errors.append(error)
            else:
                task, _ = self.pending[future]
                msg = (
                    f"Task {task.name!r} may still be running after executor shutdown."
                )
                errors.append(ExecutionStateUnknownError(msg))

    def _dispatch(self, task: PTask) -> None:
        """Decide before opening a pool. Run generators on the coordinator."""
        session = self.session
        if session.config["explain"]:
            task.attributes["explanation"] = TaskExplanation(reasons=[])
        session.hook.pytask_execute_task_log_start(session=session, task=task)
        try:
            decide_task(session, task)
            session.hook.pytask_execute_task_setup(session=session, task=task)
            start = time.perf_counter()
            route = task.attributes["_executor"]
            if route == COORDINATOR:
                future = run_generator(session, task, SequentialExecutor(session))
            else:
                future = self.executors[route].submit(task)
        except BaseException:  # noqa: BLE001
            self._record(ExecutionReport.from_task_and_exception(task, sys.exc_info()))
        else:
            self.pending[future] = (task, start)
            if future.done():
                self._finish(future)
            else:
                future.add_done_callback(self.inbox.complete)

    def _finish(self, future: Future[TaskResult]) -> None:
        """Apply transferred products and run teardown only on success."""
        task, start = self.pending.pop(future)
        task.attributes["elapsed"] = time.perf_counter() - start
        try:
            result = future.result()
            self._record_worker_output(task, result)
            if result.exc_info is not None:
                report = result.failure_report(task)
            else:
                apply_task_products(task, result.carry_over_products)
                self.session.hook.pytask_execute_task_teardown(
                    session=self.session, task=task
                )
                report = ExecutionReport.from_task(task)
        except BaseException:  # noqa: BLE001
            report = ExecutionReport.from_task_and_exception(task, sys.exc_info())
        self._record(report)

    def _record_worker_output(self, task: PTask, result: TaskResult) -> None:
        """Publish diagnostics for failed and successful calls before teardown."""
        if result.duration is not None:
            task.attributes["duration"] = result.duration
        if result.logs:
            try:
                self.session.config["pm"].get_plugin("loggingmanager").replay(
                    task, "call", result.logs
                )
            except Exception as error:  # noqa: BLE001
                # A plugin may supply its own logging manager.
                task.report_sections.append(
                    ("call", "log", f"Log replay failed ({type(error).__name__})")
                )
        self.session.warnings.extend(result.warning_reports)
        if result.stdout:
            task.report_sections.append(("call", "stdout", result.stdout))
        if result.stderr:
            task.report_sections.append(("call", "stderr", result.stderr))

    def _record(self, report: ExecutionReport) -> None:
        """Publish the processed outcome before releasing dependents."""
        session = self.session
        # Stop before report hooks and queue.done can release exclusive claims.
        if report.exc_info and isinstance(
            report.exc_info[1], ExecutionStateUnknownError
        ):
            session.should_stop = True
        if report.exc_info and isinstance(report.exc_info[1], KeyboardInterrupt):
            session.should_stop = True
            report.exc_info = remove_traceback_from_exc_info(report.exc_info)
        session.hook.pytask_execute_task_process_report(session=session, report=report)
        session.hook.pytask_execute_task_log_end(
            session=session, task=report.task, report=report
        )
        session.execution_reports.append(report)
        self.queue.done(report.task.signature)
