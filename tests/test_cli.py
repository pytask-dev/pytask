from __future__ import annotations

import os
import subprocess
import textwrap

import pytest

from pytask import ExitCode
from pytask import __version__
from pytask import cli
from tests.conftest import run_in_subprocess


def test_version_option():
    result = run_in_subprocess(("pytask", "--version"))
    assert "pytask, version " + __version__ in result.stdout


@pytest.mark.parametrize("help_option", ["-h", "--help"])
@pytest.mark.parametrize(
    "commands",
    [
        (),
        ("build",),
        ("clean",),
        ("collect",),
        ("dag",),
        ("markers",),
        ("profile",),
    ],
)
def test_help_pages(runner, commands, help_option):
    result = runner.invoke(cli, [*commands, help_option])
    assert result.exit_code == ExitCode.OK


def test_help_texts_are_modified_by_config(runner, tmp_path):
    tmp_path.joinpath("pyproject.toml").write_text(
        '[tool.pytask.ini_options]\nshow_capture = "stdout"'
    )

    result = runner.invoke(
        cli,
        ["build", "--help", "--config", tmp_path.joinpath("pyproject.toml").as_posix()],
    )

    assert "[default: stdout]" in result.output


def test_help_texts_are_modified_by_logging_config(runner, tmp_path):
    tmp_path.joinpath("pyproject.toml").write_text(
        '[tool.pytask.ini_options]\nlog_level = "INFO"'
    )

    result = runner.invoke(
        cli,
        ["build", "--help", "--config", tmp_path.joinpath("pyproject.toml").as_posix()],
    )

    assert "[default: INFO]" in result.output


@pytest.mark.parametrize(
    "command",
    [
        ("--help",),
        ("build",),
        ("build", "-s"),
        ("build", "--explain"),
        ("clean",),
        ("collect", "--nodes"),
        ("lock", "reset", "--help"),
        ("profile",),
    ],
)
@pytest.mark.parametrize("encoding", ["ascii", "cp1252"])
def test_commands_work_if_output_is_not_encoded_in_utf_8(tmp_path, command, encoding):
    """Output is often encoded in cp1252 if it is redirected on Windows."""
    source = """
    from pathlib import Path

    def task_example(produces=Path("out.txt")):
        produces.touch()
    """
    tmp_path.joinpath("pyproject.toml").write_text("[tool.pytask.ini_options]")
    tmp_path.joinpath("task_module.py").write_text(
        textwrap.dedent(source), encoding="utf-8"
    )

    result = subprocess.run(
        ("pytask", *command),
        cwd=tmp_path,
        check=False,
        capture_output=True,
        env=os.environ | {"PYTHONIOENCODING": encoding},
    )

    assert result.returncode == ExitCode.OK, result.stdout.decode(encoding)
    assert result.stderr == b""
    assert result.stdout.isascii()
    if command == ("build",):
        assert tmp_path.joinpath("pytask.lock").exists()
        assert b"-----" in result.stdout


@pytest.mark.parametrize("width", [80, 120])
def test_build_help_wraps_paired_options(tmp_path, width):
    """Keep both option names readable without a Unicode ellipsis."""
    result = subprocess.run(
        ("pytask", "build", "--help"),
        cwd=tmp_path,
        check=False,
        capture_output=True,
        env=os.environ | {"PYTHONIOENCODING": "ascii", "COLUMNS": str(width)},
    )

    assert result.returncode == ExitCode.OK, result.stderr
    lines = result.stdout.decode("ascii").splitlines()
    index = next(i for i, line in enumerate(lines) if "--show-traceback /" in line)
    if width == 80:
        assert "--show-no-traceback" in lines[index + 1]
    else:
        assert "--show-traceback / --show-no-traceback" in lines[index]
