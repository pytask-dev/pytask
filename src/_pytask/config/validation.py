"""Pure cross-option validation shared by config validate and execution."""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

from _pytask.config.utils import is_experimental_execution

if TYPE_CHECKING:
    from pluggy import PluginManager


def _validate_core_config(config: Any) -> None:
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

    if is_experimental_execution(config):
        return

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


def validate_config(config: Any, *, pm: PluginManager | None = None) -> None:
    """Run pure core and plugin cross-option validators."""
    _validate_core_config(config)
    if pm is not None:
        pm.hook.pytask_validate_config(config=config)
