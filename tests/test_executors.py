from __future__ import annotations

from unittest.mock import Mock

import pytest

from _pytask.run_state import EXECUTOR_REGISTRY
from pytask import Capacity
from pytask import ExecutorRegistry
from pytask import ExitCode
from pytask import Resources
from pytask import build
from pytask import is_experimental_execution


def test_experimental_registry_is_per_build(tmp_path):
    config = tmp_path / "pyproject.toml"
    config.write_text("[tool.pytask.ini_options.experimental]\nexecution-engine = true")
    one = build(paths=tmp_path)
    two = build(paths=tmp_path)
    registry = one.config.stash[EXECUTOR_REGISTRY]
    assert one.config.settings["executors"] == {}
    assert "executors" not in one.config or isinstance(one.config["executors"], dict)
    assert isinstance(registry, ExecutorRegistry)
    factory = Mock()
    registry.register("external", factory)
    assert registry.resolve("external") is factory
    factory.assert_not_called()
    with pytest.raises(ValueError, match="already registered"):
        registry.register("external", factory)
    with pytest.raises(ValueError, match="Unknown executor"):
        two.config.stash[EXECUTOR_REGISTRY].resolve("external")


@pytest.mark.parametrize("value", [None, "false", 1])
def test_invalid_flag(tmp_path, value):
    session = build(paths=tmp_path, experimental={"execution-engine": value})
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED


def test_execution_engine_default(tmp_path, pytestconfig):
    enabled = pytestconfig.getoption("--experimental-execution")
    assert ("executors" in build(paths=tmp_path).config) is enabled
    session = build(paths=tmp_path, experimental={"execution-engine": False})
    assert "executors" not in session.config


@pytest.mark.parametrize(
    ("total", "available"),
    [(2, 3), (2, -1), (2, None), (None, -1)],
)
def test_invalid_capacity(total, available):
    with pytest.raises(ValueError, match="Invalid worker capacity"):
        Capacity(Resources(total), Resources(available))


@pytest.mark.parametrize("value", [1.5, float("nan"), float("inf"), True, "2"])
def test_worker_count_must_be_an_integer_or_none(value):
    with pytest.raises(TypeError, match="integer worker count or None"):
        Resources(value)


def test_engine_selection_uses_only_the_flag():
    assert not is_experimental_execution({})
    assert not is_experimental_execution(
        {"experimental": {"execution-engine": False}, "executors": object()}
    )
    assert is_experimental_execution({"experimental": {"execution-engine": True}})
