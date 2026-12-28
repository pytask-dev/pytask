"""Helpers for migrating pytask configuration files."""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import TYPE_CHECKING

import click
import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import Table

from _pytask.config.utils import find_project_root_and_config
from _pytask.exceptions import ConfigurationError

if TYPE_CHECKING:
    from _pytask.config.schema import ConfigSchema


def _parse_migration_file(path: Path) -> tuple[str, tomlkit.TOMLDocument]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        msg = f"Could not read configuration file {path}: {exc}"
        raise ConfigurationError(msg) from None
    try:
        doc = tomlkit.parse(text)
    except TOMLKitError as exc:
        msg = f"Could not parse configuration file {path}: {exc}"
        raise ConfigurationError(msg) from None
    return text, doc


def _find_pyproject_fallback(start: Path) -> Path | None:
    for parent in [start, *start.parents]:
        candidate = parent / "pyproject.toml"
        if candidate.is_file():
            return candidate
    return None


def _locate_migration_file(config_path: Path | None) -> Path:
    cwd = Path.cwd()
    if config_path is not None:
        path = Path(config_path)
        if not path.is_absolute():
            path = cwd / path
        path = path.resolve()
        if not path.exists():
            msg = f"Configuration file {path} does not exist."
            raise ConfigurationError(msg)
        if not path.is_file():
            msg = f"Configuration path {path} is not a file."
            raise ConfigurationError(msg)
        return path

    try:
        _, found = find_project_root_and_config([cwd])
    except click.ClickException:
        # ``find_project_root_and_config`` reads the file and rejects a project
        # containing both tables before migration can inspect it. Locate the
        # nearest pyproject.toml directly so migration can report the real issue.
        found = _find_pyproject_fallback(cwd)
    if found is None:
        candidate = cwd / "pyproject.toml"
        if candidate.is_file():
            found = candidate
    if found is None:
        msg = "No pyproject.toml found. Pass --config FILE."
        raise ConfigurationError(msg)
    return Path(found).resolve()


def _rebase_table_display_names(table: Table, prefix: str) -> None:
    table.display_name = prefix
    for key in table:
        item = table.item(key)
        if isinstance(item, Table):
            _rebase_table_display_names(item, f"{prefix}.{key}")


def _migrate_document(  # noqa: C901, PLR0912, PLR0915
    doc: tomlkit.TOMLDocument,
    schema: ConfigSchema,
    path: Path,
) -> tuple[list[str], list[str]]:
    """Mutate a TOML document in place and return messages and unknown keys."""
    messages: list[str] = []

    if "tool" in doc:
        tool = doc.item("tool")
        if not isinstance(tool, Table):
            msg = f"{path}: [tool] is not a table."
            raise ConfigurationError(msg)
    else:
        tool = tomlkit.table()
        doc["tool"] = tool

    pytask: Table | None
    if "pytask" in tool:
        pytask_item = tool.item("pytask")
        if not isinstance(pytask_item, Table):
            msg = f"{path}: [tool.pytask] is not a table."
            raise ConfigurationError(msg)
        pytask = pytask_item
    else:
        pytask = None

    has_ini = pytask is not None and "ini_options" in pytask
    other_keys = (
        [key for key in pytask if key != "ini_options"] if pytask is not None else []
    )
    if has_ini and other_keys:
        msg = (
            f"{path} defines both [tool.pytask] and [tool.pytask.ini_options]. "
            "Move all options into one table before running 'pytask config migrate'."
        )
        raise ConfigurationError(msg)

    if pytask is None:
        pytask = tomlkit.table()
        tool["pytask"] = pytask
        messages.append("Created [tool.pytask].")

    if has_ini:
        assert pytask is not None
        ini_item = pytask.item("ini_options")
        if not isinstance(ini_item, Table):
            msg = f"{path}: [tool.pytask.ini_options] is not a table."
            raise ConfigurationError(msg)
        ini_keys = list(ini_item.keys())
        del pytask["ini_options"]
        _rebase_table_display_names(ini_item, "tool.pytask")
        tool.value._replace("pytask", "pytask", ini_item)
        pytask = ini_item
        moved = ", ".join(ini_keys) if ini_keys else "(empty)"
        messages.append(f"Moved [tool.pytask.ini_options] to [tool.pytask]: {moved}")

    assert pytask is not None

    existing_plugins: Table | None = None
    if "plugins" in pytask:
        plugins_item = pytask.item("plugins")
        if not isinstance(plugins_item, Table):
            msg = (
                f"{path}: [tool.pytask].plugins is not a table and cannot "
                "receive migrated plugin options."
            )
            raise ConfigurationError(msg)
        existing_plugins = plugins_item

    to_move: list[tuple[str, str]] = []
    to_rename: list[tuple[str, str]] = []
    for key in list(pytask.keys()):
        if key in {"ini_options", "plugins"}:
            continue
        canonical, is_alias, _ = schema.resolve_alias(key)
        if canonical.startswith("plugins."):
            to_move.append((key, canonical))
        elif is_alias and canonical != key:
            to_rename.append((key, canonical))

    plugins_table = existing_plugins
    if to_move and plugins_table is None:
        plugins_table = tomlkit.table()

    for root_key, canonical in to_move:
        assert plugins_table is not None
        parts = canonical.split(".")[1:]
        if not parts:
            msg = f"Invalid plugin configuration key {canonical!r}."
            raise ConfigurationError(msg)

        target = plugins_table
        for part in parts[:-1]:
            if part in target:
                child = target.item(part)
                if not isinstance(child, Table):
                    msg = (
                        f"Cannot migrate {root_key!r} to {canonical!r}: "
                        f"{part!r} in [tool.pytask.plugins] is not a table."
                    )
                    raise ConfigurationError(msg)
            else:
                child = tomlkit.table()
                target[part] = child
            target = child

        leaf = parts[-1]
        if leaf in target:
            msg = (
                f"Cannot migrate {root_key!r} to {canonical!r}: "
                f"the target key {leaf!r} is already defined."
            )
            raise ConfigurationError(msg)

        item = pytask.item(root_key)
        del pytask[root_key]
        target[leaf] = item
        table_path = "tool.pytask.plugins" + (
            "." + ".".join(parts[:-1]) if len(parts) > 1 else ""
        )
        messages.append(
            f"Moved {root_key!r} from [tool.pytask] to [{table_path}] as {leaf!r}."
        )

    if to_move and existing_plugins is None:
        assert plugins_table is not None
        pytask["plugins"] = plugins_table

    for old_key, canonical in to_rename:
        if "." in canonical:
            msg = (
                f"Cannot migrate legacy key {old_key!r} to nested path "
                f"{canonical!r} at the top level."
            )
            raise ConfigurationError(msg)
        if canonical in pytask:
            msg = (
                f"Cannot migrate legacy key {old_key!r} to {canonical!r}: "
                f"the target key {canonical!r} is already defined."
            )
            raise ConfigurationError(msg)
        item = pytask.item(old_key)
        del pytask[old_key]
        pytask[canonical] = item
        messages.append(f"Renamed legacy key {old_key!r} to {canonical!r}.")

    unknown_keys = [
        key
        for key in pytask
        if key != "plugins" and schema.get(schema.resolve_alias(key)[0]) is None
    ]
    return messages, unknown_keys


def _format_diff(path: Path, before: str, after: str) -> str:
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=str(path),
        tofile=str(path),
    )
    text = "".join(diff)
    if text and not text.endswith("\n"):
        text += "\n"
    return text
