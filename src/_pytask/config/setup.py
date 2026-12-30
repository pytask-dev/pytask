"""Build the configuration schema for pytask and its plugins."""

from __future__ import annotations

import copy
import enum
import weakref
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import click

from _pytask.config.compat import bind_legacy_parameter
from _pytask.config.converters import parse_list
from _pytask.config.converters import parse_mapping
from _pytask.config.converters import parse_optional_path
from _pytask.config.converters import parse_optional_str
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from _pytask.config.schema import OptionSpec
from _pytask.shared import parse_markers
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


def _option_signature(spec: OptionSpec, option: click.Option) -> tuple[Any, ...]:
    """Return a stable signature for a generated Click option."""
    attrs = tuple(
        (key, _stable_value(value))
        for key, value in sorted(vars(option).items())
        if not key.startswith("_pytask_")
    )
    return (spec.key, _stable_value(spec.default), spec.secret, attrs)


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
    schema._freeze()

    _SCHEMAS[pm] = schema
    return schema


def scan_legacy_click_options(schema: ConfigSchema, cli: click.Group) -> None:
    """Register Click parameters that were not derived from the schema."""
    for command_key, command in iter_click_commands(cli):
        for param in command.params:
            if getattr(param, "_pytask_schema_key", None) is not None:
                continue
            bind_legacy_parameter(schema, param, command_key)


def apply_schema_cli(schema: ConfigSchema, cli: click.Group) -> None:
    """Generate Click parameters from schema CLI metadata and bind legacy ones."""
    for spec in schema._specs():
        _apply_spec_cli_option(cli, spec)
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


def _build_click_option(spec: OptionSpec, template: click.Option) -> click.Option:
    option = copy.copy(template)
    option.opts = list(template.opts)
    option.secondary_opts = list(template.secondary_opts)
    if option.help is None:
        option.help = spec.help
    if spec.secret:
        option.show_default = False
    option._pytask_config_default = spec.default  # ty: ignore[missing-attribute]
    return option


def _apply_spec_cli_option(cli: click.Group, spec: OptionSpec) -> None:
    if spec.cli is None:
        return
    command_keys = spec.commands
    if "*" in command_keys:
        command_keys = ("*",)
    targets = _resolve_target_commands(cli, command_keys)
    for command in targets:
        option = _build_click_option(spec, spec.cli)
        signature = _option_signature(spec, option)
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


def _parse_filters(value: Any) -> list[Any]:
    return parse_filterwarnings(value)


def _parse_markers(value: Any) -> dict[str, str]:
    return parse_markers(value)


def _identity_converter(value: Any) -> Any:
    return value


setattr(_identity_converter, "__pytask_type_name__", "object")  # noqa: B010


def _parse_task_files(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        msg = "'task_files' must be a list of patterns."
        raise TypeError(msg)
    values = list(value)
    if not all(isinstance(p, str) for p in values):
        msg = "'task_files' must be a list of patterns."
        raise TypeError(msg)
    return values


def _register_core_specs(schema: ConfigSchema) -> None:
    schema.register(
        Option(
            "markers",
            default={},
            converter=_parse_markers,
            help="Markers and their descriptions.",
        ),
        Option(
            "task_files",
            default=["task_*.py"],
            converter=_parse_task_files,
            help="Patterns for task files.",
        ),
        Option(
            "filterwarnings",
            default=[],
            converter=_parse_filters,
            help="Warning filters.",
        ),
        Option(
            "check_casing_of_paths",
            default=True,
            help="Check file names for differing casings.",
        ),
        Option(
            "experimental",
            default={},
            converter=parse_mapping,
            help="Experimental features.",
        ),
        Option(
            "executors",
            default={},
            converter=parse_mapping,
            help="Named executor definitions for the experimental execution engine.",
        ),
        Option(
            "default_executor",
            default=None,
            converter=parse_optional_str,
            help="Default executor name.",
        ),
        Option(
            "default_async_executor",
            default=None,
            converter=parse_optional_str,
            help="Default async executor name.",
        ),
        Option(
            "exclusive_groups",
            default={},
            converter=parse_mapping,
            help="Exclusive group limits for the experimental execution engine.",
        ),
        Option(
            "executor",
            default=None,
            converter=parse_optional_str,
            help="Executor to use.",
        ),
        Option(
            "tasks",
            default=(),
            converter=_identity_converter,
            help="Tasks passed programmatically.",
            commands=("build",),
        ),
        Option(
            "lockfile_path",
            default=None,
            converter=parse_optional_path,
            path_base=True,
            help="Path to lockfile.",
        ),
    )

    schema.register(
        Option(
            "paths",
            default=(),
            converter=parse_list,
            help="Paths to collect tasks from.",
            path_base=True,
        )
    )

    def _parse_hook_modules(value: Any) -> list[str]:
        return [str(item) for item in to_list(value)]

    setattr(_parse_hook_modules, "__pytask_type_name__", "list")  # noqa: B010

    schema.register(
        Option(
            "hook_module",
            default=(),
            converter=_parse_hook_modules,
            help="Hook module paths or names.",
        )
    )
