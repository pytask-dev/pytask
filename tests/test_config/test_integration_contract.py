from __future__ import annotations

import textwrap
import warnings

import click
import pytest

from _pytask.config.runtime import Config
from _pytask.config.schema import CliOption
from _pytask.config.schema import Option
from _pytask.warnings_utils import PytaskWarning
from pytask import ExitCode
from pytask import build
from pytask import cli
from pytask import hookimpl
from tests.test_config.cli_helpers import register_plugin_for_build
from tests.test_config.cli_helpers import register_plugin_for_cli
from tests.test_config.cli_helpers import write_config


def _write_hook_plugin(tmp_path, record_path):
    plugin = tmp_path / "contract_hook.py"
    plugin.write_text(
        textwrap.dedent(
            f"""
            from pathlib import Path

            import click
            from pytask import CliOption, Option, hookimpl


            def report_level(ctx, param, value):
                click.echo(f"Click level: {{value}}")
                return value


            @hookimpl
            def pytask_config_schema(schema):
                schema.register(Option(
                    "plugins.contract.level",
                    type=click.IntRange(1, 10),
                    default=2,
                    help="Contract level.",
                    aliases=("contract_level",),
                    cli=CliOption("--contract-level", callback=report_level),
                ))


            @hookimpl
            def pytask_parse_config(config):
                Path({str(record_path)!r}).write_text(
                    str(config.get_value("plugins.contract.level"))
                )
            """
        ).lstrip(),
        encoding="utf-8",
    )
    return plugin


class ContractPlugin:
    def __init__(self):
        self.parsed = []
        self.validated = []

    @hookimpl
    def pytask_config_schema(self, schema):
        schema.register(
            Option(
                "plugins.contract.level",
                type=click.IntRange(1, 10),
                default=2,
                help="Contract level.",
                aliases=("contract_level",),
                cli=CliOption(("--contract-level",), help="Contract level."),
            )
        )

    @hookimpl
    def pytask_validate_config(self, config):
        self.validated.append(config.get_value("plugins.contract.level"))

    @hookimpl
    def pytask_parse_config(self, config):
        self.parsed.append(config.get_value("plugins.contract.level"))


class ValidationPlugin:
    def __init__(self):
        self.events = []

    @hookimpl
    def pytask_config_schema(self, schema):
        schema.register(
            Option(
                "plugins.check.limit",
                default=1,
                aliases=("check_limit",),
            )
        )

    @hookimpl
    def pytask_validate_config(self, config):
        assert isinstance(config, Config)
        limit = config.get_value("plugins.check.limit")
        self.events.append(("validate", limit))
        if limit > 10:
            msg = "check.limit must be at most 10"
            raise ValueError(msg)

    @hookimpl
    def pytask_parse_config(self, config):
        self.events.append(("parse", config.get_value("plugins.check.limit")))

    @hookimpl
    def pytask_post_parse(self, config):
        self.events.append(("post_parse", config.get_value("plugins.check.limit")))


def test_precedence_defaults_file_override_cli_and_python(
    tmp_path, monkeypatch, runner
):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    record_path = tmp_path / "recorded.txt"
    plugin_path = _write_hook_plugin(tmp_path, record_path)

    def run_cli(config_content, extra_args=()):
        write_config(tmp_path, config_content)
        result = runner.invoke(
            cli,
            [
                "build",
                str(tmp_path),
                "--hook-module",
                plugin_path.as_posix(),
                *extra_args,
            ],
        )
        assert result.exit_code == ExitCode.OK, result.output
        level = int(record_path.read_text())
        if not extra_args:
            assert f"Click level: {level}" in result.output
        return level

    assert run_cli("[tool.pytask]\n") == 2
    assert run_cli("[tool.pytask.plugins.contract]\nlevel = 3\n") == 3
    assert (
        run_cli(
            "[tool.pytask.plugins.contract]\nlevel = 3\n",
            ["-O", "plugins.contract.level=4"],
        )
        == 4
    )
    assert (
        run_cli(
            "[tool.pytask.plugins.contract]\nlevel = 3\n",
            ["-O", "plugins.contract.level=4", "--contract-level", "5"],
        )
        == 5
    )

    plugin = ContractPlugin()
    register_plugin_for_build(monkeypatch, plugin)

    write_config(tmp_path, "[tool.pytask]\n")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert session.config.get_value("plugins.contract.level") == 2

    write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 3\n")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert session.config.get_value("plugins.contract.level") == 3
    assert session.config.get_config_value("plugins.contract.level").origin.layer == (
        "file"
    )

    session = build(paths=tmp_path, **{"plugins.contract.level": 5})
    assert session.exit_code == ExitCode.OK
    assert session.config.get_value("plugins.contract.level") == 5
    assert session.config.get_config_value("plugins.contract.level").origin.layer == (
        "programmatic"
    )
    assert plugin.validated[-1] == 5
    assert plugin.parsed[-1] == 5


def test_dedicated_cli_alias_spelling_has_no_deprecation_warning(tmp_path, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    record_path = tmp_path / "recorded.txt"
    plugin_path = _write_hook_plugin(tmp_path, record_path)
    write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 3\n")

    with warnings.catch_warnings(record=True) as records:
        warnings.simplefilter("always")
        result = runner.invoke(
            cli,
            [
                "build",
                str(tmp_path),
                "--hook-module",
                plugin_path.as_posix(),
                "--contract-level",
                "5",
            ],
        )
    assert result.exit_code == ExitCode.OK, result.output
    assert int(record_path.read_text()) == 5
    assert not [
        record
        for record in records
        if issubclass(record.category, PytaskWarning)
        and "deprecated" in str(record.message).lower()
    ]


def test_override_alias_warns_but_canonical_override_does_not(tmp_path, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    record_path = tmp_path / "recorded.txt"
    plugin_path = _write_hook_plugin(tmp_path, record_path)
    write_config(tmp_path, "[tool.pytask]\n")

    with warnings.catch_warnings(record=True) as records:
        warnings.simplefilter("always")
        result = runner.invoke(
            cli,
            [
                "build",
                str(tmp_path),
                "--hook-module",
                plugin_path.as_posix(),
                "-O",
                "contract_level=4",
            ],
        )
    assert result.exit_code == ExitCode.OK, result.output
    assert int(record_path.read_text()) == 4
    messages = [
        str(record.message)
        for record in records
        if issubclass(record.category, PytaskWarning)
    ]
    assert any(
        "contract_level" in message and "plugins.contract.level" in message
        for message in messages
    )

    with warnings.catch_warnings(record=True) as records:
        warnings.simplefilter("always")
        result = runner.invoke(
            cli,
            [
                "build",
                str(tmp_path),
                "--hook-module",
                plugin_path.as_posix(),
                "-O",
                "plugins.contract.level=4",
            ],
        )
    assert result.exit_code == ExitCode.OK, result.output
    assert int(record_path.read_text()) == 4
    assert not [
        record
        for record in records
        if issubclass(record.category, PytaskWarning)
        and "deprecated" in str(record.message).lower()
    ]


def test_deprecated_flat_alias_warns_for_file_and_python_arguments(
    tmp_path, monkeypatch
):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    plugin = ContractPlugin()
    register_plugin_for_build(monkeypatch, plugin)

    write_config(tmp_path, "[tool.pytask]\ncontract_level = 3\n")
    with pytest.warns(PytaskWarning, match="contract_level"):
        session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert session.config.get_value("plugins.contract.level") == 3

    write_config(tmp_path, "[tool.pytask]\n")
    with pytest.warns(PytaskWarning, match="contract_level"):
        session = build(paths=tmp_path, contract_level=4)
    assert session.exit_code == ExitCode.OK
    assert session.config.get_value("plugins.contract.level") == 4

    with warnings.catch_warnings(record=True) as records:
        warnings.simplefilter("always")
        session = build(paths=tmp_path, **{"plugins.contract.level": 5})
    assert session.exit_code == ExitCode.OK
    assert session.config.get_value("plugins.contract.level") == 5
    assert not [
        record
        for record in records
        if issubclass(record.category, PytaskWarning)
        and "deprecated" in str(record.message).lower()
    ]


def test_strict_config_rejects_migrated_alias_but_accepts_canonical_key(
    tmp_path, runner
):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    record_path = tmp_path / "recorded.txt"
    plugin_path = _write_hook_plugin(tmp_path, record_path)

    write_config(tmp_path, "[tool.pytask]\ncontract_level = 3\n")
    result = runner.invoke(
        cli,
        [
            "build",
            str(tmp_path),
            "--hook-module",
            plugin_path.as_posix(),
            "--strict-config",
        ],
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "contract_level" in result.output

    write_config(tmp_path, "[tool.pytask]\n")
    result = runner.invoke(
        cli,
        [
            "build",
            str(tmp_path),
            "--hook-module",
            plugin_path.as_posix(),
            "-O",
            "contract_level=3",
            "--strict-config",
        ],
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "contract_level" in result.output

    write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 3\n")
    result = runner.invoke(
        cli,
        [
            "build",
            str(tmp_path),
            "--hook-module",
            plugin_path.as_posix(),
            "--strict-config",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert int(record_path.read_text()) == 3


def test_cli_and_python_parity_for_validation(tmp_path, monkeypatch, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    record_path = tmp_path / "recorded.txt"
    plugin_path = _write_hook_plugin(tmp_path, record_path)
    write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 3\n")

    result = runner.invoke(
        cli,
        [
            "build",
            str(tmp_path),
            "--hook-module",
            plugin_path.as_posix(),
            "--contract-level",
            "5",
        ],
    )
    assert result.exit_code == ExitCode.OK, result.output
    assert int(record_path.read_text()) == 5

    result = runner.invoke(
        cli,
        [
            "build",
            str(tmp_path),
            "--hook-module",
            plugin_path.as_posix(),
            "--contract-level",
            "11",
        ],
    )
    assert result.exit_code != ExitCode.OK
    assert "11" in result.output

    plugin = ContractPlugin()
    register_plugin_for_build(monkeypatch, plugin)
    session = build(paths=tmp_path, **{"plugins.contract.level": 5})
    assert session.exit_code == ExitCode.OK

    session = build(paths=tmp_path, **{"plugins.contract.level": 11})
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED

    write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 11\n")
    result = runner.invoke(
        cli,
        [
            "build",
            str(tmp_path),
            "--hook-module",
            plugin_path.as_posix(),
        ],
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED

    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED


def test_validation_hook_runs_in_config_validate_without_backend_init(
    tmp_path, monkeypatch, runner
):
    plugin = ValidationPlugin()
    register_plugin_for_cli(monkeypatch, plugin)
    config_path = write_config(
        tmp_path,
        """
        [tool.pytask.plugins.check]
        limit = 4
        unknown = 1
        """,
    )

    result = runner.invoke(
        cli,
        ["config", "validate", "-c", config_path.as_posix()],
    )
    assert result.exit_code == 0, result.output
    assert "OK:" in result.output
    assert "plugins.check.unknown" in result.output
    assert plugin.events == [("validate", 4)]

    write_config(
        tmp_path,
        """
        [tool.pytask.plugins.check]
        limit = 11
        """,
    )
    result = runner.invoke(
        cli,
        ["config", "validate", "-c", config_path.as_posix()],
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "check.limit must be at most 10" in result.output
    assert plugin.events == [("validate", 4), ("validate", 11)]


def test_config_validate_catches_core_validation_errors(tmp_path, runner):
    config_path = write_config(
        tmp_path,
        """
        [tool.pytask]
        exclusive_groups = { default = { threads = 1 } }
        """,
    )

    result = runner.invoke(
        cli,
        ["config", "validate", "-c", config_path.as_posix()],
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "exclusive_groups requires experimental.execution-engine = true." in (
        result.output
    )


def test_validation_hook_runs_in_configure_before_parse(tmp_path, monkeypatch):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    write_config(
        tmp_path,
        """
        [tool.pytask.plugins.check]
        limit = 5
        """,
    )
    plugin = ValidationPlugin()
    register_plugin_for_build(monkeypatch, plugin)

    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert plugin.events == [
        ("validate", 5),
        ("parse", 5),
        ("post_parse", 5),
    ]

    write_config(
        tmp_path,
        """
        [tool.pytask.plugins.check]
        limit = 11
        """,
    )
    plugin.events.clear()

    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED
    assert plugin.events == [("validate", 11)]
