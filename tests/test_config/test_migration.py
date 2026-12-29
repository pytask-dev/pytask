from __future__ import annotations

import textwrap
import tomllib

from _pytask.config import commands as config_command
from _pytask.config.schema import ConfigSchema
from tests.test_config.cli_helpers import config_cli


def _r_plugin_schema() -> ConfigSchema:
    schema = ConfigSchema()
    schema.add_option(
        "plugins.r.serializer",
        default="json",
        type=str,
        aliases=("r_serializer",),
    )
    schema.add_option(
        "plugins.r.serializer_fallback",
        default="pickle",
        type=str,
        aliases=("r_serializer_fallback",),
    )
    schema.add_option(
        "plugins.r.cache_dir",
        default=".cache",
        type=str,
        aliases=("r_cache_dir",),
    )
    return schema


def test_migrate_maps_plugin_alias_to_canonical_plugin_table(
    runner, tmp_path, monkeypatch
):
    schema = _r_plugin_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = tmp_path / "pyproject.toml"
    path.write_text(
        textwrap.dedent(
            """\
            # project config
            [project]
            name = "demo"

            [tool.pytask]
            # comment before serializer
            r_serializer = "csv"  # inline serializer comment
            r_serializer_fallback = "json"
            unknown_option = true
            """
        ),
        encoding="utf-8",
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    content = path.read_text(encoding="utf-8")
    assert "# comment before serializer" in content
    assert "# inline serializer comment" in content
    assert "# project config" in content
    data = tomllib.loads(content)
    pytask = data["tool"]["pytask"]
    assert "r_serializer" not in pytask
    assert "r_serializer_fallback" not in pytask
    assert pytask["unknown_option"] is True
    assert pytask["plugins"]["r"] == {
        "serializer": "csv",
        "serializer_fallback": "json",
    }
    assert "Unknown key left at [tool.pytask]: unknown_option" in result.output

    before = path.read_text(encoding="utf-8")
    second = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert second.exit_code == 0, second.output
    assert "Nothing to migrate." in second.output
    assert path.read_text(encoding="utf-8") == before


def test_migrate_preserves_existing_plugin_table_and_reports_conflicts(
    runner, tmp_path, monkeypatch
):
    schema = _r_plugin_schema()
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)
    path = tmp_path / "pyproject.toml"
    path.write_text(
        textwrap.dedent(
            """\
            [tool.pytask]
            r_serializer = "csv"  # moved inline
            r_cache_dir = "build/cache"

            [tool.pytask.plugins.r]
            serializer_fallback = "json"  # existing inline
            """
        ),
        encoding="utf-8",
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    content = path.read_text(encoding="utf-8")
    assert "# moved inline" in content
    assert "# existing inline" in content
    data = tomllib.loads(content)
    assert data["tool"]["pytask"]["plugins"]["r"] == {
        "serializer_fallback": "json",
        "serializer": "csv",
        "cache_dir": "build/cache",
    }

    conflict = tmp_path / "conflict.toml"
    original = textwrap.dedent(
        """\
        [tool.pytask]
        r_serializer = "csv"

        [tool.pytask.plugins.r]
        serializer = "json"
        """
    )
    conflict.write_text(original, encoding="utf-8")
    failed = runner.invoke(config_cli, ["config", "migrate", "-c", str(conflict)])
    assert failed.exit_code == 2
    assert "already defined" in failed.output
    assert conflict.read_text(encoding="utf-8") == original
