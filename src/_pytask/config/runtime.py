"""Runtime state shared between Click parsing and configuration resolution."""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import MutableMapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import overload

from _pytask.config.resolver import resolve_config
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import ConfigValue
from _pytask.config.schema import OptionKey
from _pytask.config.schema import Origin
from _pytask.config.schema import T
from _pytask.config.schema import _clone_config_value
from _pytask.config.schema import read_config_file

if TYPE_CHECKING:
    import click
    from pluggy import PluginManager

    from _pytask.config.resolver import ResolvedConfig


__all__ = [
    "Config",
    "ConfigInvocation",
    "LegacyConfigDict",
    "PluginConfigView",
    "PluginSettingsView",
    "RuntimeState",
    "Settings",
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


def set_active_invocation(invocation: ConfigInvocation | None) -> Any:
    """Set the active invocation and return a reset token."""
    return _ACTIVE_INVOCATION.set(invocation)


def reset_active_invocation(token: Any) -> None:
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


@dataclass
class RuntimeState:
    """Runtime-only state kept separate from resolved user settings."""

    plugin_states: dict[str, Any] = field(default_factory=dict)

    def set_plugin_state(self, namespace: str, state: Any) -> None:
        """Store derived runtime state for a plugin namespace."""
        self.plugin_states[namespace] = state

    def get_plugin_state(self, namespace: str, default: Any = _MISSING) -> Any:
        """Return plugin runtime state or a default."""
        if namespace in self.plugin_states:
            return self.plugin_states[namespace]
        if default is not _MISSING:
            return default
        msg = f"No runtime state registered for plugin {namespace!r}."
        raise KeyError(msg)

    def has_plugin_state(self, namespace: str) -> bool:
        """Return whether a plugin registered runtime state."""
        return namespace in self.plugin_states


class _SchemaLookup:
    """Shared schema-aware, read-only configuration lookup."""

    def __init__(
        self, schema: ConfigSchema | None, entries: dict[str, ConfigValue[Any]]
    ) -> None:
        self.schema = schema
        self._entries = entries

    def _canonical(self, key: str) -> str:
        return self.schema.resolve_alias(key)[0] if self.schema else str(key)

    @overload
    def get_value(self, key: OptionKey[T], default: Any = ...) -> T: ...

    @overload
    def get_value(self, key: str, default: Any = ...) -> Any: ...

    def get_value(self, key: str, default: Any = _MISSING) -> Any:
        """Return an isolated configuration value, resolving aliases."""
        entry = self._entries.get(self._canonical(key))
        if entry is not None:
            return _clone_config_value(entry.value)
        if default is not _MISSING:
            return default
        msg = f"Configuration option {key!r} is not defined."
        raise KeyError(msg)

    def has_value(self, key: str) -> bool:
        """Return whether a configuration value exists."""
        return self._canonical(key) in self._entries

    @overload
    def get_config_value(self, key: OptionKey[T]) -> ConfigValue[T]: ...

    @overload
    def get_config_value(self, key: str) -> ConfigValue[Any]: ...

    def get_config_value(self, key: str) -> ConfigValue[Any]:
        """Return an isolated value and provenance for a configuration key."""
        entry = self._entries[self._canonical(key)]
        return ConfigValue(
            entry.key,
            _clone_config_value(entry.value),
            entry.origin,
            list(entry.shadowed),
        )

    def get_origin(self, key: str) -> Origin | None:
        """Return the origin for a key, or None when absent."""
        entry = self._entries.get(self._canonical(key))
        return entry.origin if entry else None


class Config(_SchemaLookup, MutableMapping[str, Any]):
    """Mutable hook configuration with one entry per canonical key."""

    def __init__(
        self,
        resolved: ResolvedConfig | Mapping[str, Any] | None = None,
        *,
        runtime: RuntimeState | None = None,
    ) -> None:
        self.settings = Settings(resolved)
        self.runtime = runtime or RuntimeState()
        self._touched: set[str] = set()
        super().__init__(
            self.settings.schema,
            {key: self.settings.get_config_value(key) for key in self.settings},
        )

    def _canonical(self, key: str) -> str:
        self._touched.add(key)
        self._touched.add(key.rsplit(".", maxsplit=1)[-1])
        return super()._canonical(key)

    @property
    def origins(self) -> dict[str, Origin]:
        """Return effective canonical origins."""
        return {key: entry.origin for key, entry in self._entries.items()}

    def __getitem__(self, key: str) -> Any:
        if not isinstance(key, str):
            raise KeyError(key)
        entry = self._entries[self._canonical(key)]
        if entry.key in _OMIT_DEFAULTS and entry.origin.layer == "default":
            raise KeyError(key)
        return entry.value

    def __setitem__(self, key: str, value: Any) -> None:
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
            if self.schema and (spec := self.schema.get(key)):
                yield from spec.aliases

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def __repr__(self) -> str:
        return repr(dict(self.items()))

    def copy(self) -> dict[str, Any]:
        """Return a plain dictionary snapshot of this compatibility view."""
        return dict(self.items())

    @overload
    def set_value(
        self, key: OptionKey[T], value: T, *, origin: Origin | None = None
    ) -> T: ...

    @overload
    def set_value(
        self, key: str, value: Any, *, origin: Origin | None = None
    ) -> Any: ...

    def set_value(self, key: str, value: Any, *, origin: Origin | None = None) -> Any:
        """Set a legacy effective value without changing resolved settings."""
        canonical = self._canonical(key)
        previous = self._entries.get(canonical)
        if previous is None and self.settings.has_value(canonical):
            previous = self.settings.get_config_value(canonical)
            self._entries[canonical] = previous
        if previous is None:
            origin = origin or Origin("legacy", "config")
            self._entries[canonical] = ConfigValue(canonical, value, origin)
        else:
            if origin is not None and previous.origin != origin:
                previous.shadowed.append(previous.origin)
                previous.origin = origin
            previous.value = value
        return value

    def for_plugin(self, namespace: str) -> PluginConfigView:
        """Return a schema-aware mutable view scoped to a plugin namespace."""
        return PluginConfigView(self, namespace)

    def set_plugin_state(self, namespace: str, state: Any) -> None:
        """Store derived runtime state for a plugin namespace."""
        self.runtime.set_plugin_state(namespace, state)

    def get_plugin_state(self, namespace: str, default: Any = _MISSING) -> Any:
        """Return plugin runtime state or a default."""
        return self.runtime.get_plugin_state(namespace, default)

    def has_plugin_state(self, namespace: str) -> bool:
        """Return whether a plugin registered runtime state."""
        return self.runtime.has_plugin_state(namespace)


LegacyConfigDict = Config


class Settings(_SchemaLookup, Mapping[str, Any]):
    """Read-only view of the original resolved settings snapshot."""

    def __init__(
        self, resolved: ResolvedConfig | Mapping[str, Any] | None = None
    ) -> None:
        if resolved is None or isinstance(resolved, Mapping):
            origin = Origin("legacy", "config")
            super().__init__(
                None,
                {
                    key: ConfigValue(key, _clone_config_value(value), origin)
                    for key, value in (resolved or {}).items()
                },
            )
        else:
            entries = resolved.values.copy()
            entries.update(
                {
                    key: ConfigValue(key, raw.value, raw.origin)
                    for key, raw in resolved.unknown.items()
                }
            )
            super().__init__(resolved.schema, entries)

    def __getitem__(self, key: str) -> Any:
        return self.get_value(key)

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def for_plugin(self, namespace: str) -> PluginSettingsView:
        """Return a read-only view scoped to a plugin namespace."""
        return PluginSettingsView(self, namespace)


class PluginSettingsView:
    """Read-only view of one plugin's configuration namespace."""

    def __init__(self, config: _SchemaLookup, namespace: str) -> None:
        self._config = config
        self.namespace = namespace
        self._prefix = f"plugins.{namespace}."

    def _key(self, key: str) -> str:
        text = str(key)
        return text if text.startswith("plugins.") else f"{self._prefix}{text}"

    @overload
    def get_value(self, key: OptionKey[T], default: Any = ...) -> T: ...

    @overload
    def get_value(self, key: str, default: Any = ...) -> Any: ...

    def get_value(self, key: str, default: Any = _MISSING) -> Any:
        """Return a plugin option value, resolving aliases."""
        return self._config.get_value(self._key(key), default)

    def has_value(self, key: str) -> bool:
        """Return whether a plugin option exists."""
        return self._config.has_value(self._key(key))

    @overload
    def get_config_value(self, key: OptionKey[T]) -> ConfigValue[T]: ...

    @overload
    def get_config_value(self, key: str) -> ConfigValue[Any]: ...

    def get_config_value(self, key: str) -> ConfigValue[Any]:
        """Return a plugin option value with provenance."""
        return self._config.get_config_value(self._key(key))

    def get_origin(self, key: str) -> Origin | None:
        """Return the provenance of a plugin option."""
        return self._config.get_origin(self._key(key))

    def values(self) -> dict[str, Any]:
        """Return the currently registered options for this namespace."""
        schema = self._config.schema
        if schema is None:
            return {}
        return {
            spec.key[len(self._prefix) :]: self._config.get_value(spec.key)
            for spec in schema.specs()
            if spec.key.startswith(self._prefix)
        }


class PluginConfigView(PluginSettingsView):
    """Plugin settings with mutable runtime state."""

    _config: Config

    def __init__(self, config: Config, namespace: str) -> None:
        super().__init__(config, namespace)

    @overload
    def set_value(
        self, key: OptionKey[T], value: T, *, origin: Origin | None = None
    ) -> T: ...

    @overload
    def set_value(
        self, key: str, value: Any, *, origin: Origin | None = None
    ) -> Any: ...

    def set_value(self, key: str, value: Any, *, origin: Origin | None = None) -> Any:
        """Set a plugin option value by short or canonical name."""
        return self._config.set_value(self._key(key), value, origin=origin)

    def set_state(self, state: Any) -> None:
        """Store derived runtime state for this plugin."""
        self._config.set_plugin_state(self.namespace, state)

    def get_state(self, default: Any = _MISSING) -> Any:
        """Return derived runtime state for this plugin."""
        return self._config.get_plugin_state(self.namespace, default)

    def has_state(self) -> bool:
        """Return whether this plugin registered runtime state."""
        return self._config.has_plugin_state(self.namespace)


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


def prepare_programmatic_invocation(  # noqa: C901, PLR0912
    raw_config: dict[str, Any],
    *,
    command: str,
    explicit_keys: set[str] | None = None,
) -> ConfigInvocation:
    """Prepare a configuration invocation from programmatic arguments."""
    from _pytask.config.utils import find_project_root_and_config  # noqa: PLC0415

    api_values: dict[str, Any] = {}
    config_value = raw_config.get("config")
    if config_value is not None and not _is_unset(config_value):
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
        if _is_unset(value):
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

    explicit_config = config_value is not None
    if config_value is not None:
        file_values, meta = read_config_file(config_value)
        root = config_value.parent
        file_path = config_value
        file_table = meta["table"]
        fallback_paths = [root]
    else:
        discovery_paths = paths_list or [Path.cwd()]
        root, file_path = find_project_root_and_config(discovery_paths)
        if file_path is not None:
            file_values, meta = read_config_file(file_path)
            file_table = meta["table"]
        else:
            file_values, file_table = {}, None
        fallback_paths = paths_list if paths_list is not None else []

    return ConfigInvocation(
        command=command,
        api_values=api_values,
        file_values=file_values,
        file_path=file_path,
        file_table=file_table,
        root=root,
        fallback_paths=fallback_paths,
        explicit_config=explicit_config,
    )


def _resolve_with_invocation(
    pm: PluginManager | None,
    invocation: ConfigInvocation,
    schema: ConfigSchema | None,
) -> ResolvedConfig:
    from _pytask.config.setup import build_schema  # noqa: PLC0415

    if schema is None:
        assert pm is not None
        schema = build_schema(pm)
    return resolve_config(
        schema,
        command=invocation.command,
        file_values=invocation.file_values,
        file_path=invocation.file_path,
        file_table=invocation.file_table,
        cli_values=invocation.cli_values,
        api_values=invocation.api_values,
        overrides=invocation.overrides,
        command_paths=None,
        strict=invocation.strict,
        root=invocation.root,
        fallback_paths=invocation.fallback_paths,
    )


def resolve_invocation(
    pm: PluginManager, invocation: ConfigInvocation, schema: ConfigSchema
) -> ResolvedConfig:
    """Resolve an invocation with a plugin manager and schema."""
    return _resolve_with_invocation(pm, invocation, schema)


def _is_unset(value: Any) -> bool:
    from _pytask.config.schema import is_unset  # noqa: PLC0415

    return is_unset(value)


def build_bootstrap_state(ctx: click.Context) -> dict[str, Any]:
    """Create bootstrap state from the Click context's early parameters."""
    from _pytask.config.utils import find_project_root_and_config  # noqa: PLC0415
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
    if _is_unset(config_value):
        config_value = None

    if no_config:
        file_path = None
        file_values = {}
        file_table = None
        root = (
            Path(__import__("os").path.commonpath([str(p) for p in paths]))
            if paths
            else Path.cwd()
        )
        if root.is_file():
            root = root.parent
        explicit_config = False
        fallback_paths = paths or [Path.cwd()]
    elif config_value is not None:
        file_path = Path(config_value).resolve()
        file_values, meta = read_config_file(file_path)
        file_table = meta["table"]
        root = file_path.parent
        explicit_config = True
        fallback_paths = [root]
    else:
        root, file_path = find_project_root_and_config(paths)
        if file_path is not None:
            file_values, meta = read_config_file(file_path)
            file_table = meta["table"]
        else:
            file_values, file_table = {}, None
        explicit_config = False
        fallback_paths = [Path.cwd()]

    state = {
        "root": root,
        "config_path": file_path,
        "file_values": file_values,
        "file_table": file_table,
        "explicit_config": explicit_config,
        "no_config": no_config,
        "strict_config": strict_config,
        "fallback_paths": fallback_paths,
    }
    ctx.meta["pytask_bootstrap"] = state
    return state


def make_invocation_from_click(
    ctx: click.Context, state: dict[str, Any]
) -> ConfigInvocation:
    """Build an invocation from a parsed Click context."""
    from click.core import ParameterSource  # noqa: PLC0415

    command = _determine_command_key(ctx)
    explicit: dict[str, Any] = {}
    for name, value in list(ctx.params.items()):
        if name in {"override", "strict_config", "no_config", "config"}:
            continue
        # Click 8.1 reports an omitted variadic argument as command-line input.
        if name == "paths" and not value:
            continue
        source = ctx.get_parameter_source(name)
        if source in {ParameterSource.COMMANDLINE, ParameterSource.ENVIRONMENT}:
            explicit[name] = value

    if explicit.pop("very_verbose", False):
        explicit["verbose"] = 2

    overrides = ctx.params.pop("override", ()) or ()
    strict = bool(ctx.params.pop("strict_config", False)) or bool(
        state.get("strict_config", False)
    )
    no_config = bool(ctx.params.pop("no_config", False))
    ctx.params.pop("config", None)

    return ConfigInvocation(
        command=command,
        cli_values=explicit,
        file_values=state.get("file_values") or {},
        file_path=state.get("config_path"),
        file_table=state.get("file_table"),
        root=state.get("root"),
        overrides=[str(o) for o in overrides],
        strict=strict,
        no_config=no_config,
        fallback_paths=state.get("fallback_paths"),
        explicit_config=bool(state.get("explicit_config", False)),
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
