from __future__ import annotations

import pytest

from _pytask.execute import create_product_directories
from _pytask.execute import decide_task
from _pytask.outcomes import WouldBeExecuted
from pytask import Mark
from pytask import PathNode
from pytask import Session
from pytask import Skipped
from pytask import TaskWithoutPath


@pytest.mark.parametrize("simulation", [None, "dry_run", "explain"])
def test_decision_does_not_prepare_outputs(tmp_path, simulation):
    session = Session(config={"force": True, "dry_run": False, "explain": False})
    task = TaskWithoutPath(name="example", function=lambda: None)
    node = PathNode(path=tmp_path / "out" / "data")
    session.dag.add_node(task.signature, task)
    session.dag.add_node(node.signature, node)
    session.dag.add_edge(task.signature, node.signature)

    if simulation:
        session.config[simulation] = True
        with pytest.raises(WouldBeExecuted):
            decide_task(session, task)
    else:
        decide_task(session, task)
    assert not node.path.parent.exists()
    create_product_directories(session, task)
    assert node.path.parent.is_dir()


def test_skip_precedes_persistence_and_force():
    task = TaskWithoutPath(name="example", function=lambda: None)
    task.markers = [Mark("skip", (), {}), Mark("persist", (), {})]
    session = Session(config={"force": True})
    session.dag.add_node(task.signature, task)
    with pytest.raises(Skipped):
        decide_task(session, task)
