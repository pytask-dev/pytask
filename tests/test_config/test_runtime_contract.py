from __future__ import annotations

from typing import Any
from typing import cast

import click
import pytest

from _pytask.config.resolver import resolve_config
from _pytask.config.runtime import Config
from _pytask.config.runtime import RuntimeState
from _pytask.config.runtime import Settings
from _pytask.config.runtime import create_legacy_config
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import OptionKey
from _pytask.config.schema import Origin
from _pytask.config.schema import PluginSchema
from _pytask.session import Session


def _make_schema():
    schema = ConfigSchema()
    schema.add_option("paths", default=[], type=list)
    schema.add_option("force", default=False, type=bool)
    schema.add_option("experimental", default={}, type=dict)
    key = schema.for_plugin("demo").add_option(
        "level",
        type=int,
        default=1,
        aliases=("level",),
        help="Demo level.",
    )
    other_key = schema.for_plugin("other").add_option(
        "path",
        type=str,
        default="default",
        aliases=("other_path",),
    )
    return schema, key, other_key


def _resolve(schema, tmp_path, **kwargs):
    params = {
        "command": "build",
        "file_values": {},
        "file_path": None,
        "file_table": None,
        "cli_values": {},
        "api_values": {},
        "overrides": [],
        "command_paths": None,
        "strict": False,
        "root": tmp_path,
        "fallback_paths": [tmp_path],
    }
    params.update(kwargs)
    return resolve_config(schema, **params)


def _config_with_level(schema, tmp_path, level=4):
    file_path = tmp_path / "pyproject.toml"
    resolved = _resolve(
        schema,
        tmp_path,
        file_values={"plugins": {"demo": {"level": level}}},
        file_path=file_path,
        file_table="tool.pytask",
    )
    return create_legacy_config(resolved), resolved


def test_plugin_schema_relative_keys_defaults_and_ownership():
    schema = ConfigSchema()
    view = schema.for_plugin("demo")
    assert isinstance(view, PluginSchema)
    assert view is schema.for_plugin("plugins.demo")
    assert view is schema.for_plugin("demo")

    handle = view.add_option(
        "level",
        type=int,
        default=1,
        aliases=("level",),
    )

    assert isinstance(handle, OptionKey)
    assert str(handle) == handle.key == "plugins.demo.level"
    assert handle == "plugins.demo.level"
    assert hash(handle) == hash("plugins.demo.level")

    spec = schema.get(handle)
    assert spec is not None
    assert spec is schema.get("plugins.demo.level")
    assert spec is view.get("level")
    assert spec is view.get(handle)
    assert spec.key == "plugins.demo.level"
    assert spec.plugin == "demo"
    assert spec.source == "plugin"
    assert spec.commands == ("*",)
    assert spec.aliases == ("level",)
    assert schema.resolve_alias("level") == ("plugins.demo.level", True, None)
    assert schema.resolve_alias("plugins.demo.level") == (
        "plugins.demo.level",
        False,
        None,
    )
    assert view.key("level") == handle
    assert view.key("plugins.demo.level") == handle
    assert schema.relevant_for_command(handle, "build")
    assert schema.relevant_for_command(handle, "collect")

    absolute = view.add_option("plugins.demo.extra", type=int, default=0)
    assert absolute == "plugins.demo.extra"
    absolute_spec = schema.get(absolute)
    assert absolute_spec is not None
    assert absolute_spec.plugin == "demo"

    with pytest.raises(ValueError, match="does not belong to plugin namespace"):
        view.add_option("plugins.other.level", type=int)
    with pytest.raises(ValueError, match="must not be empty"):
        schema.for_plugin("")

    inferred = schema.add_option("plugins.other.timeout", type=int, default=5)
    inferred_spec = schema.get(inferred)
    assert inferred_spec is not None
    assert inferred_spec.plugin == "other"
    assert inferred_spec.source == "plugin"
    assert inferred_spec.commands == ("*",)

    core = schema.add_option("core_enabled", type=bool, default=False)
    core_spec = schema.get(core)
    assert core_spec is not None
    assert core_spec.plugin is None
    assert core_spec.source == "core"
    assert core_spec.commands == ("*",)


def test_option_key_typed_lookup_through_config_and_view(tmp_path):
    schema, key, _ = _make_schema()
    file_path = tmp_path / "pyproject.toml"
    resolved = _resolve(
        schema,
        tmp_path,
        file_values={"plugins": {"demo": {"level": 4}}},
        file_path=file_path,
        file_table="tool.pytask",
    )
    config = create_legacy_config(resolved)

    assert "plugins.demo.level" in resolved.values
    assert "level" not in resolved.values

    assert config.get_value(key) == 4
    assert config.get_value("plugins.demo.level") == 4
    assert config.get_value("level") == 4
    assert config[key] == 4
    assert config["plugins.demo.level"] == 4
    assert config["level"] == 4
    assert config.has_value(key)

    config_value = config.get_config_value(key)
    assert config_value.key == "plugins.demo.level"
    assert config_value.value == 4
    assert config_value.origin.layer == "file"
    assert config.get_origin("level") == config_value.origin
    assert config.get_origin("plugins.demo.level") == config_value.origin

    view = config.for_plugin("demo")
    assert view.get_value(key) == 4
    assert view.get_value("level") == 4
    assert view.get_value("plugins.demo.level") == 4
    assert view.has_value(key)
    assert view.get_config_value(key).key == "plugins.demo.level"
    assert view.get_config_value(key).value == 4
    assert view.get_origin(key) == config_value.origin
    assert view.values() == {"level": 4}

    missing = OptionKey("missing", namespace="demo")
    assert config.get_value(missing, "fallback") == "fallback"
    with pytest.raises(KeyError):
        config.get_value(missing)


def test_schema_freeze_rejects_post_registration_mutations():
    schema = ConfigSchema()
    view = schema.for_plugin("demo")
    view.add_option("level", type=int, default=1)
    schema.add_option("force", type=bool, default=False)

    schema.freeze()
    assert schema.frozen
    schema.freeze()
    assert schema.frozen

    with pytest.raises(RuntimeError, match="frozen"):
        schema.add_option("late", type=int, default=0)
    with pytest.raises(RuntimeError, match="frozen"):
        view.add_option("late", type=int, default=0)
    with pytest.raises(RuntimeError, match="frozen"):
        schema.for_plugin("new_plugin").add_option("late", type=int, default=0)
    with pytest.raises(RuntimeError, match="frozen"):
        schema.add_click_option(click.Option(["--late"], type=int), "build")

    plugin_spec = schema.get("plugins.demo.level")
    assert plugin_spec is not None
    assert plugin_spec.default == 1
    force_spec = schema.get("force")
    assert force_spec is not None
    assert force_spec.default is False


def test_runtime_adapter_updates_canonical_values_and_aliases(tmp_path):
    schema, key, _ = _make_schema()

    config, resolved = _config_with_level(schema, tmp_path)
    snapshot_value = resolved.values["plugins.demo.level"]
    config["level"] = 7
    assert config["level"] == 7
    assert config["plugins.demo.level"] == 7
    assert config[key] == 7
    assert "plugins.demo.level" in resolved.values
    assert resolved.values["plugins.demo.level"] is snapshot_value
    assert resolved.values["plugins.demo.level"].value == 4
    assert "level" not in resolved.values

    config_value = config.get_config_value("level")
    assert config_value.key == "plugins.demo.level"
    assert config_value.value == 7
    assert config_value.origin.layer == "legacy"
    assert config.get_origin("plugins.demo.level") == config_value.origin
    assert config.get_config_value("plugins.demo.level").origin == config_value.origin

    config, resolved = _config_with_level(schema, tmp_path)
    config.set_value("level", 9)
    assert config["level"] == 9
    assert config["plugins.demo.level"] == 9
    assert config.get_origin("level").layer == "file"
    assert config.get_origin("plugins.demo.level").layer == "file"

    config.set_value(key, 10, origin=Origin("cli", "cli:contract"))
    assert config.get_value(key) == 10
    assert config.get_origin("level") == Origin("cli", "cli:contract")
    assert config.get_origin("plugins.demo.level") == Origin("cli", "cli:contract")

    config.set_value("plugins.demo.level", 11)
    assert config["level"] == 11
    assert config.get_origin("level") == Origin("cli", "cli:contract")

    view = config.for_plugin("demo")
    view.set_value("level", 12)
    assert config.get_value(key) == 12
    assert config.get_origin("level") == Origin("cli", "cli:contract")

    config.update({"level": 13})
    assert config["plugins.demo.level"] == 13
    assert config.get_origin("level").layer == "legacy"
    assert [k for k in resolved.values if k.endswith("level")] == ["plugins.demo.level"]
    assert resolved.to_flat_dict()["level"] == 4


def test_runtime_adapter_pop_and_deletion_do_not_resurrect_values(tmp_path):
    schema, _, _ = _make_schema()

    config, resolved = _config_with_level(schema, tmp_path)
    assert config.pop("level") == 4
    assert "level" not in config
    assert "plugins.demo.level" not in config
    assert resolved.values["plugins.demo.level"].value == 4
    assert config.pop("level", "fallback") == "fallback"
    assert config.pop("plugins.demo.level", "fallback") == "fallback"
    assert config.get("level", "fallback") == "fallback"
    assert config.get_value("level", "fallback") == "fallback"
    assert not config.has_value("level")
    assert config.get_origin("level") is None
    with pytest.raises(KeyError):
        config["level"]
    with pytest.raises(KeyError):
        config.get_value("level")
    with pytest.raises(KeyError):
        config.get_config_value("plugins.demo.level")
    with pytest.raises(KeyError):
        config.pop("level")

    config, resolved = _config_with_level(schema, tmp_path)
    del config["level"]
    assert "level" not in config
    assert "plugins.demo.level" not in config
    assert resolved.values["plugins.demo.level"].value == 4
    assert config.get("level") is None
    assert config.get_origin("plugins.demo.level") is None
    with pytest.raises(KeyError):
        _ = config["plugins.demo.level"]
    with pytest.raises(KeyError):
        del config["level"]


def test_runtime_adapter_deleted_defaults_and_unknown_keys_do_not_resurrect(tmp_path):
    schema, _, _ = _make_schema()

    # Deleted mapped values must not fall back to schema defaults either.
    config, resolved = _config_with_level(schema, tmp_path)
    assert "experimental" not in config
    with pytest.raises(KeyError):
        config["experimental"]
    with pytest.raises(KeyError):
        del config["experimental"]
    config["experimental"] = {"execution-engine": True}
    assert config["experimental"] == {"execution-engine": True}
    del config["experimental"]
    assert "experimental" not in config
    assert resolved.values["experimental"].value == {}
    with pytest.raises(KeyError):
        config["experimental"]

    unknown_resolved = _resolve(
        schema,
        tmp_path,
        file_values={"unknown_contract_option": "value"},
        file_path=tmp_path / "pyproject.toml",
        file_table="tool.pytask",
    )
    unknown_config = create_legacy_config(unknown_resolved)
    assert unknown_config["unknown_contract_option"] == "value"
    assert unknown_config.pop("unknown_contract_option") == "value"
    assert "unknown_contract_option" not in unknown_config
    assert unknown_resolved.unknown["unknown_contract_option"].value == "value"
    assert unknown_config.pop("unknown_contract_option", "fallback") == "fallback"


def test_plugin_state_is_separate_from_settings_and_preserves_origin(tmp_path):
    schema, key, _ = _make_schema()
    config, resolved = _config_with_level(schema, tmp_path)

    view = config.for_plugin("demo")
    assert not view.has_state()
    assert not config.has_plugin_state("demo")
    assert view.get_state("missing") == "missing"
    assert config.get_plugin_state("demo", "missing") == "missing"
    with pytest.raises(KeyError):
        view.get_state()
    with pytest.raises(KeyError):
        config.get_plugin_state("demo")

    view.set_state({"effective_level": 8})
    assert view.get_state() == {"effective_level": 8}
    assert config.get_plugin_state("demo") == {"effective_level": 8}
    assert view.has_state()
    assert config.has_plugin_state("demo")

    # Plugin runtime state is not a user setting or a mapping key.
    assert config.get_value(key) == 4
    assert config.get_config_value(key).origin.layer == "file"
    assert config.get_origin("level") == config.get_origin("plugins.demo.level")
    assert "effective_level" not in config
    assert "effective_level" not in resolved.values
    assert "effective_level" not in resolved.to_public_dict()
    assert "effective_level" not in config.copy()

    config["effective_level"] = 1
    assert config["effective_level"] == 1
    assert view.get_state() == {"effective_level": 8}
    assert "effective_level" not in resolved.values

    other_view = config.for_plugin("other")
    other_view.set_state({"derived": "other"})
    assert view.get_state() == {"effective_level": 8}
    assert config.get_plugin_state("other") == {"derived": "other"}
    assert resolved.to_public_dict()["plugins.demo.level"] == 4
    assert resolved.to_public_dict()["plugins.demo.level"] != 8

    state = RuntimeState()
    assert not state.has_plugin_state("demo")
    assert state.get_plugin_state("demo", "fallback") == "fallback"
    with pytest.raises(KeyError):
        state.get_plugin_state("demo")
    state.set_plugin_state("demo", {"cached": True})
    assert state.plugin_states == {"demo": {"cached": True}}
    assert state.get_plugin_state("demo") == {"cached": True}


def test_runtime_adapter_mapping_operations_agree(tmp_path):
    schema, key, _ = _make_schema()
    config, resolved = _config_with_level(schema, tmp_path)

    assert len(config) == len(list(config))
    assert config.copy() == dict(config.items())
    assert config.setdefault("level", 99) == 4
    assert config.setdefault("new_runtime_key", [1]) == [1]
    assert config["new_runtime_key"] == [1]
    config["new_runtime_key"].append(2)
    assert config["new_runtime_key"] == [1, 2]

    config.update({"level": 5}, new_runtime_key=[3])
    assert config["plugins.demo.level"] == 5
    assert config.pop("level") == 5
    assert "level" not in config
    assert "plugins.demo.level" not in config
    assert config.pop("level", "fallback") == "fallback"
    assert config.pop("new_runtime_key") == [3]
    assert "new_runtime_key" not in config
    assert config.pop("new_runtime_key", None) is None

    config[key] = 6
    assert config["level"] == 6
    del config["level"]
    assert "level" not in config
    with pytest.raises(KeyError):
        del config["level"]
    config["level"] = 8
    assert config[key] == 8
    assert (
        "plugins.demo.level" not in resolved.values
        or resolved.values["plugins.demo.level"].value == 4
    )
    base = resolved.values["plugins.demo.level"]
    assert config.get_config_value("level").shadowed == [*base.shadowed, base.origin]


def test_runtime_adapter_isolates_nested_mutable_settings(tmp_path):
    schema = ConfigSchema()
    schema.add_option("nested", default={"lists": [{"items": ["a"]}]}, type=dict)
    resolved = _resolve(
        schema,
        tmp_path,
        file_values={"nested": {"lists": [{"items": ["b"]}]}},
        file_path=tmp_path / "pyproject.toml",
        file_table="tool.pytask",
    )
    config = create_legacy_config(resolved)
    settings = Settings(resolved)

    value = config["nested"]
    value["lists"][0]["items"].append("c")
    value["lists"].append({"items": ["d"]})
    assert config["nested"] == {"lists": [{"items": ["b", "c"]}, {"items": ["d"]}]}
    assert resolved.values["nested"].value == {"lists": [{"items": ["b"]}]}
    assert settings.get_value("nested") == {"lists": [{"items": ["b"]}]}

    snapshot = settings.get_config_value("nested")
    snapshot.value["lists"][0]["items"].append("mutated")
    assert settings.get_value("nested") == {"lists": [{"items": ["b"]}]}

    with pytest.raises(TypeError):
        cast("Any", settings)["nested"] = []


def test_session_settings_and_runtime_for_early_and_manual_sessions(tmp_path):
    schema, _, _ = _make_schema()
    resolved = _resolve(
        schema,
        tmp_path,
        file_values={"plugins": {"demo": {"level": 3}}},
        file_path=tmp_path / "pyproject.toml",
        file_table="tool.pytask",
    )
    config = create_legacy_config(resolved)
    session = Session(config=config)
    assert isinstance(session.config, Config)
    assert session.runtime is config.runtime
    assert session.settings.get_value("level") == 3
    assert session.settings.get_config_value("level").origin.layer == "file"
    assert session.settings.for_plugin("demo").get_value("level") == 3

    early = Session()
    assert isinstance(early.runtime, RuntimeState)
    assert early.settings.get_value("missing", "fallback") == "fallback"
    assert dict(early.settings) == {}

    manual = Session(config={"force": True})
    assert isinstance(manual.config, Config)
    assert manual.runtime is manual.config.runtime
    assert manual.settings.get_value("force") is True
    assert manual.settings.get_origin("force") == Origin("legacy", "config")
