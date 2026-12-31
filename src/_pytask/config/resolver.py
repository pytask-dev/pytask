"""Configuration resolution with provenance for pytask."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from _pytask.config.compat import warn_alias
from _pytask.config.schema import REDACTED
from _pytask.config.schema import UNSET
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import ConfigValue
from _pytask.config.schema import OptionSpec
from _pytask.config.schema import Origin
from _pytask.config.schema import _jsonable
from _pytask.config.schema import is_unset
from _pytask.exceptions import ConfigurationError
from _pytask.shared import parse_paths
from _pytask.shared import to_list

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


def _is_mapping_option(spec: OptionSpec) -> bool:
    if isinstance(spec.default, Mapping):
        return True
    return spec.type_name.lower() in {"dict", "mapping", "table"}


def _mask_spec_error(spec: OptionSpec, error: ConfigurationError) -> ConfigurationError:
    if spec.secret:
        return ConfigurationError(
            f"Invalid value for secret configuration option {spec.key!r}: {REDACTED}"
        )
    return error


def _convert_spec(
    spec: OptionSpec,
    value: Any,
    *,
    layer: str,
    base_dir: Path | None,
) -> Any:
    try:
        return spec.convert(value, layer=layer, base_dir=base_dir)
    except ConfigurationError as e:
        raise _mask_spec_error(spec, e) from None


def _validate_spec(spec: OptionSpec, value: Any) -> Any:
    try:
        return spec.validate(value)
    except ConfigurationError as e:
        raise _mask_spec_error(spec, e) from None


class ResolvedConfig:
    """Resolved configuration with provenance."""

    def __init__(self, schema: ConfigSchema, invocation: ConfigInvocation) -> None:
        self.values: dict[str, ConfigValue[Any]] = {}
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
        for spec in schema._specs():
            if not spec.secret:
                continue
            config_value = self.values.get(spec.key)
            if config_value is not None:
                text = _scrub_secret(text, config_value.value)
        return text

    def entries(self, *, redact: bool = True) -> list[dict[str, Any]]:
        """Return serializable entries including provenance."""
        out = []
        schema = self.schema
        for key in sorted(self.values):
            cv = self.values[key]
            spec = schema._get(key)
            value: Any = (
                REDACTED
                if redact and spec is not None and spec.secret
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


def _error_source(entry: RawEntry, invocation: ConfigInvocation) -> str:
    """Identify the input without including raw CLI arguments or secret values."""
    if entry.origin.layer == "cli":
        return invocation.cli_sources.get(entry.key, entry.origin.ref)
    if entry.origin.layer == "programmatic":
        return "Python API"
    if entry.origin.layer == "override":
        return entry.origin.ref.removesuffix("=")
    path = invocation.file_path
    if path is None:
        return "configuration file"
    if path.is_relative_to(Path.cwd()):
        path = path.relative_to(Path.cwd())
    return f"{path} [{invocation.file_table or 'tool.pytask'}]"


def resolve_config(  # noqa: C901
    schema: ConfigSchema, invocation: ConfigInvocation
) -> ResolvedConfig:
    """Resolve the supplied layers in increasing precedence order."""
    file_values = invocation.file_values
    file_path = invocation.file_path
    file_table = invocation.file_table
    strict = invocation.strict
    resolved = ResolvedConfig(schema, invocation)

    errors: list[tuple[str, str]] = []
    # Defaults layer.
    for spec in schema._specs():
        try:
            value = spec.default
            value = _convert_spec(spec, value, layer="default", base_dir=None)
            value = _validate_spec(spec, value)
            resolved.values[spec.key] = ConfigValue(
                key=spec.key,
                value=value,
                origin=Origin("default", "default"),
            )
        except ConfigurationError as e:
            errors.append(
                (f"{spec.key} (default from {spec.plugin or 'pytask'})", str(e))
            )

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
            origin = Origin(
                "file",
                f"{file_path}#{file_table or 'tool.pytask'}.{key}"
                if file_path is not None
                else key,
            )
            file_entries.append(
                RawEntry(key=key, value=value, origin=origin, base_dir=base)
            )

    override_entries = []
    for index, token in enumerate(invocation.overrides, 1):
        try:
            override_entries.append(_parse_override(schema, token))
        except ConfigurationError as e:
            errors.append((f"--override #{index}", str(e)))
    cli_entries = _field_entries(invocation.cli_values, "cli", "cli")
    api_entries = _field_entries(invocation.api_values, "programmatic", "api")

    for entries in (file_entries, override_entries, cli_entries, api_entries):
        for entry in entries:
            try:
                _apply_entry(schema, resolved, entry)
            except ConfigurationError as e:
                source = _error_source(entry, invocation)
                errors.append((f"{entry.key} ({source})", str(e)))

    if errors:
        heading = (
            "Invalid configuration"
            if len(errors) == 1
            else f"{len(errors)} configuration errors"
        )
        msg = (
            heading
            + ":\n"
            + "\n".join(
                f"  {source}\n    {resolved.redact_text(error)}"
                for source, error in errors
            )
        )
        raise ConfigurationError(msg)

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


def _field_entries(values: dict[str, Any], layer: str, prefix: str) -> list[RawEntry]:
    return [
        RawEntry(key, value, Origin(layer, f"{prefix}:{key}"))
        for key, value in values.items()
        if not is_unset(value)
    ]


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
    spec, nested = schema._match_key(key)
    if spec is None:
        suggestion = schema._nearest(key)
        hint = f" Did you mean {suggestion!r}?" if suggestion else ""
        msg = f"Unknown configuration option {key!r}.{hint}"
        raise ConfigurationError(msg)
    if nested:
        if not _is_mapping_option(spec):
            msg = (
                f"Option {spec.key!r} is not mapping-valued and does not "
                f"support nested override {key!r}."
            )
            raise ConfigurationError(msg)
        if any(not part for part in nested):
            msg = f"Invalid nested override key {key!r}."
            raise ConfigurationError(msg)
    value = _parse_override_value(spec, raw_value)
    origin_ref = f"-O {key}{sign}"
    origin = Origin("override", origin_ref)
    # Keep the original spelling so deprecated aliases are diagnosed in
    # _apply_entry instead of being silently canonicalized.
    return RawEntry(key, value, origin, append=sign == "+=", path=nested)


def _parse_override_value(spec: OptionSpec, raw: str) -> Any:
    """Parse TOML literals, allowing unquoted strings except for boolean options."""
    text = raw.strip()
    try:
        return tomllib.loads(f"value = {text}")["value"]
    except tomllib.TOMLDecodeError:
        if spec.type_name not in {"bool", "boolean"}:
            return text
        value = REDACTED if spec.secret else repr(raw)
        msg = f"{spec.key}: expected a TOML boolean (true/false), got {value}."
        raise ConfigurationError(msg) from None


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
    spec = schema._get(lookup_key)
    if spec is None:
        # Legacy/unknown key; keep raw and warn after legacy hooks if untouched.
        resolved.unknown[original_key] = entry
        return

    origin = entry.origin

    canonical = spec.key
    if lookup_key != canonical:
        warn_alias(resolved, spec, entry)

    if spec.deprecated:
        resolved.deprecated.append(f"{spec.deprecated} ({origin})")

    # File settings are shared across commands. Explicit inputs are command-specific.
    if (
        "*" not in spec.commands
        and resolved.command not in spec.commands
        and entry.origin.layer in {"cli", "override"}
    ):
        commands = ", ".join(spec.commands)
        msg = (
            f"Option {spec.key!r} is only available for the command(s): "
            f"{commands}. Active command: {resolved.command}."
        )
        raise ConfigurationError(msg)

    existing = resolved.values.get(canonical)
    value = _entry_value(spec, entry, existing)
    resolved.values[canonical] = ConfigValue(
        key=canonical,
        value=value,
        origin=origin,
        shadowed=[*existing.shadowed, existing.origin] if existing else [],
    )


def _entry_value(
    spec: OptionSpec, entry: RawEntry, existing: ConfigValue[Any] | None
) -> Any:
    layer = entry.origin.layer
    if entry.path:
        # A converter for a mapping must see the whole updated table exactly once.
        mapping = _update_mapping(spec.key, entry, existing)
        value = _convert_spec(spec, mapping, layer=layer, base_dir=entry.base_dir)
        return _validate_spec(spec, value)

    value = entry.value
    if spec.key == "paths":
        value = _convert_paths(value, layer, entry.base_dir)
    else:
        if entry.base_dir is not None and layer == "file":
            value = _resolve_relative_path_value(spec, value, entry.base_dir)
        value = _convert_spec(spec, value, layer=layer, base_dir=entry.base_dir)

    if existing is not None and entry.append:
        current = existing.value
        if isinstance(current, list):
            value = _append_unique(current, value)
        elif isinstance(current, tuple):
            value = (*current, *_as_tuple(value))
        elif isinstance(current, dict) and isinstance(value, Mapping):
            value = {**current, **value}
        else:
            msg = f"Option {spec.key!r} does not support '+=' overrides."
            raise ConfigurationError(msg)
    return _validate_spec(spec, value)


def _append_unique(current: list[Any], value: Any) -> list[Any]:
    result = current.copy()
    for item in to_list(value):
        if item not in result:
            result.append(item)
    return result


def _update_mapping(
    key: str, entry: RawEntry, existing: ConfigValue[Any] | None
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


def _resolve_relative_path_value(spec: OptionSpec, value: Any, base_dir: Path) -> Any:
    if spec.path_base and isinstance(value, str):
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
        resolved.values["paths"] = ConfigValue(
            key="paths",
            value=parse_paths(fallback),
            origin=Origin("default", "paths"),
            shadowed=paths_value.shadowed if paths_value else [],
        )
    _finalize_path_base_values(resolved)


def _finalize_path_base_values(resolved: ResolvedConfig) -> None:
    """Anchor relative path options at the configuration root."""
    for key, config_value in list(resolved.values.items()):
        spec = resolved.schema._get(key)
        if spec is None or not spec.path_base:
            continue
        value = config_value.value
        if not isinstance(value, Path):
            continue
        path = value if value.is_absolute() else resolved.root / value
        resolved.values[key] = ConfigValue(
            key=key,
            value=path.resolve(),
            origin=config_value.origin,
            shadowed=list(config_value.shadowed),
        )
