"""Typed configuration schema and resolution for pytask."""

from __future__ import annotations

import enum
from collections.abc import Callable
from collections.abc import Mapping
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

from _pytask.exceptions import ConfigurationError

if TYPE_CHECKING:
    import builtins

__all__ = [
    "CliOption",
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


class CliOption:
    """Deferred metadata for a Click option generated from a schema option.

    Positional arguments are Click option declarations such as
    ``CliOption("-f", "--force")``. Remaining keyword arguments are forwarded to
    :class:`click.Option` when the schema is bound to commands. ``commands`` is a
    pytask-specific command scope override. ``default`` is rejected because
    configuration owns the single authoritative default.
    """

    __slots__ = ("commands", "kwargs", "param_decls")

    def __init__(
        self,
        *param_decls: str,
        commands: tuple[str, ...] | None = None,
        **kwargs: Any,
    ) -> None:
        if not param_decls:
            msg = "CliOption requires at least one option declaration."
            raise TypeError(msg)
        if any(not isinstance(decl, str) for decl in param_decls):
            msg = (
                "CliOption declarations must be separate strings, for example "
                "CliOption('-f', '--force')."
            )
            raise TypeError(msg)
        if "default" in kwargs:
            msg = "CliOption does not accept 'default'; set the default on Option."
            raise TypeError(msg)
        if "expose_value" in kwargs and not kwargs["expose_value"]:
            msg = (
                "CliOption does not support expose_value=False; use "
                "pytask_extend_command_line_interface for a CLI-only option."
            )
            raise ValueError(msg)
        if commands is not None:
            commands = tuple(commands) if not isinstance(commands, str) else (commands,)
        self.param_decls = param_decls
        self.commands = commands
        self.kwargs = dict(kwargs)

    @property
    def decls(self) -> tuple[str, ...]:
        """Return the Click parameter declarations as a tuple."""
        return self.param_decls

    @property
    def name(self) -> str:
        """Derive the Click parameter name from the declarations."""
        name = click.Option(self.param_decls).name
        assert name is not None
        return name


@dataclass(frozen=True, kw_only=True)
class Option(Generic[T]):
    """Declare one typed setting using its canonical name."""

    key: str = field(kw_only=False)
    default: T
    type: builtins.type[T] | click.ParamType | tuple[object, ...] | None = None
    converter: Callable[[object, str], T] | None = None
    help: str = ""
    aliases: tuple[str, ...] = ()
    commands: tuple[str, ...] = ("*",)
    cli: CliOption | tuple[CliOption, ...] | None = None
    secret: bool = False
    path_base: bool = False
    merge: str = "replace"
    deprecated: str | None = None
    alias_deprecation: bool = True

    def cli_options(self) -> tuple[CliOption, ...]:
        """Normalize the CLI declarations."""
        options = (self.cli,) if isinstance(self.cli, CliOption) else self.cli or ()
        return tuple(options)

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
    converter: Callable[[Any, str], Any] | None = None
    help: str = ""
    type_name: str = "value"
    value_type: Any = None
    commands: tuple[str, ...] = ("*",)
    cli_option: str | None = None
    cli_names: tuple[str, ...] = ()
    cli: tuple[CliOption, ...] = ()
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
        layer: str,
        base_dir: Path | None,  # noqa: ARG002
    ) -> Any:
        if self.converter is not None:
            try:
                return self.converter(value, layer)
            except ConfigurationError:
                raise
            except Exception as e:  # noqa: BLE001
                msg = f"{e} (configuration key: {self.key})"
                raise ConfigurationError(msg) from None
        return value


def _option_type(option: Option[Any]) -> Any:
    value_type = option.type
    if value_type is None and option.converter is None:
        if type(option.default) not in (str, bool, int, float):
            msg = f"Specify a type or converter for {option.key}."
            raise ValueError(msg)
        value_type = type(option.default)

    return value_type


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

        value_type = _option_type(option)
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
        cli_options = option.cli_options()
        cli_names = tuple(dict.fromkeys(opt.name for opt in cli_options))
        for cli_name in cli_names:
            if cli_name in self._cli_keys:
                msg = (
                    f"CLI option {cli_name!r} is already claimed by "
                    f"{self._cli_keys[cli_name]!r}."
                )
                raise ValueError(msg)

        spec = OptionSpec(
            key=key,
            _default=_clone_config_value(option.default),
            converter=option.converter or _make_converter(value_type),
            help=option.help,
            type_name=_describe_type(value_type),
            value_type=value_type,
            commands=option.commands,
            cli_option=cli_names[0] if cli_names else None,
            cli_names=cli_names,
            cli=cli_options,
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
        for cli_name in cli_names:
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


def _describe_type(type_: Any) -> str:
    if type_ is None:
        return "value"
    if isinstance(type_, click.ParamType):
        return getattr(type_, "name", type(type_).__name__)
    if isinstance(type_, (list, tuple)):
        return " | ".join(str(getattr(t, "__name__", str(t))) for t in type_)
    return str(getattr(type_, "__name__", str(type_)))


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    msg = f"Expected a boolean, got {value!r}."
    raise ValueError(msg)


def _parse_enum(enum_type: type[enum.Enum]) -> Callable[[Any, str], Any]:
    def convert(value: Any, _layer: str) -> Any:
        if isinstance(value, enum_type):
            return value
        try:
            return enum_type(value)
        except ValueError:
            choices = ", ".join(repr(e.value) for e in enum_type)
            msg = f"Invalid value {value!r}. Choose one of: {choices}."
            raise ValueError(msg) from None

    return convert


def _make_converter(  # noqa: C901, PLR0911, PLR0912
    type_: Any,
) -> Callable[[Any, str], Any] | None:
    if type_ is None:
        return None
    if isinstance(type_, tuple):
        # Tuple of types or literal choices.
        if all(isinstance(t, type) for t in type_):
            choices = tuple(type_)

            def convert_choice(value: Any, _layer: str) -> Any:
                converted: Any = value
                for choice_type in choices:
                    try:
                        converted = choice_type(value)
                    except Exception:  # noqa: BLE001, S112
                        continue
                    return converted
                msg = f"Expected one of {choices!r}, got {value!r}."
                raise ValueError(msg)

            return convert_choice
        # Tuple of allowed values.
        allowed = type_

        def convert_allowed(value: Any, _layer: str) -> Any:
            if value not in allowed:
                msg = f"Invalid value {value!r}. Choose one of: {list(allowed)!r}."
                raise ValueError(msg)
            return value

        return convert_allowed
    if isinstance(type_, type) and issubclass(type_, enum.Enum):
        return _parse_enum(type_)
    if type_ is bool:
        return lambda value, _layer: _parse_bool(value)
    if type_ is Path:
        return lambda value, _layer: Path(value)
    if type_ is int:
        return lambda value, _layer: int(value)
    if type_ is float:
        return lambda value, _layer: float(value)
    if type_ is str:
        return lambda value, _layer: str(value)

    def convert_mapping(value: Any, _layer: str) -> Any:
        if not isinstance(value, Mapping):
            msg = f"Expected a table, got {value!r}."
            raise TypeError(msg)
        return value

    def convert_sequence(value: Any, _layer: str) -> Any:
        if not isinstance(value, (list, tuple)):
            msg = f"Expected a list, got {value!r}."
            raise TypeError(msg)
        return list(value)

    if type_ is dict:
        return convert_mapping
    if type_ is list:
        return convert_sequence
    if callable(type_) and hasattr(type_, "convert"):

        def convert_click_type(value: Any, _layer: str) -> Any:
            try:
                return type_.convert(value, None, None)
            except click.BadParameter as e:
                enum_type = getattr(type_, "enum_type", None)
                if enum_type is not None:
                    values = [member.value for member in enum_type]
                    msg = (
                        f"Value {value!r} is not a valid {enum_type!r}. "
                        f"Valid values are {values}."
                    )
                    raise ValueError(msg) from None
                msg = e.format_message()
                raise ValueError(msg) from None
            except Exception as e:  # noqa: BLE001
                msg = str(e) or f"Invalid value {value!r}."
                raise ValueError(msg) from None

        return convert_click_type
    if callable(type_):
        return lambda value, _layer: type_(value)
    return None
