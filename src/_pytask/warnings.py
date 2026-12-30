"""Contains code for capturing warnings.

The warning-capture plugin is adapted from pytest's ``_pytest.warnings`` module:
https://github.com/pytest-dev/pytest/blob/main/src/_pytest/warnings.py
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from rich.padding import Padding
from rich.panel import Panel

from _pytask.console import console
from _pytask.console import create_panel_title
from _pytask.pluginmanager import hookimpl
from _pytask.warnings_utils import WarningReport
from _pytask.warnings_utils import catch_warnings_for_item
from _pytask.warnings_utils import parse_filterwarnings

if TYPE_CHECKING:
    from collections.abc import Generator

    from rich.console import Console
    from rich.console import ConsoleOptions
    from rich.console import RenderResult

    from _pytask.config.runtime import Config
    from _pytask.config.schema import ConfigSchema
    from _pytask.node_protocols import PTask
    from _pytask.session import Session


@hookimpl
def pytask_config_schema(schema: ConfigSchema) -> None:
    """Register warning configuration options."""
    from _pytask.config.schema import CliOption  # noqa: PLC0415
    from _pytask.config.schema import Option  # noqa: PLC0415

    schema.register(
        Option(
            "disable_warnings",
            default=False,
            help="Disables the summary for warnings.",
            commands=("build",),
            cli=CliOption(("--disable-warnings",), is_flag=True),
        )
    )


@hookimpl
def pytask_parse_config(config: Config) -> None:
    """Parse the configuration."""
    config["filterwarnings"] = parse_filterwarnings(config.get("filterwarnings"))
    config["markers"]["filterwarnings"] = "Add a filter for a warning to a task."


@hookimpl
def pytask_post_parse(config: Config) -> None:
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
            renderable = _WarningsRenderable(session.warnings)
            panel = Panel(
                renderable, title=create_panel_title("Warnings"), style="warning"
            )
            console.print(panel)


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
        message_to_locations = {k: sorted(v) for k, v in msg_to_loc.items()}

        reduced_message_to_locations = {}
        for message, locations in message_to_locations.items():
            if len(locations) > self.max_locations:
                adjusted_locations = locations[: self.max_locations]
                n_more_locations = len(locations[self.max_locations :])
                adjusted_locations.append(f"... in {n_more_locations} more locations.")
            else:
                adjusted_locations = locations
            reduced_message_to_locations[message] = adjusted_locations

        for message, locations in reduced_message_to_locations.items():
            yield from locations
            yield Padding.indent(message, 4)
        yield (
            "[bold red]♥[/bold red] "
            "https://pytask-dev.rtfd.io/en/stable/how_to_guides/capture_warnings.html"
        )
