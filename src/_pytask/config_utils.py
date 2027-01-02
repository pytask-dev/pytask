"""Contains helper functions for the configuration."""

from __future__ import annotations

import enum
import os
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

import click

from _pytask.path import is_symlink_or_junction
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


def get_linked_paths(ctx: click.Context) -> dict[Path, Path]:
    """Map resolved cleanup paths to the links they traverse."""
    return ctx.meta.setdefault("_pytask.linked_paths", {})


def record_link(raw: Path, resolved: Path, links: dict[Path, Path]) -> None:
    """Check the original path before resolution hides intermediate links."""
    cwd = Path.cwd()
    for part in (raw, *raw.parents):
        # The working directory itself may be a junction on Windows.
        if part.absolute() == cwd:
            break
        if is_symlink_or_junction(part):
            links[resolved] = part
            break


def _find_cli_root_and_config(
    context: click.Context, paths: list[Path]
) -> tuple[Path, Path | None]:
    """Avoid loading project configuration from a target that clean will skip."""
    if context.info_name == "clean":
        linked = get_linked_paths(context)
        paths = [path for path in paths if path not in linked]
        if not paths:
            return Path.cwd(), None
    return find_project_root_and_config(paths)


def set_defaults_from_config(
    context: click.Context,
    param: click.Parameter,  # noqa: ARG001
    value: Any,
) -> Path | None:
    """Set the defaults for the command-line interface from the configuration."""
    # pytask will later walk through all configuration hooks, even the ones not related
    # to this command. They might expect the defaults coming from their related
    # command-line options during parsing. Here, we add their defaults to the
    # configuration.
    command_option_names = {
        option.name for option in context.command.params if option.name is not None
    }
    assert context.parent is not None
    assert isinstance(context.parent.command, click.Group)
    commands = context.parent.command.commands
    all_defaults_from_cli = {
        option.name: option.default
        for name, command in commands.items()
        for option in command.params
        if name != context.info_name
        and option.name is not None
        and option.name not in command_option_names
    }
    context.params.update(all_defaults_from_cli)

    if value:
        context.params["config"] = value
        context.params["root"] = context.params["config"].parent
    else:
        if not context.params["paths"]:
            context.params["paths"] = (Path.cwd(),)

        paths = context.params["paths"]
        if isinstance(paths, tuple):
            paths = list(paths)
        if not isinstance(paths, (Path, list)):
            msg = f"paths must be Path or list, got {type(paths)}"
            raise TypeError(msg)
        # Cast is justified - we validated at runtime
        context.params["paths"] = parse_paths(cast("Path | list[Path]", paths))
        (
            context.params["root"],
            context.params["config"],
        ) = _find_cli_root_and_config(context, context.params["paths"])

    if context.params["config"] is None:
        return None

    config_from_file = read_config(
        context.params["config"], resolve_paths=context.info_name != "clean"
    )
    if context.info_name == "clean":
        for path in to_list(config_from_file.get("paths", [])):
            raw = Path(path)
            record_link(raw, raw.resolve(), get_linked_paths(context))

    if context.default_map is None:
        context.default_map = {}
    context.default_map.update(config_from_file)
    # Click reads declared options from default_map. Pre-filling params as well
    # can prevent an explicit command-line value from winning over the file.
    options = {
        param.name
        for param in context.command.params
        if isinstance(param, click.Option) and param.expose_value
    }
    context.params.update(
        {k: v for k, v in config_from_file.items() if k not in options}
    )

    return context.params["config"]


def normalize_programmatic_config(
    raw_config: dict[str, Any],
    *,
    command: str,
    defaults_from_cli: dict[str, Any],
) -> dict[str, Any]:
    """Normalize programmatic raw_config inputs."""
    raw_config = {**defaults_from_cli, **raw_config}
    raw_config["command"] = command
    raw_config["paths"] = _normalize_paths_value(raw_config["paths"])
    _normalize_config_value(raw_config)

    if raw_config["config"] is not None:
        config_from_file = read_config(raw_config["config"])

        if "paths" in config_from_file:
            paths = config_from_file["paths"]
            paths = [
                raw_config["config"].parent.joinpath(path).resolve()
                for path in to_list(paths)
            ]
            config_from_file["paths"] = paths

        raw_config = {**raw_config, **config_from_file}

    return raw_config


def _normalize_paths_value(paths_value: Any) -> list[Path]:
    """Normalize paths from programmatic inputs."""
    if isinstance(paths_value, tuple):
        paths_value = list(paths_value)
    if not isinstance(paths_value, (Path, list)):
        msg = f"paths must be Path or list, got {type(paths_value)}"
        raise TypeError(msg)
    # Cast is justified - we validated at runtime
    return parse_paths(cast("Path | list[Path]", paths_value))


def _normalize_config_value(raw_config: dict[str, Any]) -> None:
    """Normalize config value from programmatic inputs."""
    config_value = raw_config["config"]
    if _is_click_sentinel(config_value):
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


def _is_click_sentinel(value: Any) -> bool:
    """Return True if value looks like Click's Sentinel.UNSET."""
    return (
        isinstance(value, enum.Enum)
        and value.name == "UNSET"
        and value.__class__.__name__ == "Sentinel"
        and value.__class__.__module__ == "click._utils"
    )


def find_project_root_and_config(
    paths: Sequence[Path] | None,
) -> tuple[Path, Path | None]:
    """Find the project root and configuration file from a list of paths.

    The process is as follows:

    1. Find the common base directory of all paths passed to pytask (default to the
       current working directory).
    2. Starting from this directory, look at all parent directories, and return the file
       if it is found.
    3. If a directory contains a ``.git`` directory/file, or the ``pyproject.toml``
       file, stop searching.

    """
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
                read_config(path)
            except (tomllib.TOMLDecodeError, OSError) as e:  # pragma: no cover
                raise click.FileError(
                    filename=str(path), hint=f"Error reading {path}:\n{e}"
                ) from None
            except KeyError:
                pass
            else:
                config_path = path
                root = config_path.parent
                break

        # If you hit a the top of a repository, stop searching further.
        if parent.joinpath(".git").exists():
            root = parent
            break

    if root is None:
        root = common_ancestor

    return root, config_path


def read_config(
    path: Path,
    sections: str = "tool.pytask.ini_options",
    *,
    resolve_paths: bool = True,
) -> dict[str, Any]:
    """Read the configuration from a ``*.toml`` file.

    Raises
    ------
    tomllib.TOMLDecodeError
        Raised if ``*.toml`` could not be read.
    KeyError
        Raised if the specified sections do not exist.

    """
    sections_ = sections.split(".")

    config = tomllib.loads(path.read_text(encoding="utf-8"))

    for section in sections_:
        config = config[section]

    # Only convert paths when possible. Otherwise, we defer the error until the click
    # takes over.
    if (
        "paths" in config
        and isinstance(config["paths"], list)
        and all(isinstance(p, str) for p in config["paths"])
    ):
        paths = [path.parent / p for p in config["paths"]]
        config["paths"] = [p.resolve() for p in paths] if resolve_paths else paths

    return config


def is_experimental_execution(config: Mapping[str, Any]) -> bool:
    """Check the opt-in flag independently of executor registration."""
    experimental = config.get("experimental")
    return (
        isinstance(experimental, dict) and experimental.get("execution-engine") is True
    )
