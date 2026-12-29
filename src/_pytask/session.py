"""Contains code related to the session object."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Any

from pluggy import HookRelay

from _pytask.config.runtime import Config
from _pytask.config.runtime import Settings
from _pytask.dag_graph import DAG
from _pytask.dag_utils import immediate_task_predecessors
from _pytask.outcomes import ExitCode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from _pytask.config.runtime import RuntimeState
    from _pytask.dag_integrity import DAGIntegrity
    from _pytask.node_protocols import PTask
    from _pytask.reports import CollectionReport
    from _pytask.reports import DagReport
    from _pytask.reports import ExecutionReport
    from _pytask.scheduler import PScheduler
    from _pytask.warnings_utils import WarningReport


@dataclass(kw_only=True)
class Session:
    """The session of pytask.

    Parameters
    ----------
    config
        Configuration of the session.
    collection_reports
        Reports for collected items.
    dag
        The DAG of the project.
    hook
        Holds all hooks collected by pytask.
    tasks
        List of collected tasks.
    dag_report
        Report for failed dependency resolution.
    dag_integrity_errors
        Build-level errors detected after execution.
    execution_reports
        Reports for executed tasks.
    n_tasks_failed
        Number of tests which have failed.
    should_stop
        Indicates whether the session should be stopped.
    warnings
        A list of warnings captured during the run.

    """

    config: Config = field(default_factory=Config)
    collection_reports: list[CollectionReport] = field(default_factory=list)
    dag: DAG = field(default_factory=DAG)
    hook: HookRelay = field(default_factory=HookRelay)
    tasks: list[PTask] = field(default_factory=list)
    dag_report: DagReport | None = None
    dag_integrity_errors: list[str] = field(default_factory=list)
    execution_reports: list[ExecutionReport] = field(default_factory=list)
    exit_code: ExitCode = ExitCode.OK

    collection_start: float = float("inf")
    collection_end: float = float("inf")
    execution_start: float = float("inf")
    execution_end: float = float("inf")

    n_tasks_failed: int = 0
    scheduler: PScheduler | None = None
    should_stop: bool = False
    warnings: list[WarningReport] = field(default_factory=list)

    _dag_integrity: DAGIntegrity | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _task_reports: dict[str, ExecutionReport] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if not isinstance(self.config, Config):
            self.config = Config(self.config)

    def _predecessor_reports(self, task: PTask) -> list[ExecutionReport]:
        """Read completed producers from the current DAG, including after rebuilds."""
        return [
            self._task_reports[key]
            for key in immediate_task_predecessors(task.signature, self.dag)
        ]

    @property
    def settings(self) -> Settings:
        """Return a read-only view of the original resolved settings."""
        if self.config.resolved is not None:
            return Settings(self.config.resolved)
        return Settings(self.config)

    @property
    def runtime(self) -> RuntimeState:
        """Return runtime-only state separate from resolved user settings."""
        return self.config.runtime

    @classmethod
    def from_config(cls, config: Config | Mapping[str, Any]) -> Session:
        """Construct the class from a config."""
        if not isinstance(config, Config):
            config = Config(config)
        hook = config["pm"].hook if "pm" in config else HookRelay()
        return cls(config=config, hook=hook)
