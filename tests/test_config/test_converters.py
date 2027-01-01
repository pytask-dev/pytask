from __future__ import annotations

from typing import Any

import click
import pytest

from _pytask.config.resolver import resolve_config
from _pytask.config.runtime import ConfigInvocation
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from _pytask.config.schema import Origin
from _pytask.config.schema import ValidationIssue
from _pytask.exceptions import ConfigurationError


def _resolve(schema: ConfigSchema, tmp_path, **kwargs):
    return resolve_config(
        schema,
        ConfigInvocation("build", root=tmp_path, fallback_paths=[tmp_path], **kwargs),
    )


def _schema_with(option: Option[Any]) -> ConfigSchema:
    schema = ConfigSchema()
    schema.register(option)
    return schema


@pytest.mark.parametrize("invalid", ["false", "true", 1, None])
def test_strict_boolean(tmp_path, invalid):
    schema = _schema_with(Option[bool]("flag", default=False))
    with pytest.raises(ConfigurationError, match="Expected `bool`"):
        _resolve(schema, tmp_path, api_values={"flag": invalid})


def test_converter_runs_before_validation(tmp_path):
    schema = _schema_with(Option[int]("count", default=1, converter=int))
    assert (
        _resolve(schema, tmp_path, api_values={"count": "2"}).values["count"].value == 2
    )

    def broken(value: Any) -> Any:
        return "wrong" if value == 2 else value

    schema = _schema_with(Option[int]("count", default=1, converter=broken))
    with pytest.raises(ConfigurationError, match="Expected `int`"):
        _resolve(schema, tmp_path, api_values={"count": 2})


def test_aggregates_sources_before_returning_settings(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option[int]("count", default=1),
        Option[bool]("flag", default=False),
        Option[list[str]]("items", default=[]),
        Option[int]("token", default=1, secret=True),
    )
    with pytest.raises(ConfigurationError) as exc:
        _resolve(
            schema,
            tmp_path,
            file_path=tmp_path / "pyproject.toml",
            file_values={"flag": "false", "items": [1]},
            overrides=["unknown=1", "count=false"],
            cli_values={"count": "oops"},
            cli_origins={"count": Origin("cli", "cli:count", detail="--count")},
            api_values={"token": "sensitive"},
        )
    message = str(exc.value)
    for expected in (
        "6 configuration errors",
        "pyproject.toml [tool.pytask]",
        "items",
        "$[0]",
        "--override #1",
        "-O count",
        "--count",
        "token (Python API)",
    ):
        assert expected in message
    assert "sensitive" not in message

    issues = exc.value.issues
    assert len(issues) == 6
    assert all(isinstance(issue, ValidationIssue) for issue in issues)
    by_layer_key = {(issue.origin.layer, issue.key): issue for issue in issues}
    file_flag = by_layer_key[("file", "flag")]
    assert file_flag.origin.detail is not None
    assert file_flag.origin.detail.endswith("pyproject.toml [tool.pytask]")
    assert "Expected `bool`" in file_flag.message
    override_parse = next(
        issue
        for issue in issues
        if issue.key is None and issue.origin.layer == "override"
    )
    assert override_parse.origin.detail == "--override #1"
    assert "Unknown configuration option" in override_parse.message
    assert by_layer_key[("override", "count")].origin.detail == "-O count"
    cli_count = by_layer_key[("cli", "count")]
    assert cli_count.origin == Origin("cli", "cli:count", detail="--count")
    api_token = by_layer_key[("programmatic", "token")]
    assert api_token.origin.detail == "Python API"
    assert "sensitive" not in api_token.message
    assert all("sensitive" not in issue.message for issue in issues)


def test_direct_converters_are_called_as_single_argument_callables(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option[str]("text", default="x", converter=str),
        Option[int]("bounded", default=2, converter=click.IntRange(min=1)),
        Option[str]("fixed", default="a", converter=lambda value: str(value).upper()),
    )
    resolved = _resolve(
        schema,
        tmp_path,
        api_values={"text": "hello", "bounded": "3", "fixed": "b"},
    )
    assert resolved.values["text"].value == "hello"
    assert resolved.values["bounded"].value == 3
    assert resolved.values["fixed"].value == "B"


def test_click_converter_validation_and_none_rejection(tmp_path):
    schema = _schema_with(
        Option[int]("count", default=10, converter=click.IntRange(min=1))
    )
    with pytest.raises(ConfigurationError, match="not in the range"):
        _resolve(schema, tmp_path, overrides=["count=0"])

    with pytest.raises(ConfigurationError, match="count") as exc_info:
        _resolve(schema, tmp_path, api_values={"count": None})
    assert "null" in str(exc_info.value)


def test_nullable_option_without_converter(tmp_path):
    schema = _schema_with(Option[str | None]("text", default=None))
    assert (
        _resolve(schema, tmp_path, api_values={"text": None}).values["text"].value
        is None
    )
    with pytest.raises(ConfigurationError, match="text"):
        _resolve(schema, tmp_path, api_values={"text": 1})


def test_custom_converter_preserves_intentional_none(tmp_path):
    seen: list[Any] = []

    def convert(value: Any) -> int | None:
        seen.append(value)
        return None if value is None else int(value)

    schema = _schema_with(Option[int | None]("value", default=None, converter=convert))
    resolved = _resolve(schema, tmp_path, api_values={"value": None})
    assert resolved.values["value"].value is None
    assert seen == [None]


def test_collection_converters_do_not_split_strings(tmp_path):
    schema = _schema_with(Option[list[str]]("items", default=[]))
    with pytest.raises(ConfigurationError, match="Expected `array`"):
        _resolve(schema, tmp_path, file_values={"items": "abc"})

    mapping_schema = _schema_with(Option[dict[str, object]]("table", default={}))
    with pytest.raises(ConfigurationError, match="Expected `object`"):
        _resolve(mapping_schema, tmp_path, file_values={"table": ["a", "b"]})


def test_converter_runs_once_per_resolution_layer(tmp_path):
    calls: list[tuple[str, Any]] = []

    def convert(value: Any) -> int:
        calls.append(("call", value))
        return int(value)

    schema = _schema_with(Option[int]("count", default=1, converter=convert))
    resolved = _resolve(
        schema,
        tmp_path,
        file_values={"count": "2"},
        overrides=["count=3"],
        cli_values={"count": "4"},
        api_values={"count": "5"},
    )
    assert resolved.values["count"].value == 5
    assert calls == [
        ("call", 1),
        ("call", "2"),
        ("call", 3),
        ("call", "4"),
        ("call", "5"),
    ]


def test_two_argument_converter_receives_context(tmp_path):
    schema = _schema_with(
        Option[int](
            "count",
            default=1,
            converter=lambda value, ctx: value + (ctx.origin.layer == "default"),
        )
    )
    assert _resolve(schema, tmp_path).values["count"].value == 2


def test_unhashable_callable_converter_is_supported(tmp_path):
    class Converter:
        __hash__ = None

        def __eq__(self, other: object) -> bool:
            return self is other

        def __call__(self, value: Any) -> int:
            return int(value) + 1

    schema = _schema_with(Option[int]("count", default=1, converter=Converter()))
    resolved = _resolve(schema, tmp_path, api_values={"count": "2"})
    assert resolved.values["count"].value == 3


def test_converter_runs_once_for_append_merge(tmp_path):
    calls: list[Any] = []

    def convert(value: Any) -> list[int]:
        calls.append(value)
        return [int(item) for item in value]

    schema = _schema_with(Option[list[int]]("items", default=[1], converter=convert))
    resolved = _resolve(schema, tmp_path, overrides=["items+=[2]"])
    assert resolved.values["items"].value == [1, 2]
    assert calls == [[1], [2]]


def test_nested_mapping_converter_validates_final_merged_value(tmp_path):
    calls: list[Any] = []

    def convert(value: Any) -> dict[str, str]:
        calls.append(dict(value))
        return {str(key): str(item) for key, item in value.items()}

    schema = _schema_with(
        Option[dict[str, str]](
            "settings",
            default={},
            converter=convert,
        )
    )
    resolved = _resolve(schema, tmp_path, overrides=["settings.a=1"])
    assert resolved.values["settings"].value == {"a": "1"}
    assert calls == [{}, {"a": 1}]


def test_default_validation_issue_records_default_origin(tmp_path):
    schema = _schema_with(
        Option[bool]("flag", default="invalid")  # type: ignore[arg-type]
    )
    with pytest.raises(ConfigurationError) as exc_info:
        _resolve(schema, tmp_path)
    (issue,) = exc_info.value.issues
    assert issue.key == "flag"
    assert issue.origin == Origin("default", "default", detail="default from pytask")
    assert "Expected `bool`" in issue.message
