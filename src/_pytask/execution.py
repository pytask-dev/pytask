"""Experimental synchronous execution loop shared by all execution backends."""

from __future__ import annotations

import inspect
import sys
import time
from concurrent.futures import FIRST_COMPLETED
from concurrent.futures import Future
from concurrent.futures import wait
from contextlib import ExitStack
from threading import Lock
from typing import TYPE_CHECKING
from typing import Any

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


class Wakeup:
    """Coalesce log and capacity notifications for one scheduling pass."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._signal: Future[None] | None = None

    def subscribe(self) -> Future[None]:
        """Arm before draining logs or inspecting capacity."""
        with self._lock:
            if self._signal is None:
                self._signal = Future()
            return self._signal

    def notify(self) -> None:
        """Wake at most once until the coordinator subscribes again."""
        with self._lock:
            signal, self._signal = self._signal, None
        if signal is not None:
            signal.set_result(None)

    def close(self) -> None:
        """Ignore late notifications after the coordinator stops waiting."""
        with self._lock:
            self._signal = None


class ExecutionLoop:
    """Own task lifecycle and dependency release on the coordinator thread."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.wakeup = Wakeup()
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
            stack.callback(self.wakeup.close)
            if "pm" in config and (logs := config["pm"].get_plugin("loggingmanager")):
                stack.enter_context(session_logs(logs))
                if logs.live_log_handler is not None:
                    self.live_logs = logs
                    stack.enter_context(logs.wake_on_log(self.wakeup.notify))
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
                        self.session, notify_capacity_changed=self.wakeup.notify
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
            scheduler = self.queue
            # A change between the snapshot and wait must also wake this pass.
            signal = self.wakeup.subscribe()
            if self.live_logs is not None:
                self.live_logs.drain()
            capacities = {
                name: executor.capacity() for name, executor in self.executors.items()
            }
            # Generators finish inline, independently of executor availability.
            capacities[COORDINATOR] = SINGLE_SLOT
            for signature in scheduler.get_ready(capacities):
                task = self.session.dag.nodes[signature]
                assert isinstance(task, PTask)
                self._dispatch(task)
                if self.session.should_stop or self.queue is not scheduler:
                    break

            # Never advance an iterator tied to a replaced DAG. Generated
            # work may be ready even when no future has completed.
            if self.queue is not scheduler:
                continue
            if self.session.should_stop or not scheduler.is_active():
                break
            if not self.pending:
                msg = "No worker can accept a ready task and no work is pending."
                raise RuntimeError(msg)
            sources: list[Future[Any]] = [*self.pending, signal]
            done, _ = wait(sources, return_when=FIRST_COMPLETED)
            for future in done:
                if future is not signal:
                    self._finish(future)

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
