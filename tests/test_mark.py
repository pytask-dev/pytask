from __future__ import annotations

import sys
import textwrap

import pytest

import pytask
from pytask import ExitCode
from pytask import MarkGenerator
from pytask import build
from pytask import cli


@pytest.mark.parametrize("attribute", ["hookimpl", "mark"])
def test_mark_exists_in_pytask_namespace(attribute):
    assert attribute in sys.modules["pytask"].__all__


def test_pytask_mark_notcallable() -> None:
    mark = MarkGenerator()
    with pytest.raises(TypeError):
        mark()  # type: ignore[call-non-callable]


@pytest.mark.filterwarnings("ignore:Unknown pytask.mark.foo")
def test_mark_with_param():
    def some_function():  # pragma: no cover
        pass

    class SomeClass:
        pass

    assert pytask.mark.foo(some_function) is some_function
    marked_with_args = pytask.mark.foo.with_args(some_function)
    assert marked_with_args is not some_function

    assert pytask.mark.foo(SomeClass) is SomeClass
    assert pytask.mark.foo.with_args(SomeClass) is not SomeClass


def test_pytask_mark_name_starts_with_underscore():
    mark = MarkGenerator()
    with pytest.raises(AttributeError):
        _ = mark._some_name


def test_markers_command(tmp_path, runner):
    toml = """
    [tool.pytask.ini_options]
    markers = ["a1", "a2", "nodescription"]
    """
    config_path = tmp_path.joinpath("pyproject.toml")
    config_path.write_text(textwrap.dedent(toml))

    result = runner.invoke(cli, ["markers", "-c", config_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    for out in ("pytask.mark.a1", "pytask.mark.a2", "pytask.mark.nodescription"):
        assert out in result.output


def test_ini_markers_whitespace(runner, tmp_path):
    tmp_path.joinpath("pyproject.toml").write_text(
        "[tool.pytask.ini_options]\nmarkers = {'a1 ' = 'this is a whitespace marker'}"
    )
    source = """
    import pytask
    @pytask.mark.a1
    def task_markers():
        assert True
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output


@pytest.mark.filterwarnings("ignore:Unknown pytask.mark.")
@pytest.mark.parametrize(
    ("expr", "expected_passed"),
    [
        ("xyz", ["task_one"]),
        ("(((  xyz))  )", ["task_one"]),
        ("not not xyz", ["task_one"]),
        ("xyz and xyz2", []),
        ("xyz2", ["task_two"]),
        ("xyz or xyz2", ["task_one", "task_two"]),
    ],
)
def test_mark_option(tmp_path, expr: str, expected_passed: str) -> None:
    tmp_path.joinpath("task_module.py").write_text(
        textwrap.dedent(
            """
            import pytask
            @pytask.mark.xyz
            def task_one():
                pass
            @pytask.mark.xyz2
            def task_two():
                pass
            """
        )
    )
    session = build(paths=tmp_path, marker_expression=expr)

    tasks_that_run = [
        report.task.name.rsplit("::")[1]
        for report in session.execution_reports
        if not report.exc_info
    ]
    assert set(tasks_that_run) == set(expected_passed)


@pytest.mark.filterwarnings("ignore:Unknown pytask.mark.backend")
@pytest.mark.parametrize(
    ("expr", "expected_passed"),
    [
        ("backend", ["task_one", "task_two", "task_three"]),
        ('backend(name="duckdb")', ["task_one", "task_three"]),
        ('backend(name="duckdb", version=2)', ["task_one"]),
        ("backend(active=False)", ["task_two"]),
        ("backend(optional=None)", ["task_one"]),
        ("backend(version=-1)", ["task_two"]),
        ('backend(name="missing")', []),
        (
            'backend(name="duckdb") and not backend(version=1)',
            ["task_one"],
        ),
    ],
)
def test_mark_option_with_keyword_arguments(
    tmp_path, expr: str, expected_passed: list[str]
) -> None:
    tmp_path.joinpath("task_module.py").write_text(
        textwrap.dedent(
            """
            import pytask

            @pytask.mark.backend(
                name="duckdb", version=2, active=True, optional=None
            )
            def task_one(): ...

            @pytask.mark.backend(name="pandas", version=-1, active=False)
            def task_two(): ...

            @pytask.mark.backend(name="sqlite", version=1)
            @pytask.mark.backend(name="duckdb", version=1)
            def task_three(): ...
            """
        )
    )

    session = build(paths=tmp_path, marker_expression=expr)

    tasks_that_run = [
        report.task.name.rsplit("::")[1]
        for report in session.execution_reports
        if not report.exc_info
    ]
    assert set(tasks_that_run) == set(expected_passed)


def test_keyword_option_rejects_call_parameters(tmp_path, capsys) -> None:
    tmp_path.joinpath("task_module.py").write_text("def task_example(): ...")

    session = build(paths=tmp_path, expression="task_example(value=1)")

    assert session.exit_code == ExitCode.DAG_FAILED
    assert (
        "Keyword expressions do not support call parameters." in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    ("expr", "expected_passed"),
    [
        ("interface", ["task_interface"]),
        ("not interface", ["task_nointer", "task_pass", "task_no_1", "task_no_2"]),
        ("pass", ["task_pass"]),
        ("not pass", ["task_interface", "task_nointer", "task_no_1", "task_no_2"]),
        (
            "not not not (pass)",
            ["task_interface", "task_nointer", "task_no_1", "task_no_2"],
        ),
        ("no_1 or no_2", ["task_no_1", "task_no_2"]),
        ("not (no_1 or no_2)", ["task_interface", "task_nointer", "task_pass"]),
    ],
)
def test_keyword_option_custom(tmp_path, expr: str, expected_passed: str) -> None:
    tmp_path.joinpath("task_module.py").write_text(
        textwrap.dedent(
            """
            def task_interface():
                pass
            def task_nointer():
                pass
            def task_pass():
                pass
            def task_no_1():
                pass
            def task_no_2():
                pass
            """
        )
    )
    session = build(paths=tmp_path, expression=expr)
    assert session.exit_code == ExitCode.OK

    tasks_that_run = [
        report.task.name.rsplit("::")[1]
        for report in session.execution_reports
        if not report.exc_info
    ]
    assert set(tasks_that_run) == set(expected_passed)


@pytest.mark.parametrize(
    ("expr", "expected_passed"),
    [
        ("arg0", ["task_func[arg0]"]),
        ("1.3", ["task_func[1.3]"]),
        ("2-3", ["task_func[2-3]"]),
    ],
)
def test_keyword_option_parametrize(tmp_path, expr: str, expected_passed: str) -> None:
    source = """
    from pytask import task

    for arg in [None, 1.3, "2-3"]:

        @task
        def task_func(arg=arg):
            pass
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    session = build(paths=tmp_path, expression=expr)
    assert session.exit_code == ExitCode.OK

    tasks_that_run = [
        report.task.name.rsplit("::")[1]
        for report in session.execution_reports
        if not report.exc_info
    ]
    assert set(tasks_that_run) == set(expected_passed)


@pytest.mark.parametrize(
    ("expr", "expected_error"),
    [
        (
            "foo or",
            (
                "at column 7: expected not OR left parenthesis OR "
                "identifier; got end of input"
            ),
        ),
        (
            "foo or or",
            "at column 8: expected not OR left parenthesis OR identifier; got or",
        ),
        (
            "(foo",
            "at column 5: expected right parenthesis; got end of input",
        ),
        (
            "foo bar",
            "at column 5: expected end of input; got identifier",
        ),
        (
            "or or",
            "at column 1: expected not OR left parenthesis OR identifier; got or",
        ),
        (
            "not or",
            "at column 5: expected not OR left parenthesis OR identifier; got or",
        ),
    ],
)
@pytest.mark.parametrize("option", ["expression", "marker_expression"])
def test_keyword_option_wrong_arguments(
    tmp_path, capsys, option: str, expr: str, expected_error: str
) -> None:
    tmp_path.joinpath("task_module.py").write_text(
        textwrap.dedent("def task_func(arg): pass")
    )
    session = build(paths=tmp_path, **{option: expr})  # type: ignore[arg-type]
    assert session.exit_code == ExitCode.DAG_FAILED

    captured = capsys.readouterr()
    assert expected_error in captured.out.replace(
        "\n", " "
    ) or expected_error in captured.out.replace("\n", "")


def test_configuration_failed(runner, tmp_path):
    result = runner.invoke(
        cli, ["markers", "-c", tmp_path.joinpath("non_existent_path").as_posix()]
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED


def test_selecting_task_with_keyword_should_run_predecessor(runner, tmp_path):
    source = """
    from pathlib import Path

    def task_first(produces=Path("first.txt")):
        produces.touch()

    def task_second(path=Path("first.txt")): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix(), "-k", "second"])

    assert result.exit_code == ExitCode.OK
    assert "2  Succeeded" in result.output


def test_selecting_task_with_marker_should_run_predecessor(runner, tmp_path):
    source = """
    import pytask
    from pathlib import Path

    def task_first(produces=Path("first.txt")):
        produces.touch()

    @pytask.mark.wip
    def task_second(path=Path("first.txt")): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix(), "-m", "wip"])

    assert result.exit_code == ExitCode.OK
    assert "2  Succeeded" in result.output
    assert "Warnings" in result.output


@pytest.mark.parametrize("expression", ["LEFT", "left/task_data.py::task_write"])
def test_keyword_matches_project_relative_path(runner, tmp_path, expression):
    (tmp_path / "pyproject.toml").write_text("[tool.pytask.ini_options]")
    (tmp_path / "left").mkdir()
    (tmp_path / "left/task_data.py").write_text("""
from pathlib import Path
def task_write(produces=Path("out")):
    produces.touch()
""")
    (tmp_path / "task_other.py").write_text("def task_other(): raise AssertionError")
    result = runner.invoke(cli, ["-k", expression, str(tmp_path)])
    assert result.exit_code == ExitCode.OK, result.output
    assert (tmp_path / "left/out").exists()


def test_selecting_task_with_keyword_ignores_other_task(runner, tmp_path):
    source = """
    from pathlib import Path

    def task_first(path=Path("first.txt")): ...

    def task_second(): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix(), "-k", "second"])

    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output
    assert "1  Skipped" in result.output


def test_selecting_task_with_marker_ignores_other_task(runner, tmp_path):
    source = """
    import pytask
    from pathlib import Path

    def task_first(path=Path("first.txt")): ...

    @pytask.mark.wip
    def task_second(): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix(), "-m", "wip"])

    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output
    assert "1  Skipped" in result.output
    assert "Warnings" in result.output


def test_selecting_task_with_unknown_marker_raises_warning(runner, tmp_path):
    source = """
    import pytask

    @pytask.mark.wip
    def task_example(): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, [tmp_path.as_posix(), "-m", "wip"])

    assert result.exit_code == ExitCode.OK
    assert "1  Succeeded" in result.output
    assert "Warnings" in result.output


def test_different_mark_import(runner, tmp_path):
    source = """
    from pytask import mark

    @mark.skip
    def task_write_text(): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK
    assert "Skipped" in result.output


def test_error_with_unknown_marker_and_strict(runner, tmp_path):
    source = """
    from pytask import mark

    @mark.unknown
    def task_write_text(): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix(), "--strict-markers"])
    assert result.exit_code == ExitCode.COLLECTION_FAILED
    assert "Unknown pytask.mark.unknown" in result.output


@pytest.mark.parametrize(
    ("marker_expression", "strict_markers", "expected_exit_code"),
    [
        ("registered", True, ExitCode.OK),
        ("unknown", False, ExitCode.OK),
        ("unknown", True, ExitCode.DAG_FAILED),
        ("unknown(value=1)", True, ExitCode.DAG_FAILED),
    ],
)
def test_strict_markers_validate_marker_expression(
    runner,
    tmp_path,
    marker_expression: str,
    strict_markers: bool,
    expected_exit_code: ExitCode,
) -> None:
    tmp_path.joinpath("pyproject.toml").write_text(
        "[tool.pytask.ini_options]\nmarkers = {'registered' = 'A registered marker.'}"
    )
    tmp_path.joinpath("task_module.py").write_text(
        textwrap.dedent(
            """
            import pytask

            @pytask.mark.registered
            def task_example(): ...
            """
        )
    )
    args = [tmp_path.as_posix(), "-m", marker_expression]
    if strict_markers:
        args.append("--strict-markers")

    result = runner.invoke(cli, args)

    assert result.exit_code == expected_exit_code
    if strict_markers and marker_expression.startswith("unknown"):
        assert "Unknown marker(s) in '-m' expression: unknown" in result.output


@pytest.mark.filterwarnings("ignore:Unknown pytask\\.mark\\.foo")
def test_strict_markers_do_not_leak_after_unconfigure(runner, tmp_path):
    source = """
    from pytask import mark

    @mark.unknown
    def task_write_text(): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix(), "--strict-markers"])
    assert result.exit_code == ExitCode.COLLECTION_FAILED

    # If the strict config leaked through MARK_GEN.config, this unknown marker would
    # raise instead of warning and returning a MarkDecorator.
    md = pytask.mark.foo(1, "2", three=3)

    assert md.name == "foo"
    assert md.args == (1, "2")
    assert md.kwargs == {"three": 3}


@pytest.mark.parametrize("name", ["parametrize", "depends_on", "produces", "task"])
def test_error_with_deprecated_markers(runner, tmp_path, name):
    source = f"""
    from pytask import mark

    @mark.{name}
    def task_write_text(): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.COLLECTION_FAILED
    assert f"@pytask.mark.{name}" in result.output


def test_error_with_d(runner, tmp_path):
    source = """
    from pytask import mark

    @mark.parametrize
    def task_write_text(): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, [tmp_path.as_posix()])
    assert result.exit_code == ExitCode.COLLECTION_FAILED
    assert "@pytask.mark.parametrize" in result.output
