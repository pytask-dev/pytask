from __future__ import annotations

import pytest

from _pytask.resource_requests import normalize
from _pytask.resource_requests import resolve_resources
from pytask import ExecutorRegistry
from pytask import TaskWithoutPath
from pytask import get_task_resources


@pytest.mark.parametrize(
    "value",
    [
        {"n_workers": 1},
        {"cpus": True},
        {"gpus": -1},
        {"x": float("nan")},
        {"memory": "2M"},
        {"memory": 0.2},
        {"cpus": 1.5},
    ],
)
def test_bad_request(value):
    with pytest.raises(ValueError, match=r"resource|memory"):
        normalize(value)


def test_defaults_and_limits():
    registry = ExecutorRegistry()
    registry.register("threads", lambda _session, n_workers: n_workers)
    config: dict = {
        "_named_executors": {
            "large": {
                "type": "threads",
                "n_workers": 3,
                "resources": {"memory": "8GB", "licenses": 1},
                "default_resources": {"cpus": 2, "memory": "512MiB"},
            }
        }
    }
    assert registry.bind(config)["large"](None) == 3
    attrs: dict = {"resources": {"cpus": 0, "license": 1, "tokens": 0.5}}
    with pytest.warns(UserWarning, match="licenses") as caught:
        resolve_resources(attrs, config, "large")
    resolve_resources(attrs, config, "large")
    assert len(caught) == 1
    assert attrs["_resources"] == {
        "cpus": 0,
        "memory": 512 * 1024**2,
        "license": 1,
        "tokens": 0.5,
    }
    assert config["_resource_settings"]["large"][0]["memory"] == 8_000_000_000


@pytest.mark.parametrize(
    "name", ["cpus_per_task", "cpus_per_worker", "memory_per_node", "gpus_per_worker"]
)
def test_canonical_names(name):
    with pytest.raises(ValueError, match="Use resource"):
        normalize({name: 2})


def test_public_resource_request():

    task = TaskWithoutPath(name="compute", function=lambda: None)
    assert get_task_resources(task) == {}
    task.attributes["resources"] = {"memory": "1KiB"}
    resolve_resources(
        task.attributes, {"_resource_settings": {"local": ({}, {"cpus": 2})}}, "local"
    )
    request = get_task_resources(task)
    request.clear()
    assert get_task_resources(task) == {"cpus": 2, "memory": 1024}


def test_impossible_request():
    config = {"_resource_settings": {"local": ({"gpus": 0}, {})}}
    with pytest.raises(ValueError, match="gpus exceeds executor 'local' limit"):
        resolve_resources({"resources": {"gpus": 1}}, config, "local")
