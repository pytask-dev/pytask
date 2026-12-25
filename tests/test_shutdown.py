from __future__ import annotations

from concurrent.futures import Future
from unittest.mock import Mock

import pytest

from _pytask.execution import ExecutionLoop
from pytask import TaskResult


def test_cancel_every_route_before_draining_and_report_late_result():
    loop = ExecutionLoop(Mock())
    running = Future()
    running.set_running_or_notify_cancel()
    queued = Future()
    loop.pending = {running: Mock(), queued: Mock()}
    loop._finish = Mock()
    first, second = Mock(), Mock()
    loop.executors = {"first": first, "second": second}

    def drain():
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
    first.shutdown.assert_called_once_with()
    second.shutdown.assert_called_once_with()


def test_cleanup_attempts_every_future_and_executor():
    loop = ExecutionLoop(Mock())
    broken, queued, completed = Mock(), Future(), Future()
    broken.done.return_value = False
    broken.cancel.side_effect = RuntimeError("cancel failed")
    broken.cancelled.return_value = False
    completed.set_result(None)
    loop.pending = {broken: Mock(), queued: Mock(), completed: Mock()}
    loop._finish = Mock()
    first, second = Mock(), Mock()
    second.shutdown.side_effect = RuntimeError("shutdown failed")
    loop.executors = {"first": first, "second": second}
    with pytest.raises(BaseExceptionGroup) as exc:
        loop._shutdown()
    assert [str(error) for error in exc.value.exceptions] == [
        "cancel failed",
        "shutdown failed",
    ]
    assert queued.cancelled()
    first.shutdown.assert_called_once_with()
    loop._finish.assert_called_once_with(completed)


def test_cleanup_preserves_original_exception():
    session = Mock()
    executor = Mock()
    executor.shutdown.side_effect = RuntimeError("shutdown failed")
    session.config = {
        "_executor_factories": {
            "first": Mock(return_value=executor),
            "second": Mock(side_effect=ValueError("startup failed")),
        },
        "dry_run": False,
        "explain": False,
    }
    with pytest.raises(ValueError, match="startup failed") as exc:
        ExecutionLoop(session).run()
    assert "shutdown failed" in exc.value.__notes__[0]
    executor.shutdown.assert_called_once_with()
