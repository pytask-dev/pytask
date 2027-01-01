"""Experimental synchronous execution loop shared by all execution backends."""

from __future__ import annotations

import inspect
import sys
import time
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Condition
from threading import Lock
from typing import TYPE_CHECKING
from typing import Any

from _pytask.capture_utils import SHARED_CAPTURE
from _pytask.exceptions import ExecutionStateUnknownError
from _pytask.execute import decide_task
from _pytask.executors import COORDINATOR
from _pytask.executors import EXECUTOR_FACTORIES
from _pytask.executors import SINGLE_SLOT
from _pytask.executors import SequentialExecutor
from _pytask.explain import TaskExplanation
from _pytask.logging_utils import PROGRESS_ROUTES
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
    from _pytask.logging_utils import TaskProgress
    from _pytask.scheduler import PScheduler
    from _pytask.session import Session
    from _pytask.task_result import TaskResult


def _accepts_callback(factory: Callable[..., Executor], name: str) -> bool:
    """Keep factories without an explicit callback parameter compatible."""
    try:
        parameter = inspect.signature(factory).parameters.get(name)
    except (TypeError, ValueError):
        return False
    return parameter is not None and parameter.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


@dataclass(frozen=True, slots=True)
class InboxSnapshot:
    completed: list[Future[TaskResult]]
    schedule: bool
    output_ready: bool


class CoordinatorInbox:
    """Collect completions and coalesce notifications for a single consumer."""

    def __init__(self) -> None:
        self._condition = Condition()
        self._completed: list[Future[TaskResult]] = []
        self._schedule = True
        self._output = False

    def complete(self, future: Future[TaskResult]) -> None:
        with self._condition:
            self._completed.append(future)
            self._condition.notify()

    def capacity_changed(self) -> None:
        with self._condition:
            self._schedule = True
            self._condition.notify()

    def output_ready(self) -> None:
        with self._condition:
            self._output = True
            self._condition.notify()

    def has_completions(self) -> bool:
        with self._condition:
            return bool(self._completed)

    def _wait(self) -> None:
        self._condition.wait_for(
            lambda: self._completed or self._schedule or self._output
        )

    def receive(self) -> InboxSnapshot:
        """Take one snapshot. Producers can publish while the loop processes it."""
        with self._condition:
            if not (self._completed or self._schedule or self._output):
                self._wait()
            completed, self._completed = self._completed, []
            schedule, self._schedule = self._schedule, False
            output, self._output = self._output, False
            return InboxSnapshot(completed, schedule or bool(completed), output)


class ProgressBuffer:
    """Keep at most one snapshot per active task, including between drains."""

    def __init__(self, notify: Callable[[], None]) -> None:
        self._lock = Lock()
        self._notify = notify
        self._latest: dict[str, TaskProgress | None] = {}
        self._updates: dict[str, TaskProgress] = {}

    def start(self, signature: str) -> None:
        with self._lock:
            self._latest[signature] = None

    def publish(self, signature: str, progress: TaskProgress) -> None:
        with self._lock:
            if signature not in self._latest or self._latest[signature] == progress:
                return
            notify = not self._updates
            self._latest[signature] = self._updates[signature] = progress
        if notify:
            self._notify()

    def drain(self) -> dict[str, TaskProgress]:
        with self._lock:
            updates, self._updates = self._updates, {}
            return updates

    def finish(self, signature: str) -> TaskProgress | None:
        with self._lock:
            self._updates.pop(signature, None)
            return self._latest.pop(signature, None)

    def close(self) -> None:
        with self._lock:
            self._latest.clear()
            self._updates.clear()


class ExecutionLoop:
    """Own task lifecycle and dependency release on the coordinator thread."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.inbox = CoordinatorInbox()
        self.progress = ProgressBuffer(self.inbox.output_ready)
        self.progress_routes: set[str] = set()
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
            stack.callback(self.progress.close)
            self.progress_routes = config.stash.get(PROGRESS_ROUTES, set())
            if "pm" in config and (logs := config["pm"].get_plugin("loggingmanager")):
                stack.enter_context(session_logs(logs))
                if logs.live_log_handler is not None:
                    self.live_logs = logs
                    stack.enter_context(logs.wake_on_log(self.inbox.output_ready))
            if config.stash.get(SHARED_CAPTURE, None) and not (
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
            for name, factory in config.stash[EXECUTOR_FACTORIES].items():
                # Adapters are cheap. Only submit may provision a worker pool.
                if config["dry_run"] or config["explain"]:
                    self.executors[name] = SequentialExecutor(self.session)
                    continue
                options: dict[str, Any] = {}
                if _accepts_callback(factory, "notify_capacity_changed"):
                    options["notify_capacity_changed"] = self.inbox.capacity_changed
                if name in self.progress_routes:
                    options["report_progress"] = self.progress.publish
                self.executors[name] = factory(self.session, **options)
            self._schedule()
        except BaseException as error:
            self._shutdown(error)
            raise
        else:
            self._shutdown()

    def _flush_output(self) -> None:
        if self.live_logs is not None:
            self.live_logs.drain(limit=100)
        if self.progress_routes and (updates := self.progress.drain()):
            live = self.session.config["pm"].get_plugin("live_execution")
            if live is not None:
                live.update_progress(updates)

    def _schedule(self) -> None:
        while self.queue.is_active() and not self.session.should_stop:
            snapshot = self.inbox.receive()
            for future in snapshot.completed:
                self._finish(future)
            if snapshot.output_ready:
                self._flush_output()
            if (
                not snapshot.schedule
                or self.session.should_stop
                or not self.queue.is_active()
            ):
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

        by_route = self._pending_by_route()
        for name, executor in reversed(self.executors.items()):
            try:
                executor.shutdown(by_route.get(name, ()))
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

    def _pending_by_route(self) -> dict[str, list[Future[TaskResult]]]:
        """Group unfinished submissions once after requesting cancellation."""
        by_route: dict[str, list[Future[TaskResult]]] = {}
        for future, (task, _) in self.pending.items():
            if not future.done():
                route = task.attributes.get("_executor", "default")
                by_route.setdefault(route, []).append(future)
        return by_route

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
                if route in self.progress_routes:
                    self.progress.start(task.signature)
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
        if self.progress_routes:
            report.progress = self.progress.finish(report.task.signature)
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
