"""Runtime state shared between Click parsing and configuration resolution."""

from __future__ import annotations

import contextvars
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from _pytask.config.resolver import resolve_config
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import ConfigValue
from _pytask.config.schema import Origin
from _pytask.config.schema import read_config_file

if TYPE_CHECKING:
    import click
    from pluggy import PluginManager

    from _pytask.config.resolver import ResolvedConfig


__all__ = [
    "ConfigInvocation",
    "LegacyConfigDict",
    "PluginConfigView",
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


class LegacyConfigDict(dict):
    """Dict-compatible configuration with schema-aware accessors and provenance."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._touched: set[str] = set()
        self._schema: ConfigSchema | None = None
        self._plugin_states: dict[str, Any] = {}
        self.origins: dict[str, Any] = {}
        self.resolved: ResolvedConfig | None = None
        self._unknown_candidates: set[str] = set()

    def attach_resolved(self, resolved: ResolvedConfig) -> None:
        """Attach the resolved configuration and schema to this mapping."""
        self.resolved = resolved
        self._schema = resolved.schema
        self.origins = {
            key: config_value.origin for key, config_value in resolved.values.items()
        }

    def _touch(self, key: Any) -> None:
        if isinstance(key, str):
            self._touched.add(key)
            self._touched.add(key.split(".")[-1])

    def _canonical_key(self, key: str) -> str:
        if self._schema is None:
            return key
        canonical, _, _ = self._schema.resolve_alias(key)
        return canonical

    def _sync_aliases(self, key: Any, value: Any) -> None:
        if self._schema is None or not isinstance(key, str):
            return
        canonical = self._canonical_key(key)
        spec = self._schema.get(canonical)
        if spec is None:
            return
        for alias_key in (canonical, *spec.aliases):
            if alias_key != key:
                super().__setitem__(alias_key, value)

    def __getitem__(self, key: Any) -> Any:
        self._touch(key)
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        self._touch(key)
        return super().__contains__(key)

    def get(self, key: Any, default: Any = None) -> Any:
        self._touch(key)
        return super().get(key, default)

    def setdefault(self, key: Any, default: Any = None) -> Any:
        self._touch(key)
        if dict.__contains__(self, key):
            return dict.__getitem__(self, key)
        self[key] = default
        return default

    def pop(self, key: Any, *args: Any) -> Any:
        self._touch(key)
        value = super().pop(key, *args)
        if args == () and self._schema is not None and isinstance(key, str):
            canonical = self._canonical_key(key)
            spec = self._schema.get(canonical)
            if spec is not None:
                for alias_key in (canonical, *spec.aliases):
                    if alias_key != key and dict.__contains__(self, alias_key):
                        super().pop(alias_key, None)
        return value

    def update(self, *args: Any, **kwargs: Any) -> None:
        if args:
            other = args[0]
            if hasattr(other, "keys"):
                items = [(key, other[key]) for key in other]
            else:
                items = list(other)
            for key, value in items:
                self[key] = value
        for key, value in kwargs.items():
            self[key] = value

    def __setitem__(self, key: Any, value: Any) -> None:
        self._touch(key)
        super().__setitem__(key, value)
        self._sync_aliases(key, value)

    # -- schema-aware accessors ------------------------------------------------

    def _lookup_schema_value(self, key: str) -> tuple[bool, Any]:
        """Look up a value in dict storage or resolved defaults."""
        self._touch(key)
        canonical = self._canonical_key(key)
        if dict.__contains__(self, canonical):
            return True, dict.__getitem__(self, canonical)
        if dict.__contains__(self, key):
            return True, dict.__getitem__(self, key)
        if self.resolved is not None:
            config_value = self.resolved.values.get(canonical)
            if config_value is None:
                config_value = self.resolved.values.get(key)
            if config_value is not None:
                return True, config_value.value
            entry = self.resolved.unknown.get(key)
            if entry is None:
                entry = self.resolved.unknown.get(canonical)
            if entry is not None:
                return True, entry.value
        return False, None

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

    def get_config_value(self, key: str) -> ConfigValue:
        """Return the value and provenance for a configuration key."""
        found, value = self._lookup_schema_value(key)
        if not found:
            msg = f"Configuration option {key!r} is not defined."
            raise KeyError(msg)
        canonical = self._canonical_key(key)
        if self.resolved is not None:
            config_value = self.resolved.values.get(canonical)
            if config_value is None:
                config_value = self.resolved.values.get(key)
            if config_value is not None:
                origin = self.origins.get(config_value.key, config_value.origin)
                return ConfigValue(
                    key=config_value.key,
                    value=value,
                    origin=origin,
                    shadowed=list(config_value.shadowed),
                )
            entry = self.resolved.unknown.get(key)
            if entry is None:
                entry = self.resolved.unknown.get(canonical)
            if entry is not None:
                return ConfigValue(key=key, value=value, origin=entry.origin)
        return ConfigValue(
            key=key,
            value=value,
            origin=Origin("legacy", "config"),
        )

    def get_origin(self, key: str) -> Origin | None:
        """Return the origin for a key, or None when the key is unknown."""
        try:
            return self.get_config_value(key).origin
        except KeyError:
            return None

    def set_value(self, key: str, value: Any, *, origin: Origin | None = None) -> Any:
        """Set a value by canonical key or alias, syncing legacy aliases."""
        canonical = self._canonical_key(key)
        self[canonical] = value
        if origin is not None:
            self.origins[canonical] = origin
        return value

    def for_plugin(self, namespace: str) -> PluginConfigView:
        """Return a schema-aware view scoped to a plugin namespace."""
        return PluginConfigView(self, namespace)

    # -- plugin-local runtime state -------------------------------------------

    def set_plugin_state(self, namespace: str, state: Any) -> None:
        """Store derived runtime state for a plugin namespace."""
        self._plugin_states[namespace] = state

    def get_plugin_state(self, namespace: str, default: Any = _MISSING) -> Any:
        """Return plugin runtime state or a default."""
        if namespace in self._plugin_states:
            return self._plugin_states[namespace]
        if default is not _MISSING:
            return default
        msg = f"No runtime state registered for plugin {namespace!r}."
        raise KeyError(msg)

    def has_plugin_state(self, namespace: str) -> bool:
        """Return whether a plugin registered runtime state."""
        return namespace in self._plugin_states


class PluginConfigView:
    """Read/write view of one plugin's configuration namespace."""

    def __init__(self, config: LegacyConfigDict, namespace: str) -> None:
        self._config = config
        self.namespace = namespace
        self._prefix = f"plugins.{namespace}."

    def _key(self, key: str) -> str:
        if key.startswith("plugins."):
            return key
        return f"{self._prefix}{key}"

    def get_value(self, key: str, default: Any = _MISSING) -> Any:
        """Return a plugin option value, resolving aliases."""
        return self._config.get_value(self._key(key), default)

    def has_value(self, key: str) -> bool:
        """Return whether a plugin option exists."""
        return self._config.has_value(self._key(key))

    def get_config_value(self, key: str) -> ConfigValue:
        """Return a plugin option value with provenance."""
        return self._config.get_config_value(self._key(key))

    def get_origin(self, key: str) -> Origin | None:
        """Return the provenance of a plugin option."""
        return self._config.get_origin(self._key(key))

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
        """Return whether this plugin has registered runtime state."""
        return self._config.has_plugin_state(self.namespace)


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
