"""Rich rendering for session headers and compact interactive builds."""

from __future__ import annotations

import platform
import sys
from collections import Counter
from dataclasses import dataclass
from time import perf_counter
from typing import TYPE_CHECKING

import pluggy
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

import _pytask
from _pytask.console import console
from _pytask.console import format_task_name
from _pytask.outcomes import TaskOutcome
from _pytask.traceback import Traceback
from _pytask.traceback import exception_summary

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pluggy._manager import DistFacade

    from _pytask.dag_integrity import IntegrityIssue
    from _pytask.node_protocols import PTask
    from _pytask.reports import ExecutionReport
    from _pytask.session import Session


PROGRESS_DELAY = 0.3

# Use the terminal palette so user themes and NO_COLOR remain effective.
INFO = "cyan"
SUCCESS = "green"
ERROR = "red"
CAUTION = "yellow"
CONTEXT = "dim"
SECTION_RULE = "#995f68"
WARNING_RULE = "#997541"
ITEM_SEPARATOR = "#5d6878"


@dataclass(frozen=True)
class CollectionHeader:
    session: Session
    started: float
    total: int
    spinner: Spinner
    errors: int

    def __rich__(self) -> Table:
        if not self.errors and perf_counter() - self.started < PROGRESS_DELAY:
            return header(self.session, None)
        return header(
            self.session, self.total, spinner=self.spinner, errors=self.errors
        )


def compact(session: Session) -> bool:
    return (
        (console.is_interactive or console.is_jupyter)
        and console.encoding.lower().replace("-", "") == "utf8"
        and session.config.get("command")
        in {"build", "collect", "profile", "lock", "clean", "dag", "markers"}
        and session.config.get("verbose", 1) == 1
    )


@dataclass(frozen=True)
class Elapsed:
    """Render a clock from a fixed start time without reading mutable task state."""

    started: float
    prefix: str = ""

    def __rich__(self) -> Text:
        return Text(f"{self.prefix}{perf_counter() - self.started:.2f}s", style=CONTEXT)


def line(left: Text, right: str | Elapsed | Spinner) -> Table:
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(ratio=1, overflow="fold")
    grid.add_column(justify="right", style=CONTEXT, no_wrap=True)
    grid.add_row(left, Text(right) if isinstance(right, str) else right)
    return grid


def print_session_info(session: Session) -> None:
    """Print the full header outside compact mode."""
    console.rule("Start pytask session", style="default")
    console.print(
        f"Platform: {sys.platform} -- Python {platform.python_version()}, "
        f"pytask {_pytask.__version__}, pluggy {pluggy.__version__}",
        highlight=False,
        soft_wrap=True,
    )
    console.print(f"Root: {session.config['root']}")
    if session.config["config"] is not None:
        console.print(f"Configuration: {session.config['config']}")

    plugin_info = session.config["pm"].list_plugin_distinfo()
    if plugin_info:
        formatted_plugins_w_versions = ", ".join(
            _format_plugin_names_and_versions(plugin_info)
        )
        console.print(f"Plugins: {formatted_plugins_w_versions}")


def print_section_heading(label: str, *, warning: bool = False) -> None:
    """Print a compact section heading followed by a muted rule."""
    color = CAUTION if warning else ERROR
    rule = "─" * max(1, console.width - len(label) - 1)
    console.print(
        Text.assemble(
            (f"{label} ", f"bold {color}"),
            (rule, WARNING_RULE if warning else SECTION_RULE),
        )
    )
    console.print()


def print_item_divider() -> None:
    """Separate repeated items within a compact error section."""
    console.print(Text("·" * console.width, style=ITEM_SEPARATOR))
    console.print()


def _format_plugin_names_and_versions(
    plugininfo: list[tuple[str, DistFacade]],
) -> list[str]:
    """Format name and version of loaded plugins."""
    values: list[str] = []
    for _, dist in plugininfo:
        # Gets us name and version!
        name = f"{dist.project_name}-{dist.version}"
        # Questionable convenience, but it keeps things short.
        name = name.removeprefix("pytask-")
        # We decided to print python package names they can have more than one plugin.
        if name not in values:
            values.append(name)
    return values


def header(
    session: Session,
    total: int | None,
    *,
    spinner: Spinner | None = None,
    errors: int = 0,
) -> Table:
    title = Text.assemble(
        ("pytask", f"bold {INFO}"),
        (f" {_pytask.__version__} · {session.config['root'].name}", CONTEXT),
    )
    for extra in session.header_extras:
        title.append(f" · {extra}", style=CONTEXT)
    title.no_wrap = True
    title.overflow = "ellipsis"
    if total is None:
        return line(title, "")
    count = "1 task" if total == 1 else f"{total} tasks"
    if spinner is None:
        if title.cell_len + len(count) + 4 <= console.width:
            title.append(f" · {count}", style=CONTEXT)
            return line(title, "")
        return line(title, count)
    label = Text(count if total else "collecting")
    if errors:
        label.append(
            " · 1 error" if errors == 1 else f" · {errors} errors", style=ERROR
        )
    spinner.update(text=label)
    return line(title, spinner)


_LABELS = {
    TaskOutcome.FAIL: ("failed", f"bold {ERROR}"),
    TaskOutcome.SUCCESS: ("succeeded", SUCCESS),
    TaskOutcome.WOULD_BE_EXECUTED: ("would run", INFO),
    TaskOutcome.SKIP_UNCHANGED: ("unchanged", CONTEXT),
    TaskOutcome.SKIP: ("skipped", CAUTION),
    TaskOutcome.SKIP_PREVIOUS_FAILED: ("blocked", CAUTION),
    TaskOutcome.PERSISTENCE: ("persisted", CONTEXT),
}


def summary(
    counts: Mapping[TaskOutcome, int], *, warnings: int = 0, integrity_errors: int = 0
) -> Text:
    parts = [
        Text(f"{counts[outcome]} {label}", style=style)
        for outcome, (label, style) in _LABELS.items()
        if counts.get(outcome)
    ]
    if integrity_errors:
        noun = "error" if integrity_errors == 1 else "errors"
        parts.insert(
            0, Text(f"{integrity_errors} DAG integrity {noun}", style=f"bold {ERROR}")
        )
    if not parts:
        parts.append(Text("0 tasks"))
    if warnings:
        noun = "warning" if warnings == 1 else "warnings"
        parts.append(Text(f"{warnings} {noun}", style=CAUTION))
    return Text(" · ", style=CONTEXT).join(parts)


@dataclass(frozen=True)
class ExecutionDisplay:
    """Let Rich reveal progress during a long task without polling task state."""

    table: Table
    counts: Counter[TaskOutcome]
    total: int
    running: int
    pending: int
    started: float

    def __rich__(self) -> Table:
        if perf_counter() - self.started < PROGRESS_DELAY:
            return self.table
        grid = Table.grid(expand=True)
        if self.table.rows:
            grid.add_row(self.table)
            grid.add_row()
        grid.add_row(
            progress(self.counts, self.total, self.running, self.pending, self.started)
        )
        return grid


def progress(
    counts: Counter[TaskOutcome], total: int, running: int, pending: int, started: float
) -> Table:
    elapsed = perf_counter() - started
    done = counts.total()
    waiting = max(0, total - done - running - pending)
    detail = summary(counts) if done else Text()
    for count, label, style in [
        (running, "running", INFO),
        (pending, "pending", CONTEXT),
        (waiting, "waiting", CONTEXT),
    ]:
        if count:
            if detail:
                detail.append(" · ", CONTEXT)
            detail.append(f"{count} {label}", style)
    if done == total:
        return line(detail, f"{elapsed:.2f}s")
    clock = f"{done}/{total}  {elapsed:.2f}s"
    available = console.width - len(clock) - 1
    if detail.cell_len > available:
        detail = Text(f"{running} running", style=INFO)
    width = available - detail.cell_len - 2
    if width <= 0:
        return line(detail, clock)
    bar = Text()
    scale = max(total, done + running + pending, 1)
    n = 0
    for count, style in [
        *((counts[key], style) for key, (_, style) in _LABELS.items()),
        (running, INFO),
        (waiting + pending, CONTEXT),
    ]:
        n += count
        end = round(width * n / scale)
        bar.append("━" * (end - len(bar)), style)
    return line(Text.assemble(detail, "  ", bar), clock)


def task_marker(outcome: TaskOutcome) -> tuple[str, str]:
    if outcome == TaskOutcome.SUCCESS:
        return "✓", SUCCESS
    if outcome == TaskOutcome.FAIL:
        return "✗", f"bold {ERROR}"
    if outcome == TaskOutcome.WOULD_BE_EXECUTED:
        return "\u203a", INFO
    return "\u2013", _LABELS[outcome][1]


def task_row(
    table: Table,
    name: Text,
    previous: str,
    marker: tuple[str, str] | None,
    duration: float | Elapsed | None,
) -> str:
    module, _, _ = name.plain.partition("::")
    if "::" not in name.plain:
        module = ""
    if module:
        name = name[len(module) + 2 :]
    if previous != module and table.rows:
        table.add_row()
    if module and module != previous:
        table.add_row(Text(module, style=CONTEXT))
    start = name.plain.find("[")
    if start >= 0:
        name.stylize("magenta", start)
    table.add_row(
        Spinner("dots", text=Text.assemble(" ", name), style=INFO)
        if marker is None
        else Text.assemble((marker[0] + " ", marker[1]), name),
        duration
        if duration is None or isinstance(duration, Elapsed)
        else Text(f"{duration:.2f}s", style=CONTEXT),
    )
    return module


def print_integrity_errors(session: Session) -> None:
    """Render the session diagnostics while the audit is still available."""
    audit = session._dag_integrity
    scheme = session.config["editor_url_scheme"]
    for index, message in enumerate(session.dag_integrity_errors):
        if index and compact(session):
            print_item_divider()
        diagnostic = audit.diagnostics.get(message) if audit else None
        if diagnostic is None:
            console.print(Text(message, style=ERROR))
            continue
        task, issue = diagnostic
        if compact(session):
            console.print(Text(issue.title, style="bold"))
            console.print()
            console.print(format_task_name(task, scheme))
            subject = issue.subject.removeprefix(f"{session.config['root'].name}/")
            console.print(Text(f"  {subject}", style=CONTEXT))
            _print_directory_changes(issue, scheme)
            console.print()
        elif issue.error is None:
            console.print(Text(message))
        else:
            console.print(Text(f"{task.name}: {issue.title} {issue.subject!r}"))
        if issue.error is not None:
            error = issue.error
            info = (type(error), error, error.__traceback__)
            mode = session.config["tb"]
            if mode == "no":
                console.print(Text(exception_summary(info)))
            else:
                console.print(Traceback(info, mode=mode))
            console.print()


def _print_directory_changes(issue: IntegrityIssue, scheme: str) -> None:
    for change in issue.changes:
        console.print()
        marker = "+" if change.gained else "\u2212"
        for path in change.files:
            console.print(Text.assemble((f"  {marker} ", CAUTION), path))
        if change.omitted:
            console.print(Text(f"    … and {change.omitted} more", style=CONTEXT))
        if change.producer:
            _print_producer(change.producer, scheme)
    if issue.producer:
        _print_producer(issue.producer, scheme)
    if issue.advice:
        console.print()
        bullets = Table.grid()
        bullets.add_column(no_wrap=True)
        bullets.add_column(overflow="fold")
        for hint in issue.advice:
            text = Text(hint)
            text.highlight_regex(r"@task\(after=.*\)", style=INFO)
            bullets.add_row("  • ", text)
        console.print(bullets)


def _print_producer(task: PTask, scheme: str) -> None:
    console.print(
        Text.assemble(("    Produced by ", CONTEXT), format_task_name(task, scheme))
    )


def print_failures(failures: list[ExecutionReport], *, show_traceback: bool) -> None:
    """Keep the compact index in the same order as the detailed reports."""
    show_reports = show_traceback and bool(failures)
    show_index = len(failures) > 1
    if not show_reports and not show_index:
        return
    print_section_heading("Task failures")
    if show_reports:
        for index, report in enumerate(failures):
            if index:
                print_item_divider()
            console.print(report, markup=False, highlight=False)

    if not show_index:
        return
    names = [format_task_name(r.task, r.editor_url_scheme) for r in failures]
    short = [name.plain.partition("::")[2] or name.plain for name in names]
    occurrences = Counter(short)
    table = Table.grid(padding=(0, 2))
    table.add_column(overflow="fold")
    table.add_column(overflow="fold")
    for report, name, label in zip(failures, names, short, strict=True):
        display_name = name[-len(label) :] if occurrences[label] == 1 else name
        error = exception_summary(report.exc_info, message=False)
        table.add_row(
            Text.assemble(("✗  ", "bold red"), display_name),
            Text(error, style="dim"),
        )
    console.print(table)
    console.print()
