"""Build the configuration schema for pytask and its plugins."""

from __future__ import annotations

import enum
import weakref
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import click

from _pytask.config.schema import UNSET
from _pytask.config.schema import CliOption
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import OptionSpec
from _pytask.shared import parse_markers
from _pytask.shared import parse_paths
from _pytask.shared import to_list
from _pytask.warnings_utils import parse_filterwarnings

if TYPE_CHECKING:
    from collections.abc import Iterable
    from collections.abc import Iterator

    from pluggy import PluginManager


__all__ = ["build_schema", "get_cli", "iter_click_commands", "set_cli"]


_CLI_ROOT: click.Group | None = None
_SCHEMAS: weakref.WeakKeyDictionary[Any, ConfigSchema] = weakref.WeakKeyDictionary()


def set_cli(cli: click.Group) -> None:
    """Remember the root Click command for schema derivation."""
    global _CLI_ROOT  # noqa: PLW0603
    _CLI_ROOT = cli


def get_cli() -> click.Group:
    """Return the root Click command, importing the CLI module if necessary."""
    if _CLI_ROOT is not None:
        return _CLI_ROOT
    from _pytask import cli as cli_module  # noqa: PLC0415

    return cli_module.cli


def iter_click_commands(
    group: click.Group,
    *,
    command_name: str | None = None,
) -> Iterator[tuple[str, click.Command]]:
    """Yield ``(command_key, command)`` for all leaf commands.

    For subcommands the top-level command name (e.g. ``lock``) is used because
    that is the value written to ``config["command"]`` today.
    """
    for name, command in group.commands.items():
        if name == "config":
            continue
        key = command_name or name
        if isinstance(command, click.Group):
            yield from iter_click_commands(command, command_name=key)
        else:
            yield key, command


def _stable_value(value: Any) -> Any:  # noqa: C901, PLR0911
    """Return a stable representation used to compare generated options."""
    if value is None:
        return ("none",)
    if isinstance(value, enum.Enum):
        cls = type(value)
        return ("enum", cls.__module__, cls.__qualname__, value.name)
    if isinstance(value, (str, bool, int, float)):
        return (type(value).__name__, value)
    if isinstance(value, Path):
        return ("path", str(value))
    if isinstance(value, type):
        return ("type", value.__module__, value.__qualname__)
    if isinstance(value, click.ParamType):
        cls = type(value)
        attrs = tuple(
            (key, _stable_value(attr))
            for key, attr in sorted(vars(value).items())
            if not key.startswith("_")
        )
        return ("param_type", cls.__module__, cls.__qualname__, attrs)
    if isinstance(value, Mapping):
        return (
            "mapping",
            tuple(
                sorted((str(key), _stable_value(item)) for key, item in value.items())
            ),
        )
    if isinstance(value, (list, tuple)):
        return ("sequence", tuple(_stable_value(item) for item in value))
    if isinstance(value, (set, frozenset)):
        return ("set", tuple(sorted(repr(_stable_value(item)) for item in value)))
    if callable(value):
        return (
            "callable",
            getattr(value, "__module__", None),
            getattr(value, "__qualname__", type(value).__qualname__),
        )
    return ("repr", repr(value))


def _option_signature(spec_key: str, option: click.Option) -> tuple[Any, ...]:
    """Return a stable signature for a generated Click option."""
    attrs = tuple(
        (key, _stable_value(value))
        for key, value in sorted(vars(option).items())
        if not key.startswith("_pytask_")
    )
    return (spec_key, attrs)


def _param_identifiers(param: click.Parameter) -> set[str]:
    """Return all names and flags claimed by a Click parameter."""
    identifiers: set[str] = set()
    name = getattr(param, "name", None)
    if name:
        identifiers.add(str(name))
    for attr in ("opts", "secondary_opts"):
        for value in getattr(param, attr, ()) or ():
            identifiers.add(str(value))
    return identifiers


def build_schema(pm: PluginManager, cli: click.Group | None = None) -> ConfigSchema:
    """Build and cache the configuration schema for a plugin manager."""
    if pm in _SCHEMAS:
        return _SCHEMAS[pm]

    schema = ConfigSchema()
    _register_core_specs(schema)

    try:
        pm.hook.pytask_config_schema(schema=schema)
    except Exception as e:
        msg = f"Error while collecting config schema: {e}"
        from _pytask.exceptions import ConfigurationError  # noqa: PLC0415

        raise ConfigurationError(msg) from e

    if cli is not None:
        apply_schema_cli(schema, cli)
    else:
        scan_legacy_click_options(schema, get_cli())
    schema.freeze()

    _SCHEMAS[pm] = schema
    return schema


def scan_legacy_click_options(schema: ConfigSchema, cli: click.Group) -> None:
    """Register Click parameters that were not derived from the schema."""
    for command_key, command in iter_click_commands(cli):
        for param in command.params:
            if getattr(param, "_pytask_schema_key", None) is not None:
                continue
            schema.add_click_option(param, command_key)


def apply_schema_cli(schema: ConfigSchema, cli: click.Group) -> None:
    """Generate Click parameters from schema CLI metadata and bind legacy ones."""
    for spec in schema.specs():
        for cli_option in spec.cli:
            _apply_spec_cli_option(cli, spec, cli_option)
    scan_legacy_click_options(schema, cli)


def _resolve_target_commands(  # noqa: C901
    cli: click.Group, command_keys: Iterable[str]
) -> list[click.Command]:
    leaves = list(iter_click_commands(cli))
    targets: list[click.Command] = []
    for key in command_keys:
        if key == "*":
            targets.extend(command for _, command in leaves)
            continue
        if " " in key:
            command: click.Command = cli
            found = True
            for part in key.split():
                if not isinstance(command, click.Group) or part not in command.commands:
                    found = False
                    break
                command = command.commands[part]
            if not found or isinstance(command, click.Group):
                msg = f"CLI option targets unknown command {key!r}."
                raise ValueError(msg)
            targets.append(command)
            continue
        matched = [command for ckey, command in leaves if ckey == key]
        if not matched:
            command = cli.commands.get(key)
            if command is None or isinstance(command, click.Group):
                msg = f"CLI option targets unknown command {key!r}."
                raise ValueError(msg)
            matched = [command]
        targets.extend(matched)
    seen: set[int] = set()
    unique: list[click.Command] = []
    for target in targets:
        if id(target) not in seen:
            seen.add(id(target))
            unique.append(target)
    return unique


def _to_click_type(value: Any) -> Any:  # noqa: C901, PLR0911, PLR0912
    if value is None:
        return None
    if isinstance(value, click.ParamType):
        return value
    if isinstance(value, bool):
        return click.BOOL
    if value is bool:
        return click.BOOL
    if value is int:
        return click.INT
    if value is float:
        return click.FLOAT
    if value is str:
        return click.STRING
    if value is Path or isinstance(value, Path):
        return click.Path(path_type=Path)
    if isinstance(value, type) and issubclass(value, enum.Enum):
        from _pytask.click import EnumChoice  # noqa: PLC0415

        return EnumChoice(value)
    if isinstance(value, tuple) and not all(isinstance(item, type) for item in value):
        return click.Choice([str(item) for item in value])
    if isinstance(value, tuple):
        if str in value:
            return click.STRING
        for item in value:
            converted = _to_click_type(item)
            if converted is not None:
                return converted
        return click.STRING
    if callable(value) and hasattr(value, "convert"):
        return value
    return click.STRING


def _build_click_option(  # noqa: C901, PLR0912
    spec: OptionSpec, cli_option: CliOption
) -> click.Option:
    kwargs: dict[str, Any] = {}
    help_text = cli_option.help if cli_option.help is not None else spec.help
    kwargs["help"] = help_text or ""
    if cli_option.metavar is not None:
        kwargs["metavar"] = cli_option.metavar
    kwargs["default"] = (
        spec.default if cli_option.default is UNSET else cli_option.default
    )
    if cli_option.multiple:
        kwargs["multiple"] = True
    if cli_option.count:
        kwargs["count"] = True
    is_flag = cli_option.is_flag
    if is_flag is None:
        is_flag = spec.value_type is bool or cli_option.type is bool
    if is_flag:
        kwargs["is_flag"] = True
    raw_type = cli_option.type if cli_option.type is not None else spec.value_type
    click_type = _to_click_type(raw_type)
    if click_type is not None:
        kwargs["type"] = click_type
    if cli_option.hidden:
        kwargs["hidden"] = True
    if cli_option.show_default is not None:
        kwargs["show_default"] = cli_option.show_default
    if cli_option.is_eager:
        kwargs["is_eager"] = True
    if not cli_option.expose_value:
        kwargs["expose_value"] = False
    if cli_option.callback is not None:
        kwargs["callback"] = cli_option.callback
    if cli_option.nargs is not None:
        kwargs["nargs"] = cli_option.nargs
    if cli_option.click_kwargs:
        kwargs.update(cli_option.click_kwargs)
    return click.Option(cli_option.decls, **kwargs)


def _apply_spec_cli_option(
    cli: click.Group,
    spec: OptionSpec,
    cli_option: CliOption,
) -> None:
    command_keys = cli_option.commands
    if command_keys is None:
        command_keys = spec.commands
    if isinstance(command_keys, str):
        command_keys = (command_keys,)
    if command_keys is None or "*" in command_keys:
        command_keys = ("*",)
    targets = _resolve_target_commands(cli, command_keys)
    for command in targets:
        option = _build_click_option(spec, cli_option)
        signature = _option_signature(spec.key, option)
        for existing in command.params:
            existing_signature = getattr(existing, "_pytask_cli_signature", None)
            if existing_signature == signature:
                break
            shared = _param_identifiers(option) & _param_identifiers(existing)
            if shared:
                label = option.opts[0] if option.opts else option.name
                shared_text = ", ".join(repr(item) for item in sorted(shared))
                msg = (
                    f"CLI option {label!r} for {spec.key!r} conflicts with an "
                    f"existing option on command {command.name!r}. "
                    f"Conflicting identifiers: {shared_text}."
                )
                raise ValueError(msg)
        else:
            option._pytask_schema_key = spec.key  # ty: ignore[missing-attribute]
            option._pytask_cli_signature = signature  # ty: ignore[missing-attribute]
            command.params.append(option)


def invalidate_schema(pm: PluginManager | None = None) -> None:
    """Invalidate cached schema, for example after loading hook modules."""
    if pm is None:
        _SCHEMAS.clear()
    else:
        _SCHEMAS.pop(pm, None)


def _parse_bool_loose(value: Any, _layer: str) -> bool:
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


def _parse_markers(value: Any, _layer: str) -> dict[str, str]:
    return parse_markers(value)


def _parse_task_files(value: Any, _layer: str) -> list[str]:
    if not isinstance(value, (list, tuple)):
        msg = "'task_files' must be a list of patterns."
        raise TypeError(msg)
    values = list(value)
    if not all(isinstance(p, str) for p in values):
        msg = "'task_files' must be a list of patterns."
        raise TypeError(msg)
    return values


def _path_list(value: Any, _layer: str) -> list[Path]:
    if isinstance(value, (str, Path)):
        value = [value]
    if not isinstance(value, (list, tuple)):
        msg = f"paths must be Path or list, got {type(value)}"
        raise TypeError(msg)
    return parse_paths([Path(p) for p in value])


def _register_core_specs(schema: ConfigSchema) -> None:
    schema.add_option(
        "markers",
        default={},
        converter=_parse_markers,
        type=dict,
        help="Markers and their descriptions.",
        commands=("*",),
    )
    schema.add_option(
        "task_files",
        default=["task_*.py"],
        converter=_parse_task_files,
        type=list,
        help="Patterns for task files.",
        commands=("*",),
    )
    schema.add_option(
        "filterwarnings",
        default=[],
        converter=lambda value, _layer: parse_filterwarnings(value),
        type=list,
        help="Warning filters.",
        commands=("*",),
    )
    schema.add_option(
        "check_casing_of_paths",
        default=True,
        converter=_parse_bool_loose,
        type=bool,
        help="Check file names for differing casings.",
        commands=("*",),
    )
    schema.add_option(
        "experimental",
        default={},
        type=dict,
        help="Experimental features.",
        commands=("*",),
    )
    schema.add_option(
        "executors",
        default={},
        type=dict,
        help="Named executor definitions for the experimental execution engine.",
        commands=("*",),
    )
    schema.add_option(
        "default_executor",
        default=None,
        type=str,
        help="Default executor name.",
        commands=("*",),
    )
    schema.add_option(
        "default_async_executor",
        default=None,
        type=str,
        help="Default async executor name.",
        commands=("*",),
    )
    schema.add_option(
        "exclusive_groups",
        default={},
        type=dict,
        help="Exclusive group limits for the experimental execution engine.",
        commands=("*",),
    )
    schema.add_option(
        "executor",
        default=None,
        type=str,
        help="Executor to use.",
        commands=("*",),
    )
    schema.add_option(
        "tasks",
        default=(),
        converter=lambda value, _layer: value,
        type=object,
        help="Tasks passed programmatically.",
        commands=("build",),
    )
    schema.add_option(
        "lockfile_path",
        default=None,
        type=Path,
        path_base=True,
        help="Path to lockfile.",
        commands=("*",),
    )

    schema.add_option(
        "paths",
        default=(),
        type=list,
        help="Paths to collect tasks from.",
        commands=("*",),
        path_base=True,
    )

    def _parse_hook_modules(value: Any, _layer: str) -> list[str]:
        return [str(item) for item in to_list(value)]

    schema.add_option(
        "hook_module",
        default=(),
        converter=_parse_hook_modules,
        type=list,
        help="Hook module paths or names.",
        commands=("*",),
    )
