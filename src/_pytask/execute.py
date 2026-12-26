"""Contains hook implementations concerning the execution."""

from __future__ import annotations

import sys
import time
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

from rich.text import Text

from _pytask import terminal
from _pytask.config import IS_FILE_SYSTEM_CASE_SENSITIVE
from _pytask.console import console
from _pytask.console import create_summary_panel
from _pytask.console import create_url_style_for_task
from _pytask.console import format_file_tasks
from _pytask.console import format_node_name
from _pytask.console import format_strings_as_flat_tree
from _pytask.console import unify_styles
from _pytask.dag_integrity import DAGIntegrity
from _pytask.dag_utils import node_and_neighbors
from _pytask.exceptions import ExecutionError
from _pytask.exceptions import NodeNotFoundError
from _pytask.execute_utils import execute_task
from _pytask.explain import ChangeReason
from _pytask.explain import NodeType
from _pytask.explain import ReasonType
from _pytask.explain import TaskExplanation
from _pytask.explain import create_change_reason
from _pytask.node_protocols import PNode
from _pytask.node_protocols import PPathNode
from _pytask.node_protocols import PProvisionalNode
from _pytask.node_protocols import PTask
from _pytask.node_protocols import PTaskWithPath
from _pytask.node_protocols import TaskNode
from _pytask.nodes import DirectoryNode
from _pytask.outcomes import Exit
from _pytask.outcomes import SkippedUnchanged
from _pytask.outcomes import TaskOutcome
from _pytask.outcomes import WouldBeExecuted
from _pytask.outcomes import count_outcomes
from _pytask.pluginmanager import hookimpl
from _pytask.provisional_utils import collect_provisional_products
from _pytask.reports import ExecutionReport
from _pytask.scheduler import SimpleScheduler
from _pytask.state import get_node_change_info
from _pytask.state import has_node_changed
from _pytask.state import update_states
from _pytask.traceback import remove_traceback_from_exc_info
from _pytask.tree_util import tree_leaves
from _pytask.tree_util import tree_structure
from _pytask.typing import is_task_generator

if TYPE_CHECKING:
    from collections.abc import Generator

    from _pytask.session import Session


@hookimpl
def pytask_post_parse(config: dict[str, Any]) -> None:
    """Adjust the configuration after intermediate values have been parsed."""
    if config["show_errors_immediately"]:
        config["pm"].register(ShowErrorsImmediatelyPlugin)


@hookimpl(wrapper=True, specname="pytask_execute")
def _track_dag_integrity(session: Session) -> Generator[None, Any, Any]:
    """Release build snapshots even when execution or validation raises."""
    if not (session.config["dry_run"] or session.config["explain"]):
        session._dag_integrity = DAGIntegrity()
    try:
        return (yield)
    finally:
        session._dag_integrity = None


@hookimpl
def pytask_execute(session: Session) -> None:
    """Execute tasks."""
    session.hook.pytask_execute_log_start(session=session)
    session.scheduler = SimpleScheduler.from_dag(session.dag)
    session.hook.pytask_execute_build(session=session)
    session.hook.pytask_execute_log_end(
        session=session, reports=session.execution_reports
    )


@hookimpl
def pytask_execute_log_start(session: Session) -> None:
    """Start logging."""
    session.execution_start = time.time()

    # New line to separate note on collected items from task statuses.
    console.print()


@hookimpl
def pytask_execute_build(session: Session) -> bool | None:
    """Execute tasks."""
    if session.scheduler is not None:
        while session.scheduler.is_active():
            task_name = session.scheduler.get_ready()[0]
            task = session.dag.nodes[task_name]
            if not isinstance(task, PTask):
                msg = f"Expected task node for signature {task_name!r}."
                raise TypeError(msg)
            report = session.hook.pytask_execute_task_protocol(
                session=session, task=task
            )
            session.execution_reports.append(report)
            session.scheduler.done(task_name)

            if session.should_stop:
                return True
        return True
    return None


@hookimpl
def pytask_execute_task_protocol(session: Session, task: PTask) -> ExecutionReport:
    """Follow the protocol to execute each task."""
    # Initialize explanation for this task if in explain mode
    if session.config["explain"]:
        task.attributes["explanation"] = TaskExplanation(reasons=[])

    session.hook.pytask_execute_task_log_start(session=session, task=task)
    try:
        session.hook.pytask_execute_task_setup(session=session, task=task)
        session.hook.pytask_execute_task(session=session, task=task)
        session.hook.pytask_execute_task_teardown(session=session, task=task)
    except KeyboardInterrupt:  # pragma: no cover
        short_exc_info = remove_traceback_from_exc_info(sys.exc_info())
        report = ExecutionReport.from_task_and_exception(task, short_exc_info)
        session.should_stop = True
    except BaseException:  # noqa: BLE001
        report = ExecutionReport.from_task_and_exception(task, sys.exc_info())
    else:
        report = ExecutionReport.from_task(task)
    session.hook.pytask_execute_task_process_report(session=session, report=report)
    session.hook.pytask_execute_task_log_end(session=session, task=task, report=report)

    return report


@hookimpl(trylast=True)
def pytask_execute_task_setup(session: Session, task: PTask) -> None:  # noqa: C901, PLR0912, PLR0915
    """Set up the execution of a task.

    1. Check whether all dependencies of a task are available.
    2. Create the directory where the product will be placed.

    """
    if session.config["dry_run"] or session.config["explain"]:
        for report in session._predecessor_reports(task):
            if report.outcome == TaskOutcome.WOULD_BE_EXECUTED:
                if session.config["explain"] and "explanation" in task.attributes:
                    task.attributes["explanation"].reasons.append(
                        ChangeReason(
                            node_name=report.task.name,
                            node_type="task",
                            reason="cascade",
                            details={},
                        )
                    )
                raise WouldBeExecuted

    dag = session.dag
    change_reasons = []
    known: dict[str, str | None] = {}

    # Task generators are always executed since their states are not updated, but we
    # skip the checks as well.
    needs_to_be_executed = session.config["force"] or is_task_generator(task)

    if session.config["force"] and session.config["explain"]:
        change_reasons.append(
            ChangeReason(
                node_name="",
                node_type="task",
                reason="forced",
                details={},
            )
        )

    if not needs_to_be_executed:
        predecessors = set(dag.predecessors(task.signature))
        for node_signature in node_and_neighbors(dag, task.signature):
            node = dag.nodes[node_signature]

            # Skip provisional nodes that are products since they do not have a state.
            if node_signature not in predecessors and isinstance(
                node, PProvisionalNode
            ):
                continue

            # Provisional dependencies should have been resolved before task setup.
            if isinstance(node, PProvisionalNode):
                msg = (
                    f"Task {task.name!r} still references provisional node "
                    f"{node.name!r} during execution setup."
                )
                raise ExecutionError(msg)

            node_state = node.state()
            if session._dag_integrity:
                known[node_signature] = node_state

            # Dependencies and source files must exist; sourceless tasks may lack state.
            is_required = node_signature in predecessors or (
                node_signature == task.signature and isinstance(task, PTaskWithPath)
            )
            if is_required and not node_state:
                msg = f"{task.name!r} requires missing node {node.name!r}."
                msg += " Check the input path or declare a task that produces it."
                if IS_FILE_SYSTEM_CASE_SENSITIVE:
                    msg += (
                        "\n\n(Hint: Your file-system is case-sensitive. Check the "
                        "paths' capitalization carefully.)"
                    )
                error = NodeNotFoundError(msg)
                root = session.config["root"]
                if (
                    node_signature in predecessors
                    and isinstance(node, PNode)
                    and _group_missing_inputs(session)
                ):
                    error.missing_input = format_node_name(
                        node, (root,)
                    ).plain.removeprefix(f"{root.name}/")
                raise error

            # Check if node changed and collect detailed info if in explain mode
            if session.config["explain"]:
                has_changed, reason, details = get_node_change_info(
                    session=session, task=task, node=node, state=node_state
                )
                if has_changed:
                    needs_to_be_executed = True
                    # Determine node type
                    node_type: NodeType
                    if node_signature == task.signature:
                        node_type = "source"
                    elif node_signature in predecessors:
                        node_type = "dependency"
                    else:
                        node_type = "product"

                    # Cast reason since get_node_change_info can return "unchanged"
                    # but we only call this when has_changed is True
                    reason_typed = cast("ReasonType", reason)
                    change_reasons.append(
                        create_change_reason(
                            node=node,
                            node_type=node_type,
                            reason=reason_typed,
                            old_hash=details.get("old_hash"),
                            new_hash=details.get("new_hash"),
                        )
                    )
            else:
                has_changed = has_node_changed(
                    session=session, task=task, node=node, state=node_state
                )
                if has_changed:
                    needs_to_be_executed = True

    if session._dag_integrity:
        session._dag_integrity.snapshot(task, "dependency", known)

    # Update explanation on task if in explain mode
    if session.config["explain"] and "explanation" in task.attributes:
        task.attributes["explanation"].reasons = change_reasons

    if not needs_to_be_executed:
        collect_provisional_products(session, task)
        if session._dag_integrity:
            session._dag_integrity.snapshot(task, "product", known)
        if not session.config["dry_run"] and not session.config["explain"]:
            update_states(session, task)
        # The skip traceback retains this frame on the execution report.
        known.clear()
        raise SkippedUnchanged

    # Create directory for product if it does not exist. Maybe this should be a `setup`
    # method for the node classes.
    for product in dag.successors(task.signature):
        node = dag.nodes[product]
        if isinstance(node, PTask):
            # Ordering edges from generators do not represent products.
            continue
        if not isinstance(node, (PNode, PProvisionalNode)):
            msg = f"Expected product node for signature {product!r}."
            raise TypeError(msg)
        if isinstance(node, PPathNode):
            node.path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(node, DirectoryNode) and node.root_dir:
            node.root_dir.mkdir(parents=True, exist_ok=True)


@hookimpl(trylast=True)
def pytask_execute_task(session: Session, task: PTask) -> bool:
    """Execute task."""
    if session.config["dry_run"] or session.config["explain"]:
        raise WouldBeExecuted

    out = execute_task(task)

    if "return" in task.produces:
        structure_out = tree_structure(out)
        structure_return = tree_structure(task.produces["return"])

        # strict must be false when none is leaf.
        if not structure_return.is_prefix(structure_out, strict=False):
            msg = (
                f"The structure of the return annotation is not a subtree of the "
                f"structure of the function return.\n\nFunction return: {structure_out}"
                f"\n\nReturn annotation: {structure_return}"
            )
            raise ValueError(msg)

        # Collected return annotations have concrete or provisional node leaves.
        nodes = cast("list[TaskNode]", tree_leaves(task.produces["return"]))
        values = structure_return.flatten_up_to(out)
        for node, value in zip(nodes, values, strict=False):
            if not isinstance(node, PProvisionalNode):
                node.save(value)

    return True


@hookimpl(trylast=True)
def pytask_execute_task_teardown(session: Session, task: PTask) -> None:
    """Check if nodes are produced by a task."""
    if is_task_generator(task):
        return

    collect_provisional_products(session, task)
    # Provisional products have been resolved to concrete nodes.
    product_nodes = cast("list[PNode]", tree_leaves(task.produces))
    if session._dag_integrity:
        states = {node.signature: node.state() for node in product_nodes}
        session._dag_integrity.snapshot(task, "product", states)
        missing_nodes = [node for node in product_nodes if not states[node.signature]]
    else:
        missing_nodes = [node for node in product_nodes if not node.state()]
    if missing_nodes:
        paths = session.config["paths"]
        files = [format_node_name(i, paths).plain for i in missing_nodes]
        formatted = format_strings_as_flat_tree(
            files, "The task did not produce the following files:\n"
        )
        raise NodeNotFoundError(formatted)


@hookimpl(wrapper=True, tryfirst=True, specname="pytask_execute_task_process_report")
def _index_task_report(
    session: Session, report: ExecutionReport
) -> Generator[None, Any, Any]:
    """Index the processed report even when another plugin handles it first."""
    result = yield
    if session._dag_integrity:
        audit = session._dag_integrity
        audit.finished[report.task.signature] = next(audit.events)
    session._task_reports[report.task.signature] = report
    return result


@hookimpl(trylast=True)
def pytask_execute_task_process_report(
    session: Session, report: ExecutionReport
) -> bool:
    """Process the execution report of a task.

    If a task failed, skip all subsequent tasks. Else, update the states of related
    nodes in the database.

    """
    task = report.task

    if report.outcome == TaskOutcome.SUCCESS:
        update_states(session, task)
    elif report.exc_info and isinstance(report.exc_info[1], WouldBeExecuted):
        report.outcome = TaskOutcome.WOULD_BE_EXECUTED

    else:
        session.n_tasks_failed += 1
        if session.n_tasks_failed >= session.config["max_failures"]:
            session.should_stop = True

        if report.exc_info and isinstance(report.exc_info[1], Exit):  # pragma: no cover
            session.should_stop = True

    return True


@hookimpl(trylast=True)
def pytask_execute_task_log_end(session: Session, report: ExecutionReport) -> None:
    """Log task outcome."""
    url_style = create_url_style_for_task(
        report.task.function, session.config["editor_url_scheme"]
    )
    console.print(
        report.outcome.symbol,
        style=unify_styles(report.outcome.style, url_style),
        end="",
    )


class ShowErrorsImmediatelyPlugin:
    """Namespace for plugin to show errors immediately after the execution."""

    @staticmethod
    @hookimpl(tryfirst=True)
    def pytask_execute_task_log_end(report: ExecutionReport) -> None:
        """Print the error report of a task."""
        if report.outcome == TaskOutcome.FAIL:
            console.print(report)


@hookimpl
def pytask_execute_log_end(session: Session, reports: list[ExecutionReport]) -> bool:
    """Log information on the execution."""
    if session._dag_integrity:
        session._dag_integrity.validate(session)
    session.execution_end = time.time()

    counts = count_outcomes(reports, TaskOutcome)

    compact = terminal.compact(session)
    reports = _report_missing_inputs(session, reports)
    if session.config["show_traceback"]:
        if not compact:
            console.print()
        if counts[TaskOutcome.FAIL] and not compact:
            console.rule(
                Text("Failures", style=TaskOutcome.FAIL.style),
                style=TaskOutcome.FAIL.style,
            )
            console.print()

        for report in reports:
            if report.outcome == TaskOutcome.FAIL or (
                report.outcome == TaskOutcome.SKIP_PREVIOUS_FAILED
                and session.config["verbose"] >= 2  # noqa: PLR2004
            ):
                console.print(report)

    _log_dag_integrity_errors(session)

    if not compact:
        console.rule(style="dim")
        description_total = "Collected task" if len(reports) == 1 else "Collected tasks"
        panel = create_summary_panel(
            counts,
            TaskOutcome,
            description_total,
            dag_integrity_errors=len(session.dag_integrity_errors),
        )
        console.print(panel)

    failed = bool(counts[TaskOutcome.FAIL] or session.dag_integrity_errors)
    session.hook.pytask_log_session_footer(
        session=session,
        duration=session.execution_end - session.execution_start,
        outcome=TaskOutcome.FAIL if failed else TaskOutcome.SUCCESS,
    )

    if failed:
        raise ExecutionError

    return True


def _log_dag_integrity_errors(session: Session) -> None:
    if session.dag_integrity_errors:
        console.rule(Text("DAG Integrity Errors", style=TaskOutcome.FAIL.style))
        for message in session.dag_integrity_errors:
            console.print(Text(message))


def _report_missing_inputs(
    session: Session, reports: list[ExecutionReport]
) -> list[ExecutionReport]:
    """Group missing dependencies while preserving other failure details."""
    if not _group_missing_inputs(session):
        return reports
    files: dict[str, list[str]] = {}
    remaining = []
    for report in reports:
        if name := report.missing_input:
            files.setdefault(name, []).append(report.task.name)
        else:
            remaining.append(report)
    if files:
        console.print(format_file_tasks(files, missing=True))
        console.print()
    return remaining


def _group_missing_inputs(session: Session) -> bool:
    return (
        terminal.compact(session)
        and session.config["show_traceback"]
        and session.config.get("tb", "auto") == "auto"
    )
