from __future__ import annotations

import logging
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack as does_not_raise  # noqa: N813
from threading import Event
from typing import NamedTuple

import pytest

from _pytask.logging import LoggingManager
from _pytask.logging import _humanize_time
from _pytask.logging import pytask_log_session_footer
from _pytask.session import Session
from _pytask.terminal import _format_plugin_names_and_versions
from pytask import ExitCode
from pytask import TaskOutcome
from pytask import build
from pytask import cli
from tests.conftest import run_in_subprocess


class DummyDist(NamedTuple):
    project_name: str
    version: str


@pytest.mark.parametrize(
    ("plugins", "expected"),
    [
        ([(None, DummyDist("pytask-plugin", "0.0.1"))], ["plugin-0.0.1"]),
        ([(None, DummyDist("plugin", "1.0.0"))], ["plugin-1.0.0"]),
    ],
)
def test_format_plugin_names_and_versions(plugins, expected):
    assert _format_plugin_names_and_versions(plugins) == expected


@pytest.mark.parametrize(
    ("duration", "outcome", "expected"),
    [
        (
            1,
            TaskOutcome.FAIL,
            "────── Failed in 1 second ───────────",
        ),
        (
            10,
            TaskOutcome.SUCCESS,
            "────── Succeeded in 10 seconds ─────",
        ),
        (
            5401,
            TaskOutcome.SUCCESS,
            "─ Succeeded in 1 hour, 30 minutes ─",
        ),
        (
            125_000,
            TaskOutcome.FAIL,
            "─────── Failed in 1 day, 10 hours, 43 minutes ───────────",
        ),
    ],
)
def test_pytask_log_session_footer(capsys, duration, outcome, expected):
    pytask_log_session_footer(Session(), duration, outcome)
    captured = capsys.readouterr()
    assert expected in captured.out


@pytest.mark.parametrize(
    ("func", "expected_1", "expected_2"),
    [
        ("def task_func(): pass", "1  Succeeded", "1  Skipped because unchanged"),
        (
            "@pytask.mark.persist\n    def task_func(): pass",
            "1  Persisted",
            "1  Skipped because unchanged",
        ),
        ("@pytask.mark.skip\n    def task_func(): pass", "1  Skipped", "1  Skipped"),
        ("def task_func(): raise Exception", "1  Failed", "1  Failed"),
    ],
)
def test_logging_of_outcomes(tmp_path, runner, func, expected_1, expected_2):
    source = f"""
    import pytask

    {func}
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert expected_1 in result.output

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert expected_2 in result.output


def test_log_file_exports_logs(tmp_path, runner):
    source = """
    import logging

    logger = logging.getLogger(__name__)

    def task_example():
        logger.debug("filtered by default")
        logger.warning("hello from task")
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(
        cli,
        [
            tmp_path.as_posix(),
            "--log-file=build.log",
            "--log-format=%(levelname)s:%(message)s",
        ],
    )

    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("build.log").read_text() == "WARNING:hello from task\n"


def test_build_log_file_exports_logs(tmp_path):
    source = """
    import logging
    import sys
    from pytask import build

    logger = logging.getLogger(__name__)

    def task_example(produces="out.txt"):
        logger.warning("hello from task")
        return "done"

    if __name__ == "__main__":
        session = build(
            tasks=[task_example],
            force=True,
            log_file="build.log",
            log_format="%(levelname)s:%(message)s",
        )
        sys.exit(session.exit_code)
    """
    tmp_path.joinpath("workflow.py").write_text(textwrap.dedent(source))

    result = run_in_subprocess((sys.executable, "workflow.py"), cwd=tmp_path)

    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("build.log").read_text() == "WARNING:hello from task\n"


def test_log_cli_streams_logs(tmp_path):
    source = """
    import logging

    logger = logging.getLogger(__name__)

    def task_example():
        logger.info("hello from live log")
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = run_in_subprocess(
        (
            "pytask",
            tmp_path.as_posix(),
            "--log-cli",
            "--log-cli-level=INFO",
            "--log-cli-format=%(levelname)s:%(message)s",
        ),
        cwd=tmp_path,
    )

    assert result.exit_code == ExitCode.OK
    assert "INFO:hello from live log" in result.stdout


def test_build_log_cli_streams_logs(tmp_path):
    source = """
    import logging
    import sys
    from pathlib import Path
    from pytask import build

    logger = logging.getLogger(__name__)

    def task_example(produces=Path("out.txt")):
        logger.info("hello from live log")
        produces.write_text("done")

    if __name__ == "__main__":
        session = build(
            tasks=[task_example],
            force=True,
            log_cli=True,
            log_cli_level="INFO",
            log_cli_format="%(levelname)s:%(message)s",
        )
        sys.exit(session.exit_code)
    """
    tmp_path.joinpath("workflow.py").write_text(textwrap.dedent(source))

    result = run_in_subprocess((sys.executable, "workflow.py"), cwd=tmp_path)

    assert result.exit_code == ExitCode.OK
    assert "INFO:hello from live log" in result.stdout


def test_log_cli_level_from_config_does_not_enable_live_logging(tmp_path):
    source = """
    import logging

    logger = logging.getLogger(__name__)

    def task_example():
        logger.info("hello from live log")
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    tmp_path.joinpath("pyproject.toml").write_text(
        textwrap.dedent(
            """
            [tool.pytask.ini_options]
            log_cli = false
            log_cli_level = "INFO"
            log_cli_format = "%(levelname)s:%(message)s"
            """
        )
    )

    result = run_in_subprocess(("pytask", tmp_path.as_posix()), cwd=tmp_path)

    assert result.exit_code == ExitCode.OK
    assert "INFO:hello from live log" not in result.stdout


@pytest.mark.parametrize(
    ("destination_args", "expected_destination_output"),
    [
        (
            (
                "--log-cli",
                "--log-cli-level=INFO",
                "--log-cli-format=%(levelname)s:%(message)s",
            ),
            "INFO:hello from destination-specific log",
        ),
        (
            (
                "--log-file=build.log",
                "--log-file-level=INFO",
                "--log-file-format=%(levelname)s:%(message)s",
            ),
            None,
        ),
    ],
    ids=["live-log", "log-file"],
)
def test_destination_specific_levels_do_not_affect_failure_report(
    tmp_path, destination_args, expected_destination_output
):
    source = """
    import logging

    logger = logging.getLogger(__name__)

    def task_example():
        logger.info("hello from destination-specific log")
        raise Exception("boom")
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = run_in_subprocess(
        (
            "pytask",
            tmp_path.as_posix(),
            "--show-capture=log",
            *destination_args,
        ),
        cwd=tmp_path,
    )

    assert result.exit_code == ExitCode.FAILED
    assert "Captured log" not in result.stdout
    if expected_destination_output is not None:
        assert expected_destination_output in result.stdout
    else:
        assert (
            tmp_path.joinpath("build.log").read_text()
            == "INFO:hello from destination-specific log\n"
        )


@pytest.mark.parametrize(
    ("amount", "unit", "short_label", "expectation", "expected"),
    [
        (2.234, "seconds", True, does_not_raise(), [(2.23, "s")]),
        (173, "hours", True, does_not_raise(), [(7, "d"), (5, "h")]),
        (1, "hour", False, does_not_raise(), [(1, "hour")]),
        (
            17281,
            "seconds",
            False,
            does_not_raise(),
            [(4, "hours"), (48, "minutes"), (1, "second")],
        ),
        (1, "hour", True, does_not_raise(), [(1, "h")]),
        (
            1,
            "unknown_unit",
            False,
            pytest.raises(ValueError, match="The time unit"),
            None,
        ),
        (0.999, "seconds", False, does_not_raise(), [(1, "second")]),
        (1.254, "seconds", False, does_not_raise(), [(1.25, "seconds")]),
    ],
)
def test_humanize_time(amount, unit, short_label, expectation, expected):
    with expectation:
        result = _humanize_time(amount, unit, short_label)
        assert result == expected


@pytest.mark.parametrize("flag", ["--show-traceback", "--show-no-traceback"])
def test_show_traceback(runner, tmp_path, flag):
    source = "def task_raises(): raise Exception"
    tmp_path.joinpath("task_module.py").write_text(source)

    result = runner.invoke(cli, [tmp_path.as_posix(), flag])

    has_traceback = flag == "--show-traceback"

    assert result.exit_code == ExitCode.FAILED
    assert ("Task failures" in result.output) is has_traceback
    assert ("Traceback" in result.output) is has_traceback
    assert ("raise Exception" in result.output) is has_traceback


@pytest.mark.parametrize("fail", [False, True])
def test_bad_live_formatter_preserves_outcome(tmp_path, fail):
    (tmp_path / "task_bad_format.py").write_text(
        "import logging\ndef task_run():\n    logging.warning('kept')\n"
        + ("    raise ValueError('original')\n" if fail else "")
    )
    session = build(
        paths=tmp_path,
        experimental={"execution-engine": True},
        log_cli=True,
        log_cli_format="%(missing)s",
        log_file=tmp_path / "out.log",
        log_file_format="%(message)s",
    )
    assert session.exit_code == (ExitCode.FAILED if fail else ExitCode.OK)
    if fail:
        exc_info = session.execution_reports[0].exc_info
        assert exc_info is not None
        assert str(exc_info[1]) == "original"
    assert (tmp_path / "out.log").read_text().splitlines() == ["kept"]


def test_sequential_log_file_is_live(tmp_path):
    path = tmp_path / "live.log"
    (tmp_path / "task_live.py").write_text(
        "import logging\nfrom pathlib import Path\n"
        "def task_live():\n"
        "    logging.warning('before')\n"
        f"    assert Path({str(path)!r}).read_text().splitlines() == ['before']\n"
    )
    for _ in range(2):
        session = build(
            paths=tmp_path,
            force=True,
            experimental={"execution-engine": True},
            log_file=path,
            log_file_format="%(message)s",
            log_file_mode="w",
        )
        assert session.exit_code == ExitCode.OK
        assert path.read_text().splitlines() == ["before"]


def test_file_only_records_do_not_wake_coordinator(tmp_path):
    path = tmp_path / "session.log"
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    file = logging.FileHandler(path)
    file.setLevel(logging.DEBUG)
    try:
        manager = LoggingManager(
            formatter=logging.Formatter(),
            live_log_handler=console,
            log_cli_level=logging.WARNING,
            log_level=None,
            log_file_handler=file,
            log_file_level=logging.DEBUG,
        )
        notified = Event()
        with (
            manager.wake_on_log(notified.set),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            debug = logging.makeLogRecord({"levelno": logging.DEBUG, "msg": "detail"})
            pool.submit(manager.emit, debug).result()
            assert path.read_text().strip() == "detail"
            assert not notified.is_set()

            warning = logging.makeLogRecord(
                {"levelno": logging.WARNING, "msg": "alert"}
            )
            pool.submit(manager.emit, warning).result()
            assert notified.is_set()
            notified.clear()
            pool.submit(manager.emit, warning).result()
            assert not notified.is_set()
            manager.drain(limit=1)
            assert notified.is_set()
            notified.clear()
            manager.drain(limit=1)
            assert not notified.is_set()
    finally:
        file.close()
