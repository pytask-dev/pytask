from __future__ import annotations

import gc
import weakref
from typing import TYPE_CHECKING

import pytest

from _pytask.dag_integrity import DAGIntegrity
from pytask import ExitCode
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
    assert "dependency" in session.dag_integrity_errors[0]
    assert session.n_tasks_failed == 0
    assert session.execution_reports[0].outcome == TaskOutcome.SUCCESS
    assert session.execution_reports[0].exc_info is None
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


def test_product_removed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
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
    assert "DAG Integrity Errors" in output
    assert "DAG integrity error" in output
