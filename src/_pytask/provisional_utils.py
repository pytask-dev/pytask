"""Contains utilities related to provisional nodes and task generators."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from _pytask.collect_utils import collect_dependency
from _pytask.dag import create_dag_from_session
from _pytask.lockfile import validate_lockfile_ids
from _pytask.models import NodeInfo
from _pytask.node_protocols import NodeTree
from _pytask.node_protocols import PProvisionalNode
from _pytask.node_protocols import PTask
from _pytask.node_protocols import PTaskWithPath
from _pytask.nodes import Task
from _pytask.tree_util import tree_map_with_path
from _pytask.typing import is_task_generator

if TYPE_CHECKING:
    from _pytask.session import Session


TASKS_WITH_PROVISIONAL_NODES = set()


def collect_provisional_nodes(
    session: Session, task: PTask, node: Any, path: tuple[Any, ...]
) -> NodeTree:
    """Collect provisional nodes.

    1. Call the [`pytask.PProvisionalNode.collect`][] to receive the raw nodes.
    2. Collect the raw nodes as usual.

    """
    if not isinstance(node, PProvisionalNode):
        return node

    # Add task to register to update the DAG after the task is executed.
    TASKS_WITH_PROVISIONAL_NODES.add(task.signature)

    # Collect provisional nodes and receive raw nodes.
    provisional_nodes = node.collect()

    # Collect raw nodes.
    node_path = task.path.parent if isinstance(task, PTaskWithPath) else Path.cwd()
    task_name = task.base_name if isinstance(task, Task) else task.name
    task_path = task.path if isinstance(task, PTaskWithPath) else None
    arg_name, *rest_path = path

    return tree_map_with_path(
        lambda p, x: collect_dependency(
            session,
            node_path,
            task_name,
            NodeInfo(
                arg_name=arg_name,
                path=(*rest_path, *p),
                value=x,
                task_path=task_path,
                task_name=task_name,
            ),
        ),
        provisional_nodes,
    )


def rebuild_execution_graph(session: Session) -> None:
    """Validate both replacements before publishing either to the session."""
    dag = create_dag_from_session(session)
    scheduler = (
        session.scheduler.rebuild(dag) if session.scheduler is not None else None
    )
    session.dag = dag
    session.scheduler = scheduler


def collect_provisional_products(session: Session, task: PTask) -> None:
    """Collect provisional products.

    Unfortunately, this function needs to be called when a task finishes successfully
    (skipped unchanged, persisted, etc..).

    """
    if is_task_generator(task):
        return

    # Replace provisional nodes with their actually resolved nodes.
    previous = task.produces
    task.produces = tree_map_with_path(
        lambda p, x: collect_provisional_nodes(session, task, x, p),
        task.produces,
    )

    if task.signature in TASKS_WITH_PROVISIONAL_NODES:
        try:
            validate_lockfile_ids(session, [task])
            rebuild_execution_graph(session)
        except BaseException:
            task.produces = previous
            session.should_stop = True
            raise
