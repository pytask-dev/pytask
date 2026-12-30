from __future__ import annotations

import asyncio
import pickle
import subprocess
import sys
from threading import Event
from types import TracebackType

import pytest
from rich.traceback import Trace

from pytask import PythonNode
from pytask import TaskWithoutPath
from pytask import TaskWorker


def test_worker_import_before_cli_initialization():
    subprocess.run(
        [sys.executable, "-c", "from _pytask.task_worker import TaskWorker"],
        check=True,
    )


@pytest.mark.parametrize("asynchronous", [True, False])
@pytest.mark.parametrize("failure", [None, "load", "call", "save"])
def test_worker(asynchronous, failure):
    class Node(PythonNode):
        def load(self, is_product=False):
            assert not is_product
            if failure == "load":
                raise ValueError
            return 42

        def save(self, value):
            if failure == "save":
                raise ValueError
            super().save(value)

    async def compute(x):
        if failure == "call":
            raise ValueError
        return x + 1

    output = Node()
    task = TaskWithoutPath(
        name="compute",
        function=compute,
        depends_on={"x": Node()},
        produces={"return": output},
    )
    worker = pickle.loads(pickle.dumps(TaskWorker()))  # noqa: S301
    result = asyncio.run(worker.run_async(task)) if asynchronous else worker.run(task)
    if failure:
        assert result.exc_info is not None
        assert isinstance(result.exc_info[2], Trace)
        assert result.carry_over_products is None
    else:
        assert result.exc_info is None
        assert output.value == 43
        assert result.carry_over_products == {"return": output}


@pytest.mark.parametrize("shared_memory", [True, False])
def test_worker_traceback(shared_memory):
    def fail():
        msg = "boom"
        raise ValueError(msg)

    task = TaskWithoutPath(name="fail", function=fail)
    result = TaskWorker(shared_memory=shared_memory).run(task)
    if not shared_memory:
        result = pickle.loads(pickle.dumps(result))  # noqa: S301
    assert result.exc_info is not None
    assert isinstance(result.exc_info[1], ValueError)
    assert isinstance(result.exc_info[2], TracebackType if shared_memory else Trace)


@pytest.mark.parametrize("error", [SystemExit, KeyboardInterrupt])
@pytest.mark.parametrize("stage", ["load", "save"])
def test_async_io_interrupts_are_reported(stage, error):
    class Node(PythonNode):
        def load(self, is_product=False):
            if stage == "load":
                raise error
            return super().load(is_product=is_product)

        def save(self, value):
            assert value == 42
            raise error

    task = TaskWithoutPath(
        name="interrupted",
        function=lambda x: x,
        depends_on={"x": Node(value=42)},
        produces={"return": Node()},
    )
    try:
        result = asyncio.run(TaskWorker(shared_memory=True).run_async(task))
    except (SystemExit, KeyboardInterrupt):
        pytest.fail("Node I/O interrupted the event loop.")
    assert result.exc_info is not None
    assert result.exc_info[0] is error


@pytest.mark.parametrize("stage", ["load", "save"])
def test_async_cancellation_during_node_io(stage):
    started = Event()
    release = Event()

    def block():
        started.set()
        assert release.wait(timeout=10)

    class Node(PythonNode):
        def load(self, is_product=False):
            if stage == "load":
                block()
            return super().load(is_product=is_product)

        def save(self, value):
            block()
            super().save(value)

    output = Node(value=None)
    task = TaskWithoutPath(
        name="compute",
        function=lambda x: x,
        depends_on={"x": Node(value=42)},
        produces={"return": output},
    )

    async def cancel():
        running = asyncio.create_task(TaskWorker(shared_memory=True).run_async(task))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            running.cancel()
        finally:
            release.set()
        return await running

    if stage == "load":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(cancel())
        assert output.value is None
    else:
        assert asyncio.run(cancel()).exc_info is None
        assert output.value == 42
