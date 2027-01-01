from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from _pytask.executors import EXECUTOR_FACTORIES
from _pytask.executors import resolve_route
from pytask import Config
from pytask import ExitCode
from pytask import TaskWithoutPath
from pytask import build
from pytask import invoke_task

OPT = {"execution-engine": True}


def test_async_task_products_and_dependencies(tmp_path):
    (tmp_path / "task_async.py").write_text("""
import asyncio
from pathlib import Path
from pytask import PickleNode
from typing import Annotated

async def task_first() -> Annotated[str, PickleNode(path=Path("first.pkl"))]:
    await asyncio.sleep(0)
    return "data"

def task_second(data=PickleNode(path=Path("first.pkl")), produces=Path("second")):
    produces.write_text(data)
""")
    session = build(paths=tmp_path, experimental=OPT)
    assert session.exit_code == ExitCode.OK
    assert (tmp_path / "second").read_text() == "data"


def test_failed_coroutine(tmp_path):
    (tmp_path / "task_async.py").write_text(
        "async def task_fail(): raise ValueError('bad')"
    )
    session = build(paths=tmp_path, experimental=OPT)
    assert session.exit_code == ExitCode.FAILED
    error = session.execution_reports[0].exc_info
    assert error is not None
    assert error[0] is ValueError


def test_wrapper_called_once():
    class Value:
        def __await__(self):
            return asyncio.sleep(0, result=42).__await__()

    task = Mock()
    task.execute.return_value = Value()
    assert invoke_task(task, {}) == 42
    task.execute.assert_called_once_with()


def test_async_route_precedence():
    async def download():
        pass

    config = Config(
        {
            "experimental": {"execution-engine": True},
            "default_executor": "local",
            "default_async_executor": "downloads",
        }
    )
    config.stash.setdefault(EXECUTOR_FACTORIES, {}).update(
        {"local": Mock(), "downloads": Mock()}
    )
    task = Mock(function=download, attributes={})
    resolve_route(task, config)
    assert task.attributes["_executor"] == "downloads"
    task.attributes["executor"] = "local"
    resolve_route(task, config)
    assert task.attributes["_executor"] == "local"


def test_nested_loop():
    async def run():
        task = Mock()
        task.execute.return_value = asyncio.sleep(0)
        with pytest.raises(RuntimeError, match=r"asyncio\.to_thread"):
            invoke_task(task, {})

    asyncio.run(run())


@pytest.mark.parametrize("options", [{}, {"dry_run": True}, {"explain": True}])
def test_async_task_generator(tmp_path, options):
    (tmp_path / "task_async.py").write_text("""
import asyncio
from pathlib import Path
from pytask import task

@task(is_generator=True)
async def task_generate():
    await asyncio.sleep(0)

    @task
    async def task_child(produces=Path("child")):
        produces.write_text("done")
""")
    session = build(paths=tmp_path, experimental=OPT, **options)
    assert session.exit_code == ExitCode.OK
    assert {task.base_name for task in session.tasks} == {"task_generate", "task_child"}
    assert (tmp_path / "child").exists() is (not options)


def test_reused_task_does_not_keep_experimental_route(tmp_path):
    def compute():
        pass

    task = TaskWithoutPath(name="compute", function=compute)
    for enabled in (True, False):
        session = build(
            tasks=[task],
            paths=tmp_path,
            experimental={"execution-engine": enabled},
        )
        assert session.exit_code == ExitCode.OK
        assert ("_executor" in session.tasks[0].attributes) is enabled
