"""Contains code for capturing warnings.

The warning-capture plugin is adapted from pytest's ``_pytest.warnings`` module:
https://github.com/pytest-dev/pytest/blob/main/src/_pytest/warnings.py
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any

import click
from rich.padding import Padding
from rich.text import Text

from _pytask.console import console
from _pytask.pluginmanager import hookimpl
from _pytask.warnings_utils import WarningReport
from _pytask.warnings_utils import catch_warnings_for_item
from _pytask.warnings_utils import parse_filterwarnings

if TYPE_CHECKING:
    from collections.abc import Generator

    from rich.console import Console
    from rich.console import ConsoleOptions
    from rich.console import RenderResult

    from _pytask.node_protocols import PTask
    from _pytask.session import Session


@hookimpl
def pytask_extend_command_line_interface(cli: click.Group) -> None:
    """Extend the cli."""
    cli.commands["build"].params.extend(
        [
            click.Option(
                ["--disable-warnings"],
                is_flag=True,
                default=False,
                help="Disables the summary for warnings.",
            )
        ]
    )


@hookimpl
def pytask_parse_config(config: dict[str, Any]) -> None:
    """Parse the configuration."""
    config["filterwarnings"] = parse_filterwarnings(config.get("filterwarnings"))
    config["markers"]["filterwarnings"] = "Add a filter for a warning to a task."


@hookimpl
def pytask_post_parse(config: dict[str, Any]) -> None:
    """Activate the warnings plugin if not disabled."""
    if not config["disable_warnings"]:
        config["pm"].register(WarningsNameSpace)


class WarningsNameSpace:
    """A namespace for the warnings plugin."""

    @staticmethod
    @hookimpl(wrapper=True)
    def pytask_collect(session: Session) -> Generator[None, None, None]:
        """Catch warnings while executing a task."""
        with catch_warnings_for_item(session=session):
            return (yield)

    @staticmethod
    @hookimpl(wrapper=True)
    def pytask_execute_task(
        session: Session, task: PTask
    ) -> Generator[None, None, None]:
        """Catch warnings while executing a task."""
        with catch_warnings_for_item(session=session, task=task):
            return (yield)

    @staticmethod
    @hookimpl(trylast=True)
    def pytask_log_session_footer(session: Session) -> None:
        """Log warnings at the end of a session."""
        if session.warnings:
            console.print()
            console.print(
                Text(f"Warnings · {len(session.warnings)}", style="bold yellow")
            )
            console.print(_WarningsRenderable(session.warnings))


@dataclass
class _WarningsRenderable:
    """A renderable for warnings."""

    warnings: list[WarningReport]
    max_locations: int = 5

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        """Group, sort, and display warnings."""
        msg_to_loc = defaultdict(list)
        for warning in self.warnings:
            location = warning.id_ or "{}:{}".format(*warning.fs_location)
            msg_to_loc[warning.message].append(location)
        for message, occurrences in msg_to_loc.items():
            locations = sorted(set(occurrences))
            label = Text(message.rstrip(), style="warning")
            if len(occurrences) > 1:
                label = Text.assemble(
                    (f"{len(occurrences)} occurrences  ", "bold yellow"), label
                )
            yield label
            for location in locations[: self.max_locations]:
                yield Padding.indent(Text(location, style="dim"), 2)
            remaining = len(locations) - self.max_locations
            if remaining > 0:
                noun = "location" if remaining == 1 else "locations"
                yield Text(f"  … in {remaining} more {noun}", style="dim")
        yield Text(
            "https://pytask-dev.rtfd.io/en/stable/how_to_guides/capture_warnings.html",
            style="dim",
        )
