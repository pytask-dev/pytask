"""Consistency checks scoped to one build."""

from __future__ import annotations

from collections import defaultdict
from itertools import count
from typing import TYPE_CHECKING
from typing import cast

from _pytask.database_utils import DatabaseSession
from _pytask.database_utils import State
from _pytask.database_utils import database_is_configured
from _pytask.exceptions import ExecutionError
from _pytask.lockfile import build_portable_task_id
from _pytask.node_protocols import PProvisionalNode
from _pytask.nodes import PathNode
from _pytask.outcomes import TaskOutcome
from _pytask.tree_util import tree_leaves

if TYPE_CHECKING:
    from pathlib import Path

    from _pytask.node_protocols import PNode
    from _pytask.node_protocols import PTask
    from _pytask.nodes import DirectoryNode
    from _pytask.session import Session

_VALID = {TaskOutcome.SUCCESS, TaskOutcome.SKIP_UNCHANGED, TaskOutcome.PERSISTENCE}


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
        self.errors: dict[str, list[str]] = defaultdict(list)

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
                    self.errors[key].append(f"Cannot verify {role} {node.name!r}: {e}")
                    continue
                after = final[signature]
                if after != before:
                    change = "disappeared" if after is None else "changed"
                    self.errors[key].append(
                        f"The {role} {node.name!r} {change} during the build."
                    )

    def check_directories(self, session: Session) -> set[tuple[str, str]]:
        """Report each directory change once per consumer, input and producer."""
        removed: set[tuple[str, str]] = set()
        dag = session.dag
        for key, arg, node, original in self.directories:
            label = (
                f"Directory dependency {arg!r} ({node.pattern!r}) in {node.root_dir}"
            )
            try:
                final = set(node.collect())
            except OSError as e:
                self.errors[key].append(f"Cannot verify {label}: {e}")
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

            for (change, writer), paths in groups.items():
                detail = _directory_advice(session, key, writer, change)
                noun = "file" if len(paths) == 1 else "files"
                assert node.root_dir is not None
                names = [str(path.relative_to(node.root_dir)) for path in paths[:10]]
                if len(paths) > len(names):
                    names.append(f"… and {len(paths) - len(names)} more")
                listing = "\n    ".join(names)
                self.errors[key].append(
                    f"{label} {change} {len(paths)} {noun} during the build."
                    f"\n    {listing}\n{detail}"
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
                        f"Setup began before producer {name!r} finished "
                        f"for dependency {dependency!r}."
                    )

    def validate(self, session: Session) -> None:
        self.check_order(session)
        removed = self.check_directories(session)
        self.check_states(removed)
        affected = []
        for report in session.execution_reports:
            messages = self.errors.get(report.task.signature)
            if messages and report.outcome in _VALID:
                session.dag_integrity_errors.extend(
                    f"{report.task.name}: {message}" for message in messages
                )
                affected.append(report.task)
        if affected:
            invalidate_task_states(session, affected)


def _directory_advice(
    session: Session, consumer: str, writer: str | None, change: str
) -> str:
    from _pytask.provisional_utils import ordering_hint  # noqa: PLC0415

    dag = session.dag
    producer = cast("PTask", dag.nodes[writer]) if writer is not None else None
    advice = [f"Declared producer: {producer.name!r}."] if producer else []
    if change == "lost":
        advice.append(
            "Check whether another task or an external process removed these "
            "inputs. Keep them available throughout the build."
        )
    else:
        advice.append("The task did not receive these files as inputs.")
        if producer is None:
            advice.append(
                "If a task creates these inputs, declare them as its products. "
                "Otherwise, check for changes outside pytask."
            )
        elif hint := ordering_hint(session, dag, consumer, producer):
            advice.append(f"For inputs, add {hint} to {dag.nodes[consumer].name!r}.")
        advice.append(
            "For generated results, use separate input and output directories "
            "or narrow the input pattern."
        )
    return " ".join(advice)


def invalidate_task_states(session: Session, tasks: list[PTask]) -> None:
    """Discard saved results that can no longer be trusted."""
    lock = session.config.get("lockfile_state")
    if lock is not None:
        lock.remove_task_entries(
            {build_portable_task_id(task, lock.root) for task in tasks}
        )
    if database_is_configured():
        with DatabaseSession() as db:
            for task in tasks:
                db.query(State).filter_by(task=task.signature).delete()
            db.commit()
