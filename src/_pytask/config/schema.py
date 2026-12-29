"""Typed configuration schema and resolution for pytask."""

from __future__ import annotations

import copy
import enum
import tomllib
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from difflib import get_close_matches
from pathlib import Path
from typing import Any
from typing import Generic
from typing import TypedDict
from typing import TypeVar
from typing import Unpack
from typing import overload

import click

from _pytask.exceptions import ConfigurationError
from _pytask.shared import to_list

__all__ = [
    "CliOption",
    "ConfigSchema",
    "ConfigValue",
    "OptionKey",
    "OptionSpec",
    "Origin",
    "PluginSchema",
    "is_unset",
]

UNSET: Any = object()
REDACTED = "<redacted>"
T = TypeVar("T")


class OptionKey(str, Generic[T]):
    """Canonical configuration key with stable string identity and typed lookup."""

    __slots__ = ()

    def __new__(cls, key: str, *, namespace: str | None = None) -> OptionKey[T]:
        if namespace is not None and not key.startswith("plugins."):
            key = f"plugins.{namespace}.{key}"
        return super().__new__(cls, key)

    @property
    def key(self) -> str:
        """Return the canonical option key as a plain string."""
        return str(self)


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


class _OptionKwargs(TypedDict, total=False):
    """Shared keyword arguments accepted by schema registration views."""

    converter: Callable[[Any, str], Any] | None
    help: str
    commands: Iterable[str] | None
    cli_option: str | None
    cli: CliOption | Mapping[str, Any] | Iterable[CliOption | Mapping[str, Any]] | None
    aliases: Iterable[str]
    merge: str
    secret: bool
    plugin: str | None
    path_base: bool
    deprecated: str | None
    alias_deprecation: bool


def _copy_default(value: Any) -> Any:
    """Return a defensive copy so mutable defaults cannot leak into the schema."""
    try:
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001
        return value


@dataclass(frozen=True)
class OptionSpec:
    """Description of a single configuration option."""

    key: str
    default: Any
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

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "default",
            _copy_default(object.__getattribute__(self, "default")),
        )

    def __getattribute__(self, name: str) -> Any:
        value = object.__getattribute__(self, name)
        if name == "default":
            return _copy_default(value)
        return value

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


class ConfigSchema:
    """Registry of all configuration options known to pytask and its plugins."""

    def __init__(self) -> None:
        self._specs: dict[str, OptionSpec] = {}
        self._aliases: dict[str, tuple[str, str | None]] = {}
        self._cli_owned: dict[str, str] = {}
        self._cli_keys: dict[str, str] = {}
        self._plugin_schemas: dict[str, PluginSchema] = {}
        self._frozen = False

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

    def for_plugin(self, namespace: str) -> PluginSchema:
        """Return a schema view with relative keys for a plugin namespace."""
        if namespace.startswith("plugins."):
            namespace = namespace.removeprefix("plugins.")
        namespace = namespace.strip(".")
        if not namespace:
            msg = "Plugin namespace must not be empty."
            raise ValueError(msg)
        if namespace not in self._plugin_schemas:
            self._ensure_mutable()
            self._plugin_schemas[namespace] = PluginSchema(self, namespace)
        return self._plugin_schemas[namespace]

    @overload
    def add_option(
        self,
        key: OptionKey[T],
        *,
        default: Any = ...,
        type: Any = ...,
        **kwargs: Unpack[_OptionKwargs],
    ) -> OptionKey[T]: ...

    @overload
    def add_option(
        self,
        key: str,
        *,
        type: type[T],
        default: T | None = ...,
        **kwargs: Unpack[_OptionKwargs],
    ) -> OptionKey[T]: ...

    @overload
    def add_option(
        self,
        key: str,
        *,
        default: T,
        type: Any = ...,
        **kwargs: Unpack[_OptionKwargs],
    ) -> OptionKey[T]: ...

    @overload
    def add_option(
        self,
        key: str,
        *,
        default: Any = ...,
        type: Any = ...,
        **kwargs: Unpack[_OptionKwargs],
    ) -> OptionKey[Any]: ...

    def add_option(  # noqa: PLR0913
        self,
        key: str | OptionKey[Any],
        *,
        default: Any = None,
        type: Any = None,  # noqa: A002
        converter: Callable[[Any, str], Any] | None = None,
        help: str = "",  # noqa: A002
        commands: Iterable[str] | None = None,
        cli_option: str | None = None,
        cli: CliOption
        | Mapping[str, Any]
        | Iterable[CliOption | Mapping[str, Any]]
        | None = None,
        aliases: Iterable[str] = (),
        merge: str = "replace",
        secret: bool = False,
        plugin: str | None = None,
        path_base: bool = False,
        deprecated: str | None = None,
        alias_deprecation: bool = True,
    ) -> OptionKey[Any]:
        """Register an option."""
        return self._register_option(
            str(key),
            default=default,
            type=type,
            converter=converter,
            help=help,
            commands=commands,
            cli_option=cli_option,
            cli=cli,
            aliases=aliases,
            merge=merge,
            secret=secret,
            plugin=plugin,
            path_base=path_base,
            deprecated=deprecated,
            alias_deprecation=alias_deprecation,
        )

    def _register_option(  # noqa: C901, PLR0912, PLR0913
        self,
        key: str,
        *,
        default: Any = None,
        type: Any = None,  # noqa: A002
        converter: Callable[[Any, str], Any] | None = None,
        help: str = "",  # noqa: A002
        commands: Iterable[str] | None = None,
        cli_option: str | None = None,
        cli: CliOption
        | Mapping[str, Any]
        | Iterable[CliOption | Mapping[str, Any]]
        | None = None,
        aliases: Iterable[str] = (),
        merge: str = "replace",
        secret: bool = False,
        plugin: str | None = None,
        default_plugin: str | None = None,
        path_base: bool = False,
        deprecated: str | None = None,
        alias_deprecation: bool = True,
    ) -> OptionKey[Any]:
        self._ensure_mutable()
        if key in self._specs or key in self._aliases:
            if key in self._specs:
                existing = self._specs[key]
                owner = existing.plugin or "core"
                detail = f"by {owner!r}"
            else:
                detail = f"as alias of {self._aliases[key][0]!r}"
            msg = f"Configuration option {key!r} is already registered {detail}."
            raise ValueError(msg)

        if converter is None:
            converter = _make_converter(type, is_multiple=False)

        alias_tuple = tuple(aliases)
        for alias in alias_tuple:
            if alias in self._specs or alias in self._aliases:
                msg = (
                    f"Configuration alias {alias!r} for {key!r} is already registered."
                )
                raise ValueError(msg)

        if plugin is None and key.startswith("plugins."):
            parts = key.split(".")
            if len(parts) >= 3:  # noqa: PLR2004
                plugin = parts[1]
        if not plugin:
            plugin = default_plugin
        cli_options = _normalize_cli_options(cli)
        if secret:
            cli_options = _sanitize_secret_cli_options(cli_options)
        cli_names = tuple(
            dict.fromkeys(
                [
                    *(name for opt in cli_options for name in (opt.name,)),
                    *(() if cli_option is None else (cli_option,)),
                ]
            )
        )
        for cli_name in cli_names:
            if cli_name in self._cli_owned:
                msg = (
                    f"CLI option {cli_name!r} is already claimed by "
                    f"{self._cli_owned[cli_name]!r}."
                )
                raise ValueError(msg)

        spec = OptionSpec(
            key=key,
            default=default,
            converter=converter,
            help=help or "",
            type_name=_describe_type(type),
            value_type=type,
            commands=tuple(commands) if commands is not None else ("*",),
            cli_option=cli_option
            if cli_option is not None
            else (cli_names[0] if cli_names else None),
            cli_names=cli_names,
            cli=cli_options,
            aliases=alias_tuple,
            merge=merge,
            secret=secret,
            plugin=plugin,
            path_base=path_base,
            source="plugin" if plugin else "core",
            deprecated=deprecated,
            alias_deprecation=alias_deprecation,
        )
        self._specs[key] = spec
        for cli_name in cli_names:
            self._cli_owned[cli_name] = key
            self._cli_keys[cli_name] = key
        for alias in alias_tuple:
            self._aliases[alias] = (key, spec.deprecated)
        return OptionKey(key)

    def add_click_option(  # noqa: C901, PLR0911
        self, param: click.Parameter, command: str
    ) -> OptionSpec | None:
        """Register or merge an option derived from Click."""
        self._ensure_mutable()
        if param.name is None or param.name in {"config", "help", "version"}:
            return None
        if getattr(param, "hidden", False):
            return None
        if not getattr(param, "expose_value", True):
            return None
        if getattr(param, "name", None) == "override":
            return None
        if getattr(param, "name", None) in {"strict_config", "no_config"}:
            return None

        if param.name in self._cli_owned:
            spec = self._specs[self._cli_owned[param.name]]
            self._cli_keys.setdefault(param.name, spec.key)
            return self._add_spec_command(spec, command)

        if param.name in self._aliases:
            canonical = self._aliases[param.name][0]
            spec = self._specs[canonical]
            self._cli_keys[param.name] = canonical
            if spec.cli_option is None:
                spec = replace(spec, cli_option=param.name)
                self._specs[spec.key] = spec
            spec = self._add_spec_command(spec, command)
            self._cli_owned[param.name] = canonical
            return spec

        multiple = bool(getattr(param, "multiple", False))
        default = _normalize_click_default(param.default, multiple=multiple)
        if param.name == "paths":
            default = ()

        if param.name in self._specs:
            # Already declared by core; add scope and CLI binding.
            spec = replace(self._specs[param.name], cli_option=param.name)
            self._specs[spec.key] = spec
            self._cli_keys[param.name] = spec.key
            spec = self._add_spec_command(spec, command)
            self._cli_owned[param.name] = spec.key
            return spec

        converter = _click_converter(param, multiple=multiple)
        spec = OptionSpec(
            key=param.name,
            default=default,
            converter=converter,
            help=getattr(param, "help", "") or "",
            type_name=_describe_click_type(param),
            value_type=getattr(param, "type", None),
            commands=(command,),
            cli_option=param.name,
            cli_names=(param.name,),
            source="click",
            path_base=isinstance(getattr(param, "type", None), click.Path),
        )
        self._specs[param.name] = spec
        self._cli_owned[param.name] = param.name
        return spec

    def _add_spec_command(self, spec: OptionSpec, command: str) -> OptionSpec:
        if spec.commands is None or "*" in spec.commands or command in spec.commands:
            return spec
        updated = replace(spec, commands=(*spec.commands, command))
        self._specs[updated.key] = updated
        return updated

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


class PluginSchema:
    """Registration view for one plugin configuration namespace."""

    def __init__(self, schema: ConfigSchema, namespace: str) -> None:
        self._schema = schema
        self.namespace = namespace

    @overload
    def add_option(
        self,
        key: OptionKey[T],
        *,
        default: Any = ...,
        type: Any = ...,
        **kwargs: Unpack[_OptionKwargs],
    ) -> OptionKey[T]: ...

    @overload
    def add_option(
        self,
        key: str,
        *,
        type: type[T],
        default: T | None = ...,
        **kwargs: Unpack[_OptionKwargs],
    ) -> OptionKey[T]: ...

    @overload
    def add_option(
        self,
        key: str,
        *,
        default: T,
        type: Any = ...,
        **kwargs: Unpack[_OptionKwargs],
    ) -> OptionKey[T]: ...

    @overload
    def add_option(
        self,
        key: str,
        *,
        default: Any = ...,
        type: Any = ...,
        **kwargs: Unpack[_OptionKwargs],
    ) -> OptionKey[Any]: ...

    def add_option(
        self,
        key: str | OptionKey[Any],
        *,
        default: Any = None,
        type: Any = None,  # noqa: A002
        **kwargs: Unpack[_OptionKwargs],
    ) -> OptionKey[Any]:
        """Register a namespaced option using a key relative to this plugin."""
        key_text = str(key)
        prefix = f"plugins.{self.namespace}."
        if key_text.startswith("plugins."):
            if not key_text.startswith(prefix):
                msg = (
                    f"Option {key_text!r} does not belong to plugin namespace "
                    f"{self.namespace!r}."
                )
                raise ValueError(msg)
            canonical = key_text
        else:
            canonical = f"{prefix}{key_text}"
        return self._schema._register_option(
            canonical,
            default=default,
            type=type,
            default_plugin=self.namespace,
            **kwargs,
        )

    def key(self, key: str) -> OptionKey[Any]:
        """Return the canonical option handle for a relative key."""
        if key.startswith("plugins."):
            return OptionKey(key)
        return OptionKey(key, namespace=self.namespace)

    def get(self, key: str) -> OptionSpec | None:
        """Get an option spec by relative or canonical key."""
        return self._schema.get(self.key(key))


def _normalize_cli_options(
    cli: CliOption | Mapping[str, Any] | Iterable[CliOption | Mapping[str, Any]] | None,
) -> tuple[CliOption, ...]:
    if cli is None:
        return ()
    items: list[Any]
    items = [cli] if isinstance(cli, (CliOption, Mapping)) else list(cli)
    result: list[CliOption] = []
    for item in items:
        if isinstance(item, CliOption):
            result.append(item)
        elif isinstance(item, Mapping):
            result.append(CliOption(**item))
        else:
            msg = f"Expected CliOption or mapping, got {type(item).__name__}."
            raise TypeError(msg)
    return tuple(result)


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


def _describe_type(type_: Any) -> str:
    if type_ is None:
        return "value"
    if isinstance(type_, click.ParamType):
        return getattr(type_, "name", type(type_).__name__)
    if isinstance(type_, (list, tuple)):
        return " | ".join(str(getattr(t, "__name__", str(t))) for t in type_)
    return str(getattr(type_, "__name__", str(type_)))


def _click_converter(  # noqa: C901
    param: click.Parameter, *, multiple: bool
) -> Callable[[Any, str], Any]:
    param_type = getattr(param, "type", None)
    is_bool_flag = bool(getattr(param, "is_flag", False))

    def convert(value: Any, layer: str) -> Any:
        if multiple:
            value = to_list(value)
            if layer == "file" and isinstance(value, str):
                value = [value]
            return [convert_one(v, layer) for v in value]
        return convert_one(value, layer)

    def convert_one(value: Any, layer: str) -> Any:
        if layer == "cli" and not isinstance(value, str):
            return value
        if is_bool_flag and isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"1", "true", "yes", "on"}:
                return True
            if lowered in {"0", "false", "no", "off"}:
                return False
            msg = f"Expected a boolean, got {value!r}."
            raise ValueError(msg)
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
    *,
    is_multiple: bool = False,  # noqa: ARG001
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
    if not isinstance(pytask_table, dict):
        pytask_table = None

    has_new_table = isinstance(pytask_table, dict) and any(
        key != "ini_options" for key in pytask_table
    )
    has_legacy_table = isinstance(pytask_table, dict) and "ini_options" in pytask_table
    legacy = pytask_table.get("ini_options") if has_legacy_table else None
    new: dict[str, Any] = {}
    if isinstance(pytask_table, dict):
        new = {k: v for k, v in pytask_table.items() if k != "ini_options"}

    if has_new_table and has_legacy_table:
        msg = (
            f"{path} defines both [tool.pytask] and [tool.pytask.ini_options]. "
            "Keep one table or run 'pytask config migrate'."
        )
        raise ConfigurationError(msg)

    if has_new_table:
        return new, {"table": "tool.pytask", "legacy": False}

    if has_legacy_table and isinstance(legacy, dict):
        return legacy, {"table": "tool.pytask.ini_options", "legacy": True}

    if isinstance(pytask_table, dict):
        return {}, {"table": "tool.pytask", "legacy": False}

    return {}, {"table": None, "legacy": False}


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
