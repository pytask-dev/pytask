from __future__ import annotations

import pytest

from _pytask import pluginmanager as pluginmanager_module
from _pytask.config.validation import validate_config
from _pytask.executors import COORDINATOR
from pytask import Capacity
from pytask import ExecutorRegistry
from pytask import ExitCode
from pytask import Resources
from pytask import cli
from pytask import hookimpl

OPT_IN = ("experimental.execution-engine=true",)


def _override_args(overrides: tuple[str, ...]) -> list[str]:
    return [part for override in overrides for part in ("-O", override)]


def _register_plugin_for_cli(monkeypatch, plugin: object) -> None:
    manager = pluginmanager_module.get_plugin_manager()
    manager.register(plugin)
    monkeypatch.setattr(pluginmanager_module, "get_plugin_manager", lambda: manager)


class _Backend:
    initialized = 0

    def __init__(self, _session, **_options) -> None:
        type(self).initialized += 1

    def capacity(self) -> Capacity:
        return Capacity(Resources(1), Resources(1))

    def submit(self, _task):
        msg = "Backend requests are not expected in these tests."
        raise AssertionError(msg)

    def shutdown(self) -> None:
        pass


class _RegisterBackends:
    def __init__(self) -> None:
        self.registered: list[str] = []

    @hookimpl
    def pytask_post_parse(self, config) -> None:
        if "executors" not in config:
            return
        for name in ("custom", "threads"):
            config["executors"].register(name, _Backend)
            self.registered.append(name)


INVALID_CASES = [
    pytest.param(
        (*OPT_IN, "exclusive_groups.test=-1"),
        "Invalid executor table in exclusive_groups for 'test'.",
        id="invalid-exclusive-group-table",
    ),
    pytest.param(
        (*OPT_IN, "executors.test=123"),
        "Invalid executor configuration for 'test'.",
        id="invalid-executor-definition",
    ),
    pytest.param(
        (*OPT_IN, "executors.bad={}"),
        "Executor 'bad' requires a string type.",
        id="missing-executor-type",
    ),
    pytest.param(
        (*OPT_IN, "executors.bad.type=123"),
        "Executor 'bad' requires a string type.",
        id="non-string-executor-type",
    ),
    pytest.param(
        (*OPT_IN, f"executors.{COORDINATOR}.type=custom"),
        "reserved for task generators",
        id="reserved-coordinator-name",
    ),
    pytest.param(
        (*OPT_IN, "executors.none.type=custom"),
        "Executor name 'none' is reserved.",
        id="reserved-none-name",
    ),
    pytest.param(
        (*OPT_IN, "executors.local.type=sequential"),
        "Sequential execution is standalone",
        id="named-sequential-executor",
    ),
    pytest.param(
        (*OPT_IN, "executors.local.type=custom", "default_executor=missing"),
        "Unknown default_executor 'missing'.",
        id="unknown-default-executor",
    ),
    pytest.param(
        (*OPT_IN, "executors.local.type=custom", "default_async_executor=missing"),
        "Unknown default_async_executor 'missing'.",
        id="unknown-default-async-executor",
    ),
    pytest.param(
        (*OPT_IN, "executors.default.type=custom"),
        "Set default_executor explicitly when naming an executor 'default'.",
        id="implicit-default-name-conflict",
    ),
    pytest.param(
        (
            *OPT_IN,
            "executors.local.type=custom",
            "default_executor=local",
            "exclusive_groups.other.fit.max_concurrent=1",
        ),
        "Invalid executor table in exclusive_groups for 'other'.",
        id="unknown-exclusive-group-executor",
    ),
    pytest.param(
        (*OPT_IN, "exclusive_groups.default.fit.max_concurrent=0"),
        "must be a positive integer.",
        id="zero-group-limit",
    ),
    pytest.param(
        (*OPT_IN, "exclusive_groups.default.fit.max_concurrent=-1"),
        "must be a positive integer.",
        id="negative-group-limit",
    ),
    pytest.param(
        (*OPT_IN, "exclusive_groups.default.fit.max_concurrent=1.5"),
        "must be a positive integer.",
        id="float-group-limit",
    ),
    pytest.param(
        (*OPT_IN, "exclusive_groups.default.fit.max_concurrent=true"),
        "must be a positive integer.",
        id="bool-group-limit",
    ),
    pytest.param(
        (*OPT_IN, "exclusive_groups.default.fit.limit=1"),
        "accepts only max_concurrent.",
        id="unknown-group-option",
    ),
    pytest.param(
        (*OPT_IN, "exclusive_groups.default.fit=2"),
        "accepts only max_concurrent.",
        id="non-table-group-options",
    ),
    pytest.param(
        ("experimental.execution-engine=1",),
        "experimental.execution-engine must be a boolean.",
        id="non-bool-experimental-flag",
    ),
    pytest.param(
        ("experimental.execution-engine=false", "executors.local.type=custom"),
        "Named executors require experimental.execution-engine = true.",
        id="executors-require-opt-in",
    ),
    pytest.param(
        (
            "experimental.execution-engine=false",
            "exclusive_groups.default.fit.max_concurrent=1",
        ),
        "exclusive_groups requires experimental.execution-engine = true.",
        id="groups-require-opt-in",
    ),
]


@pytest.mark.parametrize(("overrides", "message"), INVALID_CASES)
def test_invalid_execution_config_fails_validate_and_build(
    tmp_path, runner, overrides, message
):
    args = _override_args(overrides)

    validate = runner.invoke(cli, ["config", "validate", "--no-config", *args])
    assert validate.exit_code == ExitCode.CONFIGURATION_FAILED, validate.output
    assert " ".join(message.split()) in " ".join(validate.output.split())

    build = runner.invoke(
        cli,
        [
            "build",
            "--no-config",
            "--dry-run",
            *args,
            tmp_path.as_posix(),
        ],
    )
    assert build.exit_code == ExitCode.CONFIGURATION_FAILED, build.output
    assert " ".join(message.split()) in " ".join(build.output.split())


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param((), id="defaults"),
        pytest.param(("experimental.execution-engine=false",), id="disabled"),
        pytest.param(OPT_IN, id="enabled-implicit-default"),
        pytest.param((*OPT_IN, "executor=sequential"), id="explicit-sequential"),
        pytest.param((*OPT_IN, "default_executor=default"), id="default-reference"),
        pytest.param(
            (*OPT_IN, "default_async_executor=default"), id="async-default-reference"
        ),
        pytest.param(
            (*OPT_IN, "exclusive_groups.default.fit.max_concurrent=2"),
            id="implicit-default-group",
        ),
    ],
)
def test_valid_execution_config_accepted_by_validate_and_build(
    tmp_path, runner, overrides
):
    (tmp_path / "task_example.py").write_text(
        "def task_example():\n    pass\n", encoding="utf-8"
    )
    args = _override_args(overrides)

    validate = runner.invoke(cli, ["config", "validate", "--no-config", *args])
    assert validate.exit_code == 0, validate.output

    build = runner.invoke(
        cli,
        ["build", "--no-config", "--dry-run", *args, tmp_path.as_posix()],
    )
    assert build.exit_code == ExitCode.OK, build.output


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param(
            (
                *OPT_IN,
                "executors.worker.type=custom",
                "default_executor=worker",
                "default_async_executor=worker",
                "exclusive_groups.worker.fit.max_concurrent=2",
            ),
            id="named-only",
        ),
        pytest.param(
            (
                *OPT_IN,
                "executors.worker.type=custom",
                "exclusive_groups.default.fit.max_concurrent=2",
                "exclusive_groups.worker.fit.max_concurrent=1",
            ),
            id="named-with-implicit-default",
        ),
    ],
)
def test_valid_named_executor_config_accepted_by_validate_and_build(
    tmp_path, monkeypatch, runner, overrides
):
    plugin = _RegisterBackends()
    _register_plugin_for_cli(monkeypatch, plugin)
    (tmp_path / "task_example.py").write_text(
        "def task_example():\n    pass\n", encoding="utf-8"
    )
    args = _override_args(overrides)

    validate = runner.invoke(cli, ["config", "validate", "--no-config", *args])
    assert validate.exit_code == 0, validate.output
    assert plugin.registered == []
    assert _Backend.initialized == 0

    build = runner.invoke(
        cli,
        ["build", "--no-config", "--dry-run", *args, tmp_path.as_posix()],
    )
    assert build.exit_code == ExitCode.OK, build.output
    assert plugin.registered == ["custom", "threads"]


def test_config_validate_does_not_resolve_backends_or_write_project(
    tmp_path, monkeypatch, runner
):
    (tmp_path / "pyproject.toml").write_text(
        """
        [tool.pytask]
        default_executor = "local"

        [tool.pytask.experimental]
        execution-engine = true

        [tool.pytask.executors.local]
        type = "plugin_backend"
        n_workers = 2

        [tool.pytask.exclusive_groups.local.fit]
        max_concurrent = 2
        """,
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    def forbidden(*_args, **_kwargs):
        msg = "Configuration validation must not resolve executor backends."
        raise AssertionError(msg)

    monkeypatch.setattr(ExecutorRegistry, "resolve", forbidden)
    _Backend.initialized = 0

    result = runner.invoke(cli, ["config", "validate"])
    assert result.exit_code == 0, result.output
    assert _Backend.initialized == 0
    assert not (tmp_path / ".pytask").exists()


def test_validate_config_rejects_malformed_mapping_shapes():
    base = {"experimental": {"execution-engine": True}}

    with pytest.raises(TypeError, match="executors must be a table"):
        validate_config({**base, "executors": []})
    with pytest.raises(ValueError, match="Invalid executor configuration"):
        validate_config({**base, "executors": {"bad": 1}})
    with pytest.raises(TypeError, match="exclusive_groups must be a table"):
        validate_config({**base, "exclusive_groups": []})
