from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import TYPE_CHECKING

import click
import pytest
from pluggy import PluginManager

from _pytask import hookspecs
from _pytask.config.schema import CliOption
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import OptionKey
from _pytask.config.schema import PluginSchema
from _pytask.config.setup import build_schema as build_runtime_schema
from _pytask.pluginmanager import hookimpl

if TYPE_CHECKING:
    from typing import assert_type

    _typing_schema = ConfigSchema()
    _typing_view: PluginSchema = _typing_schema.for_plugin("typed")
    _typed_key: OptionKey[int] = OptionKey("count", namespace="typed")
    assert_type(
        _typing_schema.add_option("plugins.typed.level", type=int, default=1),
        OptionKey[int],
    )
    assert_type(
        _typing_view.add_option("name", type=str, default="x"),
        OptionKey[str],
    )
    assert_type(
        _typing_schema.add_option("plugins.typed.timeout", type=int),
        OptionKey[int],
    )
    assert_type(
        _typing_view.add_option("enabled", default=False),
        OptionKey[bool],
    )
    assert_type(_typing_view.add_option(_typed_key, default=3), OptionKey[int])
    assert_type(
        _typing_schema.add_option("plugins.typed.enabled", default=False),
        OptionKey[bool],
    )
    assert_type(
        _typing_schema.add_option("plugins.typed.active", type=bool, default=False),
        OptionKey[bool],
    )


def _make_pm(plugin: object) -> PluginManager:
    pm = PluginManager("pytask")
    pm.add_hookspecs(hookspecs)
    pm.register(plugin)
    return pm


def test_frozen_schema_rejects_spec_and_default_mutations():
    schema = ConfigSchema()
    view = schema.for_plugin("demo")
    view.add_option("level", default=1, type=int)
    caller_default = ["a"]
    schema.add_option("items", default=caller_default, type=list)
    schema.add_option(
        "plugins.demo.settings",
        default={"nested": ["v"]},
        type=dict,
    )
    caller_default.append("caller-mutation")

    schema.freeze()

    items = schema.get("items")
    assert items is not None
    assert items.default == ["a"]
    returned_default = items.default
    returned_default.append("leaked")
    assert items.default == ["a"]
    mutations = (
        ("default", ["b"]),
        ("commands", ("build",)),
        ("aliases", ("items",)),
        ("help", "changed"),
        ("secret", True),
        ("plugin", "evil"),
    )
    for attribute, value in mutations:
        with pytest.raises(FrozenInstanceError):
            setattr(items, attribute, value)

    settings = schema.get("plugins.demo.settings")
    assert settings is not None
    assert settings.default == {"nested": ["v"]}
    settings.default["nested"].append("leaked")
    settings.default["new"] = "leaked"
    assert settings.default == {"nested": ["v"]}
    assert schema.get("items") is items

    with pytest.raises(RuntimeError, match="frozen"):
        schema.add_option("late", default=1, type=int)
    with pytest.raises(RuntimeError, match="frozen"):
        view.add_option("late", default=1, type=int)
    with pytest.raises(RuntimeError, match="frozen"):
        schema.add_click_option(click.Option(["--late"], type=int), "build")
    with pytest.raises(RuntimeError, match="frozen"):
        schema.for_plugin("new").add_option("late", default=1, type=int)


def test_freeze_preserves_legacy_click_binding_and_cli_generation():
    @click.group()
    def cli():
        """Root CLI."""

    @cli.command()
    def build():
        """Build command."""

    @cli.command()
    def clean():
        """Clean command."""

    cli.commands["build"].params.append(click.Option(("--legacy",), default="old"))
    cli.commands["build"].params.append(click.Option(("--level",), type=int, default=1))

    class BindingPlugin:
        @hookimpl
        def pytask_config_schema(self, schema):
            schema.for_plugin("demo").add_option(
                "level",
                default=1,
                type=int,
                aliases=("level",),
                commands=("clean",),
            )
            schema.for_plugin("demo").add_option(
                "modern",
                default=2,
                type=int,
                cli=CliOption(("--modern",), help="Modern option."),
            )

    schema = build_runtime_schema(_make_pm(BindingPlugin()), cli=cli)
    assert schema.frozen

    level = schema.get("plugins.demo.level")
    assert level is not None
    assert level.cli_option == "level"
    assert level.commands == ("clean", "build")
    assert schema.resolve_cli_name("level") == "plugins.demo.level"

    legacy = schema.get("legacy")
    assert legacy is not None
    assert legacy.source == "click"
    assert legacy.commands == ("build",)
    assert legacy.cli_option == "legacy"

    build_params = {
        declaration: param
        for param in cli.commands["build"].params
        for declaration in getattr(param, "opts", ())
    }
    clean_params = {
        declaration: param
        for param in cli.commands["clean"].params
        for declaration in getattr(param, "opts", ())
    }
    assert build_params["--legacy"].default == "old"
    assert build_params["--level"].default == 1
    assert build_params["--modern"].default == 2
    assert clean_params["--modern"].default == 2
    assert "--level" not in clean_params

    with pytest.raises(RuntimeError, match="frozen"):
        schema.add_option("late", default=0, type=int)
    with pytest.raises(RuntimeError, match="frozen"):
        schema.add_click_option(click.Option(("--late",), type=int), "build")


def test_add_option_accepts_option_keys_and_rejects_foreign_namespaces():
    schema = ConfigSchema()
    view = schema.for_plugin("demo")
    typed_key: OptionKey[int] = OptionKey("timeout", namespace="demo")

    returned = view.add_option(
        typed_key,
        type=int,
        default=5,
        aliases=("demo_timeout",),
    )
    assert isinstance(returned, OptionKey)
    assert returned == typed_key == "plugins.demo.timeout"
    assert str(returned) == "plugins.demo.timeout"
    spec = schema.get(typed_key)
    assert spec is not None
    assert spec.key == "plugins.demo.timeout"
    assert spec.default == 5
    assert spec.aliases == ("demo_timeout",)
    assert schema.resolve_alias("demo_timeout")[0] == "plugins.demo.timeout"

    canonical_key = OptionKey("plugins.demo.level")
    returned_level = view.add_option(canonical_key, type=str, default="x")
    assert returned_level == canonical_key == "plugins.demo.level"

    returned_plain = view.add_option("plain", type=int, default=1)
    assert isinstance(returned_plain, OptionKey)
    assert str(returned_plain) == "plugins.demo.plain"
    assert returned_plain == "plugins.demo.plain"

    core_key: OptionKey[int] = OptionKey("core_count")
    returned_core = schema.add_option(core_key, type=int, default=2)
    assert returned_core == core_key == "core_count"

    foreign_key: OptionKey[int] = OptionKey("timeout", namespace="other")
    with pytest.raises(ValueError, match="does not belong to plugin namespace"):
        view.add_option(foreign_key, type=int, default=1)
    with pytest.raises(ValueError, match="does not belong to plugin namespace"):
        view.add_option("plugins.other.level", type=int, default=1)
