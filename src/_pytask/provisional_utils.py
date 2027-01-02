"""Contains utilities related to provisional nodes and task generators."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from _pytask.collect_utils import collect_dependency
from _pytask.dag import create_dag_from_session
from _pytask.dag_utils import immediate_task_predecessors
from _pytask.exceptions import ResolvingDependenciesError
from _pytask.lockfile import validate_lockfile_ids
from _pytask.mark import select_by_after_keyword
from _pytask.models import NodeInfo
from _pytask.node_protocols import NodeTree
from _pytask.node_protocols import PProvisionalNode
from _pytask.node_protocols import PTask
from _pytask.node_protocols import PTaskWithPath
from _pytask.nodes import DirectoryNode
from _pytask.nodes import Task
from _pytask.outcomes import TaskOutcome
from _pytask.tree_util import tree_map_with_path
from _pytask.typing import is_task_generator

if TYPE_CHECKING:
    from collections.abc import Iterator

    from _pytask.dag_graph import DAG
    from _pytask.session import Session


TASKS_WITH_PROVISIONAL_NODES = set()


def collect_provisional_nodes(
    session: Session,
    task: PTask,
    node: Any,
    path: tuple[Any, ...],
    *,
    product: bool = False,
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
    # Setup replaces a DirectoryNode with its matches, which may be empty.
    if (
        session._discovery is not None
        and isinstance(node, DirectoryNode)
        and node.root_dir is not None
    ):
        session._discovery.directory_roots.add(node.root_dir)

    if session._dag_integrity and not product and type(node) is DirectoryNode:
        session._dag_integrity.directories.append(
            (task.signature, str(path[0]), node, set(provisional_nodes))
        )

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


def ordering_hint(session: Session, dag: DAG, consumer: str, task: PTask) -> str | None:
    """Wait for discovery as well as production when inputs resolve at setup."""
    chain = [task]
    seen = {task.signature}
    while signature := chain[-1].attributes.get("generated_by"):
        generator = dag.nodes.get(signature)
        if signature in seen or not isinstance(generator, PTask):
            return None
        seen.add(signature)
        chain.append(generator)

    blocked = dag.descendants(consumer) | {consumer}
    if seen & blocked:
        return None
    if len(chain) > 1:
        expression = " or ".join(item.name for item in reversed(chain))
        # Keyword matching is substring-based. Never suggest ambiguous selectors.
        try:
            selected = select_by_after_keyword(session, expression)
        except ValueError:
            return None
        return f"@task(after={expression!r})" if selected == seen else None

    name = getattr(task.function, "__name__", "")
    if name.isidentifier() and "<locals>" not in getattr(
        task.function, "__qualname__", ""
    ):
        return f"@task(after={name})"
    return f"@task(after={task.name!r})"


def _input_producers(dag: DAG, signature: str) -> Iterator[tuple[str, str]]:
    """Pair each consumer input with its producer, including wrapped Python nodes."""
    for key in dag.predecessors(signature):
        node = dag.nodes[key]
        if isinstance(node, PTask):
            yield f"after={node.name}", key
        else:
            for producer in immediate_task_predecessors(key, dag):
                yield node.name, producer


def _validate_transition(
    session: Session, dag: DAG, source: PTask, *, generated: bool
) -> None:
    """Reject late dependencies only for work that may have consumed the input."""
    assert session.scheduler is not None
    for signature, consumer in dag.nodes.items():
        report = session._task_reports.get(signature)
        if report is None:
            if not session.scheduler.is_running(signature):
                continue
        elif report.outcome in (
            TaskOutcome.SKIP,
            TaskOutcome.SKIP_PREVIOUS_FAILED,
            TaskOutcome.FAIL,
        ):
            continue

        for dependency, producer_id in _input_producers(dag, signature):
            if producer_id in session._task_reports:
                continue
            producer = dag.nodes[producer_id]
            assert isinstance(producer, PTask)
            status = "finished" if report else "been dispatched"
            if generated:
                reason = f"Generator {source.name!r} introduced this dependency."
            else:
                reason = (
                    f"Resolving provisional nodes of {source.name!r} "
                    "revealed this dependency."
                )
            msg = (
                f"Task {consumer.name!r} has already {status}, but its dependency "
                f"{dependency!r} requires unfinished task {producer.name!r}. "
                f"{reason}"
            )
            if hint := ordering_hint(session, dag, signature, producer):
                msg += f" Consider using {hint} on {consumer.name!r}."
            raise ResolvingDependenciesError(msg)


def rebuild_execution_graph(
    session: Session, source: PTask, *, generated: bool = False
) -> None:
    """Validate both replacements before publishing either to the session."""
    dag = create_dag_from_session(session)
    scheduler = session.scheduler
    if scheduler is not None:
        scheduler = scheduler.rebuild(dag)
        _validate_transition(session, dag, source, generated=generated)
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
        lambda p, x: collect_provisional_nodes(session, task, x, p, product=True),
        task.produces,
    )

    if task.signature in TASKS_WITH_PROVISIONAL_NODES:
        try:
            validate_lockfile_ids(session, [task])
            rebuild_execution_graph(session, task)
        except BaseException:
            task.produces = previous
            session.should_stop = True
            raise
