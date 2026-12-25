from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from _pytask.executors import resolve_route
from pytask import ExitCode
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

    config = {
        "experimental": {"execution-engine": True},
        "default_executor": "local",
        "default_async_executor": "downloads",
        "_executor_factories": {"local": None, "downloads": None},
    }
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
