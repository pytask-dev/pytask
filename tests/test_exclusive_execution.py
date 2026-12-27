"""Exercise the execution loop with controllable futures, without timing checks."""

from __future__ import annotations

from concurrent.futures import Future
from concurrent.futures import wait

import pytest

from _pytask import execution
from pytask import Capacity
from pytask import ExecutorRegistry
from pytask import ExitCode
from pytask import Resources
from pytask import TaskResult
from pytask import build

OPT_IN = {"execution-engine": True}


@pytest.fixture
def submitted(monkeypatch):
    pending = {}

    class Backend:
        def __init__(self, _session, *, notify_capacity_changed):
            pass

        def capacity(self):
            return Capacity(Resources(None), Resources(None))

        def submit(self, task):
            future = Future()
            pending[task.base_name] = future
            return future

        def shutdown(self):
            assert all(f.done() for f in pending.values())

    monkeypatch.setattr(ExecutorRegistry, "resolve", lambda *_: Backend)
    return pending


def complete(future):
    future.set_result(
        TaskResult(
            carry_over_products=None,
            warning_reports=[],
            exc_info=None,
            stdout="",
            stderr="",
        )
    )


def test_generated_limit_and_independent_routes(tmp_path, monkeypatch, submitted):
    (tmp_path / "task_group.py").write_text("""
from pytask import mark, task

@task(executor="a")
@mark.try_first
@mark.exclusive_group("fit")
def task_first(): pass

@task(executor="a")
@mark.try_last
def task_waiting(): pass

@task(is_generator=True)
def task_generate():
    @task(executor="a")
    @mark.exclusive_group("fit", max_concurrent=2)
    def task_generated(): pass

    @task(executor="b")
    @mark.exclusive_group("fit", max_concurrent=1)
    def task_other(): pass
""")
    batches = []

    def advance(futures, **kwargs):
        batch = {name for name, future in submitted.items() if not future.done()}
        batches.append(batch)
        for name in batch:
            complete(submitted[name])
        return wait(futures, timeout=0, **kwargs)

    monkeypatch.setattr(execution, "wait", advance)
    session = build(
        paths=tmp_path,
        experimental=OPT_IN,
        # The generator must run even while the default route is exclusive.
        default_executor="a",
        executors={"a": {"type": "fake"}, "b": {"type": "fake"}},
    )
    assert session.exit_code == ExitCode.OK
    assert batches == [{"task_first", "task_generated", "task_other"}, {"task_waiting"}]


@pytest.mark.parametrize("stop", [False, True])
def test_failure_releases_or_cancels_group(tmp_path, monkeypatch, submitted, stop):
    (tmp_path / "task_group.py").write_text("""
from pytask import mark

@mark.try_first
@mark.exclusive_group("fit")
def task_a(): pass

@mark.try_first
@mark.exclusive_group("fit")
def task_b(): pass

def task_later(): pass
""")
    (tmp_path / "pyproject.toml").write_text("""
[tool.pytask.ini_options.experimental]
execution-engine = true
[tool.pytask.ini_options.exclusive_groups.default.fit]
max_concurrent = 2
""")
    batches = []

    def advance(futures, **kwargs):
        batch = {name for name, future in submitted.items() if not future.done()}
        batches.append(batch)
        if "task_a" in batch:
            submitted["task_a"].set_exception(ValueError("failed"))
        else:
            for name in batch:
                complete(submitted[name])
        return wait(futures, timeout=0, **kwargs)

    monkeypatch.setattr(execution, "wait", advance)
    session = build(paths=tmp_path, max_failures=1 if stop else 2)
    assert session.exit_code == ExitCode.FAILED
    assert batches[0] == {"task_a", "task_b"}
    if stop:
        assert submitted["task_b"].cancelled()
        assert "task_later" not in submitted
    else:
        assert batches[1:] == [{"task_b"}, {"task_later"}]


def test_skipped_member_releases_group(tmp_path):
    (tmp_path / "task_group.py").write_text("""
from pytask import mark

@mark.try_first
@mark.skip(reason="unavailable")
@mark.exclusive_group("fit")
def task_skipped(): raise AssertionError

def task_other(): pass
""")
    session = build(paths=tmp_path, experimental=OPT_IN)
    assert session.exit_code == ExitCode.OK
    assert [report.task.base_name for report in session.execution_reports] == [
        "task_skipped",
        "task_other",
    ]


def test_generated_conflict_rejects_children(tmp_path):
    (tmp_path / "task_group.py").write_text("""
from pytask import mark, task

@mark.exclusive_group("fit", max_concurrent=2)
def task_original(): pass

@task(is_generator=True)
@mark.try_first
def task_generate():
    @task
    @mark.exclusive_group("fit", max_concurrent=3)
    def task_conflict(): pass
""")
    session = build(paths=tmp_path, experimental=OPT_IN)
    assert session.exit_code == ExitCode.FAILED
    assert {task.base_name for task in session.tasks} == {
        "task_original",
        "task_generate",
    }
    (report,) = session.execution_reports
    assert report.exc_info is not None
    assert "Conflicting max_concurrent" in str(report.exc_info[1])


def test_generator_rejects_late_writer_while_reader_is_pending(
    tmp_path, monkeypatch, submitted
):
    (tmp_path / "input.csv").write_text("old")
    (tmp_path / "task_graph.py").write_text("""
from pathlib import Path
from pytask import mark, task

@mark.try_first
def task_read(data=Path("input.csv")): pass

@task(is_generator=True)
def task_generate():
    @task
    def task_write(produces=Path("input.csv")): pass
""")
    # Discovery must fail before waiting for the outstanding reader.
    monkeypatch.setattr(execution, "wait", lambda *_a, **_kw: pytest.fail("waited"))
    session = build(
        paths=tmp_path,
        experimental=OPT_IN,
        default_executor="a",
        executors={"a": {"type": "fake"}},
    )
    assert session.exit_code == ExitCode.FAILED
    assert set(submitted) == {"task_read"}
    assert submitted["task_read"].cancelled()
    report = next(
        r for r in session.execution_reports if r.task.base_name == "task_generate"
    )
    assert report.exc_info is not None
    message = str(report.exc_info[1])
    assert "input.csv" in message
    assert "dispatched" in message
    assert "task_write" in message
