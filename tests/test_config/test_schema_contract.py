from __future__ import annotations

from dataclasses import FrozenInstanceError
from dataclasses import replace
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal
from typing import cast

import click
import pytest
from pluggy import PluginManager

from _pytask import hookspecs
from _pytask.config.compat import _LegacyOption
from _pytask.config.compat import bind_legacy_parameter
from _pytask.config.resolver import resolve_config
from _pytask.config.runtime import ConfigInvocation
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from _pytask.config.setup import _build_click_option
from _pytask.config.setup import build_schema as build_runtime_schema
from _pytask.exceptions import ConfigurationError
from _pytask.pluginmanager import hookimpl

if TYPE_CHECKING:
    from pathlib import Path
    from typing import assert_type

    from _pytask.config.runtime import Config
    from pytask import ConversionContext
    from pytask import resolve_path

    def _check_types(config: Config) -> None:
        count = Option[int]("plugins.typed.count", default=3)
        assert_type(config[count], int)
        assert_type(config.get_value(count, None), int | None)
        assert_type(config.get_entry(count).value, int)
        config[count] = 4
        config.set_value(count, 5)

        def convert_count(value: Any) -> int:
            return int(value)

        def contextual_count(value: Any, ctx: ConversionContext) -> int:
            assert_type(ctx.key, str)
            assert_type(resolve_path("file", ctx), Path)
            assert_type(resolve_path(None, ctx), None)
            return int(value)

        contextual = Option[int](
            "plugins.typed.contextual", default=1, converter=contextual_count
        )
        assert_type(config[contextual], int)

        converted = Option[int](
            "plugins.typed.converted", default=3, converter=convert_count
        )
        assert_type(config[converted], int)
        ranged = Option[int](
            "plugins.typed.ranged", default=3, converter=click.IntRange(1, 5)
        )
        assert_type(config[ranged], int)
        text = Option[str]("plugins.typed.text", default="x", converter=str)
        assert_type(config[text], str)
        Option[int]("count", default="bad")  # ty: ignore[invalid-argument-type]
        Option[int]("count", default=1, converter=lambda _x: "bad")  # ty: ignore[invalid-argument-type]
        config[count] = "bad"  # ty: ignore[invalid-assignment]
        config.set_value(count, "bad")  # ty: ignore[no-matching-overload]


def _make_pm(plugin: object) -> PluginManager:
    pm = PluginManager("pytask")
    pm.add_hookspecs(hookspecs)
    pm.register(plugin)
    return pm


def test_frozen_schema_isolates_defaults_between_resolutions():
    schema = ConfigSchema()
    schema.register(Option[int]("plugins.demo.level", default=1))
    caller_default = ["a"]
    schema.register(
        Option[list[str]]("items", default=caller_default),
        Option[dict[str, object]](
            "plugins.demo.settings",
            default={"nested": ["v"]},
        ),
    )
    caller_default.append("caller-mutation")

    schema._freeze()

    items = schema._get("items")
    assert items is not None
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

    settings = schema._get("plugins.demo.settings")
    assert settings is not None
    assert settings.default == {"nested": ["v"]}
    first = resolve_config(schema, ConfigInvocation("build"))
    first.values["items"].value.append("leaked")
    first.values["plugins.demo.settings"].value["nested"].append("leaked")
    second = resolve_config(schema, ConfigInvocation("build"))
    assert second.values["items"].value == ["a"]
    assert second.values["plugins.demo.settings"].value == {"nested": ["v"]}
    assert settings.default == {"nested": ["v"]}
    assert schema._get("items") is items

    with pytest.raises(RuntimeError, match="frozen"):
        schema.register(Option[int]("late", default=1))
    with pytest.raises(RuntimeError, match="frozen"):
        schema.register(Option[int]("plugins.demo.late", default=1))
    with pytest.raises(RuntimeError, match="frozen"):
        bind_legacy_parameter(schema, click.Option(["--late"], type=int), "build")


def test_legacy_click_default_does_not_constrain_file_or_python_values():
    schema = ConfigSchema()
    bind_legacy_parameter(schema, click.Option(["--workers"], default=1), "build")
    for invocation in (
        ConfigInvocation("build", file_values={"workers": "auto"}),
        ConfigInvocation("build", api_values={"workers": "auto"}),
    ):
        assert resolve_config(schema, invocation).values["workers"].value == "auto"

    with pytest.raises(ConfigurationError, match="integer"):
        resolve_config(schema, ConfigInvocation("build", overrides=["workers=auto"]))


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
        def pytask_register_config_options(self, schema):
            schema.register(
                Option[int](
                    "plugins.demo.level",
                    default=1,
                    deprecated_aliases=("level",),
                    commands=("clean",),
                ),
                Option[int](
                    "plugins.demo.modern",
                    default=2,
                    cli=click.Option(
                        ["--modern", "--alternate"], help="Modern option."
                    ),
                ),
            )

    schema = build_runtime_schema(_make_pm(BindingPlugin()), cli=cli)
    assert schema._frozen

    level = schema._get("plugins.demo.level")
    assert level is not None
    assert schema._cli_name(level) == "level"
    assert level.commands == ("clean", "build")
    assert schema._resolve_cli_name("level") == "plugins.demo.level"

    legacy = schema._get("legacy")
    assert legacy is not None
    assert isinstance(legacy, _LegacyOption)
    assert legacy.commands == ("build",)
    assert schema._cli_name(legacy) == "legacy"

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
    assert build_params["--modern"]._pytask_config_default == 2
    assert build_params["--alternate"] is build_params["--modern"]
    assert schema._resolve_cli_name("modern") == "plugins.demo.modern"
    assert schema._get("modern") is None
    assert clean_params["--modern"]._pytask_config_default == 2
    assert "--level" not in clean_params

    with pytest.raises(RuntimeError, match="frozen"):
        schema.register(Option[int]("late", default=0))
    with pytest.raises(RuntimeError, match="frozen"):
        bind_legacy_parameter(schema, click.Option(("--late",), type=int), "build")


def test_register_compiles_typed_declarations_under_canonical_keys():
    schema = ConfigSchema()
    timeout = Option[int](
        "plugins.demo.timeout", default=5, deprecated_aliases=("timeout",)
    )
    count = Option[int]("count", default=1)
    schema.register(timeout, count)
    option = schema._get(timeout.key)
    assert option is not None
    assert option._plugin == "demo"
    assert option.default == 5
    assert option.deprecated_aliases == ("timeout",)
    assert resolve_config(schema, ConfigInvocation("build")).values["count"].value == 1
    with pytest.raises(ConfigurationError, match="Expected `int`"):
        resolve_config(schema, ConfigInvocation("build", api_values={"count": "2"}))
    schema.register(Option[str | None]("optional", default=None))
    with pytest.raises(TypeError, match=r"Option\[T\]"):
        schema.register(Option("untyped", default=1))
    with pytest.raises(ValueError, match="already registered"):
        schema.register(timeout)


def test_option_metadata_contract_and_click_option_validation():
    option = Option[int]("plugins.demo.timeout", default=30, help="Timeout.")
    assert option.key == "plugins.demo.timeout"
    assert option.help == "Timeout."

    schema = ConfigSchema()
    template = click.Option(["--timeout", "seconds"], metavar="SECONDS")
    schema.register(
        Option[int](
            "plugins.demo.timeout",
            default=30,
            help="Timeout.",
            cli=template,
        )
    )
    option = schema._get("plugins.demo.timeout")
    assert option is not None
    assert schema._cli_name(option) == "seconds"
    assert option.cli is not None
    assert option.cli is not template
    assert option.cli.opts == template.opts

    with pytest.raises(TypeError):
        cast("Any", Option)("plugins.demo.timeout", 30)
    with pytest.raises(TypeError):
        cast("Any", Option)("plugins.demo.timeout", default=30, unknown=True)
    with pytest.raises(TypeError, match="merge"):
        cast("Any", Option[int])("plugins.demo.timeout", default=1, merge="append")
    with pytest.raises(TypeError, match=r"click\.Option"):
        ConfigSchema().register(
            Option[int](
                "plugins.demo.timeout", default=30, cli=cast("Any", "--timeout")
            )
        )
    with pytest.raises(ValueError, match="expose_value"):
        ConfigSchema().register(
            Option[bool](
                "plugins.demo.timeout",
                default=False,
                cli=click.Option(["--timeout"], is_flag=True, expose_value=False),
            )
        )
    with pytest.raises(ValueError, match="required"):
        ConfigSchema().register(
            Option[int](
                "plugins.demo.timeout",
                default=30,
                cli=click.Option(["--timeout"], type=int, required=True),
            )
        )


def test_config_schema_public_surface_is_registration_only():
    public = {name for name in vars(ConfigSchema) if not name.startswith("_")}
    assert public == {"register"}


def test_replacing_option_preserves_validation_type():
    original = Option[list[str]]("items", default=[])
    schema = ConfigSchema()
    schema.register(replace(original, default=["item"]))
    option = schema._get("items")
    assert option is not None
    with pytest.raises(ConfigurationError, match=r"Expected .str."):
        resolve_config(schema, ConfigInvocation("build", api_values={"items": [1]}))


def test_converter_cli_and_metadata_isolation():

    def mutate(value):
        value["nested"].append("converted")
        return value

    original = {"nested": ["a"]}
    template = click.Option(["--items"])
    schema = ConfigSchema()
    schema.register(
        Option[Any]("items", default=original, converter=mutate, cli=template)
    )
    schema._freeze()
    original["nested"].append("caller")
    template.opts.append("--other")
    option = schema._get("items")
    assert option
    assert option.cli
    assert option.cli.opts == ["--items"]
    param = _build_click_option(option, option.cli)
    param._pytask_config_default["nested"].append("cli")
    schema._as_dict()["items"]["default"]["nested"].append("metadata")
    for _ in range(2):
        result = resolve_config(schema, ConfigInvocation("build"))
        assert result.values["items"].value == {"nested": ["a", "converted"]}
        result.values["items"].value["nested"].append("session")
    assert option.default == {"nested": ["a"]}


@pytest.mark.parametrize("source", ["api_values", "file_values", "cli_values"])
def test_converter_does_not_mutate_caller_containers(source):
    def mutate(value):
        value["items"].append(1)
        return value

    schema = ConfigSchema()
    schema.register(
        Option[dict[str, list[int]]]("opts", default={"items": []}, converter=mutate)
    )
    data = {"opts": {"items": []}}
    invocation = ConfigInvocation("build")
    getattr(invocation, source).update(data)
    for _ in range(2):
        result = resolve_config(schema, invocation)
        assert result.values["opts"].value == {"items": [1]}
        assert data == {"opts": {"items": []}}


def test_describe_includes_all_worker_count_choices():
    schema = ConfigSchema()
    schema.register(Option[int | Literal["auto"] | None]("workers", default=None))
    assert schema._as_dict()["workers"]["type"] == "int | 'auto' | None"
