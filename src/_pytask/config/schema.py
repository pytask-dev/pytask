"""Typed configuration schema and resolution for pytask."""

from __future__ import annotations

import enum
import tomllib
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


@dataclass(frozen=True)
class CliOption:
    """Metadata for a Click option generated from a schema option."""

    param_decls: tuple[str, ...] | str
    commands: tuple[str, ...] | None = None
    help: str | None = None
    metavar: str | None = None
    type: Any = None
    default: Any = UNSET
    multiple: bool = False
    count: bool = False
    is_flag: bool | None = None
    hidden: bool = False
    show_default: bool | None = None
    is_eager: bool = False
    expose_value: bool = True
    callback: Callable[..., Any] | None = None
    nargs: int | None = None
    click_kwargs: Mapping[str, Any] | None = None

    @property
    def decls(self) -> tuple[str, ...]:
        """Return the Click parameter declarations as a tuple."""
        if isinstance(self.param_decls, str):
            return (self.param_decls,)
        return tuple(self.param_decls)

    @property
    def name(self) -> str:
        """Derive the Click parameter name from the declarations."""
        decls = self.decls
        for decl in reversed(decls):
            primary = decl.split("/", 1)[0]
            if not primary.startswith("-"):
                return primary.replace("-", "_")
            if primary.startswith("--"):
                return primary[2:].split("=", 1)[0].replace("-", "_")
        return decls[0].split("/", 1)[0].lstrip("-").split("=", 1)[0].replace("-", "_")


@dataclass(frozen=True)
class Option(Generic[T]):
    """Declare one typed setting using its canonical name."""

    key: str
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
        """Normalize the CLI declarations and hide secret defaults."""
        options = (self.cli,) if isinstance(self.cli, CliOption) else self.cli or ()
        return _sanitize_secret_cli_options(options) if self.secret else options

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
    """Registry of all configuration options known to pytask and its plugins."""

    def __init__(self) -> None:
        self._specs: dict[str, OptionSpec] = {}
        self._aliases: dict[str, tuple[str, str | None]] = {}
        self._cli_keys: dict[str, str] = {}
        self._frozen = False

    def register(self, *options: Option[Any]) -> None:
        """Compile declarations into the registry using canonical strings."""
        self._ensure_mutable()
        for option in options:
            self._register(option)

    def freeze(self) -> None:
        """Freeze the schema after all option registration has finished."""
        self._frozen = True

    @property
    def frozen(self) -> bool:
        """Whether the schema no longer accepts registrations."""
        return self._frozen

    def _ensure_mutable(self) -> None:
        if self._frozen:
            msg = "Configuration schema is frozen and cannot be modified."
            raise RuntimeError(msg)

    def _register(self, option: Option[Any]) -> None:
        key = option.key
        if key in self._specs or key in self._aliases:
            if key in self._specs:
                existing = self._specs[key]
                owner = existing.plugin or "core"
                detail = f"by {owner!r}"
            else:
                detail = f"as alias of {self._aliases[key][0]!r}"
            msg = f"Configuration option {key!r} is already registered {detail}."
            raise ValueError(msg)

        value_type = _option_type(option)
        for alias in option.aliases:
            if alias in self._specs or alias in self._aliases:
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
        self._specs[key] = spec
        for cli_name in cli_names:
            self._cli_keys[cli_name] = key
        for alias in option.aliases:
            self._aliases[alias] = (key, spec.deprecated)

    def bind_click(self, spec: OptionSpec, name: str, command: str) -> None:
        """Bind an existing CLI parameter to its canonical option."""
        self._ensure_mutable()
        commands = spec.commands
        if "*" not in commands and command not in commands:
            commands = (*commands, command)
        self._specs[spec.key] = replace(
            spec, commands=commands, cli_option=spec.cli_option or name
        )
        self._cli_keys[name] = spec.key

    def get(self, key: str) -> OptionSpec | None:
        """Get an option spec by canonical key or alias."""
        if key in self._specs:
            return self._specs[key]
        if key in self._aliases:
            return self._specs[self._aliases[key][0]]
        return None

    def resolve_alias(self, key: str) -> tuple[str, bool, str | None]:
        """Return canonical key, whether alias was used, and deprecation message."""
        if key in self._aliases:
            canonical, message = self._aliases[key]
            return canonical, True, message
        return key, False, None

    def resolve_cli_name(self, name: str) -> str:
        """Map a Click parameter name to its canonical configuration key."""
        return self._cli_keys.get(name, name)

    def specs(self) -> list[OptionSpec]:
        """Return all specs sorted by key."""
        return [self._specs[key] for key in sorted(self._specs)]

    def keys(self) -> list[str]:
        """Return canonical keys."""
        return sorted(self._specs)

    def __iter__(self) -> Any:
        """Iterate over canonical keys."""
        return iter(self.keys())

    def aliases(self) -> dict[str, str]:
        """Return alias to canonical key mapping."""
        return {alias: value[0] for alias, value in self._aliases.items()}

    def relevant_for_command(self, key: str, command: str) -> bool:
        """Whether a key applies to the active command."""
        spec = self.get(key)
        if spec is None:
            return True
        return spec.commands is None or "*" in spec.commands or command in spec.commands

    def nearest(self, key: str) -> str | None:
        """Return a near-match suggestion for an unknown key."""
        matches = get_close_matches(
            key, self.keys() + list(self._aliases), n=1, cutoff=0.6
        )
        return matches[0] if matches else None

    def as_dict(self, *, include_aliases: bool = True) -> dict[str, Any]:
        """Serialize registry metadata."""
        result: dict[str, Any] = {}
        for spec in self.specs():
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


def _sanitize_secret_cli_options(
    cli_options: tuple[CliOption, ...],
) -> tuple[CliOption, ...]:
    """Ensure generated CLI help never renders a secret default value."""
    sanitized: list[CliOption] = []
    for option in cli_options:
        click_kwargs = (
            dict(option.click_kwargs) if option.click_kwargs is not None else None
        )
        if click_kwargs is not None:
            click_kwargs.pop("show_default", None)
        sanitized.append(
            replace(
                option,
                show_default=False,
                click_kwargs=click_kwargs,
            )
        )
    return tuple(sanitized)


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


def parse_override_value(spec: OptionSpec, raw: str) -> Any:
    """Parse a ``-O`` override value according to the option spec."""
    text = raw.strip()
    parsed: Any = None
    try:
        parsed = tomllib.loads(f"value = {text}")["value"]
    except tomllib.TOMLDecodeError:
        parsed = UNSET

    if parsed is not UNSET:
        # For string-like targets a bare word is also allowed.
        return parsed

    if spec.type_name in {"bool", "boolean"}:
        msg = f"{spec.key}: expected a TOML boolean (true/false), got {raw!r}."
        raise ConfigurationError(msg)

    # Bare string fallback for string/path/enum/choice targets.
    if (
        spec.type_name in {"text", "string", "str", "path"}
        or "choice" in spec.type_name
    ):
        return text
    return text
