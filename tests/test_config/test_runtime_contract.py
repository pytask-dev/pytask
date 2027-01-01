from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

import pytest

from _pytask.config import _warn_unknown_keys
from _pytask.config.resolver import resolve_config
from _pytask.config.runtime import Config
from _pytask.config.runtime import ConfigInvocation
from _pytask.config.runtime import _Settings
from _pytask.config.runtime import create_legacy_config
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from _pytask.config.schema import Origin
from _pytask.exceptions import ConfigurationError
from _pytask.session import Session
from _pytask.stash import Stash
from _pytask.stash import StashKey

if TYPE_CHECKING:
    from pytask import ConversionContext


def _make_schema():
    schema = ConfigSchema()
    schema.register(
        Option[list[str]]("paths", default=[]),
        Option[bool]("force", default=False),
        Option[dict[str, object]]("experimental", default={}),
    )
    key = "plugins.demo.level"
    schema.register(
        Option[int](
            "plugins.demo.level",
            default=1,
            deprecated_aliases=("level",),
            help="Demo level.",
        )
    )
    other_key = "plugins.other.path"
    schema.register(
        Option[str](
            "plugins.other.path",
            default="default",
            deprecated_aliases=("other_path",),
        )
    )
    return schema, key, other_key


def _resolve(schema, tmp_path, **kwargs):
    return resolve_config(
        schema,
        ConfigInvocation("build", root=tmp_path, fallback_paths=[tmp_path], **kwargs),
    )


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


def test_typed_lookup_through_config_and_settings(tmp_path):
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
    assert key in config

    config_value = config.get_entry(key)
    assert config_value.key == "plugins.demo.level"
    assert config_value.value == 4
    assert config_value.origin.layer == "file"
    assert config.get_origin("level") == config_value.origin
    assert config.get_origin("plugins.demo.level") == config_value.origin

    option = Option[int]("plugins.demo.level", default=1)
    assert config[option] == _Settings(resolved)[option] == 4
    assert config.get_origin(option) == config_value.origin

    missing = Option[int]("plugins.demo.missing", default=0)
    assert config.get_value(missing, "fallback") == "fallback"
    with pytest.raises(KeyError):
        config.get_value(missing)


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

    config_value = config.get_entry("level")
    assert config_value.key == "plugins.demo.level"
    assert config_value.value == 7
    assert config_value.origin.layer == "legacy"
    assert config.get_origin("plugins.demo.level") == config_value.origin
    assert config.get_entry("plugins.demo.level").origin == config_value.origin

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

    config.set_value("plugins.demo.level", 12)
    assert config.get_value(key) == 12
    assert config.get_origin("level") == Origin("cli", "cli:contract")

    config.update({"level": 13})
    assert config["plugins.demo.level"] == 13
    assert config.get_origin("level").layer == "legacy"
    assert [k for k in resolved.values if k.endswith("level")] == ["plugins.demo.level"]
    assert create_legacy_config(resolved).copy()["level"] == 4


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
    assert config.get_origin("level") is None
    assert config.get_origin("level") is None
    with pytest.raises(KeyError):
        config["level"]
    with pytest.raises(KeyError):
        config.get_value("level")
    with pytest.raises(KeyError):
        config.get_entry("plugins.demo.level")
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


def test_config_stash_is_separate_from_settings_and_preserves_origin(tmp_path):
    schema, key, _ = _make_schema()
    config, resolved = _config_with_level(schema, tmp_path)
    demo_state = StashKey[dict[str, int]]()
    other_state = StashKey[dict[str, str]]()

    assert isinstance(config.stash, Stash)
    assert demo_state not in config.stash
    assert config.stash.get(demo_state, "missing") == "missing"
    with pytest.raises(KeyError):
        _ = config.stash[demo_state]
    config.stash[demo_state] = {"effective_level": 8}
    assert config.stash[demo_state] == {"effective_level": 8}
    assert demo_state in config.stash

    # Stash state is not a user setting or a mapping key.
    assert config.get_value(key) == 4
    assert config.get_entry(key).origin.layer == "file"
    assert config.get_origin("level") == config.get_origin("plugins.demo.level")
    assert "effective_level" not in config
    assert "effective_level" not in resolved.values
    assert "effective_level" not in _Settings(resolved)
    assert "effective_level" not in config.copy()

    config["effective_level"] = 1
    assert config["effective_level"] == 1
    assert config.stash[demo_state] == {"effective_level": 8}
    assert "effective_level" not in resolved.values

    config.stash[other_state] = {"derived": "other"}
    assert config.stash[demo_state] == {"effective_level": 8}
    assert config.stash[other_state] == {"derived": "other"}
    assert _Settings(resolved)["plugins.demo.level"] == 4
    assert _Settings(resolved)["plugins.demo.level"] != 8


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
    assert config.get_entry("level").shadowed == [*base.shadowed, base.origin]


def test_runtime_adapter_isolates_nested_mutable_settings(tmp_path):
    schema = ConfigSchema()
    schema.register(
        Option[dict[str, object]](
            "nested",
            default={"lists": [{"items": ["a"]}]},
        )
    )
    resolved = _resolve(
        schema,
        tmp_path,
        file_values={"nested": {"lists": [{"items": ["b"]}]}},
        file_path=tmp_path / "pyproject.toml",
        file_table="tool.pytask",
    )
    config = create_legacy_config(resolved)
    settings = _Settings(resolved)

    value = config["nested"]
    value["lists"][0]["items"].append("c")
    value["lists"].append({"items": ["d"]})
    assert config["nested"] == {"lists": [{"items": ["b", "c"]}, {"items": ["d"]}]}
    assert resolved.values["nested"].value == {"lists": [{"items": ["b"]}]}
    assert settings.get_value("nested") == {"lists": [{"items": ["b"]}]}

    snapshot = settings.get_entry("nested")
    snapshot.value["lists"][0]["items"].append("mutated")
    assert settings.get_value("nested") == {"lists": [{"items": ["b"]}]}

    with pytest.raises(TypeError):
        cast("Any", settings)["nested"] = []


def test_session_settings_and_config_stash_for_early_and_manual_sessions(tmp_path):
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
    state_key = StashKey[str]()
    assert isinstance(session.config, Config)
    assert isinstance(session.config.stash, Stash)
    session.config.stash[state_key] = "derived"
    assert session.config.stash[state_key] == "derived"
    assert not hasattr(session, "stash")
    assert session.config._settings.get_value("level") == 3
    assert session.config._settings.get_entry("level").origin.layer == "file"
    assert session.config._settings["plugins.demo.level"] == 3

    early = Session()
    assert isinstance(early.config.stash, Stash)
    assert early.config._settings.get_value("missing", "fallback") == "fallback"
    assert dict(early.config._settings) == {}

    manual = Session(config={"force": True})
    assert isinstance(manual.config, Config)
    assert isinstance(manual.config.stash, Stash)
    assert manual.config._settings.get_value("force") is True
    assert manual.config._settings.get_origin("force") == Origin("legacy", "config")


def test_api_values_are_never_override_instructions(tmp_path):
    class Choice(Enum):
        UNSET = "user-value"

    schema = ConfigSchema()
    schema.register(
        Option[Choice | None]("choice", default=None),
        Option[list[str]]("items", default=[]),
    )
    for items in [("__append__", "jobs*.py"), ("__nested__", "a", "b", "c")]:
        result = _resolve(
            schema, tmp_path, api_values={"items": items, "choice": Choice.UNSET}
        )
        assert result.values["items"].value == list(items)
        assert result.values["choice"].value is Choice.UNSET


def test_strict_unknown_keys_are_scoped_to_the_plugin(tmp_path):
    schema = ConfigSchema()
    level = Option[int]("plugins.a.level", default=1)
    schema.register(level, Option[str]("plugins.b.mode", default="x"))
    resolved = _resolve(schema, tmp_path, file_values={"plugins": {"b": {"level": 3}}})
    config = create_legacy_config(resolved)
    assert config[level] == 1
    # Logging the configuration must not count as reading an unknown option.
    repr(config)
    with pytest.raises(ConfigurationError, match=r"plugins\.b\.level"):
        _warn_unknown_keys(resolved, config, strict=True)


def test_alias_and_converter_deprecations(tmp_path):
    def convert(value, ctx: ConversionContext):
        if value == "old":
            ctx.deprecate("Use new")
        return value

    schema = ConfigSchema()
    schema.register(
        Option[str](
            "plugins.demo.mode",
            default="new",
            converter=convert,
            aliases=("permanent",),
            deprecated_aliases=("obsolete",),
        )
    )
    resolved = _resolve(schema, tmp_path, api_values={"permanent": "old"})
    assert len(resolved.deprecated) == 1
    assert "plugins.demo.mode" in resolved.deprecated[0]
    assert "programmatic" in resolved.deprecated[0]
    with pytest.raises(ConfigurationError, match="strict"):
        _resolve(schema, tmp_path, api_values={"obsolete": "old"}, strict=True)
    resolved = _resolve(schema, tmp_path, api_values={"obsolete": "new"})
    assert len(resolved.deprecated) == 1
    assert "obsolete" in resolved.deprecated[0]
