"""Tests for source-aware option converters."""

import warnings
from dataclasses import FrozenInstanceError
from dataclasses import replace
from functools import partial
from functools import wraps
from pathlib import Path
from typing import Any
from typing import cast

import click
import pytest

from _pytask.config.compat import bind_legacy_parameter
from _pytask.config.resolver import resolve_config
from _pytask.config.runtime import ConfigInvocation
from _pytask.exceptions import ConfigurationError
from pytask import ConfigSchema
from pytask import ConversionContext
from pytask import Option
from pytask import Origin


def _resolve_from_base(value: str | Path | None, ctx: ConversionContext) -> Path | None:
    if value is None:
        return None
    path = Path(value)
    return (path if path.is_absolute() else ctx.base_dir / path).resolve()


def _resolve(tmp_path, option, **kwargs):
    schema = ConfigSchema()
    schema.register(option)
    return resolve_config(schema, ConfigInvocation("build", root=tmp_path, **kwargs))


def _report(value, ctx: ConversionContext, /):
    if value:
        ctx.deprecate("Use the new spelling")
        ctx.deprecate("Use the new spelling")
    return value


class _Converter:
    def __call__(self, value, ctx: ConversionContext):
        return _report(value, ctx)

    def method(self, value, ctx: ConversionContext):
        return _report(value, ctx)


@wraps(_report)
def _decorated(*args, **kwargs):
    return _report(*args, **kwargs)


@pytest.mark.parametrize(
    "converter",
    [_report, _Converter(), _Converter().method, _decorated, partial(_report)],
)
def test_context_for_callable_forms(tmp_path, converter):
    option = Option[str]("plugins.demo.mode", default="", converter=converter)
    resolved = _resolve(tmp_path, option, api_values={"plugins.demo.mode": "old"})
    assert len(resolved.deprecated) == 1
    assert "plugins.demo.mode" in resolved.deprecated[0]
    assert "programmatic:api:plugins.demo.mode" in resolved.deprecated[0]
    assert "Use the new spelling" in resolved.deprecated[0]


@pytest.mark.parametrize(
    "converter",
    [int, str, Path, lambda value, _optional=1: value, lambda value, *_args: value],
)
def test_single_argument_and_optional_parameters(tmp_path, converter):
    expected = converter("2")
    option = Option[Any]("value", default="2", converter=converter)
    assert _resolve(tmp_path, option).values["value"].value == expected


@pytest.mark.parametrize(
    "converter", [lambda: 1, lambda _a, _b, _c: 1, lambda *, _value: 1]
)
def test_invalid_signatures_are_actionable(converter):
    with pytest.raises(
        TypeError, match=r"Converter for option 'value'.*ConversionContext"
    ):
        Option[int]("value", default=1, converter=cast("Any", converter))


def test_converter_type_error_is_not_retried(tmp_path):
    calls = []

    def convert(_value, ctx: ConversionContext):
        calls.append(ctx.key)
        msg = "inside converter"
        raise TypeError(msg)

    with pytest.raises(ConfigurationError, match="inside converter"):
        _resolve(tmp_path, Option[str]("value", default="", converter=convert))
    assert calls == ["value"]


def test_uninspectable_callable_uses_one_argument(tmp_path):
    class Converter:
        @property
        def __signature__(self):
            msg = "unavailable"
            raise ValueError(msg)

        def __call__(self, value):
            return value.upper()

    option = Option[str]("value", default="a", converter=Converter())
    assert _resolve(tmp_path, option).values["value"].value == "A"


def test_context_is_frozen_and_replace_reinspects(tmp_path):
    seen = []

    def convert(value, ctx: ConversionContext):
        seen.append(ctx)
        return value

    original = Option[str]("value", default="x", converter=str)
    updated = replace(original, converter=convert)
    _resolve(tmp_path, updated)
    (ctx,) = seen
    assert ctx.key == "value"
    assert ctx.root == ctx.base_dir == tmp_path
    assert ctx.origin.layer == "default"
    with pytest.raises(FrozenInstanceError):
        ctx.key = "other"


def test_manually_constructed_context_ignores_deprecations(tmp_path):
    ctx = ConversionContext(
        key="value",
        origin=Origin("default", "default"),
        root=tmp_path,
        base_dir=tmp_path,
    )
    ctx.deprecate("No reporter attached")


def test_path_bases_by_source(tmp_path):
    root = tmp_path / "project"
    config_dir = root / "config"
    config_dir.mkdir(parents=True)
    option = Option[Path | None](
        "output", default=Path("default/../out"), converter=_resolve_from_base
    )
    assert _resolve(root, option).values["output"].value == root / "out"
    for source in ("api_values", "cli_values"):
        resolved = _resolve(root, option, **{source: {"output": "relative/file"}})
        assert resolved.values["output"].value == root / "relative/file"
    resolved = _resolve(
        root,
        option,
        file_path=config_dir / "pyproject.toml",
        file_table="tool.pytask",
        file_values={"output": "relative/file"},
    )
    assert resolved.values["output"].value == config_dir / "relative/file"
    resolved = _resolve(root, option, overrides=["output=relative/file"])
    assert resolved.values["output"].value == root / "relative/file"
    for value in (None, tmp_path / "absolute"):
        resolved = _resolve(root, option, api_values={"output": value})
        assert resolved.values["output"].value == value


def test_plugin_converter_can_anchor_at_project_root(tmp_path):
    root = tmp_path / "project"
    config_dir = root / "config"
    config_dir.mkdir(parents=True)

    def resolve_from_root(
        value: str | Path | None, ctx: ConversionContext
    ) -> Path | None:
        if value is None:
            return None
        path = Path(value)
        return (path if path.is_absolute() else ctx.root / path).resolve()

    option = Option[Path | None](
        "output", default=Path("default/../out"), converter=resolve_from_root
    )
    assert _resolve(root, option).values["output"].value == root / "out"
    resolved = _resolve(
        root,
        option,
        file_path=config_dir / "pyproject.toml",
        file_table="tool.pytask",
        file_values={"output": "relative/file"},
    )
    assert resolved.values["output"].value == root / "relative/file"
    for value in (None, tmp_path / "absolute"):
        resolved = _resolve(root, option, api_values={"output": value})
        assert resolved.values["output"].value == value


def test_legacy_click_path_uses_source_directory(tmp_path):
    schema = ConfigSchema()
    bind_legacy_parameter(
        schema, click.Option(["--output"], type=click.Path(path_type=Path)), "build"
    )
    config_dir = tmp_path / "config"
    invocation = ConfigInvocation(
        "build",
        root=tmp_path,
        file_path=config_dir / "pyproject.toml",
        file_table="tool.pytask",
        file_values={"output": "file"},
    )
    assert (
        resolve_config(schema, invocation).values["output"].value == config_dir / "file"
    )
    invocation.overrides = ["output=override"]
    assert (
        resolve_config(schema, invocation).values["output"].value
        == tmp_path / "override"
    )


def test_secret_deprecations_are_redacted_even_on_failure(tmp_path):
    def convert(value, ctx: ConversionContext):
        if value:
            ctx.deprecate(f"Old value {value}")
            ctx.deprecate(f"Old value {value}")
            if value == "failing-secret":
                raise ValueError(value)
        return value

    option = Option[str]("token", default="", converter=convert, secret=True)
    with pytest.raises(ConfigurationError, match="strict") as exc:
        _resolve(tmp_path, option, api_values={"token": "secret-token"}, strict=True)
    assert "secret-token" not in str(exc.value)
    assert "<redacted>" in str(exc.value)
    with pytest.raises(ConfigurationError) as exc:
        _resolve(tmp_path, option, api_values={"token": "failing-secret"})
    assert "failing-secret" not in str(exc.value)
    assert "<redacted>" in str(exc.value)


def test_unrelated_warnings_are_left_to_python(tmp_path):
    def convert(value, _ctx: ConversionContext):
        if value:
            warnings.warn("third-party", DeprecationWarning, stacklevel=2)
        return value

    option = Option[str]("value", default="", converter=convert)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        resolved = _resolve(tmp_path, option, api_values={"value": "old"}, strict=True)
    assert not resolved.deprecated
    assert [(str(w.message), w.category) for w in caught] == [
        ("third-party", DeprecationWarning)
    ]
