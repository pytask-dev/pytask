from __future__ import annotations

from textwrap import dedent

import pytest

from _pytask.executors import ExecutorRegistry
from pytask import ExitCode
from pytask import TaskOutcome
from pytask import build
from pytask import cli

OPT_IN = {"execution-engine": True}


@pytest.mark.parametrize("enabled", [True, False])
def test_only_one_loop_runs(tmp_path, runner, enabled):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytask.ini_options.experimental]\n"
        f"execution-engine = {str(enabled).lower()}"
    )
    (tmp_path / "task_example.py").write_text(
        "def task_once():\n    print('called once')"
    )
    hooks = tmp_path / "hooks.py"
    hooks.write_text(
        dedent("""
        from pytask import hookimpl

        @hookimpl(wrapper=True)
        def pytask_execute_build():
            print("legacy build")
            return (yield)

        @hookimpl(wrapper=True)
        def pytask_execute_task():
            print("legacy call")
            return (yield)

        @hookimpl(wrapper=True)
        def pytask_execute_task_protocol():
            print("legacy protocol")
            return (yield)
    """)
    )
    result = runner.invoke(cli, [str(tmp_path), "-s", "--hook-module", str(hooks)])
    assert result.exit_code == ExitCode.OK, result.output
    assert result.output.count("called once") == 1
    assert result.output.count("legacy build") == int(not enabled)
    assert result.output.count("legacy call") == int(not enabled)
    assert result.output.count("legacy protocol") == int(not enabled)


def test_external_backend_and_out_of_order_completion(tmp_path, runner):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytask.ini_options]\nexecutor = "external"\n'
        "[tool.pytask.ini_options.experimental]\nexecution-engine = true"
    )
    (tmp_path / "task_example.py").write_text(
        dedent("""
        import pytask
        @pytask.mark.try_first
        def task_a(): pass
        def task_b(): pass
    """)
    )
    hooks = tmp_path / "external.py"
    hooks.write_text(
        dedent("""
        from concurrent.futures import Future
        from pytask import EXECUTOR_REGISTRY, Capacity, Resources, TaskResult, hookimpl

        @hookimpl
        def pytask_post_parse(config):
            config.stash[EXECUTOR_REGISTRY].register("external", Backend)

        class Backend:
            def __init__(self, session, *, notify_capacity_changed):
                self.first = None

            def capacity(self):
                return Capacity(Resources(2), Resources(2))

            def submit(self, task):
                future = Future()
                if self.first is None:
                    self.first = future
                else:
                    future.set_result(TaskResult(carry_over_products=None,
                        exc_info=None, stdout="", stderr="", warning_reports=[]))
                    self.first.set_exception(ValueError("first task failed"))
                return future

            def shutdown(self, _pending):
                print("executor closed")

        @hookimpl(tryfirst=True)
        def pytask_execute_task_log_end(report):
            print("finished", report.task.base_name)
    """)
    )
    result = runner.invoke(cli, [str(tmp_path), "-s", "--hook-module", str(hooks)])
    assert result.exit_code == ExitCode.FAILED, result.output
    assert "first task failed" in result.output
    assert result.output.index("finished task_b") < result.output.index(
        "finished task_a"
    )
    assert result.output.count("executor closed") == 1


@pytest.mark.parametrize("mode", ["dry_run", "explain"])
def test_simulation_never_instantiates_executor(tmp_path, monkeypatch, mode):
    def forbidden(_session):
        pytest.fail("Executor should not be constructed.")

    monkeypatch.setattr(ExecutorRegistry, "resolve", lambda *_: forbidden)
    (tmp_path / "task_example.py").write_text(
        'from pathlib import Path\ndef task_fit(produces=Path("out/result.txt")): ...'
    )
    session = build(paths=tmp_path, experimental=OPT_IN, **{mode: True})
    assert session.exit_code == ExitCode.OK
    assert session.execution_reports[0].outcome == TaskOutcome.WOULD_BE_EXECUTED
    assert not (tmp_path / "out").exists()


def test_unregistered_backend_fails_configuration(tmp_path):
    session = build(paths=tmp_path, experimental=OPT_IN, executor="missing")
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED


def test_sequential_post_mortem_receives_worker_exception(tmp_path, monkeypatch):
    (tmp_path / "task_fail.py").write_text(
        "async def task_fail():\n    print('before')\n    raise ValueError('oops')"
    )
    seen = []
    monkeypatch.setattr("_pytask.debugging.post_mortem", seen.append)
    session = build(paths=tmp_path, experimental=OPT_IN, pdb=True)
    assert session.exit_code == ExitCode.FAILED
    (report,) = session.execution_reports
    assert report.exc_info is not None
    assert isinstance(report.exc_info[1], ValueError)
    assert seen[0] is report.exc_info[1] or seen[0] is report.exc_info[1].__traceback__
    assert ("call", "stdout", "before\n") in report.task.report_sections
