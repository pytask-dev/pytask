"""Configure pytask."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from _pytask.config_utils import is_experimental_execution
from _pytask.console import console
from _pytask.exclusive import parse_group_limits
from _pytask.executors import ExecutorRegistry
from _pytask.executors import SequentialExecutor
from _pytask.pluginmanager import hookimpl
from _pytask.shared import parse_markers
from _pytask.shared import parse_paths
from _pytask.shared import to_list
from _pytask.warnings_utils import catch_configured_warnings

if TYPE_CHECKING:
    from pluggy import PluginManager


_IGNORED_FOLDERS: list[str] = [".git/*", ".venv/*", ".pixi/*"]


_IGNORED_FILES: list[str] = [
    ".codecov.yml",
    ".gitignore",
    ".pre-commit-config.yaml",
    ".readthedocs.yml",
    ".readthedocs.yaml",
    "readthedocs.yml",
    "readthedocs.yaml",
    "environment.yml",
    "pyproject.toml",
    "setup.cfg",
    "tox.ini",
]


_IGNORED_FILES_AND_FOLDERS: list[str] = _IGNORED_FILES + _IGNORED_FOLDERS


IGNORED_TEMPORARY_FILES_AND_FOLDERS: list[str] = [
    "*.egg-info/*",
    ".ipynb_checkpoints/*",
    ".mypy_cache/*",
    ".nox/*",
    ".tox/*",
    "_build/*",
    "__pycache__/*",
    "build/*",
    "dist/*",
    "pytest_cache/*",
]


def is_file_system_case_sensitive() -> bool:
    """Check whether the file system is case-sensitive."""
    with tempfile.NamedTemporaryFile(prefix="TmP") as tmp_file:
        return not Path(tmp_file.name.lower()).exists()


IS_FILE_SYSTEM_CASE_SENSITIVE = is_file_system_case_sensitive()


@hookimpl
def pytask_configure(pm: PluginManager, raw_config: dict[str, Any]) -> dict[str, Any]:
    """Configure pytask."""
    if "database_url" in raw_config:
        msg = (
            "Remove database_url from your configuration. Since pytask 0.8, "
            "task state is stored in pytask.lock."
        )
        raise ValueError(msg)
    markers = raw_config.get("markers", {})
    if not isinstance(markers, (dict, list, tuple)):
        msg = "'markers' must be a mapping or a sequence of marker definitions."
        raise TypeError(msg)

    # Add all values by default so that many plugins do not need to copy over values.
    config: dict[str, Any] = {"pm": pm, "markers": {}} | raw_config
    config["markers"] = parse_markers(markers)
    experimental = config.get("experimental", {})
    if not isinstance(experimental, dict) or not isinstance(
        experimental.get("execution-engine", False), bool
    ):
        msg = "experimental.execution-engine must be a boolean."
        raise TypeError(msg)
    if is_experimental_execution(config):
        config["markers"]["exclusive_group"] = (
            "Run only members of this group together on the same executor."
        )
        config["_named_executors"] = config.pop("executors", {})
        config["executors"] = ExecutorRegistry()
        config["executors"].register("sequential", SequentialExecutor)
    elif "exclusive_groups" in config:
        msg = "exclusive_groups requires experimental.execution-engine = true."
        raise ValueError(msg)
    elif any(
        key in config
        for key in ("executors", "default_executor", "default_async_executor")
    ):
        msg = "Named executors require experimental.execution-engine = true."
        raise ValueError(msg)

    with catch_configured_warnings(config, record=False):
        pm.hook.pytask_parse_config(config=config)

    # Start a new context so filters normalized during parsing apply to post-parse
    # hooks.
    with catch_configured_warnings(config, record=False):
        pm.hook.pytask_post_parse(config=config)

    if is_experimental_execution(config):
        config["_executor_factories"] = config["executors"].bind(config)
        config["_group_limits"] = parse_group_limits(
            config.get("exclusive_groups", {}), config["_executor_factories"]
        )

    return config


@hookimpl
def pytask_parse_config(config: dict[str, Any]) -> None:
    """Parse the configuration."""
    config["root"].joinpath(".pytask").mkdir(exist_ok=True, parents=True)

    # Ensure a .gitignore file exists in the .pytask directory to avoid accidentally
    # committing the cache.
    gitignore_path = config["root"].joinpath(".pytask", ".gitignore")
    if not gitignore_path.exists():
        gitignore_path.write_text("# Automatically added by pytask.\n*\n")

    config["paths"] = parse_paths(config["paths"])

    config["markers"] = {
        "try_first": "Try to execute a task as early as possible.",
        "try_last": "Try to execute a task as late as possible.",
        **config["markers"],
    }

    config["ignore"] = (
        to_list(config["ignore"])
        + _IGNORED_FILES_AND_FOLDERS
        + IGNORED_TEMPORARY_FILES_AND_FOLDERS
    )

    value = config.get("task_files", ["task_*.py"])
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(p, str) for p in value
    ):
        msg = "'task_files' must be a list of patterns."
        raise ValueError(msg)
    config["task_files"] = value

    if config["stop_after_first_failure"]:
        config["max_failures"] = 1

    for name in ("check_casing_of_paths",):
        config[name] = bool(config.get(name, True))

    if config["debug_pytask"]:
        config["pm"].trace.root.setwriter(print)
        config["pm"].enable_tracing()


@hookimpl
def pytask_post_parse(config: dict[str, Any]) -> None:
    """Sort markers alphabetically."""
    config["markers"] = {k: config["markers"][k] for k in sorted(config["markers"])}

    # Show a warning to the user if they passed a path pointing to a Python module that
    # does not match the task file pattern.
    for path in config["paths"]:
        if path.is_file() and not any(
            path.match(pattern) for pattern in config["task_files"]
        ):
            msg = (
                f"Warning: The path '{path}' does not match any of the task file "
                f"patterns in {config['task_files']}. Rename the file or configure a "
                "different 'task_files' pattern if you want to collect it."
            )
            console.print(msg, style="warning")
