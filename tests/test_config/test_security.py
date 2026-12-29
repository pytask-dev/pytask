from __future__ import annotations

import json
import textwrap
import tomllib

import click
import pytest
from pluggy import PluginManager

from _pytask import hookspecs
from _pytask.config import commands as config_command
from _pytask.config.commands import pytask_extend_command_line_interface
from _pytask.config.resolver import resolve_config
from _pytask.config.schema import CliOption
from _pytask.config.schema import ConfigSchema
from _pytask.config.setup import build_schema as build_runtime_schema
from _pytask.exceptions import ConfigurationError
from _pytask.pluginmanager import hookimpl
from _pytask.shared import parse_markers
from pytask import ExitCode
from pytask import cli


@click.group()
def config_cli() -> None:
    """Root CLI with the config command group for isolated tests."""


pytask_extend_command_line_interface(config_cli)


def _write_config(tmp_path, content: str):
    path = tmp_path / "pyproject.toml"
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return path


def _secret_schema() -> ConfigSchema:
    schema = ConfigSchema()
    schema.add_option(
        "api_token",
        default="default-token",
        type=str,
        aliases=("token",),
        secret=True,
    )
    schema.add_option("socket_secret", default=False, type=bool, secret=True)
    schema.add_option(
        "markers",
        default={},
        converter=lambda value, _layer: parse_markers(value),
        type=dict,
    )
    return schema


def test_flat_dict_is_derived_from_canonical_values(tmp_path):
    schema = ConfigSchema()
    schema.add_option("plugins.demo.level", default=1, type=int, aliases=("level",))
    schema.add_option(
        "plugins.demo.token",
        default="default-token",
        type=str,
        aliases=("token",),
        secret=True,
    )

    resolved = resolve_config(
        schema,
        command="build",
        file_values={"plugins.demo.level": 4},
        file_path=None,
        file_table=None,
        cli_values=None,
        api_values=None,
        overrides=None,
        command_paths=None,
        strict=False,
        root=tmp_path,
    )

    assert not hasattr(resolved, "legacy_fields")
    assert set(resolved.values) == {
        "paths",
        "plugins.demo.level",
        "plugins.demo.token",
    }
    flat = resolved.to_flat_dict()
    assert flat["plugins.demo.level"] == 4
    assert flat["level"] == 4
    assert flat["token"] == "default-token"  # noqa: S105
    assert flat["root"] == tmp_path
    assert flat["config"] is None
    assert flat["command"] == "build"

    # Mutating canonical state is reflected immediately in derived aliases.
    resolved.values["plugins.demo.level"].value = 9
    assert resolved.to_flat_dict()["level"] == 9

    entries = {entry["key"]: entry for entry in resolved.entries()}
    assert entries["plugins.demo.token"]["value"] == "<redacted>"
    assert entries["plugins.demo.token"]["origin"] == "default:default"
    raw_entries = {entry["key"]: entry for entry in resolved.entries(redact=False)}
    assert raw_entries["plugins.demo.token"]["value"] == "default-token"


def test_nested_override_rejects_scalar_option(tmp_path, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(cli, [str(tmp_path), "-O", "verbose.foo=1"])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "verbose" in result.output
    assert "mapping" in result.output or "nested" in result.output


def test_nested_override_rejects_traversal_through_scalar(tmp_path, runner):
    path = _write_config(
        tmp_path,
        """
        [tool.pytask.experimental]
        execution-engine = true
        """,
    )
    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "-c",
            str(path),
            "-O",
            "experimental.execution-engine.foo=1",
        ],
    )
    assert result.exit_code == 2
    assert "experimental.execution-engine.foo" in result.output
    assert "not a mapping" in result.output

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "--no-config",
            "-O",
            "experimental.execution-engine=true",
            "-O",
            "experimental.execution-engine.foo=1",
        ],
    )
    assert result.exit_code == 2
    assert "experimental.execution-engine.foo" in result.output
    assert "not a mapping" in result.output


def test_nested_overrides_work_for_valid_mappings(tmp_path, runner):
    path = _write_config(
        tmp_path,
        """
        [tool.pytask]
        markers = { fast = "Fast tests" }
        """,
    )
    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "markers",
            "-c",
            str(path),
            "--format",
            "json",
            "-O",
            'markers.slow="Slow tests"',
        ],
    )
    assert result.exit_code == 0, result.output
    entry = json.loads(result.output)["values"][0]
    assert entry["value"] == {
        "fast": "Fast tests",
        "slow": "Slow tests",
    }

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "experimental",
            "--no-config",
            "--format",
            "json",
            "-O",
            "experimental.execution-engine=true",
        ],
    )
    assert result.exit_code == 0, result.output
    entry = json.loads(result.output)["values"][0]
    assert entry["value"] == {"execution-engine": True}

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "executors",
            "--no-config",
            "--format",
            "json",
            "-O",
            'executors.foo.args+=["a"]',
            "-O",
            'executors.foo.args+=["b"]',
        ],
    )
    assert result.exit_code == 0, result.output
    entry = json.loads(result.output)["values"][0]
    assert entry["value"] == {"foo": {"args": ["a", "b"]}}


def test_nested_override_validates_merged_mapping_with_converter(tmp_path, runner):
    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "markers",
            "--no-config",
            "--format",
            "json",
            "-O",
            "markers.foo=1",
        ],
    )
    assert result.exit_code == 2
    assert "markers" in result.output

    path = _write_config(
        tmp_path,
        """
        [tool.pytask]
        markers = { fast = "Fast tests" }
        """,
    )
    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "markers",
            "-c",
            str(path),
            "--format",
            "json",
            "-O",
            'markers.bad-name="Invalid"',
        ],
    )
    assert result.exit_code == 2
    assert "markers" in result.output


def test_secret_override_origin_and_shadowed_origins_are_redacted(
    tmp_path, runner, monkeypatch
):
    schema = _secret_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = _write_config(
        tmp_path,
        """
        [tool.pytask]
        api_token = "file-top-secret"
        """,
    )

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "-c",
            str(path),
            "--format",
            "json",
            "-O",
            "api_token=first-top-secret",
            "-O",
            "api_token=final-top-secret",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "file-top-secret" not in result.output
    assert "first-top-secret" not in result.output
    assert "final-top-secret" not in result.output
    entries = {entry["key"]: entry for entry in json.loads(result.output)["values"]}
    token = entries["api_token"]
    assert token["value"] == "<redacted>"
    assert token["origin"] == "override:-O api_token="
    assert token["shadowed"]
    assert "override:-O api_token=" in token["shadowed"]
    assert all("top-secret" not in str(item) for item in token["shadowed"])

    text_result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "api_token",
            "-c",
            str(path),
            "--origin",
            "-O",
            "api_token=text-top-secret",
        ],
    )
    assert text_result.exit_code == 0, text_result.output
    assert "text-top-secret" not in text_result.output
    assert "file-top-secret" not in text_result.output
    assert "-O api_token=" in text_result.output

    toml_result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "-c",
            str(path),
            "--format",
            "toml",
            "-O",
            "api_token=toml-top-secret",
        ],
    )
    assert toml_result.exit_code == 0, toml_result.output
    assert "toml-top-secret" not in toml_result.output
    assert "file-top-secret" not in toml_result.output
    parsed = tomllib.loads(toml_result.output)
    assert parsed["api_token"] == "<redacted>"  # noqa: S105


def test_secret_conversion_errors_redact_values(tmp_path, runner, monkeypatch):
    schema = _secret_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = _write_config(
        tmp_path,
        """
        [tool.pytask]
        socket_secret = "file-top-secret"
        """,
    )

    result = runner.invoke(
        config_cli, ["config", "show", "-c", str(path), "--format", "json"]
    )
    assert result.exit_code == 2
    assert "socket_secret" in result.output
    assert "file-top-secret" not in result.output

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "--no-config",
            "--format",
            "json",
            "-O",
            "socket_secret=override-top-secret",
        ],
    )
    assert result.exit_code == 2
    assert "socket_secret" in result.output
    assert "override-top-secret" not in result.output

    result = runner.invoke(
        config_cli,
        [
            "config",
            "validate",
            "-c",
            str(path),
        ],
    )
    assert result.exit_code == 2
    assert "file-top-secret" not in result.output


def test_secret_strict_deprecation_redacts_values(tmp_path, runner, monkeypatch):
    schema = _secret_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = _write_config(
        tmp_path,
        """
        [tool.pytask]
        token = "file-alias-top-secret"
        """,
    )

    result = runner.invoke(
        config_cli,
        ["config", "show", "-c", str(path), "--format", "json"],
    )
    assert result.exit_code == 0, result.output
    assert "file-alias-top-secret" not in result.output
    data = json.loads(result.output)
    assert any("deprecated" in message for message in data["deprecated"])
    assert all("top-secret" not in message for message in data["deprecated"])

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "-c",
            str(path),
            "--strict-config",
            "-O",
            "token=override-alias-top-secret",
        ],
    )
    assert result.exit_code == 2
    assert "deprecated" in result.output
    assert "file-alias-top-secret" not in result.output
    assert "override-alias-top-secret" not in result.output


def test_validate_command_uses_adapter_and_redacts_secret_override(
    tmp_path, runner, monkeypatch
):
    schema = _secret_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = _write_config(
        tmp_path,
        """
        [tool.pytask]
        api_token = "file-top-secret"
        """,
    )

    result = runner.invoke(
        config_cli,
        [
            "config",
            "validate",
            "-c",
            str(path),
            "--strict-config",
            "-O",
            "api_token=override-top-secret",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "OK:" in result.output
    assert "file-top-secret" not in result.output
    assert "override-top-secret" not in result.output


def _r_plugin_schema() -> ConfigSchema:
    schema = ConfigSchema()
    schema.add_option(
        "plugins.r.serializer",
        default="json",
        type=str,
        aliases=("r_serializer",),
    )
    schema.add_option(
        "plugins.r.serializer_fallback",
        default="pickle",
        type=str,
        aliases=("r_serializer_fallback",),
    )
    schema.add_option(
        "plugins.r.cache_dir",
        default=".cache",
        type=str,
        aliases=("r_cache_dir",),
    )
    return schema


def test_migrate_maps_plugin_alias_to_canonical_plugin_table(
    runner, tmp_path, monkeypatch
):
    schema = _r_plugin_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = tmp_path / "pyproject.toml"
    path.write_text(
        textwrap.dedent(
            """\
            # project config
            [project]
            name = "demo"

            [tool.pytask]
            # comment before serializer
            r_serializer = "csv"  # inline serializer comment
            r_serializer_fallback = "json"
            unknown_option = true
            """
        ),
        encoding="utf-8",
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    content = path.read_text(encoding="utf-8")
    assert "# comment before serializer" in content
    assert "# inline serializer comment" in content
    assert "# project config" in content
    data = tomllib.loads(content)
    pytask = data["tool"]["pytask"]
    assert "r_serializer" not in pytask
    assert "r_serializer_fallback" not in pytask
    assert pytask["unknown_option"] is True
    assert pytask["plugins"]["r"] == {
        "serializer": "csv",
        "serializer_fallback": "json",
    }
    assert "Unknown key left at [tool.pytask]: unknown_option" in result.output

    before = path.read_text(encoding="utf-8")
    second = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert second.exit_code == 0, second.output
    assert "Nothing to migrate." in second.output
    assert path.read_text(encoding="utf-8") == before


def test_migrate_preserves_existing_plugin_table_and_reports_conflicts(
    runner, tmp_path, monkeypatch
):
    schema = _r_plugin_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = tmp_path / "pyproject.toml"
    path.write_text(
        textwrap.dedent(
            """\
            [tool.pytask]
            r_serializer = "csv"  # moved inline
            r_cache_dir = "build/cache"

            [tool.pytask.plugins.r]
            serializer_fallback = "json"  # existing inline
            """
        ),
        encoding="utf-8",
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    content = path.read_text(encoding="utf-8")
    assert "# moved inline" in content
    assert "# existing inline" in content
    data = tomllib.loads(content)
    assert data["tool"]["pytask"]["plugins"]["r"] == {
        "serializer_fallback": "json",
        "serializer": "csv",
        "cache_dir": "build/cache",
    }

    conflict = tmp_path / "conflict.toml"
    original = textwrap.dedent(
        """\
        [tool.pytask]
        r_serializer = "csv"

        [tool.pytask.plugins.r]
        serializer = "json"
        """
    )
    conflict.write_text(original, encoding="utf-8")
    failed = runner.invoke(config_cli, ["config", "migrate", "-c", str(conflict)])
    assert failed.exit_code == 2
    assert "already defined" in failed.output
    assert conflict.read_text(encoding="utf-8") == original


def test_override_alias_warns_and_strict_rejects_it(runner, monkeypatch):
    schema = ConfigSchema()
    schema.add_option(
        "plugins.contract.level",
        default=2,
        type=int,
        aliases=("contract_level",),
    )
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "contract_level",
            "--no-config",
            "--format",
            "json",
            "-O",
            "contract_level=4",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["values"][0]["value"] == 4
    assert data["values"][0]["origin"] == "override:-O contract_level="
    assert any(
        "contract_level" in message and "plugins.contract.level" in message
        for message in data["deprecated"]
    )

    canonical = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "plugins.contract.level",
            "--no-config",
            "--format",
            "json",
            "-O",
            "plugins.contract.level=4",
        ],
    )
    assert canonical.exit_code == 0, canonical.output
    assert json.loads(canonical.output)["deprecated"] == []

    strict = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "contract_level",
            "--no-config",
            "--format",
            "json",
            "--strict-config",
            "-O",
            "contract_level=4",
        ],
    )
    assert strict.exit_code == 2
    assert "contract_level" in strict.output
    assert "deprecated" in strict.output


def test_nested_mapping_alias_override_merges_and_warns(tmp_path):
    schema = ConfigSchema()
    schema.add_option(
        "plugins.contract.settings",
        default={"a": 1},
        type=dict,
        aliases=("contract_settings",),
    )

    resolved = resolve_config(
        schema,
        command="build",
        file_values=None,
        file_path=None,
        file_table=None,
        cli_values=None,
        api_values=None,
        overrides=["contract_settings.b=2"],
        command_paths=None,
        strict=False,
        root=tmp_path,
    )
    assert resolved.value("plugins.contract.settings") == {"a": 1, "b": 2}
    assert any(
        "contract_settings" in message and "plugins.contract.settings" in message
        for message in resolved.deprecated
    )

    canonical = resolve_config(
        schema,
        command="build",
        file_values=None,
        file_path=None,
        file_table=None,
        cli_values=None,
        api_values=None,
        overrides=["plugins.contract.settings.b=2"],
        command_paths=None,
        strict=False,
        root=tmp_path,
    )
    assert canonical.value("plugins.contract.settings") == {"a": 1, "b": 2}
    assert canonical.deprecated == []

    with pytest.raises(ConfigurationError, match="contract_settings"):
        resolve_config(
            schema,
            command="build",
            file_values=None,
            file_path=None,
            file_table=None,
            cli_values=None,
            api_values=None,
            overrides=["contract_settings.b=2"],
            command_paths=None,
            strict=True,
            root=tmp_path,
        )


def test_secret_alias_override_keeps_alias_in_redacted_origin(runner, monkeypatch):
    schema = _secret_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "api_token",
            "--no-config",
            "--format",
            "json",
            "-O",
            "token=alias-top-secret",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "alias-top-secret" not in result.output
    data = json.loads(result.output)
    entry = data["values"][0]
    assert entry["value"] == "<redacted>"
    assert entry["origin"] == "override:-O token="
    assert any("token" in message for message in data["deprecated"])
    assert all("alias-top-secret" not in message for message in data["deprecated"])


def test_resolver_rejects_nested_override_on_scalar_schema_option(tmp_path):
    schema = ConfigSchema()
    schema.add_option("count", default=1, type=int)
    with pytest.raises(ConfigurationError, match="not mapping-valued"):
        resolve_config(
            schema,
            command="build",
            file_values=None,
            file_path=None,
            file_table=None,
            cli_values=None,
            api_values=None,
            overrides=["count.foo=1"],
            command_paths=None,
            strict=False,
            root=tmp_path,
        )


def test_resolver_parent_non_mapping_error_is_clear(tmp_path):
    schema = ConfigSchema()
    schema.add_option("settings", default={}, type=dict)
    with pytest.raises(ConfigurationError, match="not a mapping"):
        resolve_config(
            schema,
            command="build",
            file_values={"settings": {"nested": "scalar"}},
            file_path=None,
            file_table=None,
            cli_values=None,
            api_values=None,
            overrides=["settings.nested.child=1"],
            command_paths=None,
            strict=False,
            root=tmp_path,
        )


_FAKE_SECRET_DEFAULT = "FAKE-SECRET-DEFAULT-12345"  # noqa: S105
_FAKE_NESTED_SECRET_DEFAULT = "FAKE-NESTED-SECRET-DEFAULT-67890"  # noqa: S105


def _assert_secret_absent(result, *secrets: str) -> None:
    for secret in secrets:
        assert secret not in result.stdout
        # Click 8.1 mixes stderr into stdout unless separate capture is requested.
        if result.stderr_bytes is not None:
            assert secret not in result.stderr
        assert secret not in result.output


def _synthetic_security_schema() -> ConfigSchema:
    schema = ConfigSchema()
    schema.add_option("ordinary_option", default="visible-default", type=str)
    schema.add_option(
        "api_token",
        default=_FAKE_SECRET_DEFAULT,
        type=str,
        aliases=("token",),
        secret=True,
    )
    schema.add_option(
        "credentials",
        default={"password": _FAKE_NESTED_SECRET_DEFAULT},
        type=dict,
        secret=True,
    )
    schema.add_option("socket_secret", default=False, type=bool, secret=True)
    schema.add_option(
        "markers",
        default={},
        converter=lambda value, _layer: parse_markers(value),
        type=dict,
    )
    return schema


def test_describe_redacts_secret_defaults_and_keeps_ordinary_defaults(
    runner, monkeypatch
):
    schema = _synthetic_security_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    for output_format in ("table", "json"):
        result = runner.invoke(
            config_cli, ["config", "describe", "--format", output_format]
        )
        assert result.exit_code == 0, result.output
        _assert_secret_absent(result, _FAKE_SECRET_DEFAULT, _FAKE_NESTED_SECRET_DEFAULT)
        assert "ordinary_option" in result.output
        assert "visible-default" in result.output
        assert "api_token" in result.output
        if output_format == "json":
            payload = json.loads(result.output)
            options = {option["key"]: option for option in payload["options"]}
            assert options["ordinary_option"]["default"] == "visible-default"
            assert options["api_token"]["default"] == "<redacted>"
            assert options["api_token"]["secret"] is True
            assert options["credentials"]["default"] == "<redacted>"
        else:
            assert 'default: "<redacted>"' in result.output

    alias_result = runner.invoke(
        config_cli, ["config", "describe", "token", "--format", "json"]
    )
    assert alias_result.exit_code == 0, alias_result.output
    _assert_secret_absent(alias_result, _FAKE_SECRET_DEFAULT)
    options = json.loads(alias_result.output)["options"]
    assert [option["key"] for option in options] == ["api_token"]
    assert options[0]["default"] == "<redacted>"


def test_show_redacts_secret_defaults_across_formats(runner, monkeypatch):
    schema = _synthetic_security_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    for output_format in ("table", "json", "toml"):
        result = runner.invoke(
            config_cli,
            ["config", "show", "--no-config", "--format", output_format],
        )
        assert result.exit_code == 0, result.output
        _assert_secret_absent(
            result,
            _FAKE_SECRET_DEFAULT,
            _FAKE_NESTED_SECRET_DEFAULT,
            "default-token",
        )
        assert "visible-default" in result.output
        if output_format == "json":
            entries = {
                entry["key"]: entry for entry in json.loads(result.output)["values"]
            }
            assert entries["ordinary_option"]["value"] == "visible-default"
            assert entries["api_token"]["value"] == "<redacted>"
            assert entries["api_token"]["origin"] == "default:default"
            assert entries["credentials"]["value"] == "<redacted>"
            assert entries["credentials"]["origin"] == "default:default"
        elif output_format == "toml":
            parsed = tomllib.loads(result.output)
            assert parsed["ordinary_option"] == "visible-default"
            assert parsed["api_token"] == "<redacted>"  # noqa: S105
            assert parsed["credentials"] == "<redacted>"
        else:
            assert 'ordinary_option = "visible-default"' in result.output
            assert 'api_token = "<redacted>"' in result.output
            assert 'credentials = "<redacted>"' in result.output


def test_show_redacts_nested_alias_and_repeated_secret_overrides(
    tmp_path, runner, monkeypatch
):
    schema = _synthetic_security_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = _write_config(
        tmp_path,
        """
        [tool.pytask]
        api_token = "FILE-TOP-SECRET"
        credentials = { password = "FILE-NESTED-SECRET" }
        """,
    )
    secrets = (
        "FILE-TOP-SECRET",
        "FILE-NESTED-SECRET",
        "ALIAS-TOP-SECRET",
        "FIRST-TOP-SECRET",
        "FINAL-TOP-SECRET",
        "NESTED-OVERRIDE-SECRET",
    )
    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "-c",
            str(path),
            "--format",
            "json",
            "--origin",
            "-O",
            "token=ALIAS-TOP-SECRET",
            "-O",
            "api_token=FIRST-TOP-SECRET",
            "-O",
            "api_token=FINAL-TOP-SECRET",
            "-O",
            "credentials.password=NESTED-OVERRIDE-SECRET",
        ],
    )
    assert result.exit_code == 0, result.output
    _assert_secret_absent(result, *secrets)
    entries = {entry["key"]: entry for entry in json.loads(result.output)["values"]}
    token = entries["api_token"]
    assert token["value"] == "<redacted>"
    assert token["origin"] == "override:-O api_token="
    assert len(token["shadowed"]) >= 3
    assert "override:-O api_token=" in token["shadowed"]
    assert "override:-O token=" in token["shadowed"]
    assert all(secret not in str(token) for secret in secrets)
    credentials = entries["credentials"]
    assert credentials["value"] == "<redacted>"
    assert credentials["origin"] == "override:-O credentials.password="
    assert all(secret not in str(credentials) for secret in secrets)

    nested = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "credentials.password",
            "--no-config",
            "--format",
            "json",
            "-O",
            "credentials.password=NESTED-OVERRIDE-SECRET",
        ],
    )
    assert nested.exit_code == 0, nested.output
    _assert_secret_absent(nested, _FAKE_NESTED_SECRET_DEFAULT, "NESTED-OVERRIDE-SECRET")
    nested_entry = json.loads(nested.output)["values"][0]
    assert nested_entry["key"] == "credentials.password"
    assert nested_entry["value"] == "<redacted>"

    table = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "api_token",
            "-c",
            str(path),
            "--origin",
            "-O",
            "api_token=TABLE-TOP-SECRET",
        ],
    )
    assert table.exit_code == 0, table.output
    _assert_secret_absent(table, *secrets, "TABLE-TOP-SECRET")
    assert "-O api_token=" in table.output

    toml_result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "-c",
            str(path),
            "--format",
            "toml",
            "-O",
            "api_token=TOML-TOP-SECRET",
        ],
    )
    assert toml_result.exit_code == 0, toml_result.output
    _assert_secret_absent(toml_result, *secrets, "TOML-TOP-SECRET")
    assert tomllib.loads(toml_result.output)["api_token"] == "<redacted>"  # noqa: S105


def test_invalid_secret_values_and_defaults_are_redacted_on_all_streams(
    tmp_path, runner, monkeypatch
):
    schema = _synthetic_security_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    override = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "--no-config",
            "--format",
            "json",
            "-O",
            "socket_secret=FAKE-INVALID-OVERRIDE-SECRET",
        ],
    )
    assert override.exit_code == 2
    _assert_secret_absent(override, "FAKE-INVALID-OVERRIDE-SECRET")
    assert "socket_secret" in override.output

    path = _write_config(
        tmp_path,
        """
        [tool.pytask]
        socket_secret = "FAKE-INVALID-FILE-SECRET"
        """,
    )
    file_result = runner.invoke(
        config_cli, ["config", "show", "-c", str(path), "--format", "json"]
    )
    assert file_result.exit_code == 2
    _assert_secret_absent(file_result, "FAKE-INVALID-FILE-SECRET")
    assert "socket_secret" in file_result.output

    validate = runner.invoke(
        config_cli,
        [
            "config",
            "validate",
            "--no-config",
            "-O",
            "socket_secret=FAKE-INVALID-VALIDATE-SECRET",
        ],
    )
    assert validate.exit_code == 2
    _assert_secret_absent(validate, "FAKE-INVALID-VALIDATE-SECRET")
    assert "socket_secret" in validate.output

    bad_default_schema = ConfigSchema()
    bad_default_schema.add_option(
        "bad_secret",
        default="FAKE-INVALID-DEFAULT-SECRET",
        type=bool,
        secret=True,
    )
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: bad_default_schema)
    bad_default = runner.invoke(
        config_cli, ["config", "show", "--no-config", "--format", "json"]
    )
    assert bad_default.exit_code == 2
    _assert_secret_absent(bad_default, "FAKE-INVALID-DEFAULT-SECRET")
    assert "bad_secret" in bad_default.output


def test_generated_cli_help_redacts_secret_defaults(runner):
    class SecretCliPlugin:
        @hookimpl
        def pytask_config_schema(self, schema):
            schema.add_option(
                "ordinary_option",
                default="visible-default",
                type=str,
                help="Ordinary option.",
                cli=CliOption(("--ordinary-option",), help="Ordinary option."),
            )
            schema.add_option(
                "api_token",
                default="FAKE-CLI-HELP-SECRET",
                type=str,
                help="API token.",
                secret=True,
                cli=CliOption(
                    ("--api-token",),
                    help="API token.",
                    click_kwargs={"show_default": True},
                ),
            )

    @click.group(context_settings={"show_default": True})
    def isolated_cli():
        """Isolated CLI for secret help tests."""

    @isolated_cli.command()
    def build():
        """Build command."""

    pm = PluginManager("pytask")
    pm.add_hookspecs(hookspecs)
    pm.register(SecretCliPlugin())
    build_runtime_schema(pm, cli=isolated_cli)

    result = runner.invoke(isolated_cli, ["build", "--help"])
    assert result.exit_code == 0, result.output
    _assert_secret_absent(result, "FAKE-CLI-HELP-SECRET")
    assert "[default: visible-default]" in result.output
    assert "API token." in result.output
