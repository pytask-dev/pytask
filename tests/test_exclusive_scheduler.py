"""Exercise priority buckets, exclusive groups and independent routes."""

from __future__ import annotations

from decimal import localcontext

import pytest

from _pytask.dag_graph import DAG
from _pytask.scheduler import SimpleScheduler
from pytask import Capacity
from pytask import Resources
from pytask import TaskWithoutPath
from tests.conftest import noop


def make_graph(groups, routes=None):
    graph = DAG()
    for name, group in groups.items():
        task = TaskWithoutPath(name=name, function=noop)
        if group:
            task.attributes["_exclusive_group"] = group
        task.attributes["_executor"] = (routes or {}).get(name, "default")
        graph.add_node(name, task)
    return graph


def capacity(n=None):
    return Capacity(Resources(n), Resources(n))


def ready(scheduler, n=None):
    return list(scheduler.get_ready({"default": capacity(n)}))


@pytest.mark.parametrize("slots", [1, 4, None])
def test_prefer_active_group_on_ties(slots):
    group = ("fit", 2)
    # Both insertion and signature order put ordinary work ahead of the
    # second fit. Only the active group should break this priority tie.
    graph = make_graph({"a": None, "b": group, "c": group, "d": group})
    scheduler = SimpleScheduler(graph, priorities={"b": 1})
    claimed = ready(scheduler, slots)
    assert claimed[0] == "b"
    assert ready(scheduler, 0) == []
    if slots == 1:
        assert claimed == ["b"]
        return
    assert len(claimed) == 2
    assert claimed[1] in {"c", "d"}
    assert ready(scheduler) == []
    scheduler.done("b")
    (remaining,) = ready(scheduler)
    assert {claimed[1], remaining} == {"c", "d"}
    scheduler.done(claimed[1], remaining)
    assert ready(scheduler) == ["a"]


def test_equal_priority_groups_do_not_overlap():
    graph = make_graph({"a": ("x", 2), "b": ("y", 2), "c": ("x", 2), "d": ("y", 2)})
    scheduler = SimpleScheduler(graph)
    first = ready(scheduler)
    assert set(first) in ({"a", "c"}, {"b", "d"})
    scheduler.done(first[0])
    assert not ready(scheduler)
    scheduler.done(first[1])
    assert set(ready(scheduler)) == {"a", "b", "c", "d"} - set(first)


def test_drain_ordinary_work_without_backfilling():
    graph = make_graph({"a": None, "b": None, "c": ("fit", 1), "d": None})
    scheduler = SimpleScheduler(graph, priorities={"a": 1, "b": 1, "d": -1})
    assert set(ready(scheduler)) == {"a", "b"}
    scheduler.done("a")
    assert not ready(scheduler)
    scheduler.done("b")
    assert ready(scheduler) == ["c"]
    scheduler.done("c")
    assert ready(scheduler) == ["d"]


def test_new_priority_interrupts_refill():
    group = ("fit", 2)
    graph = make_graph({"a": group, "b": group, "c": group, "d": ("other", 1)})
    graph.add_edge("a", "d")
    scheduler = SimpleScheduler(graph, priorities={"d": 1})
    assert ready(scheduler) == ["a", "b"]
    scheduler.done("a")
    assert not ready(scheduler)
    scheduler.done("b")
    assert ready(scheduler) == ["d"]
    scheduler.done("d")
    assert ready(scheduler) == ["c"]


def test_independent_routes():
    graph = make_graph(
        {"a": ("fit", 1), "b": None, "c": ("fit", 2), "d": ("fit", 2)},
        {"c": "other", "d": "other"},
    )
    scheduler = SimpleScheduler(graph, priorities={"a": 1})
    iterator = scheduler.get_ready({"default": capacity(1), "other": capacity()})
    assert next(iterator) == "a"
    assert set(iterator) == {"c", "d"}
    scheduler.done("a")
    assert list(scheduler.get_ready({"default": capacity(1), "other": capacity()})) == [
        "b"
    ]


def test_inline_release():
    graph = make_graph({"a": ("fit", 1), "b": None})
    scheduler = SimpleScheduler(graph, priorities={"a": 1})
    iterator = scheduler.get_ready({"default": capacity(1)})
    assert next(iterator) == "a"
    scheduler.done("a")
    assert list(iterator) == ["b"]


def test_rebuild_keeps_running_group_and_updates_limit():
    graph = DAG()
    tasks = [TaskWithoutPath(name=name, function=noop) for name in "abc"]
    first, second, other = tasks
    first.attributes["_exclusive_group"] = ("fit", 1)
    graph.add_node(first.signature, first)
    scheduler = SimpleScheduler.from_dag(graph)
    assert ready(scheduler) == [first.signature]
    for task in tasks:
        graph.add_node(task.signature, task)
    first.attributes["_exclusive_group"] = ("fit", 2)
    second.attributes["_exclusive_group"] = ("fit", 2)
    scheduler = scheduler.rebuild(graph)
    assert ready(scheduler) == [second.signature]
    scheduler.done(first.signature)
    assert not ready(scheduler)
    scheduler.done(second.signature)
    assert ready(scheduler) == [other.signature]


def test_dependency_blocked_members_do_not_reserve_executor():
    group = ("fit", 2)
    graph = make_graph({"a": group, "b": None, "c": group})
    graph.add_edge("b", "c")
    scheduler = SimpleScheduler(graph, priorities={"a": 1})
    assert ready(scheduler) == ["a"]
    scheduler.done("a")
    assert ready(scheduler) == ["b"]
    scheduler.done("b")
    assert ready(scheduler) == ["c"]


def test_fit_within_priority_only():
    graph = make_graph(dict.fromkeys("abcd"))
    for name, value in zip("abcd", [2, 3, 1, 1], strict=True):
        graph.nodes[name].attributes.update(_resources={"cpus": value})
    scheduler = SimpleScheduler(
        graph, priorities={"d": -1}, resource_limits={"default": {"cpus": 3}}
    )
    assert ready(scheduler) == ["a", "c"]
    scheduler.done("c")
    assert not ready(scheduler)
    scheduler.done("a")
    assert ready(scheduler) == ["b"]
    scheduler.done("b")
    assert ready(scheduler) == ["d"]


def test_fractional_budget_across_rebuild():
    graph = DAG()
    for name in "abcd":
        task = TaskWithoutPath(name=name, function=noop)
        task.attributes.update(_resources={"token": 0.1})
        graph.add_node(task.signature, task)
    scheduler = SimpleScheduler.from_dag(
        graph, resource_limits={"default": {"token": 0.3}}
    )
    claims = ready(scheduler)
    assert len(claims) == 3
    scheduler = scheduler.rebuild(graph)
    assert ready(scheduler) == []
    scheduler.done(claims[0])
    assert len(ready(scheduler)) == 1


def test_group_equal_requests_and_ignore_decimal_context():
    graph = make_graph(dict.fromkeys("abcd"))
    for name, value in zip("abcd", [100, 1, 1, 1], strict=True):
        graph.nodes[name].attributes["_resources"] = {"cpus": value}
    scheduler = SimpleScheduler(graph, resource_limits={"default": {"cpus": 100}})
    with localcontext() as context:
        context.prec = 2
        assert ready(scheduler) == ["a"]
        assert len(scheduler._routes["default"].ready[0][None]) == 1
        scheduler.done("a")
        assert len(ready(scheduler)) == 3
