"""Consistency checks scoped to one build."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING
from typing import cast

from _pytask.database_utils import DatabaseSession
from _pytask.database_utils import State
from _pytask.database_utils import database_is_configured
from _pytask.lockfile import build_portable_task_id
from _pytask.node_protocols import PProvisionalNode
from _pytask.outcomes import TaskOutcome
from _pytask.tree_util import tree_leaves

if TYPE_CHECKING:
    from _pytask.node_protocols import PNode
    from _pytask.node_protocols import PTask
    from _pytask.session import Session

_VALID = {TaskOutcome.SUCCESS, TaskOutcome.SKIP_UNCHANGED, TaskOutcome.PERSISTENCE}


class DAGIntegrity:
    """Track observations at task boundaries independently of persisted states."""

    def __init__(self) -> None:
        self.states: dict[str, list[tuple[str, PNode, str | None]]] = defaultdict(list)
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
            observations.append((role, node, state))

    def check_states(self) -> None:
        final: dict[str, str | None] = {}
        for key, observations in self.states.items():
            for role, node, before in observations:
                signature = node.signature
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

    def validate(self, session: Session) -> None:
        self.check_states()
        affected = []
        for report in session.execution_reports:
            messages = self.errors.get(report.task.signature)
            if messages and report.outcome in _VALID:
                session.dag_integrity_errors.extend(
                    f"{report.task.name}: {message}" for message in messages
                )
                affected.append(report.task)
        if affected:
            _invalidate(session, affected)


def _invalidate(session: Session, tasks: list[PTask]) -> None:
    """Prevent a successful per-task update from hiding a later violation."""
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
