from __future__ import annotations

import json
import textwrap
import tomllib

import pytest

from _pytask.config import commands as config_command
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import Option
from tests.test_config.cli_helpers import config_cli
from tests.test_config.cli_helpers import write_config


def test_show_text_marks_unknown_and_includes_values(runner, tmp_path, monkeypatch):
    write_config(
        tmp_path,
        """
        [tool.pytask]
        check_casing_of_paths = false
        unknown_option = 1
        """,
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(config_cli, ["config", "show"])

    assert result.exit_code == 0, result.output
    assert "check_casing_of_paths = false" in result.output
    assert "unknown_option = 1 [unknown]" in result.output
    assert "Config:" in result.output
    assert "Root:" in result.output


def test_show_json_with_origins_and_override(runner, tmp_path, monkeypatch):
    write_config(
        tmp_path,
        """
        [tool.pytask]
        check_casing_of_paths = false
        """,
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "--format",
            "json",
            "-O",
            "check_casing_of_paths=true",
        ],
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    entries = {entry["key"]: entry for entry in data["values"]}
    assert entries["check_casing_of_paths"]["value"] is True
    assert entries["check_casing_of_paths"]["origin"].startswith("override:")
    assert entries["task_files"]["value"] == ["task_*.py"]
    assert entries["task_files"]["origin"] == "default:default"
    assert data["warnings"] == []
    assert data["deprecated"] == []


def test_show_origin_flag_and_key_filter_by_alias_and_dotted_path(
    runner, tmp_path, monkeypatch
):
    write_config(
        tmp_path,
        """
        [tool.pytask]
        check_casing_of_paths = false

        [tool.pytask.experimental]
        execution-engine = true
        """,
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        config_cli,
        ["config", "show", "check_casing_of_paths", "--origin"],
    )
    assert result.exit_code == 0, result.output
    assert "check_casing_of_paths = false" in result.output
    assert "origin: file:" in result.output
    assert "task_files" not in result.output

    alias_result = runner.invoke(
        config_cli,
        ["config", "show", "pdb_cls", "--format", "json"],
    )
    assert alias_result.exit_code == 0, alias_result.output
    alias_data = json.loads(alias_result.output)
    assert [entry["key"] for entry in alias_data["values"]] == ["pdbcls"]

    nested_result = runner.invoke(
        config_cli,
        [
            "config",
            "show",
            "experimental.execution-engine",
            "--format",
            "json",
        ],
    )
    assert nested_result.exit_code == 0, nested_result.output
    nested_data = json.loads(nested_result.output)
    assert nested_data["values"][0]["key"] == "experimental.execution-engine"
    assert nested_data["values"][0]["value"] is True


def test_show_toml_and_redacts_secret_values(runner, tmp_path, monkeypatch):
    schema = ConfigSchema()
    schema.register(
        Option[bool]("check_casing_of_paths", default=True),
        Option[str]("api_token", default="default", secret=True),
    )
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    path = write_config(
        tmp_path,
        """
            [tool.pytask]
            check_casing_of_paths = false
            api_token = "supersecret"
            """,
    )

    toml_result = runner.invoke(
        config_cli,
        ["config", "show", "-c", str(path), "--format", "toml"],
    )
    assert toml_result.exit_code == 0, toml_result.output
    assert "check_casing_of_paths = false" in toml_result.output
    assert "<redacted>" in toml_result.output
    assert "supersecret" not in toml_result.output
    parsed = tomllib.loads(toml_result.output)
    assert parsed["api_token"] == "<redacted>"  # noqa: S105

    json_result = runner.invoke(
        config_cli,
        ["config", "show", "-c", str(path), "--format", "json"],
    )
    assert json_result.exit_code == 0, json_result.output
    entries = {
        entry["key"]: entry for entry in json.loads(json_result.output)["values"]
    }
    assert entries["api_token"]["value"] == "<redacted>"
    assert entries["check_casing_of_paths"]["value"] is False


def test_show_no_config_uses_defaults(runner, tmp_path, monkeypatch):
    write_config(
        tmp_path,
        """
        [tool.pytask]
        check_casing_of_paths = false
        """,
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        config_cli,
        ["config", "show", "--no-config", "--format", "json"],
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    entries = {entry["key"]: entry for entry in data["values"]}
    assert data["config"] is None
    assert entries["check_casing_of_paths"]["value"] is True
    assert entries["check_casing_of_paths"]["origin"] == "default:default"


def test_show_missing_explicit_config_fails(runner, tmp_path):
    result = runner.invoke(
        config_cli,
        ["config", "show", "-c", str(tmp_path / "missing.toml")],
    )
    assert result.exit_code == 2
    assert result.output.startswith("Error:")


def test_show_unknown_key_filter_fails(runner, tmp_path, monkeypatch):
    write_config(tmp_path, "[tool.pytask]\ncheck_casing_of_paths = false\n")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(config_cli, ["config", "show", "not_a_key"])
    assert result.exit_code == 2
    assert "Unknown configuration key 'not_a_key'." in result.output


def test_describe_json_and_table(runner):
    json_result = runner.invoke(
        config_cli,
        ["config", "describe", "task_files", "--format", "json"],
    )
    assert json_result.exit_code == 0, json_result.output
    payload = json.loads(json_result.output)
    assert len(payload["options"]) == 1
    option = payload["options"][0]
    assert option["key"] == "task_files"
    assert option["type"] == "list"
    assert option["default"] == ["task_*.py"]
    assert "commands" in option
    assert option["aliases"] == []
    assert "merge" not in option

    table_result = runner.invoke(
        config_cli,
        ["config", "describe", "check_casing_of_paths"],
    )
    assert table_result.exit_code == 0, table_result.output
    assert "check_casing_of_paths" in table_result.output
    assert "type: bool" in table_result.output
    assert "default: true" in table_result.output
    assert "help:" in table_result.output

    plugin_result = runner.invoke(
        config_cli,
        ["config", "describe", "--plugin", "no-such-plugin", "--format", "json"],
    )
    assert plugin_result.exit_code == 0, plugin_result.output
    assert json.loads(plugin_result.output)["options"] == []


def test_describe_preserves_core_type_labels(runner):
    result = runner.invoke(config_cli, ["config", "describe", "--format", "json"])
    assert result.exit_code == 0, result.output
    options = {option["key"]: option for option in json.loads(result.output)["options"]}
    expected = {
        "capture": "choice",
        "exclude": "list",
        "export": "choice",
        "hook_module": "list",
        "mode": "choice",
        "pdbcls": "str | tuple | None",
        "rank_direction": "choice",
        "show_capture": "choice",
        "tasks": "object",
    }
    assert {key: options[key]["type"] for key in expected} == expected


def test_validate_success(runner, tmp_path, monkeypatch):
    write_config(
        tmp_path,
        """
        [tool.pytask]
        check_casing_of_paths = false
        task_files = ["task_*.py"]
        """,
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(config_cli, ["config", "validate"])
    assert result.exit_code == 0, result.output
    assert "OK:" in result.output
    assert "pyproject.toml" in result.output


@pytest.mark.parametrize("key", ["tool.pytask", "tool.pytask.ini_options"])
def test_validate_rejects_non_table_config(key, runner, tmp_path, monkeypatch):
    write_config(tmp_path, f"{key} = false\n")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(config_cli, ["config", "validate"])
    assert result.exit_code == 2
    assert f"[{key}] is not a table" in result.output


def test_validate_invalid_value_fails(runner, tmp_path, monkeypatch):
    write_config(
        tmp_path,
        """
        [tool.pytask]
        check_casing_of_paths = "maybe"
        """,
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(config_cli, ["config", "validate"])
    assert result.exit_code == 2
    assert "Error:" in result.output
    assert "check_casing_of_paths" in result.output


def test_validate_strict_rejects_unknown_key(runner, tmp_path, monkeypatch):
    write_config(tmp_path, "[tool.pytask]\nnot_an_option = 1\n")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(config_cli, ["config", "validate", "--strict-config"])
    assert result.exit_code == 2
    assert "Error:" in result.output
    assert "Unknown configuration option" in result.output


def test_migrate_moves_legacy_table_and_preserves_comments(runner, tmp_path):
    path = write_config(
        tmp_path,
        """
            # Project configuration
            [project]
            name = "demo"

            [tool.pytask.ini_options]
            # keep this comment
            check_casing_of_paths = false # inline comment
            task_files = ["task_*.py"]
            """,
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    assert "Moved [tool.pytask.ini_options] to [tool.pytask]" in result.output

    content = path.read_text(encoding="utf-8")
    assert "ini_options" not in content
    assert "[tool.pytask]" in content
    assert "# Project configuration" in content
    assert "# keep this comment" in content
    assert "# inline comment" in content
    data = tomllib.loads(content)
    assert data["tool"]["pytask"]["check_casing_of_paths"] is False
    assert data["tool"]["pytask"]["task_files"] == ["task_*.py"]

    before = path.read_text(encoding="utf-8")
    second = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert second.exit_code == 0, second.output
    assert "Nothing to migrate." in second.output
    assert path.read_text(encoding="utf-8") == before


def test_migrate_preserves_unknown_and_reports_it(runner, tmp_path):
    path = write_config(
        tmp_path,
        """
            [tool.pytask.ini_options]
            check_casing_of_paths = false
            unknown_thing = 1
            """,
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    assert "Unknown key left at [tool.pytask]: unknown_thing" in result.output
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["tool"]["pytask"]["unknown_thing"] == 1


def test_migrate_alias_key_moves_into_plugins_table(runner, tmp_path, monkeypatch):
    schema = ConfigSchema()
    schema.register(
        Option[bool]("check_casing_of_paths", default=True),
        Option[int](
            "plugins.parallel.n_workers",
            default=1,
            deprecated_aliases=("n_workers",),
        ),
    )
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    path = write_config(
        tmp_path,
        """
            [tool.pytask]
            n_workers = 4 # moved comment
            check_casing_of_paths = false

            [tool.pytask.plugins.existing]
            foo = "bar"
            """,
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    assert "plugins.parallel.n_workers" in result.output or "parallel" in result.output
    content = path.read_text(encoding="utf-8")
    assert "# moved comment" in content
    data = tomllib.loads(content)
    pytask = data["tool"]["pytask"]
    assert "n_workers" not in pytask
    assert pytask["check_casing_of_paths"] is False
    assert pytask["plugins"]["parallel"]["n_workers"] == 4
    assert pytask["plugins"]["existing"]["foo"] == "bar"


def test_migrate_dry_run_check_and_backup(runner, tmp_path):
    path = tmp_path / "pyproject.toml"
    original = textwrap.dedent(
        """
        [tool.pytask.ini_options]
        check_casing_of_paths = false
        """
    )
    path.write_text(original, encoding="utf-8", newline="\r\n")

    dry_run = runner.invoke(
        config_cli, ["config", "migrate", "-c", str(path), "--dry-run"]
    )
    assert dry_run.exit_code == 0, dry_run.output
    assert "---" in dry_run.output
    assert "+++" in dry_run.output
    assert "[tool.pytask]" in dry_run.output
    assert path.read_text(encoding="utf-8") == original

    check = runner.invoke(config_cli, ["config", "migrate", "-c", str(path), "--check"])
    assert check.exit_code == 1
    assert path.read_text(encoding="utf-8") == original

    write = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert write.exit_code == 0, write.output
    migrated = path.read_text(encoding="utf-8")
    assert "[tool.pytask]" in migrated
    assert path.read_bytes() == migrated.replace("\n", "\r\n").encode()
    backup = path.with_name(path.name + ".bak")
    assert backup.exists()
    assert backup.read_text(encoding="utf-8") == original

    clean_check = runner.invoke(
        config_cli, ["config", "migrate", "-c", str(path), "--check"]
    )
    assert clean_check.exit_code == 0, clean_check.output
    assert "up to date" in clean_check.output.lower()


def test_migrate_both_tables_fails(runner, tmp_path):
    path = tmp_path / "pyproject.toml"
    original = textwrap.dedent(
        """
        [tool.pytask]
        check_casing_of_paths = false

        [tool.pytask.ini_options]
        task_files = ["task_*.py"]
        """
    )
    path.write_text(original, encoding="utf-8")

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 2
    assert "Error:" in result.output
    assert "defines both [tool.pytask] and [tool.pytask.ini_options]" in result.output
    assert path.read_text(encoding="utf-8") == original


def test_migrate_leaves_unrelated_pyproject_unchanged(runner, tmp_path):
    path = tmp_path / "pyproject.toml"
    original = '[project]\nname = "demo"\n'
    path.write_text(original, encoding="utf-8")

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    assert "Nothing to migrate." in result.output
    assert path.read_text(encoding="utf-8") == original


def test_migrate_without_file_fails(runner, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(config_cli, ["config", "migrate"])
    assert result.exit_code == 2
    assert "Error:" in result.output
    assert "No pyproject.toml found" in result.output


def test_migrate_discovers_pyproject_in_cwd(runner, tmp_path, monkeypatch):
    path = tmp_path / "pyproject.toml"
    path.write_text(
        "[tool.pytask.ini_options]\ncheck_casing_of_paths = false\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(config_cli, ["config", "migrate"])
    assert result.exit_code == 0, result.output
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["tool"]["pytask"]["check_casing_of_paths"] is False


def test_migrate_renames_root_alias_key(runner, tmp_path):
    path = write_config(
        tmp_path,
        """
            [tool.pytask.ini_options]
            pdb_cls = "pdb:Pdb" # custom debugger
            """,
    )
    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    assert "Renamed legacy key 'pdb_cls' to 'pdbcls'." in result.output
    content = path.read_text(encoding="utf-8")
    assert "# custom debugger" in content
    data = tomllib.loads(content)
    assert data["tool"]["pytask"] == {"pdbcls": "pdb:Pdb"}


def test_migrate_root_alias_target_conflict_fails(runner, tmp_path):
    path = tmp_path / "pyproject.toml"
    original = textwrap.dedent(
        """
        [tool.pytask.ini_options]
        pdb_cls = "pdb:Pdb"
        pdbcls = "pdb:Pdb"
        """
    )
    path.write_text(original, encoding="utf-8")
    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 2
    assert "already defined" in result.output
    assert path.read_text(encoding="utf-8") == original


def test_migrate_preserves_unrelated_tool_tables_and_section_order(runner, tmp_path):
    path = write_config(
        tmp_path,
        """\
            # top comment
            [build-system]
            requires = ["hatchling"]
            build-backend = "hatchling.build"

            [project]
            name = "demo"
            version = "1.0"

            [tool.ruff]
            line-length = 100 # keep ruff

            [tool.pytask.ini_options]
            force = true # keep pytask comment

            [tool.mypy]
            strict = true
            """,
    )
    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    text = path.read_text(encoding="utf-8")
    assert "# top comment" in text
    assert "# keep ruff" in text
    assert "# keep pytask comment" in text
    data = tomllib.loads(text)
    assert data["build-system"]["requires"] == ["hatchling"]
    assert data["project"] == {"name": "demo", "version": "1.0"}
    assert data["tool"]["ruff"]["line-length"] == 100
    assert data["tool"]["mypy"]["strict"] is True
    assert data["tool"]["pytask"]["force"] is True


def test_migrate_preserves_original_as_backup(runner, tmp_path):
    path = tmp_path / "pyproject.toml"
    original = textwrap.dedent(
        """
        [tool.pytask.ini_options]
        check_casing_of_paths = false
        """
    )
    path.write_text(original, encoding="utf-8")

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output

    backup = path.with_name("pyproject.toml.bak")
    assert backup.read_text(encoding="utf-8") == original
    assert "Original configuration preserved as" in result.output

    # A second migration must not overwrite the existing backup.
    path.write_text(
        "[tool.pytask.ini_options]\ncheck_casing_of_paths = true\n",
        encoding="utf-8",
    )
    conflict = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert conflict.exit_code == 2
    assert "Backup file" in conflict.output
    assert backup.read_text(encoding="utf-8") == original


def test_migrate_preserves_comments_formatting_and_quote_styles(runner, tmp_path):
    path = tmp_path / "pyproject.toml"
    original = textwrap.dedent(
        """\
        # top-level comment before project
        [project]
        name = "demo"  # inline project comment

        # comment before legacy table
        [tool.pytask.ini_options]
        # comment before check_casing
        check_casing_of_paths = false  # inline check comment
        force = true

        # comment before multiline array
        ignore = [
          'build/*',  # inline array item comment
          "dist/*",
        ]

        # comment before another option
        editor_url_scheme = 'vscode'

        # trailing comment at end
        """
    )
    path.write_text(original, encoding="utf-8")

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    content = path.read_text(encoding="utf-8")

    assert "# top-level comment before project" in content
    assert 'name = "demo"  # inline project comment' in content
    assert "# comment before legacy table" in content
    assert "[tool.pytask]\n# comment before check_casing" in content
    assert "check_casing_of_paths = false  # inline check comment" in content
    assert "# comment before multiline array" in content
    assert (
        "ignore = [\n  'build/*',  # inline array item comment\n  \"dist/*\",\n]"
    ) in content
    assert "editor_url_scheme = 'vscode'" in content
    assert "# trailing comment at end" in content
    data = tomllib.loads(content)
    assert data["project"]["name"] == "demo"
    assert data["tool"]["pytask"]["check_casing_of_paths"] is False
    assert data["tool"]["pytask"]["ignore"] == ["build/*", "dist/*"]
    assert path.with_name("pyproject.toml.bak").read_text(encoding="utf-8") == original


def test_migrate_inserts_plugin_table_before_following_section(
    runner, tmp_path, monkeypatch
):
    schema = ConfigSchema()
    schema.register(
        Option[bool]("check_casing_of_paths", default=True),
        Option[int](
            "plugins.parallel.n_workers",
            default=1,
            deprecated_aliases=("n_workers",),
        ),
    )
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    path = write_config(
        tmp_path,
        """\
            [tool.pytask.ini_options]
            # comment before n_workers
            n_workers = 4

            # comment before mypy
            [tool.mypy]
            strict = true
            """,
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    content = path.read_text(encoding="utf-8")
    assert content.index("[tool.pytask]") < content.index(
        "[tool.pytask.plugins.parallel]"
    )
    assert content.index("[tool.pytask.plugins.parallel]") < content.index(
        "# comment before mypy"
    )
    assert content.index("# comment before mypy") < content.index("[tool.mypy]")
    assert "n_workers = 4\n\n# comment before mypy\n[tool.mypy]" in content
    data = tomllib.loads(content)
    assert data["tool"]["pytask"]["plugins"]["parallel"]["n_workers"] == 4
    assert data["tool"]["mypy"]["strict"] is True


def test_migrate_inserts_new_plugin_table_after_existing_plugins(
    runner, tmp_path, monkeypatch
):
    schema = ConfigSchema()
    schema.register(
        Option[int](
            "plugins.parallel.n_workers", default=1, deprecated_aliases=("n_workers",)
        ),
        Option[str]("plugins.existing.foo", default=""),
    )
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    path = write_config(
        tmp_path,
        """\
            [tool.pytask]
            n_workers = 4

            [tool.pytask.plugins.existing]
            foo = "bar"

            # comment before mypy
            [tool.mypy]
            strict = true
            """,
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    content = path.read_text(encoding="utf-8")
    assert "[tool.pytask.plugins.existing]" in content
    assert content.index("[tool.pytask.plugins.existing]") < content.index(
        "[tool.pytask.plugins.parallel]"
    )
    assert content.index("[tool.pytask.plugins.parallel]") < content.index(
        "# comment before mypy"
    )
    assert content.index("# comment before mypy") < content.index("[tool.mypy]")
    data = tomllib.loads(content)
    assert data["tool"]["pytask"]["plugins"]["parallel"]["n_workers"] == 4
    assert data["tool"]["pytask"]["plugins"]["existing"]["foo"] == "bar"


def test_migrate_maps_plugin_aliases_to_canonical_namespaces_and_is_idempotent(
    runner, tmp_path, monkeypatch
):
    schema = ConfigSchema()
    schema.register(Option[bool]("check_casing_of_paths", default=True))
    for plugin, options in {
        "r": {"serializer": "rds", "suffix": ".rds"},
        "julia": {"serializer": "serialize", "project": "."},
        "stata": {"executable": "stata", "keep_log": False, "check_log_lines": True},
        "latex": {"infer_dependencies": True},
        "parallel": {"n_workers": 1, "backend": "sequential"},
    }.items():
        for key, default in options.items():
            alias = key if key == "n_workers" else f"{plugin}_{key}"
            schema.register(
                Option[str | int | bool](
                    f"plugins.{plugin}.{key}",
                    default=default,
                    deprecated_aliases=(alias,),
                )
            )
    monkeypatch.setattr(config_command, "build_schema", lambda _pm: schema)

    path = write_config(
        tmp_path,
        """\
            # Project configuration
            [project]
            name = "demo"

            [tool.pytask]
            # keep this root comment
            check_casing_of_paths = false # keep inline comment
            r_serializer = "saveRDS" # r serializer comment
            r_suffix = ".rds"
            julia_serializer = "Serialization"
            julia_project = "."
            stata_executable = "/opt/stata"
            stata_keep_log = true
            stata_check_log_lines = false
            latex_infer_dependencies = false
            n_workers = 4 # parallel workers comment
            parallel_backend = "loky"

            # trailing comment outside pytask
            """,
    )

    result = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert result.exit_code == 0, result.output
    content = path.read_text(encoding="utf-8")
    assert "# Project configuration" in content
    assert "# keep this root comment" in content
    assert "# keep inline comment" in content
    assert "# r serializer comment" in content
    assert "# parallel workers comment" in content
    assert "# trailing comment outside pytask" in content

    data = tomllib.loads(content)
    pytask = data["tool"]["pytask"]
    assert pytask["check_casing_of_paths"] is False
    for flat_key in (
        "r_serializer",
        "r_suffix",
        "r_options",
        "julia_serializer",
        "julia_suffix",
        "julia_options",
        "julia_project",
        "stata_executable",
        "stata_keep_log",
        "stata_check_log_lines",
        "latex_infer_dependencies",
        "n_workers",
        "parallel_backend",
    ):
        assert flat_key not in pytask
    assert pytask["plugins"]["r"] == {
        "serializer": "saveRDS",
        "suffix": ".rds",
    }
    assert pytask["plugins"]["julia"] == {
        "serializer": "Serialization",
        "project": ".",
    }
    assert pytask["plugins"]["stata"] == {
        "executable": "/opt/stata",
        "keep_log": True,
        "check_log_lines": False,
    }
    assert pytask["plugins"]["latex"] == {"infer_dependencies": False}
    assert pytask["plugins"]["parallel"] == {
        "n_workers": 4,
        "backend": "loky",
    }

    migrated = path.read_text(encoding="utf-8")
    second = runner.invoke(config_cli, ["config", "migrate", "-c", str(path)])
    assert second.exit_code == 0, second.output
    assert "Nothing to migrate." in second.output
    assert path.read_text(encoding="utf-8") == migrated
