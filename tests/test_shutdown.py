from __future__ import annotations

from concurrent.futures import Future
from unittest.mock import Mock

import pytest

from _pytask.execution import ExecutionLoop
from _pytask.run_state import EXECUTOR_FACTORIES
from pytask import Config
from pytask import ExecutionStateUnknownError
from pytask import TaskResult
from pytask import TaskWithoutPath
from pytask import TaskWorker


@pytest.mark.parametrize("source", ["future", "shared", "process"])
@pytest.mark.parametrize(
    "error", [KeyboardInterrupt, ValueError, ExecutionStateUnknownError]
)
def test_interrupt_policy_before_report_hooks(source, error):
    def fail():
        raise error

    session = Mock(should_stop=False, execution_reports=[], warnings=[])
    loop = ExecutionLoop(session)
    task = TaskWithoutPath(name="fail", function=fail)
    future = Future()
    if source == "future":
        future.set_exception(error())
    else:
        result = TaskWorker(shared_memory=source == "shared").run(task)
        result.stdout = "before failure"
        future.set_result(result)

    def check_report(session, report):
        interrupt = error is KeyboardInterrupt
        assert session.should_stop is (interrupt or error is ExecutionStateUnknownError)
        assert report.exc_info[0] is error
        assert (report.exc_info[2] is None) is interrupt
        if source != "future":
            assert report.sections == [("call", "stdout", "before failure")]

    session.hook.pytask_execute_task_process_report.side_effect = check_report
    loop.pending[future] = (task, 0)
    loop._finish(future)
    assert len(session.execution_reports) == 1
    session.scheduler.done.assert_called_once_with(task.signature)


def test_cancel_every_route_before_draining_and_report_late_result():
    loop = ExecutionLoop(Mock())
    running = Future()
    running.set_running_or_notify_cancel()
    queued = Future()
    loop.pending = {
        running: (Mock(attributes={"_executor": "second"}), 0),
        queued: (Mock(), 0),
    }
    loop._finish = Mock()
    first, second = Mock(), Mock()
    loop.executors = {"first": first, "second": second}

    def drain(pending):
        assert pending == [running]
        assert queued.cancelled()
        running.set_result(
            TaskResult(
                carry_over_products=None,
                warning_reports=[],
                exc_info=None,
                stdout="",
                stderr="",
            )
        )

    second.shutdown.side_effect = drain
    loop._shutdown()
    loop._finish.assert_called_once_with(running)
    first.shutdown.assert_called_once_with(())
    second.shutdown.assert_called_once_with([running])


def test_cleanup_attempts_every_future_and_executor():
    loop = ExecutionLoop(Mock())
    broken, queued, completed = Mock(), Future(), Future()
    broken.done.return_value = False
    broken.cancel.side_effect = RuntimeError("cancel failed")
    broken.cancelled.return_value = False
    completed.set_result(None)
    loop.pending = {
        broken: (TaskWithoutPath(name="lost", function=Mock()), 0),
        queued: (Mock(), 0),
        completed: (Mock(), 0),
    }
    loop._finish = Mock()
    first, second = Mock(), Mock()
    second.shutdown.side_effect = RuntimeError("shutdown failed")
    loop.executors = {"first": first, "second": second}
    with pytest.raises(BaseExceptionGroup) as exc:
        loop._shutdown()
    assert [str(error) for error in exc.value.exceptions] == [
        "cancel failed",
        "shutdown failed",
        "Task 'lost' may still be running after executor shutdown.",
    ]
    assert queued.cancelled()
    first.shutdown.assert_called_once_with(())
    loop._finish.assert_called_once_with(completed)


def test_cleanup_preserves_original_exception():
    session = Mock()
    executor = Mock()
    executor.shutdown.side_effect = RuntimeError("shutdown failed")
    session.config = Config({"dry_run": False, "explain": False})
    session.config.stash.setdefault(EXECUTOR_FACTORIES, {}).update(
        {
            "first": Mock(return_value=executor),
            "second": Mock(side_effect=ValueError("startup failed")),
        }
    )
    with pytest.raises(ValueError, match="startup failed") as exc:
        ExecutionLoop(session).run()
    assert "shutdown failed" in exc.value.__notes__[0]
    executor.shutdown.assert_called_once_with(())


def test_unresolved_future_after_shutdown():
    loop = ExecutionLoop(Mock())
    running = Future()
    running.set_running_or_notify_cancel()
    loop.pending[running] = (TaskWithoutPath(name="still_running", function=Mock()), 0)
    with pytest.raises(ExceptionGroup) as exc:
        loop._shutdown()
    assert isinstance(exc.value.exceptions[0], ExecutionStateUnknownError)
    assert "still_running" in str(exc.value.exceptions[0])
