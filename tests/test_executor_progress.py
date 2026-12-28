from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from threading import get_ident
from unittest.mock import Mock

import pytest
from rich.console import Console

from _pytask.execution import ProgressBuffer
from _pytask.live import LiveExecution
from pytask import Capacity
from pytask import ExecutorRegistry
from pytask import ExitCode
from pytask import Resources
from pytask import TaskExecutionStatus
from pytask import TaskProgress
from pytask import TaskWorker
from pytask import build


def test_progress_lifetime():
    notify = Mock()
    buffer = ProgressBuffer(notify)
    buffer.start("a")
    queued = TaskProgress(TaskExecutionStatus.QUEUED, "17")
    running = TaskProgress(TaskExecutionStatus.RUNNING, "17")
    buffer.publish("a", queued)
    buffer.publish("a", running)
    notify.assert_called_once_with()
    assert buffer.drain() == {"a": running}
    buffer.publish("a", running)
    assert buffer.finish("a") == running
    buffer.publish("a", queued)
    buffer.start("b")
    buffer.close()
    buffer.publish("b", running)
    notify.assert_called_once_with()
    assert not buffer.drain()


@pytest.mark.parametrize("verbose", [0, 1, 2])
@pytest.mark.parametrize("wrapped", [False, True])
def test_executor_progress(tmp_path, monkeypatch, verbose, wrapped):
    (tmp_path / "task_case.py").write_text("def task_fit(): pass")
    displayed = Event()
    capacity_checks = 0
    coordinator = get_ident()
    queued = TaskProgress(TaskExecutionStatus.QUEUED, "731", "[Resources]")
    running = TaskProgress(TaskExecutionStatus.RUNNING, "731")
    original = LiveExecution.update_progress

    def observe(live, updates):
        assert coordinator == get_ident()
        entry = next(iter(live._running_tasks.values()))
        task = entry.task
        original(live, updates)
        assert entry.task is task
        if entry.progress == queued:
            _check_display(live, verbose)
            displayed.set()

    class Backend:
        def __init__(self, _session, *, report_progress, **_kwargs):
            self.publish = report_progress
            self.pool = ThreadPoolExecutor(1)

        def capacity(self):
            nonlocal capacity_checks
            capacity_checks += 1
            return Capacity(Resources(1), Resources(1))

        def submit(self, task):
            def work():
                self.publish(task.signature, queued)
                if verbose:
                    assert displayed.wait(5)
                self.publish(task.signature, running)
                return TaskWorker(shared_memory=True).run(task)

            return self.pool.submit(work)

        def shutdown(self, _pending):
            self.pool.shutdown()

    init = ExecutorRegistry.__init__

    def register(registry):
        init(registry)
        registry.register(
            "batch", _wrap(Backend) if wrapped else Backend, progress_notifications=True
        )

    monkeypatch.setattr(ExecutorRegistry, "__init__", register)
    monkeypatch.setattr(LiveExecution, "update_progress", observe)
    session = build(
        paths=tmp_path,
        executor="batch",
        verbose=verbose,
        experimental={"execution-engine": True},
    )
    assert session.exit_code == ExitCode.OK
    assert session.execution_reports[0].progress == running
    assert capacity_checks == 1


def _check_display(live, verbose):
    console = Console(width=140)
    with console.capture() as capture:
        console.print(live._generate_table(False, False, False))
    output = capture.get()
    assert "queued" in output
    assert "731" in output
    assert ("[Resources]" in output) == (verbose == 2)


def _wrap(backend):
    def factory(session, **kwargs):
        return backend(session, **kwargs)

    return factory
