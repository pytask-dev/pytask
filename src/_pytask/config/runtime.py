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
from _pytask.config.schema import OptionSpec
from _pytask.config.schema import Origin
from _pytask.config.schema import T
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


@dataclass
class RuntimeState:
    """Runtime-only state kept separate from resolved user settings."""

    plugin_states: dict[str, Any] = field(default_factory=dict)
    extras: dict[str, Any] = field(default_factory=dict)
    deleted: set[str] = field(default_factory=set)
    origins: dict[str, Origin] = field(default_factory=dict)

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
        self,
        resolved: ResolvedConfig | Mapping[str, Any] | None = None,
        *,
        runtime: RuntimeState | None = None,
    ) -> None:
        self._touched: set[str] = set()
        self._state = runtime or RuntimeState()
        self.resolved: ResolvedConfig | None = None
        self._schema: ConfigSchema | None = None
        if isinstance(resolved, Mapping):
            self._state.extras.update(resolved)
        elif resolved is not None:
            self.attach_resolved(resolved)

    def attach_resolved(self, resolved: ResolvedConfig) -> None:
        """Attach the resolved settings snapshot."""
        self.resolved = resolved
        self._schema = resolved.schema

    @property
    def schema(self) -> ConfigSchema | None:
        """Return the configuration schema, if any."""
        return self._schema

    def _touch(self, key: Any) -> None:
        if isinstance(key, str):
            self._touched.add(key)
            self._touched.add(key.rsplit(".", maxsplit=1)[-1])

    def _resolve(self, key: str) -> tuple[str, OptionSpec | None]:
        text = str(key)
        if self._schema is None:
            return text, None
        canonical, _, _ = self._schema.resolve_alias(text)
        return canonical, self._schema.get(canonical)

    def _is_omitted(self, canonical: str) -> bool:
        if canonical not in _OMIT_DEFAULTS or self.resolved is None:
            return False
        value = self.resolved.values.get(canonical)
        return value is not None and value.origin.layer == "default"

    def _read(
        self, key: str, *, include_omitted: bool
    ) -> tuple[bool, Any, str, OptionSpec | None]:
        canonical, spec = self._resolve(key)
        if canonical in self._state.deleted:
            return False, None, canonical, spec
        if canonical in self._state.extras:
            return True, self._state.extras[canonical], canonical, spec
        value = _MISSING
        if spec is not None:
            if include_omitted or not self._is_omitted(canonical):
                resolved_value = (
                    self.resolved.values.get(canonical)
                    if self.resolved is not None
                    else None
                )
                if resolved_value is not None:
                    value = resolved_value.value
        elif self.resolved is not None and canonical in self.resolved.unknown:
            value = self.resolved.unknown[canonical].value
        return (
            value is not _MISSING,
            None if value is _MISSING else value,
            canonical,
            spec,
        )

    @overload
    def get_value(self, key: OptionKey[T], default: Any = ...) -> T: ...

    @overload
    def get_value(self, key: str, default: Any = ...) -> Any: ...

    def get_value(self, key: str, default: Any = _MISSING) -> Any:
        """Return an isolated configuration value, resolving aliases."""
        self._touch(key)
        found, value, _, _ = self._read(key, include_omitted=True)
        if found:
            return _clone_config_value(value)
        if default is not _MISSING:
            return default
        msg = f"Configuration option {key!r} is not defined."
        raise KeyError(msg)

    def has_value(self, key: str) -> bool:
        """Return whether a configuration value exists."""
        self._touch(key)
        return self._read(key, include_omitted=True)[0]

    @overload
    def get_config_value(self, key: OptionKey[T]) -> ConfigValue[T]: ...

    @overload
    def get_config_value(self, key: str) -> ConfigValue[Any]: ...

    def get_config_value(self, key: str) -> ConfigValue[Any]:
        """Return an isolated value and provenance for a configuration key."""
        self._touch(key)
        found, value, canonical, spec = self._read(key, include_omitted=True)
        if not found:
            msg = f"Configuration option {key!r} is not defined."
            raise KeyError(msg)
        isolated = _clone_config_value(value)
        origin = self._state.origins.get(canonical)
        if spec is not None:
            base = (
                self.resolved.values.get(canonical)
                if self.resolved is not None
                else None
            )
            if origin is None:
                origin = base.origin if base is not None else Origin("legacy", "config")
            shadowed = list(base.shadowed) if base is not None else []
            if base is not None and origin != base.origin:
                shadowed.append(base.origin)
            return ConfigValue(
                key=canonical,
                value=isolated,
                origin=origin,
                shadowed=shadowed,
            )
        if self.resolved is not None and canonical in self.resolved.unknown:
            base_origin = self.resolved.unknown[canonical].origin
        else:
            base_origin = Origin("legacy", "config")
        return ConfigValue(
            key=canonical,
            value=isolated,
            origin=origin or base_origin,
        )

    def get_origin(self, key: str) -> Origin | None:
        """Return the origin for a key, or None when absent."""
        try:
            return self.get_config_value(key).origin
        except KeyError:
            return None


class Config(_SchemaLookup, MutableMapping[str, Any]):
    """Mutable compatibility view of resolved settings plus runtime overrides.

    ``resolved.values`` is the immutable snapshot of original settings and
    provenance. Legacy hook mutations live in ``runtime.extras`` with
    ``runtime.deleted`` tombstones; they never alter the snapshot or duplicate
    declared aliases.
    """

    @property
    def runtime(self) -> RuntimeState:
        """Return runtime-only state separate from resolved user settings."""
        return self._state

    @property
    def origins(self) -> dict[str, Origin]:
        """Return effective canonical origins."""
        origins = (
            {key: value.origin for key, value in self.resolved.values.items()}
            if self.resolved is not None
            else {}
        )
        origins.update(self._state.origins)
        for key in self._state.deleted:
            origins.pop(key, None)
        return origins

    def __getitem__(self, key: str) -> Any:
        if not isinstance(key, str):
            raise KeyError(key)
        self._touch(key)
        found, value, canonical, _ = self._read(key, include_omitted=False)
        if not found:
            raise KeyError(key)
        if canonical in self._state.extras:
            return value
        isolated = _clone_config_value(value)
        if isolated is not value:
            self._state.extras[canonical] = isolated
        return isolated

    def __setitem__(self, key: str, value: Any) -> None:
        self._touch(key)
        canonical, _ = self._resolve(key)
        self._state.deleted.discard(canonical)
        self._state.extras[canonical] = value
        self._state.origins[canonical] = Origin("legacy", "config")

    def __delitem__(self, key: str) -> None:
        if not isinstance(key, str):
            raise KeyError(key)
        self._touch(key)
        canonical, _ = self._resolve(key)
        if not self._read(key, include_omitted=False)[0]:
            raise KeyError(key)
        self._state.extras.pop(canonical, None)
        self._state.origins.pop(canonical, None)
        self._state.deleted.add(canonical)

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        self._touch(key)
        return self._read(key, include_omitted=False)[0]

    def __iter__(self) -> Iterator[str]:
        seen: set[str] = set()
        deleted = self._state.deleted
        extras = self._state.extras
        if self.resolved is not None:
            for key in self.resolved.values:
                if key in deleted or (key not in extras and self._is_omitted(key)):
                    continue
                seen.add(key)
                yield key
                spec = self._schema.get(key) if self._schema is not None else None
                for alias in spec.aliases if spec is not None else ():
                    if alias not in seen:
                        seen.add(alias)
                        yield alias
            for key in self.resolved.unknown:
                if key not in deleted and key not in seen:
                    seen.add(key)
                    yield key
        for key in extras:
            if key not in deleted and key not in seen:
                seen.add(key)
                yield key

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
        self._touch(key)
        target, _ = self._resolve(key)
        self._state.deleted.discard(target)
        self._state.extras[target] = value
        if origin is not None:
            self._state.origins[target] = origin
        elif target not in self._state.origins and not self._has_resolved(target):
            self._state.origins[target] = Origin("legacy", "config")
        return value

    def _has_resolved(self, target: str) -> bool:
        if self.resolved is None:
            return False
        return target in self.resolved.values or target in self.resolved.unknown

    def for_plugin(self, namespace: str) -> PluginConfigView:
        """Return a schema-aware mutable view scoped to a plugin namespace."""
        return PluginConfigView(self, namespace)

    def set_plugin_state(self, namespace: str, state: Any) -> None:
        """Store derived runtime state for a plugin namespace."""
        self._state.set_plugin_state(namespace, state)

    def get_plugin_state(self, namespace: str, default: Any = _MISSING) -> Any:
        """Return plugin runtime state or a default."""
        return self._state.get_plugin_state(namespace, default)

    def has_plugin_state(self, namespace: str) -> bool:
        """Return whether a plugin registered runtime state."""
        return self._state.has_plugin_state(namespace)


LegacyConfigDict = Config


class Settings(_SchemaLookup, Mapping[str, Any]):
    """Read-only view of the original resolved settings snapshot."""

    def __getitem__(self, key: str) -> Any:
        found, value, _, _ = self._read(key, include_omitted=True)
        if not found:
            raise KeyError(key)
        return _clone_config_value(value)

    def __iter__(self) -> Iterator[str]:
        if self.resolved is not None:
            yield from self.resolved.values
            yield from self.resolved.unknown
        else:
            yield from self._state.extras

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def for_plugin(self, namespace: str) -> PluginSettingsView:
        """Return a read-only view scoped to a plugin namespace."""
        return PluginSettingsView(self, namespace)


class PluginConfigView:
    """Read/write view of one plugin's configuration namespace."""

    def __init__(self, config: Config, namespace: str) -> None:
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

    def set_state(self, state: Any) -> None:
        """Store derived runtime state for this plugin."""
        self._config.set_plugin_state(self.namespace, state)

    def get_state(self, default: Any = _MISSING) -> Any:
        """Return derived runtime state for this plugin."""
        return self._config.get_plugin_state(self.namespace, default)

    def has_state(self) -> bool:
        """Return whether this plugin registered runtime state."""
        return self._config.has_plugin_state(self.namespace)


class PluginSettingsView:
    """Read-only view of one plugin namespace in the resolved snapshot."""

    def __init__(self, settings: Settings, namespace: str) -> None:
        self._settings = settings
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
        """Return an isolated plugin option value."""
        return self._settings.get_value(self._key(key), default)

    def has_value(self, key: str) -> bool:
        """Return whether a plugin option exists in the snapshot."""
        return self._settings.has_value(self._key(key))

    @overload
    def get_config_value(self, key: OptionKey[T]) -> ConfigValue[T]: ...

    @overload
    def get_config_value(self, key: str) -> ConfigValue[Any]: ...

    def get_config_value(self, key: str) -> ConfigValue[Any]:
        """Return a plugin option snapshot with provenance."""
        return self._settings.get_config_value(self._key(key))

    def get_origin(self, key: str) -> Origin | None:
        """Return the original provenance of a plugin option."""
        return self._settings.get_origin(self._key(key))

    def values(self) -> dict[str, Any]:
        """Return original snapshot values for this namespace."""
        schema = self._settings.schema
        if schema is None:
            return {}
        return {
            spec.key[len(self._prefix) :]: self._settings.get_value(spec.key)
            for spec in schema.specs()
            if spec.key.startswith(self._prefix)
        }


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
    config.runtime.extras.update(extras)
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
