"""Normalize experimental scheduling resources before execution."""

from __future__ import annotations

import math
import re
import warnings
from difflib import get_close_matches
from typing import TYPE_CHECKING
from typing import Any

from _pytask.stash import StashKey

if TYPE_CHECKING:
    from _pytask.config.runtime import Config
    from _pytask.node_protocols import PTask


RESOURCE_SETTINGS: StashKey[
    dict[str, tuple[dict[str, int | float], dict[str, int | float]]]
] = StashKey()
RESOURCE_WARNINGS: StashKey[set[tuple[str, str]]] = StashKey()


_ALIASES = {
    "cpus_per_task": "cpus",
    "cpus_per_worker": "cpus",
    "gpus_per_task": "gpus",
    "gpus_per_worker": "gpus",
    "memory_per_node": "memory",
    "memory_per_worker": "memory",
}


def get_task_resources(task: PTask) -> dict[str, int | float]:
    """Return a copy of the resolved request, including defaults and memory in bytes."""
    return dict(task.attributes.get("_resources", {}))


def _memory(value: str) -> int:
    match = re.fullmatch(r"([0-9]+) *(B|[KMGT]i?B)", value, re.IGNORECASE)
    if not match:
        msg = f"Expected a memory size such as 8GB or 512MiB, got {value!r}."
        raise ValueError(msg)
    unit = match[2].upper()
    return int(match[1]) * (1024 if "I" in unit else 1000) ** "BKMGT".index(unit[0])


def normalize(values: Any) -> dict[str, int | float]:
    """Normalize memory to bytes and preserve explicit zero requests."""
    if not isinstance(values, dict):
        msg = "Expected a resource mapping."
        raise TypeError(msg)
    result = {}
    for key, raw in values.items():
        value = raw
        if not isinstance(key, str) or not key.strip() or key == "n_workers":
            msg = f"Invalid resource name {key!r}. Each task uses one worker."
            raise ValueError(msg)
        if key in _ALIASES:
            msg = f"Use resource {_ALIASES[key]!r} instead of {key!r}."
            raise ValueError(msg)
        if key == "memory" and isinstance(value, str):
            value = _memory(value)
        if (
            type(value) not in (int, float)
            or value < 0
            or (
                isinstance(value, float)
                and (not math.isfinite(value) or key in {"memory", "cpus", "gpus"})
            )
        ):
            msg = f"Invalid request for resource {key!r}: {value!r}."
            raise ValueError(msg)
        result[key] = value
    return result


def resolve_resources(attributes: dict[str, Any], config: Config, name: str) -> None:
    """Apply route defaults and diagnose likely spelling mistakes once per route."""
    limits, defaults = config.stash.get(RESOURCE_SETTINGS, {}).get(name, ({}, {}))
    request = defaults | normalize(attributes.get("resources", {}))
    if not request:
        attributes.pop("_resources", None)
        return
    attributes["_resources"] = request
    for key in request.keys() & limits.keys():
        if request[key] > limits[key]:
            msg = (
                f"Request for {request[key]} {key} exceeds executor "
                f"{name!r} limit of {limits[key]}."
            )
            raise ValueError(msg)
    warned = config.stash.setdefault(RESOURCE_WARNINGS, set())
    for key in request.keys() - limits.keys():
        if key in {"cpus", "memory", "gpus"} or (name, key) in warned:
            continue
        close = get_close_matches(key, sorted(limits), n=1, cutoff=0.8)
        if close:
            warnings.warn(
                f"Resource {key!r} is unlimited on {name!r}. "
                f"Did you mean {close[0]!r}?",
                stacklevel=2,
            )
            warned.add((name, key))
