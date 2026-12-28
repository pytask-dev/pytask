"""Runtime storage with an append-only journal."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import msgspec

from _pytask.journal import JsonlJournal

if TYPE_CHECKING:
    from pathlib import Path

    from _pytask.node_protocols import PTask


class _RuntimeEntry(msgspec.Struct):
    id: str
    duration: float
    elapsed: float | None = None


class _RuntimeFile(msgspec.Struct, forbid_unknown_fields=False):
    task: list[_RuntimeEntry] = msgspec.field(default_factory=list)


class _RuntimeJournalEntry(msgspec.Struct, forbid_unknown_fields=False):
    id: str
    duration: float
    elapsed: float | None = None


def _read_runtimes(path: Path) -> _RuntimeFile | None:
    if not path.exists():
        return None
    try:
        data = msgspec.json.decode(path.read_bytes(), type=_RuntimeFile)
    except msgspec.DecodeError:
        path.unlink()
        return None
    return data


def _write_runtimes(path: Path, runtimes: _RuntimeFile) -> None:
    data = msgspec.json.encode(runtimes)
    tmp = path.with_suffix(f"{path.suffix}.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


@dataclass
class RuntimeState:
    path: Path
    journal: JsonlJournal[_RuntimeJournalEntry]
    _index: dict[str, _RuntimeEntry]
    _dirty: bool = False

    @classmethod
    def from_root(cls, root: Path) -> RuntimeState:
        path = root / ".pytask" / "runtimes.json"
        journal = JsonlJournal(
            path=path.with_suffix(".journal"), type_=_RuntimeJournalEntry
        )
        existing = _read_runtimes(path) or _RuntimeFile()
        index = {entry.id: entry for entry in existing.task}
        entries = journal.read()
        for entry in entries:
            index[entry.id] = _RuntimeEntry(
                id=entry.id, duration=entry.duration, elapsed=entry.elapsed
            )
        return cls(path=path, journal=journal, _index=index, _dirty=bool(entries))

    def update_task(
        self, task: PTask, duration: float, *, elapsed: float | None = None
    ) -> None:
        task_id = task.name
        entry = _RuntimeEntry(id=task_id, duration=duration, elapsed=elapsed)
        journal_entry = _RuntimeJournalEntry(
            id=entry.id,
            duration=entry.duration,
            elapsed=entry.elapsed,
        )
        self.journal.append(journal_entry)
        self._index[entry.id] = entry
        self._dirty = True

    def get_duration(self, task: PTask) -> float | None:
        task_id = task.name
        entry = self._index.get(task_id)
        if entry is None:
            return None
        return entry.duration

    def get_elapsed(self, task: PTask) -> float | None:
        entry = self._index.get(task.name)
        return entry.elapsed if entry else None

    def flush(self) -> None:
        if not self._dirty:
            return
        _write_runtimes(self.path, _RuntimeFile(task=list(self._index.values())))
        self.journal.delete()
        self._dirty = False
