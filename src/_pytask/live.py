"""Contains code related to live objects."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Annotated
from typing import Any
from typing import NamedTuple

import click
from msgspec import Meta
from rich.box import ROUNDED
from rich.errors import LiveError
from rich.live import Live
from rich.status import Status
from rich.style import Style
from rich.table import Table
from rich.text import Text

from _pytask.console import console
from _pytask.console import format_task_name
from _pytask.logging_utils import PROGRESS_ROUTES
from _pytask.logging_utils import TaskExecutionStatus
from _pytask.logging_utils import TaskProgress
from _pytask.outcomes import CollectionOutcome
from _pytask.outcomes import Exit
from _pytask.outcomes import TaskOutcome
from _pytask.pluginmanager import hookimpl

if TYPE_CHECKING:
    from collections.abc import Generator

    from _pytask.config.runtime import Config
    from _pytask.config.schema import ConfigSchema
    from _pytask.node_protocols import PTask
    from _pytask.reports import CollectionReport
    from _pytask.reports import ExecutionReport
    from _pytask.session import Session


_LIVE_DISPLAY_OWNER: LiveManager | None = None


@hookimpl
def pytask_register_config_options(schema: ConfigSchema) -> None:
    """Register live table configuration options."""
    from _pytask.config.schema import Option  # noqa: PLC0415

    schema.register(
        Option[Annotated[int, Meta(ge=0)]](
            "n_entries_in_table",
            default=15,
            help=(
                "How many entries to display in the table during the execution. "
                "Tasks which are running are always displayed."
            ),
            commands=("build",),
            cli=click.Option(["--n-entries-in-table"], type=int),
        ),
        Option[bool](
            "sort_table",
            default=True,
            help="Sort the table of tasks at the end of the execution.",
            commands=("build",),
            cli=click.Option(["--sort-table/--do-not-sort-table"], is_flag=True),
        ),
    )


@hookimpl
def pytask_post_parse(config: Config) -> None:
    """Post-parse the configuration."""
    live_manager = LiveManager()
    config["pm"].register(live_manager, "live_manager")

    if config["verbose"] >= 1:
        live_execution = LiveExecution(
            live_manager=live_manager,
            n_entries_in_table=config["n_entries_in_table"],
            verbose=config["verbose"],
            editor_url_scheme=config["editor_url_scheme"],
            render_immediately=console.is_interactive,
            sort_final_table=config["sort_table"],
        )
        config["pm"].register(live_execution, "live_execution")

    live_collection = LiveCollection(
        live_manager=live_manager, render_immediately=console.is_interactive
    )
    config["pm"].register(live_collection, "live_collection")


@hookimpl(wrapper=True)
def pytask_execute(session: Session) -> Generator[None, None, None]:
    if session.config["verbose"] >= 1:
        live_execution = session.config["pm"].get_plugin("live_execution")
        if live_execution:
            live_execution.progress_routes = session.config.stash.get(
                PROGRESS_ROUTES, set()
            )
            live_execution.n_tasks = len(session.tasks)
    return (yield)


@dataclass(eq=False)
class LiveManager:
    """A class for live displays during a session.

    This class allows to display live information during a session and handles the
    interaction with the `_pytask.debugging.PytaskPDB`.

    The renderable is not updated automatically for two reasons.

    1. Usually, the duration of tasks is highly heterogeneous and there are probably not
       many tasks which last much less than a second. Therefore, updating the renderable
       automatically by a fixed time interval seems unnecessary.

    2. To update the renderable automatically a thread is started which pushes the
       updates. When a task is run simultaneously and capturing is activated, all
       updates will be captured and added to the stdout of the task instead of printed
       to the terminal.

    """

    _live: Live = field(
        default_factory=lambda: Live(
            renderable=None, console=console, auto_refresh=False
        )
    )

    def start(self) -> None:
        global _LIVE_DISPLAY_OWNER  # noqa: PLW0603
        if _LIVE_DISPLAY_OWNER is not None and _LIVE_DISPLAY_OWNER is not self:
            msg = (
                "pytask tried to launch a second live display which is impossible. The "
                "issue occurs when you use pytask on the command line on a task module "
                "that uses the programmatic interface of pytask at the same time. "
                "Use either the command line or the programmatic interface."
            )
            raise Exit(msg)
        if self._live.is_started:
            _LIVE_DISPLAY_OWNER = self
            return
        try:
            self._live.start()
        except LiveError:
            msg = (
                "pytask tried to launch a second live display which is impossible. The "
                "issue occurs when you use pytask on the command line on a task module "
                "that uses the programmatic interface of pytask at the same time. "
                "Use either the command line or the programmatic interface."
            )
            raise Exit(msg) from None
        _LIVE_DISPLAY_OWNER = self

    def stop(self, transient: bool | None = None) -> None:
        global _LIVE_DISPLAY_OWNER  # noqa: PLW0603
        if transient is not None:
            self._live.transient = transient
        self._live.stop()
        if _LIVE_DISPLAY_OWNER is self:
            _LIVE_DISPLAY_OWNER = None

    def pause(self) -> None:
        self._live.transient = True
        self.stop()

    def resume(self) -> None:
        if not self._live.renderable:
            return
        self._live.transient = False
        self.start()

    def update(self, *args: Any, **kwargs: Any) -> None:
        self._live.update(*args, **kwargs)
        self._live.refresh()

    @property
    def is_started(self) -> bool:
        return self._live.is_started


@dataclass
class _TaskEntry:
    task: PTask
    status: TaskExecutionStatus
    progress: TaskProgress | None = None


class _ReportEntry(NamedTuple):
    name: str
    outcome: TaskOutcome
    task: PTask


@dataclass(eq=False, kw_only=True)
class LiveExecution:
    """A class for managing the table displaying task progress during the execution."""

    live_manager: LiveManager
    n_entries_in_table: int
    verbose: int
    editor_url_scheme: str
    progress_routes: set[str] = field(default_factory=set)
    initial_status: TaskExecutionStatus = TaskExecutionStatus.RUNNING
    sort_final_table: bool = False
    render_immediately: bool = True
    n_tasks: int | str = "x"
    _reports: list[_ReportEntry] = field(default_factory=list)
    _running_tasks: dict[str, _TaskEntry] = field(default_factory=dict)

    @hookimpl(wrapper=True)
    def pytask_execute_build(self) -> Generator[None, None, None]:
        """Wrap the execution with the live manager and yield a table at the end."""
        with self.display():
            return (yield)

    @contextmanager
    def display(self) -> Generator[None, None, None]:
        """Display progress for either execution engine."""
        self.live_manager.start()
        try:
            yield
        finally:
            # Cancelled futures can leave the loop without a task report.
            self._running_tasks.clear()
            self.live_manager.stop(transient=True)
            table = self._generate_table(
                reduce_table=False, sort_table=self.sort_final_table, add_caption=False
            )
            if table is not None:
                console.print(table)

    @hookimpl(tryfirst=True)
    def pytask_execute_task_log_start(self, task: PTask) -> bool:
        """Mark a new task as running."""
        status = self.initial_status
        if (
            self.progress_routes
            and task.attributes.get("_executor") in self.progress_routes
        ):
            status = TaskExecutionStatus.PENDING
        self.add_task(new_running_task=task, status=status)
        return True

    @hookimpl
    def pytask_execute_task_log_end(self, report: ExecutionReport) -> bool:
        """Mark a task as being finished and update outcome."""
        self.update_report(report)
        return True

    def _generate_table(
        self, reduce_table: bool, sort_table: bool, add_caption: bool
    ) -> Table | None:
        """Generate the table.

        First, display all completed tasks and, then, all running tasks.

        The number of entries can be limited. All running tasks are always displayed and
        if more entries are requested, the list is filled up with completed tasks.

        """
        n_reports_to_display = self.n_entries_in_table - len(self._running_tasks)

        if self.verbose < 2:  # noqa: PLR2004
            reports = [
                report
                for report in self._reports
                if report.outcome
                not in (
                    TaskOutcome.SKIP,
                    TaskOutcome.SKIP_UNCHANGED,
                    TaskOutcome.SKIP_PREVIOUS_FAILED,
                    TaskOutcome.PERSISTENCE,
                )
            ]
        else:
            reports = self._reports

        if not reduce_table:
            relevant_reports = reports
        elif n_reports_to_display >= 1:
            relevant_reports = reports[-n_reports_to_display:]
        else:
            relevant_reports = []

        if sort_table:
            relevant_reports.sort(key=lambda report: report.name)

        table: Table | None
        if add_caption:
            table = Table(
                caption=Text(
                    f"Completed: {len(self._reports)}/{self.n_tasks}",
                    style=Style(dim=True, italic=False),
                ),
                caption_justify="right",
                caption_style=None,
                box=ROUNDED,
            )
        else:
            table = Table(box=ROUNDED)

        table.add_column("Task", overflow="fold")
        table.add_column("Outcome")
        for report in relevant_reports:
            table.add_row(
                format_task_name(report.task, editor_url_scheme=self.editor_url_scheme),
                Text(report.outcome.symbol, style=report.outcome.style),
            )
        for task_entry in self._running_tasks.values():
            table.add_row(
                format_task_name(
                    task_entry.task, editor_url_scheme=self.editor_url_scheme
                ),
                self._status_text(task_entry),
            )

        # If the table is empty, do not display anything.
        if table.rows == []:
            return None
        return table

    def _update_table(
        self,
        reduce_table: bool = True,
        sort_table: bool = False,
        add_caption: bool = True,
    ) -> None:
        """Regenerate the table."""
        table = self._generate_table(
            reduce_table=reduce_table, sort_table=sort_table, add_caption=add_caption
        )
        self.live_manager.update(table)

    def add_task(self, new_running_task: PTask, status: TaskExecutionStatus) -> None:
        """Add a new running task."""
        self._running_tasks[new_running_task.signature] = _TaskEntry(
            task=new_running_task, status=status
        )
        if self.render_immediately:
            self._update_table()

    def _status_text(self, entry: _TaskEntry) -> Text:
        parts = [entry.status.value]
        progress = entry.progress
        if progress is not None:
            if progress.external_id:
                parts.append(progress.external_id)
            if self.verbose >= 2 and progress.detail:  # noqa: PLR2004
                parts.append(progress.detail)
        return Text(" · ".join(parts))

    def update_task(self, signature: str, status: TaskExecutionStatus) -> None:
        """Update a single task's status."""
        self.update_progress({signature: TaskProgress(status)})

    def update_progress(self, updates: dict[str, TaskProgress]) -> None:
        """Apply a batch on the coordinator and refresh at most once."""
        for signature, progress in updates.items():
            if entry := self._running_tasks.get(signature):
                entry.status = progress.status
                entry.progress = progress
        if self.render_immediately:
            self._update_table()

    def update_report(self, new_report: ExecutionReport) -> None:
        """Update the status of a running task by adding its report."""
        self._running_tasks.pop(new_report.task.signature)
        self._reports.append(
            _ReportEntry(
                name=new_report.task.name,
                outcome=new_report.outcome,
                task=new_report.task,
            )
        )
        if self.render_immediately:
            self._update_table()


@dataclass(eq=False, kw_only=True)
class LiveCollection:
    """A class for managing the live status during the collection."""

    live_manager: LiveManager
    render_immediately: bool = True
    _n_collected_tasks: int = 0
    _n_errors: int = 0

    @hookimpl(wrapper=True)
    def pytask_collect(self) -> Generator[None, None, None]:
        """Start the status of the collection."""
        self.live_manager.start()
        return (yield)

    @hookimpl
    def pytask_collect_file_log(self, reports: list[CollectionReport]) -> None:
        """Update the status after a file is collected."""
        self._update_statistics(reports)
        self._update_status()

    @hookimpl(wrapper=True)
    def pytask_collect_log(self) -> Generator[None, None, None]:
        """Stop the live display when all tasks have been collected."""
        self.live_manager.stop(transient=True)
        return (yield)

    def _update_statistics(self, reports: list[CollectionReport]) -> None:
        """Update the statistics on collected tasks and errors."""
        for report in reports:
            if report.outcome == CollectionOutcome.SUCCESS:
                self._n_collected_tasks += 1
            else:
                self._n_errors += 1

    def _update_status(self) -> None:
        """Update the status."""
        if not self.render_immediately:
            return
        status = self._generate_status()
        self.live_manager.update(status)

    def _generate_status(self) -> Status:
        """Generate the status."""
        msg = f"Collected {self._n_collected_tasks} tasks."
        if self._n_errors > 0:
            msg += f" {self._n_errors} errors."
        return Status(msg, spinner="dots")
