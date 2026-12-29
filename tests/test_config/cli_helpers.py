from __future__ import annotations

import textwrap

import click

from _pytask.config.commands import pytask_extend_command_line_interface


@click.group()
def config_cli() -> None:
    """Root CLI with the config command group for isolated tests."""


pytask_extend_command_line_interface(config_cli)


def write_config(tmp_path, content: str):
    path = tmp_path / "pyproject.toml"
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path
