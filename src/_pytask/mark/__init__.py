"""Contains the main code for the markers plugin."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any

import click
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

from _pytask import __version__
from _pytask import terminal
from _pytask.click import ColoredCommand
from _pytask.click import get_command
from _pytask.console import console
from _pytask.dag_utils import task_and_preceding_tasks
from _pytask.exceptions import ConfigurationError
from _pytask.lockfile import build_portable_task_id
from _pytask.mark.expression import Expression
from _pytask.mark.structures import MARK_GEN
from _pytask.mark.structures import Mark
from _pytask.mark.structures import MarkDecorator
from _pytask.mark.structures import MarkGenerator
from _pytask.outcomes import ExitCode
from _pytask.pluginmanager import hookimpl
from _pytask.pluginmanager import storage
from _pytask.session import Session
from _pytask.shared import parse_markers

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet
    from pathlib import Path
    from typing import NoReturn

    from _pytask.dag_graph import DAG
    from _pytask.node_protocols import PTask


__all__ = [
    "MARK_GEN",
    "Expression",
    "Mark",
    "MarkDecorator",
    "MarkGenerator",
    "select_by_after_keyword",
    "select_by_keyword",
    "select_by_mark",
    "select_tasks_by_marks_and_expressions",
]


_MARKER_SIGNATURES = {
    "exclusive_group": "name, *, max_concurrent",
    "filterwarnings": "filter",
    "skip": "reason",
    "skipif": "condition, *, reason",
}


def _format_marker_name(name: str, *, prefix: str = "", name_style: str = "") -> Text:
    label = f"{prefix}{name}"
    arguments = _MARKER_SIGNATURES.get(name)
    if not arguments:
        return Text(label, style=name_style)
    return Text.assemble((label, name_style), (f"({arguments})", terminal.CONTEXT))


@click.command(cls=ColoredCommand)
def markers(**raw_config: Any) -> NoReturn:
    """Show all registered markers."""
    raw_config["command"] = "markers"
    pm = storage.get()

    try:
        config = pm.hook.pytask_configure(pm=pm, raw_config=raw_config)
        session = Session.from_config(config)

    except (ConfigurationError, Exception):  # noqa: BLE001  # pragma: no cover
        console.print_exception()
        session = Session(exit_code=ExitCode.CONFIGURATION_FAILED)

    else:
        if terminal.compact(session):
            count = f" · {len(config['markers'])} markers"
            title = Text("pytask", style=f"bold {terminal.INFO}")
            version = f" {__version__}"
            if len(title) + len(version) + len(count) > console.width:
                version = ""
            console.print(Text.assemble(title, (version + count, terminal.CONTEXT)))
            console.print()
            for name, description in config["markers"].items():
                console.print(
                    _format_marker_name(name, name_style=f"bold {terminal.INFO}")
                )
                if description:
                    console.print(Padding.indent(Text.from_markup(description), 2))
                console.print()
        else:
            table = Table("Marker", "Description", leading=1)
            for name, description in config["markers"].items():
                table.add_row(
                    _format_marker_name(name, prefix="pytask.mark."), description
                )
            console.print(table)

    session.hook.pytask_unconfigure(session=session)
    sys.exit(session.exit_code)


@hookimpl
def pytask_extend_command_line_interface(cli: click.Group) -> None:
    """Add marker related options."""
    cli.add_command(markers)

    additional_build_parameters = [
        click.Option(
            ["--strict-markers"],
            is_flag=True,
            help="Raise errors for unknown markers.",
            default=False,
        ),
        click.Option(
            ["-m", "marker_expression"],
            metavar="MARKER_EXPRESSION",
            type=str,
            help="Select tasks via marker expressions.",
            default=None,
        ),
        click.Option(
            ["-k", "expression"],
            metavar="EXPRESSION",
            type=str,
            help="Select tasks via expressions on task ids.",
            default=None,
        ),
    ]
    for command in ("build", "clean", "collect", "lock accept", "lock reset"):
        target = get_command(cli, command)
        target.params.extend(additional_build_parameters)


@hookimpl
def pytask_parse_config(config: dict[str, Any]) -> None:
    """Parse marker related options."""
    MARK_GEN.config = config


@hookimpl
def pytask_unconfigure() -> None:
    """Reset marker state after pytask is done."""
    MARK_GEN.config = None


@hookimpl
def pytask_post_parse(config: dict[str, Any]) -> None:
    config["markers"] = parse_markers(config["markers"])


@dataclass(slots=True)
class KeywordMatcher:
    """A matcher for keywords.

    Given a list of names, matches any substring of one of these names. The string
    inclusion check is case-insensitive.

    Matches the full task name, including the module path relative to the project
    root for tasks defined in files. Also matches marker names and the names of
    attributes assigned to the task function.
    """

    _names: AbstractSet[str]

    @classmethod
    def from_task(cls, task: PTask, root: Path) -> KeywordMatcher:
        # A generator can change the shortest unique display name during a build.
        mapped_names = {build_portable_task_id(task, root)}

        # Add the names attached to the current function through direct assignment.
        mapped_names.update(task.function.__dict__)

        # Add the markers to the keywords as we no longer handle them correctly.
        mapped_names.update(mark.name for mark in task.markers)

        return cls(mapped_names)

    def __call__(self, subname: str, /, **kwargs: str | int | bool | None) -> bool:
        subname = subname.lower()
        names = (name.lower() for name in self._names)

        return not kwargs and any(subname in name for name in names)


def select_by_keyword(session: Session, dag: DAG) -> set[str] | None:
    """Deselect tests by keywords."""
    keywordexpr = session.config["expression"]
    if not keywordexpr:
        return None

    try:
        expression = Expression.compile_(keywordexpr)
    except SyntaxError as e:
        msg = (
            f"Wrong expression passed to '-k': {e.text}: at column {e.offset}: {e.msg}"
        )
        raise ValueError(msg) from None
    if expression.has_keyword_arguments():
        msg = "Keyword expressions do not support call parameters."
        raise ValueError(msg)

    remaining: set[str] = set()
    for task in session.tasks:
        if expression.evaluate(KeywordMatcher.from_task(task, session.config["root"])):
            remaining.update(task_and_preceding_tasks(task.signature, dag))

    return remaining


def select_by_after_keyword(session: Session, after: str) -> set[str]:
    """Select tasks defined by the after keyword."""
    try:
        expression = Expression.compile_(after)
    except SyntaxError as e:
        msg = (
            f"Wrong expression passed to 'after': {e.text}: "
            f"at column {e.offset}: {e.msg}"
        )
        raise ValueError(msg) from None
    if expression.has_keyword_arguments():
        msg = "Keyword expressions do not support call parameters."
        raise ValueError(msg)

    ancestors: set[str] = set()
    for task in session.tasks:
        if after and expression.evaluate(
            KeywordMatcher.from_task(task, session.config["root"])
        ):
            ancestors.add(task.signature)

    return ancestors


_NOT_SET = object()


@dataclass(slots=True)
class MarkMatcher:
    """A matcher for markers which are present.

    Tries to match on any marker names, attached to the given task.

    """

    own_mark_name_mapping: dict[str, list[Mark]]

    @classmethod
    def from_task(cls, task: PTask) -> MarkMatcher:
        mark_name_mapping: dict[str, list[Mark]] = {}
        for mark in task.markers:
            mark_name_mapping.setdefault(mark.name, []).append(mark)
        return cls(mark_name_mapping)

    def __call__(self, name: str, /, **kwargs: str | int | bool | None) -> bool:
        for mark in self.own_mark_name_mapping.get(name, []):
            if all(
                mark.kwargs.get(key, _NOT_SET) == value for key, value in kwargs.items()
            ):
                return True
        return False


def select_by_mark(session: Session, dag: DAG) -> set[str] | None:
    """Deselect tests by marks."""
    matchexpr = session.config["marker_expression"]
    if not matchexpr:
        return None

    try:
        expression = Expression.compile_(matchexpr)
    except SyntaxError as e:
        msg = (
            f"Wrong expression passed to '-m': {e.text}: at column {e.offset}: {e.msg}"
        )
        raise ValueError(msg) from None

    if session.config["strict_markers"]:
        unknown_markers = expression.idents() - session.config["markers"].keys()
        if unknown_markers:
            unknown = ", ".join(sorted(unknown_markers))
            msg = (
                f"Unknown marker(s) in '-m' expression: {unknown}. "
                "Use 'pytask markers' to see available markers."
            )
            raise ValueError(msg)

    remaining: set[str] = set()
    for task in session.tasks:
        if expression.evaluate(MarkMatcher.from_task(task)):
            remaining.update(task_and_preceding_tasks(task.signature, dag))

    return remaining


def _deselect_others_with_mark(
    session: Session, remaining: set[str], mark: Mark
) -> None:
    """Deselect tasks."""
    for task in session.tasks:
        if task.signature not in remaining:
            task.markers.append(mark)


def select_tasks_by_marks_and_expressions(session: Session, dag: DAG) -> None:
    """Modify the tasks which are executed with expressions and markers."""
    remaining = select_by_keyword(session, dag)
    if remaining is not None:
        _deselect_others_with_mark(
            session, remaining, Mark("skip", (), {"reason": "Deselected by keyword."})
        )
    remaining = select_by_mark(session, dag)
    if remaining is not None:
        _deselect_others_with_mark(
            session, remaining, Mark("skip", (), {"reason": "Deselected by mark."})
        )
