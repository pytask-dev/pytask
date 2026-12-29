from __future__ import annotations

import asyncio
import logging
import pickle
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from threading import Barrier
from threading import Event
from threading import Lock
from types import TracebackType

import pytest
from pluggy import PluginManager
from rich.traceback import Trace

import pytask
from _pytask import hookspecs
from _pytask import pluginmanager
from pytask import CaptureMethod
from pytask import PythonNode
from pytask import TaskWithoutPath
from pytask import TaskWorker
from pytask import WorkerResources
from pytask import WorkerSession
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
        self.events.append(
            ("task_teardown", task.name, result.exc_info is not None)
        )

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
    with pytest.raises(FrozenInstanceError):
        setattr(worker, "shared_memory", False)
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
        assert session.run(TaskWithoutPath(name="ok", function=lambda: 1)).exc_info is None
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
            raise ValueError("setup boom")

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
    with pytest.raises(ValueError) as second_exc_info:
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


@pytest.mark.parametrize("shared_memory", [False, True])
def test_short_lived_setup_failure_captures_structured_failure_and_outputs(
    shared_memory,
):
    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            events.append("setup")
            print("setup out")
            print("setup err", file=sys.stderr)
            logging.getLogger("worker_lifecycle").info("setup log")
            warnings.warn("setup warning", UserWarning, stacklevel=1)
            session.resources.callback(events.append, "cleanup")
            raise ValueError("setup boom")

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
    assert isinstance(
        result.exc_info[2], TracebackType if shared_memory else Trace
    )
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
def test_task_stage_failures_retain_task_result_diagnostics(
    stage, expected_events, expected_error
):
    events = []
    calls = []

    class Node(PythonNode):
        def load(self, is_product=False):
            events.append("load")
            if stage == "load":
                raise ValueError("load boom")
            return super().load(is_product=is_product)

        def save(self, value):
            events.append("save")
            if stage == "save":
                raise ValueError("save boom")
            super().save(value)

    class Plugin:
        @hookimpl
        def pytask_worker_task_setup(self, session, task):
            events.append("task_setup")
            print("hook out")
            print("hook err", file=sys.stderr)
            logging.getLogger("worker_lifecycle").info("hook log")
            warnings.warn("hook warning", UserWarning, stacklevel=1)
            if stage == "task_setup":
                raise ValueError("task setup boom")

        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append(("task_teardown", type(result.exc_info[1]).__name__))

    def call(x):
        calls.append(True)
        events.append("call")
        if stage == "call":
            raise ValueError("call boom")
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
            print("teardown out")
            raise RuntimeError("teardown boom")

    def task():
        print("body out")
        logging.getLogger("worker_lifecycle").info("body log")
        warnings.warn("body warning", UserWarning, stacklevel=1)
        return 42

    task_obj = TaskWithoutPath(
        name="task", function=task, produces={"return": output}
    )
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
            raise RuntimeError("teardown boom")

    def task():
        print("body out")
        raise KeyError("body boom")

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


def test_all_task_teardown_implementations_are_attempted():
    events = []

    class FirstPlugin:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("first")
            raise RuntimeError("first boom")

    class SecondPlugin:
        @hookimpl
        def pytask_worker_task_teardown(self, session, task, result):
            events.append("second")

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 1),
        plugin_manager=_make_pm(FirstPlugin(), SecondPlugin()),
    )
    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], RuntimeError)
    assert set(events) == {"first", "second"}
    assert len(events) == 2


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
    session.resources.callback(
        make_callback("third", error=ValueError("third boom"))
    )
    session.resources.callback(make_callback("fourth"))

    with pytest.raises(BaseExceptionGroup) as exc_info:
        session.close()
    assert events == ["fourth", "third", "second", "first"]
    assert [type(error) for error in exc_info.value.exceptions] == [
        ValueError,
        RuntimeError,
    ]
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
    assert session.resources.enter_context(
        Context("second", RuntimeError("exit boom"))
    ) == "second"
    events.clear()

    with pytest.raises(RuntimeError, match="exit boom"):
        session.close()
    assert events == ["exit second", "exit first"]


def test_resource_cleanup_failure_in_short_lived_run_preserves_product():
    output = PythonNode()

    def fail_cleanup():
        raise RuntimeError("cleanup boom")

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.resources.callback(fail_cleanup)

    result = TaskWorker().run(
        TaskWithoutPath(
            name="task", function=lambda: 42, produces={"return": output}
        ),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], RuntimeError)
    assert isinstance(result.exc_info[2], Trace)
    assert output.value == 42
    assert result.carry_over_products == {"return": output}


@pytest.mark.parametrize("failure_count", [1, 2])
def test_persistent_worker_teardown_failure_raises_or_aggregates(failure_count):
    events = []
    errors = [ValueError("teardown one"), RuntimeError("teardown two")]

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.resources.callback(events.append, "cleanup")

        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")
            for error in errors[:failure_count]:
                session.state.setdefault("errors", []).append(error)
            raise errors[0]

    class SecondPlugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("second")
            if failure_count == 2:
                raise errors[1]

    session = TaskWorker().session(_make_pm(Plugin(), SecondPlugin()))
    session.start()
    with pytest.raises(BaseException) as exc_info:
        session.close()
    if failure_count == 1:
        assert exc_info.value is errors[0]
    else:
        assert isinstance(exc_info.value, BaseExceptionGroup)
        assert set(type(error) for error in exc_info.value.exceptions) == {
            ValueError,
            RuntimeError,
        }
    assert set(events) == {"teardown", "second", "cleanup"}
    assert events[-1] == "cleanup"
    assert len(events) == 3
    session.close()
    assert len(events) == 3


def test_short_lived_worker_teardown_failure_surfaces_without_losing_products():
    output = PythonNode()

    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            session.resources.callback(lambda: None)

        @hookimpl
        def pytask_worker_teardown(self, session):
            print("teardown out")
            raise RuntimeError("worker teardown boom")

    def task():
        print("body out")
        return 42

    worker = TaskWorker(capture=CaptureMethod.SYS)
    result = worker.run(
        TaskWithoutPath(
            name="task", function=task, produces={"return": output}
        ),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], RuntimeError)
    assert isinstance(result.exc_info[2], Trace)
    assert result.carry_over_products == {"return": output}
    assert output.value == 42
    assert result.stdout == "body out\nteardown out\n"
    assert result.duration is not None


def test_short_lived_worker_teardown_failure_does_not_mask_body_failure():
    class Plugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            raise RuntimeError("worker teardown boom")

    def task():
        raise KeyError("body boom")

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=task),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is KeyError
    body_error = result.exc_info[1]
    assert any(
        "worker teardown boom" in note for note in body_error.__notes__
    )
    assert result.carry_over_products is None


def test_short_lived_worker_teardown_failure_does_not_mask_setup_failure():
    class Plugin:
        @hookimpl
        def pytask_worker_setup(self, session):
            raise ValueError("setup boom")

        @hookimpl
        def pytask_worker_teardown(self, session):
            raise RuntimeError("worker teardown boom")

    result = TaskWorker().run(
        TaskWithoutPath(name="task", function=lambda: 1),
        plugin_manager=_make_pm(Plugin()),
    )
    assert result.exc_info is not None
    assert result.exc_info[0] is ValueError
    setup_error = result.exc_info[1]
    assert any(
        "worker teardown boom" in note for note in setup_error.__notes__
    )


def test_context_manager_close_failure_does_not_mask_body_exception():
    events = []

    class Plugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            events.append("teardown")
            raise RuntimeError("teardown boom")

    session = TaskWorker().session(_make_pm(Plugin()))
    with pytest.raises(KeyError) as exc_info:
        with session:
            raise KeyError("body boom")
    assert isinstance(exc_info.value, KeyError)
    assert any("teardown boom" in note for note in exc_info.value.__notes__)
    assert events == ["teardown"]
    assert session.closed


def test_context_manager_close_failure_raises_when_body_succeeds():
    class Plugin:
        @hookimpl
        def pytask_worker_teardown(self, session):
            raise RuntimeError("teardown boom")

    session = TaskWorker().session(_make_pm(Plugin()))
    with pytest.raises(RuntimeError, match="teardown boom"):
        with session:
            pass
    assert session.closed


def test_short_lived_cleanup_errors_annotate_body_failure():
    def fail_cleanup():
        raise RuntimeError("cleanup boom")

    def fail_body():
        raise ValueError("body boom")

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
def test_async_cancellation_runs_worker_cleanup_and_preserves_semantics(stage):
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
            events.append("task_teardown")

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

    assert events[0] == "setup"
    assert "task_setup" in events
    assert "task_teardown" in events
    assert events[-2:] == ["teardown", "cleanup"]
    assert events.count("setup") == 1
    assert events.count("task_setup") == 1
    assert events.count("task_teardown") == 1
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
            events.append(f"task_teardown:{task.name}")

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
    assert events == ["setup", "task_teardown:cancelled"]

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
            session.resources.callback(
                lambda: records.append(("cleanup", reset))
            )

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
            result = session.run(
                TaskWithoutPath(name=name, function=lambda: name)
            )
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
        monkeypatch.setattr(
            PluginManager, "load_setuptools_entrypoints", fake_load
        )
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
