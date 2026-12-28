from __future__ import annotations

import textwrap

import pytest

from _pytask.console import console
from pytask import ExitCode
from pytask import build
from pytask import cli


def test_show_markers(runner):
    result = runner.invoke(cli, ["markers"])

    assert all(
        marker in result.output
        for marker in (
            "filterwarnings(filter)",
            "persist",
            "skip(reason)",
            "skipif(condition, *,",
            "try_first",
            "try_last",
        )
    )


def test_compact_markers(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(console, "is_interactive", True)
    monkeypatch.setattr(console, "width", 32)
    config = tmp_path / "pyproject.toml"
    config.write_text(
        '[tool.pytask.ini_options.markers]\nslow = "This task runs for many minutes."'
    )
    result = runner.invoke(cli, ["markers", "-c", str(config)])
    assert result.exit_code == ExitCode.OK, result.output
    header, *entries = result.output.strip().split("\n\n")
    assert header.startswith("pytask ")
    assert header.endswith(f" · {len(entries)} markers")
    assert "\n" not in header
    lines = result.output.splitlines()
    assert "[link " not in result.output
    assert "skip(reason)" in result.output
    assert "skipif(condition, *, reason)" in result.output
    start = lines.index("slow")
    assert lines[start + 1].startswith("  This task")
    assert lines[start + 2].startswith("  ")


def test_markers_option(tmp_path, runner):
    toml = """
    [tool.pytask.ini_options.markers]
    a1 = "this is a webtest marker"
    a1some = "another marker"
    nodescription = ""
    """
    config_path = tmp_path.joinpath("pyproject.toml")
    config_path.write_text(textwrap.dedent(toml))

    result = runner.invoke(cli, ["markers", "-c", config_path.as_posix()])

    assert all(marker in result.output for marker in ("a1", "a1some", "nodescription"))


@pytest.mark.parametrize("marker_name", ["lkasd alksds", "1kasd"])
def test_marker_names(tmp_path, marker_name):
    toml = f"""
    [tool.pytask.ini_options.markers]
    markers = ['{marker_name}']
    """
    tmp_path.joinpath("pyproject.toml").write_text(textwrap.dedent(toml))
    session = build(paths=tmp_path, markers=True)
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED
