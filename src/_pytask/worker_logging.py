"""Route logging records to the current task, including concurrent workers."""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from contextlib import suppress
from contextvars import ContextVar
from copy import copy
from datetime import date
from datetime import datetime
from datetime import timezone
from decimal import Decimal
from logging.handlers import QueueHandler
from pathlib import Path
from queue import SimpleQueue
from threading import RLock
from typing import TYPE_CHECKING
from typing import Any
from typing import Protocol
from typing import TypeAlias

if TYPE_CHECKING:
    from collections.abc import Generator

PathType = type(Path())
WorkerLog: TypeAlias = logging.LogRecord | dict[str, Any]


class LogSink(Protocol):
    def emit(self, record: logging.LogRecord) -> None: ...


_target: ContextVar[LogSink | None] = ContextVar("pytask_logs", default=None)


def _portable(value: Any) -> Any:
    if type(value) in (str, int, float, bool, type(None), Decimal, date, PathType):
        return value
    if type(value) is datetime and type(value.tzinfo) in (type(None), timezone):
        return value
    with suppress(Exception):
        return str(value)
    return f"<{type(value).__name__}>"


class LocalLogSink:
    def __init__(self, records: list[WorkerLog]) -> None:
        self.records = records

    def emit(self, record: logging.LogRecord) -> None:
        snapshot = copy(record)
        snapshot.msg = record.getMessage()
        snapshot.args = None
        self.records.append(snapshot)
        if _router.session is not None and _router.owner == os.getpid():
            _router.session.emit(snapshot)


class BufferedLogSink:
    def __init__(self, records: list[WorkerLog]) -> None:
        self.records = records

    def emit(self, record: logging.LogRecord) -> None:
        prepared = _router.prepare(copy(record))
        self.records.append({k: _portable(v) for k, v in vars(prepared).items()})


class _Router(QueueHandler):
    def emit(self, record: logging.LogRecord) -> None:
        target = _target.get() or self.exclusive
        if target is None and self.owner == os.getpid():
            target = self.session
        try:
            if target is not None:
                target.emit(record)
            else:
                self._fallback(record)
        except Exception:  # noqa: BLE001
            with suppress(Exception):
                self.handleError(record)

    def _fallback(self, record: logging.LogRecord) -> None:
        # Our presence on the root suppresses logging.lastResort. Restore it
        # only if no other handler would have seen this record without us.
        fallback = logging.lastResort
        if fallback is None or record.levelno < fallback.level:
            return
        logger: logging.Logger | None = logging.getLogger(record.name)
        while logger is not None:
            if any(handler is not self for handler in logger.handlers):
                return
            logger = logger.parent
        fallback.handle(record)

    def __init__(self) -> None:
        super().__init__(SimpleQueue())
        self.exclusive: LogSink | None = None
        self.session: LogSink | None = None
        self.owner = 0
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
def session_logs(sink: LogSink) -> Generator[None, None, None]:
    """Route unattributed logs only to destinations owned by this process."""
    previous = _router.session, _router.owner
    _router.session, _router.owner = sink, os.getpid()
    try:
        yield
    finally:
        _router.session, _router.owner = previous


@contextmanager
def capture_logs(
    records: list[WorkerLog],
    level: int | None,
    *,
    local: bool = False,
    exclusive: bool = False,
) -> Generator[None, None, None]:
    """Collect transferable records without serializing coordinator handlers."""
    if level is None:
        yield
        return
    with _router.active(level):
        sink = LocalLogSink(records) if local else BufferedLogSink(records)
        token = _target.set(sink)
        if exclusive:
            previous = _router.exclusive
            _router.exclusive = sink
        try:
            yield
        finally:
            if exclusive:
                _router.exclusive = previous
            _target.reset(token)
