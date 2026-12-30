"""Small converter callables used by configuration declarations."""

from __future__ import annotations

import enum
from collections.abc import Callable
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from typing import TypeVar

__all__ = [
    "enum_converter",
    "parse_bool",
    "parse_float",
    "parse_int",
    "parse_list",
    "parse_mapping",
    "parse_optional_path",
    "parse_optional_str",
    "parse_path",
    "parse_str",
]

E = TypeVar("E", bound=enum.Enum)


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


def parse_str(value: Any) -> str:
    """Convert a non-null value to a string."""
    if value is None:
        msg = "Expected a string, got None."
        raise ValueError(msg)
    return str(value)


def parse_optional_str(value: Any) -> str | None:
    """Convert a value to a string while preserving an intentional None."""
    if value is None:
        return None
    return str(value)


def parse_int(value: Any) -> int:
    """Convert a non-null value to an integer."""
    if value is None:
        msg = "Expected an integer, got None."
        raise ValueError(msg)
    return int(value)


def parse_float(value: Any) -> float:
    """Convert a non-null value to a float."""
    if value is None:
        msg = "Expected a float, got None."
        raise ValueError(msg)
    return float(value)


def parse_path(value: Any) -> Path:
    """Convert a non-null value to a path."""
    if value is None:
        msg = "Expected a path, got None."
        raise ValueError(msg)
    return Path(value)


def parse_optional_path(value: Any) -> Path | None:
    """Convert a value to a path while preserving an intentional None."""
    if value is None:
        return None
    return Path(value)


def parse_list(value: Any) -> list[Any]:
    """Copy a list or tuple without splitting strings into characters."""
    if not isinstance(value, (list, tuple)):
        msg = f"Expected a list, got {value!r}."
        raise TypeError(msg)
    return list(value)


def parse_mapping(value: Any) -> Any:
    """Validate a mapping/table value."""
    if not isinstance(value, Mapping):
        msg = f"Expected a table, got {value!r}."
        raise TypeError(msg)
    return value


def enum_converter(enum_type: type[E]) -> Callable[[Any], E]:
    """Create a converter that validates values against an enum."""

    def convert(value: Any) -> E:
        if isinstance(value, enum_type):
            return value
        try:
            return enum_type(value)
        except (TypeError, ValueError):
            values = [member.value for member in enum_type]
            msg = (
                f"Value {value!r} is not a valid {enum_type!r}. "
                f"Valid values are {values}."
            )
            raise ValueError(msg) from None

    convert.__name__ = enum_type.__name__
    setattr(convert, "__pytask_type_name__", "choice")  # noqa: B010
    return convert
