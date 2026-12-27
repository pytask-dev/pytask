"""Shared task invocation and return-product handling."""

from __future__ import annotations

import asyncio
import inspect
from typing import TYPE_CHECKING
from typing import Any

from _pytask._inspect import get_signature
from _pytask.exceptions import NodeLoadError
from _pytask.node_protocols import PProvisionalNode
from _pytask.tree_util import tree_map
from _pytask.tree_util import tree_structure

if TYPE_CHECKING:
    from collections.abc import Awaitable
    from collections.abc import Callable

    from _pytask.node_protocols import PTask
    from _pytask.node_protocols import TaskNode


def load_task_arguments(
    task: PTask,
    *,
    loader: Callable[[TaskNode, bool], Any] | None = None,
) -> dict[str, Any]:
    """Load dependencies and only products accepted by the task function.

    A custom loader receives the node and whether it is a product. This lets
    executors stage arguments without duplicating signature or tree handling.
    """

    def load(node: TaskNode, *, is_product: bool) -> Any:
        if loader is not None:
            return loader(node, is_product)
        try:
            return node.load(is_product=is_product)
        except Exception as e:
            msg = f"Exception while loading node {node.name!r} of task {task.name!r}"
            raise NodeLoadError(msg) from e

    parameters = get_signature(task.function).parameters
    kwargs = {
        name: tree_map(lambda node: load(node, is_product=False), value)
        for name, value in task.depends_on.items()
    }
    for name, value in task.produces.items():
        if name in parameters:
            kwargs[name] = tree_map(lambda node: load(node, is_product=True), value)
    return kwargs


def execute_task(task: PTask, *, resolve_awaitables: bool = False) -> Any:
    """Load task arguments and invoke its body once."""
    kwargs = load_task_arguments(task)
    if resolve_awaitables:
        return invoke_task(task, kwargs)
    return task.execute(**kwargs)


def save_return_products(task: PTask, out: Any) -> None:
    """Save return values to concrete products after validating the entire tree."""

    def save(node: TaskNode, value: Any) -> None:
        if not isinstance(node, PProvisionalNode):
            node.save(value)

    map_return_products(task, out, save)


def map_return_products(
    task: PTask, out: Any, func: Callable[[TaskNode, Any], Any]
) -> Any:
    """Match returned values to declared nodes, preserving subtrees at leaves."""
    if "return" in task.produces:
        structure_out = tree_structure(out)
        structure_return = tree_structure(task.produces["return"])

        # strict must be false when none is leaf.
        if not structure_return.is_prefix(structure_out, strict=False):
            msg = (
                f"The structure of the return annotation is not a subtree of the "
                f"structure of the function return.\n\nFunction return: {structure_out}"
                f"\n\nReturn annotation: {structure_return}"
            )
            raise ValueError(msg)

        return tree_map(func, task.produces["return"], out)
    return None


async def _await_result(result: Awaitable[Any]) -> Any:
    return await result


def invoke_task(task: PTask, kwargs: dict[str, Any]) -> Any:
    """Invoke once in a synchronous worker and resolve its top-level result."""
    result = task.execute(**kwargs)
    if not inspect.isawaitable(result):
        return result

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        if inspect.iscoroutine(result):
            result.close()
        msg = (
            f"Cannot await {task.name!r} inside an already running event loop. "
            "Run the synchronous build in a worker thread with asyncio.to_thread."
        )
        raise RuntimeError(msg)

    # A private runner cancels leftover background tasks before this worker is
    # reused. Wrapping the awaitable supports custom awaitables on Python 3.11.
    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
        return runner.run(_await_result(result))


async def invoke_task_async(task: PTask, kwargs: dict[str, Any]) -> Any:
    """Invoke once on the current worker loop."""
    result = task.execute(**kwargs)
    return await result if inspect.isawaitable(result) else result
