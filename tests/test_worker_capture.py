from __future__ import annotations

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from _pytask.capture import CaptureManager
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
    with CaptureManager(CaptureMethod.SYS).shared_execution():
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
            with manager.task_capture("setup", task):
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
