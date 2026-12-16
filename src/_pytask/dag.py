"""Contains code related to the DAG."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from rich.text import Text
from rich.tree import Tree

from _pytask.console import FILE_ICON
from _pytask.console import TASK_ICON
from _pytask.console import console
from _pytask.console import format_node_name
from _pytask.console import format_task_name
from _pytask.console import render_to_string
from _pytask.dag_graph import DAG
from _pytask.dag_graph import NoCycleError
from _pytask.dag_graph import find_cycle
from _pytask.exceptions import ResolvingDependenciesError
from _pytask.mark import select_by_after_keyword
from _pytask.mark import select_tasks_by_marks_and_expressions
from _pytask.node_protocols import PNode
from _pytask.node_protocols import PProvisionalNode
from _pytask.node_protocols import PTask
from _pytask.nodes import PythonNode
from _pytask.reports import DagReport
from _pytask.shared import reduce_names_of_multiple_nodes
from _pytask.tree_util import tree_map

if TYPE_CHECKING:
    from pathlib import Path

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
    _check_if_dag_has_cycles(dag, session.config["root"])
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
            for temporary_id in after:
                other_task = temporary_id_to_task[temporary_id]
                for successor in dag.successors(other_task.signature):
                    dag.add_edge(successor, task.signature)
        elif isinstance(after, str):
            task_signature = task.signature
            signatures = select_by_after_keyword(session, after)
            signatures.discard(task_signature)
            for signature in signatures:
                for successor in dag.successors(signature):
                    dag.add_edge(successor, task.signature)
    return dag


class _DependencyCycleError(ResolvingDependenciesError):
    """Keep the rendered path available to both the CLI and API."""

    def __init__(self, path: Text) -> None:
        self.path = path
        super().__init__(path.plain)


def _check_if_dag_has_cycles(dag: DAG, root: Path) -> None:
    try:
        cycles = find_cycle(dag)
    except NoCycleError:
        return
    raise _DependencyCycleError(_format_cycles(dag, cycles, root))


def _format_cycles(dag: DAG, cycles: list[tuple[str, str]], root: Path) -> Text:
    """Rotate a cycle to start at a task and show the edge back to it."""
    nodes = [dag.nodes[source] for source, _ in cycles]
    start = next((i for i, node in enumerate(nodes) if isinstance(node, PTask)), 0)
    nodes = nodes[start:] + nodes[:start]
    modules = {
        node.name.rpartition("::")[0] for node in nodes if isinstance(node, PTask)
    }
    module = next(iter(modules)) if len(modules) == 1 else ""
    result = Text.assemble(("Dependency cycle", "bold red"))
    if module:
        result.append(f"  {module}", style="dim")
    result.append("\n\n")
    for i, node in enumerate([*nodes, nodes[0]]):
        prefix = "╭▶ " if i == 0 else "╰─ " if i == len(nodes) else "│  "
        result.append(prefix, style="red")
        if isinstance(node, PTask):
            name = format_task_name(node, editor_url_scheme="no_link")
            if module:
                name = name[len(module) + 2 :]
            name.stylize("bold")
            result.append_text(name)
        elif isinstance(node, (PNode, PProvisionalNode)):
            result.append("  ↓  ", style="dim")
            name = format_node_name(node, (root,)).plain.removeprefix(f"{root.name}/")
            result.append(name, style="cyan")
        if i == len(nodes):
            result.append("  (back to start)", style="dim")
        result.append("\n")
    result.append("\nBreak the cycle by changing one input or output.", style="default")
    return result


def _format_dictionary_to_tree(dict_: dict[str, list[str]], title: str) -> str:
    """Format missing root nodes."""
    tree = Tree(title)

    for node, tasks in dict_.items():
        branch = tree.add(Text.assemble(FILE_ICON, node))
        for task in tasks:
            branch.add(Text.assemble(TASK_ICON, task))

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
            "Multiple tasks produce the same output.\n"
            "Give each product a single producer or choose distinct output paths."
            f"\n\n{text}"
        )
        raise ResolvingDependenciesError(msg)


def _log_dag(report: DagReport) -> None:
    """Log errors which happened while resolving dependencies."""
    console.print()
    error = report.exc_info[1]
    if isinstance(error, _DependencyCycleError):
        console.print(error.path)
        return
    console.print(Text("Dependency resolution failed", style="bold red"))
    console.print(report)
