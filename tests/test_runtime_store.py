from __future__ import annotations

from typing import Any

import pytest

from _pytask.runtime_store import RuntimeState


class DummyTask:
    def __init__(self, name: str) -> None:
        self.name = name
        self.depends_on = {}
        self.produces = {}
        self.function = lambda: None
        self.markers = []
        self.report_sections = []
        self.attributes = {}

    @property
    def signature(self) -> str:
        return self.name

    def state(self) -> str | None:
        return None

    def execute(self, **kwargs: Any) -> Any:
        _ = kwargs
        return None


def test_runtime_state_recovers_from_journal(tmp_path):
    tmp_path.joinpath(".pytask").mkdir()
    task = DummyTask(name="task_example")

    state = RuntimeState.from_root(tmp_path)
    state.update_task(task, 2.0)

    recovered = RuntimeState.from_root(tmp_path)
    assert recovered.get_duration(task) == pytest.approx(2.0)


def test_runtime_state_flushes_journal(tmp_path):
    tmp_path.joinpath(".pytask").mkdir()
    task = DummyTask(name="task_example")

    state = RuntimeState.from_root(tmp_path)
    state.update_task(task, 3.5)

    journal_path = tmp_path / ".pytask" / "runtimes.journal"
    runtimes_path = tmp_path / ".pytask" / "runtimes.json"
    assert journal_path.exists()

    state.flush()

    assert not journal_path.exists()
    assert runtimes_path.exists()

    reloaded = RuntimeState.from_root(tmp_path)
    assert reloaded.get_duration(task) == pytest.approx(3.5)


def test_runtime_state_recovers_from_corrupt_journal(tmp_path):
    tmp_path.joinpath(".pytask").mkdir()
    task_a = DummyTask(name="task_a")
    task_b = DummyTask(name="task_b")

    state = RuntimeState.from_root(tmp_path)
    state.update_task(task_a, 2.0)
    state.update_task(task_b, 4.0)

    journal_path = tmp_path / ".pytask" / "runtimes.journal"
    with journal_path.open("ab") as journal_file:
        journal_file.write(b'{"id": "corrupt"')

    recovered = RuntimeState.from_root(tmp_path)
    assert recovered.get_duration(task_a) == pytest.approx(2.0)
    assert recovered.get_duration(task_b) == pytest.approx(4.0)
    assert b'"corrupt"' not in journal_path.read_bytes()


def test_latest_duration_survives_replay_and_flush(tmp_path):
    (tmp_path / ".pytask").mkdir()
    first = DummyTask("first")
    second = DummyTask("second")
    state = RuntimeState.from_root(tmp_path)
    state.update_task(first, 1)
    state.update_task(second, 2)
    state.flush()
    state.update_task(first, 3)
    state.update_task(first, 4)
    assert state.get_duration(first) == 4

    recovered = RuntimeState.from_root(tmp_path)
    recovered.flush()
    reloaded = RuntimeState.from_root(tmp_path)
    assert reloaded.get_duration(first) == 4
    assert reloaded.get_duration(second) == 2


def test_elapsed_survives_replay_and_flush(tmp_path):
    folder = tmp_path / ".pytask"
    folder.mkdir()
    (folder / "runtimes.json").write_text(
        '{"task":[{"id":"old","date":1,"duration":2}]}'
    )
    state = RuntimeState.from_root(tmp_path)
    assert state.get_duration(DummyTask("old")) == 2
    assert state.get_elapsed(DummyTask("old")) is None
    task = DummyTask("new")
    state.update_task(task, 2, elapsed=7)
    recovered = RuntimeState.from_root(tmp_path)
    assert recovered.get_elapsed(task) == 7
    recovered.flush()
    assert '"date"' not in (folder / "runtimes.json").read_text()
    assert RuntimeState.from_root(tmp_path).get_elapsed(task) == 7
