from __future__ import annotations

from pathlib import Path

import pytest

from _pytask.dag_graph import DAG
from _pytask.dag_utils import descending_tasks
from _pytask.dag_utils import immediate_task_predecessors
from _pytask.dag_utils import node_and_neighbors
from _pytask.dag_utils import task_and_descending_tasks
from _pytask.scheduler import SimpleScheduler
from pytask import Capacity
from pytask import Mark
from pytask import Resources
from pytask import Task
from tests.conftest import noop


@pytest.fixture
def dag():
    """Create a dag with five nodes in a line."""
    dag = DAG()
    for i in range(4):
        task = Task(base_name=str(i), path=Path(), function=noop)
        next_task = Task(base_name=str(i + 1), path=Path(), function=noop)
        dag.add_node(task.signature, task)
        dag.add_node(next_task.signature, next_task)
        dag.add_edge(task.signature, next_task.signature)

    return dag


def test_sort_tasks_topologically(dag):
    sorter = SimpleScheduler.from_dag(dag)
    topo_ordering = []
    while sorter.is_active():
        task_name = sorter.get_ready()[0]
        topo_ordering.append(task_name)
        sorter.done(task_name)
    topo_names = [dag.nodes[sig].name for sig in topo_ordering]
    assert topo_names == [f".::{i}" for i in range(5)]


def test_descending_tasks(dag):
    for i in range(5):
        task = next(
            dag.nodes[sig] for sig in dag.nodes if dag.nodes[sig].name == f".::{i}"
        )
        descendants = descending_tasks(task.signature, dag)
        descendant_names = sorted(dag.nodes[sig].name for sig in descendants)
        assert descendant_names == [f".::{i}" for i in range(i + 1, 5)]


def test_task_and_descending_tasks(dag):
    for i in range(5):
        task = next(
            dag.nodes[sig] for sig in dag.nodes if dag.nodes[sig].name == f".::{i}"
        )
        descendants = task_and_descending_tasks(task.signature, dag)
        descendant_names = sorted(dag.nodes[sig].name for sig in descendants)
        assert descendant_names == [f".::{i}" for i in range(i, 5)]


def test_node_and_neighbors(dag):
    for i in range(1, 4):
        task = next(
            dag.nodes[sig] for sig in dag.nodes if dag.nodes[sig].name == f".::{i}"
        )
        nodes = node_and_neighbors(dag, task.signature)
        node_names = [dag.nodes[sig].name for sig in nodes]
        assert node_names == [f".::{j}" for j in range(i - 1, i + 2)]


def test_prioritize_try_first_and_try_last_tasks():
    dag = DAG()
    first = Task(
        base_name="first",
        path=Path(),
        function=noop,
        markers=[Mark("try_first", (), {})],
    )
    default = Task(base_name="default", path=Path(), function=noop)
    last = Task(
        base_name="last",
        path=Path(),
        function=noop,
        markers=[Mark("try_last", (), {})],
    )

    for task in (first, default, last):
        dag.add_node(task.signature, task)

    scheduler = SimpleScheduler.from_dag(dag)

    first_batch = scheduler.get_ready(3)
    first_batch_names = [dag.nodes[sig].name for sig in first_batch]

    assert first_batch_names[-1] == ".::first"
    assert first_batch_names[0] == ".::last"


def test_raise_error_for_cycle_in_graph(dag):
    dag.add_edge(
        "115f685b0af2aef0c7317a0b48562f34cfb7a622549562bd3d34d4d948b4fdab",
        "55c6cef62d3e62d5f8fc65bb846e66d8d0d3ca60608c04f6f7b095ea073a7dcf",
    )
    with pytest.raises(ValueError, match=r"The DAG contains cycles\."):
        SimpleScheduler.from_dag(dag)


def test_ask_for_invalid_number_of_ready_tasks(dag):
    scheduler = SimpleScheduler.from_dag(dag)
    with pytest.raises(ValueError, match="'n' must be"):
        scheduler.get_ready(0)


def test_instantiate_sorter_from_other_sorter(dag):
    name_to_sig = {dag.nodes[sig].name: sig for sig in dag.nodes}

    scheduler = SimpleScheduler.from_dag(dag)
    for _ in range(2):
        task_name = scheduler.get_ready()[0]
        scheduler.done(task_name)
    assert scheduler._nodes_done == {name_to_sig[name] for name in (".::0", ".::1")}

    task = Task(base_name="5", path=Path(), function=noop)
    dag.add_node(task.signature, task)
    dag.add_edge(name_to_sig[".::4"], task.signature)

    new_scheduler = scheduler.rebuild(dag)
    while new_scheduler.is_active():
        task_name = new_scheduler.get_ready()[0]
        new_scheduler.done(task_name)
    assert new_scheduler._nodes_done == set(name_to_sig.values()) | {task.signature}


def test_immediate_predecessors_stop_at_tasks(dag):
    first, second, third, *_ = dag.nodes
    dag.add_edge(first, third)
    assert set(immediate_task_predecessors(third, dag)) == {first, second}
    assert list(immediate_task_predecessors(second, dag)) == [first]


def test_scheduler_keeps_only_direct_edges(dag):
    scheduler = SimpleScheduler.from_dag(dag)
    for key in dag.nodes:
        assert set(scheduler.dag.predecessors(key)) == set(dag.predecessors(key))


def test_rebuild_keeps_in_flight_tasks_out_of_ready_queue(dag):
    scheduler = SimpleScheduler.from_dag(dag)
    first, second, third, *_ = dag.nodes
    assert scheduler.get_ready() == [first]
    scheduler.done(first)
    assert scheduler.get_ready() == [second]
    rebuilt = scheduler.rebuild(dag)
    assert rebuilt.get_ready(5) == []
    rebuilt.done(second)
    assert rebuilt.get_ready(5) == [third]


def test_iterator_reuses_slot_after_inline_completion(dag):
    scheduler = SimpleScheduler.from_dag(dag)
    first, second, third, *_ = dag.nodes
    full = {"default": Capacity(Resources(1), Resources(0))}
    free = {"default": Capacity(Resources(1), Resources(1))}
    assert list(scheduler.get_ready(full)) == []
    ready = scheduler.get_ready(free)
    assert next(ready) == first
    scheduler.done(first)
    assert next(ready) == second
    assert list(ready) == []
    scheduler.done(second)
    assert next(scheduler.get_ready(free)) == third
    assert free["default"].available.n_workers == 1


def test_unlimited_admission_across_routes_and_rebuild():
    graph = DAG()
    for i, route in enumerate(["cloud", "local", "cloud", "local", "busy"]):
        task = Task(base_name=str(i), path=Path(), function=noop)
        task.attributes["_executor"] = route
        graph.add_node(task.signature, task)
    scheduler = SimpleScheduler.from_dag(graph)
    capacities = {
        "cloud": Capacity(Resources(None), Resources(None)),
        "local": Capacity(Resources(1), Resources(1)),
        "busy": Capacity(Resources(None), Resources(0)),
    }
    ready = list(scheduler.get_ready(capacities))
    assert len(ready) == 3
    rebuilt = scheduler.rebuild(graph)
    capacities["local"] = Capacity(Resources(1), Resources(0))
    assert not list(rebuilt.get_ready(capacities))
    capacities["busy"] = Capacity(Resources(None), Resources(1))
    assert list(rebuilt.get_ready(capacities)) == [task.signature]


def test_rebuild_rejects_late_producer_of_in_flight_task(dag):
    scheduler = SimpleScheduler.from_dag(dag)
    (consumer,) = scheduler.get_ready()
    producer = Task(base_name="late", path=Path(), function=noop)
    dag.add_node(producer.signature, producer)
    dag.add_edge(producer.signature, consumer)
    with pytest.raises(ValueError, match=r"dispatched.*late"):
        scheduler.rebuild(dag)
    assert scheduler._nodes_processing == {consumer}


def test_generator_dispatched_before_other_ready_tasks():
    dag = DAG()
    reader = Task(base_name="read", path=Path(), function=noop)
    generator = Task(
        base_name="generate",
        path=Path(),
        function=noop,
        attributes={"is_generator": True},
    )
    for task in (reader, generator):
        dag.add_node(task.signature, task)
    scheduler = SimpleScheduler.from_dag(dag)
    assert scheduler.get_ready(2) == [generator.signature]


def test_rebuild_accepts_already_satisfied_dependency():
    dag = DAG()
    tasks = [Task(base_name=name, path=Path(), function=noop) for name in ("a", "b")]
    for task in tasks:
        dag.add_node(task.signature, task)
    scheduler = SimpleScheduler.from_dag(dag)
    (producer,) = scheduler.get_ready()
    scheduler.done(producer)
    (consumer,) = scheduler.get_ready()
    dag.add_edge(producer, consumer)
    rebuilt = scheduler.rebuild(dag)
    rebuilt.done(consumer)
    assert not rebuilt.is_active()
