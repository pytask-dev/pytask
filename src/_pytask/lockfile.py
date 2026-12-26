"""Support for the pytask lock file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from dataclasses import field
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

import msgspec
from packaging.version import InvalidVersion
from packaging.version import Version
from upath import UPath

from _pytask.journal import JsonlJournal
from _pytask.node_protocols import PNode
from _pytask.node_protocols import PPathNode
from _pytask.node_protocols import PTask
from _pytask.node_protocols import PTaskWithPath
from _pytask.nodes import PythonNode
from _pytask.outcomes import ExitCode
from _pytask.pluginmanager import hookimpl
from _pytask.tree_util import tree_leaves

if TYPE_CHECKING:
    from _pytask.session import Session
    from _pytask.typing import NodePath

CURRENT_LOCKFILE_VERSION = "1"


class LockfileError(Exception):
    """Raised when reading or writing a lockfile fails."""


class LockfileVersionError(LockfileError):
    """Raised when a lockfile version is not supported."""


class _TaskEntry(msgspec.Struct):
    id: str
    state: str
    depends_on: dict[str, str] = msgspec.field(default_factory=dict)
    produces: dict[str, str] = msgspec.field(default_factory=dict)


class _Lockfile(msgspec.Struct, forbid_unknown_fields=False):
    lock_version: str = msgspec.field(name="lock-version")
    task: list[_TaskEntry] = msgspec.field(default_factory=list)


class _JournalEntry(msgspec.Struct):
    lock_version: str = msgspec.field(name="lock-version")
    id: str
    state: str
    depends_on: dict[str, str] = msgspec.field(default_factory=dict)
    produces: dict[str, str] = msgspec.field(default_factory=dict)


def _should_initialize_lockfile_state(command: str | None) -> bool:
    return command in (None, "build", "lock")


def _should_validate_lockfile_ids(command: str | None) -> bool:
    return command in (None, "build", "collect", "lock")


def _encode_node_path(path: tuple[str | int, ...]) -> str:
    return msgspec.json.encode(path).decode()


def _relative_path(path: NodePath, root: Path) -> str:
    if isinstance(path, UPath) and path.protocol:
        return str(path)
    local_path = Path(str(path)) if isinstance(path, UPath) else path
    try:
        rel = os.path.relpath(local_path, root)
    except ValueError:
        return local_path.as_posix()
    return Path(rel).as_posix()


def build_portable_task_id(task: PTask, root: Path) -> str:
    if isinstance(task, PTaskWithPath):
        base_name = getattr(task, "base_name", None) or task.name
        return f"{_relative_path(task.path, root)}::{base_name}"
    return task.name


def _build_portable_task_id_from_parts(
    task_path: Path | None, task_name: str, root: Path
) -> str:
    if task_path is None:
        return task_name
    return f"{_relative_path(task_path, root)}::{task_name}"


def build_portable_node_id(node: PNode, root: Path) -> str:
    if isinstance(node, PythonNode) and node.node_info:
        task_id = _build_portable_task_id_from_parts(
            node.node_info.task_path, node.node_info.task_name, root
        )
        node_id = f"{task_id}::{node.node_info.arg_name}"
        if node.node_info.path:
            suffix = _encode_node_path(node.node_info.path)
            node_id = f"{node_id}::{suffix}"
        return node_id
    if isinstance(node, PPathNode):
        return _relative_path(node.path, root)
    return node.name


def _journal(path: Path) -> JsonlJournal[_JournalEntry]:
    return JsonlJournal(
        path=path.with_suffix(f"{path.suffix}.journal"), type_=_JournalEntry
    )


def _read_journal_entries(journal: JsonlJournal[_JournalEntry]) -> list[_JournalEntry]:
    entries = journal.read()
    current_version = Version(CURRENT_LOCKFILE_VERSION)
    for entry in entries:
        try:
            entry_version = Version(entry.lock_version)
        except InvalidVersion:
            msg = f"Invalid lock-version {entry.lock_version!r}."
            raise LockfileVersionError(msg) from None
        if entry_version != current_version:
            msg = (
                f"Unsupported lock-version {entry.lock_version!r}. "
                f"Current version is {CURRENT_LOCKFILE_VERSION}."
            )
            raise LockfileVersionError(msg)
    return entries


def read_lockfile(path: Path) -> _Lockfile | None:
    if not path.exists():
        return None

    try:
        raw = msgspec.toml.decode(path.read_bytes())
    except msgspec.DecodeError:
        msg = "Lockfile has invalid format."
        raise LockfileError(msg) from None
    if not isinstance(raw, dict):
        msg = "Lockfile has invalid format."
        raise LockfileError(msg)

    version = raw.get("lock-version")
    if not isinstance(version, str):
        msg = "Lockfile is missing 'lock-version'."
        raise LockfileError(msg)

    try:
        parsed_version = Version(version)
    except InvalidVersion:
        msg = f"Invalid lock-version {version!r}."
        raise LockfileVersionError(msg) from None

    if parsed_version != Version(CURRENT_LOCKFILE_VERSION):
        msg = (
            f"Unsupported lock-version {version!r}. "
            f"Current version is {CURRENT_LOCKFILE_VERSION}."
        )
        raise LockfileVersionError(msg)

    try:
        return msgspec.toml.decode(path.read_bytes(), type=_Lockfile)
    except msgspec.DecodeError:
        msg = "Lockfile has invalid format."
        raise LockfileError(msg) from None


def _normalize_lockfile(lockfile: _Lockfile) -> _Lockfile:
    tasks = []
    for task in sorted(lockfile.task, key=lambda entry: entry.id):
        depends_on = {key: task.depends_on[key] for key in sorted(task.depends_on)}
        produces = {key: task.produces[key] for key in sorted(task.produces)}
        tasks.append(
            _TaskEntry(
                id=task.id,
                state=task.state,
                depends_on=depends_on,
                produces=produces,
            )
        )
    return _Lockfile(lock_version=CURRENT_LOCKFILE_VERSION, task=tasks)


def write_lockfile(path: Path, lockfile: _Lockfile) -> None:
    normalized = _normalize_lockfile(lockfile)
    data = msgspec.toml.encode(normalized)
    tmp = path.with_suffix(f"{path.suffix}.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _apply_journal(lockfile: _Lockfile, entries: list[_JournalEntry]) -> _Lockfile:
    if not entries:
        return lockfile
    task_index = {task.id: task for task in lockfile.task}
    for entry in entries:
        task_index[entry.id] = _TaskEntry(
            id=entry.id,
            state=entry.state,
            depends_on=entry.depends_on,
            produces=entry.produces,
        )
    return _Lockfile(
        lock_version=CURRENT_LOCKFILE_VERSION,
        task=list(task_index.values()),
    )


def _build_task_entry(session: Session, task: PTask, root: Path) -> _TaskEntry | None:
    task_state = task.state()
    if task_state is None:
        return None

    dag = session.dag
    predecessors = set(dag.predecessors(task.signature))
    successors = set(dag.successors(task.signature))

    # Reuse the exact input states verified during teardown.
    audit = session._dag_integrity
    checked = audit.checked.get(task.signature, {}) if audit else {}
    depends_on: dict[str, str] = {}
    for node_signature in predecessors:
        node = dag.nodes[node_signature]
        if not isinstance(node, (PNode, PTask)):
            continue
        state = checked[node_signature] if node_signature in checked else node.state()
        if state is None:
            continue
        node_id = (
            build_portable_task_id(node, root)
            if isinstance(node, PTask)
            else build_portable_node_id(node, root)
        )
        depends_on[node_id] = state

    produces: dict[str, str] = {}
    for node_signature in successors:
        node = dag.nodes[node_signature]
        if not isinstance(node, (PNode, PTask)):
            continue
        state = node.state()
        if state is None:
            continue
        node_id = (
            build_portable_task_id(node, root)
            if isinstance(node, PTask)
            else build_portable_node_id(node, root)
        )
        produces[node_id] = state

    return _TaskEntry(
        id=build_portable_task_id(task, root),
        state=task_state,
        depends_on=depends_on,
        produces=produces,
    )


def _raise_error_if_lockfile_ids_are_ambiguous(tasks: list[PTask], root: Path) -> None:
    errors: list[str] = []

    for task in tasks:
        task_id = build_portable_task_id(task, root)
        seen: dict[str, tuple[str, str, str]] = {}

        dependencies = (
            ("dependency", node)
            for node in tree_leaves(task.depends_on)
            if isinstance(node, PNode)
        )
        products = (
            ("product", node)
            for node in tree_leaves(task.produces)
            if isinstance(node, PNode)
        )

        for kind, node in chain(dependencies, products):
            node_id = build_portable_node_id(node, root)
            current = (node.signature, kind, node.name)
            previous = seen.get(node_id)
            if previous is None:
                seen[node_id] = current
                continue

            previous_signature, previous_kind, previous_name = previous
            current_signature, current_kind, current_name = current

            if previous_signature != current_signature:
                errors.append(
                    f"- task {task_id!r}: lockfile id {node_id!r} is used by "
                    f"{previous_kind} {previous_name!r} (signature "
                    f"{previous_signature[:8]}...) and {current_kind} "
                    f"{current_name!r} (signature {current_signature[:8]}...)."
                )

    if errors:
        msg = (
            "Ambiguous lockfile ids detected. Each dependency/product must map to a "
            "unique lockfile id within a task.\n\n" + "\n".join(errors)
        )
        raise ValueError(msg)


@dataclass
class LockfileState:
    path: Path
    root: Path
    use_lockfile_for_skip: bool
    lockfile: _Lockfile
    _task_index: dict[str, _TaskEntry] = field(init=False, default_factory=dict)
    _node_index: dict[str, dict[str, str]] = field(init=False, default_factory=dict)
    _dirty: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        self._rebuild_indexes()

    @classmethod
    def from_path(cls, path: Path, root: Path) -> LockfileState:
        existing = read_lockfile(path)
        journal = _journal(path)
        journal_entries = _read_journal_entries(journal)
        if existing is None:
            lockfile = _Lockfile(
                lock_version=CURRENT_LOCKFILE_VERSION,
                task=[],
            )
            lockfile = _apply_journal(lockfile, journal_entries)
            state = cls(
                path=path,
                root=root,
                use_lockfile_for_skip=bool(journal_entries),
                lockfile=lockfile,
            )
            if journal_entries:
                state._dirty = True
            return state
        lockfile = _apply_journal(existing, journal_entries)
        state = cls(
            path=path,
            root=root,
            use_lockfile_for_skip=True,
            lockfile=lockfile,
        )
        if journal_entries:
            state._dirty = True
        return state

    def _rebuild_indexes(self) -> None:
        self._task_index = {task.id: task for task in self.lockfile.task}
        self._node_index = {}
        for task in self.lockfile.task:
            nodes = {**task.depends_on, **task.produces}
            self._node_index[task.id] = nodes

    def get_task_entry(self, task_id: str) -> _TaskEntry | None:
        return self._task_index.get(task_id)

    def get_node_state(self, task_id: str, node_id: str) -> str | None:
        return self._node_index.get(task_id, {}).get(node_id)

    def task_ids(self) -> set[str]:
        return set(self._task_index)

    def _update_from_task_index(self) -> None:
        self.lockfile = _Lockfile(
            lock_version=CURRENT_LOCKFILE_VERSION,
            task=list(self._task_index.values()),
        )
        self._rebuild_indexes()
        self._dirty = True

    def update_task(self, session: Session, task: PTask) -> None:
        entry = _build_task_entry(session, task, self.root)
        if entry is None:
            return
        existing = self._task_index.get(entry.id)
        if existing == entry:
            return
        self._task_index[entry.id] = entry
        self.lockfile = _Lockfile(
            lock_version=CURRENT_LOCKFILE_VERSION,
            task=list(self._task_index.values()),
        )
        self._rebuild_indexes()
        journal = _journal(self.path)
        journal.append(
            _JournalEntry(
                lock_version=CURRENT_LOCKFILE_VERSION,
                id=entry.id,
                state=entry.state,
                depends_on=entry.depends_on,
                produces=entry.produces,
            )
        )
        self._dirty = True

    def set_task_entries(self, entries: list[_TaskEntry]) -> list[str]:
        changed = []
        for entry in entries:
            existing = self._task_index.get(entry.id)
            if existing == entry:
                continue
            self._task_index[entry.id] = entry
            changed.append(entry.id)
        if changed:
            self._update_from_task_index()
        return changed

    def remove_task_entries(self, task_ids: set[str]) -> list[str]:
        removed = []
        for task_id in task_ids:
            if task_id in self._task_index:
                del self._task_index[task_id]
                removed.append(task_id)
        if removed:
            self._update_from_task_index()
        return removed

    def rebuild_from_session(self, session: Session) -> None:
        if session.dag is None:
            return
        tasks = []
        for task in session.tasks:
            entry = _build_task_entry(session, task, self.root)
            if entry is not None:
                tasks.append(entry)
        self.lockfile = _Lockfile(
            lock_version=CURRENT_LOCKFILE_VERSION,
            task=tasks,
        )
        self._rebuild_indexes()
        write_lockfile(self.path, self.lockfile)
        _journal(self.path).delete()
        self._dirty = False

    def flush(self) -> None:
        if not self._dirty:
            return
        write_lockfile(self.path, self.lockfile)
        _journal(self.path).delete()
        self._dirty = False


@hookimpl
def pytask_post_parse(config: dict[str, Any]) -> None:
    """Initialize the lockfile state."""
    if not _should_initialize_lockfile_state(config.get("command")):
        return
    path = config["root"] / "pytask.lock"
    config["lockfile_path"] = path
    config["lockfile_state"] = LockfileState.from_path(path, config["root"])


@hookimpl(trylast=True)
def pytask_collect_modify_tasks(session: Session, tasks: list[PTask]) -> None:
    """Validate that lockfile ids are unambiguous for collected tasks."""
    if not _should_validate_lockfile_ids(session.config.get("command")):
        return
    _raise_error_if_lockfile_ids_are_ambiguous(tasks, session.config["root"])


@hookimpl
def pytask_unconfigure(session: Session) -> None:
    """Optionally rewrite the lockfile to drop stale entries."""
    if session.config.get("command") != "build":
        return
    if session.config.get("dry_run"):
        return
    if session.config.get("explain"):
        return
    if session.exit_code != ExitCode.OK:
        lockfile_state = session.config.get("lockfile_state")
        if lockfile_state is None:
            return
        lockfile_state.flush()
        return
    lockfile_state = session.config.get("lockfile_state")
    if lockfile_state is None:
        return
    lockfile_state.flush()
