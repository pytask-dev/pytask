from __future__ import annotations

import pytest

from _pytask.execute_utils import save_return_products
from pytask import PythonNode
from pytask import TaskWithoutPath
from pytask import load_task_arguments


def test_load_task_arguments():
    dep = PythonNode(value=1)
    product = PythonNode(value=2)
    task = TaskWithoutPath(
        name="example",
        function=lambda data, output: (data, output),
        depends_on={"data": [dep]},
        produces={"output": product, "return": PythonNode()},
    )
    calls = []

    def loader(node, is_product):
        calls.append((node, is_product))
        return node.value

    assert load_task_arguments(task, loader=loader) == {"data": [1], "output": 2}
    assert calls == [(dep, False), (product, True)]


def test_return_tree_validated_before_saving():
    first = PythonNode(value=0)
    second = PythonNode()
    task = TaskWithoutPath(
        name="example",
        function=lambda: None,
        produces={"return": (first, {"model": second})},
    )
    with pytest.raises(ValueError, match="structure of the return annotation"):
        save_return_products(task, (1, {}))
    assert first.load() == 0
    save_return_products(task, (1, {"model": [2, 3]}))
    assert first.load() == 1
    assert second.load() == [2, 3]
