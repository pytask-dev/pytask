"""Resolve exclusive groups within each executor during collection."""

from __future__ import annotations

from typing import TYPE_CHECKING

from _pytask.mark_utils import get_marks
from _pytask.stash import StashKey

if TYPE_CHECKING:
    from collections.abc import Collection

    from _pytask.node_protocols import PTask


GROUP_LIMITS: StashKey[dict[tuple[str, str], int]] = StashKey()


def _check_name(name: object) -> str:
    if not isinstance(name, str) or not name.strip():
        msg = "exclusive_group requires a nonempty string name."
        raise ValueError(msg)
    return name


def _check_limit(value: object, key: tuple[str, str]) -> int:
    if type(value) is not int or value < 1:
        msg = f"max_concurrent for {key} must be a positive integer."
        raise ValueError(msg)
    return value


def parse_group_limits(
    raw: object, executors: Collection[str]
) -> dict[tuple[str, str], int]:
    """Validate configured limits even for groups with no tasks yet."""
    if not isinstance(raw, dict):
        msg = "exclusive_groups must be a table keyed by executor name."
        raise TypeError(msg)
    limits = {}
    for route, groups in raw.items():
        if route not in executors or not isinstance(groups, dict):
            msg = f"Invalid executor table in exclusive_groups for {route!r}."
            raise ValueError(msg)
        for name, options in groups.items():
            key = (route, _check_name(name))
            if not isinstance(options, dict) or options.keys() - {"max_concurrent"}:
                msg = f"exclusive_groups.{route}.{name} accepts only max_concurrent."
                raise ValueError(msg)
            if "max_concurrent" in options:
                limits[key] = _check_limit(options["max_concurrent"], key)
    return limits


def resolve_groups(
    tasks: list[PTask], configured: dict[tuple[str, str], int] | None
) -> None:
    """Resolve all members together, including after a generator adds tasks."""
    limits = configured.copy() if configured is not None else {}
    members = []
    for task in tasks:
        marks = get_marks(task, "exclusive_group")
        if not marks:
            continue
        if configured is None:
            msg = "exclusive_group requires experimental.execution-engine = true."
            raise ValueError(msg)
        if len(marks) > 1:
            msg = f"{task.name} can have only one exclusive_group marker."
            raise ValueError(msg)
        mark = marks[0]
        if len(mark.args) != 1 or mark.kwargs.keys() - {"max_concurrent"}:
            msg = f"Use exclusive_group(name, max_concurrent=...) on {task.name}."
            raise ValueError(msg)
        key = (task.attributes["_executor"], _check_name(mark.args[0]))
        members.append((task, key))
        if "max_concurrent" in mark.kwargs:
            limit = _check_limit(mark.kwargs["max_concurrent"], key)
            if key in configured:
                msg = f"Duplicate max_concurrent for {key} in config and task."
                raise ValueError(msg)
            if limits.setdefault(key, limit) != limit:
                msg = (
                    f"Conflicting max_concurrent for {key}: {limits[key]} and {limit}."
                )
                raise ValueError(msg)

    for task, key in members:
        task.attributes["_exclusive_group"] = (key[1], limits.get(key, 1))
