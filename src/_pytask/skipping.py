"""Contains everything related to skipping tasks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from _pytask.config.utils import is_experimental_execution
from _pytask.mark_utils import get_marks
from _pytask.mark_utils import has_mark
from _pytask.outcomes import Skipped
from _pytask.outcomes import SkippedAncestorFailed
from _pytask.outcomes import SkippedUnchanged
from _pytask.outcomes import TaskOutcome
from _pytask.pluginmanager import hookimpl

if TYPE_CHECKING:
    from _pytask.config.runtime import Config
    from _pytask.node_protocols import PTask
    from _pytask.reports import ExecutionReport
    from _pytask.session import Session


def skipif(condition: bool, *, reason: str) -> tuple[bool, str]:
    """Parse information in ``@pytask.mark.skipif``."""
    return condition, reason


@hookimpl
def pytask_parse_config(config: Config) -> None:
    """Parse the configuration."""
    markers = {
        "skip": "Skip a task and all its dependent tasks.",
        "skipif": "Skip a task and all its dependent tasks if a condition is met.",
    }
    config["markers"] = {**config["markers"], **markers}


@hookimpl
def pytask_execute_task_setup(session: Session, task: PTask) -> None:
    """Check skips during legacy setup."""
    if not is_experimental_execution(session.config):
        check_skipping(session, task)


def check_skipping(session: Session, task: PTask) -> None:
    """Take a short-cut for skipped tasks during setup with an exception."""
    predecessors = session._predecessor_reports(task)
    if has_mark(task, "skip") or any(
        report.outcome == TaskOutcome.SKIP for report in predecessors
    ):
        raise Skipped

    skipif_marks = get_marks(task, "skipif")
    if skipif_marks:
        marker_args = [skipif(*mark.args, **mark.kwargs) for mark in skipif_marks]
        message = "\n".join(arg[1] for arg in marker_args if arg[0])
        should_skip = any(arg[0] for arg in marker_args)
        if should_skip:
            raise Skipped(message)

    failures = set()
    for report in predecessors:
        if report.outcome == TaskOutcome.FAIL:
            failures.add(f"Previous task {report.task.name!r} failed.")
        elif report.outcome == TaskOutcome.SKIP_PREVIOUS_FAILED:
            # Preserve the original causes when paths split and rejoin.
            cause = report.exc_info[1] if report.exc_info else None
            if isinstance(cause, SkippedAncestorFailed) and (
                cause.reasons or str(cause)
            ):
                failures.update(cause.reasons or (str(cause),))
            else:
                failures.add(
                    f"Previous task {report.task.name!r} was skipped due to a failure."
                )
    if failures:
        error = SkippedAncestorFailed("\n".join(sorted(failures)))
        error.reasons = frozenset(failures)
        raise error


@hookimpl
def pytask_execute_task_process_report(report: ExecutionReport) -> bool | None:
    """Process the execution reports for skipped tasks.

    This functions allows to turn skipped tasks to successful tasks.

    """
    if report.exc_info:
        if isinstance(report.exc_info[1], SkippedUnchanged):
            report.outcome = TaskOutcome.SKIP_UNCHANGED
            return True

        if isinstance(report.exc_info[1], Skipped):
            report.outcome = TaskOutcome.SKIP
            return True

        if isinstance(report.exc_info[1], SkippedAncestorFailed):
            report.outcome = TaskOutcome.SKIP_PREVIOUS_FAILED
            return True

    return None
