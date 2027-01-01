"""Configuration resolution with provenance for pytask."""

from __future__ import annotations

import enum
import tomllib
import warnings
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import click
import msgspec

from _pytask.config.compat import warn_alias
from _pytask.config.diagnostics import file_origin
from _pytask.config.diagnostics import format_validation_issues
from _pytask.config.schema import REDACTED
from _pytask.config.schema import UNSET
from _pytask.config.schema import ConfigEntry
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from _pytask.config.schema import Origin
from _pytask.config.schema import ValidationIssue
from _pytask.config.schema import _clone_config_value
from _pytask.config.schema import _jsonable
from _pytask.config.schema import is_unset
from _pytask.exceptions import ConfigurationError
from _pytask.shared import parse_paths
from _pytask.shared import to_list
from _pytask.warnings_utils import PytaskDeprecationWarning

if TYPE_CHECKING:
    from _pytask.config.runtime import ConfigInvocation


@dataclass
class RawEntry:
    """A raw value from a source layer."""

    key: str
    value: Any
    origin: Origin
    base_dir: Path | None = None
    append: bool = False
    path: tuple[str, ...] = ()


def _secret_text_candidates(value: Any) -> list[str]:
    if value is None or value is UNSET:
        return []
    candidates: list[str] = []
    if isinstance(value, str):
        candidates.extend([value, repr(value)])
    else:
        candidates.extend([str(value), repr(value)])
    unique = dict.fromkeys(candidate for candidate in candidates if candidate)
    return sorted(unique, key=len, reverse=True)


def _scrub_secret(text: str, secret_value: Any) -> str:
    """Replace any representation of a secret value in diagnostic text."""
    for candidate in _secret_text_candidates(secret_value):
        if candidate != REDACTED and candidate in text:
            text = text.replace(candidate, REDACTED)
    return text


class ResolvedConfig:
    """Resolved configuration with provenance."""

    def __init__(self, schema: ConfigSchema, invocation: ConfigInvocation) -> None:
        self.values: dict[str, ConfigEntry[Any]] = {}
        self.unknown: dict[str, RawEntry] = {}
        self.warnings: list[str] = []
        self.deprecated: list[str] = []
        self.file_table = invocation.file_table
        self.config_path = invocation.file_path
        self.root = invocation.root or (
            self.config_path.parent if self.config_path else Path.cwd()
        )
        self.command = invocation.command
        self.schema = schema
        self.strict = invocation.strict

    def redact_text(self, text: str) -> str:
        """Scrub resolved secret values from arbitrary diagnostic text."""
        schema = self.schema
        for option in schema._iter_options():
            if not option.secret:
                continue
            config_value = self.values.get(option.key)
            if config_value is not None:
                text = _scrub_secret(text, config_value.value)
        return text

    def entries(self, *, redact: bool = True) -> list[dict[str, Any]]:
        """Return serializable entries including provenance."""
        out = []
        schema = self.schema
        for key in sorted(self.values):
            cv = self.values[key]
            option = schema._get(key)
            value: Any = (
                REDACTED
                if redact and option is not None and option.secret
                else _jsonable(cv.value)
            )
            out.append(
                {
                    "key": key,
                    "value": value,
                    "origin": str(cv.origin),
                    "shadowed": [str(o) for o in cv.shadowed],
                }
            )
        for key in sorted(self.unknown):
            entry = self.unknown[key]
            out.append(
                {
                    "key": key,
                    "value": _jsonable(entry.value),
                    "origin": str(entry.origin),
                    "shadowed": [],
                    "unknown": True,
                }
            )
        return out


def _expand_nested_values(
    schema: ConfigSchema, values: Mapping[str, Any], prefix: str = ""
) -> dict[str, Any]:
    """Expand nested TOML tables into canonical dotted keys where registered."""
    result: dict[str, Any] = {}
    canonical_keys = schema._keys()
    for key, value in values.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if schema._get(full_key) is not None:
            result[full_key] = value
            continue
        if isinstance(value, Mapping) and any(
            existing.startswith(full_key + ".") for existing in canonical_keys
        ):
            result.update(_expand_nested_values(schema, value, full_key))
            continue
        result[full_key] = value
    return result


def resolve_config(  # noqa: C901
    schema: ConfigSchema, invocation: ConfigInvocation
) -> ResolvedConfig:
    """Resolve the supplied layers in increasing precedence order."""
    file_values = invocation.file_values
    file_path = invocation.file_path
    file_table = invocation.file_table
    strict = invocation.strict
    resolved = ResolvedConfig(schema, invocation)

    issues: list[ValidationIssue] = []
    # Defaults layer.
    for option in schema._iter_options():
        origin = Origin(
            "default",
            "default",
            detail=f"default from {option._plugin or 'pytask'}",
        )
        try:
            value = _entry_value(
                option, RawEntry(option.key, option.default, origin), None, resolved
            )
            resolved.values[option.key] = ConfigEntry(
                key=option.key,
                value=value,
                origin=origin,
            )
        except ConfigurationError as e:
            issues.append(ValidationIssue(option.key, origin, str(e)))

    if file_path is not None and file_table == "tool.pytask.ini_options":
        resolved.deprecated.append(
            f"The [tool.pytask.ini_options] table in {file_path} is deprecated "
            "and will be removed in pytask 0.9. Use [tool.pytask] or run "
            "'pytask config migrate'."
        )

    file_entries: list[RawEntry] = []
    if file_values:
        file_values = _expand_nested_values(schema, file_values)
        base = file_path.parent if file_path is not None else None
        for key, value in file_values.items():
            origin = file_origin(file_path, file_table, key)
            file_entries.append(
                RawEntry(key=key, value=value, origin=origin, base_dir=base)
            )

    override_entries = []
    for index, token in enumerate(invocation.overrides, 1):
        try:
            override_entries.append(_parse_override(schema, token))
        except ConfigurationError as e:
            origin = Origin(
                "override",
                f"--override #{index}",
                detail=f"--override #{index}",
            )
            issues.append(ValidationIssue(None, origin, str(e)))
    cli_entries = _field_entries(
        invocation.cli_values,
        "cli",
        "cli",
        origins=invocation.cli_origins,
    )
    api_entries = _field_entries(invocation.api_values, "programmatic", "api")

    for entries in (file_entries, override_entries, cli_entries, api_entries):
        for entry in entries:
            try:
                _apply_entry(schema, resolved, entry)
            except ConfigurationError as e:
                issues.append(ValidationIssue(entry.key, entry.origin, str(e)))

    if issues:
        redacted_issues = [
            ValidationIssue(
                issue.key,
                issue.origin,
                resolved.redact_text(issue.message),
            )
            for issue in issues
        ]
        raise ConfigurationError(
            format_validation_issues(redacted_issues),
            issues=redacted_issues,
        )

    _finalize_paths(resolved, fallback_paths=invocation.fallback_paths)

    resolved.warnings = [
        resolved.redact_text(message) for message in dict.fromkeys(resolved.warnings)
    ]
    resolved.deprecated = [
        resolved.redact_text(message) for message in dict.fromkeys(resolved.deprecated)
    ]

    if strict and (resolved.warnings or resolved.deprecated):
        msg = (
            "Configuration contains warnings while strict mode is enabled:\n"
            + "\n".join([*resolved.warnings, *resolved.deprecated])
        )
        raise ConfigurationError(msg)
    return resolved


def _field_entries(
    values: dict[str, Any],
    layer: str,
    prefix: str,
    *,
    origins: Mapping[str, Origin] | None = None,
) -> list[RawEntry]:
    entries = []
    for key, value in values.items():
        if is_unset(value):
            continue
        origin = origins.get(key) if origins is not None else None
        if origin is None:
            detail = "Python API" if layer == "programmatic" else None
            origin = Origin(layer, f"{prefix}:{key}", detail=detail)
        entries.append(RawEntry(key, value, origin))
    return entries


def _parse_override(schema: ConfigSchema, token: str) -> RawEntry:
    if "=" not in token:
        msg = "Invalid override. Expected KEY=VALUE."
        raise ConfigurationError(msg)
    key_part, raw_value = token.split("=", 1)
    sign = "="
    if key_part.endswith("+"):
        key_part = key_part[:-1]
        sign = "+="
    key = key_part.strip()
    if not key:
        msg = "Invalid override. Missing key before '='."
        raise ConfigurationError(msg)
    option, nested = schema._match_key(key)
    if option is None:
        suggestion = schema._nearest(key)
        hint = f" Did you mean {suggestion!r}?" if suggestion else ""
        msg = f"Unknown configuration option {key!r}.{hint}"
        raise ConfigurationError(msg)
    if any(not part for part in nested):
        msg = f"Invalid nested override key {key!r}."
        raise ConfigurationError(msg)
    value = _parse_override_value(raw_value)
    origin_ref = f"-O {key}{sign}"
    source = f"-O {key}{sign.removesuffix('=')}"
    origin = Origin("override", origin_ref, detail=source)
    # Keep the original spelling so deprecated aliases are diagnosed in
    # _apply_entry instead of being silently canonicalized.
    return RawEntry(key, value, origin, append=sign == "+=", path=nested)


def _parse_override_value(raw: str) -> Any:
    """Parse TOML literals and leave unquoted strings for the option converter."""
    text = raw.strip()
    try:
        return tomllib.loads(f"value = {text}")["value"]
    except tomllib.TOMLDecodeError:
        return text


def _apply_entry(
    schema: ConfigSchema,
    resolved: ResolvedConfig,
    entry: RawEntry,
) -> None:
    original_key = entry.key
    lookup_key = (
        schema._resolve_cli_name(original_key)
        if entry.origin.layer == "cli"
        else original_key
    )
    if entry.path:
        lookup_key = original_key.rsplit(".", len(entry.path))[0]
    option = schema._get(lookup_key)
    if option is None:
        # Legacy/unknown key; keep raw and warn after legacy hooks if untouched.
        resolved.unknown[original_key] = entry
        return

    origin = entry.origin

    canonical = option.key
    if lookup_key != canonical:
        warn_alias(resolved, option, entry, lookup_key)

    if option.deprecated:
        resolved.deprecated.append(f"{option.deprecated} ({origin})")

    # File settings are shared across commands. Explicit inputs are command-specific.
    if (
        "*" not in option.commands
        and resolved.command not in option.commands
        and entry.origin.layer in {"cli", "override"}
    ):
        commands = ", ".join(option.commands)
        msg = (
            f"Option {option.key!r} is only available for the command(s): "
            f"{commands}. Active command: {resolved.command}."
        )
        raise ConfigurationError(msg)

    existing = resolved.values.get(canonical)
    value = _entry_value(option, entry, existing, resolved)
    resolved.values[canonical] = ConfigEntry(
        key=canonical,
        value=value,
        origin=origin,
        shadowed=[*existing.shadowed, existing.origin] if existing else [],
    )


def _entry_value(
    option: Option[Any],
    entry: RawEntry,
    existing: ConfigEntry[Any] | None,
    resolved: ResolvedConfig,
) -> Any:
    """Convert, merge, then validate each source with the same error handling."""
    expected = option._value_type
    try:
        value = _prepare_value(option, entry, existing, resolved)
        if expected is Any:
            return value
        return msgspec.convert(value, type=expected, strict=True)
    except Exception as e:  # noqa: BLE001
        if option.secret:
            msg = (
                f"Invalid value for secret configuration option {option.key!r}: "
                f"{REDACTED}"
            )
        elif isinstance(e, click.ClickException):
            msg = e.format_message()
        elif (
            isinstance(e, msgspec.ValidationError)
            and isinstance(expected, type)
            and issubclass(expected, enum.Enum)
        ):
            choices = ", ".join(repr(item.value) for item in expected)
            msg = f"{e}. Choose one of {choices}."
        else:
            msg = str(e)
        raise ConfigurationError(msg) from None


def _prepare_value(
    option: Option[Any],
    entry: RawEntry,
    existing: ConfigEntry[Any] | None,
    resolved: ResolvedConfig,
) -> Any:
    layer = entry.origin.layer
    if entry.path:
        # A mapping converter sees the entire updated table exactly once.
        mapping = _update_mapping(option.key, entry, existing)
        return _convert_entry(option, _clone_config_value(mapping), entry, resolved)

    value = _clone_config_value(entry.value)
    if layer == "default" and value is None:
        return None
    if option.key == "paths" and layer != "default":
        value = _convert_paths(value, layer, entry.base_dir)
    else:
        if entry.base_dir is not None and layer == "file":
            value = _resolve_relative_path_value(option, value, entry.base_dir)
        value = _convert_entry(option, value, entry, resolved)

    if existing is None or not entry.append:
        return value
    current = existing.value
    if isinstance(current, list):
        return _append_unique(current, value)
    if isinstance(current, tuple):
        return (*current, *_as_tuple(value))
    if isinstance(current, dict) and isinstance(value, Mapping):
        return {**current, **value}
    msg = f"Option {option.key!r} does not support '+=' overrides."
    raise ConfigurationError(msg)


def _convert_entry(
    option: Option[Any], value: Any, entry: RawEntry, resolved: ResolvedConfig
) -> Any:
    """Collect pytask deprecations emitted while converting an option."""
    if option.converter is None:
        return option._convert_input(value, entry.origin.layer)
    caught: list[warnings.WarningMessage] = []
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", PytaskDeprecationWarning)
            return option._convert_input(value, entry.origin.layer)
    finally:
        for warning in caught:
            if issubclass(warning.category, PytaskDeprecationWarning):
                message = REDACTED if option.secret else str(warning.message)
                resolved.deprecated.append(
                    f"Configuration option {option.key!r}: {message} "
                    f"(from {entry.origin})"
                )
            else:
                # The original filters already decided to show this warning.
                message = str(warning.message)
                if option.secret:
                    message = _scrub_secret(message, value)
                message = resolved.redact_text(message)
                warnings.showwarning(
                    message,
                    warning.category,
                    warning.filename,
                    warning.lineno,
                    file=warning.file,
                    line=warning.line,
                )


def _append_unique(current: list[Any], value: Any) -> list[Any]:
    result = current.copy()
    for item in to_list(value):
        if item not in result:
            result.append(item)
    return result


def _update_mapping(
    key: str, entry: RawEntry, existing: ConfigEntry[Any] | None
) -> dict[str, Any]:
    """Copy only the path being updated, leaving the previous layer untouched."""
    original = existing.value if existing else {}
    nested_key = ".".join((key, *entry.path))
    if not isinstance(original, Mapping):
        msg = f"Cannot override nested key {nested_key!r}: {key!r} is not a mapping."
        raise ConfigurationError(msg)
    result = dict(original)
    target = result
    for index, part in enumerate(entry.path[:-1]):
        child = target.get(part, {})
        if not isinstance(child, Mapping):
            child_path = ".".join((key, *entry.path[: index + 1]))
            msg = (
                f"Cannot override nested key {nested_key!r}: "
                f"{child_path!r} is a scalar value, not a mapping."
            )
            raise ConfigurationError(msg)
        target[part] = dict(child)
        target = target[part]

    leaf = entry.path[-1]
    current = target.get(leaf)
    if entry.append and current is not None:
        if not isinstance(current, list):
            msg = f"Option {key!r} does not support '+=' overrides."
            raise ConfigurationError(msg)
        target[leaf] = _append_unique(current, entry.value)
    else:
        target[leaf] = entry.value
    return result


def _as_tuple(value: Any) -> tuple[Any, ...]:
    if isinstance(value, tuple):
        return value
    if isinstance(value, list):
        return tuple(value)
    return (value,)


def _convert_paths(value: Any, layer: str, base_dir: Path | None) -> list[Path]:
    if isinstance(value, (str, Path)):
        raw_values = [value]
    elif isinstance(value, (list, tuple)):
        raw_values = list(value)
    else:
        msg = f"paths must be Path or list, got {type(value)}"
        raise ConfigurationError(msg)
    if not raw_values:
        raw_values = [Path.cwd()]
    paths: list[Path] = []
    for item in raw_values:
        if not isinstance(item, (str, Path)):
            msg = f"paths must contain paths, got {type(item)}"
            raise ConfigurationError(msg)
        path = Path(item)
        if not path.is_absolute():
            base = base_dir if layer == "file" and base_dir is not None else Path.cwd()
            path = base / path
        paths.append(path)
    try:
        return parse_paths(paths)
    except FileNotFoundError as e:
        raise ConfigurationError(str(e)) from None


def _resolve_relative_path_value(
    option: Option[Any], value: Any, base_dir: Path
) -> Any:
    if option.resolve_path and isinstance(value, (str, Path)):
        p = Path(value)
        if not p.is_absolute():
            return base_dir / p
    return value


def _finalize_paths(
    resolved: ResolvedConfig,
    *,
    fallback_paths: list[Path] | None = None,
) -> None:
    paths_value = resolved.values.get("paths")
    if paths_value is None or not paths_value.value:
        # If no paths were explicitly set, fall back to the configured default.
        fallback = fallback_paths if fallback_paths is not None else [Path.cwd()]
        resolved.values["paths"] = ConfigEntry(
            key="paths",
            value=parse_paths(fallback),
            origin=Origin("default", "paths"),
            shadowed=paths_value.shadowed if paths_value else [],
        )
    _finalize_resolve_path_values(resolved)


def _finalize_resolve_path_values(resolved: ResolvedConfig) -> None:
    """Anchor relative path options at the configuration root."""
    for key, config_value in list(resolved.values.items()):
        option = resolved.schema._get(key)
        if option is None or not option.resolve_path:
            continue
        value = config_value.value
        if not isinstance(value, Path):
            continue
        path = value if value.is_absolute() else resolved.root / value
        resolved.values[key] = ConfigEntry(
            key=key,
            value=path.resolve(),
            origin=config_value.origin,
            shadowed=list(config_value.shadowed),
        )
