from __future__ import annotations

import enum

import click
import pytest

from pytask import EnumChoice
from pytask import cli


def test_choices_are_displayed_in_help_page(runner):
    result = runner.invoke(cli, ["build", "--help"])
    assert "[no|stdout|stderr|log|all]" in result.output
    assert "[fd|no|sys|tee-sys]" in result.output


def test_defaults_are_displayed(runner):
    result = runner.invoke(cli, ["build", "--help"])
    assert "[default: all]" in result.output
    assert "<object object at" not in result.output


@pytest.mark.parametrize("method", ["first", "second"])
def test_enum_choice(runner, method):
    class Method(enum.Enum):
        FIRST = "first"
        SECOND = "second"

    @click.command()
    @click.option("--method", type=EnumChoice(Method))
    def test(method):
        print(f"method={method}")  # noqa: T201

    result = runner.invoke(test, ["--method", method])

    assert result.exit_code == 0
    assert f"method=Method.{method.upper()}" in result.output


def test_enum_choice_error(runner):
    class Method(enum.Enum):
        FIRST = "first"
        SECOND = "second"

    @click.command()
    @click.option("--method", type=EnumChoice(Method))
    def test(): ...

    result = runner.invoke(test, ["--method", "third"])

    assert result.exit_code == 2
    assert "Invalid value for '--method': " in result.output
    assert "'third' is not one of 'first', 'second'." in result.output


def test_help_identifies_default_command(runner):
    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "build" in result.output
    assert "(default)" in result.output
    assert "Commands" in result.output
    assert "Options" in result.output
