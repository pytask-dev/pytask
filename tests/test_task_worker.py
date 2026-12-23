from __future__ import annotations

import asyncio
import pickle
from types import TracebackType

import pytest
from rich.traceback import Trace

from pytask import PythonNode
from pytask import TaskWithoutPath
from pytask import TaskWorker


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
