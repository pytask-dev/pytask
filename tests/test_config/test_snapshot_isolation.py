from __future__ import annotations

import importlib
import textwrap
from typing import TYPE_CHECKING

from pytask import ExitCode
from pytask import build
from pytask import hookimpl

if TYPE_CHECKING:
    import pytest


class MutatingLegacyPlugin:
    @hookimpl
    def pytask_parse_config(self, config):
        config["markers"]["old_hook"] = "leaked marker"
        config["ignore"].append("old_hook/*")
        config["task_files"].append("old_*.py")
        config["experimental"]["old_hook"] = True
        config.pop("pdb_cls", None)


def _register_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    build_module = importlib.import_module("_pytask.build")
    get_plugin_manager = build_module.get_plugin_manager

    def get_plugin_manager_with_plugin():
        pm = get_plugin_manager()
        pm.register(MutatingLegacyPlugin())
        return pm

    monkeypatch.setattr(
        build_module, "get_plugin_manager", get_plugin_manager_with_plugin
    )


def test_session_settings_snapshot_is_isolated_from_legacy_hooks(tmp_path, monkeypatch):
    _register_plugin(monkeypatch)
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        textwrap.dedent(
            """\
            [tool.pytask]
            task_files = ["jobs*.py"]
            pdbcls = "pdb:Pdb"

            [tool.pytask.experimental]
            execution-engine = true
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "jobs_one.py").write_text("def task_jobs_one(): pass\n")

    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK

    settings = session.settings
    assert settings is session.settings
    assert not hasattr(settings, "resolved")
    task_files = settings.get_config_value("task_files")
    assert task_files.value == ["jobs*.py"]
    assert task_files.origin.layer == "file"
    assert str(pyproject) in task_files.origin.ref
    assert [origin.layer for origin in task_files.shadowed] == ["default"]
    assert settings.get_value("task_files") == ["jobs*.py"]

    executors = settings.get_value("executors")
    assert isinstance(executors, dict)
    assert executors == {}
    assert settings.get_value("markers") == {}
    assert settings.get_value("ignore") == []
    assert settings.get_value("experimental") == {"execution-engine": True}
    assert settings.get_value("pdbcls") == "pdb:Pdb"

    # Mutating containers returned by the public snapshot must not mutate it.
    settings.get_value("task_files").append("mutated*.py")
    settings.get_value("markers")["mutated"] = "nope"
    settings.get_value("ignore").append("mutated/*")
    assert settings.get_value("task_files") == ["jobs*.py"]
    assert settings.get_value("markers") == {}
    assert settings.get_value("ignore") == []

    # A second invocation must not observe mutations from the first session.
    second = build(paths=tmp_path)
    assert second.exit_code == ExitCode.OK
    assert second.settings.get_value("task_files") == ["jobs*.py"]
    assert second.settings.get_value("markers") == {}
    assert second.settings.get_value("ignore") == []
    assert second.settings.get_value("pdbcls") == "pdb:Pdb"
    assert second.settings.get_value("experimental") == {"execution-engine": True}
    assert second.settings.get_value("executors") == {}


class NestedLegacyPlugin:
    @hookimpl
    def pytask_config_schema(self, schema):
        schema.for_plugin("nested").add_option(
            "payload",
            type=dict,
            default={"outer": {"inner": []}},
            aliases=("payload",),
        )
        schema.for_plugin("nested").add_option(
            "removable",
            type=str,
            default="default",
            aliases=("removable_alias",),
        )

    @hookimpl
    def pytask_parse_config(self, config):
        config["payload"]["outer"]["inner"].append("old-hook")
        config.pop("removable_alias")


def test_legacy_nested_mutations_and_deleted_alias_stay_out_of_snapshot(
    tmp_path, monkeypatch
):
    build_module = importlib.import_module("_pytask.build")
    get_plugin_manager = build_module.get_plugin_manager

    def get_plugin_manager_with_plugin():
        pm = get_plugin_manager()
        pm.register(NestedLegacyPlugin())
        return pm

    monkeypatch.setattr(
        build_module, "get_plugin_manager", get_plugin_manager_with_plugin
    )
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        textwrap.dedent(
            """\
            [tool.pytask.plugins.nested.payload.outer]
            inner = ["from-file"]

            [tool.pytask.plugins.nested]
            removable = "set"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "task_one.py").write_text("def task_one(): pass\n")

    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert session.config["payload"]["outer"]["inner"] == ["from-file", "old-hook"]
    assert "removable" not in session.config

    settings = session.settings
    payload = settings.get_config_value("payload")
    assert payload.value == {"outer": {"inner": ["from-file"]}}
    assert payload.origin.layer == "file"
    assert str(pyproject) in payload.origin.ref
    assert [origin.layer for origin in payload.shadowed] == ["default"]
    removable = settings.get_config_value("removable_alias")
    assert removable.key == "plugins.nested.removable"
    assert removable.value == "set"
    assert removable.origin.layer == "file"
    assert removable.shadowed[0].layer == "default"


def test_stop_after_first_failure_precedence_keeps_original_snapshot(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        textwrap.dedent(
            """\
            [tool.pytask]
            stop_after_first_failure = true
            max_failures = 5
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "task_one.py").write_text("def task_one(): pass\n")

    session = build(paths=tmp_path)
    assert session.exit_code == ExitCode.OK
    assert session.config["max_failures"] == 1
    assert session.settings.get_value("max_failures") == 5
    assert session.settings.get_config_value("max_failures").origin.layer == "file"
    assert session.settings.get_value("stop_after_first_failure") is True

    explicit = build(paths=tmp_path, max_failures=5)
    assert explicit.exit_code == ExitCode.OK
    assert explicit.config["max_failures"] == 5
    assert explicit.settings.get_config_value("max_failures").origin.layer == (
        "programmatic"
    )
