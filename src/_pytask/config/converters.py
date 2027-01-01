"""Small converter callables used by configuration declarations."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import overload

if TYPE_CHECKING:
    from _pytask.config.schema import ConversionContext


def parse_bool(value: Any) -> bool:
    """Parse a boolean strictly without treating arbitrary strings as true."""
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


@overload
def _resolve_source_path(value: str | Path, context: ConversionContext) -> Path: ...


@overload
def _resolve_source_path(value: None, context: ConversionContext) -> None: ...


def _resolve_source_path(
    value: str | Path | None, context: ConversionContext
) -> Path | None:
    """Resolve a core path relative to the source directory, preserving ``None``."""
    if value is None:
        return None
    path = Path(value)
    return (path if path.is_absolute() else context.base_dir / path).resolve()
