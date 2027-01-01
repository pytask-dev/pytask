from __future__ import annotations

import importlib
import textwrap
from typing import TYPE_CHECKING

import click

from _pytask import pluginmanager as pluginmanager_module
from _pytask.config.commands import pytask_extend_command_line_interface

if TYPE_CHECKING:
    import pytest


@click.group()
@click.pass_context
def config_cli(ctx: click.Context) -> None:
    """Root CLI with the config command group for isolated tests."""
    ctx.with_resource(pluginmanager_module.storage.scoped())


pytask_extend_command_line_interface(config_cli)


def write_config(tmp_path, content: str):
    path = tmp_path / "pyproject.toml"
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


def register_plugin_for_build(monkeypatch: pytest.MonkeyPatch, plugin: object) -> None:
    build_module = importlib.import_module("_pytask.build")
    get_plugin_manager = build_module.get_plugin_manager

    def get_plugin_manager_with_plugin():
        plugin_manager = get_plugin_manager()
        plugin_manager.register(plugin)
        return plugin_manager

    monkeypatch.setattr(
        build_module, "get_plugin_manager", get_plugin_manager_with_plugin
    )


def register_plugin_for_cli(monkeypatch: pytest.MonkeyPatch, plugin: object):
    real_get_plugin_manager = pluginmanager_module.get_plugin_manager
    plugin_manager = real_get_plugin_manager()
    plugin_manager.register(plugin)
    monkeypatch.setattr(
        pluginmanager_module,
        "get_plugin_manager",
        lambda: plugin_manager,
    )
    return plugin_manager
