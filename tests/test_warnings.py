from __future__ import annotations

import importlib
import sys
import textwrap
import warnings
from types import SimpleNamespace
from typing import Any

import pytest
from rich.console import Console

from _pytask.console import console
from _pytask.pluginmanager import hookimpl
from _pytask.warnings import _WarningsRenderable
from _pytask.warnings_utils import WarningReport
from _pytask.warnings_utils import _resolve_warning_category
from pytask import ExitCode
from pytask import build
from pytask import cli
from tests.conftest import run_in_subprocess


def _register_plugin_for_build(monkeypatch: pytest.MonkeyPatch, plugin: object) -> None:
    """Add a plugin to the fresh plugin manager created by ``build``."""
    build_module = importlib.import_module("_pytask.build")
    get_plugin_manager = build_module.get_plugin_manager

    def get_plugin_manager_with_plugin():
        plugin_manager = get_plugin_manager()
        plugin_manager.register(plugin)
        return plugin_manager

    monkeypatch.setattr(
        build_module, "get_plugin_manager", get_plugin_manager_with_plugin
    )


def test_resolve_warning_category_uses_import_module(monkeypatch):
    class CustomWarning(Warning):
        pass

    module = SimpleNamespace(CustomWarning=CustomWarning)
    imported = []

    def import_module(name):
        imported.append(name)
        return module

    monkeypatch.setattr("importlib.import_module", import_module)

    result = _resolve_warning_category("package.warnings.CustomWarning")

    assert imported == ["package.warnings"]
    assert result is CustomWarning


@pytest.mark.parametrize(
    "disable_warnings",
    [pytest.param(True, marks=pytest.mark.filterwarnings("ignore:warning!!!")), False],
)
def test_disable_warnings_cli(tmp_path, runner, disable_warnings):
    source = """
    import warnings

    def task_example():
        warnings.warn("warning!!!")
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    flag = ["--disable-warnings"] if disable_warnings else []
    result = runner.invoke(cli, [tmp_path.as_posix(), *flag])

    assert result.exit_code == ExitCode.OK
    assert ("Warnings" in result.output) is not disable_warnings
    assert ("warning!!!" in result.output) is not disable_warnings


@pytest.mark.parametrize(
    "disable_warnings",
    [pytest.param(True, marks=pytest.mark.filterwarnings("ignore:warning!!!")), False],
)
def test_disable_warnings(tmp_path, disable_warnings):
    source = """
    import warnings

    def task_example():
        warnings.warn("warning!!!")
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path, disable_warnings=disable_warnings)

    assert session.exit_code == ExitCode.OK
    if disable_warnings:
        assert session.warnings == []
    else:
        assert len(session.warnings) == 1
        assert "warning!!!" in session.warnings[0].message


@pytest.mark.parametrize("add_marker", [False, True])
def test_disable_warnings_with_mark(tmp_path, runner, add_marker):
    decorator = "@pytask.mark.filterwarnings('ignore:warning!!!')" if add_marker else ""

    source = f"""
    import pytask
    import warnings

    {decorator}
    def task_example():
        warnings.warn("warning!!!")
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert ("Warnings" in result.output) is not add_marker
    assert ("warning!!!" in result.output) is not add_marker


@pytest.mark.parametrize(
    "disable_warnings",
    [pytest.param(True, marks=pytest.mark.filterwarnings("ignore:warning!!!")), False],
)
def test_disable_warnings_cli_collection(tmp_path, runner, disable_warnings):
    source = """
    import warnings

    warnings.warn("warning!!!")

    def task_example():
        ...
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    flag = ["--disable-warnings"] if disable_warnings else []
    result = runner.invoke(cli, [tmp_path.as_posix(), *flag])

    assert result.exit_code == ExitCode.OK
    assert ("Warnings" in result.output) is not disable_warnings
    assert ("warning!!!" in result.output) is not disable_warnings


@pytest.mark.parametrize("add_config", [False, True])
def test_disable_warnings_with_config(tmp_path, runner, add_config):
    if add_config:
        tmp_path.joinpath("pyproject.toml").write_text(
            "[tool.pytask.ini_options]\nfilterwarnings = ['ignore:warning!!!']"
        )

    source = """
    import warnings

    def task_example():
        warnings.warn("warning!!!")
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert ("Warnings" in result.output) is not add_config
    assert ("warning!!!" in result.output) is not add_config


@pytest.mark.parametrize("warning", ["DeprecationWarning", "PendingDeprecationWarning"])
def test_deprecation_warnings_are_not_captured(tmp_path, warning):
    path_to_warn_module = tmp_path.joinpath("warning.py")
    source = """
    import importlib.util
    import sys
    from pathlib import Path

    def task_example():
        spec = importlib.util.spec_from_file_location(
            "warning", Path(__file__).parent / "warning.py"
        )
        warning_module = importlib.util.module_from_spec(spec)
        sys.modules["warning"] = warning_module
        spec.loader.exec_module(warning_module)
        warning_module.warn_now()
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    warn_module = f"""
    import warnings

    def warn_now():
        warnings.warn("warning!!!", {warning})
    """
    path_to_warn_module.write_text(textwrap.dedent(warn_module))

    # Cannot use runner since then warnings are not ignored by default.
    result = run_in_subprocess((sys.executable, "-m", "pytask"), cwd=tmp_path)
    assert result.exit_code == ExitCode.OK
    assert "Warnings" not in result.stdout
    assert "warning!!!" not in result.stdout


def test_multiple_occurrences_of_warning_are_reduced(tmp_path, runner):
    source = """
    import warnings
    from pytask import task

    for i in range(10):

        @task
        def task_example():
            warnings.warn("warning!!!")
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert "Warnings" in result.output
    assert "warning!!!" in result.output
    # One occurrence is sometimes clipped.
    assert result.output.count("task_example") in (30, 31)


def test_collapsing_of_warnings(tmp_path, runner):
    source = """
    import warnings
    from pytask import task

    for i in range(6):

        @task
        def task_example():
            warnings.warn("Warning", category=UserWarning)
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "… in 1 more location" in result.output


def test_raise_error_when_filterwarnings_is_misspecified(tmp_path, runner):
    source = """
    import warnings
    import pytask

    @pytask.mark.filterwarnings(True)
    def task_example(): ...
    """
    tmp_path.joinpath("task_example.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.FAILED
    assert "arg is not a string" in result.output


def test_wrong_value_in_config_in_filterwarnings(tmp_path, runner):
    tmp_path.joinpath("pyproject.toml").write_text(
        "[tool.pytask.ini_options]\nfilterwarnings = true"
    )
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "'filterwarnings' must be a str, list[str] or None." in result.output


@pytest.mark.parametrize("hook_name", ["pytask_parse_config", "pytask_post_parse"])
@pytest.mark.parametrize("tryfirst", [True, False])
def test_filterwarnings_apply_to_configuration_hooks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    hook_name: str,
    tryfirst: bool,
) -> None:
    """Configured filters apply to early and regular configuration hooks."""

    def emit_warning(config: dict[str, Any]) -> None:  # noqa: ARG001
        warnings.warn("from configuration hook", UserWarning, stacklevel=1)

    plugin = SimpleNamespace()
    setattr(plugin, hook_name, hookimpl(tryfirst=tryfirst)(emit_warning))
    _register_plugin_for_build(monkeypatch, plugin)

    with warnings.catch_warnings(record=True) as records:
        warnings.simplefilter("always")
        session = build(
            paths=tmp_path,
            filterwarnings=["ignore::UserWarning"],
        )

    assert session.exit_code == ExitCode.OK
    assert not any(
        str(record.message) == "from configuration hook" for record in records
    )


def test_error_filter_applies_to_configuration_hooks(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """An error filter turns configuration warnings into configuration failures."""

    def emit_warning(config: dict[str, Any]) -> None:  # noqa: ARG001
        warnings.warn("from configuration hook", UserWarning, stacklevel=1)

    plugin = SimpleNamespace(pytask_post_parse=hookimpl(emit_warning))
    _register_plugin_for_build(monkeypatch, plugin)

    session = build(
        paths=tmp_path,
        filterwarnings=["error::UserWarning"],
    )

    assert session.exit_code == ExitCode.CONFIGURATION_FAILED


def test_duplicate_warnings_keep_literal_task_id():

    report = WarningReport(
        "UserWarning: [red]input[/red]", ("data.py", 5), "task_load[red]"
    )
    console = Console(width=80, color_system=None)
    with console.capture() as capture:
        console.print(_WarningsRenderable([report, report]))
    output = capture.get()
    assert "2 occurrences" in output
    assert output.count("task_load[red]") == 1
    assert output.count("[red]input[/red]") == 1


def test_compact_warning_source(tmp_path):
    path = tmp_path / "task_data.py"
    path.write_text("warn('duplicate')\n")
    report = WarningReport(
        f"{path}:1: UserWarning: duplicate\n  warn('duplicate')\n",
        (str(path), 1),
        "task_data.py::task_load",
    )
    console = Console(width=80, color_system=None)
    with console.capture() as capture:
        console.print(_WarningsRenderable([report, report], root=tmp_path))
    output = capture.get()
    assert "UserWarning \N{MULTIPLICATION SIGN}2  task_data.py:1 · task_load" in output
    assert output.count("warn('duplicate')") == 1
    assert "https://" not in output


@pytest.mark.parametrize("fail", [False, True])
def test_compact_warnings_before_summary(tmp_path, runner, monkeypatch, fail):
    monkeypatch.setattr(console, "is_interactive", True)
    source = "import warnings\ndef task_load():\n    warnings.warn('Duplicate rows')\n"
    if fail:
        source += "    raise ValueError('bad input')\n"
    (tmp_path / "task_data.py").write_text(source)
    result = runner.invoke(cli, [str(tmp_path)])
    assert result.exit_code == (1 if fail else 0), result.output
    outcome = "failed" if fail else "succeeded"
    assert result.output.count("Warnings ─") == 1
    assert result.output.index("Warnings ─") < result.output.index("UserWarning  ")
    assert f"1 {outcome} · 1 warning" in result.output.strip().splitlines()[-1]
    if not fail:
        assert "\n\n\nUserWarning" not in result.output
