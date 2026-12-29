"""Contains logic for explaining why tasks need to be re-executed."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal

from rich.padding import Padding
from rich.text import Text

from _pytask import terminal
from _pytask.console import console
from _pytask.console import format_task_name
from _pytask.outcomes import TaskOutcome
from _pytask.pluginmanager import hookimpl

if TYPE_CHECKING:
    from collections.abc import Iterator

    from rich.console import Console
    from rich.console import ConsoleOptions
    from rich.console import RenderableType

    from _pytask.node_protocols import PNode
    from _pytask.node_protocols import PTask
    from _pytask.reports import ExecutionReport
    from _pytask.session import Session


NodeType = Literal["source", "dependency", "product", "task"]
ReasonType = Literal[
    "changed", "missing", "unrecorded", "first_run", "forced", "cascade"
]


@dataclass
class ChangeReason:
    """Represents a reason why a node changed."""

    node_name: str
    node_type: NodeType
    reason: ReasonType
    details: dict[str, Any] = field(default_factory=dict)
    verbose: int = 1
    producer: str | None = None

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> Iterator[RenderableType]:
        """Render the change reason using Rich protocol."""
        if self.reason == "missing":
            yield Text(f"  • {self.node_name}: Missing")
        elif self.reason == "unrecorded":
            yield Text(f"  • {self.node_name}: Not recorded in pytask.lock")
        elif self.reason == "changed":
            if self.verbose >= 2 and "old_hash" in self.details:  # noqa: PLR2004
                yield Text(f"  • {self.node_name}: Changed")
                yield Text(f"    Previous hash: {self.details['old_hash'][:8]}...")
                yield Text(f"    Current hash:  {self.details['new_hash'][:8]}...")
            else:
                yield Text(f"  • {self.node_name}: Changed")
        elif self.reason == "first_run":
            yield Text("  • First execution")
        elif self.reason == "forced":
            yield Text("  • Forced execution (--force flag)")
        elif self.reason == "cascade":
            yield Text(f"  • Preceding {self.node_name} would be executed")
        else:
            yield Text(f"  • {self.node_name}: {self.reason}")


@dataclass
class TaskExplanation:
    """Represents the explanation for why a task needs to be executed."""

    reasons: list[ChangeReason] = field(default_factory=list)
    task: PTask | None = None
    outcome: TaskOutcome | None = None
    verbose: int = 1
    editor_url_scheme: str = ""

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> Iterator[RenderableType]:
        """Render the task explanation using Rich protocol."""
        # Format task name with proper styling and links
        if self.task:
            yield format_task_name(self.task, self.editor_url_scheme)
        else:
            yield Text("Unknown task")

        # Add explanation based on outcome
        if self.outcome == TaskOutcome.SKIP_UNCHANGED:
            yield Text("  ✓ No changes detected")
        elif self.outcome == TaskOutcome.PERSISTENCE:
            yield Text("  • Persisted (products exist, changes ignored)")
        elif self.outcome == TaskOutcome.SKIP:
            yield Text("  • Skipped by marker")
        elif not self.reasons:
            yield Text("  ✓ No changes detected")
        else:
            for reason in self.reasons:
                if (
                    self.task
                    and reason.node_name == self.task.name
                    and reason.reason == "unrecorded"
                ):
                    yield Text("  • Not recorded in pytask.lock")
                    continue
                reason.verbose = self.verbose
                yield reason


def create_change_reason(
    node: PNode | PTask,
    node_type: NodeType,
    old_hash: str | None,
    new_hash: str | None,
) -> ChangeReason:
    """Explain a difference between the current and recorded state."""
    details = {}
    reason: ReasonType
    if new_hash is None:
        reason = "missing"
    elif old_hash is None:
        reason = "unrecorded"
    else:
        reason = "changed"
        details = {"old_hash": old_hash, "new_hash": new_hash}

    return ChangeReason(
        node_name=node.name,
        node_type=node_type,
        reason=reason,
        details=details,
    )


def _collapse_chain(
    key: str, explanations: dict[str, TaskExplanation], consumers: Counter[str]
) -> tuple[str, int]:
    """Skip only unshared tasks with a single upstream cause and no local reasons."""
    skipped = 0
    while consumers[key] == 1 and len(explanations[key].reasons) == 1:
        parent = explanations[key].reasons[0].producer
        if parent is None or parent not in explanations:
            break
        key = parent
        skipped += 1
    return key, skipped


def _causal_explanations(
    reports: list[ExecutionReport], verbose: int, editor_url_scheme: str
) -> Iterator[RenderableType]:
    """Walk backwards from affected outputs, expanding shared causes once."""
    tasks = {report.task.signature: report.task for report in reports}
    explanations: dict[str, TaskExplanation] = {
        key: task.attributes["explanation"] for key, task in tasks.items()
    }
    for report in reports:
        explanation = explanations[report.task.signature]
        explanation.task = report.task
        explanation.outcome = report.outcome
        explanation.verbose = verbose
        explanation.editor_url_scheme = editor_url_scheme
    parents = {
        key: sorted(
            (
                reason.producer
                for reason in explanation.reasons
                if reason.producer is not None and reason.producer in tasks
            ),
            key=lambda k: tasks[k].name,
            reverse=True,
        )
        for key, explanation in explanations.items()
    }
    consumers = Counter(parent for group in parents.values() for parent in group)
    expanded = set()
    for root in sorted(tasks.keys() - consumers.keys(), key=lambda k: tasks[k].name):
        pending = [(root, 0)]
        while pending:
            key, depth = pending.pop()
            # Bound indentation so long chains remain readable on narrow terminals.
            indent = min(depth * 2, 16)
            label = Text(" " * indent)
            if depth:
                label.append("↳ " if indent == depth * 2 else f"↳ [{depth}] ")
            label.append(format_task_name(tasks[key], editor_url_scheme))
            if key in expanded:
                label.append(" (shown above)", style="dim")
                yield label
                continue
            expanded.add(key)
            yield label
            for reason in explanations[key].reasons:
                if reason.producer not in tasks:
                    reason.verbose = verbose
                    yield Padding(reason, (0, 0, 0, indent), expand=False)

            upstream = parents[key]
            if depth and verbose < 2 and len(upstream) == 1:  # noqa: PLR2004
                parent, skipped = _collapse_chain(upstream[0], explanations, consumers)
                if skipped:
                    noun = "task" if skipped == 1 else "tasks"
                    yield Text(
                        " " * min(indent + 2, 16) + f"⋮ {skipped} intermediate {noun}",
                        style="dim",
                    )
                upstream = [parent]
            pending.extend((parent, depth + 1) for parent in upstream)
        yield Text()


@hookimpl(tryfirst=True)
def pytask_execute_log_end(session: Session, reports: list[ExecutionReport]) -> None:
    """Log explanations if --explain flag is set."""
    if not session.config["explain"]:
        return

    if terminal.compact(session):
        _print_plan(session, reports)
    else:
        _print_grouped_explanations(session, reports)


def _print_grouped_explanations(
    session: Session, reports: list[ExecutionReport]
) -> None:
    """Group outcomes and trace tasks that would run back to their causes."""
    console.print(Text("Explanation", style="bold cyan"))
    console.print()

    # Collect all reports with explanations
    reports_with_explanations = [
        report for report in reports if "explanation" in report.task.attributes
    ]

    if not reports_with_explanations:
        console.print("No tasks require execution - everything is up to date.")
        return

    # Group by outcome
    would_execute = [
        r
        for r in reports_with_explanations
        if r.outcome == TaskOutcome.WOULD_BE_EXECUTED
    ]
    skipped = [
        r
        for r in reports_with_explanations
        if r.outcome in (TaskOutcome.SKIP, TaskOutcome.SKIP_PREVIOUS_FAILED)
    ]
    unchanged = [
        r for r in reports_with_explanations if r.outcome == TaskOutcome.SKIP_UNCHANGED
    ]
    persisted = [
        r for r in reports_with_explanations if r.outcome == TaskOutcome.PERSISTENCE
    ]

    verbose = session.config.get("verbose", 1)
    editor_url_scheme = session.config.get("editor_url_scheme", "no_link")

    for group, heading, style in (
        (
            would_execute,
            "Tasks that would be executed",
            TaskOutcome.WOULD_BE_EXECUTED.style,
        ),
        (skipped, "Skipped tasks", TaskOutcome.SKIP.style),
        (persisted, "Persisted tasks", TaskOutcome.PERSISTENCE.style),
        (unchanged, "Tasks with no changes", TaskOutcome.SKIP_UNCHANGED.style),
    ):
        if not group:
            continue
        if (group is persisted or group is unchanged) and verbose < 2:  # noqa: PLR2004
            if verbose:
                console.print(
                    Text(
                        f"{heading} · {len(group)}  (use -vv to show details)",
                        style="dim",
                    )
                )
            continue
        console.print(Text(f"{heading} · {len(group)}", style=style))
        if group is would_execute:
            for item in _causal_explanations(group, verbose, editor_url_scheme):
                console.print(item)
            continue
        for report in group:
            explanation = report.task.attributes["explanation"]
            explanation.task = report.task
            explanation.outcome = report.outcome
            explanation.verbose = verbose
            explanation.editor_url_scheme = editor_url_scheme
            console.print(explanation)
        console.print()


def _print_plan(session: Session, reports: list[ExecutionReport]) -> None:
    """Keep decisions and reasons together in execution order."""
    names = Counter(report.task.name.rpartition("::")[2] for report in reports)
    previous = None
    for report in reports:
        task = report.task
        module, separator, _ = task.name.rpartition("::")
        if module != previous:
            if previous is not None:
                console.print()
            if module:
                console.print(Text(module, style="dim"))
            previous = module
        name = format_task_name(task, session.config["editor_url_scheme"])[
            len(module + separator) :
        ]
        marker, color = terminal.task_marker(report.outcome)
        console.print(Text.assemble((f"{marker} ", color), name))
        for reason in _plan_reasons(session, report, names):
            console.print(Text(f"  {reason}", style=terminal.CONTEXT))
    if reports:
        console.print()


def _plan_reasons(
    session: Session, report: ExecutionReport, names: Counter[str]
) -> Iterator[str]:
    messages = {
        TaskOutcome.SKIP: "Skipped by marker.",
        TaskOutcome.SKIP_PREVIOUS_FAILED: "A previous task failed.",
        TaskOutcome.SKIP_UNCHANGED: "No changes detected.",
        TaskOutcome.PERSISTENCE: "Products exist and are persisted.",
    }
    if report.outcome in messages:
        yield messages[report.outcome]
        return
    explanation = report.task.attributes.get("explanation")
    if not explanation or report.outcome == TaskOutcome.FAIL:
        return
    reasons = explanation.reasons
    root = session.config["root"].as_posix() + "/"
    if any(r.reason == "unrecorded" for r in reasons) and all(
        r.reason == "unrecorded" for r in reasons
    ):
        yield "Not recorded in pytask.lock."
    for reason in reasons:
        name = reason.node_name.removeprefix(root).removeprefix(
            session.config["root"].name + "/"
        )
        if reason.reason == "cascade":
            short = name.rpartition("::")[2]
            yield f"{name if names[short] > 1 else short} would run."
        elif reason.reason == "missing":
            yield f"{name} is missing."
        elif reason.reason == "changed":
            subject = "Task source" if reason.node_type == "source" else name
            yield f"{subject} changed since the last run."
        elif reason.reason == "first_run":
            yield "First execution."
        elif reason.reason == "forced":
            yield "Forced by --force."
