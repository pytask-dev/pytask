"""Structured configuration diagnostics and their text presentation."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from _pytask.config.schema import Origin
from _pytask.config.schema import ValidationIssue

if TYPE_CHECKING:
    from collections.abc import Iterable


__all__ = [
    "file_origin",
    "format_validation_issue",
    "format_validation_issues",
]


def file_origin(file_path: Path | None, file_table: str | None, key: str) -> Origin:
    """Build an origin for a configuration-file entry."""
    table = file_table or "tool.pytask"
    if file_path is None:
        return Origin("file", key, detail="configuration file")
    ref = f"{file_path}#{table}.{key}"
    display_path = file_path
    if display_path.is_relative_to(Path.cwd()):
        display_path = display_path.relative_to(Path.cwd())
    return Origin("file", ref, detail=f"{display_path} [{table}]")


def format_validation_issue(issue: ValidationIssue) -> str:
    """Format one validation issue for terminal or exception output."""
    source = issue.origin.detail or issue.origin.ref
    location = source if issue.key is None else f"{issue.key} ({source})"
    return f"  {location}\n    {issue.message}"


def format_validation_issues(issues: Iterable[ValidationIssue]) -> str:
    """Format a non-empty collection of validation issues."""
    items = tuple(issues)
    heading = (
        "Invalid configuration"
        if len(items) == 1
        else f"{len(items)} configuration errors"
    )
    return (
        heading + ":\n" + "\n".join(format_validation_issue(issue) for issue in items)
    )
