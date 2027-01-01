"""Contains helper functions for the configuration."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import click

from _pytask.config.compat import _LegacyOption
from _pytask.config.compat import read_config_file
from _pytask.config.runtime import build_bootstrap_state
from _pytask.exceptions import ConfigurationError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from collections.abc import Sequence

__all__ = [
    "find_project_root_and_config",
    "is_experimental_execution",
    "set_defaults_from_config",
]


def set_defaults_from_config(
    context: click.Context,
    param: click.Parameter,  # noqa: ARG001
    value: Any,
) -> Path | None:
    """Bootstrap root, config path and defaults for the command-line interface."""
    context.params["config"] = value
    try:
        state = build_bootstrap_state(context)
    except ConfigurationError as e:
        raise click.FileError(filename=str(value or "<config>"), hint=str(e)) from None

    config_path = state.file_path
    root = state.root

    # Keep context.params populated for the hook-module callback and legacy code.
    context.params["config"] = config_path
    context.params["root"] = root

    if config_path is not None:
        from _pytask.config.resolver import _expand_nested_values  # noqa: PLC0415
        from _pytask.config.setup import build_schema  # noqa: PLC0415
        from _pytask.pluginmanager import storage  # noqa: PLC0415

        schema = build_schema(storage.get())
        params = {param.name: param for param in context.command.params}
        help_defaults = context.meta.setdefault("pytask_help_defaults", {})
        for key, raw in _expand_nested_values(schema, state.file_values).items():
            # Legacy callbacks also inspect non-Click values through ctx.params.
            if key not in params and key not in {"config", "root", "command", "pm"}:
                context.params[key] = raw

            option = schema._get(key)
            if option is not None and option.secret:
                # Click's conversion errors would print the raw file value.
                continue
            name = (schema._cli_name(option) or key) if option else key
            parameter = params.get(name)
            if parameter is None:
                continue
            display_value = (
                [raw]
                if parameter.multiple and not isinstance(raw, (list, tuple))
                else raw
            )
            help_defaults[name] = display_value
            if not isinstance(option, _LegacyOption):
                continue
            if context.default_map is None:
                context.default_map = {}
            context.default_map[name] = display_value
    return config_path


def find_project_root_and_config(
    paths: Sequence[Path] | None,
) -> tuple[Path, Path | None]:
    """Find the project root and configuration file from a list of paths."""
    try:
        common_ancestor = Path(os.path.commonpath(paths or []))
    except ValueError:
        common_ancestor = Path.cwd()

    if common_ancestor.is_file():
        common_ancestor = common_ancestor.parent

    config_path = None
    root = None
    parent_directories = [common_ancestor, *list(common_ancestor.parents)]

    for parent in parent_directories:
        path = parent.joinpath("pyproject.toml")

        if path.exists():
            try:
                _, meta = read_config_file(path)
            except ConfigurationError as e:
                raise click.FileError(filename=str(path), hint=str(e)) from None
            except (tomllib.TOMLDecodeError, OSError) as e:  # pragma: no cover
                raise click.FileError(
                    filename=str(path), hint=f"Error reading {path}:\n{e}"
                ) from None
            if meta["table"] is not None:
                config_path = path
                root = config_path.parent
                break

        # If you hit the top of a repository, stop searching further.
        if parent.joinpath(".git").exists():
            root = parent
            break

    if root is None:
        root = common_ancestor

    return root, config_path


def is_experimental_execution(config: Mapping[str, Any]) -> bool:
    """Check the opt-in flag independently of executor registration."""
    experimental = config.get("experimental")
    return (
        isinstance(experimental, dict) and experimental.get("execution-engine") is True
    )
