from __future__ import annotations

import pytest

from pytask import ExitCode
from pytask import TaskOutcome
from pytask import build
from pytask import cli
from tests.conftest import restore_sys_path_and_module_after_test_execution


@pytest.mark.parametrize("experimental", [False, True])
@pytest.mark.parametrize("expression", ["missing", "task_reader"])
def test_unmatched_after_warns(tmp_path, runner, capsys, experimental, expression):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytask.ini_options.experimental]\n"
        f"execution-engine = {str(experimental).lower()}\n"
    )
    (tmp_path / "task_example.py").write_text(
        "from pathlib import Path\n"
        "from typing import Annotated\n"
        "from pytask import Product, task\n"
        f"@task(after={expression!r})\n"
        "def task_reader(out: Annotated[Path, Product] = Path('result.txt')):\n"
        "    out.write_text('done')\n"
    )
    with restore_sys_path_and_module_after_test_execution():
        session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    (warning,) = session.warnings
    assert "PytaskWarning" in warning.message
    assert f"after={expression!r}" in warning.message
    assert warning.id_ is not None
    assert warning.id_.endswith("task_example.py::task_reader")
    with restore_sys_path_and_module_after_test_execution():
        rerun = build(paths=tmp_path)
    assert rerun.execution_reports[0].outcome == TaskOutcome.SKIP_UNCHANGED
    assert len(rerun.warnings) == 1
    capsys.readouterr()
    result = runner.invoke(cli, [str(tmp_path)])
    assert result.exit_code == ExitCode.OK
    output = result.output + capsys.readouterr().out
    assert "PytaskWarning" in output
    assert f"after={expression!r}" in output


@pytest.mark.parametrize("experimental", [False, True])
def test_matched_task_without_products_does_not_warn(tmp_path, experimental):
    (tmp_path / "task_example.py").write_text(
        "from pytask import task\n"
        "def task_first(): pass\n"
        "@task(after='task_first')\n"
        "def task_second(): pass\n"
    )
    session = build(paths=tmp_path, experimental={"execution-engine": experimental})
    assert session.exit_code == ExitCode.OK
    assert not session.warnings


@pytest.mark.parametrize("experimental", [False, True])
def test_after_matches_generated_task_at_setup(tmp_path, experimental):
    (tmp_path / "task_example.py").write_text(
        "from pytask import mark, task\n"
        "@mark.try_first\n"
        "@task(is_generator=True)\n"
        "def task_generate():\n"
        "    @task\n"
        "    def task_generated(): pass\n"
        "@mark.try_last\n"
        "@task(after='task_generated')\n"
        "def task_reader(): pass\n"
    )
    session = build(paths=tmp_path, experimental={"execution-engine": experimental})
    assert session.exit_code == ExitCode.OK
    assert not session.warnings


@pytest.mark.parametrize("experimental", [False, True])
@pytest.mark.parametrize("action", ["ignore", "error", "disable"])
def test_unmatched_after_warning_filters(tmp_path, experimental, action):
    (tmp_path / "task_example.py").write_text(
        "from pytask import mark, task\n"
        "@task(after='missing')\n"
        "def task_reader(): pass\n"
    )
    options = (
        {"disable_warnings": True}
        if action == "disable"
        else {"filterwarnings": [f"{action}::pytask.PytaskWarning"]}
    )
    session = build(
        paths=tmp_path, experimental={"execution-engine": experimental}, **options
    )
    assert session.exit_code == (ExitCode.FAILED if action == "error" else ExitCode.OK)
    assert not session.warnings


@pytest.mark.parametrize("experimental", [False, True])
def test_unmatched_after_task_filter(tmp_path, experimental):
    (tmp_path / "task_example.py").write_text(
        "from pytask import mark, task\n"
        "@mark.filterwarnings('ignore::pytask.PytaskWarning')\n"
        "@task(after='missing')\n"
        "def task_reader(): pass\n"
    )
    session = build(paths=tmp_path, experimental={"execution-engine": experimental})
    assert session.exit_code == ExitCode.OK
    assert not session.warnings
