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
from _pytask.config.schema import read_config_file

if TYPE_CHECKING:
    import click
    from pluggy import PluginManager

    from _pytask.config.resolver import ResolvedConfig


__all__ = [
    "ConfigInvocation",
    "LegacyConfigDict",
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


class LegacyConfigDict(dict):
    """Dict with touched-key tracking for legacy plugin compatibility."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._touched: set[str] = set()
        self.origins: dict[str, Any] = {}
        self.resolved: ResolvedConfig | None = None
        self._unknown_candidates: set[str] = set()

    def _touch(self, key: Any) -> None:
        if isinstance(key, str):
            self._touched.add(key)
            self._touched.add(key.split(".")[-1])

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
        return super().setdefault(key, default)

    def pop(self, key: Any, *args: Any) -> Any:
        self._touch(key)
        return super().pop(key, *args)

    def update(self, *args: Any, **kwargs: Any) -> None:
        if args:
            other = args[0]
            if hasattr(other, "keys"):
                for key in other:
                    self._touch(key)
            else:
                for key, _ in other:
                    self._touch(key)
        for key in kwargs:
            self._touch(key)
        super().update(*args, **kwargs)

    def __setitem__(self, key: Any, value: Any) -> None:
        self._touch(key)
        super().__setitem__(key, value)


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
