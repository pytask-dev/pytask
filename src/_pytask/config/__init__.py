"""Configure pytask."""

from __future__ import annotations

import tempfile
import warnings
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from _pytask.config.resolver import _expand_nested_values
from _pytask.config.runtime import ConfigInvocation
from _pytask.config.runtime import LegacyConfigDict
from _pytask.config.runtime import get_active_invocation
from _pytask.config.runtime import prepare_programmatic_invocation
from _pytask.config.runtime import resolve_invocation
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import is_unset
from _pytask.config.setup import build_schema
from _pytask.config.utils import is_experimental_execution
from _pytask.console import console
from _pytask.exceptions import ConfigurationError
from _pytask.exclusive import parse_group_limits
from _pytask.executors import ExecutorRegistry
from _pytask.executors import SequentialExecutor
from _pytask.pluginmanager import hookimpl
from _pytask.shared import parse_markers
from _pytask.shared import parse_paths
from _pytask.shared import to_list
from _pytask.warnings_utils import PytaskWarning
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


def _overlay_raw_config(
    config: LegacyConfigDict,
    schema: ConfigSchema,
    raw_config: dict[str, Any],
    invocation: ConfigInvocation,
) -> None:
    """Preserve modifications made to raw_config by legacy plugin wrappers."""
    file_keys = set(invocation.file_values or {})
    if invocation.file_values:
        file_keys.update(_expand_nested_values(schema, invocation.file_values))
    for key, value in raw_config.items():
        if key in {"config", "command"} or is_unset(value):
            continue
        if (
            key in invocation.cli_values
            or key in invocation.api_values
            or key in file_keys
        ):
            continue
        spec = schema.get(key)
        if spec is None:
            continue
        try:
            if value == spec.default:
                continue
        except Exception:  # noqa: BLE001, S112
            continue
        if key in config and config.get(key) == value:
            continue
        config[key] = value


@hookimpl
def pytask_configure(  # noqa: C901, PLR0915
    pm: PluginManager, raw_config: dict[str, Any]
) -> dict[str, Any]:
    """Configure pytask."""
    schema = build_schema(pm)
    invocation = get_active_invocation()
    if invocation is None:
        command = raw_config.get("command", "build") or "build"
        explicit_keys = {k for k in raw_config if k != "command"}
        invocation = prepare_programmatic_invocation(
            raw_config, command=command, explicit_keys=explicit_keys
        )

    resolved = resolve_invocation(pm, invocation, schema)
    config = LegacyConfigDict()
    flat = resolved.to_flat_dict()
    for key, value in flat.items():
        config[key] = value
    config.attach_resolved(resolved)
    config["pm"] = pm
    config["root"] = resolved.root
    config["config"] = resolved.config_path
    config["command"] = resolved.command
    config["paths"] = resolved.value("paths")
    config._unknown_candidates = set(resolved.unknown)  # type: ignore[attr-defined]

    _overlay_raw_config(config, schema, raw_config, invocation)
    config._touched.clear()  # type: ignore[attr-defined]

    if "database_url" in config:
        msg = (
            "Remove database_url from your configuration. Since pytask 0.8, "
            "task state is stored in pytask.lock."
        )
        raise ValueError(msg)

    with catch_configured_warnings(config, record=False):
        for message in [*resolved.warnings, *resolved.deprecated]:
            warnings.warn(message, PytaskWarning, stacklevel=2)

    markers = config.get("markers", {})
    if not isinstance(markers, (dict, list, tuple)):
        msg = "'markers' must be a mapping or a sequence of marker definitions."
        raise TypeError(msg)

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
    else:
        if "exclusive_groups" in config:
            msg = "exclusive_groups requires experimental.execution-engine = true."
            raise ValueError(msg)
        if any(
            key in config
            for key in (
                "executors",
                "default_executor",
                "default_async_executor",
                "executor",
            )
        ):
            msg = "Named executors require experimental.execution-engine = true."
            raise ValueError(msg)

    with catch_configured_warnings(config, record=False):
        pm.hook.pytask_parse_config(config=config)

    with catch_configured_warnings(config, record=False):
        pm.hook.pytask_post_parse(config=config)

    if is_experimental_execution(config):
        config["_executor_factories"] = config["executors"].bind(config)
        config["_group_limits"] = parse_group_limits(
            config.get("exclusive_groups", {}), config["_executor_factories"]
        )

    _warn_unknown_keys(resolved, config, strict=resolved.strict)

    return config


def _warn_unknown_keys(
    resolved: Any, config: LegacyConfigDict, *, strict: bool
) -> None:
    messages = []
    touched = getattr(config, "_touched", set())
    for key, entry in resolved.unknown.items():
        if key in touched or key.split(".")[-1] in touched:
            continue
        suggestion = resolved.schema.nearest(key) if resolved.schema else None
        hint = f" Did you mean {suggestion!r}?" if suggestion else ""
        messages.append(
            f"Unknown configuration option {key!r} in {entry.origin}.{hint}"
        )
    if not messages:
        return
    if strict:
        msg = "Unknown configuration options in strict mode:\n" + "\n".join(messages)
        raise ConfigurationError(msg)
    with catch_configured_warnings(config, record=False):
        for message in messages:
            warnings.warn(message, PytaskWarning, stacklevel=2)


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
        "try_first": "Try to execute a task a early as possible.",
        "try_last": "Try to execute a task a late as possible.",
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
        origins = getattr(config, "origins", {})
        stop_origin = origins.get("stop_after_first_failure")
        max_origin = origins.get("max_failures")
        rank = {
            "default": 0,
            "file": 1,
            "override": 2,
            "cli": 3,
            "programmatic": 4,
            "legacy": 5,
        }
        stop_rank = rank.get(getattr(stop_origin, "layer", "default"), 0)
        max_rank = rank.get(getattr(max_origin, "layer", "default"), 0)
        if max_rank <= stop_rank:
            config["max_failures"] = 1

    for name in ("check_casing_of_paths",):
        config[name] = bool(config.get(name, True))

    if config["debug_pytask"]:
        config["pm"].trace.root.setwriter(print)
        config["pm"].enable_tracing()


@hookimpl
def pytask_post_parse(config: dict[str, Any]) -> None:
    """Sort markers alphabetically."""
    config["markers"] = parse_markers(config["markers"])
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
