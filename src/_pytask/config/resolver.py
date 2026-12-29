"""Configuration resolution with provenance for pytask."""

from __future__ import annotations

import copy
import enum
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from _pytask.config.schema import UNSET
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import ConfigValue
from _pytask.config.schema import OptionSpec
from _pytask.config.schema import Origin
from _pytask.config.schema import _jsonable
from _pytask.config.schema import parse_override_value
from _pytask.exceptions import ConfigurationError
from _pytask.shared import parse_paths
from _pytask.shared import to_list

if TYPE_CHECKING:
    from _pytask.warnings_utils import PytaskWarning  # noqa: F401


@dataclass
class RawEntry:
    """A raw value from a source layer."""

    key: str
    value: Any
    origin: Origin
    base_dir: Path | None = None


_OMIT_DEFAULTS = frozenset(
    {
        "experimental",
        "executor",
        "executors",
        "default_executor",
        "default_async_executor",
        "exclusive_groups",
        "lockfile_path",
        "hook_module",
    }
)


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
        if candidate != "<redacted>" and candidate in text:
            text = text.replace(candidate, "<redacted>")
    return text


def _redact_origin(origin: Origin, secret_value: Any) -> Origin:
    """Return an origin whose reference and detail cannot leak a secret."""
    ref = (
        origin.ref
        if "<redacted>" in origin.ref
        else _scrub_secret(origin.ref, secret_value)
    )
    if origin.detail is None or "<redacted>" in origin.detail:
        detail = origin.detail
    else:
        detail = _scrub_secret(origin.detail, secret_value)
    if ref == origin.ref and detail == origin.detail:
        return origin
    return Origin(origin.layer, ref, detail)


def _unwrap_entry_value(value: Any) -> Any:
    if isinstance(value, tuple) and len(value) == 2 and value[0] == "__append__":  # noqa: PLR2004
        return value[1]
    if isinstance(value, tuple) and len(value) == 4 and value[0] == "__nested__":  # noqa: PLR2004
        return value[2]
    return value


def _is_mapping_option(spec: OptionSpec) -> bool:
    value_type = spec.value_type
    if value_type is dict:
        return True
    if isinstance(value_type, type) and issubclass(value_type, Mapping):
        return True
    if isinstance(spec.default, Mapping):
        return True
    return spec.type_name.lower() in {"dict", "mapping", "table"}


def _convert_spec(
    spec: OptionSpec,
    value: Any,
    *,
    layer: str,
    base_dir: Path | None,
) -> Any:
    try:
        return spec.convert(value, layer=layer, base_dir=base_dir)
    except ConfigurationError:
        if spec.secret:
            msg = (
                f"Invalid value for secret configuration option {spec.key!r}: "
                "<redacted>"
            )
            raise ConfigurationError(msg) from None
        raise


class ResolvedConfig:
    """Resolved configuration with provenance."""

    def __init__(self) -> None:
        self.values: dict[str, ConfigValue] = {}
        self.unknown: dict[str, RawEntry] = {}
        self.warnings: list[str] = []
        self.deprecated: list[str] = []
        self.all_keys: list[str] = []
        self.file_table: str | None = None
        self.config_path: Path | None = None
        self.root: Path | None = None
        self.command: str = "build"
        self.schema: ConfigSchema | None = None
        self.strict: bool = False

    def value(self, key: str) -> Any:
        """Return the resolved value for a key."""
        if key in self.values:
            return self.values[key].value
        return None

    def origin(self, key: str) -> Origin | None:
        """Return the origin for a key."""
        if key in self.values:
            return self.values[key].origin
        return None

    def to_flat_dict(self) -> dict[str, Any]:
        """Derive a legacy flat compatibility mapping from canonical values."""
        result: dict[str, Any] = {
            "root": self.root,
            "config": self.config_path,
            "command": self.command,
        }
        schema = self.schema
        for key, config_value in self.values.items():
            if key in _OMIT_DEFAULTS and config_value.origin.layer == "default":
                continue
            result[key] = config_value.value
            if schema is not None:
                spec = schema.get(key)
                if spec is not None:
                    for alias in spec.aliases:
                        result[alias] = config_value.value
        for key, entry in self.unknown.items():
            result[key] = entry.value
        return result

    def to_public_dict(self) -> dict[str, Any]:
        """Return dotted keys mapped to resolved values."""
        result = {}
        for key, config_value in self.values.items():
            result[key] = config_value.value
        for key, entry in self.unknown.items():
            result[key] = entry.value
        return result

    def entries(self, *, redact: bool = True) -> list[dict[str, Any]]:
        """Return serializable entries including provenance."""
        out = []
        schema = self.schema
        for key in sorted(self.values):
            cv = self.values[key]
            spec = schema.get(key) if schema is not None else None
            if redact and spec is not None and spec.secret:
                value: Any = "<redacted>"
                origin = str(_redact_origin(cv.origin, cv.value))
                shadowed = [str(_redact_origin(o, cv.value)) for o in cv.shadowed]
            else:
                value = _jsonable(cv.value)
                origin = str(cv.origin)
                shadowed = [str(o) for o in cv.shadowed]
            out.append(
                {
                    "key": key,
                    "value": value,
                    "origin": origin,
                    "shadowed": shadowed,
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
    canonical_keys = schema.keys()
    for key, value in values.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if schema.get(full_key) is not None:
            result[full_key] = value
            continue
        if isinstance(value, Mapping) and any(
            existing.startswith(full_key + ".") for existing in canonical_keys
        ):
            result.update(_expand_nested_values(schema, value, full_key))
            continue
        result[full_key] = value
    return result


def resolve_config(  # noqa: C901, PLR0912, PLR0913
    schema: ConfigSchema,
    *,
    command: str,
    file_values: dict[str, Any] | None,
    file_path: Path | None,
    file_table: str | None,
    cli_values: dict[str, Any] | None,
    api_values: dict[str, Any] | None,
    overrides: list[str] | None,
    command_paths: list[Path] | None,
    strict: bool,
    root: Path | None = None,
    fallback_paths: list[Path] | None = None,
    default_paths: list[Path] | None = None,
) -> ResolvedConfig:
    """Resolve all layers into a typed configuration with provenance."""
    resolved = ResolvedConfig()
    resolved.command = command
    resolved.schema = schema
    resolved.strict = strict
    resolved.config_path = file_path
    resolved.file_table = file_table

    # Defaults layer.
    for spec in schema.specs():
        try:
            value = spec.default
            if isinstance(value, (dict, list)):
                value = copy.deepcopy(value)
            if spec.key != "paths" and value is not None:
                value = _convert_spec(spec, value, layer="default", base_dir=None)
            resolved.values[spec.key] = ConfigValue(
                key=spec.key,
                value=value,
                origin=Origin("default", "default"),
            )
        except ConfigurationError as e:
            if spec.secret:
                msg = (
                    f"Invalid default for secret configuration option "
                    f"{spec.key!r}: <redacted>"
                )
                raise ConfigurationError(msg) from None
            msg = f"Invalid default for {spec.key}: {e}"
            raise ConfigurationError(msg) from e
        except Exception as e:  # pragma: no cover
            if spec.secret:
                msg = (
                    f"Invalid default for secret configuration option "
                    f"{spec.key!r}: <redacted>"
                )
                raise ConfigurationError(msg) from None
            msg = f"Invalid default for {spec.key}: {e}"
            raise ConfigurationError(msg) from e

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

    override_entries = _parse_overrides(schema, overrides or [])
    cli_entries = _field_entries(schema, cli_values or {}, "cli", "cli")
    api_entries = _field_entries(schema, api_values or {}, "programmatic", "api")

    for entries in (file_entries, override_entries, cli_entries, api_entries):
        for entry in entries:
            _apply_entry(schema, resolved, entry)

    # Resolve paths specially: determine root/config first.
    resolved.root = root or _resolve_root(
        resolved,
        command_paths=command_paths,
        file_path=file_path,
        default_paths=default_paths,
    )
    _finalize_paths(resolved, schema, fallback_paths=fallback_paths)

    resolved.warnings = [
        _redact_message(message, schema, resolved)
        for message in _dedupe(resolved.warnings)
    ]
    resolved.deprecated = [
        _redact_message(message, schema, resolved)
        for message in _dedupe(resolved.deprecated)
    ]

    if strict and (resolved.warnings or resolved.deprecated):
        msg = (
            "Configuration contains warnings while strict mode is enabled:\n"
            + "\n".join([*resolved.warnings, *resolved.deprecated])
        )
        raise ConfigurationError(msg)
    return resolved


def _redact_message(
    message: str, schema: ConfigSchema, resolved: ResolvedConfig
) -> str:
    for spec in schema.specs():
        if not spec.secret:
            continue
        config_value = resolved.values.get(spec.key)
        if config_value is not None:
            message = _scrub_secret(message, config_value.value)
    return message


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _field_entries(
    schema: ConfigSchema, values: dict[str, Any], layer: str, ref_prefix: str
) -> list[RawEntry]:
    entries: list[RawEntry] = []
    for key, value in values.items():
        if value is UNSET or (isinstance(value, enum.Enum) and value.name == "UNSET"):
            continue
        canonical, _is_alias, _ = schema.resolve_alias(key)
        spec = schema.get(canonical)
        if spec is not None:
            # Ignore values for options that belong to another command when
            # sourced from Click entries.
            entries.append(
                RawEntry(
                    key=key,
                    value=value,
                    origin=Origin(layer, f"{ref_prefix}:{key}"),
                )
            )
        else:
            entries.append(
                RawEntry(
                    key=key,
                    value=value,
                    origin=Origin(layer, f"{ref_prefix}:{key}"),
                )
            )
    return entries


def _match_nested_prefix(schema: ConfigSchema, key: str) -> str | None:
    """Return the longest registered key or alias prefix of a dotted key."""
    candidates = [existing for existing in schema if key.startswith(existing + ".")]
    candidates.extend(
        alias for alias in schema.aliases() if key.startswith(alias + ".")
    )
    if not candidates:
        return None
    return max(candidates, key=len)


def _parse_overrides(  # noqa: C901, PLR0912, PLR0915
    schema: ConfigSchema, overrides: list[str]
) -> list[RawEntry]:
    entries: list[RawEntry] = []
    for token in overrides:
        if "=" not in token:
            msg = f"Invalid override {token!r}. Expected KEY=VALUE."
            raise ConfigurationError(msg)
        key_part, raw_value = token.split("=", 1)
        sign = "="
        if key_part.endswith("+"):
            key_part = key_part[:-1]
            sign = "+="
        key = key_part.strip()
        if not key:
            msg = f"Invalid override {token!r}. Missing key."
            raise ConfigurationError(msg)
        canonical, _is_alias, _deprecation = schema.resolve_alias(key)
        spec = schema.get(canonical)
        nested: tuple[str, ...] | None = None
        if spec is None:
            # Support dotted paths into mapping-valued options such as
            # experimental.execution-engine or markers.slow.
            prefix = _match_nested_prefix(schema, key)
            if prefix is not None:
                spec = schema.get(prefix)
                assert spec is not None
                nested = tuple(key[len(prefix) + 1 :].split("."))
        if spec is None:
            suggestion = schema.nearest(key)
            hint = f" Did you mean {suggestion!r}?" if suggestion else ""
            msg = f"Unknown configuration option {key!r}.{hint}"
            raise ConfigurationError(msg)
        if nested is not None:
            if not _is_mapping_option(spec):
                msg = (
                    f"Option {spec.key!r} is not mapping-valued and does not "
                    f"support nested override {key!r}."
                )
                raise ConfigurationError(msg)
            if any(not part for part in nested):
                msg = f"Invalid nested override key {key!r}."
                raise ConfigurationError(msg)
            try:
                value = tomllib.loads(f"value = {raw_value.strip()}")["value"]
            except tomllib.TOMLDecodeError:
                # Allow bare strings for nested values.
                value = raw_value.strip()
            wrapped: Any = ("__nested__", nested, value, sign)
        else:
            try:
                value = parse_override_value(spec, raw_value)
            except ConfigurationError:
                if spec.secret:
                    msg = (
                        f"Invalid value for secret configuration option "
                        f"{spec.key!r}: <redacted>"
                    )
                    raise ConfigurationError(msg) from None
                raise
            wrapped = value if sign == "=" else ("__append__", value)
        origin_ref = f"-O {key}{sign}<redacted>" if spec.secret else f"-O {token}"
        origin = Origin("override", origin_ref)
        # Keep the original spelling so deprecated aliases are diagnosed in
        # _apply_entry instead of being silently canonicalized.
        entries.append(RawEntry(key=key, value=wrapped, origin=origin))
    return entries


def _apply_entry(  # noqa: C901, PLR0912, PLR0915
    schema: ConfigSchema,
    resolved: ResolvedConfig,
    entry: RawEntry,
) -> None:
    original_key = entry.key
    lookup_key = (
        schema.resolve_cli_name(original_key)
        if entry.origin.layer == "cli"
        else original_key
    )
    canonical, is_alias, deprecation = schema.resolve_alias(lookup_key)
    spec = schema.get(canonical)
    if spec is None and entry.origin.layer == "override":
        # Dotted overrides preserve their original spelling (which may use a
        # mapping option's alias), so resolve the registered prefix separately.
        prefix = _match_nested_prefix(schema, original_key)
        if prefix is not None:
            canonical, is_alias, deprecation = schema.resolve_alias(prefix)
            spec = schema.get(canonical)
    if spec is None:
        # Legacy/unknown key; keep raw and warn after legacy hooks if untouched.
        resolved.unknown[original_key] = entry
        return

    origin = entry.origin
    if spec.secret:
        origin = _redact_origin(entry.origin, _unwrap_entry_value(entry.value))

    cli_spelling = entry.origin.layer == "cli" and (
        spec.cli_option == original_key
        or original_key in spec.cli_names
        or lookup_key == spec.cli_option
        or lookup_key in spec.cli_names
    )
    if is_alias and spec.alias_deprecation and not cli_spelling:
        message = deprecation or (
            f"Configuration option {original_key!r} is deprecated and will be "
            f"removed in pytask 0.9; use {canonical!r}."
        )
        resolved.deprecated.append(f"{message} (from {origin})")

    if spec.deprecated:
        resolved.deprecated.append(f"{spec.deprecated} ({origin})")

    # Values for options not relevant to the active command are still validated
    # but only kept in the resolved map for config show/validate; they are not
    # copied into the active command's runtime config.
    if (
        spec.commands is not None
        and "*" not in spec.commands
        and resolved.command not in spec.commands
        and entry.origin.layer in {"cli", "override"}
    ):
        commands = ", ".join(spec.commands)
        msg = (
            f"Option {spec.key!r} is only available for the command(s): "
            f"{commands}. Active command: {resolved.command}."
        )
        raise ConfigurationError(msg)

    value = entry.value
    merge = spec.merge
    nested_info: tuple[tuple[str, ...], Any, str] | None = None
    if isinstance(value, tuple) and len(value) == 2 and value[0] == "__append__":  # noqa: PLR2004
        merge = "append"
        value = value[1]
    elif isinstance(value, tuple) and len(value) == 4 and value[0] == "__nested__":  # noqa: PLR2004
        nested_info = (value[1], value[2], value[3])
        value = value[2]

    base_dir = entry.base_dir
    if nested_info is not None:
        if not _is_mapping_option(spec):
            msg = (
                f"Option {spec.key!r} is not mapping-valued and does not "
                "support nested overrides."
            )
            raise ConfigurationError(msg)
        parts, nested_value, sign = nested_info
        nested_key = ".".join((canonical, *parts))
        existing_parent = resolved.values.get(canonical)
        if existing_parent is not None:
            if not isinstance(existing_parent.value, Mapping):
                msg = (
                    f"Cannot override nested key {nested_key!r}: "
                    f"{spec.key!r} is not a mapping."
                )
                raise ConfigurationError(msg)
            current = dict(existing_parent.value)
        else:
            current = {}
        target = current
        for index, part in enumerate(parts[:-1]):
            child_path = ".".join((canonical, *parts[: index + 1]))
            if part in target:
                child = target[part]
                if not isinstance(child, Mapping):
                    msg = (
                        f"Cannot override nested key {nested_key!r}: "
                        f"{child_path!r} is a scalar value, not a mapping."
                    )
                    raise ConfigurationError(msg)
                target[part] = dict(child)
            else:
                target[part] = {}
            target = target[part]
        leaf = parts[-1]
        if sign == "+=":
            existing_leaf = target.get(leaf)
            if isinstance(existing_leaf, list):
                value_append = list(existing_leaf)
                for item in to_list(nested_value):
                    if item not in value_append:
                        value_append.append(item)
                target[leaf] = value_append
            elif existing_leaf is not None:
                msg = f"Option {spec.key!r} does not support '+=' overrides."
                raise ConfigurationError(msg)
            else:
                target[leaf] = nested_value
        else:
            target[leaf] = nested_value
        value = current
    elif spec.key == "paths":
        value = _convert_paths(value, entry.origin.layer, base_dir)
    else:
        if base_dir is not None and entry.origin.layer == "file":
            value = _resolve_relative_path_value(spec, value, base_dir)
        value = _convert_spec(spec, value, layer=entry.origin.layer, base_dir=base_dir)

    existing = resolved.values.get(canonical)
    if existing is not None:
        if merge == "append":
            current = existing.value
            if isinstance(current, list):
                new_list = list(current)
                for item in to_list(value):
                    if item not in new_list:
                        new_list.append(item)
                value = new_list
            elif isinstance(current, tuple):
                value = (*current, *_as_tuple(value))
            elif isinstance(current, dict) and isinstance(value, Mapping):
                value = {**current, **value}
            else:
                msg = f"Option {spec.key!r} does not support '+=' overrides."
                raise ConfigurationError(msg)
        elif (
            merge == "merge"
            and isinstance(existing.value, dict)
            and isinstance(value, Mapping)
        ):
            value = {**existing.value, **value}
        if spec.secret:
            existing_origin = _redact_origin(existing.origin, existing.value)
            prior_shadowed = [
                _redact_origin(origin_item, existing.value)
                for origin_item in existing.shadowed
            ]
            shadowed = [*prior_shadowed, existing_origin]
        else:
            shadowed = [*existing.shadowed, existing.origin]
    elif merge == "append":
        # Merge default list when explicitly appending? For '-O key+=v' we
        # append to the currently resolved/default value handled above.
        shadowed = []
    else:
        shadowed = []

    if nested_info is not None:
        value = _convert_spec(spec, value, layer=entry.origin.layer, base_dir=base_dir)

    if spec.secret:
        origin = _redact_origin(origin, value)

    resolved.values[canonical] = ConfigValue(
        key=canonical,
        value=value,
        origin=origin,
        shadowed=shadowed,
    )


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


def _resolve_root(
    resolved: ResolvedConfig,  # noqa: ARG001
    *,
    command_paths: list[Path] | None,
    file_path: Path | None,
    default_paths: list[Path] | None,
) -> Path:
    if file_path is not None:
        return file_path.parent
    if command_paths:
        try:
            common = Path(os.path.commonpath([str(p) for p in command_paths]))
        except ValueError:
            common = Path.cwd()
        if common.is_file():
            common = common.parent
        return common
    if default_paths:
        try:
            return Path(os.path.commonpath([str(p) for p in default_paths]))
        except ValueError:
            return Path.cwd()
    return Path.cwd()


def _finalize_paths(
    resolved: ResolvedConfig,
    schema: ConfigSchema,  # noqa: ARG001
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
