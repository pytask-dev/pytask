# ruff: noqa: ARG001, ARG002
from __future__ import annotations

import asyncio
import contextlib
import logging
import pickle
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import FrozenInstanceError
from dataclasses import fields
from threading import Barrier
from threading import Event
from threading import Lock
from types import TracebackType

import pytest
from pluggy import HookspecMarker
from pluggy import PluggyTeardownRaisedWarning
from pluggy import PluginManager
from rich.traceback import Trace

import pytask
from _pytask import hookspecs
from _pytask import pluginmanager
from pytask import CaptureMethod
from pytask import ExitCode
from pytask import PythonNode
from pytask import TaskWithoutPath
from pytask import TaskWorker
from pytask import WorkerResources
from pytask import WorkerSession
from pytask import apply_task_products
from pytask import build
from pytask import cli
from pytask import hookimpl


def _make_pm(*plugins):
    pm = PluginManager("pytask")
    pm.add_hookspecs(hookspecs)
    for index, plugin in enumerate(plugins):
        pm.register(plugin, f"test_plugin_{index}")
    return pm


class RecordingPlugin:
    def __init__(self):
        self.events = []
        self.sessions = []

    @hookimpl
    def pytask_worker_setup(self, session):
        self.sessions.append(session)
        self.events.append(("setup", id(session)))
        session.state["count"] = 0
        session.state["resource"] = object()
        session.resources.callback(
            lambda: self.events.append(("cleanup", session.state["resource"]))
        )

    @hookimpl
    def pytask_worker_task_setup(self, session, task):
        session.state["count"] += 1
        self.events.append(("task_setup", task.name, session.state["count"]))

    @hookimpl
    def pytask_worker_task_teardown(self, session, task, result):
        self.events.append(("task_teardown", task.name, result.exc_info is not None))

    @hookimpl
    def pytask_worker_teardown(self, session):
        self.events.append(("teardown", id(session)))


@pytest.mark.parametrize("asynchronous", [False, True])
def test_short_lived_lifecycle_runs_hooks_once_per_call(asynchronous):
    plugin = RecordingPlugin()
    pm = _make_pm(plugin)
    worker = TaskWorker()
    events = plugin.events

    if asynchronous:

        async def task():
            events.append(("task", id(plugin.sessions[-1])))
            return 1
    else:

        def task():
            events.append(("task", id(plugin.sessions[-1])))
            return 1

    task_obj = TaskWithoutPath(name="run", function=task)
    for _ in range(2):
        events.clear()
        result = (
            asyncio.run(worker.run_async(task_obj, plugin_manager=pm))
            if asynchronous
            else worker.run(task_obj, plugin_manager=pm)
        )
        assert result.exc_info is None
        assert [event[0] for event in events] == [
            "setup",
            "task_setup",
            "task",
            "task_teardown",
            "teardown",
            "cleanup",
        ]
        session_id = events[0][1]
        assert events[1] == ("task_setup", "run", 1)
        assert events[2] == ("task", session_id)
        assert events[3] == ("task_teardown", "run", False)
        assert events[4] == ("teardown", session_id)

    assert len(plugin.sessions) == 2
    assert plugin.sessions[0] is not plugin.sessions[1]
    assert plugin.sessions[0].closed
    assert plugin.sessions[1].closed


def test_persistent_session_shares_state_and_resources_across_tasks():
    plugin = RecordingPlugin()
    pm = _make_pm(plugin)
    worker = TaskWorker()
    seen_resources = []

    def run(name, async_):
        if async_:

            async def task():
                return name
        else:

            def task():
                return name

        return TaskWithoutPath(name=name, function=task)

    with worker.session(pm) as session:
        assert session.worker is worker
        assert session.plugin_manager is pm
        assert session.pm is pm
        assert session.hook is pm.hook
        first = session.run(run("first", False))
        second = asyncio.run(session.run_async(run("second", True)))
        third = session.run(run("third", False))
        assert [r.exc_info for r in (first, second, third)] == [None, None, None]
        assert session.state["count"] == 3
        session.state.attribute = "works"
        assert session.state["attribute"] == "works"
        seen_resources.append(session.state["resource"])
        assert not session.closed

    assert session.started
    assert session.closed
    assert len(plugin.sessions) == 1
    assert [event for event in plugin.events if event[0] == "setup"] == [
        ("setup", id(session))
    ]
    assert [event for event in plugin.events if event[0] == "teardown"] == [
        ("teardown", id(session))
    ]
    assert [event for event in plugin.events if event[0] == "cleanup"] == [
        ("cleanup", seen_resources[0])
    ]
    token_order = [event[0] for event in plugin.events]
    assert token_order[0] == "setup"
    assert token_order[-2] == "teardown"
    assert token_order[-1] == "cleanup"
    assert token_order.count("task_setup") == 3
    assert token_order.count("task_teardown") == 3


def test_short_lived_sessions_do_not_share_state_or_resources():
    plugin = RecordingPlugin()
    pm = _make_pm(plugin)
    worker = TaskWorker()
    task = TaskWithoutPath(name="run", function=lambda: 1)

    first = worker.run(task, plugin_manager=pm)
    second = worker.run(task, plugin_manager=pm)

    assert first.exc_info is None
    assert second.exc_info is None
    assert len(plugin.sessions) == 2
    first_session, second_session = plugin.sessions
    assert first_session is not second_session
    assert first_session.state["resource"] is not second_session.state["resource"]
    assert first_session.state["count"] == second_session.state["count"] == 1
    cleanups = [e[1] for e in plugin.events if e[0] == "cleanup"]
    assert cleanups == [
        first_session.state["resource"],
        second_session.state["resource"],
    ]


def test_worker_session_is_exported_pickle_safe_and_closed_state_safe():
    assert "WorkerSession" in pytask.__all__
    assert "WorkerResources" in pytask.__all__
    assert pytask.WorkerSession is WorkerSession
    assert pytask.WorkerResources is WorkerResources
    assert "persistent" in (WorkerSession.__doc__ or "").lower()
    assert "short-lived" in (WorkerSession.__doc__ or "").lower()
    assert "synchronous" in (hookspecs.pytask_worker_setup.__doc__ or "").lower()

    worker = TaskWorker(shared_memory=True, log_level=logging.INFO)
    field_name = "shared_memory"
    with pytest.raises(FrozenInstanceError):
        setattr(worker, field_name, False)
    restored = pickle.loads(pickle.dumps(worker))  # noqa: S301
    assert restored == worker

    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            session.resources.callback(events.append, "cleanup")

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    pm = _make_pm(Plugin())
    with restored.session(pm) as session:
        assert (
            session.run(TaskWithoutPath(name="ok", function=lambda: 1)).exc_info is None
        )
        assert pickle.loads(pickle.dumps(worker)) == worker  # noqa: S301
        with pytest.raises(TypeError, match="cannot be pickled"):
            pickle.dumps(session)

    assert events == ["setup", "teardown", "cleanup"]
    assert session.closed
    with pytest.raises(RuntimeError, match="closed"):
        session.start()
    with pytest.raises(RuntimeError, match="closed"):
        session.run(TaskWithoutPath(name="x", function=lambda: 1))
    with pytest.raises(RuntimeError, match="closed"):
        asyncio.run(session.run_async(TaskWithoutPath(name="x", function=lambda: 1)))
    with pytest.raises(RuntimeError, match="closed"):
        session.resources.callback(lambda: None)
    session.close()
    assert events == ["setup", "teardown", "cleanup"]


def test_close_before_start_is_idempotent_and_does_not_run_hooks():
    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    session = TaskWorker().session(_make_pm(Plugin()))
    session.resources.callback(events.append, "cleanup")
    session.close()
    session.close()

    assert events == ["cleanup"]
    assert session.closed
    assert not session.started
    assert session.resources.closed


def test_persistent_setup_failure_is_cached_and_cleaned_up():
    events = []
    task_called = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            session.resources.callback(events.append, "cleanup")
            msg = "setup boom"
            raise ValueError(msg)

        @hookimpl
        def pytask_worker_task_setup(self, session, task):
            events.append("task_setup")

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    session = TaskWorker().session(_make_pm(Plugin()))
    with pytest.raises(ValueError, match="setup boom") as exc_info:
        session.start()
    original = exc_info.value
    assert events == ["setup"]
    with pytest.raises(ValueError, match="setup boom") as second_exc_info:
        session.start()
    assert second_exc_info.value is original
    assert events == ["setup"]

    result = session.run(
        TaskWithoutPath(name="task", function=lambda: task_called.append(True))
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is ValueError
    assert result.exc_info[1] is original
    assert isinstance(result.exc_info[2], Trace)
    assert result.carry_over_products is None
    assert result.duration is None
    assert not task_called
    assert events == ["setup"]
    assert session.setup_error is original
    assert session.setup_exc_info is not None

    session.close()
    session.close()
    assert events == ["setup", "teardown", "cleanup"]


def test_setup_failure_stays_cached_when_exc_info_conversion_fails(monkeypatch):
    task_called = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            del session
            msg = "setup boom"
            raise ValueError(msg)

    worker = TaskWorker()
    session = worker.session(_make_pm(Plugin()))

    def failing_make_exc_info(error):
        msg = f"cannot render {error}"
        raise RuntimeError(msg)

    monkeypatch.setattr(TaskWorker, "_make_exc_info", failing_make_exc_info)
    with pytest.raises(ValueError, match="setup boom"):
        session.start()
    assert session.setup_error is not None
    result = session.run(
        TaskWithoutPath(name="task", function=lambda: task_called.append(True))
    )
    assert not task_called
    assert result.exc_info is not None
    assert result.exc_info[0] is ValueError
    assert result.exc_info[1] is session.setup_error
    session.close()


def test_reentrant_session_operation_raises_instead_of_deadlocking():
    class Plugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            session.close()

    session = TaskWorker().session(_make_pm(Plugin()))
    session.start()
    with pytest.raises(RuntimeError, match="re-enter a WorkerSession operation"):
        session.close()
    assert session.closed


@pytest.mark.parametrize("shared_memory", [False, True])
def test_short_lived_setup_failure_captures_structured_failure_and_outputs(
    shared_memory,
):
    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            sys.stdout.write("setup out\n")
            sys.stderr.write("setup err\n")
            logging.getLogger("worker_lifecycle").info("setup log")
            warnings.warn("setup warning", UserWarning, stacklevel=1)
            session.resources.callback(events.append, "cleanup")
            msg = "setup boom"
            raise ValueError(msg)

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    worker = TaskWorker(
        shared_memory=shared_memory,
        capture=CaptureMethod.SYS,
        log_level=logging.INFO,
        filterwarnings=("always::UserWarning",),
    )
    result = worker.run(
        TaskWithoutPath(name="task", function=lambda: events.append("task")),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is ValueError
    assert isinstance(result.exc_info[1], ValueError)
    assert isinstance(result.exc_info[2], TracebackType if shared_memory else Trace)
    assert result.carry_over_products is None
    assert result.stdout == "setup out\n"
    assert result.stderr == "setup err\n"
    assert [report.id_ for report in result.warning_reports] == ["task"]
    assert result.logs
    assert result.duration is not None
    assert events == ["setup", "teardown", "cleanup"]


@pytest.mark.parametrize(
    ("stage", "expected_events", "expected_error"),
    [
        ("task_setup", [("task_teardown", "ValueError")], ValueError),
        ("load", ["load", ("task_teardown", "NodeLoadError")], "NodeLoadError"),
        (
            "call",
            ["load", "call", ("task_teardown", "ValueError")],
            ValueError,
        ),
        (
            "save",
            ["load", "call", "save", ("task_teardown", "ValueError")],
            ValueError,
        ),
    ],
)
def test_task_stage_failures_retain_task_result_diagnostics(  # noqa: C901
    stage, expected_events, expected_error
):
    events = []
    calls = []

    class Node(PythonNode):
        def load(self, is_product=False):
            events.append("load")
            if stage == "load":
                msg = "load boom"
                raise ValueError(msg)
            return super().load(is_product=is_product)

        def save(self, value):
            events.append("save")
            if stage == "save":
                msg = "save boom"
                raise ValueError(msg)
            super().save(value)

    class Plugin:
        @hookimpl
        def pytask_worker_task_setup(self, session, task):
            events.append("task_setup")
            sys.stdout.write("hook out\n")
            sys.stderr.write("hook err\n")
            logging.getLogger("worker_lifecycle").info("hook log")
            warnings.warn("hook warning", UserWarning, stacklevel=1)
            if stage == "task_setup":
                msg = "task setup boom"
                raise ValueError(msg)

        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append(("task_teardown", type(result.exc_info[1]).__name__))

    def call(x):
        calls.append(True)
        events.append("call")
        if stage == "call":
            msg = "call boom"
            raise ValueError(msg)
        return x

    output = Node()
    task = TaskWithoutPath(
        name="task",
        function=call,
        depends_on={"x": Node(value=42)},
        produces={"return": output},
    )
    worker = TaskWorker(
        capture=CaptureMethod.SYS,
        log_level=logging.INFO,
        filterwarnings=("always::UserWarning",),
        shared_memory=True,
    )
    result = worker.run(task, plugin_manager=_make_pm(Plugin()))

    assert result.exc_info is not None
    if isinstance(expected_error, str):
        assert result.exc_info[0].__name__ == expected_error
    else:
        assert result.exc_info[0] is expected_error
    assert isinstance(result.exc_info[2], TracebackType)
    assert result.carry_over_products is None
    assert result.stdout == "hook out\n"
    assert result.stderr == "hook err\n"
    assert result.warning_reports
    assert result.logs
    assert result.duration is not None
    assert events == ["task_setup", *expected_events]
    if stage in {"task_setup", "load"}:
        assert not calls
    else:
        assert calls == [True]


def test_task_teardown_failure_marks_success_failed_and_preserves_diagnostics():
    events = []
    output = PythonNode()

    class Plugin:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append(("teardown", result.exc_info))
            sys.stdout.write("teardown out\n")
            msg = "teardown boom"
            raise RuntimeError(msg)

    def task():
        sys.stdout.write("body out\n")
        logging.getLogger("worker_lifecycle").info("body log")
        warnings.warn("body warning", UserWarning, stacklevel=1)
        return 42

    task_obj = TaskWithoutPath(name="task", function=task, produces={"return": output})
    worker = TaskWorker(
        capture=CaptureMethod.SYS,
        log_level=logging.INFO,
        filterwarnings=("always::UserWarning",),
    )
    result = worker.run(task_obj, plugin_manager=_make_pm(Plugin()))

    assert result.exc_info is not None
    assert result.exc_info[0] is RuntimeError
    assert isinstance(result.exc_info[1], RuntimeError)
    assert isinstance(result.exc_info[2], Trace)
    assert result.carry_over_products is None
    assert result.stdout == "body out\nteardown out\n"
    assert result.warning_reports
    assert result.logs
    assert result.duration is not None
    assert events == [("teardown", None)]


def test_task_teardown_failure_preserves_body_failure_as_note():
    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append(("teardown", type(result.exc_info[1]).__name__))
            msg = "teardown boom"
            raise RuntimeError(msg)

    def task():
        sys.stdout.write("body out\n")
        msg = "body boom"
        raise KeyError(msg)

    worker = TaskWorker(capture=CaptureMethod.SYS)
    result = worker.run(
        TaskWithoutPath(name="task", function=task),
        plugin_manager=_make_pm(Plugin()),
    )

    assert result.exc_info is not None
    assert result.exc_info[0] is KeyError
    body_error = result.exc_info[1]
    assert isinstance(body_error, KeyError)
    assert any("teardown boom" in note for note in body_error.__notes__)
    assert isinstance(result.exc_info[2], Trace)
    assert result.stdout == "body out\n"
    assert result.carry_over_products is None
    assert result.duration is not None
    assert events == [("teardown", "KeyError")]


def test_task_teardown_failure_uses_pluggy_dispatch_and_unwinds_resources():
    events = []

    class EarlierPlugin:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("earlier")

    class FailingPlugin:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("failing")
            msg = "first boom"
            raise RuntimeError(msg)

    class SetupPlugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.resources.callback(events.append, "cleanup")

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 1),
        plugin_manager=_make_pm(EarlierPlugin(), FailingPlugin(), SetupPlugin()),
    )
    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], RuntimeError)
    assert result.carry_over_products is None
    assert events == ["failing", "cleanup"]


def test_resource_cleanup_is_lifo_all_attempted_and_surfaces_errors():
    events = []

    def make_callback(name, *, error=None):
        def callback():
            events.append(name)
            if error is not None:
                raise error

        return callback

    session = TaskWorker().session(_make_pm())
    session.start()
    session.resources.callback(make_callback("first"))
    session.resources.callback(
        make_callback("second", error=RuntimeError("second boom"))
    )
    session.resources.callback(make_callback("third", error=ValueError("third boom")))
    session.resources.callback(make_callback("fourth"))
    assert len(session.resources) == 4

    with pytest.raises(BaseExceptionGroup) as exc_info:
        session.close()
    assert events == ["fourth", "third", "second", "first"]
    assert [type(error) for error in exc_info.value.exceptions] == [
        ValueError,
        RuntimeError,
    ]
    assert len(session.resources) == 0
    assert session.resources.closed
    session.close()
    assert events == ["fourth", "third", "second", "first"]
    with pytest.raises(RuntimeError, match="closed"):
        session.resources.callback(make_callback("late"))


def test_enter_context_cleanup_is_lifo_and_errors_surface():
    events = []

    class Context:
        def __init__(self, name, error=None):
            self.name = name
            self.error = error

        def __enter__(self):
            events.append(f"enter {self.name}")
            return self.name

        def __exit__(self, exc_type, exc_value, tb):
            events.append(f"exit {self.name}")
            if self.error is not None:
                raise self.error
            return False

    session = TaskWorker().session(_make_pm())
    session.start()
    assert session.resources.enter_context(Context("first")) == "first"
    assert (
        session.resources.enter_context(Context("second", RuntimeError("exit boom")))
        == "second"
    )
    events.clear()

    with pytest.raises(RuntimeError, match="exit boom"):
        session.close()
    assert events == ["exit second", "exit first"]


def test_resource_cleanup_failure_in_short_lived_run_clears_products():
    output = PythonNode()

    def fail_cleanup():
        msg = "cleanup boom"
        raise RuntimeError(msg)

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.resources.callback(fail_cleanup)

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 42, produces={"return": output}),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], RuntimeError)
    assert isinstance(result.exc_info[2], Trace)
    assert output.value == 42
    assert result.carry_over_products is None


@pytest.mark.parametrize("failure_count", [1, 2])
def test_persistent_worker_teardown_failure_raises_or_aggregates(failure_count):
    events = []
    errors = [ValueError("teardown one"), RuntimeError("teardown two")]

    def fail_cleanup():
        events.append("failing cleanup")
        raise errors[1]

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.resources.callback(events.append, "cleanup")
            if failure_count == 2:
                session.resources.callback(fail_cleanup)

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")
            raise errors[0]

    session = TaskWorker().session(_make_pm(Plugin()))
    session.start()
    if failure_count == 1:
        with pytest.raises(ValueError, match="teardown one") as exc_info:
            session.close()
        assert exc_info.value is errors[0]
    else:
        with pytest.raises(BaseExceptionGroup) as exc_info:
            session.close()
        assert {type(error) for error in exc_info.value.exceptions} == {
            ValueError,
            RuntimeError,
        }
    expected_events = ["teardown", "cleanup"]
    if failure_count == 2:
        expected_events.insert(1, "failing cleanup")
    assert events == expected_events
    session.close()
    assert events == expected_events


def test_short_lived_worker_teardown_failure_marks_failed_and_clears_products():
    output = PythonNode()

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.resources.callback(lambda: None)

        @hookimpl
        def pytask_worker_teardown(self, session):
            sys.stdout.write("teardown out\n")
            msg = "worker teardown boom"
            raise RuntimeError(msg)

    def task():
        sys.stdout.write("body out\n")
        return 42

    worker = TaskWorker(capture=CaptureMethod.SYS)
    result = worker.run(
        TaskWithoutPath(name="task", function=task, produces={"return": output}),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], RuntimeError)
    assert isinstance(result.exc_info[2], Trace)
    assert result.carry_over_products is None
    assert output.value == 42
    assert result.stdout == "body out\nteardown out\n"
    assert result.duration is not None


def test_short_lived_teardown_failure_does_not_apply_products_to_coordinator():
    plugin_pm = _make_pm(_TeardownFailurePlugin())
    coordinator_output = PythonNode(value=None)
    coordinator_task = TaskWithoutPath(
        name="fit",
        function=lambda: 42,
        produces={"return": coordinator_output},
    )
    worker_task = deepcopy(coordinator_task)

    result = TaskWorker(shared_memory=False).run(worker_task, plugin_manager=plugin_pm)

    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], RuntimeError)
    assert result.carry_over_products is None
    assert coordinator_output.value is None
    apply_task_products(coordinator_task, result.carry_over_products)
    assert coordinator_output.value is None

    shared_output = PythonNode(value=None)
    shared_task = TaskWithoutPath(
        name="fit_shared",
        function=lambda: 42,
        produces={"return": shared_output},
    )
    shared_result = TaskWorker(shared_memory=True).run(
        shared_task, plugin_manager=plugin_pm
    )
    assert shared_result.exc_info is not None
    assert isinstance(shared_result.exc_info[1], RuntimeError)
    assert shared_result.carry_over_products is None
    assert shared_output.value == 42


class _TeardownFailurePlugin:
    @hookimpl
    def pytask_worker_teardown(self, session):
        msg = "worker teardown boom"
        raise RuntimeError(msg)


def test_short_lived_worker_teardown_failure_does_not_mask_body_failure():
    class Plugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            msg = "worker teardown boom"
            raise RuntimeError(msg)

    def task():
        msg = "body boom"
        raise KeyError(msg)

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=task),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is KeyError
    body_error = result.exc_info[1]
    assert any("worker teardown boom" in note for note in body_error.__notes__)
    assert result.carry_over_products is None


def test_short_lived_worker_teardown_failure_does_not_mask_setup_failure():
    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            msg = "setup boom"
            raise ValueError(msg)

        @hookimpl
        def pytask_worker_teardown(self, session):
            msg = "worker teardown boom"
            raise RuntimeError(msg)

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 1),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is ValueError
    setup_error = result.exc_info[1]
    assert any("worker teardown boom" in note for note in setup_error.__notes__)


def test_context_manager_close_failure_does_not_mask_body_exception():
    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")
            msg = "teardown boom"
            raise RuntimeError(msg)

    def raise_body():
        msg = "body boom"
        raise KeyError(msg)

    session = TaskWorker().session(_make_pm(Plugin()))
    with pytest.raises(KeyError) as exc_info, session:
        raise_body()
    assert isinstance(exc_info.value, KeyError)
    assert any("teardown boom" in note for note in exc_info.value.__notes__)
    assert events == ["teardown"]
    assert session.closed


def test_context_manager_close_failure_raises_when_body_succeeds():
    class Plugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            msg = "teardown boom"
            raise RuntimeError(msg)

    session = TaskWorker().session(_make_pm(Plugin()))
    with pytest.raises(RuntimeError, match="teardown boom"), session:
        pass
    assert session.closed


def test_short_lived_cleanup_errors_annotate_body_failure():
    def fail_cleanup():
        msg = "cleanup boom"
        raise RuntimeError(msg)

    def fail_body():
        msg = "body boom"
        raise ValueError(msg)

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.resources.callback(fail_cleanup)

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=fail_body),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], ValueError)
    assert any("cleanup boom" in note for note in result.exc_info[1].__notes__)


@pytest.mark.parametrize("error", [KeyboardInterrupt, SystemExit])
def test_worker_captures_interrupts_in_task_result_and_runs_cleanup(error):
    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            session.resources.callback(events.append, "cleanup")

        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append(("task_teardown", result.exc_info is not None))

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    def task():
        raise error

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=task),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is error
    assert isinstance(result.exc_info[2], Trace)
    assert [event[0] for event in events if isinstance(event, tuple)] == [
        "task_teardown"
    ]
    assert events[0] == "setup"
    assert events[-2:] == ["teardown", "cleanup"]
    assert events[1] == ("task_teardown", True)


@pytest.mark.parametrize("error", [KeyboardInterrupt, SystemExit])
def test_setup_interrupts_raise_in_start_and_are_captured_in_run(error):
    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            raise error

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    pm = _make_pm(Plugin())
    session = TaskWorker().session(pm)
    with pytest.raises(error):
        session.start()
    result = session.run(TaskWithoutPath(name="task", function=lambda: 1))
    assert result.exc_info is not None
    assert result.exc_info[0] is error
    assert isinstance(result.exc_info[2], Trace)
    session.close()
    assert events == ["setup", "teardown"]

    short_lived = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 1),
        plugin_manager=pm,
    )
    assert short_lived.exc_info is not None
    assert short_lived.exc_info[0] is error


def test_teardown_interrupt_surfaces_as_task_failure_and_persistent_close_error():
    class Plugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            raise KeyboardInterrupt

    pm = _make_pm(Plugin())
    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 1),
        plugin_manager=pm,
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is KeyboardInterrupt

    session = TaskWorker().session(pm)
    session.start()
    with pytest.raises(KeyboardInterrupt):
        session.close()


@pytest.mark.parametrize("stage", ["load", "save"])
def test_async_cancellation_runs_worker_cleanup_and_preserves_semantics(  # noqa: C901
    stage,
):
    started = Event()
    release = Event()
    events = []

    def block():
        started.set()
        assert release.wait(timeout=10)

    class Node(PythonNode):
        def load(self, is_product=False):
            if stage == "load":
                block()
            return super().load(is_product=is_product)

        def save(self, value):
            block()
            super().save(value)

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            session.resources.callback(events.append, "cleanup")

        @hookimpl
        def pytask_worker_task_setup(self, session, task):
            events.append("task_setup")

        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append(
                (
                    "task_teardown",
                    None if result.exc_info is None else result.exc_info[0],
                )
            )

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    output = Node(value=None)
    task = TaskWithoutPath(
        name="compute",
        function=lambda x: x,
        depends_on={"x": Node(value=42)},
        produces={"return": output},
    )

    async def cancel():
        running = asyncio.create_task(
            TaskWorker(shared_memory=True).run_async(
                task, plugin_manager=_make_pm(Plugin())
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 5)
            running.cancel()
        finally:
            release.set()
        return await running

    if stage == "load":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(cancel())
        assert output.value is None
    else:
        result = asyncio.run(cancel())
        assert result.exc_info is None
        assert output.value == 42

    expected_task_error = asyncio.CancelledError if stage == "load" else None
    assert events[0] == "setup"
    assert "task_setup" in events
    assert ("task_teardown", expected_task_error) in events
    assert events[-2:] == ["teardown", "cleanup"]
    assert events.count("setup") == 1
    assert events.count("task_setup") == 1
    assert (
        sum(event[0] == "task_teardown" for event in events if isinstance(event, tuple))
        == 1
    )
    assert events.count("teardown") == 1
    assert events.count("cleanup") == 1


def test_persistent_session_survives_task_cancellation_and_closes_once():
    started = Event()
    release = Event()
    events = []

    def block():
        started.set()
        assert release.wait(timeout=10)

    class Node(PythonNode):
        def load(self, is_product=False):
            block()
            return super().load(is_product=is_product)

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            session.resources.callback(events.append, "cleanup")

        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append(
                (
                    f"task_teardown:{task.name}",
                    None if result.exc_info is None else result.exc_info[0],
                )
            )

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    session = TaskWorker(shared_memory=True).session(_make_pm(Plugin()))
    session.start()
    cancelled_task = TaskWithoutPath(
        name="cancelled",
        function=lambda x: x,
        depends_on={"x": Node(value=1)},
    )

    async def cancel():
        running = asyncio.create_task(session.run_async(cancelled_task))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            running.cancel()
        finally:
            release.set()
        return await running

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancel())
    assert not session.closed
    assert events == ["setup", ("task_teardown:cancelled", asyncio.CancelledError)]

    result = session.run(
        TaskWithoutPath(
            name="next", function=lambda: 2, produces={"return": PythonNode()}
        )
    )
    assert result.exc_info is None
    events.clear()
    session.close()
    assert events == ["teardown", "cleanup"]


def test_concurrent_sessions_keep_state_and_resources_isolated():
    barrier = Barrier(2, timeout=5)
    lock = Lock()
    counter = [0]
    records = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            with lock:
                counter[0] += 1
                token = counter[0]
            session.state["token"] = token
            session.state["tasks"] = []
            reset = token
            session.resources.callback(lambda: records.append(("cleanup", reset)))

        @hookimpl
        def pytask_worker_task_setup(self, session, task):
            session.state["tasks"].append(task.name)
            barrier.wait()
            session.state["snapshot"] = list(session.state["tasks"])

        @hookimpl
        def pytask_worker_teardown(self, session):
            records.append(("teardown", session.state["token"]))

    pm = _make_pm(Plugin())
    worker = TaskWorker()

    def run(name):
        with worker.session(pm) as session:
            result = session.run(TaskWithoutPath(name=name, function=lambda: name))
            assert result.exc_info is None
            return (
                session.state["token"],
                session.state["tasks"],
                session.state["snapshot"],
            )

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(run, "first")
        second = pool.submit(run, "second")
        results = [first.result(timeout=10), second.result(timeout=10)]

    assert sorted(token for token, _, _ in results) == [1, 2]
    assert all(len(tasks) == 1 for _, tasks, _ in results)
    assert {tasks[0] for _, tasks, _ in results} == {"first", "second"}
    assert {snapshot[0] for _, _, snapshot in results} == {"first", "second"}
    cleanups = sorted(token for kind, token in records if kind == "cleanup")
    teardowns = sorted(token for kind, token in records if kind == "teardown")
    assert cleanups == [1, 2]
    assert teardowns == [1, 2]


def test_same_persistent_session_serializes_sync_and_async_calls():
    sync_started = Event()
    release_sync = Event()
    events = []

    def blocking_task():
        events.append("sync-start")
        assert sync_started.set() is None
        assert release_sync.wait(timeout=10)
        events.append("sync-end")
        return "sync"

    async def async_task():
        events.append(("async",))
        return "async"

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.state["busy"] = False

        @hookimpl
        def pytask_worker_task_setup(self, session, task):
            assert not session.state["busy"], f"overlap with {task.name}"
            session.state["busy"] = True
            events.append(("task-setup", task.name))

        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            del task, result
            session.state["busy"] = False
            events.append(("task-teardown",))

    session = TaskWorker().session(_make_pm(Plugin()))
    session.start()
    try:
        with ThreadPoolExecutor(1) as pool:
            sync_future = pool.submit(
                session.run,
                TaskWithoutPath(name="sync", function=blocking_task),
            )
            assert sync_started.wait(timeout=5)
            loop_can_run = Event()

            async def await_sync():
                loop_can_run.set()
                pending = asyncio.create_task(
                    session.run_async(
                        TaskWithoutPath(name="async", function=async_task)
                    )
                )
                await asyncio.sleep(0.05)
                assert not pending.done()
                release_sync.set()
                return await asyncio.wait_for(pending, timeout=10)

            result = asyncio.run(await_sync())
            assert result.exc_info is None
            assert loop_can_run.is_set()
            assert sync_future.result(timeout=10).exc_info is None
    finally:
        session.close()

    assert events == [
        ("task-setup", "sync"),
        "sync-start",
        "sync-end",
        ("task-teardown",),
        ("task-setup", "async"),
        ("async",),
        ("task-teardown",),
    ]


def test_cancelled_async_waiter_does_not_leak_session_lock():
    started = Event()
    release = Event()
    plugin_events = []

    async def blocker():
        assert started.set() is None
        await asyncio.to_thread(release.wait, 10)
        return 1

    async def quick():
        return 2

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.state["busy"] = False
            plugin_events.append("setup")

        @hookimpl
        def pytask_worker_task_setup(self, session, task):
            assert not session.state["busy"]
            session.state["busy"] = True

        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            del task, result
            session.state["busy"] = False

    session = TaskWorker().session(_make_pm(Plugin()))
    session.start()

    async def scenario():
        first = asyncio.create_task(
            session.run_async(TaskWithoutPath(name="first", function=blocker))
        )
        assert await asyncio.to_thread(started.wait, 5)
        second = asyncio.create_task(
            session.run_async(TaskWithoutPath(name="second", function=quick))
        )
        await asyncio.sleep(0.1)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        release.set()
        assert (await asyncio.wait_for(first, timeout=10)).exc_info is None
        third = await asyncio.wait_for(
            session.run_async(TaskWithoutPath(name="third", function=quick)),
            timeout=10,
        )
        assert third.exc_info is None

    try:
        asyncio.run(scenario())
    finally:
        session.close()
    assert plugin_events == ["setup"]


def test_cancelled_async_waiters_do_not_block_active_task_offload():
    started = Event()
    release = Event()

    async def blocker():
        started.set()
        await asyncio.to_thread(release.wait, 10)
        return 1

    async def quick():
        return 2

    session = TaskWorker(shared_memory=True).session(_make_pm())
    session.start()

    async def scenario():
        first = asyncio.create_task(
            session.run_async(
                TaskWithoutPath(
                    name="first",
                    function=blocker,
                    produces={"return": PythonNode()},
                )
            )
        )
        assert await asyncio.to_thread(started.wait, 5)
        waiters = [
            asyncio.create_task(
                session.run_async(TaskWithoutPath(name=f"wait-{index}", function=quick))
            )
            for index in range(96)
        ]
        await asyncio.sleep(0.05)
        for waiter in waiters:
            waiter.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)
        release.set()
        first_result = await asyncio.wait_for(first, timeout=10)
        assert first_result.exc_info is None
        third = await asyncio.wait_for(
            session.run_async(
                TaskWithoutPath(
                    name="third",
                    function=quick,
                    produces={"return": PythonNode()},
                )
            ),
            timeout=10,
        )
        assert third.exc_info is None

    try:
        asyncio.run(scenario())
    finally:
        session.close()


def test_cancelled_async_waiter_does_not_leak_after_loop_close():
    started = Event()
    release = Event()

    def blocker():
        started.set()
        assert release.wait(timeout=10)
        return 1

    def quick():
        return 2

    session = TaskWorker().session(_make_pm())
    session.start()
    pool = ThreadPoolExecutor(1)
    try:
        sync_future = pool.submit(
            session.run, TaskWithoutPath(name="sync", function=blocker)
        )
        assert started.wait(timeout=5)
        loop = asyncio.new_event_loop()
        waiter = loop.create_task(
            session.run_async(TaskWithoutPath(name="waiter", function=quick))
        )
        loop.run_until_complete(asyncio.sleep(0.05))
        waiter.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            loop.run_until_complete(waiter)
        loop.close()
        release.set()
        assert sync_future.result(timeout=10).exc_info is None
        follow_up = pool.submit(
            session.run, TaskWithoutPath(name="follow-up", function=quick)
        )
        assert follow_up.result(timeout=10).exc_info is None
    finally:
        release.set()
        pool.shutdown(wait=True)
        session.close()


def test_close_waits_for_active_task_and_rejects_new_work():
    started = Event()
    release = Event()
    finished = Event()
    events = []

    def blocking_task():
        events.append("task-start")
        started.set()
        assert release.wait(timeout=10)
        events.append("task-end")

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            session.resources.callback(events.append, "cleanup")

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    session = TaskWorker().session(_make_pm(Plugin()))
    session.start()

    def close_session():
        session.close()
        finished.set()

    with ThreadPoolExecutor(2) as pool:
        running = pool.submit(
            session.run,
            TaskWithoutPath(name="blocking", function=blocking_task),
        )
        assert started.wait(timeout=5)
        closing = pool.submit(close_session)
        deadline_events = []
        for _ in range(50):
            if finished.is_set():
                break
            try:
                session.run(TaskWithoutPath(name="late", function=lambda: None))
            except RuntimeError as error:
                deadline_events.append(str(error))
                break
            time.sleep(0.02)
        assert not finished.is_set()
        assert deadline_events
        assert "closed" in deadline_events[0]
        release.set()
        assert running.result(timeout=10).exc_info is None
        closing.result(timeout=10)
    assert finished.is_set()
    assert events.index("setup") < events.index("task-start")
    assert events.index("task-start") < events.index("task-end")
    assert events.index("task-end") < events.index("teardown")
    assert events[-1] == "cleanup"
    assert events.count("teardown") == 1
    assert events.count("cleanup") == 1


def test_concurrent_start_and_close_run_lifecycle_once():
    setup_entered = Event()
    release_setup = Event()
    teardown_entered = Event()
    release_teardown = Event()
    counts = {"setup": 0, "teardown": 0, "cleanup": 0}
    lock = Lock()

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            with lock:
                counts["setup"] += 1
            setup_entered.set()
            assert release_setup.wait(timeout=10)
            session.resources.callback(_cleanup)

        @hookimpl
        def pytask_worker_teardown(self, session):
            del session
            with lock:
                counts["teardown"] += 1
            teardown_entered.set()
            assert release_teardown.wait(timeout=10)

    def _cleanup():
        with lock:
            counts["cleanup"] += 1

    session = TaskWorker().session(_make_pm(Plugin()))
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(session.start)
        assert setup_entered.wait(timeout=5)
        second = pool.submit(session.start)
        release_setup.set()
        first.result(timeout=10)
        second.result(timeout=10)
        assert counts == {"setup": 1, "teardown": 0, "cleanup": 0}

        close_one = pool.submit(session.close)
        assert teardown_entered.wait(timeout=5)
        close_two = pool.submit(session.close)
        assert not close_two.done()
        release_teardown.set()
        close_one.result(timeout=10)
        close_two.result(timeout=10)
    assert counts == {"setup": 1, "teardown": 1, "cleanup": 1}
    assert session.closed
    assert session.closing


def test_worker_plugin_manager_is_local_and_caches_discovery(monkeypatch):
    events = []

    class EntryPointPlugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("entrypoint setup")

    calls = []

    def fake_load(self, group, name=None):
        calls.append(group)
        self.register(EntryPointPlugin(), name="test_entrypoint_plugin")
        return 1

    pluginmanager._worker_plugin_template.cache_clear()
    try:
        monkeypatch.setattr(PluginManager, "load_setuptools_entrypoints", fake_load)
        first = pluginmanager.get_worker_plugin_manager()
        second = pluginmanager.get_worker_plugin_manager()
        assert first is not second
        assert calls == ["pytask"]
        assert first.has_plugin("test_entrypoint_plugin")
        assert second.has_plugin("test_entrypoint_plugin")
        assert first.hook.pytask_worker_setup.has_spec()

        session = TaskWorker().session(first)
        with session:
            pass
        assert events == ["entrypoint setup"]

        session = TaskWorker().session(second)
        with session:
            pass
        assert events == ["entrypoint setup", "entrypoint setup"]
    finally:
        pluginmanager._worker_plugin_template.cache_clear()


def test_injected_plugin_manager_without_hookspecs_is_completed():
    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    pm = PluginManager("pytask")
    pm.register(Plugin())
    session = WorkerSession(TaskWorker(), pm)
    session.start()
    session.close()
    assert events == ["setup", "teardown"]


def test_injected_plugin_manager_adds_only_missing_worker_hookspecs():
    events = []
    spec = HookspecMarker("pytask")

    class PartialSpecs:
        @spec
        def pytask_worker_setup(self, session): ...

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")

        @hookimpl
        def pytask_worker_task_setup(self, session, task):
            events.append("task_setup")

        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("task_teardown")

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    pm = PluginManager("pytask")
    pm.add_hookspecs(PartialSpecs)
    pm.register(Plugin(), "plugin")
    session = WorkerSession(TaskWorker(), pm)
    assert pm.hook.pytask_worker_teardown.has_spec()
    assert pm.hook.pytask_worker_task_setup.has_spec()
    assert pm.hook.pytask_worker_task_teardown.has_spec()
    with session:
        result = session.run(TaskWithoutPath(name="task", function=lambda: 1))
    assert result.exc_info is None
    assert events == ["setup", "task_setup", "task_teardown", "teardown"]


def test_injected_plugin_manager_with_wrong_project_is_rejected():
    with pytest.raises(TypeError, match="pytask"):
        WorkerSession(TaskWorker(), PluginManager("other"))
    with pytest.raises(TypeError, match="pytask"):
        WorkerSession(TaskWorker(), object())


def test_close_unwinds_resources_when_teardown_hook_lookup_fails(monkeypatch):
    events = []
    session = TaskWorker().session(_make_pm())
    session.start()
    session.resources.callback(events.append, "cleanup")

    class BrokenHook:
        @property
        def pytask_worker_teardown(self):
            msg = "hook lookup failed"
            raise RuntimeError(msg)

    monkeypatch.setattr(session, "hook", BrokenHook())
    with pytest.raises(RuntimeError, match="hook lookup failed"):
        session.close()
    assert events == ["cleanup"]
    assert session.resources.closed
    assert session.closed


def test_worker_teardown_preserves_new_and_old_style_wrapper_semantics():
    events = []

    class InnerPlugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("inner")

    class NewStyleWrapper:
        @hookimpl(wrapper=True)
        def pytask_worker_teardown(self, session):
            events.append("new pre")
            result = yield
            events.append(("new post", result))
            return result

    class OldStyleWrapper:
        @hookimpl(hookwrapper=True)
        def pytask_worker_teardown(self, session):
            events.append("old pre")
            outcome = yield
            events.append(("old post", outcome.get_result()))

    pm = _make_pm(InnerPlugin(), NewStyleWrapper(), OldStyleWrapper())
    with TaskWorker().session(pm) as session:
        pass

    assert events.count("inner") == 1
    assert events.index("old pre") < events.index("inner")
    assert events.index("new pre") < events.index("inner")
    inner_index = events.index("inner")
    assert any(isinstance(event, tuple) and event[0] == "new post" for event in events)
    assert any(isinstance(event, tuple) and event[0] == "old post" for event in events)
    assert all(
        index > inner_index
        for index, event in enumerate(events)
        if isinstance(event, tuple)
    )
    assert session.closed


def test_worker_teardown_wrappers_preserve_pluggy_semantics_on_failure():
    events = []

    class FailingInner:
        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("failing")
            msg = "inner boom"
            raise ValueError(msg)

    class SecondInner:
        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("second")

    class NewStyleWrapper:
        @hookimpl(wrapper=True)
        def pytask_worker_teardown(self, session):
            events.append("new pre")
            try:
                yield
            finally:
                events.append("new post")

    class OldStyleWrapper:
        @hookimpl(hookwrapper=True)
        def pytask_worker_teardown(self, session):
            events.append("old pre")
            outcome = yield
            try:
                outcome.get_result()
            except ValueError as error:
                events.append(("old error", str(error)))
                raise
            finally:
                events.append("old post")

    session = TaskWorker().session(
        _make_pm(SecondInner(), FailingInner(), NewStyleWrapper(), OldStyleWrapper())
    )
    session.start()
    with (
        pytest.raises(ValueError, match="inner boom"),
        pytest.warns(PluggyTeardownRaisedWarning),
    ):
        session.close()

    assert "failing" in events
    assert "second" not in events
    assert events.count("new post") == 1
    assert events.count("old post") == 1
    assert ("old error", "inner boom") in events
    assert events.index("new pre") < events.index("failing")
    assert events.index("old pre") < events.index("failing")
    assert events.index("new post") > events.index("failing")
    assert events.index("old post") > events.index("failing")


def test_task_teardown_wrappers_preserve_pluggy_semantics():
    events = []

    class InnerPlugin:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("inner")

    class NewStyleWrapper:
        @hookimpl(wrapper=True)
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("new pre")
            value = yield
            events.append(("new post", value))
            return value

    class OldStyleWrapper:
        @hookimpl(hookwrapper=True)
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("old pre")
            outcome = yield
            events.append(("old post", outcome.get_result()))

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 1),
        plugin_manager=_make_pm(InnerPlugin(), NewStyleWrapper(), OldStyleWrapper()),
    )
    assert result.exc_info is None
    assert events.index("old pre") < events.index("inner")
    assert events.index("new pre") < events.index("inner")
    inner_index = events.index("inner")
    assert all(
        index > inner_index
        for index, event in enumerate(events)
        if isinstance(event, tuple)
    )


def test_task_teardown_wrappers_preserve_pluggy_semantics_on_failure():
    events = []

    class FailingInner:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("failing")
            msg = "inner boom"
            raise ValueError(msg)

    class SecondInner:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("second")

    class NewStyleWrapper:
        @hookimpl(wrapper=True)
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("new pre")
            try:
                yield
            finally:
                events.append("new post")

    class OldStyleWrapper:
        @hookimpl(hookwrapper=True)
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("old pre")
            outcome = yield
            try:
                outcome.get_result()
            except ValueError as error:
                events.append(("old error", str(error)))
                raise
            finally:
                events.append("old post")

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 1),
        plugin_manager=_make_pm(
            SecondInner(), FailingInner(), NewStyleWrapper(), OldStyleWrapper()
        ),
    )
    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], ValueError)
    assert result.carry_over_products is None
    assert "failing" in events
    assert "second" not in events
    assert events.count("new post") == 1
    assert events.count("old post") == 1
    assert ("old error", "inner boom") in events


def test_task_teardown_old_style_wrapper_can_suppress_via_force_result():
    events = []

    class FailingInner:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("failing")
            msg = "inner boom"
            raise ValueError(msg)

    class Wrapper:
        @hookimpl(hookwrapper=True)
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("pre")
            outcome = yield
            try:
                outcome.get_result()
            except ValueError:
                events.append("suppressed")
                outcome.force_result([])
            events.append("post")

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 1),
        plugin_manager=_make_pm(FailingInner(), Wrapper()),
    )
    assert result.exc_info is None
    assert events == ["pre", "failing", "suppressed", "post"]


def test_task_worker_setstate_defaults_missing_hook_modules():
    worker = TaskWorker.__new__(TaskWorker)
    state = {
        field.name: getattr(TaskWorker(), field.name)
        for field in fields(TaskWorker)
        if field.name != "hook_modules"
    }
    worker.__setstate__(state)
    assert worker.hook_modules == ()
    assert worker == TaskWorker()


@pytest.mark.parametrize(
    "error_type",
    [
        pytest.param(type("WorkerBaseException", (BaseException,), {}), id="custom"),
        asyncio.CancelledError,
        GeneratorExit,
    ],
)
def test_setup_base_exception_is_cached_and_prevents_tasks(error_type):
    events = []
    error = error_type("setup boom")
    task_called = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            session.resources.callback(events.append, "cleanup")
            raise error

        @hookimpl
        def pytask_worker_task_setup(self, session, task):
            events.append("task_setup")

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")

    session = TaskWorker().session(_make_pm(Plugin()))
    with pytest.raises(error_type) as exc_info:
        session.start()
    assert exc_info.value is error
    with pytest.raises(error_type) as second:
        session.start()
    assert second.value is error
    result = session.run(
        TaskWithoutPath(name="task", function=lambda: task_called.append(True))
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is error_type
    assert result.exc_info[1] is error
    assert isinstance(result.exc_info[2], Trace)
    assert result.carry_over_products is None
    assert not task_called
    assert events == ["setup"]
    session.close()
    assert events == ["setup", "teardown", "cleanup"]

    auto_session = TaskWorker().session(_make_pm(Plugin()))
    auto_result = auto_session.run(
        TaskWithoutPath(name="task", function=lambda: task_called.append(True))
    )
    assert auto_result.exc_info is not None
    assert auto_result.exc_info[0] is error_type
    assert auto_result.exc_info[1] is error
    assert not task_called
    with pytest.raises(error_type) as cached:
        auto_session.start()
    assert cached.value is error
    auto_session.close()


def test_worker_plugin_template_shares_plugins_but_isolates_session_state(
    monkeypatch,
):
    class StatefulPlugin:
        def __init__(self):
            self.setup_calls = 0

        @hookimpl
        def pytask_worker_setup(self, session):
            self.setup_calls += 1
            session.state["setup_calls"] = self.setup_calls

    plugin = StatefulPlugin()

    def fake_load(self, group, name=None):
        self.register(plugin, name="stateful_worker_plugin")
        return 1

    pluginmanager._worker_plugin_template.cache_clear()
    try:
        monkeypatch.setattr(PluginManager, "load_setuptools_entrypoints", fake_load)
        first_pm = pluginmanager.get_worker_plugin_manager()
        second_pm = pluginmanager.get_worker_plugin_manager()
        assert first_pm.get_plugin("stateful_worker_plugin") is plugin
        assert second_pm.get_plugin("stateful_worker_plugin") is plugin
        assert first_pm is not second_pm

        with TaskWorker().session(first_pm) as first:
            pass
        with TaskWorker().session(second_pm) as second:
            pass
        assert plugin.setup_calls == 2
        assert first.state["setup_calls"] == 1
        assert second.state["setup_calls"] == 2
        assert first.state is not second.state
    finally:
        pluginmanager._worker_plugin_template.cache_clear()


def test_worker_plugin_manager_skips_unrelated_builtin_plugins(monkeypatch):
    pluginmanager._worker_plugin_template.cache_clear()
    try:
        template = pluginmanager._worker_plugin_template()
        assert all(not name.startswith("_pytask.") for name, _ in template)
        registered = []
        original_register = PluginManager.register

        def counting_register(self, plugin, name=None):
            registered.append(name)
            return original_register(self, plugin, name=name)

        monkeypatch.setattr(PluginManager, "register", counting_register)
        pm = pluginmanager.get_worker_plugin_manager()
        assert not pm.has_plugin("_pytask.build")
        assert registered == [name for name, _ in template]
    finally:
        pluginmanager._worker_plugin_template.cache_clear()


def test_worker_hook_modules_are_loaded_for_short_lived_sessions(tmp_path, monkeypatch):
    marker = tmp_path / "marker.txt"
    module_name = "worker_lifecycle_hook_module"
    module_path = tmp_path / f"{module_name}.py"
    module_path.write_text(
        "from pathlib import Path\n"
        "from pytask import hookimpl\n"
        f"MARKER = Path({str(marker)!r})\n"
        "@hookimpl\n"
        "def pytask_worker_setup(session):\n"
        "    MARKER.write_text('setup', encoding='utf-8')\n"
        "@hookimpl\n"
        "def pytask_worker_task_setup(session, task):\n"
        "    with MARKER.open('a', encoding='utf-8') as file:\n"
        "        file.write('+task')\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop(module_name, None)

    result = TaskWorker(hook_modules=(module_name,)).run(
        TaskWithoutPath(name="task", function=lambda: 1)
    )
    assert result.exc_info is None
    assert marker.read_text(encoding="utf-8") == "setup+task"


def test_missing_hook_module_is_a_cached_setup_failure():
    called = []
    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: called.append(True)),
        hook_modules=("missing_worker_hook_module_xyz",),
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is ModuleNotFoundError
    assert isinstance(result.exc_info[2], Trace)
    assert result.carry_over_products is None
    assert not called


@pytest.mark.parametrize("mode", ["config", "cli_option", "programmatic"])
def test_build_worker_receives_configured_hook_module(tmp_path, runner, mode):
    marker = tmp_path / "worker_hook.txt"
    hooks = tmp_path / "hooks.py"
    hooks.write_text(
        "from pathlib import Path\n"
        "from pytask import hookimpl\n"
        f"MARKER = Path({str(marker)!r})\n"
        "@hookimpl\n"
        "def pytask_worker_setup(session):\n"
        "    MARKER.write_text('setup', encoding='utf-8')\n"
        "@hookimpl\n"
        "def pytask_worker_task_setup(session, task):\n"
        "    with MARKER.open('a', encoding='utf-8') as file:\n"
        "        file.write('+task')\n",
        encoding="utf-8",
    )
    config_text = "[tool.pytask.ini_options.experimental]\nexecution-engine = true\n"
    if mode in {"config", "programmatic"}:
        config_text = (
            '[tool.pytask.ini_options]\nhook_module = ["hooks.py"]\n' + config_text
        )
    (tmp_path / "pyproject.toml").write_text(config_text, encoding="utf-8")
    (tmp_path / "task_example.py").write_text(
        "def task_example():\n    pass\n", encoding="utf-8"
    )

    if mode == "cli_option":
        result = runner.invoke(cli, [str(tmp_path), "-s", "--hook-module", str(hooks)])
        assert result.exit_code == ExitCode.OK, result.output
    elif mode == "config":
        result = runner.invoke(cli, [str(tmp_path), "-s"])
        assert result.exit_code == ExitCode.OK, result.output
    else:
        session = build(paths=tmp_path, capture="no")
        assert session.exit_code == ExitCode.OK
    assert marker.read_text(encoding="utf-8") == "setup+task"


def test_task_teardown_sees_uncaught_custom_base_exception():
    events = []

    class BodyBaseException(BaseException):
        pass

    error = BodyBaseException("body boom")

    class Plugin:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append(None if result.exc_info is None else result.exc_info[0])

    def task():
        raise error

    with pytest.raises(BodyBaseException) as exc_info:
        TaskWorker().run(
            TaskWithoutPath(name="task", function=task),
            plugin_manager=_make_pm(Plugin()),
        )
    assert exc_info.value is error
    assert events == [BodyBaseException]


def test_resources_push_is_lifo_and_receives_none_exception():
    events = []
    received = []

    def exit_callback(*args):
        received.append(args)
        events.append("push")

    session = TaskWorker().session(_make_pm())
    session.start()
    session.resources.push(exit_callback)
    session.resources.callback(events.append, "callback")
    session.close()
    assert events == ["callback", "push"]
    assert received == [(None, None, None)]
    with pytest.raises(RuntimeError, match="closed"):
        session.resources.push(exit_callback)
