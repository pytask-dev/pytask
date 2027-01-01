from __future__ import annotations

import textwrap

import click
import pytest
from click.testing import CliRunner
from pluggy import PluginManager

from _pytask import hookspecs
from _pytask.config.compat import _LegacyOption
from _pytask.config.schema import Option
from _pytask.config.setup import build_schema
from _pytask.config.setup import invalidate_schema
from _pytask.pluginmanager import hookimpl
from pytask import ExitCode
from pytask import cli as pytask_cli


def _make_cli():
    @click.group()
    def cli():
        pass

    @cli.command()
    def build():
        pass

    @cli.command()
    def clean():
        pass

    @cli.group()
    def lock():
        pass

    @lock.command()
    def accept():
        pass

    return cli


def _make_pm(*plugins):
    pm = PluginManager("pytask")
    pm.add_hookspecs(hookspecs)
    for plugin in plugins:
        pm.register(plugin)
    return pm


class SchemaPlugin:
    def __init__(self, configure):
        self._configure = configure

    @hookimpl
    def pytask_register_config_options(self, schema):
        self._configure(schema)


def _find_option(command, declaration):
    for param in command.params:
        identifiers = {
            *getattr(param, "opts", ()),
            *getattr(param, "secondary_opts", ()),
        }
        if declaration in identifiers:
            return param
    pytest.fail(f"Option {declaration!r} not found on command {command.name!r}.")


def _command(cli, name):
    command = cli
    for part in name.split():
        command = command.commands[part]
    return command


def test_default_cli_option_is_generated_on_all_commands():
    def configure(schema):
        schema.register(
            Option[int](
                "plugins.demo.level",
                default=1,
                help="Demo level.",
                cli=click.Option(["--demo-level"], metavar="N"),
            )
        )

    cli = _make_cli()
    schema = build_schema(_make_pm(SchemaPlugin(configure)), cli=cli)

    assert schema._frozen
    option = schema._get("plugins.demo.level")
    assert option is not None
    assert option._plugin == "demo"
    assert option.commands == ("*",)

    for name in ("build", "clean", "lock accept"):
        command = _command(cli, name)
        option = _find_option(command, "--demo-level")
        assert option.name == "demo_level"
        assert option._pytask_config_default == 1
        assert option.metavar == "N"
        assert option.help == "Demo level."
        assert option.is_eager is False
        assert not hasattr(option, "eager")


def test_explicit_schema_and_cli_command_scopes():
    def configure(schema):
        schema.register(
            Option[int](
                "plugins.demo.scoped",
                default=0,
                commands=("clean",),
                cli=click.Option(["--scoped"]),
            ),
            Option[int](
                "plugins.demo.remapped",
                default=0,
                commands=("clean", "lock"),
                cli=click.Option(["--remapped"]),
            ),
        )

    cli = _make_cli()
    build_schema(_make_pm(SchemaPlugin(configure)), cli=cli)

    assert _find_option(_command(cli, "clean"), "--scoped")
    for name in ("build", "lock accept"):
        command = _command(cli, name)
        assert all(
            "--scoped" not in getattr(param, "opts", ()) for param in command.params
        )

    for name in ("clean", "lock accept"):
        assert _find_option(_command(cli, name), "--remapped")
    command = _command(cli, "build")
    assert all(
        "--remapped" not in getattr(param, "opts", ()) for param in command.params
    )


def test_is_eager_metadata_and_click_processing_order():
    events = []

    def normal_callback(_ctx, _param, value):
        events.append("normal")
        return value

    def eager_callback(_ctx, _param, value):
        events.append("eager")
        return value

    @click.group()
    def cli():
        pass

    @cli.command()
    @click.option("--normal", is_flag=True, callback=normal_callback)
    def build(normal, early):
        events.append("command")
        assert normal is True
        assert early is True

    def configure(schema):
        schema.register(
            Option[bool](
                "plugins.demo.early",
                default=False,
                commands=("build",),
                cli=click.Option(
                    ["--early"], is_flag=True, is_eager=True, callback=eager_callback
                ),
            )
        )

    build_schema(_make_pm(SchemaPlugin(configure)), cli=cli)

    option = _find_option(cli.commands["build"], "--early")
    assert option.is_eager is True
    assert not hasattr(option, "eager")

    result = CliRunner().invoke(cli, ["build", "--normal", "--early"])
    assert result.exit_code == 0, result.output
    assert events == ["eager", "normal", "command"]


def test_configuration_default_is_not_passed_through_click_conversion():
    @click.group()
    def cli():
        pass

    @cli.command()
    def build(value):
        pass

    def configure(schema):
        schema.register(
            Option[str](
                "plugins.demo.value",
                default="auto",
                cli=click.Option(["--value"], type=int),
            )
        )

    build_schema(_make_pm(SchemaPlugin(configure)), cli=cli)
    option = _find_option(cli.commands["build"], "--value")
    assert option.default != "auto"
    assert option._pytask_config_default == "auto"

    result = CliRunner().invoke(cli, ["build"])
    assert result.exit_code == 0, result.output


def test_click_option_template_is_copied_per_command():
    template = click.Option(["--shared"], is_flag=True)

    def configure(schema):
        schema.register(
            Option[bool](
                "plugins.demo.shared",
                default=False,
                help="Shared help.",
                cli=template,
            )
        )

    cli = _make_cli()
    build_schema(_make_pm(SchemaPlugin(configure)), cli=cli)
    build_option = _find_option(_command(cli, "build"), "--shared")
    clean_option = _find_option(_command(cli, "clean"), "--shared")

    assert build_option is not clean_option
    assert build_option.opts is not clean_option.opts
    assert build_option.opts is not template.opts
    assert template.help is None
    assert build_option.help == "Shared help."
    assert clean_option.help == "Shared help."

    build_option.help = "Changed help."
    assert clean_option.help == "Shared help."


def test_click_option_overrides_configuration_metadata():
    def configure(schema):
        schema.register(
            Option[str](
                "plugins.demo.level",
                default="1",
                help="Configuration help.",
                cli=click.Option(
                    ["--level"],
                    help="CLI help.",
                    type=click.INT,
                    show_default=True,
                    envvar="DEMO_LEVEL",
                ),
            ),
            Option[str](
                "plugins.demo.token",
                default="configured-token",
                help="API token.",
                secret=True,
                cli=click.Option(
                    ["--token"], show_default=True, hide_input=True, prompt=True
                ),
            ),
        )

    cli = _make_cli()
    build_schema(_make_pm(SchemaPlugin(configure)), cli=cli)
    command = _command(cli, "build")

    level = _find_option(command, "--level")
    assert isinstance(level.type, click.types.IntParamType)
    assert level.help == "CLI help."
    assert level.show_default is True
    assert level.envvar == "DEMO_LEVEL"

    token = _find_option(command, "--token")
    assert token.help == "API token."
    assert token.show_default is False
    assert token.hide_input is True
    assert isinstance(token.prompt, str)


@pytest.mark.parametrize(
    ("existing_decl", "new_decl"),
    [
        ("--no-foo", "--foo/--no-foo"),
        ("--foo/--no-foo", "--no-foo"),
        ("--foo/--no-foo", "--other/--no-foo"),
    ],
)
def test_primary_secondary_flag_collisions_raise(existing_decl, new_decl):
    cli = _make_cli()
    cli.commands["build"].params.append(click.Option((existing_decl,), is_flag=True))

    def configure(schema):
        schema.register(
            Option[bool](
                "plugins.demo.switch",
                default=False,
                commands=("build",),
                cli=click.Option([new_decl], is_flag=True),
            )
        )

    with pytest.raises(ValueError, match=r"conflicts.*build"):
        build_schema(_make_pm(SchemaPlugin(configure)), cli=cli)


def test_schema_cli_metadata_conflicts_raise_clearly():
    def configure(schema):
        schema.register(
            Option[bool](
                "plugins.demo.first",
                default=False,
                commands=("build",),
                cli=click.Option(["--switch/--no-switch"], is_flag=True),
            ),
            Option[bool](
                "plugins.demo.second",
                default=False,
                commands=("build",),
                cli=click.Option(["--no-switch"], is_flag=True),
            ),
        )

    cli = _make_cli()
    with pytest.raises(ValueError, match=r"plugins.demo.second.*conflicts.*build"):
        build_schema(_make_pm(SchemaPlugin(configure)), cli=cli)


def test_build_schema_freezes_after_legacy_binding_and_cli_generation():
    cli = _make_cli()
    cli.commands["build"].params.append(click.Option(("--legacy",), default="old"))

    def configure(schema):
        schema.register(
            Option[int](
                "plugins.demo.modern",
                default=1,
                cli=click.Option(["--modern"]),
            )
        )

    schema = build_schema(_make_pm(SchemaPlugin(configure)), cli=cli)

    assert schema._frozen
    assert schema._get("plugins.demo.modern") is not None
    legacy = schema._get("legacy")
    assert legacy is not None
    assert isinstance(legacy, _LegacyOption)

    with pytest.raises(RuntimeError, match="frozen"):
        schema.register(Option[int]("late", default=1))
    with pytest.raises(RuntimeError, match="frozen"):
        schema.register(Option[int]("plugins.demo.late", default=1))


def test_invalidate_schema_reuses_generated_options_and_adds_new_ones():
    cli = _make_cli()
    cli.commands["build"].params.append(click.Option(("--legacy",), default="old"))
    state = {"second": False}

    class DynamicPlugin:
        @hookimpl
        def pytask_register_config_options(self, schema):
            schema.register(
                Option[int](
                    "plugins.demo.first",
                    default=1,
                    cli=click.Option(["--first"], is_eager=True),
                )
            )
            if state["second"]:
                schema.register(
                    Option[int](
                        "plugins.demo.second",
                        default=2,
                        cli=click.Option(["--second"]),
                    )
                )

    pm = _make_pm(DynamicPlugin())
    schema1 = build_schema(pm, cli=cli)
    command = cli.commands["build"]
    first = _find_option(command, "--first")
    assert first.is_eager is True
    assert _find_option(command, "--legacy").default == "old"

    invalidate_schema(pm)
    state["second"] = True
    schema2 = build_schema(pm, cli=cli)

    assert schema2 is not schema1
    assert schema2._frozen
    assert _find_option(command, "--first") is first
    assert len([p for p in command.params if "--first" in getattr(p, "opts", ())]) == 1
    assert _find_option(command, "--second")._pytask_config_default == 2
    assert _find_option(command, "--legacy").default == "old"
    assert schema2._get("legacy") is not None


def test_changed_generated_option_metadata_is_not_silently_reused():
    cli = _make_cli()
    state = {"eager": True}

    class ChangingPlugin:
        @hookimpl
        def pytask_register_config_options(self, schema):
            schema.register(
                Option[bool](
                    "plugins.demo.switch",
                    default=False,
                    cli=click.Option(
                        ["--switch"], is_flag=True, is_eager=state["eager"]
                    ),
                )
            )

    pm = _make_pm(ChangingPlugin())
    build_schema(pm, cli=cli)
    invalidate_schema(pm)
    state["eager"] = False

    with pytest.raises(ValueError, match=r"conflicts.*build"):
        build_schema(pm, cli=cli)


def test_schema_generated_cli_option_integrates_with_config_precedence(
    tmp_path, runner
):
    plugin = tmp_path / "schema_plugin.py"
    output = tmp_path / "value.txt"
    plugin.write_text(
        textwrap.dedent(
            f"""
            from pathlib import Path

            import click
            from pytask import Option, hookimpl


            @hookimpl
            def pytask_register_config_options(schema):
                schema.register(Option[int](
                    "plugins.demo.level",
                    default=1,
                    help="Demo level.",
                    cli=click.Option(["--schema-demo-level"], type=int),
                ))


            @hookimpl
            def pytask_parse_config(config):
                value = config.get_entry("plugins.demo.level")
                Path({str(output)!r}).write_text(
                    f"{{value.value}}|{{value.origin.layer}}"
                )
            """
        )
    )
    (tmp_path / "pyproject.toml").write_text("[tool.pytask.plugins.demo]\nlevel = 2\n")
    (tmp_path / "task_example.py").write_text("def task_example(): pass\n")

    result = runner.invoke(
        pytask_cli,
        [
            "build",
            str(tmp_path),
            "--hook-module",
            plugin.as_posix(),
            "--schema-demo-level",
            "4",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert output.read_text() == "4|cli"

    result = runner.invoke(
        pytask_cli,
        [
            "build",
            str(tmp_path),
            "--hook-module",
            plugin.as_posix(),
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert output.read_text() == "2|file"
