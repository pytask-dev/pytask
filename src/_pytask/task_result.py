"""Results transferred from a worker to the process running the build."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Any
from typing import NamedTuple
from typing import TypeAlias

from _pytask.execute_utils import map_return_products
from _pytask.node_protocols import PPathNode
from _pytask.node_protocols import PProvisionalNode
from _pytask.nodes import PythonNode
from _pytask.path import is_non_local_path
from _pytask.reports import ExecutionReport
from _pytask.tree_util import PyTree
from _pytask.tree_util import tree_map
from _pytask.tree_util import tree_structure

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

    from rich.traceback import Trace

    from _pytask.node_protocols import PTask
    from _pytask.node_protocols import TaskNode
    from _pytask.warnings_utils import WarningReport
    from _pytask.worker_logging import WorkerLog


class CarryOverPath(NamedTuple):
    """Bytes already written by a task to a worker-local file."""

    content: bytes


_Product: TypeAlias = CarryOverPath | PythonNode | None


@dataclass(kw_only=True)
class TaskResult:
    """Worker output before the coordinator checks products and creates a report."""

    carry_over_products: PyTree[_Product]
    warning_reports: list[WarningReport]
    exc_info: (
        tuple[type[BaseException], BaseException, TracebackType | Trace | str | None]
        | None
    )
    stdout: str
    stderr: str
    logs: list[WorkerLog] = field(default_factory=list)
    duration: float | None = None

    def failure_report(self, task: PTask) -> ExecutionReport:
        """Create a report on the coordinator, allowing worker-specific diagnostics."""
        assert self.exc_info is not None
        return ExecutionReport.from_task_and_exception(task, self.exc_info)


def collect_task_products(
    task: PTask, out: Any, *, remote: bool = False
) -> PyTree[_Product]:
    """Save returned products and collect values missing from the coordinator."""

    def save_return(node: TaskNode, value: Any) -> _Product:
        if isinstance(node, PProvisionalNode):
            return None
        if remote and isinstance(node, PPathNode) and not is_non_local_path(node.path):
            # The coordinator's node must serialize the value at its final path.
            return PythonNode(value=value)
        node.save(value)
        return node if isinstance(node, PythonNode) else None

    def collect_argument(node: TaskNode) -> _Product:
        if isinstance(node, PythonNode):
            return node
        if remote and isinstance(node, PPathNode) and not is_non_local_path(node.path):
            return CarryOverPath(node.path.read_bytes())
        return None

    returned = map_return_products(task, out, save_return)
    return {
        name: returned if name == "return" else tree_map(collect_argument, nodes)
        for name, nodes in task.produces.items()
    }


def apply_task_products(task: PTask, products: PyTree[_Product]) -> None:
    """Apply a worker's product tree to the original nodes before teardown."""
    if products is None:
        return

    # Validate all transfers before changing any coordinator output.
    writes: list[Callable[[], object]] = []

    def prepare(node: TaskNode, product: _Product) -> None:
        if product is None:
            return
        if isinstance(product, CarryOverPath) and isinstance(node, PPathNode):
            writes.append(lambda: node.path.write_bytes(product.content))
        elif isinstance(product, PythonNode) and not isinstance(node, PProvisionalNode):
            writes.append(lambda: node.save(product.load()))
        else:
            msg = f"Unexpected worker product for {node.name!r}."
            raise TypeError(msg)

    # CarryOverPath is a named tuple. Treat it as one leaf, just like its node.
    structure = tree_structure(products, is_leaf=lambda x: isinstance(x, CarryOverPath))
    if structure != tree_structure(task.produces):
        msg = f"Worker products do not match the declared products of {task.name!r}."
        raise ValueError(msg)
    tree_map(prepare, task.produces, products)
    for write in writes:
        write()
