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

from _pytask.console import ARROW_RIGHT_ICON
from _pytask.console import BULLET_ICON
from _pytask.console import CHECK_MARK_ICON
from _pytask.console import LINE_ICON
from _pytask.console import VERTICAL_ELLIPSIS_ICON
from _pytask.console import console
from _pytask.console import format_task_name
from _pytask.console import get_icon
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
        bullet = get_icon(BULLET_ICON)
        if self.reason == "missing":
            yield Text(f"  {bullet} {self.node_name}: Missing")
        elif self.reason == "unrecorded":
            yield Text(f"  {bullet} {self.node_name}: Not recorded in pytask.lock")
        elif self.reason == "changed":
            if self.verbose >= 2 and "old_hash" in self.details:  # noqa: PLR2004
                yield Text(f"  {bullet} {self.node_name}: Changed")
                yield Text(f"    Previous hash: {self.details['old_hash'][:8]}...")
                yield Text(f"    Current hash:  {self.details['new_hash'][:8]}...")
            else:
                yield Text(f"  {bullet} {self.node_name}: Changed")
        elif self.reason == "first_run":
            yield Text(f"  {bullet} First execution")
        elif self.reason == "forced":
            yield Text(f"  {bullet} Forced execution (--force flag)")
        elif self.reason == "cascade":
            yield Text(f"  {bullet} Preceding {self.node_name} would be executed")
        else:
            yield Text(f"  {bullet} {self.node_name}: {self.reason}")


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
        bullet = get_icon(BULLET_ICON)
        check_mark = get_icon(CHECK_MARK_ICON)

        # Format task name with proper styling and links
        if self.task:
            yield format_task_name(self.task, self.editor_url_scheme)
        else:
            yield Text("Unknown task")

        # Add explanation based on outcome
        if self.outcome == TaskOutcome.SKIP_UNCHANGED:
            yield Text(f"  {check_mark} No changes detected")
        elif self.outcome == TaskOutcome.PERSISTENCE:
            yield Text(f"  {bullet} Persisted (products exist, changes ignored)")
        elif self.outcome == TaskOutcome.SKIP:
            yield Text(f"  {bullet} Skipped by marker")
        elif not self.reasons:
            yield Text(f"  {check_mark} No changes detected")
        else:
            for reason in self.reasons:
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
    arrow = get_icon(ARROW_RIGHT_ICON)
    ellipsis = get_icon(VERTICAL_ELLIPSIS_ICON)
    expanded = set()
    for root in sorted(tasks.keys() - consumers.keys(), key=lambda k: tasks[k].name):
        pending = [(root, 0)]
        while pending:
            key, depth = pending.pop()
            # Bound indentation so long chains remain readable on narrow terminals.
            indent = min(depth * 2, 16)
            label = Text(" " * indent)
            if depth:
                label.append(
                    f"{arrow} " if indent == depth * 2 else f"{arrow} [{depth}] "
                )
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
                        " " * min(indent + 2, 16)
                        + f"{ellipsis} {skipped} intermediate {noun}",
                        style="dim",
                    )
                upstream = [parent]
            pending.extend((parent, depth + 1) for parent in upstream)
        yield Text()


@hookimpl(tryfirst=True)
def pytask_execute_log_end(  # noqa: C901, PLR0915
    session: Session, reports: list[ExecutionReport]
) -> None:
    """Log explanations if --explain flag is set."""
    if not session.config["explain"]:
        return

    console.print()
    console.rule(Text("Explanation", style="bold blue"), style="bold blue")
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

    if would_execute:
        console.rule(
            Text(
                f"{get_icon(LINE_ICON)} Tasks that would be executed",
                style=TaskOutcome.WOULD_BE_EXECUTED.style,
            ),
            align="left",
            style=TaskOutcome.WOULD_BE_EXECUTED.style,
        )
        console.print()
        for item in _causal_explanations(would_execute, verbose, editor_url_scheme):
            console.print(item)

    if skipped:
        console.rule(
            Text(f"{get_icon(LINE_ICON)} Skipped tasks", style=TaskOutcome.SKIP.style),
            align="left",
            style=TaskOutcome.SKIP.style,
        )
        console.print()
        for report in skipped:
            explanation = report.task.attributes["explanation"]
            explanation.task = report.task
            explanation.outcome = report.outcome
            explanation.verbose = verbose
            explanation.editor_url_scheme = editor_url_scheme
            console.print(explanation)
            console.print()

    if persisted and verbose >= 2:  # noqa: PLR2004
        console.rule(
            Text(
                f"{get_icon(LINE_ICON)} Persisted tasks",
                style=TaskOutcome.PERSISTENCE.style,
            ),
            align="left",
            style=TaskOutcome.PERSISTENCE.style,
        )
        console.print()
        for report in persisted:
            explanation = report.task.attributes["explanation"]
            explanation.task = report.task
            explanation.outcome = report.outcome
            explanation.verbose = verbose
            explanation.editor_url_scheme = editor_url_scheme
            console.print(explanation)
            console.print()
    elif persisted and verbose == 1:
        console.print(
            f"{len(persisted)} persisted task(s) (use -vv to show details)",
            highlight=False,
        )

    if unchanged and verbose >= 2:  # noqa: PLR2004
        console.rule(
            Text(
                f"{get_icon(LINE_ICON)} Tasks with no changes",
                style=TaskOutcome.SKIP_UNCHANGED.style,
            ),
            align="left",
            style=TaskOutcome.SKIP_UNCHANGED.style,
        )
        console.print()
        for report in unchanged:
            explanation = report.task.attributes["explanation"]
            explanation.task = report.task
            explanation.outcome = report.outcome
            explanation.verbose = verbose
            explanation.editor_url_scheme = editor_url_scheme
            console.print(explanation)
            console.print()
    elif unchanged and verbose == 1:
        console.print(
            f"{len(unchanged)} task(s) with no changes (use -vv to show details)",
            highlight=False,
        )
