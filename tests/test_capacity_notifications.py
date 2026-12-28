from __future__ import annotations

import logging
from concurrent.futures import Future
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from _pytask import execution
from _pytask.execution import CoordinatorInbox
from pytask import Capacity
from pytask import ExecutionStateUnknownError
from pytask import ExecutorRegistry
from pytask import ExitCode
from pytask import Resources
from pytask import TaskWorker
from pytask import build


def test_coalesce_notifications():
    inbox = CoordinatorInbox()
    assert inbox.receive() == execution.InboxSnapshot([], True, False)
    inbox.output_ready()
    assert inbox.receive() == execution.InboxSnapshot([], False, True)
    first, second = Future(), Future()
    inbox.complete(first)
    for _ in range(10):
        inbox.capacity_changed()
        inbox.output_ready()
    inbox.complete(second)
    assert inbox.receive() == execution.InboxSnapshot([first, second], True, True)
    assert not inbox.has_completions()


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("during_snapshot", [False, True])
def test_wake_before_first_completion(tmp_path, monkeypatch, live, during_snapshot):  # noqa: C901
    (tmp_path / "task_example.py").write_text("def task_a(): pass\ndef task_b(): pass")
    ready = Event()
    waiting = Event()
    waiting_again = Event()
    first = Future()
    submissions = []

    class Backend:
        def __init__(self, session, *, notify_capacity_changed):
            self.logs = session.config["pm"].get_plugin("loggingmanager")
            self.notify = notify_capacity_changed
            self.pool = ThreadPoolExecutor(max_workers=1)

        def capacity(self):
            free = ready.is_set()
            if during_snapshot and not free:
                self.publish()
            return Capacity(Resources(2), Resources(2 if free else 1))

        def publish(self):
            ready.set()
            self.notify()

        def run(self):
            assert waiting.wait(5)
            if live:
                self.logs.emit(
                    logging.makeLogRecord(
                        {"levelno": logging.WARNING, "msg": "progress"}
                    )
                )
                assert waiting_again.wait(5)
                assert not first.done()
            self.publish()

        def submit(self, task):
            submissions.append(task)
            if len(submissions) == 1:
                if not during_snapshot:
                    self.pool.submit(self.run)
                return first
            result = Future()
            worker = TaskWorker(shared_memory=True)
            result.set_result(worker.run(task))
            first.set_result(worker.run(submissions[0]))
            return result

        def shutdown(self, _pending):
            self.pool.shutdown()

    def bounded_wait(inbox):
        if waiting.is_set():
            waiting_again.set()
        waiting.set()
        assert inbox._condition.wait_for(
            lambda: inbox._completed or inbox._output or inbox._schedule, timeout=5
        )

    original = ExecutorRegistry.__init__

    def register(registry):
        original(registry)
        registry.register("dynamic", Backend)

    monkeypatch.setattr(ExecutorRegistry, "__init__", register)
    monkeypatch.setattr(execution.CoordinatorInbox, "_wait", bounded_wait)
    session = build(
        paths=tmp_path,
        executor="dynamic",
        experimental={"execution-engine": True},
        log_cli=live,
    )
    assert session.exit_code == ExitCode.OK
    assert len(session.execution_reports) == 2
    assert len(submissions) == 2


@pytest.mark.parametrize("during_capacity", [True, False])
def test_lost_job_interrupts_dispatch(tmp_path, monkeypatch, during_capacity):
    (tmp_path / "task_jobs.py").write_text(
        "def task_a(): pass\ndef task_b(): pass\ndef task_c(): pass"
    )
    first = Future()
    submissions = []

    class Backend:
        def __init__(self, _session, *, notify_capacity_changed):
            self.notify = notify_capacity_changed

        def capacity(self):
            if during_capacity and submissions:
                first.set_exception(ExecutionStateUnknownError("lost"))
            workers = Resources(1 if during_capacity else 3)
            return Capacity(workers, workers)

        def submit(self, task):
            submissions.append(task)
            if len(submissions) == 1:
                if during_capacity:
                    self.notify()
                return first
            if not during_capacity:
                first.set_exception(ExecutionStateUnknownError("lost"))
            return Future()

        def shutdown(self, _pending):
            pass

    monkeypatch.setattr(ExecutorRegistry, "resolve", lambda *_: Backend)
    session = build(
        paths=tmp_path, experimental={"execution-engine": True}, max_failures=5
    )
    assert session.exit_code == ExitCode.FAILED
    assert session.should_stop
    assert len(submissions) == (1 if during_capacity else 2)
