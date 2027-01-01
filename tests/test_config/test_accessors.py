from __future__ import annotations

import textwrap

import pytest

from _pytask.config.schema import Option
from _pytask.pluginmanager import hookimpl
from pytask import ExitCode
from pytask import StashKey
from pytask import build
from tests.test_config.cli_helpers import register_plugin_for_build

DEMO_STATE = StashKey[dict[str, int]]()


class DemoPlugin:
    @hookimpl
    def pytask_register_config_options(self, schema):
        schema.register(
            Option[int](
                "plugins.demo.level",
                default=1,
                help="Demo level.",
                deprecated_aliases=("level",),
            )
        )

    @hookimpl
    def pytask_parse_config(self, config):
        config.stash[DEMO_STATE] = {"level": config["plugins.demo.level"]}


def test_config_accessors_and_plugin_state(tmp_path, monkeypatch, pytestconfig):
    register_plugin_for_build(monkeypatch, DemoPlugin())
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
    option = config.schema._get("plugins.demo.level")
    assert option is not None
    assert option._plugin == "demo"
    assert option.commands == ("*",)
    assert config.get_value("plugins.demo.level") == 2
    assert config.get_value("level") == 2
    assert "level" in config
    origin = config.get_origin("level")
    assert origin is not None
    assert origin.layer == "file"

    config_value = config.get_entry("level")
    assert config_value.key == "plugins.demo.level"
    assert config_value.value == 2
    assert config_value.origin.layer == "file"

    assert config.stash[DEMO_STATE] == {"level": 2}
    assert not hasattr(session, "settings")
    assert not hasattr(session, "stash")
    assert not hasattr(session, "runtime")
    assert session.config._settings.get_value("level") == 2
    assert session.config._settings.get_value("plugins.demo.level") == 2
    assert "plugins.demo.level" in session.config._settings

    # Defaults for config-only and omitted keys remain accessible.
    assert config.get_origin("experimental") is not None
    assert session.config._settings["experimental"] == {}
    enabled = pytestconfig.getoption("--experimental-execution")
    assert config.get_value("experimental") == (
        {"execution-engine": True} if enabled else {}
    )
    assert config.get_value("missing_key", default="fallback") == "fallback"
    with pytest.raises(KeyError):
        config.get_value("missing_key")

    # Legacy and canonical keys stay synchronized on writes.
    config.set_value("plugins.demo.level", 5)
    assert config["level"] == 5
    assert config["plugins.demo.level"] == 5
    config["level"] = 7
    assert config["plugins.demo.level"] == 7
    assert config.get_value("plugins.demo.level") == 7


def test_legacy_alias_available_for_defaults(tmp_path, monkeypatch):
    register_plugin_for_build(monkeypatch, DemoPlugin())
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert session.config["plugins.demo.level"] == 1
    assert session.config["level"] == 1
