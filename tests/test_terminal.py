from __future__ import annotations

import os
import sys
from collections import Counter
from pathlib import Path

import pexpect
import pluggy
import pytest
from rich.spinner import Spinner

from _pytask import hookspecs
from _pytask import logging
from _pytask import terminal
from _pytask.console import console
from _pytask.live import LiveExecution
from _pytask.live import LiveManager
from _pytask.logging_utils import TaskExecutionStatus
from pytask import ExecutionReport
from pytask import Session
from pytask import Task
from pytask import TaskOutcome
from pytask import cli
from pytask import hookimpl


def test_compact_in_jupyter(monkeypatch):
    monkeypatch.setattr(console, "is_interactive", False)
    monkeypatch.setattr(console, "is_jupyter", True)
    session = Session(config={"command": "build", "verbose": 1})
    assert terminal.compact(session)


@pytest.mark.parametrize(
    ("total", "collecting", "errors", "label"),
    [
        (0, True, 0, "collecting"),
        (1, True, 0, "1 task"),
        (12, True, 1, "12 tasks · 1 error"),
        (0, True, 2, "collecting · 2 errors"),
        (0, False, 0, "0 tasks"),
        (1, False, 0, "1 task"),
    ],
)
def test_collection_header(monkeypatch, total, collecting, errors, label):
    monkeypatch.setattr(console, "width", 100)
    session = Session(config={"root": Path("project")})
    spinner = Spinner("dots")
    with console.capture() as capture:
        console.print(
            terminal.header(
                session, total, spinner=spinner if collecting else None, errors=errors
            )
        )
    row = capture.get().strip()
    assert row.startswith("pytask ")
    assert " · project" in row
    assert row.endswith(label)
    assert any(frame in row for frame in spinner.frames) is collecting
    if collecting:
        assert len(row) == 100
    else:
        assert row.endswith(f"project · {label}")


@pytest.mark.parametrize("fail", [False, True])
def test_compact_build(tmp_path, runner, monkeypatch, fail):
    monkeypatch.setattr(console, "is_interactive", True)
    source = "def task_build(): pass"
    if fail:
        source = "def task_build(): raise ValueError('bad input')"
    (tmp_path / "task_model.py").write_text(source)
    result = runner.invoke(cli, [str(tmp_path)])
    assert "1 task" in result.output, result.output
    assert "task_model.py" in result.output
    assert "Summary" not in result.output
    if fail:
        assert result.exit_code == 1
        assert "1 failed" in result.output
        assert "bad input" in result.output
        assert "1/1" not in result.output
        assert "task_build  ValueError" not in result.output
    else:
        assert result.exit_code == 0
        assert "1 succeeded" in result.output
        rerun = runner.invoke(cli, [str(tmp_path)])
        assert "1 unchanged" in rerun.output, rerun.output
        assert "task_model.py" not in rerun.output
        assert "task_build" not in rerun.output


@pytest.mark.parametrize("flag", ["--dry-run", "--explain"])
def test_preview_keeps_unchanged_only_in_explain(tmp_path, runner, monkeypatch, flag):
    monkeypatch.setattr(console, "is_interactive", True)
    (tmp_path / "task_old.py").write_text("def task_cached(): pass")
    assert runner.invoke(cli, [str(tmp_path)]).exit_code == 0
    (tmp_path / "task_new.py").write_text("def task_new(): pass")
    result = runner.invoke(cli, [flag, str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "\u203a task_new" in result.output
    assert "Dry run" not in result.output
    assert "0.00s" not in result.output
    assert result.output.strip().endswith("1 would run · 1 unchanged")
    if flag == "--explain":
        assert (
            "task_old.py\n\u2013 task_cached\n  No changes detected." in result.output
        )
    else:
        assert "task_old.py" not in result.output
        assert "task_cached" not in result.output


@pytest.mark.parametrize("width", [40, 80, 120])
def test_parallel_progress(width, monkeypatch):
    monkeypatch.setattr(console, "width", width)
    counts = Counter({TaskOutcome.SUCCESS: 4, TaskOutcome.SKIP_UNCHANGED: 1})
    monkeypatch.setattr(terminal, "perf_counter", lambda: 5.7)
    with console.capture() as capture:
        console.print(terminal.progress(counts, 8, 2, 0, 2.0))
    output = capture.get()
    assert "5/8  3.70s" in output
    assert "2 running" in output
    assert len(output.splitlines()) == 1
    if width >= 80:
        assert "1 waiting" in output
        assert "1 unchanged" in output


def test_header_delay(monkeypatch):
    header = terminal.CollectionHeader(
        Session(config={"root": Path("project")}), 0, 0, Spinner("dots"), 0
    )
    monkeypatch.setattr(terminal, "perf_counter", lambda: 0.299)
    with console.capture() as capture:
        console.print(header)
    assert capture.get().strip().endswith("project")
    monkeypatch.setattr(terminal, "perf_counter", lambda: 0.3)
    with console.capture() as capture:
        console.print(header)
    assert capture.get().strip().endswith("collecting")


def test_fast_parallel_tasks_keep_start_order(tmp_path):
    live = LiveExecution(
        live_manager=LiveManager(),
        n_entries_in_table=5,
        verbose=1,
        editor_url_scheme="no_link",
        render_immediately=False,
        compact=True,
        n_tasks=2,
    )
    for name in ("task_z", "task_a"):
        task = Task(
            base_name=name, path=tmp_path / "task_module.py", function=lambda: None
        )
        task.name = f"task_module.py::{name}"
        live.add_task(task, TaskExecutionStatus.RUNNING)
    live.update_report(ExecutionReport.from_task(task))
    with console.capture() as capture:
        console.print(
            live._generate_table(reduce_table=True, sort_table=False, add_caption=True)
        )
    output = capture.get()
    assert output.index("task_z") < output.index("task_a")
    assert "running" not in output


def test_concurrent_rows(tmp_path):
    live = LiveExecution(
        live_manager=LiveManager(),
        n_entries_in_table=1,
        verbose=1,
        editor_url_scheme="no_link",
        render_immediately=False,
        compact=True,
        n_tasks=3,
        started=0,
    )
    for model, status in [
        ("ols", TaskExecutionStatus.RUNNING),
        ("iv", TaskExecutionStatus.PENDING),
    ]:
        task = Task(
            base_name=f"task_fit[{model}]",
            path=tmp_path / "task_model.py",
            function=lambda: None,
        )
        task.name = f"task_model.py::task_fit[{model}]"
        live.add_task(task, status)
    with console.capture() as capture:
        console.print(
            live._generate_table(reduce_table=True, sort_table=False, add_caption=True)
        )
    output = capture.get()
    assert output.count("task_model.py") == 1
    assert "task_fit[ols]" in output
    assert "task_fit[iv]" in output
    assert "1 running" in output
    assert "1 pending" in output
    assert "1 waiting" in output


@pytest.mark.skipif(sys.platform == "win32", reason="Requires a pseudo-terminal.")
@pytest.mark.parametrize("method", ["fd", "sys"])
def test_refresh_during_capture(tmp_path, method):
    (tmp_path / "task_slow.py").write_text(
        """import time

def task_slow():
    print("captured message")
    time.sleep(1)
    raise ValueError("boom")
"""
    )
    env = dict(os.environ, TERM="xterm-256color", NO_COLOR="1")
    env.pop("CI", None)
    env.pop("TTY_INTERACTIVE", None)
    with pexpect.spawn(
        "pytask",
        ["--capture", method],
        cwd=str(tmp_path),
        env=env,
        encoding="utf-8",
        dimensions=(40, 80),
    ) as child:
        child.expect(pexpect.EOF)
        output = child.before
    frames, captured = output.split("Captured stdout during call")
    assert frames.count("1 running") >= 3
    assert "captured message" in captured
    assert "1 running" not in captured
    assert "1 failed" in captured


@pytest.mark.parametrize("show_traceback", [True, False])
def test_failure_index(tmp_path, runner, monkeypatch, show_traceback):
    monkeypatch.setattr(console, "is_interactive", True)
    (tmp_path / "task_a.py").write_text(
        "def task_fit(): raise ValueError('bad input')\n"
        "def task_check(): raise TypeError('bad type')\n"
    )
    (tmp_path / "task_b.py").write_text("def task_fit(): raise KeyError('missing')")
    args = [str(tmp_path)]
    if not show_traceback:
        args.append("--show-no-traceback")
    result = runner.invoke(cli, args)
    assert result.exit_code == 1, result.output
    assert "3 failed" in result.output
    assert "Task failures ─" in result.output
    if show_traceback:
        assert result.output.count("·" * console.width + "\n\n") == 2
    else:
        assert "·" * console.width + "\n\n" not in result.output
    lines = [
        " ".join(line.split()) for line in result.output.splitlines() if line.strip()
    ]
    index = lines[-4:-1]
    assert set(index) == {
        "✗ task_a.py::task_fit ValueError",
        "✗ task_b.py::task_fit KeyError",
        "✗ task_check TypeError",
    }
    headings = [line for line in lines[:-4] if line.startswith("✗ ") and "::" in line]
    if show_traceback:
        assert len(headings) == len(index)
        for heading, row in zip(headings, index, strict=True):
            assert heading.startswith("✗ task_")
            assert heading.endswith(row.split()[1])
    else:
        assert "Traceback" not in result.output
        assert not headings


@pytest.mark.parametrize("compact", [True, False])
def test_plugin_header(compact, monkeypatch):
    class Workers:
        @hookimpl
        def pytask_log_session_header(self):
            return "4 workers"

    class Backend:
        @hookimpl
        def pytask_log_session_header(self):
            return "[remote]"

    class Legacy:
        @hookimpl
        def pytask_log_session_header(self):
            console.print("legacy output")

    monkeypatch.setattr(ExecutionReport, "compact", False)
    pm = pluggy.PluginManager("pytask")
    pm.add_hookspecs(hookspecs)
    for plugin in (logging, Workers(), Backend(), Legacy()):
        pm.register(plugin)
    session = Session(
        config={
            "root": Path("project"),
            "pm": pm,
            "config": None,
            "command": "build",
            "verbose": 1,
        }
    )
    monkeypatch.setattr(console, "is_interactive", compact)
    monkeypatch.setattr(console, "width", 100)
    with console.capture() as capture:
        pm.hook.pytask_log_session_header(session=session)
        if compact:
            console.print(terminal.header(session, 2))
    output = capture.get()
    for part in ("4 workers", "[remote]", "legacy output"):
        assert output.count(part) == 1
    if compact:
        assert "project · [remote] · 4 workers" in output
        assert output.strip().endswith("2 tasks")
    else:
        assert "Start pytask session" in output


@pytest.mark.parametrize("command", ["clean", "collect", "profile", "lock"])
def test_command_header(monkeypatch, command):
    monkeypatch.setattr(console, "is_interactive", True)
    session = Session(
        config={"root": Path("project"), "command": command, "verbose": 1}
    )
    with console.capture() as capture:
        console.print(terminal.header(session, 3))
    output = capture.get()
    assert f"project · {command}" not in output
    assert "3 tasks" in output


def test_compact_collect_nodes(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(console, "is_interactive", True)
    (tmp_path / "task_example.py").write_text(
        "from pathlib import Path\n"
        "def task_copy(dep=Path('in.txt'), produces=Path('out.txt')): ..."
    )
    result = runner.invoke(cli, ["collect", "--nodes", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "task_copy" in result.output
    assert "in  in.txt" in result.output
    assert "out out.txt" in result.output
    assert "task shown" not in result.output
    assert "<Function" not in result.output


def test_header_prioritizes_count(monkeypatch):
    session = Session(config={"root": Path("project")}, header_extras=["remote" * 30])
    monkeypatch.setattr(console, "width", 60)
    with console.capture() as capture:
        console.print(terminal.header(session, 12))
    assert len(capture.get().splitlines()) == 1
    assert capture.get().strip().endswith("12 tasks")
