"""Small converter callables used by configuration declarations."""

from __future__ import annotations

from typing import Any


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
