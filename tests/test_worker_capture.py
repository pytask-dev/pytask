from __future__ import annotations

import asyncio
import io
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from _pytask.capture import CaptureManager
from _pytask.capture import CapturePlugin
from pytask import CaptureMethod
from pytask import PythonNode
from pytask import TaskWithoutPath
from pytask import TaskWorker


def test_nonexclusive_worker_returns_python_products():
    def compute():
        sys.stdout.write("worker")
        return 42

    node = PythonNode()
    task = TaskWithoutPath(name="compute", function=compute, produces={"return": node})
    worker = TaskWorker(
        shared_memory=False, exclusive_process=False, capture=CaptureMethod.SYS
    )
    result = worker.run(task)
    assert result.stdout == "worker"
    assert result.carry_over_products == {"return": node}
    assert node.value == 42


def test_native_output():
    def write():
        os.write(1, b"native")
        os.write(2, b"error")

    result = TaskWorker(capture=CaptureMethod.FD).run(
        TaskWithoutPath(name="native", function=write)
    )
    assert result.exc_info is None
    assert (result.stdout, result.stderr) == ("native", "error")


@pytest.mark.parametrize("method", list(CaptureMethod))
def test_thread_and_setup_capture(method, capsys):
    barrier = Barrier(2, timeout=5)

    def write():
        sys.stdout.write("worker")
        barrier.wait()
        barrier.wait()
        sys.stderr.write("failure")
        raise ValueError

    original = sys.stdout, sys.stderr
    task = TaskWithoutPath(name="write", function=write)
    manager = CaptureManager(method)
    worker = TaskWorker(shared_memory=True, exclusive_process=False, capture=method)
    with manager.shared_execution(), ThreadPoolExecutor(1) as pool:
        future = pool.submit(worker.run, task)
        if method != CaptureMethod.NO:
            with CapturePlugin(manager).task_capture("setup", task):
                barrier.wait()
                sys.stdout.write("setup")
                barrier.wait()
            assert task.report_sections == [("setup", "stdout", "setup")]
        else:
            barrier.wait()
            barrier.wait()
        result = future.result()
    assert original == (sys.stdout, sys.stderr)
    assert result.exc_info is not None
    visible = capsys.readouterr()
    assert ("worker" in visible.out) == (
        method in {CaptureMethod.TEE_SYS, CaptureMethod.NO}
    )
    assert result.stdout == ("" if method == CaptureMethod.NO else "worker")
    assert result.stderr == ("" if method == CaptureMethod.NO else "failure")


def test_overlapping_workers_without_coordinator(capsys):
    started = Barrier(2, timeout=5)
    overlap = Barrier(2, timeout=5)
    finish = Barrier(2, timeout=5)
    original = sys.stdout, sys.stderr

    def first():
        sys.stdout.write("private")
        started.wait()
        overlap.wait()
        raise ValueError

    def second():
        sys.stdout.write("visible")
        overlap.wait()
        finish.wait()
        sys.stderr.write("still captured")

    def run(func, method):
        worker = TaskWorker(exclusive_process=False, capture=method)
        return worker.run(TaskWithoutPath(name=func.__name__, function=func))

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(run, first, CaptureMethod.SYS)
        started.wait()
        routers = sys.stdout, sys.stderr
        # Release the first worker only once the second has entered.
        b = pool.submit(run, second, CaptureMethod.TEE_SYS)
        result = a.result(timeout=5)
        assert result.exc_info is not None
        assert result.stdout == "private"
        assert routers == (sys.stdout, sys.stderr)
        finish.wait()
        result = b.result(timeout=5)
    assert (result.stdout, result.stderr) == ("visible", "still captured")
    assert original == (sys.stdout, sys.stderr)
    assert capsys.readouterr() == ("visible", "still captured")


def test_capture_respects_replaced_stream(monkeypatch):
    replacement = io.StringIO()
    original = sys.stderr
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    with CaptureManager(CaptureMethod.SYS).shared_execution():
        sys.stdout = replacement
    assert sys.stdout is replacement
    assert sys.stderr is original


def test_async_workers_isolate_node_io_and_task_output(capsys):
    class Node(PythonNode):
        def load(self, is_product=False):
            sys.stdout.write(f"load {self.value}\n")
            return super().load(is_product=is_product)

        def save(self, value):
            sys.stderr.write(f"save {value}\n")
            super().save(value)

    async def compute(x):
        sys.stdout.write(f"call {x}\n")
        await asyncio.sleep(0)
        return x

    worker = TaskWorker(
        shared_memory=True, exclusive_process=False, capture=CaptureMethod.SYS
    )

    async def run():
        tasks = [
            TaskWithoutPath(
                name=name,
                function=compute,
                depends_on={"x": Node(value=name)},
                produces={"return": Node()},
            )
            for name in ("first", "second")
        ]
        return await asyncio.gather(*(worker.run_async(task) for task in tasks))

    results = asyncio.run(run())
    for name, result in zip(("first", "second"), results, strict=True):
        assert result.exc_info is None
        assert result.stdout == f"load {name}\ncall {name}\n"
        assert result.stderr == f"save {name}\n"
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("exclusive", [True, False])
@pytest.mark.parametrize("method", [CaptureMethod.SYS, CaptureMethod.FD])
def test_unattributed_streams(exclusive, method, capfd):
    def write():
        sys.stdout.write("out")
        sys.stderr.write("err")

    with ThreadPoolExecutor(1) as pool:
        pool.submit(int).result()

        def run():
            pool.submit(write).result()

        result = TaskWorker(exclusive_process=exclusive, capture=method).run(
            TaskWithoutPath(name="run", function=run)
        )
    assert result.exc_info is None
    visible = capfd.readouterr()
    assert (result.stdout, result.stderr) == (("out", "err") if exclusive else ("", ""))
    assert (visible.out, visible.err) == (("", "") if exclusive else ("out", "err"))
