from __future__ import annotations

import json
import tomllib

import click
from pluggy import PluginManager

from _pytask import hookspecs
from _pytask.click import ColoredCommand
from _pytask.click import ColoredGroup
from _pytask.config import commands as config_command
from _pytask.config.converters import parse_bool
from _pytask.config.resolver import resolve_config
from _pytask.config.runtime import ConfigInvocation
from _pytask.config.runtime import create_legacy_config
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from _pytask.config.setup import build_schema as build_runtime_schema
from _pytask.pluginmanager import hookimpl
from _pytask.shared import parse_markers
from tests.test_config.cli_helpers import config_cli
from tests.test_config.cli_helpers import write_config


def _secret_schema() -> ConfigSchema:
    schema = ConfigSchema()
    schema.register(
        Option[str](
            "api_token",
            default="default-token",
            deprecated_aliases=("token",),
            secret=True,
        ),
        Option[bool]("socket_secret", default=False, secret=True),
        Option[dict[str, str]](
            "markers",
            default={},
            converter=parse_markers,
        ),
    )
    return schema


def test_migration_keeps_secret_values_out_of_diffs(tmp_path, runner, monkeypatch):
    schema = ConfigSchema()
    schema.register(
        Option[str](
            "plugins.demo.token", default="", deprecated_aliases=("token",), secret=True
        )
    )
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = write_config(
        tmp_path, '[tool.pytask.ini_options]\ntoken = "private-value"\n'
    )
    for flags, status in [(["--check"], 1), (["--dry-run"], 0), ([], 0)]:
        result = runner.invoke(
            config_cli, ["config", "migrate", "-c", str(path), *flags]
        )
        assert result.exit_code == status, result.output
        assert "private-value" not in result.output
        assert "token" in result.output
    migrated = tomllib.loads(path.read_text(encoding="utf-8"))
    assert migrated["tool"]["pytask"]["plugins"]["demo"] == {"token": "private-value"}


def test_flat_dict_is_derived_from_canonical_values(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option[int]("plugins.demo.level", default=1, deprecated_aliases=("level",)),
        Option[str](
            "plugins.demo.token",
            default="default-token",
            deprecated_aliases=("token",),
            secret=True,
        ),
    )

    resolved = resolve_config(
        schema,
        ConfigInvocation(
            command="build", file_values={"plugins.demo.level": 4}, root=tmp_path
        ),
    )

    assert not hasattr(resolved, "legacy_fields")
    assert set(resolved.values) == {
        "paths",
        "plugins.demo.level",
        "plugins.demo.token",
    }
    config = create_legacy_config(resolved)
    assert "default-token" not in repr(config)
    flat = config.copy()
    assert flat["plugins.demo.level"] == 4
    assert flat["level"] == 4
    assert flat["token"] == "default-token"  # noqa: S105
    assert flat["root"] == tmp_path
    assert flat["config"] is None
    assert flat["command"] == "build"

    # Mutating canonical state is reflected immediately in derived aliases.
    resolved.values["plugins.demo.level"].value = 9
    assert create_legacy_config(resolved).copy()["level"] == 9

    entries = {entry["key"]: entry for entry in resolved.entries()}
    assert entries["plugins.demo.token"]["value"] == "<redacted>"
    assert entries["plugins.demo.token"]["origin"] == "default:default"
    raw_entries = {entry["key"]: entry for entry in resolved.entries(redact=False)}
    assert raw_entries["plugins.demo.token"]["value"] == "default-token"


def test_secret_override_origin_and_shadowed_origins_are_redacted(
    tmp_path, runner, monkeypatch
):
    schema = _secret_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = write_config(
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
    path = write_config(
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
    path = write_config(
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
    path = write_config(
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
    schema.register(
        Option[str]("ordinary_option", default="visible-default"),
        Option[str](
            "api_token",
            default=_FAKE_SECRET_DEFAULT,
            deprecated_aliases=("token",),
            secret=True,
        ),
        Option[dict[str, object]](
            "credentials",
            default={"password": _FAKE_NESTED_SECRET_DEFAULT},
            deprecated_aliases=("auth",),
            secret=True,
        ),
        Option[bool]("socket_secret", default=False, secret=True),
        Option[dict[str, str]](
            "markers",
            default={},
            converter=parse_markers,
        ),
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
    path = write_config(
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
            "auth.password",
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
    (nested_entry,) = json.loads(nested.output)["values"]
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

    path = write_config(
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
    bad_default_schema.register(
        Option[str](
            "bad_secret",
            default="FAKE-INVALID-DEFAULT-SECRET",
            converter=parse_bool,
            secret=True,
        )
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
        def pytask_register_config_options(self, schema):
            schema.register(
                Option[str](
                    "ordinary_option",
                    default="visible-default",
                    help="Ordinary option.",
                    cli=click.Option(["--ordinary-option"], help="Ordinary option."),
                ),
                Option[str](
                    "api_token",
                    default="FAKE-CLI-HELP-SECRET",
                    help="API token.",
                    secret=True,
                    cli=click.Option(
                        ["--api-token"], help="API token.", show_default=True
                    ),
                ),
            )

    @click.group(cls=ColoredGroup, context_settings={"show_default": True})
    def isolated_cli():
        """Isolated CLI for secret help tests."""

    @isolated_cli.command(cls=ColoredCommand)
    def build():
        """Build command."""

    isolated_cli.commands["build"].params.append(click.Option(["--plain"], type=int))

    pm = PluginManager("pytask")
    pm.add_hookspecs(hookspecs)
    pm.register(SecretCliPlugin())
    build_runtime_schema(pm, cli=isolated_cli)

    result = runner.invoke(isolated_cli, ["build", "--help"])
    assert result.exit_code == 0, result.output
    _assert_secret_absent(result, "FAKE-CLI-HELP-SECRET")
    assert "[default: visible-default]" in result.output
    assert "API token." in result.output
    assert "object at" not in result.output
