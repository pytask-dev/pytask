"""Compatibility with pre-schema TOML, Click options and configuration hooks."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import click

from _pytask.config.converters import parse_bool
from _pytask.config.converters import resolve_path
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import ConversionContext
from _pytask.config.schema import Option
from _pytask.config.schema import _clone_config_value
from _pytask.config.schema import is_unset
from _pytask.exceptions import ConfigurationError
from _pytask.shared import to_list

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Collection

    from _pytask.config.resolver import RawEntry
    from _pytask.config.resolver import ResolvedConfig
    from _pytask.config.runtime import Config
    from _pytask.config.runtime import ConfigInvocation


def read_config_file(
    path: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read pytask configuration from a TOML file.

    Returns a tuple of (config values, metadata). Supports both the new
    ``[tool.pytask]`` table and the legacy ``[tool.pytask.ini_options]`` table.
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        msg = f"Could not parse configuration file {path}: {e}"
        raise ConfigurationError(msg) from None
    except OSError as e:
        msg = f"Could not read configuration file {path}: {e}"
        raise ConfigurationError(msg) from None

    tool = data.get("tool", {})
    pytask_table = tool.get("pytask") if isinstance(tool, dict) else None
    if pytask_table is None:
        return {}, {"table": None, "legacy": False}
    if not isinstance(pytask_table, dict):
        msg = f"{path}: [tool.pytask] is not a table."
        raise ConfigurationError(msg)
    if "ini_options" not in pytask_table:
        return pytask_table, {"table": "tool.pytask", "legacy": False}
    if len(pytask_table) > 1:
        msg = (
            f"{path} defines both [tool.pytask] and [tool.pytask.ini_options]. "
            "Keep one table or run 'pytask config migrate'."
        )
        raise ConfigurationError(msg)

    legacy = pytask_table["ini_options"]
    if not isinstance(legacy, dict):
        msg = f"{path}: [tool.pytask.ini_options] is not a table."
        raise ConfigurationError(msg)
    return legacy, {"table": "tool.pytask.ini_options", "legacy": True}


@dataclass(frozen=True, kw_only=True)
class _LegacyOption(Option[Any]):
    legacy_converter: Callable[[Any, ConversionContext], Any]
    label: str

    @property
    def _type_name(self) -> str:
        return self.label

    def _convert_input(self, value: Any, context: ConversionContext, /) -> Any:
        return self.legacy_converter(value, context)


def bind_legacy_parameter(
    schema: ConfigSchema, param: click.Parameter, command: str
) -> None:
    """Import an external Click parameter, or extend an existing binding."""
    name = param.name
    if not name or name in {
        "config",
        "help",
        "version",
        "override",
        "strict_config",
        "no_config",
    }:
        return
    if getattr(param, "hidden", False) or not param.expose_value:
        return
    option = schema._get(schema._resolve_cli_name(name))
    if option is None:
        multiple = bool(getattr(param, "multiple", False))
        default = _normalize_click_default(param.default, multiple=multiple)
        option = _LegacyOption(
            name,
            _value_type=Any,
            legacy_converter=_click_converter(param, multiple=multiple),
            label=_describe_click_type(param),
            default=_clone_config_value(default),
            help=getattr(param, "help", "") or "",
            commands=(command,),
        )
    schema._bind_click(option, name, command)


def _normalize_click_default(value: Any, *, multiple: bool) -> Any:
    if is_unset(value):
        return () if multiple else None
    if multiple and value is None:
        return ()
    return value


def _describe_click_type(param: click.Parameter) -> str:
    if bool(getattr(param, "is_flag", False)):
        return "bool"
    param_type = getattr(param, "type", None)
    return getattr(param_type, "name", type(param_type).__name__)


def _click_converter(  # noqa: C901
    param: click.Parameter, *, multiple: bool
) -> Callable[[Any, ConversionContext], Any]:
    param_type = getattr(param, "type", None)
    is_bool_flag = bool(getattr(param, "is_flag", False))

    def convert(value: Any, context: ConversionContext) -> Any:
        layer = context.origin.layer
        if (
            isinstance(param_type, click.Path)
            and isinstance(value, (str, Path))
            and (layer == "file" or isinstance(value, Path))
        ):
            value = resolve_path(value, context)
        # A legacy plugin may accept more than Click infers from its CLI default.
        # For example, pytask-parallel accepts both integers and "auto".
        if layer in {"file", "programmatic"}:
            return value
        if multiple:
            return [convert_one(v, layer) for v in to_list(value)]
        result = convert_one(value, layer)
        return resolve_path(result, context) if isinstance(result, Path) else result

    def convert_one(value: Any, layer: str) -> Any:
        if layer == "cli" and not isinstance(value, str):
            return value
        if is_bool_flag and isinstance(value, str):
            return parse_bool(value)
        if getattr(param, "name", None) == "paths":
            return value
        if param_type is None:
            return value
        try:
            return param_type.convert(value, param, None)
        except click.BadParameter as e:
            enum_type = getattr(param_type, "enum_type", None)
            if enum_type is not None:
                values = [member.value for member in enum_type]
                msg = (
                    f"Value {value!r} is not a valid {enum_type!r}. "
                    f"Valid values are {values}."
                )
                raise ValueError(msg) from None
            raise ValueError(e.format_message()) from None
        except Exception as e:  # noqa: BLE001
            msg = str(e) or f"Invalid value {value!r}."
            raise ValueError(msg) from None

    return convert


def _same_config_value(left: Any, right: Any) -> bool:
    if is_unset(left) and is_unset(right):
        return True
    try:
        return bool(left == right)
    except Exception:  # noqa: BLE001
        return left is right


def overlay_raw_config(
    config: Config,
    schema: ConfigSchema,
    raw_config: dict[str, Any],
    invocation: ConfigInvocation,
) -> None:
    """Preserve modifications made to raw_config by legacy plugin wrappers."""
    from _pytask.config.resolver import _expand_nested_values  # noqa: PLC0415

    file_keys = set(invocation.file_values or {})
    if invocation.file_values:
        file_keys.update(_expand_nested_values(schema, invocation.file_values))
    for key, value in raw_config.items():
        if key in {"config", "command"} or is_unset(value):
            continue
        if (
            key in invocation.cli_values
            or key in invocation.api_values
            or key in file_keys
        ):
            continue
        if key in invocation.click_defaults and _same_config_value(
            value, invocation.click_defaults[key]
        ):
            continue
        origin = config.get_origin(key)
        if origin is not None and origin.layer == "override":
            continue
        option = schema._get(key)
        if option is None or _same_config_value(value, option.default):
            continue
        if key in config and _same_config_value(config.get(key), value):
            continue
        config[key] = value


def unknown_messages(
    resolved: ResolvedConfig, consumed: Collection[str] = ()
) -> list[str]:
    """Diagnose unregistered keys, excluding exact reads by legacy hooks."""
    messages: list[str] = []
    schema = resolved.schema
    for key, entry in resolved.unknown.items():
        if key in consumed:
            continue
        suggestion = schema._nearest(key)
        hint = f" Did you mean {suggestion!r}?" if suggestion else ""
        messages.append(
            f"Unknown configuration option {key!r} in {entry.origin}.{hint}"
        )
    return messages


def warn_alias(
    resolved: ResolvedConfig, option: Option[Any], entry: RawEntry, key: str
) -> None:
    """Warn for old input names while keeping declared CLI spellings valid."""
    if key not in option.deprecated_aliases:
        return
    message = f"Configuration option {key!r} is deprecated; use {option.key!r}."
    resolved.deprecated.append(f"{message} (from {entry.origin})")
