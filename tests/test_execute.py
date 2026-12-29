from __future__ import annotations

import json
import pickle
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Annotated

import pytest

import pytask
from _pytask.console import console
from _pytask.mark import MARK_GEN
from _pytask.path import HashPathCache
from _pytask.pluginmanager import get_plugin_manager
from pytask import CaptureMethod
from pytask import ExitCode
from pytask import NodeNotFoundError
from pytask import PathNode
from pytask import Task
from pytask import TaskOutcome
from pytask import TaskWithoutPath
from pytask import build
from pytask import cli
from tests.conftest import enter_directory
from tests.conftest import run_in_subprocess


def test_python_m_pytask(tmp_path):
    tmp_path.joinpath("task_module.py").write_text("def task_example(): pass")
    result = run_in_subprocess((sys.executable, "-m", "pytask", tmp_path.as_posix()))
    assert result.exit_code == ExitCode.OK


def test_execute_w_autocollect(runner, tmp_path):
    tmp_path.joinpath("task_module.py").write_text("def task_example(): pass")
    with enter_directory(tmp_path):
        result = runner.invoke(cli)
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output


def test_task_did_not_produce_node(tmp_path):
    source = """
    from pathlib import Path

    def task_example(produces=Path("out.txt")): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)

    assert session.exit_code == ExitCode.FAILED
    assert len(session.execution_reports) == 1
    exc_info = session.execution_reports[0].exc_info
    assert exc_info is not None
    assert isinstance(exc_info[1], NodeNotFoundError)


def test_task_did_not_produce_multiple_nodes_and_all_are_shown(runner, tmp_path):
    source = """
    from pathlib import Path

    def task_example(produces=[Path("1.txt"), Path("2.txt")]): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.FAILED
    assert "NodeNotFoundError" in result.output
    assert "1.txt" in result.output
    assert "2.txt" in result.output


def test_missing_product(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Annotated
    from pytask import Product

    def task_with_non_path_dependency(path: Annotated[Path, Product]): ...
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.FAILED


def test_node_not_found_in_task_setup(tmp_path):
    """Test for :class:`_pytask.exceptions.NodeNotFoundError` in task setup.

    Before a task is executed, pytask checks whether all dependencies can be found.
    Normally, missing dependencies are caught during resolving dependencies if they are
    root nodes or when a task does not produce a node.

    To force this error one task accidentally deletes the product of another task.

    """
    source = """
    import pytask
    from typing import Annotated
    from pathlib import Path

    def task_1() -> Annotated[None, (Path("out_1.txt"), Path("deleted.txt"))]:
        return "", ""

    def task_2(path = Path("out_1.txt")) -> Annotated[str, Path("out_2.txt")]:
        path.with_name("deleted.txt").unlink()
        return ""

    def task_3(paths = [Path("deleted.txt"), Path("out_2.txt")]):
        ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)

    assert session.exit_code == ExitCode.FAILED
    # Final verification also catches the missing product of the first task.
    producer, remover, _ = session.execution_reports
    assert producer.outcome == TaskOutcome.SUCCESS
    assert session.n_tasks_failed == 1
    assert "deleted.txt" in session.dag_integrity_errors[0]
    assert "disappeared" in session.dag_integrity_errors[0]
    assert remover.outcome == TaskOutcome.SUCCESS

    report = session.execution_reports[2]
    assert report.outcome == TaskOutcome.FAIL
    exc_info = report.exc_info
    assert exc_info is not None
    assert isinstance(exc_info[1], NodeNotFoundError)


@pytest.mark.parametrize("exit_code", [0, 7])
def test_system_exit_is_a_normal_task_failure(tmp_path, exit_code):
    source = f"""
    from pathlib import Path

    def task_exits(produces=Path("upstream.txt")):
        raise SystemExit({exit_code})

    def task_descendant(
        path=Path("upstream.txt"), produces=Path("descendant.txt")
    ):
        produces.write_text(path.read_text())

    def task_unrelated(produces=Path("unrelated.txt")):
        produces.write_text("unrelated")
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)

    assert session.exit_code == ExitCode.FAILED
    assert tmp_path.joinpath("unrelated.txt").read_text() == "unrelated"
    assert not tmp_path.joinpath("descendant.txt").exists()
    assert {report.outcome for report in session.execution_reports} == {
        TaskOutcome.FAIL,
        TaskOutcome.SKIP_PREVIOUS_FAILED,
        TaskOutcome.SUCCESS,
    }
    failed_report = next(
        report
        for report in session.execution_reports
        if report.outcome == TaskOutcome.FAIL
    )
    assert failed_report.exc_info is not None
    assert isinstance(failed_report.exc_info[1], SystemExit)
    assert failed_report.exc_info[1].code == exit_code
    assert MARK_GEN.config is None


def test_depends_on_and_produces_can_be_used_in_task(tmp_path):
    source = """
    from pathlib import Path

    def task_example(path=Path("in.txt"), produces=Path("out.txt")):
        assert isinstance(path, Path) and isinstance(produces, Path)
        produces.write_text(path.read_text())
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    tmp_path.joinpath("in.txt").write_text("Here I am. Once again.")

    session = build(paths=tmp_path)

    assert session.exit_code == ExitCode.OK
    assert tmp_path.joinpath("out.txt").read_text() == "Here I am. Once again."


@pytest.mark.parametrize("n_failures", [1, 2, 3])
def test_execution_stops_after_n_failures(tmp_path, n_failures):
    source = """
    def task_1(): raise Exception
    def task_2(): raise Exception
    def task_3(): raise Exception
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path, max_failures=n_failures)

    assert len(session.tasks) == 3
    assert len(session.execution_reports) == n_failures


@pytest.mark.parametrize("stop_after_first_failure", [False, True])
def test_execution_stop_after_first_failure(tmp_path, stop_after_first_failure):
    source = """
    def task_1(): raise Exception
    def task_2(): raise Exception
    def task_3(): raise Exception
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path, stop_after_first_failure=stop_after_first_failure)

    assert len(session.tasks) == 3
    assert len(session.execution_reports) == 1 if stop_after_first_failure else 3


def test_scheduling_w_priorities(tmp_path):
    source = """
    import pytask

    @pytask.mark.try_first
    def task_z(): pass

    def task_x(): pass

    @pytask.mark.try_last
    def task_y(): pass
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path)

    assert session.exit_code == ExitCode.OK
    assert session.execution_reports[0].task.name.endswith("task_z")
    assert session.execution_reports[1].task.name.endswith("task_x")
    assert session.execution_reports[2].task.name.endswith("task_y")


@pytest.mark.parametrize("show_errors_immediately", [True, False])
def test_show_errors_immediately(runner, tmp_path, show_errors_immediately):
    source = """
    def task_succeed(): pass
    def task_error(): raise ValueError
    """
    tmp_path.joinpath("task_error.py").write_text(textwrap.dedent(source))

    args = [tmp_path.as_posix()]
    if show_errors_immediately:
        args.append("--show-errors-immediately")
    result = runner.invoke(cli, args)

    assert result.exit_code == ExitCode.FAILED
    assert "::task_succeed │ ." in result.output

    matches_traceback = re.findall("Traceback", result.output)
    if show_errors_immediately:
        assert len(matches_traceback) == 2
    else:
        assert len(matches_traceback) == 1


@pytest.mark.parametrize("verbose", [1, 2])
def test_traceback_of_previous_task_failed_is_not_shown(runner, tmp_path, verbose):
    source = """
    from pathlib import Path

    def task_first(produces=Path("in.txt")): raise ValueError

    def task_second(path=Path("in.txt")): ...
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix(), "--verbose", str(verbose)])

    assert result.exit_code == ExitCode.FAILED
    assert ("Task task_example.py::task_second failed" in result.output) is (
        verbose == 2
    )


def test_that_dynamically_creates_tasks_are_captured(runner, tmp_path):
    source = """
    _DEFINITION = '''
    def task_example():
        pass
    '''

    exec(_DEFINITION)
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert "task_example" in result.output
    assert "Collected 1 task" in result.output


def test_task_executed_with_force_although_unchanged(tmp_path):
    source = """
    from pytask import task

    def task_example(): pass

    @task
    def task_example_2(): pass
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    session = build(paths=tmp_path)
    assert session.execution_reports[0].outcome == TaskOutcome.SUCCESS
    session = build(paths=tmp_path, force=True)
    assert session.execution_reports[0].outcome == TaskOutcome.SUCCESS


def test_task_executed_with_force_although_unchanged_runner(runner, tmp_path):
    tmp_path.joinpath("task_module.py").write_text("def task_example(): pass")
    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert "Collected 1 task" in result.output
    assert "1  Succeeded" in result.output

    result = runner.invoke(cli, [tmp_path.as_posix(), "--force"])

    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output


def test_task_is_not_reexecuted_when_modification_changed_file_not(runner, tmp_path):
    tmp_path.joinpath("task_example.py").write_text("def task_example(): pass")
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output

    tmp_path.joinpath("task_example.py").write_text("def task_example(): pass")
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Skipped" in result.output


@pytest.mark.parametrize("arg_name", ["path", "produces"])
def test_task_with_product_annotation(tmp_path, arg_name):
    """Using 'produces' with a product annotation should not cause an error."""
    source = f"""
    from pathlib import Path
    from typing import Annotated
    from pytask import Product

    def task_example({arg_name}: Annotated[Path, Product] = Path("out.txt")) -> None:
        {arg_name}.touch()
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path, capture=CaptureMethod.NO)

    assert session.exit_code == ExitCode.OK
    assert len(session.tasks) == 1
    task = session.tasks[0]
    assert arg_name in task.produces


def test_task_errors_with_nested_product_annotation(tmp_path):
    source = """
    from pathlib import Path
    from typing import Annotated, Dict
    from pytask import Product

    def task_example(
        paths_to_file: Dict[str, Annotated[Path, Product]] = {"a": Path("out.txt")}
    ) -> None:
        pass
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path, capture=CaptureMethod.NO)

    assert session.exit_code == ExitCode.FAILED
    assert len(session.tasks) == 1
    task = session.tasks[0]
    assert "paths_to_file" not in task.produces


@pytest.mark.parametrize(
    "definition",
    [
        " = PythonNode(value=data['dependency'], hash=True)",
        ": Annotated[Any, PythonNode(value=data['dependency'], hash=True)]",
    ],
)
def test_task_with_hashed_python_node(runner, tmp_path, definition):
    source = f"""
    import json
    from pathlib import Path
    from pytask import Product, PythonNode
    from typing import Annotated, Any

    data = json.loads(Path(__file__).parent.joinpath("data.json").read_text())

    def task_example(
        dependency{definition},
        path: Annotated[Path, Product] = Path("out.txt")
    ) -> None:
        path.write_text(dependency)
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    tmp_path.joinpath("data.json").write_text('{"dependency": "hello"}')

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("out.txt").read_text() == "hello"

    tmp_path.joinpath("data.json").write_text('{"dependency": "world"}')

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("out.txt").read_text() == "world"


def test_return_with_path_annotation_as_return(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Annotated

    def task_example() -> Annotated[str, Path("file.txt")]:
        return "Hello, World!"
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("file.txt").read_text() == "Hello, World!"


def test_return_with_pathnode_annotation_as_return(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Annotated
    from pytask import PathNode

    def task_example() -> Annotated[str, PathNode(path=Path("file.txt"))]:
        return "Hello, World!"
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("file.txt").read_text() == "Hello, World!"


@pytest.mark.parametrize(
    ("product_def", "return_def"),
    [
        ("produces=PickleNode(path=Path('data.pkl')))", "produces.save(1)"),
        (
            "node: Annotated[PickleNode, PickleNode(path=Path('data.pkl')), Product])",
            "node.save(1)",
        ),
        (") -> Annotated[int, PickleNode(path=Path('data.pkl'))]", "return 1"),
    ],
)
def test_custom_node_as_product(runner, tmp_path, product_def, return_def):
    source = f"""
    from __future__ import annotations

    from pathlib import Path
    import pickle
    from typing import Any
    from typing import Annotated
    from dataclasses import dataclass
    from dataclasses import field
    from pytask import Product

    @dataclass
    class PickleNode:
        path: Path
        name: str = ""
        signature: str = "id"
        attributes: dict[Any, Any] = field(default_factory=dict)

        def state(self) -> str | None:
            if self.path.exists():
                return str(self.path.stat().st_mtime)
            return None

        def load(self, is_product) -> Any:
            if is_product:
                return self
            return pickle.loads(self.path.read_bytes())

        def save(self, value: Any) -> None:
            self.path.write_bytes(pickle.dumps(value))

    def task_example({product_def}:
        {return_def}
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    data = pickle.loads(tmp_path.joinpath("data.pkl").read_bytes())  # noqa: S301
    assert data == 1


def test_return_with_tuple_pathnode_annotation_as_return(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Annotated
    from pytask import PathNode

    node1 = PathNode(path=Path("file1.txt"))
    node2 = PathNode(path=Path("file2.txt"))

    def task_example() -> Annotated[str, (node1, node2)]:
        return "Hello,", "World!"
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("file1.txt").read_text() == "Hello,"
    assert tmp_path.joinpath("file2.txt").read_text() == "World!"


def test_error_when_return_pytree_mismatch(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Any
    from typing import Annotated
    from pytask import PathNode

    node1 = PathNode(path=Path("file1.txt"))
    node2 = PathNode(path=Path("file2.txt"))

    def task_example() -> Annotated[str, (node1, node2)]:
        return "Hello,"
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.FAILED
    assert "Function return: PyTreeSpec(*, NoneIsLeaf)" in result.output
    assert "Return annotation: PyTreeSpec((*, *), NoneIsLeaf)" in result.output


def test_pytree_and_python_node_as_return(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Any
    from typing import Annotated
    from pytask import PythonNode
    from typing import Dict

    def task_example() -> Annotated[Dict[str, str], PythonNode(name="result")]:
        return {"first": "a", "second": "b"}
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output

    # Test that python nodes are recreated every run.
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output


def test_more_nested_pytree_and_python_node_as_return_with_names(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Any
    from typing import Annotated
    from pytask import PythonNode
    from typing import Dict

    nodes = [
        PythonNode(name="dict"),
        (PythonNode(name="tuple1"), PythonNode(name="tuple2")),
        PythonNode(name="int")
    ]

    def task_example() -> Annotated[Dict[str, str], nodes]:
        return [{"first": "a", "second": "b"}, (1, 2), 1]
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output


def test_more_nested_pytree_and_python_node_as_return(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Any
    from typing import Annotated
    from pytask import PythonNode
    from typing import Dict

    nodes = [PythonNode(), (PythonNode(), PythonNode()), PythonNode()]

    def task_example() -> Annotated[Dict[str, str], nodes]:
        return [{"first": "a", "second": "b"}, (1, 2), 1]
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output


def test_execute_tasks_and_pass_values_only_by_python_nodes(runner, tmp_path):
    source = """
    from pytask import PythonNode
    from typing import Annotated
    from pathlib import Path

    node_text = PythonNode(name="text")

    def task_create_text() -> Annotated[int, node_text]:
        return "This is the text."

    def task_create_file(
        text: Annotated[int, node_text]
    ) -> Annotated[str, Path("file.txt")]:
        return text
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("file.txt").read_text() == "This is the text."


def test_execute_tasks_via_functional_api(monkeypatch, tmp_path):
    node_text = pytask.PythonNode()
    output_path = tmp_path / "file.txt"

    def create_text():
        return "This is the text."

    def create_file(content):
        return content

    monkeypatch.setitem(create_text.__globals__, "_functional_api_node", node_text)
    monkeypatch.setitem(
        create_text.__globals__,
        "_functional_api_output",
        Annotated[str, output_path],
    )
    create_text.__annotations__ = {"return": "Annotated[int, _functional_api_node]"}
    create_file.__annotations__ = {
        "content": "Annotated[str, _functional_api_node]",
        "return": "_functional_api_output",
    }

    session = build(tasks=[create_file, create_text], paths=tmp_path)

    assert session.exit_code == ExitCode.OK
    assert len(session.tasks) == 2
    assert len(session.dag.nodes) == 5
    assert output_path.read_text() == "This is the text."


def test_execute_tasks_multiple_times_via_api(tmp_path):
    """See #625."""

    @pytask.task
    def task1() -> None:
        pass

    def task2() -> None:
        pass

    session1 = build(tasks=[task1, task2], paths=tmp_path)
    session2 = build(tasks=[task1, task2], paths=tmp_path)

    assert session1.exit_code == ExitCode.OK
    assert session2.exit_code == ExitCode.OK


def test_pytask_on_a_module_that_uses_the_functional_api(tmp_path):
    source = """
    from pytask import task, ExitCode, build
    from pathlib import Path
    from typing import Annotated

    def task_example(): pass

    session = build(tasks=[task_example])
    assert session.exit_code == ExitCode.OK
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))
    result = subprocess.run(("pytask",), cwd=tmp_path, capture_output=True, check=False)
    assert result.returncode == ExitCode.COLLECTION_FAILED
    assert "pytask tried to launch a second live display" in result.stdout.decode()


def test_pass_non_task_to_functional_api_that_are_ignored():
    session = pytask.build(tasks=None)  # type: ignore[arg-type]
    assert len(session.tasks) == 0


def test_repeated_tasks_via_functional_interface(tmp_path):
    """Test that repeated tasks with the same function name work correctly.

    This test ensures that when multiple tasks with the same function name are passed
    to pytask.build(), they all get unique IDs and execute correctly, similar to how
    file-based collection handles repeated tasks.
    """
    tasks = []
    for i in range(3):

        def create_data(
            value: int = i * 10,
            produces=tmp_path / f"output_{i}.txt",
        ) -> None:
            """Generate data based on a value."""
            produces.write_text(str(value))

        create_data.__annotations__["produces"] = Annotated[Path, pytask.Product]
        tasks.append(create_data)

    session = build(tasks=tasks, paths=tmp_path)

    assert session.exit_code == ExitCode.OK, f"Exit code: {session.exit_code}"
    assert len(session.tasks) == 3, f"Expected 3 tasks, got {len(session.tasks)}"
    assert len(session.execution_reports) == 3
    assert tmp_path.joinpath("output_0.txt").read_text() == "0"
    assert tmp_path.joinpath("output_1.txt").read_text() == "10"
    assert tmp_path.joinpath("output_2.txt").read_text() == "20"

    task_names = [task.name for task in session.tasks]
    assert len(task_names) == len(set(task_names)), "Task names should be unique"
    assert all("create_data[" in name for name in task_names)


def test_multiple_product_annotations(runner, tmp_path):
    source = """
    from pytask import Product
    from typing import Annotated
    from pathlib import Path

    def task_first(
        first: Annotated[Path, Product] = Path("first.txt"),
        second: Annotated[Path, Product] = Path("second.txt")
    ):
        first.write_text("first")
        second.write_text("second")

    def task_second(
        first: Path = Path("first.txt"), second: Path = Path("second.txt")
    ):
        pass
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK


def test_errors_during_loading_nodes_have_info(runner, tmp_path):
    source = """
    from __future__ import annotations
    from pathlib import Path
    from typing import Any
    from dataclasses import dataclass
    from dataclasses import field
    import pickle

    @dataclass
    class PickleNode:
        name: str
        path: Path
        signature: str = "id"
        attributes: dict[Any, Any] = field(default_factory=dict)

        def state(self) -> str | None:
            if self.path.exists():
                return str(self.path.stat().st_mtime)
            return None

        def load(self) -> Any:
            return pickle.loads(self.path.read_bytes())

        def save(self, value: Any) -> None:
            self.path.write_bytes(pickle.dumps(value))

    def task_example(
        value=PickleNode(name="node", path=Path(__file__).parent / "file.txt")
    ): pass
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))
    tmp_path.joinpath("file.txt").touch()

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.FAILED
    assert "task_example.py::task_example" in result.output
    assert "Exception while loading node" in result.output

    # Test that traceback is hidden.
    assert "_pytask/execute.py" not in result.output


def test_hashing_works(tmp_path, monkeypatch, runner):
    monkeypatch.setattr(HashPathCache, "_cache", {})
    source = """
    from pathlib import Path
    from typing import Annotated

    def task_example() -> Annotated[str, Path("file.txt")]:
        return "Hello, World!"
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    hashes = json.loads(tmp_path.joinpath(".pytask", "file_hashes.json").read_text())
    assert len(hashes) == 2

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    hashes_ = json.loads(tmp_path.joinpath(".pytask", "file_hashes.json").read_text())
    assert hashes == hashes_


def test_python_node_as_product_with_product_annotation(runner, tmp_path):
    source = """
    from typing import Annotated
    from pytask import Product, PythonNode
    from pathlib import Path

    node = PythonNode()

    def task_create_string(node: Annotated[PythonNode, node, Product]) -> None:
        node.save("Hello, World!")

    def task_write_file(text: Annotated[str, node]) -> Annotated[str, Path("file.txt")]:
        return text
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("file.txt").read_text() == "Hello, World!"


def test_pickle_node_as_product_with_product_annotation(runner, tmp_path):
    source = """
    from typing import Annotated
    from pytask import Product, PickleNode
    from pathlib import Path

    node = PickleNode(name="node", path=Path(__file__).parent / "file.pkl")

    def task_create_string(node: Annotated[PickleNode, node, Product]) -> None:
        node.save("Hello, World!")

    def task_write_file(text: Annotated[str, node]) -> Annotated[str, Path("file.txt")]:
        return text
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("file.txt").read_text() == "Hello, World!"


def test_check_if_root_nodes_are_available(tmp_path, runner):
    source = """
    from pathlib import Path

    def task_d(path=Path("in.txt"), produces=Path("out.txt")):
        produces.write_text("1")
    """
    tmp_path.joinpath("task_d.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.FAILED
    assert "NodeNotFoundError: 'task_d.py::task_d' requires" in result.output


def test_check_if_root_nodes_are_available_w_name(tmp_path, runner):
    source = """
    from pathlib import Path
    from typing import Annotated, Any
    from pytask import PathNode, PythonNode

    node1 = PathNode(name="input1", path=Path(__file__).parent / "in.txt")
    node2 = PythonNode(name="input2")

    def task_e(in1_: Annotated[Path, node1], in2_: Annotated[Any, node2]): ...
    """
    tmp_path.joinpath("task_e.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.FAILED
    assert "NodeNotFoundError: 'task_e.py::task_e' requires" in result.output
    assert "input1" in result.output


def test_check_if_root_nodes_are_available_with_separate_build_folder(tmp_path, runner):
    tmp_path.joinpath("src").mkdir()
    tmp_path.joinpath("bld").mkdir()
    source = """
    from pathlib import Path

    def task_d(path=Path("../bld/in.txt"), produces=Path("out.txt")):
        produces.write_text("1")
    """
    tmp_path.joinpath("src", "task_d.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.joinpath("src").as_posix()])

    assert result.exit_code == ExitCode.FAILED
    assert "NodeNotFoundError: 'task_d.py::task_d' requires" in result.output
    assert "bld/in.txt" in result.output


def test_error_when_node_state_throws_error(runner, tmp_path):
    source = """
    from pytask import PythonNode

    def task_example(a = PythonNode(value={"a": 1}, hash=True)):
        pass
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.FAILED
    assert "TypeError: unhashable type: 'dict'" in result.output


def test_task_is_not_reexecuted(runner, tmp_path):
    source = """
    from typing import Annotated
    from pathlib import Path

    def task_first() -> Annotated[str, Path("out.txt")]:
        return "Hello, World!"

    def task_second(path = Path("out.txt")) -> Annotated[str, Path("copy.txt")]:
        return path.read_text()
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "2  Succeeded" in result.output

    tmp_path.joinpath("out.txt").write_text("Changed text.")
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output
    assert "1  Skipped because unchanged" in result.output


def test_use_functional_interface_with_task(tmp_path):
    def func(path):
        path.touch()

    task = TaskWithoutPath(
        name="task",
        function=func,
        produces={"path": PathNode(path=tmp_path / "out.txt")},
    )

    session = build(tasks=[task], paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert tmp_path.joinpath("out.txt").exists()

    session = build(tasks=task, paths=tmp_path)
    assert session.exit_code == ExitCode.OK


def test_sourceless_task_without_path_always_executes(tmp_path):
    namespace = {}
    exec(  # noqa: S102
        textwrap.dedent(
            """
            def function(path):
                count = int(path.read_text()) if path.exists() else 0
                path.write_text(str(count + 1))
            """
        ),
        namespace,
    )
    task = TaskWithoutPath(
        name="sourceless",
        function=namespace["function"],
        produces={"path": PathNode(path=tmp_path / "count.txt")},
    )

    assert task.state() is None

    first_session = build(tasks=task, paths=tmp_path)
    second_session = build(tasks=task, paths=tmp_path)

    assert first_session.exit_code == ExitCode.OK
    assert second_session.exit_code == ExitCode.OK
    assert tmp_path.joinpath("count.txt").read_text() == "2"
    assert first_session.execution_reports[0].outcome == TaskOutcome.SUCCESS
    assert second_session.execution_reports[0].outcome == TaskOutcome.SUCCESS


def test_task_with_missing_source_fails(tmp_path):
    output_path = tmp_path / "out.txt"
    task = Task(
        base_name="task",
        path=tmp_path / "missing.py",
        function=lambda path: path.touch(),
        produces={"path": PathNode(path=output_path)},
    )

    session = build(tasks=task, paths=tmp_path)

    assert session.exit_code == ExitCode.FAILED
    assert not output_path.exists()
    report = session.execution_reports[0]
    assert report.outcome == TaskOutcome.FAIL
    exc_info = report.exc_info
    assert exc_info is not None
    assert isinstance(exc_info[1], NodeNotFoundError)


def test_collect_task(runner, tmp_path):
    source = """
    from pytask import Task, PathNode
    from pathlib import Path

    def func(path): path.touch()

    task_create_file = Task(
        base_name="task",
        function=func,
        path=Path(__file__),
        produces={"path": PathNode(path=Path(__file__).parent / "out.txt")},
    )
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("out.txt").exists()


def test_collect_task_without_path(runner, tmp_path):
    source = """
    from pytask import TaskWithoutPath, PathNode
    from pathlib import Path

    def func(path): path.touch()

    task_create_file = TaskWithoutPath(
        name="task",
        function=func,
        produces={"path": PathNode(path=Path(__file__).parent / "out.txt")},
    )
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("out.txt").exists()


def test_download_file(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Annotated
    from upath import UPath

    url = UPath(
        "https://gist.githubusercontent.com/tobiasraabe/64c24426d5398cac4b9d37b85ebfaf7c/raw/50c61fa9a5aa0b7d3a7582c4c260b43dabfea720/gistfile1.txt"
    )

    def task_download_file(path: UPath = url) -> Annotated[str, Path("data.csv")]:
        return path.read_text()
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output
    assert "Hello, World!" in tmp_path.joinpath("data.csv").read_text()


def test_report_indexed_when_plugin_handles_processing():
    class Plugin:
        @pytask.hookimpl(tryfirst=True)
        def pytask_execute_task_process_report(self, report):
            report.outcome = TaskOutcome.SKIP
            return True

    pm = get_plugin_manager()
    pm.register(Plugin())
    session = pytask.Session(hook=pm.hook)
    producer = TaskWithoutPath(name="producer", function=lambda: None)
    consumer = TaskWithoutPath(name="consumer", function=lambda: None)
    for task in (producer, consumer):
        session.dag.add_node(task.signature, task)
    session.dag.add_edge(producer.signature, consumer.signature)
    report = pytask.ExecutionReport.from_task(producer)
    result = session.hook.pytask_execute_task_process_report(
        session=session, report=report
    )
    assert result is True
    assert session._predecessor_reports(consumer) == [report]
    assert report.outcome == TaskOutcome.SKIP
    assert session.execution_reports == []


def test_compact_shared_input(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(console, "is_interactive", True)
    (tmp_path / "task_input.py").write_text(
        "from pathlib import Path\n"
        "def task_a(dep=Path('raw.csv')): pass\n"
        "def task_b(dep=Path('raw.csv')): pass\n"
    )
    result = runner.invoke(pytask.cli, [str(tmp_path)])
    assert result.exit_code == 1, result.output
    assert result.output.count("raw.csv") == 1
    assert re.search(r"raw\.csv +Required by 2 tasks", result.output)
    assert "  task_input.py\n    task_a\n    task_b" in result.output
    assert "2 failed" in result.output
