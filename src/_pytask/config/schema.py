"""Typed configuration schema and resolution for pytask."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from difflib import get_close_matches
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import Generic
from typing import TypeVar

import click

from _pytask.config.converters import enum_converter
from _pytask.config.converters import parse_bool
from _pytask.config.converters import parse_float
from _pytask.config.converters import parse_int
from _pytask.config.converters import parse_list
from _pytask.config.converters import parse_mapping
from _pytask.config.converters import parse_optional_path
from _pytask.config.converters import parse_optional_str
from _pytask.config.converters import parse_path
from _pytask.config.converters import parse_str
from _pytask.exceptions import ConfigurationError

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "ConfigSchema",
    "ConfigValue",
    "Option",
    "OptionSpec",
    "Origin",
    "is_unset",
]

UNSET: Any = object()
REDACTED = "<redacted>"
T = TypeVar("T")


def is_unset(value: Any) -> bool:
    """Return whether a value is Click's or pytask's unset sentinel."""
    if value is UNSET or value is None:
        return value is UNSET
    return (
        isinstance(value, enum.Enum)
        and getattr(value, "name", None) == "UNSET"
        and value.__class__.__name__ == "Sentinel"
        and value.__class__.__module__ == "click._utils"
    )


@dataclass(frozen=True)
class Origin:
    """Where a configuration value came from."""

    layer: str
    ref: str
    detail: str | None = None

    def __str__(self) -> str:
        return f"{self.layer}:{self.ref}"


@dataclass
class ConfigValue(Generic[T]):
    """A resolved value and its provenance."""

    key: str
    value: T
    origin: Origin
    shadowed: list[Origin] = field(default_factory=list)

    def as_dict(self, *, redact: bool = False) -> dict[str, Any]:
        value = REDACTED if redact else self.value
        return {"value": value, "origin": str(self.origin)}


@dataclass(frozen=True, kw_only=True)
class Option(Generic[T]):
    """Declare one typed setting using its canonical name."""

    key: str = field(kw_only=False)
    default: T
    converter: Callable[[Any], T] | None = None
    help: str = ""
    aliases: tuple[str, ...] = ()
    commands: tuple[str, ...] = ("*",)
    cli: click.Option | None = None
    secret: bool = False
    path_base: bool = False
    merge: str = "replace"
    deprecated: str | None = None
    alias_deprecation: bool = True

    def __str__(self) -> str:
        return self.key


def _clone_config_value(value: Any) -> Any:
    """Clone nested configuration containers while preserving leaf objects."""
    if type(value) is dict:
        return {key: _clone_config_value(item) for key, item in value.items()}
    if type(value) is list:
        return [_clone_config_value(item) for item in value]
    if type(value) is tuple:
        items = tuple(_clone_config_value(item) for item in value)
        return (
            items
            if any(a is not b for a, b in zip(items, value, strict=False))
            else value
        )
    if type(value) is set:
        return {_clone_config_value(item) for item in value}
    return value


@dataclass(frozen=True)
class OptionSpec:
    """Description of a single configuration option."""

    key: str
    _default: Any
    converter: Callable[[Any], Any] | None = None
    _legacy_converter: Callable[[Any, str], Any] | None = None
    help: str = ""
    type_name: str = "value"
    commands: tuple[str, ...] = ("*",)
    cli_option: str | None = None
    cli: click.Option | None = None
    aliases: tuple[str, ...] = ()
    merge: str = "replace"
    secret: bool = False
    plugin: str | None = None
    path_base: bool = False
    source: str = "core"
    deprecated: str | None = None
    alias_deprecation: bool = True

    @property
    def default(self) -> Any:
        """Return a fresh container while retaining opaque Python objects."""
        return _clone_config_value(self._default)

    def convert(
        self,
        value: Any,
        *,
        layer: str = "value",
        base_dir: Path | None = None,  # noqa: ARG002
    ) -> Any:
        try:
            if self._legacy_converter is not None:
                result = self._legacy_converter(value, layer)
            elif self.converter is not None:
                result = self.converter(value)
            else:
                result = value
        except ConfigurationError:
            raise
        except click.ClickException as e:
            msg = f"{e.format_message()} (configuration key: {self.key})"
            raise ConfigurationError(msg) from None
        except Exception as e:  # noqa: BLE001
            msg = f"{e} (configuration key: {self.key})"
            raise ConfigurationError(msg) from None
        return result


_CONVERTER_TYPE_NAMES: dict[Callable[[Any], Any], str] = {
    enum_converter: "enum",
    parse_bool: "bool",
    parse_float: "float",
    parse_int: "int",
    parse_list: "list",
    parse_mapping: "dict",
    parse_optional_path: "Path",
    parse_optional_str: "str",
    parse_path: "Path",
    parse_str: "str",
}

_BUILTIN_CONVERTERS: tuple[tuple[Any, Callable[[Any], Any], str], ...] = (
    (bool, parse_bool, "bool"),
    (int, parse_int, "int"),
    (float, parse_float, "float"),
    (str, parse_str, "str"),
    (list, parse_list, "list"),
    (dict, parse_mapping, "dict"),
    (Path, parse_path, "Path"),
)


def _wrap_click_converter(converter: click.ParamType) -> Callable[[Any], Any]:
    """Wrap a callable Click type so None is not silently accepted."""

    def convert(value: Any) -> Any:
        if value is None:
            msg = f"Expected {converter.name}, got None."
            raise ValueError(msg)
        return converter(value)

    return convert


def _describe_option_type(option: Option[Any], converter: Callable[[Any], Any]) -> str:
    if isinstance(option.converter, click.ParamType):
        return getattr(option.converter, "name", type(option.converter).__name__)
    if converter in _CONVERTER_TYPE_NAMES:
        return _CONVERTER_TYPE_NAMES[converter]
    if option.default is not None:
        return type(option.default).__name__
    name = getattr(option.converter, "__name__", None)
    if name is not None:
        return str(name)
    return type(converter).__name__


def _prepare_converter(
    option: Option[Any],
) -> tuple[Callable[[Any], Any], str]:
    converter = option.converter
    if converter is None:
        default_type = type(option.default)
        inferred = {
            bool: (parse_bool, "bool"),
            int: (parse_int, "int"),
            float: (parse_float, "float"),
            str: (parse_str, "str"),
        }.get(default_type)
        if inferred is not None:
            return inferred
        msg = f"Specify a converter for {option.key}."
        raise ValueError(msg)
    if isinstance(converter, click.ParamType):
        type_name = getattr(converter, "name", type(converter).__name__)
        return _wrap_click_converter(converter), type_name
    for original, prepared, type_name in _BUILTIN_CONVERTERS:
        if converter is original:
            return prepared, type_name
    return converter, _describe_option_type(option, converter)


def _validate_cli_option(option: Option[Any]) -> str | None:
    """Validate a Click CLI declaration and return its parameter name."""
    cli = option.cli
    if cli is None:
        return None
    if not isinstance(cli, click.Option):
        msg = f"Option {option.key!r} expects cli to be a click.Option."
        raise TypeError(msg)
    if not cli.expose_value:
        msg = (
            f"Option {option.key!r} cannot use expose_value=False; use "
            "pytask_extend_command_line_interface for a CLI-only option."
        )
        raise ValueError(msg)
    if cli.required:
        msg = (
            f"Option {option.key!r} cannot use required=True; configuration "
            "values must be able to satisfy the option without CLI input."
        )
        raise ValueError(msg)
    if cli.name is None:
        msg = f"Option {option.key!r} has a CLI option without a parameter name."
        raise ValueError(msg)
    return cli.name


class ConfigSchema:
    """Registry of all configuration options known to pytask and its plugins.

    Plugins receive this object in ``pytask_config_schema`` and call :meth:`register`.
    Other methods are internal implementation details.
    """

    def __init__(self) -> None:
        self._specs_by_key: dict[str, OptionSpec] = {}
        self._aliases: dict[str, str] = {}
        self._cli_keys: dict[str, str] = {}
        self._frozen = False

    def register(self, *options: Option[Any]) -> None:
        """Compile declarations into the registry using canonical strings."""
        self._ensure_mutable()
        for option in options:
            self._register(option)

    def _freeze(self) -> None:
        """Freeze the schema after all option registration has finished."""
        self._frozen = True

    def _ensure_mutable(self) -> None:
        if self._frozen:
            msg = "Configuration schema is frozen and cannot be modified."
            raise RuntimeError(msg)

    def _register(self, option: Option[Any]) -> None:
        key = option.key
        if key in self._specs_by_key or key in self._aliases:
            if key in self._specs_by_key:
                existing = self._specs_by_key[key]
                owner = existing.plugin or "core"
                detail = f"by {owner!r}"
            else:
                detail = f"as alias of {self._aliases[key]!r}"
            msg = f"Configuration option {key!r} is already registered {detail}."
            raise ValueError(msg)

        converter, type_name = _prepare_converter(option)
        for alias in option.aliases:
            if alias in self._specs_by_key or alias in self._aliases:
                msg = (
                    f"Configuration alias {alias!r} for {key!r} is already registered."
                )
                raise ValueError(msg)

        namespace, _, rest = key.partition(".")
        plugin = (
            rest.partition(".")[0] if namespace == "plugins" and "." in rest else None
        )
        cli_name = _validate_cli_option(option)
        if cli_name is not None and cli_name in self._cli_keys:
            msg = (
                f"CLI option {cli_name!r} is already claimed by "
                f"{self._cli_keys[cli_name]!r}."
            )
            raise ValueError(msg)

        spec = OptionSpec(
            key=key,
            _default=_clone_config_value(option.default),
            converter=converter,
            help=option.help,
            type_name=type_name,
            commands=option.commands,
            cli_option=cli_name,
            cli=option.cli,
            aliases=option.aliases,
            merge=option.merge,
            secret=option.secret,
            plugin=plugin,
            path_base=option.path_base,
            source="plugin" if plugin else "core",
            deprecated=option.deprecated,
            alias_deprecation=option.alias_deprecation,
        )
        self._specs_by_key[key] = spec
        if cli_name is not None:
            self._cli_keys[cli_name] = key
        for alias in option.aliases:
            self._aliases[alias] = key

    def _bind_click(self, spec: OptionSpec, name: str, command: str) -> None:
        """Bind an existing CLI parameter to its canonical option."""
        self._ensure_mutable()
        commands = spec.commands
        if "*" not in commands and command not in commands:
            commands = (*commands, command)
        self._specs_by_key[spec.key] = replace(
            spec, commands=commands, cli_option=spec.cli_option or name
        )
        self._cli_keys[name] = spec.key

    def _get(self, key: str) -> OptionSpec | None:
        """Get an option spec by canonical key or alias."""
        return self._specs_by_key.get(self._canonical_key(key))

    def _canonical_key(self, key: str) -> str:
        """Resolve a declared alias, leaving unknown keys unchanged."""
        return self._aliases.get(key, key)

    def _match_key(self, key: str) -> tuple[OptionSpec | None, tuple[str, ...]]:
        """Find the longest registered key or alias and any remaining table path."""
        prefix = key
        while prefix:
            spec = self._get(prefix)
            if spec is not None:
                path = () if prefix == key else tuple(key[len(prefix) + 1 :].split("."))
                return spec, path
            prefix = prefix.rpartition(".")[0]
        return None, ()

    def _resolve_cli_name(self, name: str) -> str:
        """Map a Click parameter name to its canonical configuration key."""
        return self._cli_keys.get(name, name)

    def _specs(self) -> list[OptionSpec]:
        """Return all specs sorted by key."""
        return [self._specs_by_key[key] for key in sorted(self._specs_by_key)]

    def _keys(self) -> list[str]:
        """Return canonical keys."""
        return sorted(self._specs_by_key)

    def _nearest(self, key: str) -> str | None:
        """Return a near-match suggestion for an unknown key."""
        matches = get_close_matches(
            key, self._keys() + list(self._aliases), n=1, cutoff=0.6
        )
        return matches[0] if matches else None

    def _as_dict(self, *, include_aliases: bool = True) -> dict[str, Any]:
        """Serialize registry metadata."""
        result: dict[str, Any] = {}
        for spec in self._specs():
            entry = {
                "key": spec.key,
                "type": spec.type_name,
                "default": REDACTED if spec.secret else _jsonable(spec.default),
                "help": spec.help,
                "commands": list(spec.commands) if spec.commands else None,
                "cli_option": spec.cli_option,
                "aliases": list(spec.aliases) if include_aliases else [],
                "merge": spec.merge,
                "secret": spec.secret,
                "plugin": spec.plugin,
                "deprecated": spec.deprecated,
            }
            result[spec.key] = entry
        return result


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
