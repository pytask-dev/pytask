"""Typed keys for process-local state shared by core hooks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from _pytask.stash import StashKey

if TYPE_CHECKING:
    from collections.abc import Callable

    from _pytask.executors import Executor
    from _pytask.executors import ExecutorRegistry
    from _pytask.lockfile import LockfileState


LOCKFILE_STATE: StashKey[LockfileState] = StashKey()
EXECUTOR_REGISTRY: StashKey[ExecutorRegistry] = StashKey()
EXECUTOR_FACTORIES: StashKey[dict[str, Callable[..., Executor]]] = StashKey()
GROUP_LIMITS = StashKey[dict[tuple[str, str], int]]()
SHARED_CAPTURE = StashKey[bool]()
PROGRESS_ROUTES = StashKey[set[str]]()
RESOURCE_WARNINGS = StashKey[set[tuple[str, str]]]()
RESOURCE_SETTINGS = StashKey[
    dict[str, tuple[dict[str, int | float], dict[str, int | float]]]
]()
