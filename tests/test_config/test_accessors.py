from __future__ import annotations

import importlib
import textwrap

import pytest

from _pytask.pluginmanager import hookimpl
from pytask import ExitCode
from pytask import build


def _register_plugin_for_build(monkeypatch: pytest.MonkeyPatch, plugin: object) -> None:
    """Add a plugin to the fresh plugin manager created by ``build``."""
    build_module = importlib.import_module("_pytask.build")
    get_plugin_manager = build_module.get_plugin_manager

    def get_plugin_manager_with_plugin():
        plugin_manager = get_plugin_manager()
        plugin_manager.register(plugin)
        return plugin_manager

    monkeypatch.setattr(
        build_module, "get_plugin_manager", get_plugin_manager_with_plugin
    )


class DemoPlugin:
    @hookimpl
    def pytask_config_schema(self, schema):
        schema.for_plugin("demo").add_option(
            "level",
            type=int,
            default=1,
            help="Demo level.",
            aliases=("level",),
        )

    @hookimpl
    def pytask_parse_config(self, config):
        view = config.for_plugin("demo")
        view.set_state({"level": view.get_value("level")})


def test_config_accessors_and_plugin_state(tmp_path, monkeypatch, pytestconfig):
    _register_plugin_for_build(monkeypatch, DemoPlugin())
    tmp_path.joinpath("pyproject.toml").write_text(
        textwrap.dedent(
            """
            [tool.pytask.plugins.demo]
            level = 2
            """
        )
    )

    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK

    config = session.config
    assert config.schema is not None
    spec = config.schema.get("plugins.demo.level")
    assert spec is not None
    assert spec.plugin == "demo"
    assert spec.commands == ("*",)
    assert config.get_value("plugins.demo.level") == 2
    assert config.get_value("level") == 2
    assert config.has_value("level")
    origin = config.get_origin("level")
    assert origin is not None
    assert origin.layer == "file"

    config_value = config.get_config_value("level")
    assert config_value.key == "plugins.demo.level"
    assert config_value.value == 2
    assert config_value.origin.layer == "file"

    view = config.for_plugin("demo")
    assert view.get_value("level") == 2
    assert view.has_value("level")
    view_origin = view.get_origin("level")
    assert view_origin is not None
    assert view_origin.layer == "file"
    assert view.values() == {"level": 2}
    assert config.get_plugin_state("demo") == {"level": 2}
    assert view.get_state() == {"level": 2}
    assert view.has_state()
    assert session.runtime is config.runtime
    assert session.runtime is not None
    assert session.runtime.get_plugin_state("demo") == {"level": 2}
    assert session.settings.get_value("level") == 2
    assert session.settings.get_value("plugins.demo.level") == 2
    assert "plugins.demo.level" in session.settings
    assert session.settings.for_plugin("demo").values() == {"level": 2}

    # Defaults for config-only and omitted keys remain accessible.
    assert config.has_value("experimental")
    assert session.settings["experimental"] == {}
    enabled = pytestconfig.getoption("--experimental-execution")
    assert config.get_value("experimental") == (
        {"execution-engine": True} if enabled else {}
    )
    assert config.get_value("missing_key", default="fallback") == "fallback"
    with pytest.raises(KeyError):
        config.get_value("missing_key")

    # Legacy and canonical keys stay synchronized on writes.
    view.set_value("level", 5)
    assert config["level"] == 5
    assert config["plugins.demo.level"] == 5
    config["level"] = 7
    assert config["plugins.demo.level"] == 7
    assert config.get_value("plugins.demo.level") == 7


def test_legacy_alias_available_for_defaults(tmp_path, monkeypatch):
    _register_plugin_for_build(monkeypatch, DemoPlugin())
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert session.config["plugins.demo.level"] == 1
    assert session.config["level"] == 1
