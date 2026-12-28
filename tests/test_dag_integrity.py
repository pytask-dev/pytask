from __future__ import annotations

import gc
import os
import subprocess
import sys
import weakref
from typing import TYPE_CHECKING

import pytest

from _pytask.console import console
from _pytask.dag_integrity import DAGIntegrity
from _pytask.dag_integrity import invalidate_task_states
from _pytask.lockfile import LockfileState
from pytask import DirectoryNode
from pytask import ExitCode
from pytask import PathNode
from pytask import TaskOutcome
from pytask import build

if TYPE_CHECKING:
    from pathlib import Path

    from _pytask.session import Session


@pytest.mark.parametrize("preserve_mtime", [False, True])
def test_changed_input_uses_normal_cache(tmp_path: Path, preserve_mtime: bool) -> None:
    (tmp_path / "input").write_text("old")
    (tmp_path / "task_modify.py").write_text(
        """
import os
from pathlib import Path
def task_copy(data=Path("input"), produces=Path("out")):
    produces.write_text(data.read_text())
    stat = data.stat()
    data.write_text("new")
    os.utime(data, ns=(stat.st_atime_ns, stat.st_mtime_ns + OFFSET))
""".replace("OFFSET", "0" if preserve_mtime else "2000000000")
    )
    session = build(paths=tmp_path)
    assert session._dag_integrity is None
    if preserve_mtime:
        assert session.exit_code == ExitCode.OK
        return
    assert session.exit_code == ExitCode.FAILED
    assert not session.dag_integrity_errors
    assert session.n_tasks_failed == 1
    report = session.execution_reports[0]
    assert report.outcome == TaskOutcome.FAIL
    assert report.exc_info is not None
    assert "dependency" in str(report.exc_info[1])
    session = build(paths=tmp_path)
    assert session.execution_reports[0].outcome == TaskOutcome.SUCCESS
    assert (tmp_path / "out").read_text() == "new"


def test_unchanged_consumer_is_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    references = []
    validate = DAGIntegrity.validate

    def track_checker(checker: DAGIntegrity, session: Session) -> None:
        references.append(weakref.ref(checker))
        validate(checker, session)

    monkeypatch.setattr(DAGIntegrity, "validate", track_checker)
    (tmp_path / "trigger").write_text("no")
    (tmp_path / "input").write_text("old")
    (tmp_path / "task_skip.py").write_text("""
from pathlib import Path
def task_copy(data=Path("input"),produces=Path("out")):
    produces.write_text(data.read_text())
def task_modify(data=Path("out"),trigger=Path("trigger")):
    if trigger.read_text()=="yes":
        Path(__file__).with_name("input").write_text("new")
""")
    assert build(paths=tmp_path).exit_code == ExitCode.OK
    (tmp_path / "trigger").write_text("yes")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.FAILED
    assert "dependency" in session.dag_integrity_errors[0]

    assert session.execution_reports[0].outcome == TaskOutcome.SKIP_UNCHANGED
    # Keep the session and its skip traceback alive while checking cleanup.
    gc.collect()
    assert len(references) == 2
    assert all(ref() is None for ref in references)


@pytest.mark.parametrize("compact", [False, True])
def test_product_removed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    compact: bool,
) -> None:
    monkeypatch.setattr(console, "is_interactive", compact)
    (tmp_path / "task_remove.py").write_text("""
from pathlib import Path
from pytask import task
@task
def task_write(produces=Path("out")):
    produces.touch()
@task(after=task_write)
def task_remove():
    Path(__file__).with_name("out").unlink()
""")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.FAILED
    assert "product" in session.dag_integrity_errors[0]
    assert all(r.outcome == TaskOutcome.SUCCESS for r in session.execution_reports)
    output = capsys.readouterr().out
    if compact:
        assert "Product disappeared during the build" in output
        assert "task_remove.py::task_write\n  out" in output
        assert (
            output.strip()
            .splitlines()[-1]
            .startswith("1 DAG integrity error · 2 succeeded")
        )
    else:
        assert "DAG Integrity Errors" in output
        assert "DAG integrity error" in output


def test_late_directory_writer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console, "is_interactive", True)
    (tmp_path / "task_late.py").write_text("""
from pathlib import Path
from pytask import DirectoryNode, mark, task
@mark.try_first
@task(is_generator=True)
def task_generate(files=DirectoryNode(pattern="*.csv")):
    @task
    def task_child():
        pass
def task_write(produces=Path("data.csv")):
    produces.touch()
""")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.FAILED
    message = session.dag_integrity_errors[0]
    for part in ["files", "*.csv", "data.csv", "task_write", "after="]:
        assert part in message
    output = capsys.readouterr().out
    assert "Directory dependency changed" in output
    assert "files · *.csv" in output
    assert "+ data.csv\n    Produced by task_late.py::task_write" in output
    assert "• If the new" in output
    assert "@task(after=task_write)" in output


def test_generated_writer_hint_works_on_clean_and_repeat_builds(tmp_path: Path) -> None:
    original = tmp_path / "original"
    original.mkdir()
    (original / "pyproject.toml").write_text("[tool.pytask.ini_options]")
    module = original / "task_hint.py"
    source = """
from pathlib import Path
from pytask import DirectoryNode, mark, task

@mark.try_first
def task_read(files=DirectoryNode(pattern="*.csv"), produces=Path("result.txt")):
    produces.write_text("".join(f.read_text() for f in files))

@task(is_generator=True)
def task_generate():
    @task
    def task_write(produces=Path("input.csv")):
        produces.write_text("new")
"""
    module.write_text(source)
    session = build(paths=original)
    assert session.exit_code == ExitCode.FAILED
    hint = "@task(after='task_hint.py::task_generate or task_hint.py::task_write')"
    assert hint in session.dag_integrity_errors[0]

    # Reapply the diagnostic in a fresh project with no imported tasks or saved states.
    project = tmp_path / "fixed"
    project.mkdir()
    (project / "pyproject.toml").write_text("[tool.pytask.ini_options]")
    (project / module.name).write_text(
        source.replace("def task_read", hint + "\ndef task_read")
    )
    for _ in range(2):
        result = subprocess.run(
            [sys.executable, "-m", "pytask", "build", str(project)],
            cwd=project,
            env=os.environ | {"PYTHONIOENCODING": "utf-8"},
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert (project / "result.txt").read_text() == "new"


def test_group_directory_changes_by_producer_and_input(tmp_path: Path) -> None:
    (tmp_path / "task_groups.py").write_text("""
from pathlib import Path
from pytask import DirectoryNode, mark

@mark.try_first
def task_read(csv=DirectoryNode(pattern="*.csv"), txt=DirectoryNode(pattern="*.txt")):
    pass

def task_batch(produces=[Path(f"{i:02}.csv") for i in range(12)] + [Path("a.txt")]):
    for path in produces:
        path.touch()

def task_other(produces=Path("other.csv")):
    produces.touch()
""")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.FAILED
    assert len(session.dag_integrity_errors) == 2
    batch = next(m for m in session.dag_integrity_errors if "00.csv" in m)
    assert "gained 12 files" in batch
    assert "09.csv" in batch
    assert "10.csv" not in batch
    assert "and 2 more" in batch
    assert "other.csv" in batch
    assert "@task(after=task_other)" in batch
    assert "a.txt" not in batch
    assert batch.count("@task(after=task_batch)") == 1
    assert "separate input and output directories" in batch
    assert any("a.txt" in m and "task_batch" in m for m in session.dag_integrity_errors)
    assert any(
        "other.csv" in m and "task_other" in m for m in session.dag_integrity_errors
    )


def test_group_directory_removals_without_duplicate_state_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console, "is_interactive", True)
    for name in ("a.csv", "b.csv"):
        (tmp_path / name).touch()
    (tmp_path / "task_replace.py").write_text("""
from pathlib import Path
from pytask import DirectoryNode, mark

@mark.try_first
def task_read(files=DirectoryNode(pattern="*.csv")):
    pass

def task_replace():
    root = Path(__file__).parent
    for name in ("a.csv", "b.csv"):
        (root / name).unlink()
    for name in ("c.csv", "d.csv"):
        (root / name).touch()
""")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.FAILED
    (message,) = session.dag_integrity_errors
    assert "lost 2 files" in message
    assert "gained 2 files" in message
    for path in ("a.csv", "b.csv", "c.csv", "d.csv"):
        assert path in message
    assert "declare them as products" in message
    assert "after=" not in message
    output = capsys.readouterr().out
    assert "\u2212 a.csv" in output
    assert "+ c.csv" in output
    assert (
        output.strip()
        .splitlines()[-1]
        .startswith("1 DAG integrity error · 2 succeeded")
    )


def test_directory_change_downstream(tmp_path: Path) -> None:
    (tmp_path / "task_dir.py").write_text("""
from pathlib import Path
from pytask import DirectoryNode, task
@task
def task_read(files=DirectoryNode(pattern="*.csv"),produces=Path("result")):
    produces.touch()
@task(after=task_read)
def task_write(produces=Path("data.csv")):
    produces.touch()
""")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.FAILED
    message = session.dag_integrity_errors[0]
    assert "gained" in message
    assert "separate input and output directories" in message
    assert "after=" not in message


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("pattern", ["*.txt", "**/*.txt"])
def test_directory_matches_own_product(
    tmp_path: Path, existing: bool, pattern: str
) -> None:
    output = tmp_path / "result.txt"
    if existing:
        output.write_text("original")
    (tmp_path / "task_merge.py").write_text(f"""
from pathlib import Path
from pytask import DirectoryNode
def task_merge(files=DirectoryNode(pattern={pattern!r}),produces=Path("result.txt")):
    produces.write_text("overwritten")
""")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.DAG_FAILED
    assert session.dag_report is not None
    message = str(session.dag_report.exc_info[1])
    for part in ("task_merge", "result.txt", pattern, "own directory dependency"):
        assert part in message
    assert not session.execution_reports
    assert output.read_text() == "original" if existing else not output.exists()


def test_directory_glob_is_rooted(tmp_path: Path) -> None:
    (tmp_path / "task_sub.py").write_text("""
from pathlib import Path
from pytask import DirectoryNode
def task_sub(files=DirectoryNode(pattern="*.txt"),produces=Path("sub/result.txt")):
    produces.write_text("ok")
""")
    assert build(paths=tmp_path).exit_code == ExitCode.OK


@pytest.mark.parametrize("experimental", [False, True])
def test_generator_changes_after_match(tmp_path: Path, *, experimental: bool) -> None:
    """A name collision can make a directory keyword match a finished producer."""
    for folder in ("left", "right"):
        (tmp_path / folder).mkdir()
    (tmp_path / "left/task_data.py").write_text("""
from pathlib import Path
def task_write(produces=Path("data")):
    produces.touch()
""")
    (tmp_path / "right/task_data.py").write_text("""
from pytask import task, mark
@mark.try_last
@task(is_generator=True)
def task_generate():
    @task
    def task_write(): pass
""")
    (tmp_path / "task_read.py").write_text("""
from pytask import mark, task
@mark.try_first
@task(after="left")
def task_read(): pass
""")
    session = build(paths=tmp_path, experimental={"execution-engine": experimental})
    assert session.exit_code == ExitCode.FAILED
    assert all(r.outcome == TaskOutcome.SUCCESS for r in session.execution_reports)
    (message,) = session.dag_integrity_errors
    assert "Setup began before producer 'left/task_data.py::task_write'" in message
    assert "task_read" in message


@pytest.mark.parametrize("mode", ["auto", "short", "long", "line", "native", "no"])
def test_verification_exception(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    monkeypatch.setattr(console, "is_interactive", True)
    (tmp_path / "task_data.py").write_text("""
from pathlib import Path
def task_write(produces=Path("data")):
    produces.touch()
""")
    check = DAGIntegrity.check_states

    def denied(_self: PathNode) -> str:
        raise PermissionError

    def verify(audit: DAGIntegrity, removed: set[tuple[str, str]]) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(PathNode, "state", denied)
            check(audit, removed)

    monkeypatch.setattr(DAGIntegrity, "check_states", verify)
    session = build(paths=tmp_path, tb=mode)
    assert session.exit_code == ExitCode.FAILED
    output = capsys.readouterr().out
    assert "Cannot verify product" in output
    assert "PermissionError" in output
    assert ("in denied" in output) == (mode not in {"line", "no"})


def test_directory_verification_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console, "is_interactive", True)
    (tmp_path / "task_read.py").write_text("""
from pytask import DirectoryNode
def task_read(files=DirectoryNode(pattern="*.csv")): pass
""")
    check = DAGIntegrity.check_directories

    def denied(_node: object) -> None:
        msg = "Cannot list directory"
        raise PermissionError(msg)

    def verify(audit: DAGIntegrity, session: Session) -> set[tuple[str, str]]:
        with monkeypatch.context() as patch:
            patch.setattr(DirectoryNode, "collect", denied)
            return check(audit, session)

    monkeypatch.setattr(DAGIntegrity, "check_directories", verify)
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.FAILED
    output = capsys.readouterr().out
    assert "Cannot verify directory dependency" in output
    assert "task_read.py::task_read\n  files · *.csv" in output
    assert "PermissionError: Cannot list directory" in output
    assert "in denied" in output


def test_order_checks_overlapping_intervals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    check_order = DAGIntegrity.check_order

    def simulate_overlap(audit: DAGIntegrity, session: Session) -> None:
        producer, consumer = session.execution_reports
        audit.started[consumer.task.signature] = audit.started[producer.task.signature]
        check_order(audit, session)

    monkeypatch.setattr(DAGIntegrity, "check_order", simulate_overlap)
    (tmp_path / "task_chain.py").write_text("""
from pathlib import Path
def task_write(produces=Path("data")):
    produces.touch()
def task_read(data=Path("data")):
    pass
""")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.FAILED
    assert session._dag_integrity is None
    _, consumer = session.execution_reports
    assert consumer.outcome == TaskOutcome.SUCCESS
    assert session.n_tasks_failed == 0
    message = session.dag_integrity_errors[0]
    assert "task_write" in message
    assert "data" in message


@pytest.mark.parametrize("change", ["rewrite", "delete"])
def test_stale_result_blocks_consumer(tmp_path: Path, change: str) -> None:
    data = tmp_path / "input"
    data.write_text("before")
    (tmp_path / "task_publish.py").write_text(
        """
from pathlib import Path

def task_copy(data=Path("input"), produces=Path("copy")):
    produces.write_text(data.read_text())
    if data.read_text() == "before":
        CHANGE

def task_publish(data=Path("copy"), produces=Path("published")):
    produces.write_text(data.read_text())
""".replace(
            "CHANGE",
            'data.write_text("after")' if change == "rewrite" else "data.unlink()",
        )
    )
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.FAILED
    assert [r.outcome for r in session.execution_reports] == [
        TaskOutcome.FAIL,
        TaskOutcome.SKIP_PREVIOUS_FAILED,
    ]
    assert not (tmp_path / "published").exists()
    data.write_text("after")
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert (tmp_path / "published").read_text() == "after"


def test_reuse_verified_input_when_saving_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "input"
    data.write_text("before")
    (tmp_path / "task_read.py").write_text("""
from pathlib import Path
def task_read(data=Path("input"), produces=Path("out")):
    produces.write_text(data.read_text())
""")
    reads = 0
    state = PathNode.state

    def count_reads(node: PathNode) -> str | None:
        nonlocal reads
        if node.path == data:
            reads += 1
        return state(node)

    monkeypatch.setattr(PathNode, "state", count_reads)
    assert build(paths=tmp_path).exit_code == ExitCode.OK
    # Setup, teardown and final audit. Saving to the lockfile adds no reads.
    assert reads == 3


def test_interrupted_build_does_not_restore_invalidated_results(tmp_path: Path) -> None:
    (tmp_path / "task_example.py").write_text(
        "def task_changed(): pass\ndef task_other(): pass\n"
    )
    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    lock = session.config["lockfile_state"]
    changed = next(task for task in session.tasks if task.base_name == "task_changed")
    task_id = "task_example.py::task_changed"
    assert lock.get_task_entry(task_id) is not None

    # Simulate interruption after the audit rejects a journaled result but before flush.
    lock.remove_task_entries({task_id})
    lock.update_task(session, changed)
    assert lock.path.with_suffix(".lock.journal").exists()
    invalidate_task_states(session, [changed])
    recovered = LockfileState.from_path(lock.path, lock.root)
    assert recovered.task_ids() == {"task_example.py::task_other"}
    recovered.flush()
    assert (
        LockfileState.from_path(lock.path, lock.root).task_ids() == recovered.task_ids()
    )
