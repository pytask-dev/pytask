"""Consistency checks scoped to one build."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING
from typing import cast

from _pytask.exceptions import ExecutionError
from _pytask.lockfile import build_portable_task_id
from _pytask.node_protocols import PProvisionalNode
from _pytask.nodes import PathNode
from _pytask.outcomes import TaskOutcome
from _pytask.traceback import exception_summary
from _pytask.tree_util import tree_leaves

if TYPE_CHECKING:
    from pathlib import Path

    from _pytask.node_protocols import PNode
    from _pytask.node_protocols import PTask
    from _pytask.nodes import DirectoryNode
    from _pytask.session import Session

_VALID = {TaskOutcome.SUCCESS, TaskOutcome.SKIP_UNCHANGED, TaskOutcome.PERSISTENCE}


@dataclass(frozen=True)
class DirectoryChange:
    gained: bool
    files: tuple[str, ...]
    omitted: int
    producer: PTask | None


@dataclass(frozen=True)
class IntegrityIssue:
    """Keep terminal details alongside the plain session diagnostic."""

    message: str
    title: str
    subject: str
    changes: tuple[DirectoryChange, ...] = ()
    producer: PTask | None = None
    advice: tuple[str, ...] = ()
    error: Exception | None = None


def _verification_error(role: str, subject: str, error: Exception) -> IntegrityIssue:
    summary = exception_summary((type(error), error, error.__traceback__))
    title = f"Cannot verify {role}"
    return IntegrityIssue(
        f"{title} {subject!r}: {summary}", title, subject, error=error
    )


class DAGIntegrity:
    """Track observations at task boundaries independently of persisted states."""

    def __init__(self) -> None:
        self.events = count()
        self.started: dict[str, int] = {}
        self.finished: dict[str, int] = {}
        self.directories: list[tuple[str, str, DirectoryNode, set[Path]]] = []
        self.checked: dict[str, dict[str, str | None]] = {}
        self.states: dict[str, list[tuple[str, str, PNode, str | None]]] = defaultdict(
            list
        )
        self.errors: dict[str, list[IntegrityIssue]] = defaultdict(list)
        self.diagnostics: dict[str, tuple[PTask, IntegrityIssue]] = {}

    def snapshot(self, task: PTask, role: str, known: dict[str, str | None]) -> None:
        """Reuse the states read by freshness, persistence or product checks."""
        nodes = task.depends_on if role == "dependency" else task.produces
        observations = self.states[task.signature]
        for node in cast("list[PNode | PProvisionalNode]", tree_leaves(nodes)):
            if isinstance(node, PProvisionalNode):
                continue
            key = node.signature
            # Forced tasks and generators bypass normal freshness checks.
            state = known[key] if key in known else node.state()
            observations.append((role, key, node, state))

    def check_inputs(self, session: Session, task: PTask) -> None:
        """Reject stale results before recording success or releasing consumers."""
        try:
            self.checked[task.signature] = self._read_inputs(task.signature)
        except Exception:
            # Even an older successful entry may now describe invalid products.
            invalidate_task_states(session, [task])
            raise

    def _read_inputs(self, key: str) -> dict[str, str | None]:
        checked: dict[str, str | None] = {}
        for role, signature, node, before in self.states.get(key, ()):
            if role != "dependency":
                continue
            if signature not in checked:
                checked[signature] = node.state()
            if checked[signature] != before:
                msg = f"The dependency {node.name!r} changed during task execution."
                raise ExecutionError(msg)
        return checked

    def check_states(self, removed: set[tuple[str, str]]) -> None:
        final: dict[str, str | None] = {}
        for key, observations in self.states.items():
            for role, signature, node, before in observations:
                # The directory report already identifies these missing inputs.
                if removed and role == "dependency" and (key, signature) in removed:
                    continue
                try:
                    if signature not in final:
                        final[signature] = node.state()
                except Exception as e:  # noqa: BLE001 - custom node state errors
                    self.errors[key].append(_verification_error(role, node.name, e))
                    continue
                after = final[signature]
                if after != before:
                    change = "disappeared" if after is None else "changed"
                    self.errors[key].append(
                        IntegrityIssue(
                            f"The {role} {node.name!r} {change} during the build.",
                            f"{role.capitalize()} {change} during the build",
                            node.name,
                        )
                    )

    def check_directories(self, session: Session) -> set[tuple[str, str]]:
        """Collect one diagnostic per consumer and directory dependency."""
        removed: set[tuple[str, str]] = set()
        dag = session.dag
        for key, arg, node, original in self.directories:
            assert node.root_dir is not None
            root = node.root_dir
            if root.is_relative_to(session.config["root"]):
                root = root.relative_to(session.config["root"])
            subject = f"{arg} · {root / node.pattern}"
            try:
                final = set(node.collect())
            except OSError as e:
                self.errors[key].append(
                    _verification_error("directory dependency", subject, e)
                )
                continue

            groups: dict[tuple[str, str | None], list[Path]] = defaultdict(list)
            for path in sorted(original ^ final):
                signature = PathNode.from_path(path).signature
                change = "gained" if path in final else "lost"
                if path in original:
                    removed.add((key, signature))
                # DAG validation guarantees at most one producer per file.
                writer = (
                    next(dag.predecessors(signature), None)
                    if signature in dag.nodes
                    else None
                )
                groups[change, writer].append(path)

            if groups:
                self.errors[key].append(
                    _directory_issue(session, key, subject, node.root_dir, groups)
                )
        return removed

    def check_order(self, session: Session) -> None:
        """Check logical intervals, including overlapping tasks finishing in order."""
        from _pytask.provisional_utils import _input_producers  # noqa: PLC0415

        for key, start in self.started.items():
            if (
                key not in self.finished
                or session._task_reports[key].outcome not in _VALID
            ):
                continue
            for dependency, producer in _input_producers(session.dag, key):
                if (
                    producer in self.finished
                    and session._task_reports[producer].outcome in _VALID
                    and self.finished[producer] > start
                ):
                    name = session.dag.nodes[producer].name
                    self.errors[key].append(
                        IntegrityIssue(
                            f"Setup began before producer {name!r} finished "
                            f"for dependency {dependency!r}.",
                            "Task setup started before its producer finished",
                            dependency,
                            producer=cast("PTask", session.dag.nodes[producer]),
                        )
                    )

    def validate(self, session: Session) -> None:
        self.check_order(session)
        removed = self.check_directories(session)
        self.check_states(removed)
        affected = []
        for report in session.execution_reports:
            messages = self.errors.get(report.task.signature)
            if messages and report.outcome in _VALID:
                for issue in messages:
                    message = f"{report.task.name}: {issue.message}"
                    session.dag_integrity_errors.append(message)
                    self.diagnostics[message] = (report.task, issue)
                affected.append(report.task)
        if affected:
            invalidate_task_states(session, affected)


def _directory_issue(
    session: Session,
    consumer: str,
    subject: str,
    root: Path,
    groups: dict[tuple[str, str | None], list[Path]],
) -> IntegrityIssue:
    from _pytask.provisional_utils import ordering_hint  # noqa: PLC0415

    changes = []
    lines = [f"Directory dependency {subject} changed during the build."]
    advice = []
    gained = sum(
        len(paths) for (change, _), paths in groups.items() if change == "gained"
    )
    for (change, writer), paths in sorted(
        groups.items(), key=lambda item: item[0][0] == "gained"
    ):
        producer = cast("PTask", session.dag.nodes[writer]) if writer else None
        names = tuple(str(path.relative_to(root)) for path in paths[:10])
        omitted = len(paths) - len(names)
        changes.append(DirectoryChange(change == "gained", names, omitted, producer))
        noun = "file" if len(paths) == 1 else "files"
        lines.append(f"{change} {len(paths)} {noun}")
        lines.extend(f"    {name}" for name in names)
        if omitted:
            lines.append(f"    … and {omitted} more")
        if producer:
            lines.append(f"Declared producer: {producer.name!r}.")
        if change == "lost":
            advice.append("Keep input files available throughout the build.")
            continue
        if producer is None:
            advice.append(
                "If the new file is an input, declare it as a product of its task."
                if gained == 1
                else "If the new files are inputs, declare them as products of the "
                "tasks that create them."
            )
        elif hint := ordering_hint(session, session.dag, consumer, producer):
            condition = (
                "If the new file is an input"
                if gained == 1
                else f"If you need inputs from {producer.name}"
            )
            advice.append(f"{condition}, add {hint}.")
    if gained:
        condition = (
            "If the new file is not an input"
            if gained == 1
            else "If the new files are not inputs"
        )
        advice.append(
            f"{condition}, separate input and output directories "
            "or narrow the input pattern."
        )
    hints = tuple(dict.fromkeys(advice))
    lines.extend(f"• {hint}" for hint in hints)
    return IntegrityIssue(
        "\n".join(lines),
        "Directory dependency changed",
        subject,
        tuple(changes),
        advice=hints,
    )


def invalidate_task_states(session: Session, tasks: list[PTask]) -> None:
    """Discard saved results that can no longer be trusted."""
    lock = session.config.get("lockfile_state")
    if lock is not None:
        lock.remove_task_entries(
            {build_portable_task_id(task, lock.root) for task in tasks}, journal=True
        )
