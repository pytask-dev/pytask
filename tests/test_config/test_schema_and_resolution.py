from __future__ import annotations

import json
import logging
import textwrap
import warnings

import pytest

from _pytask.warnings_utils import PytaskWarning
from pytask import ExitCode
from pytask import build
from pytask import cli


def _write_pyproject(tmp_path, config: str) -> None:
    tmp_path.joinpath("pyproject.toml").write_text(textwrap.dedent(config))


def test_programmatic_arguments_override_config_file(tmp_path):
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask]
        force = false
        max_failures = 5
        show_capture = "no"
        """,
    )
    session = build(
        paths=tmp_path,
        force=True,
        max_failures=7,
        show_capture="all",
    )
    assert session.exit_code == ExitCode.OK
    assert session.config["force"] is True
    assert session.config["max_failures"] == 7
    assert session.config["show_capture"].value == "all"


def test_cli_paths_override_config_paths(tmp_path, runner):
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask]
        paths = ["sub"]
        """,
    )
    tmp_path.joinpath("sub").mkdir()
    tmp_path.joinpath("sub", "task_sub.py").write_text("def task_sub(): pass\n")
    tmp_path.joinpath("task_root.py").write_text("def task_root(): pass\n")

    result = runner.invoke(
        cli,
        [
            "build",
            tmp_path.joinpath("task_root.py").as_posix(),
            "--config",
            tmp_path.joinpath("pyproject.toml").as_posix(),
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert "task_root" in result.output
    assert "task_sub" not in result.output


def test_explicit_config_without_paths_collects_from_config_dir(tmp_path, runner):
    sub = tmp_path / "sub"
    sub.mkdir()
    sub.joinpath("pyproject.toml").write_text("[tool.pytask]\n")
    sub.joinpath("task_a.py").write_text("def task_a(): pass\n")

    result = runner.invoke(
        cli, ["collect", "-c", sub.joinpath("pyproject.toml").as_posix()]
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert "task_a" in result.output


def test_string_paths_are_relative_to_config_file(tmp_path, runner):
    (tmp_path / "src").mkdir()
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "task_example.py").write_text("def task_example(): pass\n")
    (tmp_path / "src" / "pyproject.toml").write_text(
        '[tool.pytask]\npaths = "../tasks"\n'
    )

    result = runner.invoke(
        cli,
        [
            "collect",
            "-c",
            (tmp_path / "src" / "pyproject.toml").as_posix(),
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert "task_example" in result.output


@pytest.mark.parametrize("command", ["collect", "clean", "dag", "markers", "profile"])
def test_config_errors_are_not_masked_by_unconfigure(tmp_path, runner, command):
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask]
        paths = ["does_not_exist"]
        """,
    )
    result = runner.invoke(cli, [command, str(tmp_path)])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "AttributeError" not in result.output
    assert "does not exist" in result.output


@pytest.mark.parametrize(
    ("key", "value"),
    [("verbose", '"high"'), ("max_failures", "0"), ("show_capture", '"bogus"')],
)
def test_config_validation_runs_for_every_command(tmp_path, runner, key, value):
    _write_pyproject(tmp_path, f"[tool.pytask]\n{key} = {value}\n")
    result = runner.invoke(cli, ["collect", str(tmp_path)])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED


def test_override_dedicated_flag_wins_and_values_are_typed(tmp_path, runner):
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask]
        show_capture = "no"
        """,
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")

    result = runner.invoke(
        cli,
        [
            str(tmp_path),
            "--show-capture=all",
            "-O",
            "show_capture=stderr",
            "-O",
            "force=true",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert "task_x" in result.output


def test_override_nested_experimental_flag(tmp_path, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(
        cli,
        [
            str(tmp_path),
            "-O",
            "experimental.execution-engine=true",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output


def test_override_errors(tmp_path, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(cli, [str(tmp_path), "-O", "force=notabool"])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "force" in result.output

    result = runner.invoke(cli, [str(tmp_path), "-O", "unknown_option=true"])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "Unknown configuration option" in result.output


def test_override_append_list(tmp_path, runner):
    (tmp_path / "task_a.py").write_text("def task_a(): pass\n")
    (tmp_path / "task_b.py").write_text("def task_b(): pass\n")
    _write_pyproject(tmp_path, '[tool.pytask]\nignore = ["task_a.py"]\n')
    result = runner.invoke(
        cli,
        [str(tmp_path), "-O", "ignore+=['task_b.py']"],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert "task_a" not in result.output
    assert "task_b" not in result.output


def test_unknown_config_key_warns_and_strict_config_fails(tmp_path, runner):
    _write_pyproject(tmp_path, "[tool.pytask]\nunknown_option = true\n")
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")

    with pytest.warns(
        PytaskWarning, match="Unknown configuration option 'unknown_option'"
    ):
        session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK

    result = runner.invoke(cli, [str(tmp_path), "--strict-config"])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "Unknown configuration option" in result.output


def test_pdb_cls_programmatic_alias(tmp_path):
    session = build(paths=tmp_path, pdb_cls="pdb:Pdb")
    assert session.exit_code == ExitCode.OK
    assert session.config["pdbcls"] == ("pdb", "Pdb")


def test_legacy_plugin_config_key_is_not_warned_when_consumed(tmp_path, runner):
    (tmp_path / "pyproject.toml").write_text('[tool.pytask]\ncustom_key = "value"\n')
    (tmp_path / "plugin.py").write_text(
        textwrap.dedent(
            """
            from pytask import Option, hookimpl

            @hookimpl
            def pytask_parse_config(config):
                config["consumed"] = config["custom_key"]
            """
        )
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")

    with warnings.catch_warnings(record=True) as records:
        warnings.simplefilter("always")
        result = runner.invoke(
            cli,
            [
                str(tmp_path),
                "--hook-module",
                (tmp_path / "plugin.py").as_posix(),
            ],
        )
    assert result.exit_code == ExitCode.OK, result.output
    assert not any(
        "Unknown configuration option 'custom_key'" in str(w.message) for w in records
    )


def test_hook_module_schema_and_cli_options(tmp_path, runner):
    (tmp_path / "plugin.py").write_text(
        textwrap.dedent(
            """
            import click
            from pytask import Option, hookimpl

            @hookimpl
            def pytask_register_config_options(schema):
                schema.register(Option[int](
                    "plugins.demo.level",
                    default=1,
                    help="Demo level.",
                    deprecated_aliases=("level",),
                    commands=("build",),
                ))

            @hookimpl
            def pytask_extend_command_line_interface(cli):
                cli.commands["build"].params.append(
                    click.Option(["--level"], type=int, default=1)
                )

            @hookimpl
            def pytask_parse_config(config):
                if config.get("level") != 3:
                    raise ValueError(f"unexpected level: {config.get('level')!r}")
            """
        )
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    _write_pyproject(tmp_path, "[tool.pytask]\nlevel = 2\n")
    result = runner.invoke(
        cli,
        [
            str(tmp_path),
            "--hook-module",
            (tmp_path / "plugin.py").as_posix(),
            "--level",
            "3",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output


def test_canonical_plugin_table_is_resolved_and_overridable(tmp_path, runner):
    (tmp_path / "plugin.py").write_text(
        textwrap.dedent(
            """
            from pytask import Option, hookimpl

            @hookimpl
            def pytask_register_config_options(schema):
                schema.register(Option[int](
                    "plugins.demo.level",
                    default=1,
                    help="Demo level.",
                    commands=("build",),
                ))
            """
        )
    )
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask.plugins.demo]
        level = 4
        """,
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(
        cli,
        [
            str(tmp_path),
            "--hook-module",
            (tmp_path / "plugin.py").as_posix(),
            "-O",
            "plugins.demo.level=5",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output


def test_cli_scalar_string_for_multiple_option(tmp_path, runner):
    _write_pyproject(tmp_path, '[tool.pytask]\nignore = "task_x.py"\n')
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(cli, [str(tmp_path)])
    assert result.exit_code == ExitCode.OK, result.output
    assert "task_x" not in result.output


def test_cli_pdbcls_tuple_is_preserved(tmp_path, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(cli, [str(tmp_path), "--pdbcls", "pdb:Pdb"])
    assert result.exit_code == ExitCode.OK, result.output


def test_auto_discovered_hook_module_cli_option(tmp_path, runner):
    (tmp_path / "hooks.py").write_text(
        textwrap.dedent(
            """
            import click
            from pytask import Option, hookimpl

            @hookimpl
            def pytask_extend_command_line_interface(cli):
                cli.commands["build"].params.append(
                    click.Option(["--new-option"], is_flag=True, default=False)
                )
            """
        )
    )
    _write_pyproject(tmp_path, '[tool.pytask]\nhook_module = ["hooks.py"]\n')
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    for _ in range(2):
        result = runner.invoke(cli, [str(tmp_path), "--new-option"])
        assert result.exit_code == ExitCode.OK, result.output


def test_no_config_skips_hook_module_preload(tmp_path, runner):
    marker = tmp_path / "loaded.txt"
    (tmp_path / "hooks.py").write_text(
        textwrap.dedent(
            f"""
            from pathlib import Path
            from pytask import Option, hookimpl

            @hookimpl
            def pytask_extend_command_line_interface(cli):
                Path({str(marker)!r}).write_text("loaded")
            """
        )
    )
    _write_pyproject(tmp_path, '[tool.pytask]\nhook_module = ["hooks.py"]\n')
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(
        cli,
        [
            str(tmp_path),
            "--no-config",
            "-c",
            (tmp_path / "pyproject.toml").as_posix(),
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert not marker.exists()


def test_nested_override_append(tmp_path, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(
        cli,
        [
            "config",
            "show",
            "executors",
            "--format",
            "json",
            "-O",
            'executors.foo.args+=["a"]',
            "-O",
            'executors.foo.args+=["b"]',
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    values = json.loads(result.output)["values"]
    assert values[0]["value"] == {"foo": {"args": ["a", "b"]}}


def test_override_for_other_command_is_an_error(tmp_path, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(cli, [str(tmp_path), "-O", "layout=neato"])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "only available" in result.output


def test_config_show_explicit_config_defaults_paths_to_config_root(tmp_path, runner):
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "pyproject.toml").write_text("[tool.pytask]\n")
    result = runner.invoke(
        cli,
        [
            "config",
            "show",
            "paths",
            "--config",
            (sub / "pyproject.toml").as_posix(),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    values = json.loads(result.output)["values"]
    assert values[0]["value"] == [str(sub.resolve())]


def test_hook_module_schema_cli_metadata_generates_option(tmp_path, runner):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            import click
            from pytask import Option, hookimpl


            @hookimpl
            def pytask_register_config_options(schema):
                schema.register(Option[int](
                    "plugins.demo.level",
                    default=1,
                    converter=click.IntRange(1, 5),
                    help="Demo level.",
                    deprecated_aliases=("level",),
                    commands=("build",),
                    cli=click.Option(["--demo-level"], type=click.IntRange(1, 5)),
                ))


            @hookimpl
            def pytask_parse_config(config):
                Path(VALUE_FILE).write_text(str(config.get_value("level")))
            """
        ).replace("VALUE_FILE", repr((tmp_path / "value.txt").as_posix()))
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask.plugins.demo]
        level = 2
        """,
    )
    result = runner.invoke(
        cli,
        [
            str(tmp_path),
            "--hook-module",
            plugin.as_posix(),
            "--demo-level",
            "4",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert (tmp_path / "value.txt").read_text() == "4"

    result = runner.invoke(
        cli,
        [
            str(tmp_path),
            "--hook-module",
            plugin.as_posix(),
            "--demo-level",
            "9",
        ],
    )
    assert result.exit_code != ExitCode.OK
    assert "9 is not in the range 1<=x<=5" in result.output

    # A failed parse must not leave project options on the next invocation.
    result = runner.invoke(cli, ["build", "--no-config", "--demo-level", "3"])
    assert "No such option" in result.output
    assert "--demo-level" in result.output


def test_schema_cli_metadata_supports_flags_multiple_and_count(tmp_path, runner):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            import click
            from pytask import Option, hookimpl


            @hookimpl
            def pytask_register_config_options(schema):
                schema.register(Option[bool](
                    "plugins.demo.flag",
                    default=False,
                    commands=("collect",),
                    cli=click.Option(["--flag"], is_flag=True),
                ),
                Option[list[str]](
                    "plugins.demo.tags",
                    default=[],
                    converter=list,
                    commands=("collect",),
                    cli=click.Option(["--tag"], type=str, multiple=True),
                ),
                Option[int](
                    "plugins.demo.verbosity",
                    default=0,
                    converter=click.IntRange(0, 2),
                    commands=("collect",),
                    cli=click.Option(["-q", "--verbosity"], count=True),
                ))


            @hookimpl
            def pytask_parse_config(config):
                Path(VALUE_FILE).write_text(
                    f"{config.get_value('plugins.demo.flag')}|{config.get_value('plugins.demo.tags')}|"
                    f"{config.get_value('plugins.demo.verbosity')}"
                )
            """
        ).replace("VALUE_FILE", repr((tmp_path / "values.txt").as_posix()))
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(
        cli,
        [
            "collect",
            str(tmp_path),
            "--hook-module",
            plugin.as_posix(),
            "--flag",
            "--tag",
            "a",
            "--tag",
            "b",
            "-qq",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert (tmp_path / "values.txt").read_text() == "True|['a', 'b']|2"


@pytest.mark.parametrize("command", ["build", "config"])
def test_invalid_sources_reported_together(tmp_path, runner, command, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask]
        dry_run = "false"
        task_files = ["task_*.py", 42]
        """,
    )
    args = (
        ["config", "validate"] if command == "config" else ["build", "--verbose", "3"]
    )
    result = runner.invoke(
        cli, [*args, "-c", str(tmp_path / "pyproject.toml"), "-O", "max_failures=0"]
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "pyproject.toml" in "".join(result.output.splitlines())
    assert "dry_run" in result.output
    assert "task_files" in result.output
    assert "-O max_failures" in result.output
    assert "Start pytask session" not in result.output
    if command == "build":
        assert "4 configuration errors" in result.output
        assert "--verbose" in result.output
    else:
        assert "3 configuration errors" in result.output


@pytest.mark.parametrize("command", ["build", "config"])
def test_invalid_config_file_values_bypass_click_validation(tmp_path, runner, command):
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask]
        verbose = "oops"
        dry_run = "false"
        task_files = [1]
        """,
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    args = ["config", "validate"] if command == "config" else ["build"]
    result = runner.invoke(
        cli,
        [
            *args,
            "-c",
            str(tmp_path / "pyproject.toml"),
        ],
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "3 configuration errors" in result.output
    assert "Invalid value for" not in result.output
    for key in ("verbose", "dry_run", "task_files"):
        assert key in result.output
    assert "pyproject.toml" in "".join(result.output.splitlines())


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("log_level", "info", logging.INFO),
        ("log_cli_level", "debug", logging.DEBUG),
        ("log_file_level", 30, logging.WARNING),
    ],
)
def test_log_levels_are_normalized_during_resolution(tmp_path, key, value, expected):
    session = build(paths=tmp_path, **{key: value})
    assert session.exit_code == ExitCode.OK
    assert session.config[key] == expected
    assert session.config._settings.get_value(key) == expected


@pytest.mark.parametrize("command", ["build", "config"])
def test_invalid_log_levels_fail_config_validate_and_build(tmp_path, runner, command):
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask]
        log_level = "INVALID"
        log_cli_level = "ALSO_INVALID"
        log_file_level = "BAD"
        """,
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    args = ["config", "validate"] if command == "config" else ["build"]
    result = runner.invoke(
        cli,
        [*args, "-c", str(tmp_path / "pyproject.toml")],
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "3 configuration errors" in result.output
    for key in ("log_level", "log_cli_level", "log_file_level"):
        assert key in result.output
    assert "pyproject.toml" in "".join(result.output.splitlines())


@pytest.mark.parametrize("command", ["build", "config"])
def test_invalid_pdbcls_fails_config_validate_and_build(tmp_path, runner, command):
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask]
        pdbcls = "not-a-valid-pdbcls"
        """,
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    args = ["config", "validate"] if command == "config" else ["build"]
    result = runner.invoke(
        cli,
        [*args, "-c", str(tmp_path / "pyproject.toml")],
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "pdbcls" in result.output
    assert "pyproject.toml" in "".join(result.output.splitlines())


@pytest.mark.parametrize("command", ["build", "config"])
def test_invalid_filterwarnings_fails_config_validate_and_build(
    tmp_path, runner, command
):
    _write_pyproject(
        tmp_path,
        """
        [tool.pytask]
        filterwarnings = ["invalid::UserWarning"]
        """,
    )
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    args = ["config", "validate"] if command == "config" else ["build"]
    result = runner.invoke(
        cli,
        [*args, "-c", str(tmp_path / "pyproject.toml")],
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "filterwarnings" in result.output
    assert "pyproject.toml" in "".join(result.output.splitlines())
