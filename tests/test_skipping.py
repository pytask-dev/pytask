from __future__ import annotations

import textwrap
from contextlib import ExitStack as does_not_raise  # noqa: N813
from pathlib import Path

import pytest

from _pytask.node_protocols import PTask
from _pytask.skipping import pytask_execute_task_setup
from pytask import ExecutionReport
from pytask import ExitCode
from pytask import Mark
from pytask import Session
from pytask import Skipped
from pytask import SkippedAncestorFailed
from pytask import SkippedUnchanged
from pytask import Task
from pytask import TaskOutcome
from pytask import build
from pytask import cli
from tests.conftest import noop


def test_skip_unchanged(tmp_path):
    source = """
    def task_dummy():
        pass
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)
    assert session.execution_reports[0].outcome == TaskOutcome.SUCCESS

    session = build(paths=tmp_path)
    exc_info = session.execution_reports[0].exc_info
    assert exc_info is not None
    assert isinstance(exc_info[1], SkippedUnchanged)


def test_skip_unchanged_w_dependencies_and_products(tmp_path):
    source = """
    from pathlib import Path

    def task_dummy(path=Path("in.txt"), produces=Path("out.txt")):
        produces.write_text(path.read_text())
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    tmp_path.joinpath("in.txt").write_text("Original content of in.txt.")

    session = build(paths=tmp_path)

    assert session.execution_reports[0].outcome == TaskOutcome.SUCCESS
    assert tmp_path.joinpath("out.txt").read_text() == "Original content of in.txt."

    session = build(paths=tmp_path)

    assert session.execution_reports[0].outcome == TaskOutcome.SKIP_UNCHANGED
    exc_info = session.execution_reports[0].exc_info
    assert exc_info is not None
    assert isinstance(exc_info[1], SkippedUnchanged)
    assert tmp_path.joinpath("out.txt").read_text() == "Original content of in.txt."


def test_skipif_ancestor_failed(tmp_path):
    source = """
    from pathlib import Path

    def task_first(produces=Path("out.txt")):
        assert 0

    def task_second(path=Path("out.txt")): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)

    assert session.execution_reports[0].outcome == TaskOutcome.FAIL
    exc_info_0 = session.execution_reports[0].exc_info
    assert exc_info_0 is not None
    assert isinstance(exc_info_0[1], Exception)
    assert session.execution_reports[1].outcome == TaskOutcome.SKIP_PREVIOUS_FAILED
    exc_info_1 = session.execution_reports[1].exc_info
    assert exc_info_1 is not None
    assert isinstance(exc_info_1[1], SkippedAncestorFailed)


def test_if_skip_decorator_is_applied_to_following_tasks(tmp_path):
    source = """
    import pytask
    from pathlib import Path

    @pytask.mark.skip
    def task_first(produces=Path("out.txt")):
        assert 0

    def task_second(path=Path("out.txt")): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)

    assert session.execution_reports[0].outcome == TaskOutcome.SKIP
    exc_info_0 = session.execution_reports[0].exc_info
    assert exc_info_0 is not None
    assert isinstance(exc_info_0[1], Skipped)
    assert session.execution_reports[1].outcome == TaskOutcome.SKIP
    exc_info_1 = session.execution_reports[1].exc_info
    assert exc_info_1 is not None
    assert isinstance(exc_info_1[1], Skipped)


def test_skip_with_reason(tmp_path):
    source = """
    import pytask

    @pytask.mark.skip(reason="unavailable")
    def task_first(): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    session = build(paths=tmp_path)
    assert session.execution_reports[0].outcome == TaskOutcome.SKIP
    exc_info = session.execution_reports[0].exc_info
    assert exc_info is not None
    assert str(exc_info[1]) == "unavailable"


@pytest.mark.parametrize(
    "mark_string", ["@pytask.mark.skip", "@pytask.mark.skipif(True, reason='bla')"]
)
def test_skip_if_dependency_is_missing(tmp_path, mark_string):
    source = f"""
    import pytask
    from pathlib import Path

    {mark_string}
    def task_first(path=Path("in.txt")):
        assert 0
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)

    assert session.execution_reports[0].outcome == TaskOutcome.SKIP
    exc_info = session.execution_reports[0].exc_info
    assert exc_info is not None
    assert isinstance(exc_info[1], Skipped)


@pytest.mark.parametrize(
    "mark_string", ["@pytask.mark.skip", "@pytask.mark.skipif(True, reason='bla')"]
)
def test_skip_if_dependency_is_missing_only_for_one_task(runner, tmp_path, mark_string):
    source = f"""
    import pytask
    from pathlib import Path

    {mark_string}
    def task_first(path=Path("in.txt")):
        assert 0

    def task_second(path=Path("in.txt")):
        assert 0
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.FAILED
    assert "in.txt" in result.output
    assert "task_first" not in result.output
    assert "task_second" in result.output


def test_if_skipif_decorator_is_applied_skipping(tmp_path):
    source = """
    import pytask
    from pathlib import Path

    @pytask.mark.skipif(condition=True, reason="bla")
    def task_first(produces=Path("out.txt")):
        assert False

    def task_second(path=Path("out.txt")):
        assert False
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)
    node = session.collection_reports[0].node
    assert isinstance(node, PTask)
    assert len(node.markers) == 1
    assert node.markers[0].name == "skipif"
    assert node.markers[0].args == ()
    assert node.markers[0].kwargs == {"condition": True, "reason": "bla"}

    assert session.execution_reports[0].outcome == TaskOutcome.SKIP
    exc_info_0 = session.execution_reports[0].exc_info
    assert exc_info_0 is not None
    assert isinstance(exc_info_0[1], Skipped)
    assert session.execution_reports[1].outcome == TaskOutcome.SKIP
    exc_info_1 = session.execution_reports[1].exc_info
    assert exc_info_1 is not None
    assert isinstance(exc_info_1[1], Skipped)
    assert exc_info_0[1].args[0] == "bla"


def test_if_skipif_decorator_is_applied_execute(tmp_path):
    source = """
    import pytask
    from pathlib import Path

    @pytask.mark.skipif(False, reason="bla")
    def task_first(produces=Path("out.txt")):
        produces.touch()

    def task_second(path=Path("out.txt")): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)
    node = session.collection_reports[0].node
    assert isinstance(node, PTask)
    assert len(node.markers) == 1
    assert node.markers[0].name == "skipif"
    assert node.markers[0].args == (False,)
    assert node.markers[0].kwargs == {"reason": "bla"}
    assert session.execution_reports[0].outcome == TaskOutcome.SUCCESS
    assert session.execution_reports[0].exc_info is None
    assert session.execution_reports[1].outcome == TaskOutcome.SUCCESS
    assert session.execution_reports[1].exc_info is None


def test_if_skipif_decorator_is_applied_any_condition_matches(tmp_path):
    """Any condition of skipif has to be True and only their message is shown."""
    source = """
    import pytask
    from pathlib import Path

    @pytask.mark.skipif(condition=False, reason="I am fine")
    @pytask.mark.skipif(condition=True, reason="No, I am not.")
    def task_first(produces=Path("out.txt")):
        assert False

    def task_second(path=Path("out.txt")):
        assert False
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)
    node = session.collection_reports[0].node
    assert isinstance(node, PTask)
    assert len(node.markers) == 2
    assert node.markers[0].name == "skipif"
    assert node.markers[0].args == ()
    assert node.markers[0].kwargs == {"condition": True, "reason": "No, I am not."}
    assert node.markers[1].name == "skipif"
    assert node.markers[1].args == ()
    assert node.markers[1].kwargs == {"condition": False, "reason": "I am fine"}

    assert session.execution_reports[0].outcome == TaskOutcome.SKIP
    exc_info_0 = session.execution_reports[0].exc_info
    assert exc_info_0 is not None
    assert isinstance(exc_info_0[1], Skipped)
    assert session.execution_reports[1].outcome == TaskOutcome.SKIP
    exc_info_1 = session.execution_reports[1].exc_info
    assert exc_info_1 is not None
    assert isinstance(exc_info_1[1], Skipped)
    assert exc_info_0[1].args[0] == "No, I am not."


@pytest.mark.parametrize(
    ("marker_name", "force", "expectation"),
    [
        ("skip", False, pytest.raises(Skipped)),
        ("", False, does_not_raise()),
    ],
)
def test_pytask_execute_task_setup(marker_name, force, expectation):
    session = Session.from_config({"force": force})
    task = Task(base_name="task", path=Path(), function=noop)
    task.markers = [Mark(marker_name, (), {})]
    session.dag.add_node(task.signature, task)

    with expectation:
        pytask_execute_task_setup(session=session, task=task)


def test_skip_has_precedence_over_ancestor_failed(runner, tmp_path):
    source = """
    from pathlib import Path

    def task_example(produces=Path("file.txt")):
        raise Exception

    def task_example_2(path=Path("file.txt")): ...
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.FAILED
    assert "1  Failed" in result.output
    assert "1  Skipped" in result.output


def test_skipif_has_precedence_over_ancestor_failed(runner, tmp_path):
    source = """
    from pathlib import Path
    import pytask

    def task_example(produces=Path("file.txt")):
        raise Exception

    @pytask.mark.skipif(True, reason="God knows.")
    def task_example_2(path=Path("file.txt")): ...
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.FAILED
    assert "1  Failed" in result.output
    assert "1  Skipped" in result.output


@pytest.mark.parametrize(
    ("decorator", "dry_run", "expected"),
    [
        ("@pytask.mark.skip", False, TaskOutcome.SKIP),
        ("@pytask.mark.skip", True, TaskOutcome.SKIP),
        ("", True, TaskOutcome.WOULD_BE_EXECUTED),
        ("", False, TaskOutcome.SKIP_PREVIOUS_FAILED),
    ],
)
def test_cascade_across_join(tmp_path, decorator, dry_run, expected):
    source = f"""
    from pathlib import Path
    import pytask

    {decorator}
    def task_left(produces=Path("left")):
        raise ValueError

    def task_right(produces=Path("right")):
        raise ValueError

    def task_join(a=Path("left"), b=Path("right"), produces=Path("joined")):
        raise AssertionError

    def task_end(path=Path("joined")):
        raise AssertionError
    """
    tmp_path.joinpath("task_join.py").write_text(textwrap.dedent(source))
    session = build(paths=tmp_path, dry_run=dry_run)
    outcomes = {
        r.task.name.split("::")[-1]: r.outcome for r in session.execution_reports
    }
    for report in session.execution_reports:
        if report.task.name.endswith(("task_join", "task_end")):
            assert not report.task.markers
    assert outcomes["task_join"] == outcomes["task_end"] == expected


def test_failure_takes_precedence_over_persistence(tmp_path):
    source = """
    from pathlib import Path
    import pytask

    def task_start(produces=Path("a")):
        raise ValueError

    @pytask.mark.persist
    def task_middle(path=Path("a"), produces=Path("b")):
        raise AssertionError

    def task_end(path=Path("b")):
        raise AssertionError
    """
    tmp_path.joinpath("task_chain.py").write_text(textwrap.dedent(source))
    for name in ("a", "b"):
        tmp_path.joinpath(name).touch()
    session = build(paths=tmp_path)
    assert [r.outcome for r in session.execution_reports] == [
        TaskOutcome.FAIL,
        TaskOutcome.SKIP_PREVIOUS_FAILED,
        TaskOutcome.SKIP_PREVIOUS_FAILED,
    ]


def test_generated_skip_cascades_after_rebuild(tmp_path):
    source = """
    from pathlib import Path
    import pytask

    @pytask.task(is_generator=True)
    def task_generate():
        @pytask.task
        @pytask.mark.skip
        def task_first(produces=Path("a")): ...

        @pytask.task
        def task_next(path=Path("a")):
            raise AssertionError
    """
    tmp_path.joinpath("task_generate.py").write_text(textwrap.dedent(source))
    session = build(paths=tmp_path)
    assert [r.outcome for r in session.execution_reports] == [
        TaskOutcome.SUCCESS,
        TaskOutcome.SKIP,
        TaskOutcome.SKIP,
    ]


@pytest.mark.parametrize("cause", [None, RuntimeError("plugin error")])
def test_plugin_skip_report_without_original_failure(cause):
    session = Session.from_config({})
    producer = Task(base_name="task_producer", path=Path(), function=noop)
    consumer = Task(base_name="task_consumer", path=Path(), function=noop)
    for task in (producer, consumer):
        session.dag.add_node(task.signature, task)
    session.dag.add_edge(producer.signature, consumer.signature)
    session._task_reports[producer.signature] = ExecutionReport(
        task=producer,
        outcome=TaskOutcome.SKIP_PREVIOUS_FAILED,
        exc_info=None if cause is None else (type(cause), cause, None),
    )

    with pytest.raises(SkippedAncestorFailed, match="task_producer"):
        pytask_execute_task_setup(session=session, task=consumer)
