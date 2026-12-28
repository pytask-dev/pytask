from __future__ import annotations

import asyncio
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

import pytest

from _pytask import warnings_utils
from pytask import Mark
from pytask import TaskWithoutPath
from pytask import TaskWorker


def _task(action):
    async def warn():
        await asyncio.sleep(0)
        warnings.warn("worker warning", UserWarning, stacklevel=1)

    return TaskWithoutPath(
        name=action,
        function=warn,
        markers=[Mark("filterwarnings", (f"{action}::UserWarning",), {})],
    )


def test_worker_filter_overrides_build_filter():
    result = TaskWorker(filterwarnings=("error::UserWarning",)).run(_task("always"))
    assert result.exc_info is None
    assert [w.id_ for w in result.warning_reports] == ["always"]


def test_warning_before_failure():
    def fail():
        warnings.warn("before failure", UserWarning, stacklevel=1)
        raise ValueError

    result = TaskWorker().run(TaskWithoutPath(name="fail", function=fail))
    assert result.exc_info is not None
    assert "before failure" in result.warning_reports[0].message


def test_unsafe_shared_warnings(monkeypatch):
    monkeypatch.setattr(warnings_utils, "context_aware_warnings", lambda: False)
    worker = TaskWorker(shared_memory=True, exclusive_process=False)
    task = _task("always")
    task.markers.clear()
    with pytest.warns(UserWarning, match="worker warning"):
        result = worker.run(task)
    assert not result.warning_reports
    result = worker.run(_task("ignore"))
    assert result.exc_info is not None
    assert "context_aware_warnings=1" in str(result.exc_info[1])


@pytest.mark.skipif(
    not warnings_utils.context_aware_warnings(),
    reason="Requires native context-aware warning filters.",
)
def test_overlapping_warning_filters():
    worker = TaskWorker(shared_memory=True, exclusive_process=False)

    async def run():
        return await asyncio.gather(
            *(
                worker.run_async(_task(action))
                for action in ("always", "ignore", "error")
            )
        )

    recorded, ignored, failed = asyncio.run(run())
    assert [w.id_ for w in recorded.warning_reports] == ["always"]
    assert not ignored.warning_reports
    assert ignored.exc_info is None
    assert failed.exc_info is not None
    assert failed.exc_info[0] is UserWarning


@pytest.mark.parametrize("exclusive", [True, False])
def test_unattributed_warning(exclusive):
    def warn():
        warnings.warn("child", UserWarning, stacklevel=1)

    with warnings.catch_warnings(record=True) as ambient, ThreadPoolExecutor(1) as pool:
        warnings.simplefilter("always")
        context = copy_context()

        def run():
            pool.submit(context.run, warn).result()

        result = TaskWorker(exclusive_process=exclusive).run(
            TaskWithoutPath(name="run", function=run)
        )
    assert result.exc_info is None
    captured = exclusive and not warnings_utils.context_aware_warnings()
    assert len(result.warning_reports) == int(captured)
    assert len(ambient) == int(not captured)
