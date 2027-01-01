"""Typed configuration schema and resolution for pytask."""

from __future__ import annotations

import copy
import enum
import inspect
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from difflib import get_close_matches
from pathlib import Path
from types import GenericAlias
from types import UnionType
from typing import TYPE_CHECKING
from typing import Annotated
from typing import Any
from typing import Generic
from typing import Literal
from typing import TypeVar
from typing import Union
from typing import cast
from typing import get_args
from typing import get_origin

import click

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "ConfigEntry",
    "ConfigSchema",
    "ConversionContext",
    "Option",
    "Origin",
    "ValidationIssue",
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
    """Where a configuration value came from.

    ``ref`` is the stable, machine-oriented identifier exposed by ``config show``.
    ``detail`` optionally carries a human-readable source for diagnostics.
    """

    layer: str
    ref: str
    detail: str | None = None

    def __str__(self) -> str:
        return f"{self.layer}:{self.ref}"


@dataclass(frozen=True)
class ConversionContext:
    """Source information for one option conversion.

    ``base_dir`` is the configuration file's directory for file values and the
    project root for other sources. ``deprecate`` reports an obsolete input.
    """

    key: str
    origin: Origin
    root: Path
    base_dir: Path
    _deprecations: list[str] = field(default_factory=list, repr=False, compare=False)
    _secret: bool = field(default=False, repr=False, compare=False)

    def deprecate(self, message: str) -> None:
        """Report a deprecation for this option and source."""
        detail = REDACTED if self._secret else message
        diagnostic = f"Configuration option {self.key!r}: {detail} (from {self.origin})"
        if diagnostic not in self._deprecations:
            self._deprecations.append(diagnostic)


@dataclass(frozen=True)
class ValidationIssue:
    """A configuration validation error with its source and optional option key."""

    key: str | None
    origin: Origin
    message: str


@dataclass
class ConfigEntry(Generic[T]):
    """A resolved value and its provenance."""

    key: str
    value: T
    origin: Origin
    shadowed: list[Origin] = field(default_factory=list)

    def as_dict(self, *, redact: bool = False) -> dict[str, Any]:
        value = REDACTED if redact else self.value
        return {"value": value, "origin": str(self.origin)}


class _OptionAlias(GenericAlias):
    """Pass T to the frozen dataclass before construction, including on Python 3.11."""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        (expected,) = self.__args__
        return Option(*args, **kwargs, _value_type=expected)


@dataclass(frozen=True, kw_only=True)
class Option(Generic[T]):
    """Declare a setting whose resolved values must conform to T."""

    key: str = field(kw_only=False)
    default: T
    converter: Callable[[Any], T] | Callable[[Any, ConversionContext], T] | None = None
    help: str = ""
    aliases: tuple[str, ...] = ()
    deprecated_aliases: tuple[str, ...] = ()
    commands: tuple[str, ...] = ("*",)
    cli: click.Option | None = None
    secret: bool = False
    deprecated: str | None = None

    # Store T as an init field so dataclasses.replace preserves it. A frozen
    # instance cannot receive __orig_class__ after construction.
    _value_type: Any = field(default=UNSET, repr=False)
    _takes_context: bool = field(default=False, init=False, repr=False, compare=False)

    if not TYPE_CHECKING:

        def __class_getitem__(cls, item: Any) -> _OptionAlias:
            return _OptionAlias(cls, item)

    def __post_init__(self) -> None:
        if self._value_type is UNSET:
            msg = f"Use Option[T] for {self.key}"
            raise TypeError(msg)
        if self.converter is not None:
            object.__setattr__(
                self,
                "_takes_context",
                _converter_takes_context(self.key, self.converter),
            )

    def __str__(self) -> str:
        return self.key

    @property
    def _plugin(self) -> str | None:
        namespace, _, rest = self.key.partition(".")
        return (
            rest.partition(".")[0] if namespace == "plugins" and "." in rest else None
        )

    @property
    def _type_name(self) -> str:
        return _label(self._value_type)

    def _convert_input(self, value: Any, context: ConversionContext, /) -> Any:
        if self.converter is None:
            return value
        if self._takes_context:
            return cast("Callable[[Any, ConversionContext], T]", self.converter)(
                value, context
            )
        return cast("Callable[[Any], T]", self.converter)(value)


def _converter_takes_context(key: str, converter: Callable[..., Any]) -> bool:
    """Inspect once and validate the call shape without invoking the converter."""
    try:
        signature = inspect.signature(converter)
    except (TypeError, ValueError):
        return False
    required = [
        p
        for p in signature.parameters.values()
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        and p.default is p.empty
    ]
    takes_context = len(required) == 2  # noqa: PLR2004
    try:
        signature.bind(*([None, None] if takes_context else [None]))
    except TypeError as e:
        msg = (
            f"Converter for option {key!r} must accept a value or a value and "
            f"ConversionContext: {e}"
        )
        raise TypeError(msg) from None
    return takes_context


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


def _label(t: Any) -> str:
    if get_origin(t) is Annotated:
        t = get_args(t)[0]
    if t is Any:
        return "object"
    if get_origin(t) in (UnionType, Union):
        return " | ".join(_label(member) for member in get_args(t))
    if get_origin(t) is Literal:
        return " | ".join(map(repr, get_args(t)))
    if t is type(None):
        return "None"
    t = get_origin(t) or t
    if isinstance(t, type) and issubclass(t, enum.Enum):
        return "choice"
    return getattr(t, "__name__", str(t))


def _copy_cli_option(template: click.Option) -> click.Option:
    option = copy.copy(template)
    option.opts = list(template.opts)
    option.secondary_opts = list(template.secondary_opts)
    return option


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

    Plugins receive this object in ``pytask_register_config_options``.
    They call :meth:`register` to declare options.
    Other methods are internal implementation details.
    """

    def __init__(self) -> None:
        self._options: dict[str, Option[Any]] = {}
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
        if key in self._options or key in self._aliases:
            if key in self._options:
                existing = self._options[key]
                owner = existing._plugin or "core"
                detail = f"by {owner!r}"
            else:
                detail = f"as alias of {self._aliases[key]!r}"
            msg = f"Configuration option {key!r} is already registered {detail}."
            raise ValueError(msg)

        for alias in (*option.aliases, *option.deprecated_aliases):
            if alias in self._options or alias in self._aliases:
                msg = (
                    f"Configuration alias {alias!r} for {key!r} is already registered."
                )
                raise ValueError(msg)

        cli_name = _validate_cli_option(option)
        if cli_name is not None and cli_name in self._cli_keys:
            msg = (
                f"CLI option {cli_name!r} is already claimed by "
                f"{self._cli_keys[cli_name]!r}."
            )
            raise ValueError(msg)

        self._options[key] = replace(
            option,
            default=_clone_config_value(option.default),
            cli=_copy_cli_option(option.cli) if option.cli is not None else None,
        )
        if cli_name is not None:
            self._cli_keys[cli_name] = key
        for alias in (*option.aliases, *option.deprecated_aliases):
            self._aliases[alias] = key

    def _bind_click(self, option: Option[Any], name: str, command: str) -> None:
        """Bind an existing CLI parameter to its canonical option."""
        self._ensure_mutable()
        commands = option.commands
        if "*" not in commands and command not in commands:
            commands = (*commands, command)
        self._options[option.key] = replace(option, commands=commands)
        self._cli_keys[name] = option.key

    def _cli_name(self, option: Option[Any]) -> str | None:
        if option.cli is not None:
            return option.cli.name
        # A legacy parameter can bind the canonical name or a declared alias.
        for name in (option.key, *option.aliases, *option.deprecated_aliases):
            if self._cli_keys.get(name) == option.key:
                return name
        return None

    def _get(self, key: str) -> Option[Any] | None:
        """Get an option by canonical key or alias."""
        return self._options.get(self._canonical_key(key))

    def _canonical_key(self, key: str) -> str:
        """Resolve a declared alias, leaving unknown keys unchanged."""
        return self._aliases.get(key, key)

    def _match_key(self, key: str) -> tuple[Option[Any] | None, tuple[str, ...]]:
        """Find the longest registered key or alias and any remaining table path."""
        prefix = key
        while prefix:
            option = self._get(prefix)
            if option is not None:
                path = () if prefix == key else tuple(key[len(prefix) + 1 :].split("."))
                return option, path
            prefix = prefix.rpartition(".")[0]
        return None, ()

    def _resolve_cli_name(self, name: str) -> str:
        """Map a Click parameter name to its canonical configuration key."""
        return self._cli_keys.get(name, name)

    def _iter_options(self) -> list[Option[Any]]:
        """Return all options sorted by key."""
        return [self._options[key] for key in sorted(self._options)]

    def _keys(self) -> list[str]:
        """Return canonical keys."""
        return sorted(self._options)

    def _nearest(self, key: str) -> str | None:
        """Return a near-match suggestion for an unknown key."""
        matches = get_close_matches(
            key, self._keys() + list(self._aliases), n=1, cutoff=0.6
        )
        return matches[0] if matches else None

    def _as_dict(self, *, include_aliases: bool = True) -> dict[str, Any]:
        """Serialize registry metadata."""
        result: dict[str, Any] = {}
        for option in self._iter_options():
            entry = {
                "key": option.key,
                "type": option._type_name,
                "default": REDACTED if option.secret else _jsonable(option.default),
                "help": option.help,
                "commands": list(option.commands) if option.commands else None,
                "cli_option": self._cli_name(option),
                "aliases": list(option.aliases) if include_aliases else [],
                "deprecated_aliases": list(option.deprecated_aliases)
                if include_aliases
                else [],
                "secret": option.secret,
                "plugin": option._plugin,
                "deprecated": option.deprecated,
            }
            result[option.key] = entry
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
