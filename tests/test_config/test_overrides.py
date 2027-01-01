from __future__ import annotations

import json
from typing import Annotated

import pytest
from msgspec import Meta

from _pytask.config import commands as config_command
from _pytask.config.resolver import resolve_config
from _pytask.config.runtime import ConfigInvocation
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from _pytask.exceptions import ConfigurationError
from pytask import ExitCode
from pytask import cli
from tests.test_config.cli_helpers import config_cli
from tests.test_config.cli_helpers import write_config


def test_nested_override_rejects_scalar_option(tmp_path, runner):
    (tmp_path / "task_x.py").write_text("def task_x(): pass\n")
    result = runner.invoke(cli, [str(tmp_path), "-O", "verbose.foo=1"])
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED
    assert "verbose" in result.output
    assert "mapping" in result.output or "nested" in result.output


def test_nested_override_rejects_traversal_through_scalar(tmp_path, runner):
    path = write_config(
        tmp_path,
        """
        [tool.pytask.experimental]
        execution-engine = true
        """,
    )
    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "-c",
            str(path),
            "-O",
            "experimental.execution-engine.foo=1",
        ],
    )
    assert result.exit_code == 2
    assert "experimental.execution-engine.foo" in result.output
    assert "not a mapping" in result.output

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "--no-config",
            "-O",
            "experimental.execution-engine=true",
            "-O",
            "experimental.execution-engine.foo=1",
        ],
    )
    assert result.exit_code == 2
    assert "experimental.execution-engine.foo" in result.output
    assert "not a mapping" in result.output


def test_nested_overrides_work_for_valid_mappings(tmp_path, runner):
    path = write_config(
        tmp_path,
        """
        [tool.pytask]
        markers = { fast = "Fast tests" }
        """,
    )
    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "markers",
            "-c",
            str(path),
            "--format",
            "json",
            "-O",
            'markers.slow="Slow tests"',
        ],
    )
    assert result.exit_code == 0, result.output
    entry = json.loads(result.output)["values"][0]
    assert entry["value"] == {
        "fast": "Fast tests",
        "slow": "Slow tests",
    }

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "experimental",
            "--no-config",
            "--format",
            "json",
            "-O",
            "experimental.execution-engine=true",
        ],
    )
    assert result.exit_code == 0, result.output
    entry = json.loads(result.output)["values"][0]
    assert entry["value"] == {"execution-engine": True}

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "executors",
            "--no-config",
            "--format",
            "json",
            "-O",
            'executors.foo.args+=["a"]',
            "-O",
            'executors.foo.args+=["b"]',
        ],
    )
    assert result.exit_code == 0, result.output
    entry = json.loads(result.output)["values"][0]
    assert entry["value"] == {"foo": {"args": ["a", "b"]}}


def test_nested_override_validates_merged_mapping_with_converter(tmp_path, runner):
    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "markers",
            "--no-config",
            "--format",
            "json",
            "-O",
            "markers.foo=1",
        ],
    )
    assert result.exit_code == 2
    assert "markers" in result.output

    path = write_config(
        tmp_path,
        """
        [tool.pytask]
        markers = { fast = "Fast tests" }
        """,
    )
    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "markers",
            "-c",
            str(path),
            "--format",
            "json",
            "-O",
            'markers.bad-name="Invalid"',
        ],
    )
    assert result.exit_code == 2
    assert "markers" in result.output


def test_override_alias_warns_and_strict_rejects_it(runner, monkeypatch):
    schema = ConfigSchema()
    schema.register(
        Option[int](
            "plugins.contract.level",
            default=2,
            deprecated_aliases=("contract_level",),
        )
    )
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "contract_level",
            "--no-config",
            "--format",
            "json",
            "-O",
            "contract_level=4",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["values"][0]["value"] == 4
    assert data["values"][0]["origin"] == "override:-O contract_level="
    assert any(
        "contract_level" in message and "plugins.contract.level" in message
        for message in data["deprecated"]
    )

    canonical = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "plugins.contract.level",
            "--no-config",
            "--format",
            "json",
            "-O",
            "plugins.contract.level=4",
        ],
    )
    assert canonical.exit_code == 0, canonical.output
    assert json.loads(canonical.output)["deprecated"] == []

    strict = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "contract_level",
            "--no-config",
            "--format",
            "json",
            "--strict-config",
            "-O",
            "contract_level=4",
        ],
    )
    assert strict.exit_code == 2
    assert "contract_level" in strict.output
    assert "deprecated" in strict.output


def test_nested_mapping_alias_override_merges_and_warns(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option[dict[str, object]](
            "plugins.contract.settings",
            default={"a": 1},
            deprecated_aliases=("contract_settings",),
        )
    )

    resolved = resolve_config(
        schema,
        ConfigInvocation(
            command="build", overrides=["contract_settings.b=2"], root=tmp_path
        ),
    )
    assert resolved.values["plugins.contract.settings"].value == {"a": 1, "b": 2}
    assert any(
        "contract_settings" in message and "plugins.contract.settings" in message
        for message in resolved.deprecated
    )

    canonical = resolve_config(
        schema,
        ConfigInvocation(
            command="build", overrides=["plugins.contract.settings.b=2"], root=tmp_path
        ),
    )
    assert canonical.values["plugins.contract.settings"].value == {"a": 1, "b": 2}
    assert canonical.deprecated == []

    with pytest.raises(ConfigurationError, match="contract_settings"):
        resolve_config(
            schema,
            ConfigInvocation(
                command="build",
                overrides=["contract_settings.b=2"],
                strict=True,
                root=tmp_path,
            ),
        )


def test_resolver_rejects_nested_override_on_scalar_schema_option(tmp_path):
    schema = ConfigSchema()
    schema.register(Option[int]("count", default=1))
    with pytest.raises(ConfigurationError, match="not a mapping"):
        resolve_config(
            schema,
            ConfigInvocation(command="build", overrides=["count.foo=1"], root=tmp_path),
        )


def test_resolver_parent_non_mapping_error_is_clear(tmp_path):
    schema = ConfigSchema()
    schema.register(Option[dict[str, object]]("settings", default={}))
    with pytest.raises(ConfigurationError, match="not a mapping"):
        resolve_config(
            schema,
            ConfigInvocation(
                command="build",
                file_values={"settings": {"nested": "scalar"}},
                overrides=["settings.nested.child=1"],
                root=tmp_path,
            ),
        )


def test_override_append_validates_merged_list_constraints(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option[Annotated[list[int], Meta(max_length=1)]](
            "items",
            default=[1],
        )
    )
    with pytest.raises(ConfigurationError, match="items"):
        resolve_config(
            schema,
            ConfigInvocation(command="build", overrides=["items+=[2]"], root=tmp_path),
        )


def test_override_append_validates_merged_tuple_shape(tmp_path):
    schema = ConfigSchema()
    schema.register(Option[tuple[int, int]]("pair", default=(1, 2)))
    with pytest.raises(ConfigurationError, match="Expected `array` of length 2"):
        resolve_config(
            schema,
            ConfigInvocation(
                command="build", overrides=["pair+=[3, 4]"], root=tmp_path
            ),
        )


def test_override_append_validates_merged_mapping_constraints(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option[Annotated[dict[str, int], Meta(max_length=1)]](
            "settings",
            default={"a": 1},
        )
    )
    with pytest.raises(ConfigurationError, match="settings"):
        resolve_config(
            schema,
            ConfigInvocation(
                command="build", overrides=["settings.b=2"], root=tmp_path
            ),
        )


@pytest.mark.parametrize(
    "option",
    [
        Option[bool | str | None]("flag", default=None),
        Option[str | bool | None]("flag", default=None),
    ],
)
def test_override_accepts_strings_in_either_union_order(option):
    schema = ConfigSchema()
    schema.register(option)
    result = resolve_config(schema, ConfigInvocation("build", overrides=["flag=yes"]))
    assert result.values["flag"].value == "yes"


@pytest.mark.parametrize(
    "option",
    [
        Option[dict[str, int] | None]("options", default=None),
        Option[None | dict[str, int]]("options", default=None),
    ],
)
def test_nested_override_uses_resolved_mapping(option):
    schema = ConfigSchema()
    schema.register(option)
    invocation = ConfigInvocation(
        "build", file_values={"options": {"a": 1}}, overrides=["options.b=2"]
    )
    assert resolve_config(schema, invocation).values["options"].value == {
        "a": 1,
        "b": 2,
    }


def test_nested_override_requires_mapping_for_none_default(tmp_path):
    schema = ConfigSchema()
    schema.register(Option[dict[str, int] | None]("options", default=None))
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_config(
            schema,
            ConfigInvocation(command="build", overrides=["options.a=1"], root=tmp_path),
        )
    message = str(exc_info.value)
    assert "Cannot override 'options.a' because 'options' is None." in message
    assert (
        "Assign a mapping to 'options' first, then apply nested overrides." in message
    )

    resolved = resolve_config(
        schema,
        ConfigInvocation(
            command="build",
            overrides=["options={a = 1}", "options.b=2"],
            root=tmp_path,
        ),
    )
    assert resolved.values["options"].value == {"a": 1, "b": 2}


def test_nested_override_requires_mapping_for_none_parent(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option[dict[str, dict[str, int] | None]](
            "settings",
            default={"outer": None},
        )
    )
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_config(
            schema,
            ConfigInvocation(
                command="build",
                overrides=["settings.outer.inner=1"],
                root=tmp_path,
            ),
        )
    message = str(exc_info.value)
    assert (
        "Cannot override 'settings.outer.inner' because 'settings.outer' is None."
        in message
    )
    assert (
        "Assign a mapping to 'settings.outer' first, then apply nested overrides."
        in message
    )


def test_none_mapping_error_does_not_suggest_partial_assignment(tmp_path):
    schema = ConfigSchema()
    schema.register(Option[dict[str, dict[str, str]] | None]("settings", default=None))
    with pytest.raises(ConfigurationError) as exc_info:
        resolve_config(
            schema,
            ConfigInvocation(
                command="build",
                overrides=["settings.outer.mode=fast"],
                root=tmp_path,
            ),
        )
    message = str(exc_info.value)
    assert (
        "Cannot override 'settings.outer.mode' because 'settings' is None." in message
    )
    assert (
        "Assign a mapping to 'settings' first, then apply nested overrides." in message
    )
    assert "mode = 1" not in message
