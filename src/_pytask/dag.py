"""Contains code related to the DAG."""

from __future__ import annotations

import itertools
import sys
from fnmatch import fnmatch
from pathlib import Path
from typing import TYPE_CHECKING

from rich.text import Text
from rich.tree import Tree

from _pytask.console import ARROW_DOWN_ICON
from _pytask.console import FILE_ICON
from _pytask.console import TASK_ICON
from _pytask.console import console
from _pytask.console import format_node_name
from _pytask.console import format_task_name
from _pytask.console import get_icon
from _pytask.console import render_to_string
from _pytask.dag_graph import DAG
from _pytask.dag_graph import NoCycleError
from _pytask.dag_graph import find_cycle
from _pytask.exceptions import ResolvingDependenciesError
from _pytask.mark import select_by_after_keyword
from _pytask.mark import select_tasks_by_marks_and_expressions
from _pytask.node_protocols import PNode
from _pytask.node_protocols import PPathNode
from _pytask.node_protocols import PProvisionalNode
from _pytask.node_protocols import PTask
from _pytask.nodes import DirectoryNode
from _pytask.nodes import PythonNode
from _pytask.reports import DagReport
from _pytask.shared import reduce_names_of_multiple_nodes
from _pytask.tree_util import tree_leaves
from _pytask.tree_util import tree_map
from _pytask.typing import is_task_generator

if TYPE_CHECKING:
    from _pytask.session import Session


__all__ = ["create_dag", "create_dag_from_session"]


def create_dag(session: Session) -> DAG:
    """Create a directed acyclic graph (DAG) for the workflow."""
    try:
        dag = create_dag_from_session(session)
    except Exception:  # noqa: BLE001
        report = DagReport.from_exception(sys.exc_info())
        _log_dag(report=report)
        session.dag_report = report

        raise ResolvingDependenciesError from None
    return dag


def create_dag_from_session(session: Session) -> DAG:
    """Create a DAG from a session."""
    dag = _create_dag_from_tasks(tasks=session.tasks)
    _check_if_dag_has_cycles(dag)
    _check_if_tasks_have_the_same_products(dag, session.config["paths"])
    dag = _modify_dag(session=session, dag=dag)
    select_tasks_by_marks_and_expressions(session=session, dag=dag)
    return dag


def _create_dag_from_tasks(tasks: list[PTask]) -> DAG:
    """Create the DAG from tasks, dependencies and products."""

    def _add_node_data(dag: DAG, node: PNode | PProvisionalNode) -> None:
        dag.add_node(node.signature, node)
        if isinstance(node, PythonNode) and isinstance(node.value, PythonNode):
            _add_node_data(dag, node.value)

    def _add_dependency(dag: DAG, task: PTask, node: PNode | PProvisionalNode) -> None:
        """Add a dependency to the DAG."""
        if type(node) is DirectoryNode:
            _check_directory_products(task, node)
        dag.add_edge(node.signature, task.signature)

        # If a node is a PythonNode wrapped in another PythonNode, it is a product from
        # another task that is a dependency in the current task. Thus, draw an edge
        # connecting the two nodes.
        if isinstance(node, PythonNode) and isinstance(node.value, PythonNode):
            dag.add_edge(node.value.signature, node.signature)

    def _add_product(dag: DAG, task: PTask, node: PNode | PProvisionalNode) -> None:
        """Add a product to the DAG."""
        dag.add_edge(task.signature, node.signature)

    dag = DAG()

    for task in tasks:
        dag.add_node(task.signature, task)
        tree_map(lambda x: _add_node_data(dag, x), task.depends_on)
        tree_map(lambda x: _add_node_data(dag, x), task.produces)

    for task in tasks:
        tree_map(lambda x: _add_dependency(dag, task, x), task.depends_on)
        tree_map(lambda x: _add_product(dag, task, x), task.produces)
    return dag


def _check_directory_products(task: PTask, node: DirectoryNode) -> None:
    """Reject self-dependencies even before the declared output exists."""
    if node.root_dir is None:
        return
    for product in tree_leaves(task.produces):
        if not isinstance(product, PPathNode) or not isinstance(product.path, Path):
            continue
        if not product.path.is_relative_to(node.root_dir):
            continue
        relative = product.path.relative_to(node.root_dir)
        if _matches_file(relative, node.pattern):
            msg = (
                f"Task {task.name!r} declares product {str(product.path)!r} "
                f"which matches its own directory dependency {node.pattern!r} "
                f"in {str(node.root_dir)!r}. Narrow the input pattern or move "
                "the product outside the input directory."
            )
            raise ResolvingDependenciesError(msg)


def _matches_file(relative: Path, pattern: str) -> bool:
    """Match from the glob root, including zero or more directories for **."""
    parts = Path(pattern).parts
    if not parts or parts[-1] == "**" or pattern.endswith("/"):
        return False
    # Path.match is suffix-based and does not support recursive wildcards.
    positions = {0}
    for part in parts:
        if not positions:
            return False
        if part == "**":
            positions = set(range(min(positions), len(relative.parts)))
        else:
            positions = {
                i + 1
                for i in positions
                if i < len(relative.parts) and fnmatch(relative.parts[i], part)
            }
    return len(relative.parts) in positions


def _modify_dag(session: Session, dag: DAG) -> DAG:
    """Create dependencies between tasks when using ``@task(after=...)``."""
    temporary_id_to_task = {
        task.attributes["collection_id"]: task
        for task in session.tasks
        if "collection_id" in task.attributes
    }
    for task in session.tasks:
        after = task.attributes.get("after")
        if isinstance(after, list):
            signatures = {temporary_id_to_task[key].signature for key in after}
        elif isinstance(after, str):
            signatures = select_by_after_keyword(session, after)
            signatures.discard(task.signature)
        else:
            continue
        for signature in signatures:
            predecessor = dag.nodes[signature]
            if isinstance(predecessor, PTask) and is_task_generator(predecessor):
                # Generators have no products through which to express ordering.
                dag.add_edge(signature, task.signature)
            else:
                for successor in dag.successors(signature):
                    dag.add_edge(successor, task.signature)
    return dag


def _check_if_dag_has_cycles(dag: DAG) -> None:
    """Check if DAG has cycles."""
    try:
        cycles = find_cycle(dag)
    except NoCycleError:
        pass
    else:
        msg = (
            f"The DAG contains cycles which means a dependency is directly or "
            "indirectly a product of the same task. See the following the path of "
            "nodes in the graph which forms the cycle.\n\n"
            f"{_format_cycles(dag, cycles)}"
        )
        raise ResolvingDependenciesError(msg)


def _format_cycles(dag: DAG, cycles: list[tuple[str, str]]) -> str:
    """Format cycles as a paths connected by arrows."""
    chain = [
        x for i, x in enumerate(itertools.chain.from_iterable(cycles)) if i % 2 == 0
    ]
    chain += [cycles[-1][1]]

    lines: list[str] = []
    for x in chain:
        node = dag.nodes[x]
        if isinstance(node, PTask):
            short_name = format_task_name(node, editor_url_scheme="no_link").plain
        elif isinstance(node, (PNode, PProvisionalNode)):
            short_name = node.name
        lines.extend((short_name, "     " + get_icon(ARROW_DOWN_ICON)))
    return "\n".join(lines[:-1])


def _format_dictionary_to_tree(dict_: dict[str, list[str]], title: str) -> str:
    """Format missing root nodes."""
    tree = Tree(title)

    for node, tasks in dict_.items():
        branch = tree.add(Text.assemble(get_icon(FILE_ICON), node))
        for task in tasks:
            branch.add(Text.assemble(get_icon(TASK_ICON), task))

    return render_to_string(tree, console=console, strip_styles=True)


def _check_if_tasks_have_the_same_products(dag: DAG, paths: list[Path]) -> None:
    nodes_created_by_multiple_tasks = []

    for node in dag.nodes:
        if isinstance(dag.nodes[node], (PNode, PProvisionalNode)):
            parents = list(dag.predecessors(node))
            if len(parents) > 1:
                nodes_created_by_multiple_tasks.append(node)

    if nodes_created_by_multiple_tasks:
        dictionary = {}
        for node in nodes_created_by_multiple_tasks:
            payload = dag.nodes[node]
            if not isinstance(payload, (PNode, PProvisionalNode)):
                msg = f"Expected product node for signature {node!r}."
                raise TypeError(msg)
            short_node_name = format_node_name(payload, paths).plain
            short_predecessors = reduce_names_of_multiple_nodes(
                dag.predecessors(node), dag, paths
            )
            dictionary[short_node_name] = sorted(short_predecessors)
        text = _format_dictionary_to_tree(dictionary, "Products from multiple tasks:")
        msg = (
            f"There are some tasks which produce the same output. See the following "
            f"tree which shows which products are produced by multiple tasks.\n\n{text}"
        )
        raise ResolvingDependenciesError(msg)


def _log_dag(report: DagReport) -> None:
    """Log errors which happened while resolving dependencies."""
    console.print()
    console.rule(
        Text("Failures during resolving dependencies", style="failed"), style="failed"
    )
    console.print()
    console.print(report)
    console.print()
    console.rule(style="failed")
