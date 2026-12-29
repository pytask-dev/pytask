from __future__ import annotations

import importlib
import textwrap
import warnings

import click
import pytest

from _pytask import pluginmanager as pluginmanager_module
from _pytask.config.runtime import Config
from _pytask.config.runtime import LegacyConfigDict
from _pytask.config.schema import CliOption
from _pytask.warnings_utils import PytaskWarning
from pytask import ExitCode
from pytask import build
from pytask import cli
from pytask import hookimpl


def _register_plugin_for_build(monkeypatch: pytest.MonkeyPatch, plugin: object) -> None:
    build_module = importlib.import_module("_pytask.build")
    get_plugin_manager = build_module.get_plugin_manager

    def get_plugin_manager_with_plugin():
        plugin_manager = get_plugin_manager()
        plugin_manager.register(plugin)
        return plugin_manager

    monkeypatch.setattr(
        build_module, "get_plugin_manager", get_plugin_manager_with_plugin
    )


def _register_plugin_for_cli(monkeypatch: pytest.MonkeyPatch, plugin: object):
    real_get_plugin_manager = pluginmanager_module.get_plugin_manager
    plugin_manager = real_get_plugin_manager()
    plugin_manager.register(plugin)
    monkeypatch.setattr(
        pluginmanager_module,
        "get_plugin_manager",
        lambda: plugin_manager,
    )
    return plugin_manager


def _write_config(tmp_path, content: str):
    path = tmp_path / "pyproject.toml"
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


def _write_hook_plugin(tmp_path, record_path):
    plugin = tmp_path / "contract_hook.py"
    plugin.write_text(
        textwrap.dedent(
            f"""
            from pathlib import Path

            import click
            from pytask import CliOption, hookimpl


            @hookimpl
            def pytask_config_schema(schema):
                schema.for_plugin("contract").add_option(
                    "level",
                    type=click.IntRange(1, 10),
                    default=2,
                    help="Contract level.",
                    aliases=("contract_level",),
                    cli=CliOption(("--contract-level",), help="Contract level."),
                )


            @hookimpl
            def pytask_parse_config(config):
                view = config.for_plugin("contract")
                Path({str(record_path)!r}).write_text(
                    str(view.get_value("level"))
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
        schema.for_plugin("contract").add_option(
            "level",
            type=click.IntRange(1, 10),
            default=2,
            help="Contract level.",
            aliases=("contract_level",),
            cli=CliOption(("--contract-level",), help="Contract level."),
        )

    @hookimpl
    def pytask_validate_config(self, config):
        self.validated.append(config.for_plugin("contract").get_value("level"))

    @hookimpl
    def pytask_parse_config(self, config):
        self.parsed.append(config.for_plugin("contract").get_value("level"))


class ValidationPlugin:
    def __init__(self):
        self.events = []

    @hookimpl
    def pytask_config_schema(self, schema):
        schema.for_plugin("check").add_option(
            "limit",
            type=int,
            default=1,
            aliases=("check_limit",),
        )

    @hookimpl
    def pytask_validate_config(self, config):
        assert isinstance(config, Config)
        assert LegacyConfigDict is Config
        limit = config.for_plugin("check").get_value("limit")
        self.events.append(("validate", limit))
        if limit > 10:
            msg = "check.limit must be at most 10"
            raise ValueError(msg)

    @hookimpl
    def pytask_parse_config(self, config):
        self.events.append(("parse", config.for_plugin("check").get_value("limit")))

    @hookimpl
    def pytask_post_parse(self, config):
        self.events.append(
            ("post_parse", config.for_plugin("check").get_value("limit"))
        )


def test_precedence_defaults_file_override_cli_and_python(
    tmp_path, monkeypatch, runner
):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    record_path = tmp_path / "recorded.txt"
    plugin_path = _write_hook_plugin(tmp_path, record_path)

    def run_cli(config_content, extra_args=()):
        _write_config(tmp_path, config_content)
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
        return int(record_path.read_text())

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
    _register_plugin_for_build(monkeypatch, plugin)

    _write_config(tmp_path, "[tool.pytask]\n")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert session.config.get_value("plugins.contract.level") == 2

    _write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 3\n")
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
    _write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 3\n")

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
    _write_config(tmp_path, "[tool.pytask]\n")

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
    _register_plugin_for_build(monkeypatch, plugin)

    _write_config(tmp_path, "[tool.pytask]\ncontract_level = 3\n")
    with pytest.warns(PytaskWarning, match="contract_level"):
        session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert session.config.get_value("plugins.contract.level") == 3

    _write_config(tmp_path, "[tool.pytask]\n")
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

    _write_config(tmp_path, "[tool.pytask]\ncontract_level = 3\n")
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

    _write_config(tmp_path, "[tool.pytask]\n")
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

    _write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 3\n")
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
    _write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 3\n")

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
    _register_plugin_for_build(monkeypatch, plugin)
    session = build(paths=tmp_path, **{"plugins.contract.level": 5})
    assert session.exit_code == ExitCode.OK

    session = build(paths=tmp_path, **{"plugins.contract.level": 11})
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED

    _write_config(tmp_path, "[tool.pytask.plugins.contract]\nlevel = 11\n")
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
    _register_plugin_for_cli(monkeypatch, plugin)
    config_path = _write_config(
        tmp_path,
        """
        [tool.pytask.plugins.check]
        limit = 4
        """,
    )

    result = runner.invoke(
        cli,
        ["config", "validate", "-c", config_path.as_posix()],
    )
    assert result.exit_code == 0, result.output
    assert "OK:" in result.output
    assert plugin.events == [("validate", 4)]

    _write_config(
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
    config_path = _write_config(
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
    _write_config(
        tmp_path,
        """
        [tool.pytask.plugins.check]
        limit = 5
        """,
    )
    plugin = ValidationPlugin()
    _register_plugin_for_build(monkeypatch, plugin)

    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert plugin.events == [
        ("validate", 5),
        ("parse", 5),
        ("post_parse", 5),
    ]

    _write_config(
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
