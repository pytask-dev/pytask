from __future__ import annotations

from typing import Any

import click
import pytest

from _pytask.config.converters import parse_list
from _pytask.config.converters import parse_mapping
from _pytask.config.resolver import resolve_config
from _pytask.config.runtime import ConfigInvocation
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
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


@pytest.mark.parametrize(
    ("default", "raw", "expected"),
    [
        ("fallback", "value", "value"),
        (1, "2", 2),
        (1.0, "2.5", 2.5),
    ],
)
def test_scalar_defaults_infer_converters(tmp_path, default, raw, expected):
    schema = _schema_with(Option("value", default=default))
    resolved = _resolve(
        schema,
        tmp_path,
        api_values={"value": raw},
    )
    assert resolved.values["value"].value == expected


def test_invalid_inferred_scalar_includes_key(tmp_path):
    schema = _schema_with(Option("count", default=1))
    with pytest.raises(ConfigurationError, match=r"configuration key: count"):
        _resolve(schema, tmp_path, api_values={"count": "not-an-int"})


def test_boolean_default_inference_is_strict(tmp_path):
    schema = _schema_with(Option("flag", default=False))
    for raw, expected in [
        (True, True),
        (False, False),
        ("true", True),
        ("false", False),
        ("1", True),
        ("0", False),
        ("yes", True),
        ("off", False),
    ]:
        resolved = _resolve(schema, tmp_path, api_values={"flag": raw})
        assert resolved.values["flag"].value is expected
    with pytest.raises(ConfigurationError, match="Expected a boolean"):
        _resolve(schema, tmp_path, api_values={"flag": "maybe"})


def test_explicit_boolean_converter_is_strict(tmp_path):
    schema = _schema_with(Option("flag", default=False, converter=bool))
    resolved = _resolve(schema, tmp_path, api_values={"flag": "false"})
    assert resolved.values["flag"].value is False


def test_direct_converters_are_called_as_single_argument_callables(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option("text", default="x", converter=str),
        Option("bounded", default=2, converter=click.IntRange(min=1)),
        Option("fixed", default="a", converter=lambda value: str(value).upper()),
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
    schema = _schema_with(Option("count", default=10, converter=click.IntRange(min=1)))
    with pytest.raises(ConfigurationError, match="not in the range"):
        _resolve(schema, tmp_path, overrides=["count=0"])

    with pytest.raises(ConfigurationError, match="count") as exc_info:
        _resolve(schema, tmp_path, api_values={"count": None})
    assert "None" in str(exc_info.value)


def test_scalar_converters_do_not_stringify_none(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option("inferred", default="value"),
        Option("converted", default="value", converter=str),
    )
    for key in ("inferred", "converted"):
        with pytest.raises(ConfigurationError, match=key) as exc_info:
            _resolve(schema, tmp_path, api_values={key: None})
        assert "None" in str(exc_info.value)


def test_none_default_bypasses_conversion_but_explicit_none_is_converted(tmp_path):
    schema = _schema_with(
        Option("count", default=None, converter=click.IntRange(min=1))
    )
    resolved = _resolve(schema, tmp_path)
    assert resolved.values["count"].value is None

    with pytest.raises(ConfigurationError, match="count"):
        _resolve(schema, tmp_path, api_values={"count": None})


def test_custom_converter_preserves_intentional_none(tmp_path):
    seen: list[Any] = []

    def convert(value: Any) -> int | None:
        seen.append(value)
        return None if value is None else int(value)

    schema = _schema_with(Option("value", default=None, converter=convert))
    resolved = _resolve(schema, tmp_path, api_values={"value": None})
    assert resolved.values["value"].value is None
    assert seen == [None]


def test_collection_converters_do_not_split_strings(tmp_path):
    schema = _schema_with(Option("items", default=[], converter=parse_list))
    with pytest.raises(ConfigurationError, match="Expected a list"):
        _resolve(schema, tmp_path, file_values={"items": "abc"})

    mapping_schema = _schema_with(Option("table", default={}, converter=parse_mapping))
    with pytest.raises(ConfigurationError, match="Expected a table"):
        _resolve(mapping_schema, tmp_path, file_values={"table": ["a", "b"]})


def test_converter_runs_once_per_resolution_layer(tmp_path):
    calls: list[tuple[str, Any]] = []

    def convert(value: Any) -> int:
        calls.append(("call", value))
        return int(value)

    schema = _schema_with(Option("count", default=1, converter=convert))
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


def test_two_argument_converter_is_not_introspected(tmp_path):
    schema = _schema_with(
        Option("count", default=1, converter=lambda value, layer: (value, layer))
    )
    with pytest.raises(ConfigurationError, match="configuration key"):
        _resolve(schema, tmp_path)


def test_unhashable_callable_converter_is_supported(tmp_path):
    class Converter:
        __hash__ = None

        def __eq__(self, other: object) -> bool:
            return self is other

        def __call__(self, value: Any) -> int:
            return int(value) + 1

    schema = _schema_with(Option("count", default=1, converter=Converter()))
    resolved = _resolve(schema, tmp_path, api_values={"count": "2"})
    assert resolved.values["count"].value == 3
