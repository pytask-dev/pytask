from __future__ import annotations

import textwrap

import pytest

import _pytask.lockfile as lockfile_module
from _pytask.lockfile import LockfileError
from _pytask.lockfile import LockfileVersionError
from _pytask.lockfile import build_portable_node_id
from _pytask.lockfile import build_portable_task_id
from _pytask.lockfile import read_lockfile
from _pytask.models import NodeInfo
from _pytask.node_protocols import PNode
from _pytask.nodes import PythonNode
from _pytask.pluginmanager import get_plugin_manager
from _pytask.run_state import LOCKFILE_STATE
from _pytask.tree_util import tree_leaves
from pytask import ExitCode
from pytask import PathNode
from pytask import TaskWithoutPath
from pytask import build
from pytask import cli
from pytask import hookimpl


def test_lockfile_rejects_older_version(tmp_path):
    path = tmp_path / "pytask.lock"
    path.write_text(
        textwrap.dedent(
            """
            lock-version = "0.9"
            task = []
            """
        ).strip()
        + "\n"
    )

    with pytest.raises(LockfileVersionError):
        read_lockfile(path)


def test_lockfile_rejects_newer_version(tmp_path):
    path = tmp_path / "pytask.lock"
    path.write_text(
        textwrap.dedent(
            """
            lock-version = "9.0"
            task = []
            """
        ).strip()
        + "\n"
    )

    with pytest.raises(LockfileVersionError):
        read_lockfile(path)


def test_lockfile_rejects_invalid_version_string(tmp_path):
    path = tmp_path / "pytask.lock"
    path.write_text(
        textwrap.dedent(
            """
            lock-version = "abc"
            task = []
            """
        ).strip()
        + "\n"
    )

    with pytest.raises(LockfileVersionError, match=r"Invalid lock-version"):
        read_lockfile(path)


def test_lockfile_rejects_invalid_format(tmp_path):
    path = tmp_path / "pytask.lock"
    path.write_text("{not toml")

    with pytest.raises(LockfileError):
        read_lockfile(path)


def test_python_node_id_is_collision_free(tmp_path):
    task_path = tmp_path / "task.py"
    node_info_left = NodeInfo(
        arg_name="value",
        path=("a-b", "c"),
        task_path=task_path,
        task_name="task",
        value=None,
    )
    node_info_right = NodeInfo(
        arg_name="value",
        path=("a", "b-c"),
        task_path=task_path,
        task_name="task",
        value=None,
    )
    node_left = PythonNode(name="node", value=1, node_info=node_info_left)
    node_right = PythonNode(name="node", value=1, node_info=node_info_right)

    left_id = build_portable_node_id(node_left, tmp_path)
    right_id = build_portable_node_id(node_right, tmp_path)
    assert left_id != right_id


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(lambda path: [path.as_posix()], id="build"),
        pytest.param(lambda path: ["collect", path.as_posix()], id="collect"),
    ],
)
def test_collection_fails_for_ambiguous_lockfile_ids(runner, tmp_path, args):
    source = """
    from dataclasses import dataclass, field
    from pathlib import Path
    from typing import Any

    @dataclass
    class CustomNode:
        name: str
        value: str
        signature: str
        attributes: dict[Any, Any] = field(default_factory=dict)

        def state(self):
            return self.value

        def load(self, is_product=False):
            return self.value

        def save(self, value):
            self.value = value

    def task_example(
        first=CustomNode(name="dup", value="1", signature="signature-a"),
        second=CustomNode(name="dup", value="2", signature="signature-b"),
        produces=Path("out.txt"),
    ):
        produces.write_text(first + second)
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, args(tmp_path))

    assert result.exit_code == ExitCode.COLLECTION_FAILED
    assert "Ambiguous lockfile ids detected" in result.output
    assert "lockfile id 'dup'" in result.output


@pytest.mark.parametrize("introduce_collision", [True, False])
def test_validate_lockfile_ids_after_modify_hook_wrapper(
    tmp_path, monkeypatch, introduce_collision
):
    source = """
    from dataclasses import dataclass, field
    from typing import Any

    @dataclass
    class CustomNode:
        name: str
        signature: str
        attributes: dict[Any, Any] = field(default_factory=dict)
        def state(self): return "state"
        def load(self, is_product=False): return None
        def save(self, value): pass

    def task_example(first=CustomNode("dup", "first"),
                     second=CustomNode("other", "second")):
        pass
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    class Plugin:
        @hookimpl(wrapper=True)
        def pytask_collect_modify_tasks(self, tasks):
            result = yield
            tasks[0].depends_on["second"].name = (
                "dup" if introduce_collision else "other"
            )
            return result

    pm = get_plugin_manager()
    pm.register(Plugin())
    monkeypatch.setattr("_pytask.build.get_plugin_manager", lambda: pm)
    session = build(paths=tmp_path)

    if introduce_collision:
        assert session.exit_code == ExitCode.COLLECTION_FAILED
        assert any(
            report.exc_info and "Ambiguous lockfile ids" in str(report.exc_info[1])
            for report in session.collection_reports
        )
    else:
        assert session.exit_code == ExitCode.OK


def test_markers_command_ignores_invalid_lockfile(runner, tmp_path):
    tmp_path.joinpath("pytask.lock").write_text("{not toml")

    result = runner.invoke(cli, ["markers", tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert "persist" in result.output


def test_collection_fails_for_ambiguous_lockfile_ids_with_missing_product_state(
    runner, tmp_path
):
    source = """
    from dataclasses import dataclass, field
    from pathlib import Path
    from typing import Annotated, Any

    from pytask import Product

    @dataclass
    class CustomNode:
        name: str
        filepath: Path
        signature: str
        attributes: dict[Any, Any] = field(default_factory=dict)

        def state(self):
            if not self.filepath.exists():
                return None
            return self.filepath.read_text()

        def load(self, is_product=False):
            return self if is_product else self.filepath.read_text()

        def save(self, value):
            self.filepath.write_text(value)

    def task_example(
        dependency=CustomNode(
            name="dup", filepath=Path("in.txt"), signature="signature-a"
        ),
        product: Annotated[CustomNode, Product] = CustomNode(
            name="dup", filepath=Path("out.txt"), signature="signature-b"
        ),
    ):
        product.save(dependency.upper())
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    tmp_path.joinpath("in.txt").write_text("hello")

    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.COLLECTION_FAILED
    assert "Ambiguous lockfile ids detected" in result.output
    assert "lockfile id 'dup'" in result.output


def test_existence_of_hashes_in_lockfile(tmp_path):
    """Modification dates of input and output files are stored in the lockfile."""
    source = """
    from pathlib import Path

    def task_write(path=Path("in.txt"), produces=Path("out.txt")):
        produces.touch()
    """
    task_path = tmp_path.joinpath("task_module.py")
    task_path.write_text(textwrap.dedent(source))
    in_path = tmp_path.joinpath("in.txt")
    in_path.touch()

    session = build(paths=tmp_path)

    assert session.exit_code == ExitCode.OK

    lockfile = read_lockfile(tmp_path / "pytask.lock")
    assert lockfile is not None
    tasks_by_id = {entry.id: entry for entry in lockfile.task}

    task = session.tasks[0]
    task_id = build_portable_task_id(task, tmp_path)
    entry = tasks_by_id[task_id]
    assert entry.state == task.state()

    depends_on = task.depends_on
    produces = task.produces
    assert depends_on is not None
    assert produces is not None
    in_nodes = tree_leaves(depends_on["path"])
    out_nodes = tree_leaves(produces["produces"])
    assert len(in_nodes) == 1
    assert len(out_nodes) == 1
    in_node = in_nodes[0]
    out_node = out_nodes[0]
    assert isinstance(in_node, PNode)
    assert isinstance(out_node, PNode)

    in_id = build_portable_node_id(in_node, tmp_path)
    out_id = build_portable_node_id(out_node, tmp_path)
    assert entry.depends_on[in_id] == in_node.state()
    assert entry.produces[out_id] == out_node.state()


def test_legacy_database_is_ignored_and_preserved(tmp_path, runner):
    legacy = tmp_path / ".pytask" / "pytask.sqlite3"
    legacy.parent.mkdir()
    legacy.write_bytes(b"untouched legacy data")
    (tmp_path / "task_example.py").write_text(
        "from pathlib import Path\n"
        "def task_run(produces=Path('out.txt')):\n"
        "    produces.write_text('done')\n"
    )
    for expected in ("Succeeded", "Skipped because unchanged"):
        result = runner.invoke(cli, [str(tmp_path)])
        assert result.exit_code == ExitCode.OK, result.output
        assert (tmp_path / "pytask.lock").exists()
        assert expected in result.output
        assert legacy.read_bytes() == b"untouched legacy data"


def test_removed_database_config(tmp_path, runner):
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytask.ini_options]\ndatabase_url='sqlite:///.db.sqlite'"
    )
    result = runner.invoke(cli, [str(tmp_path)])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "Remove database_url" in result.output
    assert not (tmp_path / ".db.sqlite").exists()


def test_removed_database_keyword(tmp_path):
    session = build(paths=tmp_path, database_url="sqlite:///.db.sqlite")
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED


def test_update_task_skips_write_when_unchanged(tmp_path, monkeypatch):
    def func(path):
        path.write_text("data")

    task = TaskWithoutPath(
        name="task",
        function=func,
        produces={"path": PathNode(path=tmp_path / "out.txt")},
    )

    session = build(tasks=[task], paths=tmp_path)
    assert session.exit_code == ExitCode.OK

    lockfile_state = session.config.stash[LOCKFILE_STATE]
    assert lockfile_state is not None

    calls = {"count": 0}

    original_append = lockfile_module.JsonlJournal.append

    def _counting_append(self, payload):
        calls["count"] += 1
        return original_append(self, payload)

    monkeypatch.setattr(lockfile_module.JsonlJournal, "append", _counting_append)
    lockfile_state.update_task(session, session.tasks[0])

    assert calls["count"] == 0


def test_update_task_appends_journal_on_change(tmp_path):
    def func(path):
        path.write_text("data")

    task = TaskWithoutPath(
        name="task",
        function=func,
        produces={"path": PathNode(path=tmp_path / "out.txt")},
    )

    session = build(tasks=[task], paths=tmp_path)
    assert session.exit_code == ExitCode.OK

    lockfile_state = session.config.stash[LOCKFILE_STATE]
    assert lockfile_state is not None

    def new_func(path):
        path.write_text("changed")

    session.tasks[0].function = new_func

    lockfile_state.update_task(session, session.tasks[0])

    journal_path = (tmp_path / "pytask.lock").with_suffix(".lock.journal")
    assert journal_path.exists()
    assert journal_path.read_text().strip()


def test_journal_replay_updates_lockfile_state(tmp_path):
    def func(path):
        path.write_text("data")

    task = TaskWithoutPath(
        name="task",
        function=func,
        produces={"path": PathNode(path=tmp_path / "out.txt")},
    )

    session = build(tasks=[task], paths=tmp_path)
    assert session.exit_code == ExitCode.OK

    lockfile_state = session.config.stash[LOCKFILE_STATE]
    assert lockfile_state is not None

    def new_func(path):
        path.write_text("changed")

    session.tasks[0].function = new_func
    lockfile_state.update_task(session, session.tasks[0])

    journal_path = (tmp_path / "pytask.lock").with_suffix(".lock.journal")
    assert journal_path.exists()

    reloaded = lockfile_module.LockfileState.from_path(
        tmp_path / "pytask.lock", tmp_path
    )
    entry = reloaded.get_task_entry("task")
    assert entry is not None
    assert entry.state == session.tasks[0].state()


def test_flush_writes_lockfile_and_deletes_journal(tmp_path):
    def func(path):
        path.write_text("data")

    task = TaskWithoutPath(
        name="task",
        function=func,
        produces={"path": PathNode(path=tmp_path / "out.txt")},
    )

    session = build(tasks=[task], paths=tmp_path)
    assert session.exit_code == ExitCode.OK

    lockfile_state = session.config.stash[LOCKFILE_STATE]
    assert lockfile_state is not None

    def new_func(path):
        path.write_text("changed")

    session.tasks[0].function = new_func
    lockfile_state.update_task(session, session.tasks[0])

    journal_path = (tmp_path / "pytask.lock").with_suffix(".lock.journal")
    assert journal_path.exists()

    lockfile_state.flush()

    assert not journal_path.exists()
    lockfile = read_lockfile(tmp_path / "pytask.lock")
    assert lockfile is not None
    entries = {entry.id: entry for entry in lockfile.task}
    assert entries["task"].state == session.tasks[0].state()


def test_replacing_entry_drops_old_nodes_before_and_after_flush(tmp_path):
    path = tmp_path / "pytask.lock"
    state = lockfile_module.LockfileState.from_path(path, tmp_path)
    old = lockfile_module._TaskEntry("a", "1", {"old": "x"}, {"out": "y"})
    other = lockfile_module._TaskEntry("b", "1", {"keep": "z"})
    state.set_task_entries([old, other])
    state.flush()

    new = lockfile_module._TaskEntry("a", "2", {"new": "w"})
    state.set_task_entries([new])
    assert state.get_node_state("a", "old") is None
    assert state.get_node_state("a", "out") is None
    assert state.get_node_state("a", "new") == "w"
    state.flush()

    recovered = lockfile_module.LockfileState.from_path(path, tmp_path)
    assert recovered.get_task_entry("a") == new
    assert recovered.get_node_state("b", "keep") == "z"
    recovered.remove_task_entries({"a"})
    assert recovered.get_node_state("a", "new") is None
    recovered.flush()
    assert lockfile_module.LockfileState.from_path(path, tmp_path).task_ids() == {"b"}
