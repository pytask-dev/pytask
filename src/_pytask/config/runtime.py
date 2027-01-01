"""Runtime state shared between Click parsing and configuration resolution."""

from __future__ import annotations

import contextvars
import os
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import MutableMapping
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import TypeVar
from typing import overload

from _pytask.config.compat import read_config_file
from _pytask.config.schema import ConfigEntry
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from _pytask.config.schema import Origin
from _pytask.config.schema import T
from _pytask.config.schema import _clone_config_value
from _pytask.config.schema import is_unset
from _pytask.stash import Stash

if TYPE_CHECKING:
    import click
    from pluggy import PluginManager

    from _pytask.config.resolver import ResolvedConfig


_D = TypeVar("_D")

__all__ = [
    "Config",
    "ConfigInvocation",
    "create_legacy_config",
    "get_active_invocation",
    "prepare_programmatic_invocation",
    "reset_active_invocation",
    "set_active_invocation",
]


@dataclass
class ConfigInvocation:
    """Collected state for one configuration resolution."""

    command: str
    cli_values: dict[str, Any] = field(default_factory=dict)
    cli_origins: dict[str, Origin] = field(default_factory=dict)
    click_defaults: dict[str, Any] = field(default_factory=dict)
    api_values: dict[str, Any] = field(default_factory=dict)
    file_values: dict[str, Any] = field(default_factory=dict)
    file_path: Path | None = None
    file_table: str | None = None
    root: Path | None = None
    overrides: list[str] = field(default_factory=list)
    strict: bool = False
    no_config: bool = False
    fallback_paths: list[Path] | None = None
    explicit_config: bool = False


_ACTIVE_INVOCATION: contextvars.ContextVar[ConfigInvocation | None] = (
    contextvars.ContextVar("pytask_active_config_invocation", default=None)
)


def get_active_invocation() -> ConfigInvocation | None:
    """Return the currently active configuration invocation, if any."""
    return _ACTIVE_INVOCATION.get()


def set_active_invocation(
    invocation: ConfigInvocation | None,
) -> contextvars.Token[ConfigInvocation | None]:
    """Set the active invocation and return a reset token."""
    return _ACTIVE_INVOCATION.set(invocation)


def reset_active_invocation(
    token: contextvars.Token[ConfigInvocation | None],
) -> None:
    """Reset the active invocation."""
    _ACTIVE_INVOCATION.reset(token)


_MISSING = object()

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


class _SchemaLookup:
    """Shared schema-aware, read-only configuration lookup."""

    def __init__(
        self, schema: ConfigSchema | None, entries: dict[str, ConfigEntry[Any]]
    ) -> None:
        self.schema = schema
        self._entries = entries

    def _canonical(self, key: str | Option[Any]) -> str:
        return self.schema._canonical_key(str(key)) if self.schema else str(key)

    @overload
    def get_value(self, key: Option[T]) -> T: ...

    @overload
    def get_value(self, key: Option[T], default: _D) -> T | _D: ...

    @overload
    def get_value(self, key: str, default: Any = ...) -> Any: ...

    def get_value(self, key: str | Option[Any], default: Any = _MISSING) -> Any:
        """Return an isolated configuration value, resolving aliases."""
        entry = self._entries.get(self._canonical(key))
        if entry is not None:
            return _clone_config_value(entry.value)
        if default is not _MISSING:
            return default
        msg = f"Configuration option {key!r} is not defined."
        raise KeyError(msg)

    @overload
    def get_entry(self, key: Option[T]) -> ConfigEntry[T]: ...

    @overload
    def get_entry(self, key: str) -> ConfigEntry[Any]: ...

    def get_entry(self, key: str | Option[Any]) -> ConfigEntry[Any]:
        """Return an isolated value and provenance for a configuration key."""
        entry = self._entries[self._canonical(key)]
        return ConfigEntry(
            entry.key,
            _clone_config_value(entry.value),
            entry.origin,
            list(entry.shadowed),
        )

    def get_origin(self, key: str | Option[Any]) -> Origin | None:
        """Return the origin for a key, or None when absent."""
        entry = self._entries.get(self._canonical(key))
        return entry.origin if entry else None


class Config(_SchemaLookup, MutableMapping[str, Any]):
    """Mutable hook configuration with one entry per canonical key.

    ``stash`` holds typed process-local plugin state and is separate from
    configuration values, settings snapshots and provenance.
    """

    def __init__(
        self,
        resolved: ResolvedConfig | Mapping[str, Any] | None = None,
    ) -> None:
        self._settings = _Settings(resolved)
        self.stash = Stash()
        self._touched: set[str] = set()
        super().__init__(
            self._settings.schema,
            {key: self._settings.get_entry(key) for key in self._settings},
        )

    def _canonical(self, key: str | Option[Any]) -> str:
        key = str(key)
        self._touched.add(key)
        return super()._canonical(key)

    def _apply_shortcut(self, flag: str, target: str, value: Any) -> None:
        """Apply a shortcut unless a higher-priority source set the target."""
        if not self[flag]:
            return
        rank = {
            "default": 0,
            "file": 1,
            "override": 2,
            "cli": 3,
            "programmatic": 4,
            "legacy": 5,
        }
        source = self.get_origin(flag)
        current = self.get_origin(target)
        if source and (
            current is None or rank.get(current.layer, 0) <= rank.get(source.layer, 0)
        ):
            self.set_value(target, value, origin=source)

    @overload
    def __getitem__(self, key: Option[T]) -> T: ...

    @overload
    def __getitem__(self, key: str) -> Any: ...

    def __getitem__(self, key: str | Option[Any]) -> Any:
        if not isinstance(key, (str, Option)):
            raise KeyError(key)
        entry = self._entries[self._canonical(key)]
        if entry.key in _OMIT_DEFAULTS and entry.origin.layer == "default":
            raise KeyError(key)
        return entry.value

    @overload
    def __setitem__(self, key: Option[T], value: T) -> None: ...

    @overload
    def __setitem__(self, key: str, value: Any) -> None: ...

    def __setitem__(self, key: str | Option[Any], value: Any) -> None:
        self.set_value(key, value, origin=Origin("legacy", "config"))

    def __delitem__(self, key: str) -> None:
        if key not in self:
            raise KeyError(key)
        del self._entries[self._canonical(key)]

    def __iter__(self) -> Iterator[str]:
        for key, entry in self._entries.items():
            if key in _OMIT_DEFAULTS and entry.origin.layer == "default":
                continue
            yield key
            if self.schema and (option := self.schema._get(key)):
                yield from option.aliases
                yield from option.deprecated_aliases

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def copy(self) -> dict[str, Any]:
        """Return a plain dictionary snapshot of this compatibility view."""
        return dict(self.items())

    @overload
    def set_value(
        self, key: Option[T], value: T, *, origin: Origin | None = None
    ) -> T: ...

    @overload
    def set_value(
        self, key: str, value: Any, *, origin: Origin | None = None
    ) -> Any: ...

    def set_value(
        self, key: str | Option[Any], value: Any, *, origin: Origin | None = None
    ) -> Any:
        """Set a legacy effective value without changing resolved settings."""
        canonical = self._canonical(key)
        previous = self._entries.get(canonical)
        if previous is None and self._settings.get_origin(canonical) is not None:
            previous = self._settings.get_entry(canonical)
            self._entries[canonical] = previous
        if previous is None:
            origin = origin or Origin("legacy", "config")
            self._entries[canonical] = ConfigEntry(canonical, value, origin)
        else:
            if origin is not None and previous.origin != origin:
                previous.shadowed.append(previous.origin)
                previous.origin = origin
            previous.value = value
        return value


class _Settings(_SchemaLookup, Mapping[str, Any]):
    """Read-only view of the original resolved settings snapshot."""

    def __init__(
        self, resolved: ResolvedConfig | Mapping[str, Any] | None = None
    ) -> None:
        if resolved is None or isinstance(resolved, Mapping):
            origin = Origin("legacy", "config")
            super().__init__(
                None,
                {
                    key: ConfigEntry(key, _clone_config_value(value), origin)
                    for key, value in (resolved or {}).items()
                },
            )
        else:
            entries = resolved.values.copy()
            entries.update(
                {
                    key: ConfigEntry(key, raw.value, raw.origin)
                    for key, raw in resolved.unknown.items()
                }
            )
            super().__init__(resolved.schema, entries)

    @overload
    def __getitem__(self, key: Option[T]) -> T: ...

    @overload
    def __getitem__(self, key: str) -> Any: ...

    def __getitem__(self, key: str | Option[Any]) -> Any:
        return self.get_value(key)

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)


def create_legacy_config(
    resolved: ResolvedConfig, *, pm: PluginManager | None = None
) -> Config:
    """Create the mutable compatibility adapter for resolved settings."""
    config = Config(resolved)
    extras: dict[str, Any] = {
        "root": resolved.root,
        "config": resolved.config_path,
        "command": resolved.command,
    }
    if pm is not None:
        extras["pm"] = pm
    config.update(extras)
    return config


def prepare_programmatic_invocation(
    raw_config: dict[str, Any],
    *,
    command: str,
    explicit_keys: set[str] | None = None,
) -> ConfigInvocation:
    """Prepare a configuration invocation from programmatic arguments."""
    api_values: dict[str, Any] = {}
    config_value = raw_config.get("config")
    if config_value is not None and not is_unset(config_value):
        if isinstance(config_value, (str, Path)):
            config_value = Path(config_value).resolve()
        else:
            msg = f"config must be str or Path, got {type(config_value)}"
            raise TypeError(msg)
    else:
        config_value = None

    for key, value in raw_config.items():
        if key in {"command", "config"}:
            continue
        if is_unset(value):
            continue
        if explicit_keys is not None and key not in explicit_keys:
            continue
        api_values[key] = value

    paths_values = api_values.get("paths")
    paths_list: list[Path] | None = None
    if paths_values is not None:
        if isinstance(paths_values, (str, Path)):
            paths_list = [Path(paths_values)]
        else:
            paths_list = [Path(p) for p in paths_values]

    invocation = discover_config(command, paths_list or [Path.cwd()], config_value)
    invocation.api_values = api_values
    if not invocation.explicit_config:
        invocation.fallback_paths = paths_list or []
    return invocation


def discover_config(
    command: str, paths: list[Path], path: Path | None, *, isolated: bool = False
) -> ConfigInvocation:
    """Discover the same project and TOML table for every entry point."""
    from _pytask.config.utils import find_project_root_and_config  # noqa: PLC0415

    explicit = path is not None and not isolated
    if isolated:
        path = None
        root = Path(os.path.commonpath(paths))
        if root.is_file():
            root = root.parent
    elif path is not None:
        path = path.resolve()
        root = path.parent
    else:
        root, path = find_project_root_and_config(paths)

    result = ConfigInvocation(
        command, root=root, file_path=path, explicit_config=explicit, no_config=isolated
    )
    if path is not None:
        result.file_values, meta = read_config_file(path)
        result.file_table = meta["table"]
    result.fallback_paths = paths if isolated else [root if explicit else Path.cwd()]
    return result


def build_bootstrap_state(ctx: click.Context) -> ConfigInvocation:
    """Create bootstrap state from the Click context's early parameters."""
    from _pytask.shared import parse_paths  # noqa: PLC0415

    no_config = bool(ctx.params.get("no_config", False))
    strict_config = bool(ctx.params.get("strict_config", False))

    raw_paths = ctx.params.get("paths")
    if raw_paths:
        if isinstance(raw_paths, (tuple, list)):
            paths = parse_paths([Path(p) for p in raw_paths])
        else:
            paths = parse_paths([Path(raw_paths)])
    else:
        paths = [Path.cwd()]

    config_value = ctx.params.get("config")
    if is_unset(config_value):
        config_value = None

    invocation = discover_config(
        _determine_command_key(ctx), paths, config_value, isolated=no_config
    )
    invocation.strict = strict_config
    ctx.meta["pytask_bootstrap"] = invocation
    return invocation


def make_invocation_from_click(
    ctx: click.Context, state: ConfigInvocation
) -> ConfigInvocation:
    """Build an invocation from a parsed Click context."""
    from click.core import ParameterSource  # noqa: PLC0415

    command = _determine_command_key(ctx)
    explicit: dict[str, Any] = {}
    cli_origins: dict[str, Origin] = {}
    params = {p.name: p for p in ctx.command.params}
    click_defaults: dict[str, Any] = {}
    for name, value in list(ctx.params.items()):
        if name in {"override", "strict_config", "no_config", "config"}:
            continue
        # Click 8.1 reports an omitted variadic argument as command-line input.
        if name == "paths" and not value:
            click_defaults[name] = value
            continue
        source = ctx.get_parameter_source(name)
        if source in {ParameterSource.COMMANDLINE, ParameterSource.ENVIRONMENT}:
            explicit[name] = value
            param = params.get(name)
            if source == ParameterSource.ENVIRONMENT:
                envvar = param.envvar if param and param.envvar else name
                cli_origins[name] = Origin(
                    "cli",
                    f"cli:{name}",
                    detail=f"environment variable {envvar}",
                )
            elif param is not None:
                cli_origins[name] = Origin(
                    "cli",
                    f"cli:{name}",
                    detail=param.get_error_hint(ctx),
                )
        elif source in {ParameterSource.DEFAULT, ParameterSource.DEFAULT_MAP}:
            click_defaults[name] = value

    if explicit.pop("very_verbose", False):
        explicit["verbose"] = 2
        cli_origins["verbose"] = Origin("cli", "cli:verbose", detail="-vv")

    overrides = ctx.params.pop("override", ()) or ()
    strict = bool(ctx.params.pop("strict_config", False)) or bool(state.strict)
    no_config = bool(ctx.params.pop("no_config", False))
    ctx.params.pop("config", None)

    return replace(
        state,
        command=command,
        cli_values=explicit,
        cli_origins=cli_origins,
        click_defaults=click_defaults,
        overrides=[str(o) for o in overrides],
        strict=strict,
        no_config=no_config,
    )


def _determine_command_key(ctx: click.Context) -> str:
    name = getattr(ctx.command, "name", None) or "build"
    parent = getattr(ctx, "parent", None)
    if name in {"accept", "reset", "clean"} and parent is not None:
        parent_name = getattr(parent.command, "name", None)
        if parent_name == "lock":
            return "lock"
    return name


def default_cli_invocation(command: str) -> ConfigInvocation:
    """Fallback invocation used when configure is called directly in tests."""
    return ConfigInvocation(command=command)
