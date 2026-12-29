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

from _pytask.config.resolver import RawEntry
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
    "ConfigInvocation",
    "LegacyConfigDict",
    "PluginConfigView",
    "RuntimeState",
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
    extras: dict[str, Any] = field(default_factory=dict)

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


class LegacyConfigDict(MutableMapping[str, Any]):
    """Thin mutable adapter over resolved settings and runtime state.

    Canonical schema values live only in ``ResolvedConfig.values``. Legacy
    flat aliases are translated to their canonical key on access and are
    never stored as duplicate authoritative values.
    """

    def __init__(
        self,
        resolved: ResolvedConfig | Mapping[str, Any] | None = None,
        *,
        runtime: RuntimeState | None = None,
    ) -> None:
        self._touched: set[str] = set()
        self._unknown_candidates: set[str] = set()
        self.runtime = runtime or RuntimeState()
        self.resolved: ResolvedConfig | None = None
        self._schema: ConfigSchema | None = None
        if isinstance(resolved, Mapping):
            self.runtime.extras.update(resolved)
        elif resolved is not None:
            self.attach_resolved(resolved)
        elif resolved is None:
            self.resolved = None

    def attach_resolved(self, resolved: ResolvedConfig) -> None:
        """Attach the resolved settings that back this adapter."""
        self.resolved = resolved
        self._schema = resolved.schema

    @property
    def origins(self) -> dict[str, Origin]:
        """Return a read-only view of canonical origins by key."""
        if self.resolved is None:
            return {}
        return {
            key: config_value.origin
            for key, config_value in self.resolved.values.items()
        }

    @property
    def schema(self) -> ConfigSchema | None:
        """Return the schema attached to this configuration, if any."""
        return self._schema

    def _touch(self, key: Any) -> None:
        if isinstance(key, str):
            self._touched.add(str(key))
            self._touched.add(str(key).split(".")[-1])

    def _resolve(self, key: Any) -> tuple[str | None, OptionSpec | None]:
        if not isinstance(key, str):
            return None, None
        key_text = str(key)
        if self._schema is None:
            return key_text, None
        canonical, _, _ = self._schema.resolve_alias(key_text)
        spec = self._schema.get(canonical)
        if spec is not None:
            return spec.key, spec
        return None, None

    def _keys_for_spec(self, spec: OptionSpec) -> tuple[str, ...]:
        return (spec.key, *spec.aliases)

    def _is_omitted_default(self, canonical: str) -> bool:
        if self.resolved is None or canonical not in _OMIT_DEFAULTS:
            return False
        config_value = self.resolved.values.get(canonical)
        return config_value is not None and config_value.origin.layer == "default"

    def __getitem__(self, key: str) -> Any:
        self._touch(key)
        if self.resolved is not None:
            canonical, spec = self._resolve(key)
            if spec is not None and canonical is not None:
                if self._is_omitted_default(canonical):
                    raise KeyError(key)
                config_value = self.resolved.values.get(canonical)
                if config_value is None:
                    raise KeyError(key)
                return config_value.value
            key_text = str(key)
            if key_text in self.resolved.unknown:
                return self.resolved.unknown[key_text].value
        key_text = str(key)
        if key_text in self.runtime.extras:
            return self.runtime.extras[key_text]
        raise KeyError(key)

    def __setitem__(self, key: str, value: Any) -> None:
        self._touch(key)
        key_text = str(key)
        if self.resolved is not None:
            canonical, spec = self._resolve(key)
            if spec is not None and canonical is not None:
                existing = self.resolved.values.get(canonical)
                origin = Origin("legacy", "config")
                shadowed = list(existing.shadowed) if existing is not None else []
                self.resolved.values[canonical] = ConfigValue(
                    key=canonical,
                    value=value,
                    origin=origin,
                    shadowed=shadowed,
                )
                return
            if key_text in self.resolved.unknown:
                existing_entry = self.resolved.unknown[key_text]
                self.resolved.unknown[key_text] = RawEntry(
                    key=key_text,
                    value=value,
                    origin=existing_entry.origin,
                    base_dir=existing_entry.base_dir,
                )
                return
        self.runtime.extras[key_text] = value

    def __delitem__(self, key: str) -> None:
        self._touch(key)
        key_text = str(key)
        if self.resolved is not None:
            canonical, spec = self._resolve(key)
            if spec is not None and canonical is not None:
                if canonical in self.resolved.values and not self._is_omitted_default(
                    canonical
                ):
                    del self.resolved.values[canonical]
                    return
                raise KeyError(key)
            if key_text in self.resolved.unknown:
                del self.resolved.unknown[key_text]
                return
        if key_text in self.runtime.extras:
            del self.runtime.extras[key_text]
            return
        raise KeyError(key)

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        self._touch(key)
        if self.resolved is not None:
            canonical, spec = self._resolve(key)
            if spec is not None and canonical is not None:
                return (
                    canonical in self.resolved.values
                    and not self._is_omitted_default(canonical)
                )
            if key in self.resolved.unknown:
                return True
        return key in self.runtime.extras

    def __iter__(self) -> Iterator[str]:  # noqa: C901
        seen: set[str] = set()
        if self.resolved is not None:
            for key in self.resolved.values:
                if not self._is_omitted_default(key) and key not in seen:
                    seen.add(key)
                    yield key
                if self._is_omitted_default(key):
                    continue
                spec = self._schema.get(key) if self._schema is not None else None
                if spec is not None:
                    for alias in spec.aliases:
                        if alias not in seen:
                            seen.add(alias)
                            yield alias
            for key in self.resolved.unknown:
                if key not in seen:
                    seen.add(key)
                    yield key
        for key in self.runtime.extras:
            if key not in seen:
                seen.add(key)
                yield key

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def __getattr__(self, name: str) -> Any:
        if name == "origins":
            return self.origins
        raise AttributeError(name)

    def __repr__(self) -> str:
        return repr(dict(self.items()))

    def copy(self) -> dict[str, Any]:
        """Return a plain dictionary snapshot of the compatibility view."""
        return dict(self.items())

    def get(self, key: object, default: Any = None) -> Any:
        self._touch(key)
        if not isinstance(key, str):
            return default
        try:
            return self[key]
        except KeyError:
            return default

    def setdefault(self, key: str, default: Any = None) -> Any:
        if key in self:
            return self[key]
        self[key] = default
        return default

    def pop(self, key: str, *args: Any) -> Any:
        if len(args) > 1:
            msg = f"pop expected at most 2 arguments, got {len(args) + 1}"
            raise TypeError(msg)
        has_default = len(args) == 1
        try:
            value = self[key]
        except KeyError:
            if has_default:
                return args[0]
            raise
        del self[key]
        return value

    def update(self, *args: Any, **kwargs: Any) -> None:
        if args:
            other = args[0]
            items = other.items() if isinstance(other, Mapping) else other
            for key, value in items:
                self[key] = value
        for key, value in kwargs.items():
            self[key] = value

    # -- schema-aware accessors ------------------------------------------------

    def _lookup_schema_value(self, key: str) -> tuple[bool, Any]:
        """Look up a value in canonical settings, unknown keys or runtime extras."""
        self._touch(key)
        if self.resolved is not None:
            canonical, spec = self._resolve(key)
            if spec is not None and canonical is not None:
                config_value = self.resolved.values.get(canonical)
                if config_value is not None:
                    return True, config_value.value
            key_text = str(key)
            if key_text in self.resolved.unknown:
                return True, self.resolved.unknown[key_text].value
        key_text = str(key)
        if key_text in self.runtime.extras:
            return True, self.runtime.extras[key_text]
        return False, None

    @overload
    def get_value(self, key: OptionKey[T], default: Any = ...) -> T: ...

    @overload
    def get_value(self, key: str, default: Any = ...) -> Any: ...

    def get_value(self, key: str, default: Any = _MISSING) -> Any:
        """Return a resolved value, resolving aliases to canonical keys."""
        found, value = self._lookup_schema_value(key)
        if found:
            return value
        if default is not _MISSING:
            return default
        msg = f"Configuration option {key!r} is not defined."
        raise KeyError(msg)

    def has_value(self, key: str) -> bool:
        """Return whether a configuration value exists."""
        found, _ = self._lookup_schema_value(key)
        return found

    @overload
    def get_config_value(self, key: OptionKey[T]) -> ConfigValue[T]: ...

    @overload
    def get_config_value(self, key: str) -> ConfigValue[Any]: ...

    def get_config_value(self, key: str) -> ConfigValue[Any]:
        """Return the value and provenance for a configuration key."""
        found, value = self._lookup_schema_value(key)
        if not found:
            msg = f"Configuration option {key!r} is not defined."
            raise KeyError(msg)
        if self.resolved is not None:
            canonical, spec = self._resolve(key)
            if spec is not None and canonical is not None:
                config_value = self.resolved.values.get(canonical)
                if config_value is not None:
                    return ConfigValue(
                        key=canonical,
                        value=value,
                        origin=config_value.origin,
                        shadowed=list(config_value.shadowed),
                    )
            key_text = str(key)
            entry = self.resolved.unknown.get(key_text)
            if entry is not None:
                return ConfigValue(key=key_text, value=value, origin=entry.origin)
        return ConfigValue(
            key=str(key),
            value=value,
            origin=Origin("legacy", "config"),
        )

    def get_origin(self, key: str) -> Origin | None:
        """Return the origin for a key, or None when the key is unknown."""
        try:
            return self.get_config_value(key).origin
        except KeyError:
            return None

    @overload
    def set_value(
        self, key: OptionKey[T], value: T, *, origin: Origin | None = None
    ) -> T: ...

    @overload
    def set_value(
        self, key: str, value: Any, *, origin: Origin | None = None
    ) -> Any: ...

    def set_value(self, key: str, value: Any, *, origin: Origin | None = None) -> Any:
        """Set a value by canonical key or alias without duplicate alias storage."""
        self._touch(key)
        key_text = str(key)
        if self.resolved is not None:
            canonical, spec = self._resolve(key)
            if spec is not None and canonical is not None:
                existing = self.resolved.values.get(canonical)
                chosen_origin = origin
                if chosen_origin is None:
                    chosen_origin = (
                        existing.origin
                        if existing is not None
                        else Origin("legacy", "config")
                    )
                shadowed = list(existing.shadowed) if existing is not None else []
                self.resolved.values[canonical] = ConfigValue(
                    key=canonical,
                    value=value,
                    origin=chosen_origin,
                    shadowed=shadowed,
                )
                return value
            if key_text in self.resolved.unknown:
                existing_entry = self.resolved.unknown[key_text]
                self.resolved.unknown[key_text] = RawEntry(
                    key=key_text,
                    value=value,
                    origin=origin or existing_entry.origin,
                    base_dir=existing_entry.base_dir,
                )
                return value
        self.runtime.extras[key_text] = value
        return value

    def for_plugin(self, namespace: str) -> PluginConfigView:
        """Return a schema-aware view scoped to a plugin namespace."""
        return PluginConfigView(self, namespace)

    # -- plugin-local runtime state -------------------------------------------

    def set_plugin_state(self, namespace: str, state: Any) -> None:
        """Store derived runtime state for a plugin namespace."""
        self.runtime.set_plugin_state(namespace, state)

    def get_plugin_state(self, namespace: str, default: Any = _MISSING) -> Any:
        """Return plugin runtime state or a default."""
        return self.runtime.get_plugin_state(namespace, default)

    def has_plugin_state(self, namespace: str) -> bool:
        """Return whether a plugin registered runtime state."""
        return self.runtime.has_plugin_state(namespace)


class PluginConfigView:
    """Read/write view of one plugin's configuration namespace."""

    def __init__(self, config: LegacyConfigDict, namespace: str) -> None:
        self._config = config
        self.namespace = namespace
        self._prefix = f"plugins.{namespace}."

    def _key(self, key: str) -> str:
        key_text = str(key)
        if key_text.startswith("plugins."):
            return key_text
        return f"{self._prefix}{key_text}"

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
        schema = self._config._schema
        if schema is None:
            return {}
        result: dict[str, Any] = {}
        for spec in schema.specs():
            if spec.key.startswith(self._prefix):
                short_key = spec.key[len(self._prefix) :]
                result[short_key] = self._config.get_value(spec.key)
        return result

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
) -> LegacyConfigDict:
    """Create the compatibility adapter for resolved settings and runtime state."""
    config = LegacyConfigDict(resolved)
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
