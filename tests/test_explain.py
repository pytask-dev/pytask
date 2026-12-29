from __future__ import annotations

import textwrap

from _pytask.console import console
from pytask import ExitCode
from pytask import build
from pytask import cli


def test_explain_source_file_changed(runner, tmp_path):
    """Test --explain shows source file changed."""
    source = """
    from pathlib import Path

    def task_example(produces=Path("out.txt")):
        produces.touch()
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output

    # Modify source file
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source + "\n"))

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "Explanation" in result.output
    assert "Changed" in result.output or "changed" in result.output
    assert "task_example" in result.output


def test_explain_dependency_file_changed(runner, tmp_path):
    """Test --explain detects changed dependency file."""
    source_first = """
    from pathlib import Path

    def task_first(produces=Path("out.txt")):
        produces.write_text("hello")
    """
    tmp_path.joinpath("task_first.py").write_text(textwrap.dedent(source_first))

    source_second = """
    from pathlib import Path

    def task_second(path=Path("out.txt"), produces=Path("out2.txt")):
        content = path.read_text()
        produces.write_text(content + " world")
    """
    tmp_path.joinpath("task_second.py").write_text(textwrap.dedent(source_second))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "2  Succeeded" in result.output

    # Manually modify the intermediate file
    tmp_path.joinpath("out.txt").write_text("modified")

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "out.txt" in result.output
    assert "changed" in result.output.lower()


def test_explain_dependency_missing(runner, tmp_path):
    """Test --explain detects missing dependency."""
    source_first = """
    from pathlib import Path

    def task_first(produces=Path("out.txt")):
        produces.write_text("hello")
    """
    tmp_path.joinpath("task_first.py").write_text(textwrap.dedent(source_first))

    source_second = """
    from pathlib import Path

    def task_second(path=Path("out.txt"), produces=Path("out2.txt")):
        produces.write_text(path.read_text())
    """
    tmp_path.joinpath("task_second.py").write_text(textwrap.dedent(source_second))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    # Delete dependency
    tmp_path.joinpath("out.txt").unlink()

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "out.txt" in result.output
    assert "missing" in result.output.lower() or "not found" in result.output.lower()


def test_explain_product_missing(runner, tmp_path):
    """Test --explain detects missing product."""
    source = """
    from pathlib import Path

    def task_example(produces=Path("out.txt")):
        produces.write_text("hello")
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("out.txt").exists()

    # Delete product
    tmp_path.joinpath("out.txt").unlink()

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "out.txt" in result.output
    assert "missing" in result.output.lower() or "not found" in result.output.lower()


def test_explain_multiple_changes(runner, tmp_path):
    """Test --explain shows multiple reasons when multiple things changed."""
    source = """
    from pathlib import Path

    def task_example(path=Path("input.txt"), produces=Path("out.txt")):
        produces.write_text(path.read_text())
    """
    tmp_path.joinpath("input.txt").write_text("original")
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    # Change both source and dependency
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source + "\n"))
    tmp_path.joinpath("input.txt").write_text("modified")

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    # Should mention both changes
    assert "task_example.py" in result.output or "source" in result.output.lower()
    assert "input.txt" in result.output


def test_explain_with_persist_marker(runner, tmp_path):
    """Test --explain respects @pytask.mark.persist."""
    source = """
    import pytask
    from pathlib import Path

    @pytask.mark.persist
    def task_example(path=Path("input.txt"), produces=Path("out.txt")):
        produces.write_text(path.read_text())
    """
    tmp_path.joinpath("input.txt").write_text("original")
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    # Change dependency
    tmp_path.joinpath("input.txt").write_text("modified")

    # Test with default verbosity (should show summary)
    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "persisted tasks" in result.output.lower()
    assert "use -vv to show details" in result.output.lower()

    # Change dependency again for verbose test
    tmp_path.joinpath("input.txt").write_text("modified again")

    # Test with verbose 2 (should show details)
    result = runner.invoke(cli, ["--explain", "--verbose", "2", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "Persisted tasks" in result.output
    assert "Persisted (products exist, changes ignored)" in result.output


def test_explain_cascade_execution(runner, tmp_path):
    """Test --explain shows cascading task executions."""
    source_a = """
    from pathlib import Path

    def task_a(produces=Path("a.txt")):
        produces.write_text("a")
    """
    tmp_path.joinpath("task_a.py").write_text(textwrap.dedent(source_a))

    source_b = """
    from pathlib import Path

    def task_b(path=Path("a.txt"), produces=Path("b.txt")):
        produces.write_text(path.read_text() + "b")
    """
    tmp_path.joinpath("task_b.py").write_text(textwrap.dedent(source_b))

    source_c = """
    from pathlib import Path

    def task_c(path=Path("b.txt"), produces=Path("c.txt")):
        produces.write_text(path.read_text() + "c")
    """
    tmp_path.joinpath("task_c.py").write_text(textwrap.dedent(source_c))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "3  Succeeded" in result.output

    # Change first task
    tmp_path.joinpath("task_a.py").write_text(textwrap.dedent(source_a + "\n"))

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    # All three tasks should be shown
    assert "task_a" in result.output
    assert "task_b" in result.output
    assert "task_c" in result.output
    # Check cascade explanations
    assert "↳ task_b.py::task_b" in result.output
    assert "task_a" in result.output
    assert "Changed" in result.output


def test_explain_first_run_no_lockfile(runner, tmp_path):
    """Test --explain on first run (no lockfile)."""
    source = """
    from pathlib import Path

    def task_example(produces=Path("out.txt")):
        produces.touch()
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "task_example" in result.output
    assert "Not recorded in pytask.lock" in result.output


def test_explain_with_force_flag(runner, tmp_path):
    """Test --explain with --force flag."""
    source = """
    from pathlib import Path

    def task_example(produces=Path("out.txt")):
        produces.touch()
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    result = runner.invoke(cli, ["--force", "--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "force" in result.output.lower() or "task_example" in result.output


def test_explain_no_changes(runner, tmp_path):
    """Test --explain when nothing changed."""
    source = """
    from pathlib import Path

    def task_example(produces=Path("out.txt")):
        produces.touch()
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    # Should indicate nothing needs to be executed
    assert (
        "no changes" in result.output.lower()
        or "unchanged" in result.output.lower()
        or "0 " in result.output
    )
    assert "Tasks with no changes · 1  (use -vv to show details)" in result.output


def test_explain_with_dry_run(runner, tmp_path):
    """Test --explain works with --dry-run."""
    source = """
    from pathlib import Path

    def task_example(produces=Path("out.txt")):
        produces.touch()
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    # Modify source
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source + "\n"))

    result = runner.invoke(cli, ["--dry-run", "--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "task_example" in result.output
    # Should show explanation and not execute
    assert (
        not tmp_path.joinpath("out.txt").read_text()
        or tmp_path.joinpath("out.txt").stat().st_size == 0
    )


def test_explain_skipped_tasks(runner, tmp_path):
    """Test --explain handles skipped tasks."""
    source = """
    import pytask
    from pathlib import Path

    @pytask.mark.skip
    def task_skip(produces=Path("skip.txt")):
        produces.touch()

    def task_example(produces=Path("out.txt")):
        produces.touch()
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "skip" in result.output.lower()


def test_explain_task_source_and_dependency_changed(runner, tmp_path):
    """Test --explain when both task source and dependency change."""
    source = """
    from pathlib import Path

    def task_example(path=Path("data.txt"), produces=Path("out.txt")):
        content = path.read_text()
        produces.write_text(content)
    """
    tmp_path.joinpath("data.txt").write_text("original")
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    # Change both source and data
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source + "\n"))
    tmp_path.joinpath("data.txt").write_text("modified")

    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "Explanation" in result.output
    assert "task_example" in result.output
    # Should show changes
    assert "changed" in result.output.lower() or "Changed" in result.output


def test_explain_verbose_output(runner, tmp_path):
    """Test --explain with -v shows more details."""
    source = """
    from pathlib import Path

    def task_example(produces=Path("out.txt")):
        produces.touch()
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    # Modify source
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source + "\n"))

    result = runner.invoke(cli, ["--explain", "-v", "1", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    # Verbose mode should show more details
    assert "task_example" in result.output


def test_compact_plan(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(console, "is_interactive", True)
    (tmp_path / "task_plan.py").write_text(
        "from pathlib import Path\n"
        "def task_build(produces=Path('out.txt')): pass\n"
        "def task_use(dep=Path('out.txt')): pass\n"
    )
    result = runner.invoke(cli, ["--explain", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert result.output.count("task_plan.py") == 1
    assert "\u203a task_build" in result.output
    assert "out.txt is missing." in result.output
    assert "\u203a task_use\n  task_build would run." in result.output
    assert "::" not in result.output


def test_compact_plan_disambiguates_producers(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(console, "is_interactive", True)
    for side in ("left", "right"):
        (tmp_path / f"task_{side}.py").write_text(
            "from pathlib import Path\n"
            f"def task_create(produces=Path('{side}.csv')): pass"
        )
    (tmp_path / "task_join.py").write_text(
        "from pathlib import Path\n"
        "def task_merge(paths=[Path('left.csv'), Path('right.csv')]): pass"
    )
    result = runner.invoke(cli, ["--explain", str(tmp_path)])
    assert result.exit_code == ExitCode.OK, result.output
    assert "task_left.py::task_create would run." in result.output
    assert "task_right.py::task_create would run." in result.output


def test_explain_collects_all_producers_once(tmp_path):
    source = """
    from pathlib import Path

    def task_left(produces=[Path("a"), Path("b")]): ...
    def task_right(produces=Path("c")): ...
    def task_join(inputs=[Path("a"), Path("b"), Path("c")]): ...
    """
    tmp_path.joinpath("task_flow.py").write_text(textwrap.dedent(source))
    session = build(paths=tmp_path, explain=True)
    assert session.exit_code == ExitCode.OK
    tasks = {task.base_name: task for task in session.tasks}
    reasons = tasks["task_join"].attributes["explanation"].reasons
    assert len(reasons) == 2
    assert {reason.producer for reason in reasons} == {
        tasks["task_left"].signature,
        tasks["task_right"].signature,
    }


def test_explain_traces_both_branches_to_shared_cause(runner, tmp_path):
    source = """
    from pathlib import Path

    def task_start(produces=Path("a")): ...
    def task_left(path=Path("a"), produces=Path("b")): ...
    def task_right(path=Path("a"), produces=Path("c")): ...
    def task_join(left=Path("b"), right=Path("c")): ...
    """
    tmp_path.joinpath("task_flow.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    details = result.output.split("Tasks that would be executed")[-1]
    assert details.index("task_join") < details.index("task_left")
    assert details.index("task_left") < details.index("task_start")
    assert details.index("task_right") < details.index("shown above")
    assert details.count("shown above") == 1
    assert not tmp_path.joinpath("a").exists()


def test_explain_orders_outputs_and_expands_shared_producer_once(runner, tmp_path):
    source = """
    from pathlib import Path

    def task_prepare(produces=Path("data")): ...
    def task_z(path=Path("data")): ...
    def task_a(path=Path("data")): ...
    """
    tmp_path.joinpath("task_flow.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    details = result.output.split("Tasks that would be executed")[-1]
    assert (
        details.index("task_a")
        < details.index("task_prepare")
        < details.index("task_z")
    )
    assert details.index("task_z") < details.index("shown above")
    assert details.count("Missing") == 1


def test_explain_compact_and_full_chain(runner, tmp_path):
    source = 'from pathlib import Path\ndef task_0(produces=Path("0")): ...\n'
    for i in range(1, 11):
        source += f'def task_{i}(path=Path("{i - 1}"), produces=Path("{i}")): ...\n'
    tmp_path.joinpath("task_chain.py").write_text(source)

    def explain(*args):
        result = runner.invoke(cli, ["--explain", *args, tmp_path.as_posix()])
        assert result.exit_code == ExitCode.OK
        return result.output.split("Tasks that would be executed")[-1].split("Summary")[
            0
        ]

    compact = explain()
    assert "task_10" in compact
    assert "↳ task_chain.py::task_9" in compact
    assert "⋮ 8 intermediate tasks" in compact
    assert "task_8" not in compact
    assert "↳ task_chain.py::task_0" in compact
    full = explain("-vv")
    assert full == explain("--verbose", "2")
    assert "intermediate" not in full
    assert "↳ [10] task_chain.py::task_0" in full
    assert full.count("↳") == 10


def test_explain_preserves_shared_branch_inside_chain(runner, tmp_path):
    source = """
    from pathlib import Path

    def task_a(produces=Path("a")): ...
    def task_b(produces=Path("b")): ...
    def task_join(a=Path("a"), b=Path("b"), produces=Path("j")): ...
    def task_shared(j=Path("j"), produces=Path("s")): ...
    def task_mid(s=Path("s"), produces=Path("m")): ...
    def task_left(m=Path("m"), produces=Path("l")): ...
    def task_out(l=Path("l")): ...
    def task_other(s=Path("s")): ...
    """
    tmp_path.joinpath("task_flow.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, ["--explain", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    details = result.output.split("Tasks that would be executed")[-1]
    assert "⋮ 1 intermediate task\n" in details
    assert "task_mid" not in details
    assert "task_shared (shown above)" in details
    assert "task_join" in details
    assert "task_a" in details
    assert "task_b" in details
