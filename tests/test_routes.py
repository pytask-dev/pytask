from __future__ import annotations

import pytest

from pytask import ExecutorRegistry
from pytask import ExitCode
from pytask import build

OPT_IN = {"execution-engine": True}


def test_binding_keeps_instances_independent():
    registry = ExecutorRegistry()
    registry.register("threads", lambda _session, n_workers: n_workers)
    config = {"_named_executors": {"large": {"type": "threads", "n_workers": 4}}}
    factories = registry.bind(config)
    assert factories["large"](None) == 4
    assert factories["default"](None) == 1


@pytest.mark.parametrize(
    "options",
    [
        {"executors": {"bad": {}}, "default_executor": "bad"},
        {"executors": {"local": {"type": "sequential"}}, "default_executor": "local"},
        {"default_executor": "missing"},
    ],
)
def test_bad_configuration(tmp_path, options):
    session = build(paths=tmp_path, experimental=OPT_IN, **options)
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED


def test_unknown_route(tmp_path):
    (tmp_path / "task_example.py").write_text(
        'from pytask import task\n@task(executor="missing")\ndef task_run(): pass'
    )
    session = build(paths=tmp_path, experimental=OPT_IN)
    assert session.exit_code == ExitCode.COLLECTION_FAILED
