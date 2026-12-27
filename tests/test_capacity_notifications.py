from __future__ import annotations

import logging
from concurrent.futures import Future
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait
from threading import Event

import pytest

from _pytask import execution
from _pytask.execution import Wakeup
from pytask import Capacity
from pytask import ExecutorRegistry
from pytask import ExitCode
from pytask import Resources
from pytask import TaskWorker
from pytask import build


def test_coalesce_and_close():
    notifier = Wakeup()
    notifier.notify()
    first = notifier.subscribe()
    assert not first.done()

    def burst():
        for _ in range(10_000):
            notifier.notify()

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(lambda _: burst(), range(10)))
    assert first.done()
    second = notifier.subscribe()
    assert not second.done()
    assert notifier.subscribe() is second
    notifier.close()
    notifier.notify()
    assert not second.done()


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

        def shutdown(self):
            self.pool.shutdown()

    def bounded_wait(fs, **kwargs):
        if waiting.is_set():
            waiting_again.set()
        waiting.set()
        done, pending = wait(fs, timeout=5, **kwargs)
        assert done, "Lost capacity notification"
        return done, pending

    original = ExecutorRegistry.__init__

    def register(registry):
        original(registry)
        registry.register("dynamic", Backend)

    monkeypatch.setattr(ExecutorRegistry, "__init__", register)
    monkeypatch.setattr(execution, "wait", bounded_wait)
    session = build(
        paths=tmp_path,
        executor="dynamic",
        experimental={"execution-engine": True},
        log_cli=live,
    )
    assert session.exit_code == ExitCode.OK
    assert len(session.execution_reports) == 2
    assert len(submissions) == 2
