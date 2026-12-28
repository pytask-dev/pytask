"""Contains helper functions for the configuration."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

import click

from _pytask.config.runtime import build_bootstrap_state
from _pytask.config.schema import is_unset
from _pytask.config.schema import read_config_file
from _pytask.exceptions import ConfigurationError
from _pytask.shared import parse_paths
from _pytask.shared import to_list

if TYPE_CHECKING:
    from collections.abc import Mapping
    from collections.abc import Sequence

__all__ = [
    "find_project_root_and_config",
    "is_experimental_execution",
    "normalize_programmatic_config",
    "read_config",
    "set_defaults_from_config",
]


def set_defaults_from_config(  # noqa: C901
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

    config_path = state["config_path"]
    root = state["root"]

    # Keep context.params populated for the hook-module callback and legacy code.
    context.params["config"] = config_path
    context.params["root"] = root

    if config_path is not None:
        from _pytask.config.setup import build_schema  # noqa: PLC0415
        from _pytask.pluginmanager import storage  # noqa: PLC0415

        pm = storage.get()
        schema = build_schema(pm)
        declared_names = {
            param.name for param in context.command.params if param.name is not None
        }
        file_values = state["file_values"]
        # Backward compatibility: legacy option callbacks may inspect non-Click
        # configuration values through ``ctx.params``.
        expanded = file_values
        if expanded:
            from _pytask.config.resolver import _expand_nested_values  # noqa: PLC0415

            expanded = _expand_nested_values(schema, expanded)
        for key, value_ in expanded.items():
            if key not in declared_names and key not in {
                "config",
                "root",
                "command",
                "pm",
            }:
                context.params[key] = value_
        if context.default_map is None:
            context.default_map = {}
        for key, value_ in file_values.items():
            default_key = key
            try:
                canonical, _, _ = schema.resolve_alias(key)
                spec = schema.get(canonical)
                if spec is not None and spec.cli_option:
                    default_key = spec.cli_option
            except Exception:  # noqa: BLE001  # pragma: no cover
                default_key = key
            default_value = value_
            for command_param in context.command.params:
                if command_param.name == default_key and getattr(
                    command_param, "multiple", False
                ):
                    if not isinstance(default_value, (list, tuple)):
                        default_value = [default_value]
                    break
            context.default_map[default_key] = default_value
    return config_path


def normalize_programmatic_config(
    raw_config: dict[str, Any],
    *,
    command: str,
    defaults_from_cli: dict[str, Any],
) -> dict[str, Any]:
    """Normalize programmatic raw_config inputs (legacy compatibility helper)."""
    raw_config = {**defaults_from_cli, **raw_config}
    raw_config["command"] = command
    raw_config["paths"] = _normalize_paths_value(raw_config["paths"])
    _normalize_config_value(raw_config)

    if raw_config["config"] is not None:
        config_from_file, _ = read_config_file(Path(raw_config["config"]))
        if "paths" in config_from_file:
            paths = config_from_file["paths"]
            paths = [
                raw_config["config"].parent.joinpath(path).resolve()
                for path in to_list(paths)
            ]
            config_from_file["paths"] = paths
        raw_config = {**config_from_file, **raw_config}

    return raw_config


def _normalize_paths_value(paths_value: Any) -> list[Path]:
    """Normalize paths from programmatic inputs."""
    if isinstance(paths_value, tuple):
        paths_value = list(paths_value)
    if not isinstance(paths_value, (Path, list)):
        msg = f"paths must be Path or list, got {type(paths_value)}"
        raise TypeError(msg)
    return parse_paths(cast("Path | list[Path]", paths_value))


def _normalize_config_value(raw_config: dict[str, Any]) -> None:
    """Normalize config value from programmatic inputs."""
    config_value = raw_config["config"]
    if is_unset(config_value):
        config_value = None
        raw_config["config"] = None
    if config_value is not None:
        if not isinstance(config_value, (str, Path)):
            msg = f"config must be str or Path, got {type(config_value)}"
            raise TypeError(msg)
        raw_config["config"] = Path(config_value).resolve()
        raw_config["root"] = raw_config["config"].parent
    else:
        raw_config["root"], raw_config["config"] = find_project_root_and_config(
            raw_config["paths"]
        )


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


def read_config(
    path: Path, sections: str = "tool.pytask.ini_options"
) -> dict[str, Any]:
    """Read pytask configuration from a TOML file.

    Supports both the legacy ``[tool.pytask.ini_options]`` and the canonical
    ``[tool.pytask]`` table.
    """
    values, meta = read_config_file(path)
    if meta["table"] is None:
        sections_ = sections.split(".")
        config = tomllib.loads(path.read_text(encoding="utf-8"))
        for section in sections_:
            config = config[section]
        return config
    if meta["table"] != sections and sections == "tool.pytask.ini_options":
        return values
    if meta["table"] == sections or sections == "tool.pytask.ini_options":
        if "paths" in values:
            paths = values["paths"]
            if isinstance(paths, str):
                values["paths"] = [path.parent.joinpath(paths).resolve()]
            elif isinstance(paths, list) and all(isinstance(p, str) for p in paths):
                values["paths"] = [path.parent.joinpath(p).resolve() for p in paths]
        return values
    sections_ = sections.split(".")
    config = tomllib.loads(path.read_text(encoding="utf-8"))
    for section in sections_:
        config = config[section]
    return config


def is_experimental_execution(config: Mapping[str, Any]) -> bool:
    """Check the opt-in flag independently of executor registration."""
    experimental = config.get("experimental")
    return (
        isinstance(experimental, dict) and experimental.get("execution-engine") is True
    )
