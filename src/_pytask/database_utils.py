"""Contains utilities for the database."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from typing import Literal

from sqlalchemy import create_engine
from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import sessionmaker

from _pytask.dag_utils import node_and_neighbors
from _pytask.node_protocols import PProvisionalNode

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from _pytask.node_protocols import PNode
    from _pytask.node_protocols import PTask
    from _pytask.session import Session


__all__ = [
    "BaseTable",
    "DatabaseSession",
    "configure_database_if_present",
    "create_database",
    "database_is_configured",
    "get_node_change_info",
    "update_states_in_database",
]


DatabaseSession = sessionmaker()
_ENGINE: Engine | None = None


class BaseTable(DeclarativeBase):
    pass


class State(BaseTable):
    """Represent the state of a node in relation to a task."""

    __tablename__ = "state"

    task: Mapped[str] = mapped_column(primary_key=True)
    node: Mapped[str] = mapped_column(primary_key=True)
    hash_: Mapped[str]


def create_database(url: str) -> None:
    """Create the database."""
    global _ENGINE  # noqa: PLW0603
    if _ENGINE is not None:
        _ENGINE.dispose()
    _ENGINE = create_engine(url)
    BaseTable.metadata.create_all(bind=_ENGINE)
    DatabaseSession.configure(bind=_ENGINE)


def database_is_configured() -> bool:
    """Return whether the database session is configured."""
    return _ENGINE is not None


def configure_database_if_present(url: str) -> bool:
    """Configure the database session if a legacy database exists."""
    global _ENGINE  # noqa: PLW0603
    if _ENGINE is not None:
        return True

    try:
        engine = create_engine(url)
    except SQLAlchemyError:
        return False

    if engine.url.drivername == "sqlite":
        db_path = engine.url.database
        if not db_path or not Path(db_path).exists():
            engine.dispose()
            return False

    try:
        inspector = inspect(engine)
        if "state" not in inspector.get_table_names():
            engine.dispose()
            return False
    except SQLAlchemyError:
        engine.dispose()
        return False

    _ENGINE = engine
    DatabaseSession.configure(bind=_ENGINE)
    return True


def _create_or_update_state(first_key: str, second_key: str, hash_: str) -> None:
    """Create or update a state."""
    with DatabaseSession() as session:
        state_in_db = session.get(State, (first_key, second_key))
        if not state_in_db:
            session.add(State(task=first_key, node=second_key, hash_=hash_))
        else:
            state_in_db.hash_ = hash_
        session.commit()


def update_states_in_database(session: Session, task_signature: str) -> None:
    """Update the state for each node of a task in the database."""
    if _ENGINE is None:
        return
    audit = session._dag_integrity
    checked = audit.checked.get(task_signature, {}) if audit else {}
    for name in node_and_neighbors(session.dag, task_signature):
        node = session.dag.nodes[name]
        if isinstance(node, PProvisionalNode):
            msg = (
                f"Task {task_signature!r} still references provisional node "
                f"{node.name!r} when updating database states."
            )
            raise TypeError(msg)
        hash_ = checked[name] if name in checked else node.state()
        if hash_ is None:
            continue
        _create_or_update_state(task_signature, node.signature, hash_)


def has_node_changed(task: PTask, node: PTask | PNode, state: str | None) -> bool:
    """Indicate whether a single dependency or product has changed."""
    # If node does not exist, we receive None.
    if state is None:
        return True
    if _ENGINE is None:
        return True

    with DatabaseSession() as session:
        db_state = session.get(State, (task.signature, node.signature))

    # If the node is not in the database.
    if db_state is None:
        return True

    return state != db_state.hash_


def get_node_change_info(
    task: PTask, node: PTask | PNode, state: str | None
) -> tuple[
    bool, Literal["missing", "not_in_db", "changed", "unchanged"], dict[str, str]
]:
    """Get detailed information about why a node changed.

    Returns
    -------
    tuple[bool, Literal["missing", "not_in_db", "changed", "unchanged"], dict[str, str]]
        A tuple of (has_changed, reason, details) where:
        - has_changed: Whether the node has changed
        - reason: The reason for the change ("missing", "not_in_db", "changed",
          "unchanged")
        - details: Additional details like old and new hash values

    """
    details: dict[str, str] = {}

    # If node does not exist, we receive None.
    if state is None:
        return True, "missing", details
    if _ENGINE is None:
        return True, "not_in_db", details

    with DatabaseSession() as session:
        db_state = session.get(State, (task.signature, node.signature))

    # If the node is not in the database.
    if db_state is None:
        return True, "not_in_db", details

    # Check if state changed
    if state != db_state.hash_:
        details["old_hash"] = db_state.hash_
        details["new_hash"] = state
        return True, "changed", details

    return False, "unchanged", details
