from __future__ import annotations

import pickle
from copy import deepcopy

import pytest

from pytask import CarryOverPath
from pytask import DirectoryNode
from pytask import PathNode
from pytask import PickleNode
from pytask import PythonNode
from pytask import TaskResult
from pytask import TaskWithoutPath
from pytask import apply_task_products
from pytask import collect_task_products


@pytest.mark.parametrize("remote", [False, True])
def test_worker_round_trip(tmp_path, remote):
    direct = PathNode(path=tmp_path / "direct")
    saved = PickleNode(tmp_path / "saved")
    model = PythonNode()
    argument = PythonNode()
    task = TaskWithoutPath(
        name="fit",
        function=lambda: None,
        produces={
            "output": [direct, argument],
            "return": (saved, {"model": model}, DirectoryNode()),
        },
    )
    worker = deepcopy(task)
    arguments = worker.produces["output"]
    assert isinstance(arguments, list)
    path, output = arguments
    assert isinstance(path, PathNode)
    assert isinstance(output, PythonNode)
    if remote:
        path.path = tmp_path / "worker"
    path.path.write_bytes(b"data")
    output.save(42)
    products = collect_task_products(
        worker, ([1, 2], {"model": {"x": 1}}, None), remote=remote
    )
    assert saved.path.exists() is not remote
    assert isinstance(products, dict)
    carried = products["output"]
    assert isinstance(carried, list)
    assert carried[0] == (CarryOverPath(b"data") if remote else None)
    returned = products["return"]
    assert isinstance(returned, tuple)
    assert len(returned) == 3
    assert returned[2] is None
    result = TaskResult(
        carry_over_products=products,
        warning_reports=[],
        exc_info=None,
        stdout="",
        stderr="",
    )
    received = pickle.loads(pickle.dumps(result))  # noqa: S301
    apply_task_products(task, received.carry_over_products)
    assert direct.path.read_bytes() == b"data"
    assert saved.load() == [1, 2]
    assert model.load() == {"x": 1}
    assert argument.load() == 42


def test_invalid_worker_tree_is_rejected_before_updating():
    node = PythonNode(value=0)
    task = TaskWithoutPath(name="fit", function=lambda: None, produces={"return": node})
    apply_task_products(task, None)
    with pytest.raises(ValueError, match="do not match"):
        apply_task_products(task, {"return": PythonNode(value=1), "unknown": None})
    assert node.load() == 0


def test_invalid_worker_leaf_preserves_earlier_outputs(tmp_path):
    path = tmp_path / "output"
    path.write_bytes(b"original")
    node = PythonNode(value=0)
    task = TaskWithoutPath(
        name="fit",
        function=lambda: None,
        produces={"output": [PathNode(path=path), node, PythonNode()]},
    )
    products = {
        "output": [CarryOverPath(b"new"), PythonNode(value=1), CarryOverPath(b"bad")]
    }

    with pytest.raises(TypeError, match="Unexpected worker product"):
        apply_task_products(task, products)

    assert path.read_bytes() == b"original"
    assert node.load() == 0
