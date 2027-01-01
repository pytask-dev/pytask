"""Pure cross-option validation shared by config validate and execution."""

from __future__ import annotations

from typing import TYPE_CHECKING

from _pytask.config.utils import is_experimental_execution
from _pytask.exclusive import parse_group_limits
from _pytask.executors import prepare_executor_definitions

if TYPE_CHECKING:
    from pluggy import PluginManager

    from pytask import Config


def _validate_core_config(config: Config) -> None:
    if "database_url" in config:
        msg = (
            "Remove database_url from your configuration. Since pytask 0.8, "
            "task state is stored in pytask.lock."
        )
        raise ValueError(msg)

    experimental = config.get("experimental", {})
    if not isinstance(experimental, dict) or not isinstance(
        experimental.get("execution-engine", False), bool
    ):
        msg = "experimental.execution-engine must be a boolean."
        raise TypeError(msg)

    if not is_experimental_execution(config):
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
        return

    definitions, _ = prepare_executor_definitions(
        config.get("executors", {}),
        executor=config.get("executor"),
        default_executor=config.get("default_executor"),
        default_async_executor=config.get("default_async_executor"),
    )
    parse_group_limits(config.get("exclusive_groups", {}), definitions)


def validate_config(config: Config, *, pm: PluginManager | None = None) -> None:
    """Run pure core and plugin cross-option validators."""
    _validate_core_config(config)
    if pm is not None:
        pm.hook.pytask_validate_config(config=config)
