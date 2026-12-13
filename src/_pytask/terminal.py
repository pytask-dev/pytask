"""Compact Rich output for interactive builds."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from rich.table import Table
from rich.text import Text

import _pytask
from _pytask.console import console
from _pytask.console import format_task_name
from _pytask.outcomes import TaskOutcome
from _pytask.traceback import exception_summary

if TYPE_CHECKING:
    from collections.abc import Mapping

    from rich.spinner import Spinner

    from _pytask.reports import ExecutionReport
    from _pytask.session import Session


def compact(session: Session) -> bool:
    return (
        console.is_interactive
        and console.encoding.lower().replace("-", "") == "utf8"
        and session.config.get("command") == "build"
        and session.config["verbose"] == 1
    )


def line(left: Text, right: str | Spinner) -> Table:
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(ratio=1, overflow="fold")
    grid.add_column(justify="right", style="dim", no_wrap=True)
    grid.add_row(left, Text(right) if isinstance(right, str) else right)
    return grid


def header(
    session: Session, total: int, *, spinner: Spinner | None = None, errors: int = 0
) -> Table:
    title = Text.assemble(
        ("pytask", "bold cyan"),
        (f" {_pytask.__version__} · {session.config['root'].name}", "dim"),
    )
    count = "1 task" if total == 1 else f"{total} tasks"
    if spinner is None:
        return line(title, count)
    label = Text(count if total else "collecting")
    if errors:
        label.append(
            " · 1 error" if errors == 1 else f" · {errors} errors", style="red"
        )
    spinner.update(text=label)
    return line(title, spinner)


_LABELS = {
    TaskOutcome.FAIL: ("failed", "bold red"),
    TaskOutcome.SUCCESS: ("succeeded", "green"),
    TaskOutcome.SKIP_UNCHANGED: ("unchanged", "dim"),
    TaskOutcome.SKIP: ("skipped", "yellow"),
    TaskOutcome.SKIP_PREVIOUS_FAILED: ("blocked", "yellow"),
    TaskOutcome.PERSISTENCE: ("persisted", "dim"),
    TaskOutcome.WOULD_BE_EXECUTED: ("would run", "cyan"),
}


def summary(counts: Mapping[TaskOutcome, int]) -> Text:
    parts = [
        Text(f"{counts[outcome]} {label}", style=style)
        for outcome, (label, style) in _LABELS.items()
        if counts.get(outcome)
    ]
    return Text(" · ", style="dim").join(parts) if parts else Text("0 tasks")


def progress(
    counts: Counter[TaskOutcome], total: int, running: int, pending: int, elapsed: float
) -> Table:
    done = counts.total()
    waiting = max(0, total - done - running - pending)
    bar = Text()
    width = max(1, console.width - len(f" {done}/{total}  {elapsed:.2f}s"))
    scale = max(total, done + running + pending, 1)
    n = 0
    for count, style in [
        *((counts[key], style) for key, (_, style) in _LABELS.items()),
        (running, "cyan"),
        (waiting + pending, "dim"),
    ]:
        n += count
        end = round(width * n / scale)
        bar.append("━" * (end - len(bar)), style)
    grid = Table.grid(expand=True)
    grid.add_row(line(bar, f"{done}/{total}  {elapsed:.2f}s"))
    detail = summary(counts) if done else Text()
    for count, label, style in [
        (running, "running", "cyan"),
        (pending, "pending", "dim"),
        (waiting, "waiting", "dim"),
    ]:
        if count:
            if detail:
                detail.append(" · ", "dim")
            detail.append(f"{count} {label}", style)
    grid.add_row(detail)
    return grid


def task_row(
    table: Table,
    name: Text,
    previous: str,
    marker: tuple[str, str],
    duration: float,
) -> str:
    symbol, style = marker
    module, _, _ = name.plain.partition("::")
    if "::" not in name.plain:
        module = ""
    if module:
        name = name[len(module) + 2 :]
    if previous != module and table.rows:
        table.add_row()
    if module and module != previous:
        table.add_row(Text(module, style="dim"))
    start = name.plain.find("[")
    if start >= 0:
        name.stylize("magenta", start)
    table.add_row(
        Text.assemble((symbol + "  ", style), name),
        Text(f"{duration:.2f}s", style="dim"),
    )
    return module


def print_failures(failures: list[ExecutionReport], *, show_traceback: bool) -> None:
    """Keep the compact index in the same order as the detailed reports."""
    if show_traceback:
        for report in failures:
            console.print(report, markup=False, highlight=False)

    if len(failures) <= 1:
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
