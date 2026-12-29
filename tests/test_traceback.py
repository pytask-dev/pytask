from __future__ import annotations

import re
import textwrap

import pytest
from rich.traceback import Traceback as RichTraceback

from _pytask.console import render_to_string
from pytask import ExitCode
from pytask import Traceback
from pytask import cli
from pytask import console


@pytest.mark.parametrize(
    ("value", "exception", "is_hidden"),
    [
        ("True", "Exception", True),
        ("False", "Exception", False),
        ("lambda exc_info: True", "Exception", True),
        ("lambda exc_info: False", "Exception", False),
        ("lambda exc_info: isinstance(exc_info[1], ValueError)", "ValueError", True),
        ("lambda exc_info: isinstance(exc_info[1], ValueError)", "TypeError", False),
    ],
)
def test_hide_traceback_from_error_report(
    runner, tmp_path, value, exception, is_hidden
):
    source = f"""
    def task_main():
        a = "This variable should not be shown."
        __tracebackhide__ = {value}


        helper()


    def helper():
        raise {exception}
    """
    tmp_path.joinpath("task_main.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix(), "--show-locals"])

    assert result.exit_code == ExitCode.FAILED
    assert ("This variable should not be shown." in result.output) is not is_hidden


def test_render_traceback_with_string_traceback():
    traceback = Traceback((Exception, Exception("Help"), "String traceback."))
    rendered = render_to_string(traceback, console)
    assert "String traceback." in rendered


def test_render_extracted_rich_trace():
    try:
        msg = "worker failure"
        raise ValueError(msg)  # noqa: TRY301
    except ValueError as exc:
        trace = RichTraceback.extract(type(exc), exc, exc.__traceback__)
        traceback = Traceback((type(exc), exc, trace))

    rendered = render_to_string(traceback, console)
    assert "ValueError: worker failure" in rendered
    assert "test_render_extracted_rich_trace" in rendered


@pytest.mark.parametrize("show_locals", [False, True])
def test_extract_filters_hidden_frames_and_respects_show_locals(show_locals):
    def fail():
        local_marker = "worker failure"
        raise ValueError(local_marker)

    def hidden():
        __tracebackhide__ = True
        try:
            fail()
        except ValueError as exc:
            return Traceback(
                (type(exc), exc, exc.__traceback__), show_locals=show_locals
            ).extract()

    trace = hidden()

    assert trace is not None
    frames = trace.stacks[0].frames
    assert [frame.name for frame in frames] == ["fail"]
    assert (frames[0].locals is not None) is show_locals


def test_passing_show_locals():
    traceback = Traceback(
        (Exception, Exception("Help"), "String traceback."),
        show_locals=True,
    )
    assert traceback.show_locals is True
    # Also tests that the class variable has been reset.
    assert traceback._show_locals is False


def test_render_traceback_preserves_implicit_exception_context():
    def raise_inner():
        msg = "inner"
        raise ValueError(msg)

    def raise_with_context():
        try:
            raise_inner()
        except ValueError:
            msg = "outer"
            raise RuntimeError(msg)  # noqa: B904

    with pytest.raises(RuntimeError) as exc_info:
        raise_with_context()

    exc = exc_info.value
    assert exc.__context__ is not None
    assert not exc.__suppress_context__

    render_to_string(Traceback((type(exc), exc, exc.__traceback__)), console)

    assert exc.__context__ is not None
    assert not exc.__suppress_context__


@pytest.mark.parametrize("mode", ["auto", "long", "short", "line", "native", "no"])
def test_tb_modes(runner, tmp_path, mode, monkeypatch):
    monkeypatch.setattr(console, "width", 240)
    source = """
    def task_outer():
        # outer context
        helper()


    def helper():
        # intermediate context
        inner()


    def inner():
        # inner context
        print("diagnostic")
        raise ValueError("broken")
    """
    (tmp_path / "task_tb.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [str(tmp_path), f"--tb={mode}"])
    assert result.exit_code == ExitCode.FAILED, result.output
    output = result.output
    assert ("ValueError: broken" in output) is (mode != "no")
    assert ("Captured stdout" in output) is (mode not in {"line", "no"})
    assert ("# outer context" in output) is (mode in {"auto", "long"})
    assert ("# intermediate context" in output) is (mode == "long")
    assert ("# inner context" in output) is (mode in {"auto", "long"})
    # Rich can wrap paths and function names across panel borders.
    normalized = re.sub(r"[\s│]+", "", output)
    assert ("inhelper" in normalized) is (mode not in {"line", "no"})
    if mode == "line":
        assert "task_tb.py::task_outer - ValueError: broken" in output
    if mode == "native":
        assert "File" in output
        assert ", line " in output
        assert "Traceback (most recent call last):" in output


@pytest.mark.parametrize("width", [40, 80])
def test_tb_line_reserves_space_for_error(runner, tmp_path, monkeypatch, width):
    monkeypatch.setattr(console, "width", width)
    (tmp_path / "task_estimate_regression_coefficients.py").write_text(
        "def task_bootstrap_standard_errors_by_region(): raise ValueError('bad input')"
    )
    result = runner.invoke(cli, [str(tmp_path), "--tb=line"])
    assert result.exit_code == ExitCode.FAILED
    line = next(line for line in result.output.splitlines() if "ValueError" in line)
    assert line.startswith("…")
    assert line.endswith("region - ValueError: bad input")
    assert len(line) <= width


@pytest.mark.parametrize("width", [80, 160])
def test_tb_line_only_shows_first_nonempty_line(runner, tmp_path, monkeypatch, width):
    monkeypatch.setattr(console, "width", width)
    (tmp_path / "task_tb.py").write_text(
        r"def task_run(): raise RuntimeError('\n  \nscript.r failed with exit code 1."
        r"\n\nCommand:\nRscript script.r')"
    )
    result = runner.invoke(cli, [str(tmp_path), "--tb=line"])
    assert result.exit_code == ExitCode.FAILED
    line = next(line for line in result.output.splitlines() if "RuntimeError" in line)
    assert line.endswith("RuntimeError: script.r failed with exit code 1.")
    assert "Command" not in result.output
    assert "Rscript" not in result.output


def test_tb_auto_is_default(runner, tmp_path, monkeypatch):
    monkeypatch.setattr(console, "width", 240)
    (tmp_path / "task_tb.py").write_text(
        """def task_outer():
    helper()


def helper():
    # intermediate context
    inner()

def inner():
    raise ValueError("broken")
"""
    )
    result = runner.invoke(cli, [str(tmp_path)])
    assert result.exit_code == ExitCode.FAILED
    assert "inhelper" in re.sub(r"[\s│]+", "", result.output)
    assert "# intermediate context" not in result.output


@pytest.mark.parametrize("mode", ["auto", "short"])
def test_tb_nested_group(runner, tmp_path, mode):
    source = """
    def task_validate():
        errors = [ValueError("age"), TypeError("income")]
        raise ExceptionGroup("survey", [
            ExceptionGroup("columns", errors), KeyError("ids")
        ])
    """
    (tmp_path / "task_data.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [str(tmp_path), "--tb", mode])
    assert result.exit_code == ExitCode.FAILED
    assert "ValueError: age" in result.output
    assert "TypeError: income" in result.output
    assert "KeyError: 'ids'" in result.output
    assert "Sub-exception #" not in result.output


@pytest.mark.parametrize("mode", ["auto", "long", "short", "native"])
def test_tb_worker_trace(mode):
    try:
        msg = "remote failure"
        raise ValueError(msg)  # noqa: TRY301
    except ValueError as exc:
        trace = RichTraceback.extract(type(exc), exc, exc.__traceback__)
        info = (type(exc), exc, trace)
    output = render_to_string(Traceback(info, mode=mode), console)
    assert "remote failure" in output
    assert "test_tb_worker_trace" in output
    legacy = Traceback((ValueError, ValueError(), "worker text"), mode=mode)
    assert "worker text" in render_to_string(legacy, console)


def test_tb_config_and_override(tmp_path, runner):
    (tmp_path / "task_tb.py").write_text("def task_bad(): raise ValueError('bad')")
    (tmp_path / "pyproject.toml").write_text('[tool.pytask.ini_options]\ntb = "line"\n')
    result = runner.invoke(cli, [str(tmp_path)])
    assert "task_tb.py::task_bad - ValueError: bad" in result.output
    result = runner.invoke(cli, [str(tmp_path), "--tb=long"])
    assert "Traceback" in result.output
    result = runner.invoke(
        cli, [str(tmp_path), "--show-no-traceback", "--show-errors-immediately"]
    )
    assert "ValueError" not in result.output
