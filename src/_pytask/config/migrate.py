"""Helpers for migrating pytask configuration files."""

from __future__ import annotations

import copy
import difflib
import os
import shutil
import tempfile
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import click
import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import Comment
from tomlkit.items import Item
from tomlkit.items import Key
from tomlkit.items import Table
from tomlkit.items import Whitespace

from _pytask.config.resolver import _expand_nested_values
from _pytask.config.utils import find_project_root_and_config
from _pytask.exceptions import ConfigurationError

if TYPE_CHECKING:
    from tomlkit.container import Container

    from _pytask.config.schema import ConfigSchema


def _parse_migration_file(path: Path) -> tuple[str, tomlkit.TOMLDocument]:
    try:
        text = path.read_bytes().decode("utf-8")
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


def _split_trailing_trivia(
    container: Container,
) -> list[tuple[Key | None, Item]]:
    """Detach trailing comments and whitespace from a table container."""
    body = container.body
    index = len(body)
    while index > 0:
        _, item = body[index - 1]
        if isinstance(item, (Comment, Whitespace)):
            index -= 1
        else:
            break
    trailer = list(body[index:])
    del body[index:]
    return trailer


def _append_trivia(
    container: Container,
    trailer: list[tuple[Key | None, Item]],
) -> None:
    container.body.extend(trailer)


def _last_leaf_table(table: Table) -> Table:
    """Return the last nested table that renders as part of ``table``."""
    for _, item in reversed(table.value.body):
        if isinstance(item, Table):
            return _last_leaf_table(item)
    return table


def _set_table_item(table: Table, key: str, item: Any) -> None:
    """Add an item to a table before trailing section comments and spacing."""
    trailer = _split_trailing_trivia(table.value)
    table[key] = item
    _append_trivia(table.value, trailer)


def _migrate_document(  # noqa: C901, PLR0912, PLR0915
    doc: tomlkit.TOMLDocument,
    schema: ConfigSchema,
    path: Path,
) -> tuple[list[str], bool]:
    """Migrate in place and report changes and whether the file contains secrets."""
    messages: list[str] = []

    if "tool" not in doc:
        return messages, False
    tool = doc.item("tool")
    if not isinstance(tool, Table):
        msg = f"{path}: [tool] is not a table."
        raise ConfigurationError(msg)
    if "pytask" not in tool:
        return messages, False
    pytask_item = tool.item("pytask")
    if not isinstance(pytask_item, Table):
        msg = f"{path}: [tool.pytask] is not a table."
        raise ConfigurationError(msg)
    pytask: Table = pytask_item

    has_ini = "ini_options" in pytask
    other_keys = [key for key in pytask if key != "ini_options"]
    if has_ini and other_keys:
        msg = (
            f"{path} defines both [tool.pytask] and [tool.pytask.ini_options]. "
            "Move all options into one table before running 'pytask config migrate'."
        )
        raise ConfigurationError(msg)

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
    section_trailer: list[tuple[Key | None, Item]] = []
    if to_move:
        if plugins_table is None:
            plugins_table = tomlkit.table()
        last_leaf = _last_leaf_table(pytask)
        section_trailer = _split_trailing_trivia(last_leaf.value)
        if (
            section_trailer
            and isinstance(section_trailer[-1][1], Whitespace)
            and any(isinstance(item, Comment) for _, item in section_trailer[:-1])
        ):
            section_trailer.pop()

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
                _set_table_item(target, part, child)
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
        _set_table_item(target, leaf, item)
        table_path = "tool.pytask.plugins" + (
            "." + ".".join(parts[:-1]) if len(parts) > 1 else ""
        )
        messages.append(
            f"Moved {root_key!r} from [tool.pytask] to [{table_path}] as {leaf!r}."
        )

    if to_move and existing_plugins is None:
        assert plugins_table is not None
        _set_table_item(pytask, "plugins", plugins_table)
    if to_move:
        _append_trivia(_last_leaf_table(pytask).value, section_trailer)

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

    has_secrets = False
    for key in _expand_nested_values(schema, pytask):
        spec = schema.get(key)
        if spec is None:
            messages.append(f"Unknown key left at [tool.pytask]: {key}")
        elif spec.secret:
            has_secrets = True
    return messages, has_secrets


def _without_pytask_table(data: dict[str, object]) -> dict[str, object]:
    """Return parsed TOML without pytask's [tool.pytask] subtree."""
    result = copy.deepcopy(data)
    tool = result.get("tool")
    if isinstance(tool, dict):
        tool.pop("pytask", None)
        if not tool:
            result.pop("tool", None)
    return result


def _validate_migrated_text(path: Path, original: str, new_text: str) -> None:
    """Ensure migration only changed pytask's subtree and stays valid TOML."""
    try:
        old_data = tomllib.loads(original)
        new_data = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        msg = f"Refusing to write invalid migrated configuration for {path}: {exc}"
        raise ConfigurationError(msg) from None
    if _without_pytask_table(old_data) != _without_pytask_table(new_data):
        msg = (
            f"Refusing to write {path}: migration would change content outside "
            "[tool.pytask]."
        )
        raise ConfigurationError(msg)


def _atomic_write_text(path: Path, text: str, *, original: str) -> None:
    """Write text atomically and keep the original as ``<file>.bak``."""
    backup_path = path.with_name(f"{path.name}.bak")
    if backup_path.exists():
        msg = (
            f"Backup file {backup_path} already exists. Move or remove it before "
            "running the migration again."
        )
        raise ConfigurationError(msg)
    newline = "\r\n" if "\r\n" in original else "\n"
    output = text.replace("\r\n", "\n").replace("\n", newline)
    mode = path.stat().st_mode
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(output)
            handle.flush()
            os.fsync(handle.fileno())
        tmp_path.chmod(mode)
        shutil.copy2(path, backup_path)
        tmp_path.replace(path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        if backup_path.exists():
            backup_path.unlink(missing_ok=True)
        raise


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
