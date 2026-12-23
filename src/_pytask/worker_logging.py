"""Route logging records to the current task, including concurrent workers."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextlib import suppress
from contextvars import ContextVar
from copy import copy
from logging.handlers import QueueHandler
from queue import SimpleQueue
from threading import RLock
from typing import TYPE_CHECKING
from typing import Any

if TYPE_CHECKING:
    from collections.abc import Generator

_target: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "pytask_logs", default=None
)


def _portable(value: Any) -> Any:
    if type(value) in (str, int, float, bool, type(None)):
        return value
    with suppress(Exception):
        return str(value)
    return f"<{type(value).__name__}>"


class _Router(QueueHandler):
    def emit(self, record: logging.LogRecord) -> None:
        target = _target.get()
        if target is not None:
            try:
                prepared = self.prepare(copy(record))
                target.append({k: _portable(v) for k, v in vars(prepared).items()})
            except Exception:  # noqa: BLE001
                self.handleError(record)

    def __init__(self) -> None:
        super().__init__(SimpleQueue())
        self.users = 0
        self.original = logging.NOTSET
        self.guard = RLock()

    @contextmanager
    def active(self, level: int) -> Generator[None, None, None]:
        root = logging.getLogger()
        with self.guard:
            # All executors in a build share one logging configuration.
            if self.users == 0:
                self.original = root.level
                root.addHandler(self)
                root.setLevel(min(self.original, level))
            self.users += 1
        try:
            yield
        finally:
            with self.guard:
                self.users -= 1
                if self.users == 0:
                    root.removeHandler(self)
                    root.setLevel(self.original)


_router = _Router()


@contextmanager
def capture_logs(
    records: list[dict[str, Any]], level: int | None
) -> Generator[None, None, None]:
    """Collect transferable records without serializing coordinator handlers."""
    if level is None:
        yield
        return
    with _router.active(level):
        token = _target.set(records)
        try:
            yield
        finally:
            _target.reset(token)
