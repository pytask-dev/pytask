"""Contains everything related to reports."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import ClassVar
from typing import Self

from rich.cells import get_character_cell_size
from rich.rule import Rule
from rich.text import Text
from rich.theme import Theme

from _pytask.capture_utils import ShowCapture
from _pytask.console import format_task_name
from _pytask.exceptions import NodeNotFoundError
from _pytask.outcomes import CollectionOutcome
from _pytask.outcomes import TaskOutcome
from _pytask.traceback import OptionalExceptionInfo
from _pytask.traceback import Traceback
from _pytask.traceback import TracebackMode
from _pytask.traceback import exception_summary

if TYPE_CHECKING:
    from rich.console import Console
    from rich.console import ConsoleOptions
    from rich.console import RenderResult

    from _pytask.logging_utils import TaskProgress
    from _pytask.node_protocols import PNode
    from _pytask.node_protocols import PProvisionalNode
    from _pytask.node_protocols import PTask


@dataclass
class CollectionReport:
    """A collection report for a task."""

    outcome: CollectionOutcome
    node: PTask | PNode | PProvisionalNode | None = None
    exc_info: OptionalExceptionInfo | None = None

    @classmethod
    def from_exception(
        cls: type[CollectionReport],
        outcome: CollectionOutcome,
        exc_info: OptionalExceptionInfo,
        node: PTask | PNode | PProvisionalNode | None = None,
    ) -> CollectionReport:
        return cls(outcome=outcome, node=node, exc_info=exc_info)

    def __rich_console__(
        self, console: Console, console_options: ConsoleOptions
    ) -> RenderResult:
        header = "Error" if self.node is None else f"Could not collect {self.node.name}"
        assert self.exc_info is not None
        traceback = Traceback(self.exc_info)
        yield Text(header, style="bold red")
        yield traceback
        yield ""


@dataclass
class DagReport:
    """A report for an error during the creation of the DAG."""

    exc_info: OptionalExceptionInfo

    @classmethod
    def from_exception(cls, exc_info: OptionalExceptionInfo) -> DagReport:
        return cls(exc_info)

    def __rich_console__(
        self, console: Console, console_options: ConsoleOptions
    ) -> RenderResult:
        traceback = Traceback(self.exc_info)
        yield traceback


_COMPACT_TRACEBACK = Theme(
    {
        "traceback.border": "dim",
        "traceback.border.syntax_error": "dim",
        "traceback.group.border": "dim",
        "traceback.title": "dim",
    },
    inherit=False,
)


def _failure_line(name: Text, summary: str, width: int) -> Text:
    """Reserve room for the error and keep the most specific end of the task name."""
    error = Text(summary, style="red")
    # Leave some space for the task even when the message itself is very long.
    reserved = min(
        error.cell_len, max(width * 2 // 3, Text(summary.partition(":")[0]).cell_len)
    )
    budget = width - reserved - len(" - ")
    if budget <= 1:
        return error
    if name.cell_len > budget:
        remaining = budget - 1
        start = len(name)
        for char in reversed(name.plain):
            remaining -= get_character_cell_size(char)
            if remaining < 0:
                break
            start -= 1
        name = Text.assemble("…", name[start:])
    return Text.assemble(name, " - ", error)


@dataclass
class ExecutionReport:
    """A report for an executed task."""

    task: PTask
    outcome: TaskOutcome
    exc_info: OptionalExceptionInfo | None = None
    sections: list[tuple[str, str, str]] = field(default_factory=list)
    progress: TaskProgress | None = None

    editor_url_scheme: ClassVar[str] = "file"
    show_locals: ClassVar[bool] = False
    show_capture: ClassVar[ShowCapture] = ShowCapture.ALL
    compact: ClassVar[bool] = False
    tb: ClassVar[TracebackMode] = "auto"

    @property
    def missing_input(self) -> str | None:
        """Return the input for a grouped diagnostic if no output would be lost."""
        error = self.exc_info[1] if self.exc_info else None
        if (
            self.outcome == TaskOutcome.FAIL
            and isinstance(error, NodeNotFoundError)
            and not self.sections
        ):
            return error.missing_input
        return None

    @classmethod
    def from_task_and_exception(
        cls, task: PTask, exc_info: OptionalExceptionInfo
    ) -> Self:
        """Create a report from a task and an exception."""
        return cls(task, TaskOutcome.FAIL, exc_info, task.report_sections)

    @classmethod
    def from_task(cls, task: PTask) -> ExecutionReport:
        """Create a report from a task."""
        return cls(task, TaskOutcome.SUCCESS, None, task.report_sections)

    def __rich_console__(
        self, console: Console, console_options: ConsoleOptions
    ) -> RenderResult:
        task_name = format_task_name(
            task=self.task, editor_url_scheme=self.editor_url_scheme
        )
        text = Text.assemble("Task ", task_name, " failed", style="failed")
        assert self.exc_info is not None
        if self.tb == "no":
            return
        if self.tb == "line":
            yield _failure_line(
                task_name, exception_summary(self.exc_info), console_options.max_width
            )
            return
        traceback = Traceback(self.exc_info, mode=self.tb)

        if self.compact:
            yield Text.assemble(("✗  ", "bold red"), task_name)
        else:
            yield Rule(text, style=self.outcome.style)
        yield ""
        if self.compact:
            with console.use_theme(_COMPACT_TRACEBACK):
                yield traceback
        else:
            yield traceback
        yield ""

        for when, key, content in self.sections:
            if key in ("stdout", "stderr", "log") and self.show_capture in (
                ShowCapture(key),
                ShowCapture.ALL,
            ):
                label = f"Captured {key} during {when}"
                yield (
                    Text(label, style="dim")
                    if self.compact
                    else Rule(label, style="default")
                )
                yield content
