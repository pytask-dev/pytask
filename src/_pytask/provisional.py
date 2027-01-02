"""Contains hook implementations for provisional nodes and task generators."""

from __future__ import annotations

import inspect
import warnings
from typing import TYPE_CHECKING
from typing import Any

from _pytask.collect import _clear_annotation_locals
from _pytask.config import hookimpl
from _pytask.config_utils import is_experimental_execution
from _pytask.exceptions import CollectionError
from _pytask.execute_utils import execute_task
from _pytask.lockfile import validate_lockfile_ids
from _pytask.mark import select_by_after_keyword
from _pytask.node_protocols import PTask
from _pytask.node_protocols import PTaskWithPath
from _pytask.outcomes import CollectionOutcome
from _pytask.outcomes import WouldBeExecuted
from _pytask.provisional_utils import TASKS_WITH_PROVISIONAL_NODES
from _pytask.provisional_utils import collect_provisional_nodes
from _pytask.provisional_utils import rebuild_execution_graph
from _pytask.task_utils import COLLECTED_TASKS
from _pytask.task_utils import parse_collected_tasks_with_task_marker
from _pytask.task_utils import validate_unique_task_signatures
from _pytask.tree_util import tree_map_with_path
from _pytask.typing import is_task_generator
from _pytask.warnings_utils import PytaskWarning
from _pytask.warnings_utils import catch_warnings_for_item
from pytask import TaskOutcome

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Mapping
    from concurrent.futures import Future
    from pathlib import Path

    from _pytask.executors import SequentialExecutor
    from _pytask.reports import CollectionReport
    from _pytask.reports import ExecutionReport
    from _pytask.session import Session
    from _pytask.task_result import TaskResult
    from _pytask.typing import TaskFunction


@hookimpl(tryfirst=True)
def pytask_execute_task_setup(session: Session, task: PTask) -> None:
    """Resolve provisional dependencies during legacy setup."""
    if not is_experimental_execution(session.config):
        resolve_provisional_dependencies(session, task)


def resolve_provisional_dependencies(session: Session, task: PTask) -> None:
    """Collect provisional nodes and parse them.

    Provisional nodes need to be resolved before the same hook in persist.

    """
    _warn_unmatched_after(session, task)
    previous = task.depends_on
    task.depends_on = tree_map_with_path(
        lambda p, x: collect_provisional_nodes(session, task, x, p),
        task.depends_on,
    )
    if task.signature in TASKS_WITH_PROVISIONAL_NODES:
        try:
            validate_lockfile_ids(session, [task])
            rebuild_execution_graph(session, task)
        except BaseException:
            task.depends_on = previous
            session.should_stop = True
            raise
    if session._dag_integrity:
        audit = session._dag_integrity
        audit.started[task.signature] = next(audit.events)


def _warn_unmatched_after(session: Session, task: PTask) -> None:
    """Check string selectors when the task enters setup, including cached tasks."""
    after = task.attributes.get("after")
    if not isinstance(after, str) or session.config["disable_warnings"]:
        return
    if select_by_after_keyword(session, after) - {task.signature}:
        return
    try:
        filename = inspect.getsourcefile(task.function) or "<unknown>"
        _, lineno = inspect.getsourcelines(task.function)
    except (OSError, TypeError):
        filename, lineno = "<unknown>", 1
    with catch_warnings_for_item(session, task):
        warnings.warn_explicit(
            f"The expression after={after!r} did not match any other tasks. "
            "This expression adds no ordering constraint.",
            PytaskWarning,
            filename=filename,
            lineno=lineno,
        )


@hookimpl
def pytask_execute_task(session: Session, task: PTask) -> bool | None:
    """Execute task generators and collect the tasks."""
    if not is_task_generator(task):
        return None

    counts = _registration_counts()
    try:
        execute_task(task, resolve_awaitables=is_experimental_execution(session.config))
        _collect_generated_tasks(session, task, counts)
    except BaseException:
        _discard_generator_registrations(counts)
        raise
    return True


def _registration_counts() -> dict[Path | None, int]:
    return {path: len(functions) for path, functions in COLLECTED_TASKS.items()}


def run_generator(
    session: Session, task: PTask, executor: SequentialExecutor
) -> Future[TaskResult]:
    """Finish registration on the coordinator before the scheduler advances."""
    counts = _registration_counts()
    try:
        future = executor.submit(task)
        result = future.result()
    except BaseException:
        _discard_generator_registrations(counts)
        raise

    if result.exc_info is not None:
        _discard_generator_registrations(counts)
        return future

    try:
        _collect_generated_tasks(session, task, counts)
    except BaseException as error:  # noqa: BLE001
        _discard_generator_registrations(counts)
        # Keep worker diagnostics on collection errors and simulation outcomes.
        result.exc_info = (type(error), error, error.__traceback__)
    return future


def _collect_generated_tasks(
    session: Session, task: PTask, counts: Mapping[Path | None, int]
) -> None:
    tasks: list[TaskFunction] = []
    try:
        paths = (task.path, None) if isinstance(task, PTaskWithPath) else (None,)
        for path in paths:
            start = counts.get(path, 0)
            if len(COLLECTED_TASKS.get(path, [])) > start:
                functions = COLLECTED_TASKS[path]
                tasks = functions[start:]
                del functions[start:]
                if not functions:
                    del COLLECTED_TASKS[path]
                break
        else:
            msg = f"The task generator {task.name!r} did not create any tasks."
            raise RuntimeError(msg)

        name_to_function: Mapping[str, Callable[..., Any] | PTask]
        name_to_function = parse_collected_tasks_with_task_marker(tasks)

        new_reports: list[CollectionReport] = []
        for name, function in name_to_function.items():
            report = session.hook.pytask_collect_task_protocol(
                session=session,
                reports=new_reports,
                path=task.path if isinstance(task, PTaskWithPath) else None,
                name=name,
                obj=function,
            )
            if report is not None:
                new_reports.append(report)

        session.collection_reports.extend(new_reports)
        failed_reports = [
            report for report in new_reports if report.outcome == CollectionOutcome.FAIL
        ]
        if failed_reports:
            _raise_error_for_failed_generated_tasks(task, failed_reports)

        generated_tasks = [
            report.node
            for report in new_reports
            if report.outcome == CollectionOutcome.SUCCESS
            and isinstance(report.node, PTask)
        ]
        _commit_generated_tasks(session, task, generated_tasks)
        # A blocked generator also reports WouldBeExecuted. Only a successful
        # graph update proves that the generator actually registered children.
        if session._discovery is not None and generated_tasks:
            session._discovery.expanded.add(task.signature)
        # Generators must run to discover tasks even in simulation modes.
        if session.config["dry_run"] or session.config["explain"]:
            raise WouldBeExecuted
    finally:
        _clear_annotation_locals(tasks)


def _discard_generator_registrations(
    registered_task_counts: Mapping[Path | None, int],
) -> None:
    """Remove registrations appended during a failed generator invocation."""
    discarded: list[TaskFunction] = []
    for path, functions in list(COLLECTED_TASKS.items()):
        registered_count = registered_task_counts.get(path)
        if registered_count is None:
            discarded.extend(COLLECTED_TASKS.pop(path))
        else:
            discarded.extend(functions[registered_count:])
            del functions[registered_count:]

    # A callable that was registered again may still have a pending entry.
    pending = {
        id(function) for functions in COLLECTED_TASKS.values() for function in functions
    }
    _clear_annotation_locals(
        function for function in discarded if id(function) not in pending
    )


def _raise_error_for_failed_generated_tasks(
    task: PTask, reports: list[CollectionReport]
) -> None:
    """Raise one generator error containing every child collection failure."""
    lines = [f"The task generator {task.name!r} created tasks that failed collection:"]
    for report in reports:
        assert report.exc_info is not None
        exception = report.exc_info[1]
        node_name = report.node.name if report.node is not None else "<unknown>"
        lines.append(f"- {node_name!r}: {type(exception).__name__}: {exception}")

    error = CollectionError("\n".join(lines))
    first_exception = reports[0].exc_info
    assert first_exception is not None
    raise error from first_exception[1]


def _commit_generated_tasks(
    session: Session, generator: PTask, generated_tasks: list[PTask]
) -> None:
    """Atomically commit generated tasks and the corresponding execution state."""
    previous_tasks = session.tasks
    session.tasks = [*previous_tasks, *generated_tasks]
    try:
        session.hook.pytask_collect_modify_tasks(session=session, tasks=session.tasks)
        validate_lockfile_ids(session, session.tasks)
        validate_unique_task_signatures(session.tasks)
        for child in generated_tasks:
            child.attributes["generated_by"] = generator.signature
        rebuild_execution_graph(session, generator, generated=True)
    except BaseException:
        # Rejected children remain available in collection_reports for diagnostics.
        # This restores list membership, not arbitrary plugin mutations to tasks.
        session.tasks = previous_tasks
        session.should_stop = True
        raise

    previous_tasks[:] = session.tasks
    session.tasks = previous_tasks


@hookimpl
def pytask_execute_task_process_report(report: ExecutionReport) -> bool | None:
    """Prevent update of states for successful task generators.

    It also leads to task generators always being executed, but we have an additional
    switch implemented in ``pytask_execute_task_setup``.

    """
    task = report.task
    if report.outcome == TaskOutcome.SUCCESS and is_task_generator(task):
        return True
    return None


@hookimpl
def pytask_unconfigure() -> None:
    """Clear the global variable after execution."""
    TASKS_WITH_PROVISIONAL_NODES.clear()
