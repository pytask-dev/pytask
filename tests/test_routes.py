from __future__ import annotations

from concurrent.futures import Future

import pytest

from _pytask import execution
from _pytask.executors import COORDINATOR
from pytask import Capacity
from pytask import ExecutorRegistry
from pytask import ExitCode
from pytask import Resources
from pytask import TaskResult
from pytask import build
from pytask import get_task_resources

OPT_IN = {"execution-engine": True}


def test_binding_keeps_instances_independent():
    registry = ExecutorRegistry()
    registry.register("threads", lambda _session, n_workers: n_workers)
    config = {"_named_executors": {"large": {"type": "threads", "n_workers": 4}}}
    factories = registry.bind(config)
    assert factories["large"](None) == 4
    assert factories["default"](None) == 1


@pytest.mark.parametrize(
    "options",
    [
        {"executors": {"bad": {}}, "default_executor": "bad"},
        {"executors": {"local": {"type": "sequential"}}, "default_executor": "local"},
        {"default_executor": "missing"},
    ],
)
def test_bad_configuration(tmp_path, options):
    session = build(paths=tmp_path, experimental=OPT_IN, **options)
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED


def test_coordinator_route_is_reserved():
    registry = ExecutorRegistry()
    registry.register("threads", lambda _session: None)
    with pytest.raises(ValueError, match="reserved for task generators"):
        registry.bind(
            {
                "_named_executors": {COORDINATOR: {"type": "threads"}},
                "default_executor": COORDINATOR,
            }
        )


def test_unknown_route(tmp_path):
    (tmp_path / "task_example.py").write_text(
        'from pytask import task\n@task(executor="missing")\ndef task_run(): pass'
    )
    session = build(paths=tmp_path, experimental=OPT_IN)
    assert session.exit_code == ExitCode.COLLECTION_FAILED


@pytest.mark.parametrize("generate", [False, True])
def test_full_route_does_not_block_another(tmp_path, monkeypatch, generate):
    other = """
@mark.try_last
def task_other(): pass
"""
    if generate:
        other = """
@task(is_generator=True)
def task_generate():
    @task(executor="b")
    @mark.try_last
    def task_other(): pass
"""
    (tmp_path / "task_routes.py").write_text(
        """
from pytask import task, mark

@task(executor="a")
@mark.try_first
def task_first(): pass

@task(executor="a")
def task_waiting(): pass
"""
        + other
    )
    events = []
    first = Future()
    snapshots = []

    run_generator = execution.run_generator

    def track_generator(session, task, executor):
        events.append(task.base_name)
        return run_generator(session, task, executor)

    monkeypatch.setattr(execution, "run_generator", track_generator)

    def wait_for_completed(_inbox):
        # Only task_other releases task_first. Waiting before dispatching it
        # would deadlock when the generator replaces the scheduler.
        assert first.done()

    monkeypatch.setattr(execution.CoordinatorInbox, "_wait", wait_for_completed)

    class Backend:
        def __init__(self, _session, *, label, notify_capacity_changed):
            assert callable(notify_capacity_changed)
            self.label = label
            events.append(label)

        def capacity(self):
            snapshots.append(self.label)
            return Capacity(Resources(1), Resources(1))

        def submit(self, task):
            events.append(task.base_name)
            if task.base_name == "task_first":
                return first
            result = TaskResult(
                carry_over_products=None,
                warning_reports=[],
                exc_info=None,
                stdout="",
                stderr="",
            )
            if task.base_name == "task_other":
                assert get_task_resources(task) == {"cpus": 2}
                first.set_result(result)
            future = Future()
            future.set_result(result)
            return future

        def shutdown(self, _pending):
            events.append(f"shutdown {self.label}")

    monkeypatch.setattr(ExecutorRegistry, "resolve", lambda *_: Backend)
    session = build(
        paths=tmp_path,
        experimental=OPT_IN,
        default_executor="a" if generate else "b",
        executors={
            name: {
                "type": "fake",
                "label": name,
                "resources": {"cpus": 2},
                "default_resources": {"cpus": 2 if name == "b" else 1},
            }
            for name in ("a", "b", "unused")
        },
    )
    assert session.exit_code == ExitCode.OK
    assert snapshots == ["a", "b", "unused"] * (3 if generate else 2)
    assert events == [
        "a",
        "b",
        "unused",
        "task_first",
        *(["task_generate"] if generate else []),
        "task_other",
        "task_waiting",
        "shutdown unused",
        "shutdown b",
        "shutdown a",
    ]


@pytest.mark.parametrize(
    "decorators",
    [
        '@task(is_generator=True, executor="default")',
        '@mark.exclusive_group("fit")\n@task(is_generator=True)',
    ],
)
def test_generator_rejects_executor_constraints(tmp_path, decorators):
    (tmp_path / "task_example.py").write_text(
        f"from pytask import task, mark\n{decorators}\ndef task_generate(): pass"
    )
    session = build(paths=tmp_path, experimental=OPT_IN)
    assert session.exit_code == ExitCode.COLLECTION_FAILED
    assert any(
        report.exc_info and "runs on the coordinator" in str(report.exc_info[1])
        for report in session.collection_reports
    )
