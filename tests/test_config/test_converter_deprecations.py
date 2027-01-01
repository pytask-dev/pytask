"""Tests for configuration converter deprecations."""

import warnings
from functools import partial

import pytest

import pytask
from _pytask.config.resolver import resolve_config
from _pytask.config.runtime import ConfigInvocation
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from _pytask.exceptions import ConfigurationError
from pytask import PytaskDeprecationWarning


def _resolve(tmp_path, converter, *, secret=False, strict=False, **kwargs):
    schema = ConfigSchema()
    schema.register(
        Option[str](
            "plugins.demo.token", default="", converter=converter, secret=secret
        )
    )
    return resolve_config(
        schema,
        ConfigInvocation(
            "build", root=tmp_path, fallback_paths=[tmp_path], strict=strict, **kwargs
        ),
    )


def _warn_in_helper(value, *, fail=False):
    if value:
        warnings.warn("sample marker", PytaskDeprecationWarning, stacklevel=2)
    if fail:
        raise ValueError(value)
    return value


class _Converter:
    def __call__(self, value):
        return _warn_in_helper(value)


@pytest.mark.parametrize(
    "converter", [_warn_in_helper, _Converter(), partial(_warn_in_helper)]
)
def test_converter_deprecation_with_stacklevel_and_callable_forms(tmp_path, converter):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("ignore", PytaskDeprecationWarning)
        resolved = _resolve(
            tmp_path, converter, api_values={"plugins.demo.token": "old"}
        )
    assert not caught
    assert len(resolved.deprecated) == 1
    assert "plugins.demo.token" in resolved.deprecated[0]
    assert "programmatic:api:plugins.demo.token" in resolved.deprecated[0]
    assert "sample marker" in resolved.deprecated[0]


def test_secret_converter_warning_is_redacted_in_strict_mode(tmp_path):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ConfigurationError, match="strict") as exc:
            _resolve(
                tmp_path,
                _warn_in_helper,
                secret=True,
                strict=True,
                api_values={"plugins.demo.token": "secret-token"},
            )
    assert not caught
    assert "plugins.demo.token" in str(exc.value)
    assert "programmatic:api:plugins.demo.token" in str(exc.value)
    assert "sample marker" not in str(exc.value)
    assert "secret-token" not in str(exc.value)
    assert not hasattr(pytask, "Settings")


def test_deprecations_are_deduplicated_by_source(tmp_path):
    def convert(value):
        if value:
            _warn_in_helper(value)
            _warn_in_helper(value)
        return value

    resolved = _resolve(tmp_path, convert, api_values={"plugins.demo.token": "old"})
    assert len(resolved.deprecated) == 1


@pytest.mark.parametrize("fail", [False, True])
def test_unrelated_warning_filters_and_exceptions_are_preserved(tmp_path, fail):
    def convert(value):
        if value:
            warnings.warn("third-party", DeprecationWarning, stacklevel=2)
            warnings.warn("ignored", UserWarning, stacklevel=2)
            _warn_in_helper(value, fail=fail)
        return value

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        warnings.simplefilter("ignore", UserWarning)
        if fail:
            with pytest.raises(ConfigurationError, match="bad input"):
                _resolve(
                    tmp_path, convert, api_values={"plugins.demo.token": "bad input"}
                )
        else:
            resolved = _resolve(
                tmp_path, convert, api_values={"plugins.demo.token": "bad input"}
            )
            assert len(resolved.deprecated) == 1
            assert "sample marker" in resolved.deprecated[0]
    assert [(str(w.message), w.category) for w in caught] == [
        ("third-party", DeprecationWarning)
    ]


def test_unrelated_warning_error_filter_is_preserved(tmp_path):
    def convert(value):
        if value:
            warnings.warn("third-party error", DeprecationWarning, stacklevel=2)
        return value

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        with pytest.raises(ConfigurationError, match="third-party error"):
            _resolve(tmp_path, convert, api_values={"plugins.demo.token": "old"})


def test_unrelated_warning_redacts_secret_input(tmp_path):
    def convert(value):
        if value:
            warnings.warn(f"third-party {value}", DeprecationWarning, stacklevel=2)
        return value

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        resolved = _resolve(
            tmp_path,
            convert,
            secret=True,
            api_values={"plugins.demo.token": "secret-token"},
        )
    assert not resolved.deprecated
    assert len(caught) == 1
    assert caught[0].category is DeprecationWarning
    assert "secret-token" not in str(caught[0].message)
