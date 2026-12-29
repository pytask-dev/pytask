"""Commands for inspecting, validating, and migrating pytask configuration."""

from __future__ import annotations

import enum
import json
import warnings
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import click
import tomlkit

from _pytask.config.migrate import _atomic_write_text
from _pytask.config.migrate import _format_diff
from _pytask.config.migrate import _locate_migration_file
from _pytask.config.migrate import _migrate_document
from _pytask.config.migrate import _parse_migration_file
from _pytask.config.migrate import _validate_migrated_text
from _pytask.config.resolver import _scrub_secret
from _pytask.config.runtime import ConfigInvocation
from _pytask.config.runtime import create_legacy_config
from _pytask.config.runtime import resolve_invocation
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import OptionSpec
from _pytask.config.schema import read_config_file
from _pytask.config.setup import build_schema
from _pytask.config.utils import find_project_root_and_config
from _pytask.config.validation import validate_config
from _pytask.exceptions import ConfigurationError
from _pytask.outcomes import ExitCode
from _pytask.pluginmanager import hookimpl
from _pytask.pluginmanager import storage
from _pytask.warnings_utils import PytaskWarning

if TYPE_CHECKING:
    from pluggy import PluginManager

    from _pytask.config.resolver import ResolvedConfig


__all__ = ["config_group", "pytask_extend_command_line_interface"]

_CONTEXT_SETTINGS: dict[str, Any] = {
    "help_option_names": ("-h", "--help"),
    "show_default": True,
}


def _echo_error(message: str) -> None:
    click.echo(f"Error: {message}")


def _fail(message: str, code: int = int(ExitCode.CONFIGURATION_FAILED)) -> None:
    _echo_error(message)
    raise SystemExit(code)


def _fail_from_exception(exc: Exception) -> None:
    if isinstance(exc, click.ClickException):
        message = exc.format_message()
        message = message.removeprefix("Error: ")
    else:
        message = str(exc)
    _fail(message)


def _jsonable(value: Any) -> Any:
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def _format_value(value: Any) -> str:
    return json.dumps(_jsonable(value), sort_keys=True, default=str)


def _format_origin_flag(show_origin: bool, origin: str) -> str:
    return f"  (origin: {origin})" if show_origin else ""


def _unknown_messages(resolved: ResolvedConfig) -> list[str]:
    messages: list[str] = []
    schema = resolved.schema
    for key, entry in resolved.unknown.items():
        suggestion = schema.nearest(key) if schema is not None else None
        hint = f" Did you mean {suggestion!r}?" if suggestion else ""
        messages.append(
            f"Unknown configuration option {key!r} in {entry.origin}.{hint}"
        )
    return messages


def _drop_consumed_legacy_unknowns(pm: PluginManager, resolved: ResolvedConfig) -> None:
    """Ignore unknown keys that a legacy plugin's parse hook consumes."""
    if not resolved.unknown:
        return

    config = create_legacy_config(resolved, pm=pm)
    hook_caller = getattr(pm.hook, "pytask_parse_config", None)
    if hook_caller is None:
        return
    for hookimpl_ in hook_caller.get_hookimpls():
        plugin = hookimpl_.plugin
        module_name = getattr(plugin, "__name__", "")
        if module_name.startswith("_pytask."):
            continue
        try:
            hookimpl_.function(config=config)
        except Exception:  # noqa: BLE001, S112
            continue
    for key in list(resolved.unknown):
        if key in config._touched or key.split(".")[-1] in config._touched:
            del resolved.unknown[key]


def _resolve_cli_config(
    *,
    config_path: Path | None,
    no_config: bool,
    overrides: tuple[str, ...] | list[str],
    strict: bool,
    command: str = "build",
) -> ResolvedConfig:
    """Resolve configuration for a config subcommand."""
    pm = storage.get()
    schema = build_schema(pm)
    cwd = Path.cwd()

    if no_config:
        file_path: Path | None = None
        file_values: dict[str, Any] = {}
        file_table: str | None = None
        root = cwd
        explicit_config = False
    elif config_path is not None:
        path = Path(config_path)
        if not path.is_absolute():
            path = cwd / path
        path = path.resolve()
        file_values, meta = read_config_file(path)
        file_path = path
        file_table = meta["table"]
        root = path.parent
        explicit_config = True
    else:
        root, file_path = find_project_root_and_config([cwd])
        if file_path is not None:
            file_values, meta = read_config_file(file_path)
            file_table = meta["table"]
        else:
            file_values = {}
            file_table = None
        explicit_config = False

    invocation = ConfigInvocation(
        command=command,
        file_values=file_values,
        file_path=file_path,
        file_table=file_table,
        root=root,
        overrides=[str(override) for override in overrides],
        strict=strict,
        no_config=no_config,
        fallback_paths=[root] if explicit_config else [cwd],
        explicit_config=explicit_config,
    )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", PytaskWarning)
        resolved = resolve_invocation(pm, invocation, schema)

    _drop_consumed_legacy_unknowns(pm, resolved)

    if strict and resolved.unknown:
        messages = _unknown_messages(resolved)
        msg = "Unknown configuration options in strict mode:\n" + "\n".join(messages)
        raise ConfigurationError(msg)

    return resolved


def _redact_entry(entry: dict[str, Any], spec: OptionSpec | None) -> dict[str, Any]:
    if spec is None or not spec.secret:
        return entry
    secret_value = entry.get("value")
    redacted = {**entry, "value": "<redacted>"}

    def _clean(text: Any) -> str:
        value = str(text)
        if "<redacted>" in value:
            return value
        return _scrub_secret(value, secret_value)

    if "origin" in redacted:
        redacted["origin"] = _clean(redacted["origin"])
    if "shadowed" in redacted:
        redacted["shadowed"] = [_clean(origin) for origin in redacted["shadowed"]]
    return redacted


def _selected_entries(  # noqa: C901, PLR0912, PLR0915
    resolved: ResolvedConfig,
    schema: ConfigSchema,
    keys: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Return entries, optionally filtered by keys or nested dotted keys."""
    all_entries = resolved.entries()
    entries_by_key = {entry["key"]: entry for entry in all_entries}

    if not keys:
        return [_redact_entry(entry, schema.get(entry["key"])) for entry in all_entries]

    selected: list[dict[str, Any]] = []
    seen: set[str] = set()

    for raw_key in keys:
        token = raw_key.strip()
        if not token:
            continue
        canonical, _, _ = schema.resolve_alias(token)
        spec = schema.get(canonical)

        if canonical in resolved.values and canonical in entries_by_key:
            entry = _redact_entry(entries_by_key[canonical], spec)
            display_key = canonical
            if display_key not in seen:
                seen.add(display_key)
                selected.append(entry)
            continue

        if token in resolved.unknown and token in entries_by_key:
            entry = _redact_entry(entries_by_key[token], None)
            if token not in seen:
                seen.add(token)
                selected.append(entry)
            continue

        if canonical in resolved.unknown and canonical in entries_by_key:
            entry = _redact_entry(entries_by_key[canonical], None)
            if canonical not in seen:
                seen.add(canonical)
                selected.append(entry)
            continue

        # Support filtering by a nested path inside a mapping-valued option,
        # for example ``experimental.execution-engine`` or ``markers.slow``.
        candidates = [
            existing
            for existing in resolved.values
            if canonical.startswith(existing + ".")
        ]
        if candidates:
            prefix = max(candidates, key=len)
            parent = resolved.values[prefix]
            nested_path = canonical[len(prefix) + 1 :].split(".")
            value: Any = parent.value
            found = True
            for part in nested_path:
                if isinstance(value, Mapping) and part in value:
                    value = value[part]
                else:
                    found = False
                    break
            if found:
                parent_spec = schema.get(prefix)
                entry = _redact_entry(
                    {
                        "key": canonical,
                        "value": _jsonable(value),
                        "origin": str(parent.origin),
                        "shadowed": [str(origin) for origin in parent.shadowed],
                    },
                    parent_spec,
                )
                if canonical not in seen:
                    seen.add(canonical)
                    selected.append(entry)
                continue

        suggestion = schema.nearest(token)
        hint = f" Did you mean {suggestion!r}?" if suggestion else ""
        msg = f"Unknown configuration key {token!r}.{hint}"
        raise ConfigurationError(msg)

    return selected


def _print_text_entries(
    resolved: ResolvedConfig,
    entries: list[dict[str, Any]],
    *,
    show_origin: bool,
) -> None:
    config_text = str(resolved.config_path) if resolved.config_path else "(none)"
    root_text = str(resolved.root) if resolved.root else "(none)"
    click.echo(f"Config: {config_text}")
    click.echo(f"Root: {root_text}")

    for entry in entries:
        line = f"{entry['key']} = {_format_value(entry['value'])}"
        if entry.get("unknown"):
            line += " [unknown]"
        line += _format_origin_flag(show_origin, str(entry.get("origin", "")))
        click.echo(line)

    for message in resolved.warnings:
        click.echo(f"Warning: {message}")
    for message in resolved.deprecated:
        click.echo(f"Deprecated: {message}")


def _print_toml_entries(entries: list[dict[str, Any]]) -> None:
    data: dict[str, Any] = {}
    for entry in entries:
        value = entry["value"]
        if value is None:
            continue
        data[entry["key"]] = _jsonable(value)
    click.echo(tomlkit.dumps(data), nl=False)


@click.group(name="config", context_settings=_CONTEXT_SETTINGS)
def config_group() -> None:
    """Inspect, validate, and migrate pytask configuration."""


@config_group.command("show")
@click.argument("keys", nargs=-1)
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Path to a TOML configuration file.",
)
@click.option(
    "--no-config",
    is_flag=True,
    default=False,
    help="Ignore configuration files and show defaults and overrides only.",
)
@click.option(
    "-O",
    "--override",
    "overrides",
    multiple=True,
    metavar="KEY=VALUE",
    help="Override a configuration value (repeatable).",
)
@click.option(
    "--strict-config",
    is_flag=True,
    default=False,
    help="Treat configuration warnings as errors.",
)
@click.option(
    "--origin",
    "--show-origin",
    "show_origin",
    is_flag=True,
    default=False,
    help="Show the provenance of each value.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["table", "json", "toml"], case_sensitive=False),
    default="table",
    show_default=True,
    help="Output format.",
)
def show_command(  # noqa: PLR0913, PLR0917
    keys: tuple[str, ...],
    config_path: Path | None,
    no_config: bool,
    overrides: tuple[str, ...],
    strict_config: bool,
    show_origin: bool,
    output_format: str,
) -> None:
    """Show effective configuration values."""
    try:
        resolved = _resolve_cli_config(
            config_path=config_path,
            no_config=no_config,
            overrides=overrides,
            strict=strict_config,
        )
        schema = build_schema(storage.get())
        entries = _selected_entries(resolved, schema, keys)
    except Exception as exc:  # noqa: BLE001
        _fail_from_exception(exc)
        return

    sort_format = output_format.lower()
    if sort_format == "json":
        payload = {
            "config": str(resolved.config_path) if resolved.config_path else None,
            "root": str(resolved.root) if resolved.root else None,
            "values": entries,
            "warnings": resolved.warnings,
            "deprecated": resolved.deprecated,
        }
        click.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
    elif sort_format == "toml":
        _print_toml_entries(entries)
    else:
        _print_text_entries(resolved, entries, show_origin=show_origin)


def _describe_matches_plugin(spec: OptionSpec, plugin: str) -> bool:
    if plugin == "core":
        return spec.plugin is None
    if spec.plugin is not None and (
        spec.plugin == plugin or spec.plugin.startswith(plugin + ".")
    ):
        return True
    return (
        spec.key == plugin
        or spec.key.startswith(plugin + ".")
        or spec.key.startswith(f"plugins.{plugin}.")
    )


def _describe_matches_key(spec: OptionSpec, key: str) -> bool:
    needle = key.lower()
    candidates = [spec.key, *spec.aliases]
    return any(needle in candidate.lower() for candidate in candidates)


@config_group.command("describe")
@click.argument("keys", nargs=-1)
@click.option(
    "--plugin",
    "plugins",
    multiple=True,
    metavar="NAME",
    help="Only describe options belonging to a plugin or namespace.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["table", "json"], case_sensitive=False),
    default="table",
    show_default=True,
    help="Output format.",
)
def describe_command(
    keys: tuple[str, ...],
    plugins: tuple[str, ...],
    output_format: str,
) -> None:
    """Describe registered configuration options."""
    try:
        schema = build_schema(storage.get())
    except Exception as exc:  # noqa: BLE001
        _fail_from_exception(exc)
        return

    specs = schema.specs()
    if keys:
        specs = [
            spec
            for spec in specs
            if any(_describe_matches_key(spec, key) for key in keys)
        ]
    if plugins:
        specs = [
            spec
            for spec in specs
            if any(_describe_matches_plugin(spec, plugin) for plugin in plugins)
        ]

    if output_format.lower() == "json":
        metadata = schema.as_dict()
        payload = {"options": [metadata[spec.key] for spec in specs]}
        click.echo(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return

    if not specs:
        click.echo("No matching configuration options.")
        return

    for index, spec in enumerate(specs):
        if index:
            click.echo()
        commands = ", ".join(spec.commands) if spec.commands else "-"
        aliases = ", ".join(spec.aliases) if spec.aliases else "-"
        click.echo(spec.key)
        click.echo(f"  type: {spec.type_name}")
        click.echo(f"  default: {_format_value(spec.default)}")
        click.echo(f"  commands: {commands}")
        click.echo(f"  cli_option: {spec.cli_option or '-'}")
        click.echo(f"  aliases: {aliases}")
        click.echo(f"  plugin: {spec.plugin or '-'}")
        click.echo(f"  help: {spec.help}")


@config_group.command("validate")
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Path to a TOML configuration file.",
)
@click.option(
    "--no-config",
    is_flag=True,
    default=False,
    help="Validate defaults and overrides without reading a configuration file.",
)
@click.option(
    "-O",
    "--override",
    "overrides",
    multiple=True,
    metavar="KEY=VALUE",
    help="Override a configuration value (repeatable).",
)
@click.option(
    "--strict-config",
    is_flag=True,
    default=False,
    help="Treat configuration warnings as errors.",
)
def validate_command(  # noqa: C901, PLR0912
    config_path: Path | None,
    no_config: bool,
    overrides: tuple[str, ...],
    strict_config: bool,
) -> None:
    """Validate the effective configuration."""
    try:
        resolved = _resolve_cli_config(
            config_path=config_path,
            no_config=no_config,
            overrides=overrides,
            strict=strict_config,
        )
    except Exception as exc:  # noqa: BLE001
        _fail_from_exception(exc)
        return

    unknown_messages = _unknown_messages(resolved)
    if strict_config and unknown_messages:
        _fail(
            "Unknown configuration options in strict mode:\n"
            + "\n".join(unknown_messages)
        )
        return

    try:
        config = create_legacy_config(resolved, pm=storage.get())
        validate_config(config, pm=storage.get())
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, click.ClickException):
            message = exc.format_message().removeprefix("Error: ")
        else:
            message = str(exc)
        schema = resolved.schema
        if schema is not None:
            for spec in schema.specs():
                if not spec.secret:
                    continue
                config_value = resolved.values.get(spec.key)
                if config_value is not None:
                    message = _scrub_secret(message, config_value.value)
        _fail(message)
        return

    for message in resolved.warnings:
        click.echo(f"Warning: {message}")
    for message in resolved.deprecated:
        click.echo(f"Deprecated: {message}")
    for message in unknown_messages:
        click.echo(f"Warning: {message}")

    if resolved.config_path is not None:
        click.echo(f"OK: {resolved.config_path}")
    else:
        click.echo("OK: no configuration file found")


@config_group.command("migrate")
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Path to a TOML configuration file.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Print the migration diff without writing the file.",
)
@click.option(
    "--check",
    is_flag=True,
    default=False,
    help="Exit with status 1 if migration changes are needed.",
)
def migrate_command(  # noqa: C901
    config_path: Path | None,
    dry_run: bool,
    check: bool,
) -> None:
    """Migrate legacy configuration tables and flat plugin keys."""
    try:
        path = _locate_migration_file(config_path)
        original, doc = _parse_migration_file(path)
        pm: PluginManager = storage.get()
        schema = build_schema(pm)
        messages, unknown_keys = _migrate_document(doc, schema, path)
        new_text = tomlkit.dumps(doc)
        if new_text != original:
            _validate_migrated_text(path, original, new_text)
    except Exception as exc:  # noqa: BLE001
        _fail_from_exception(exc)
        return

    for message in messages:
        click.echo(message)
    for key in unknown_keys:
        click.echo(f"Unknown key left at [tool.pytask]: {key}")

    changed = new_text != original
    if not changed:
        if check:
            click.echo("Configuration is up to date.")
        else:
            click.echo("Nothing to migrate.")
        return

    diff_text = _format_diff(path, original, new_text)

    if check:
        click.echo(diff_text, nl=False)
        click.echo("Configuration requires migration.")
        raise SystemExit(1)

    if dry_run:
        click.echo(diff_text, nl=False)
        click.echo("Dry run: no changes were written.")
        return

    try:
        _atomic_write_text(path, new_text, original=original)
    except ConfigurationError as exc:
        _fail_from_exception(exc)
        return
    except OSError as exc:
        _fail(f"Could not write configuration file {path}: {exc}")
        return

    backup_path = path.with_name(f"{path.name}.bak")
    click.echo(diff_text, nl=False)
    click.echo(f"Updated {path}.")
    click.echo(f"Original configuration preserved as {backup_path}.")


@hookimpl
def pytask_extend_command_line_interface(cli: click.Group) -> None:
    """Add the ``config`` command group to the command line interface."""
    cli.add_command(config_group)
