"""Contains the main namespace for pytask."""

from __future__ import annotations  # noqa: I001

from typing import TYPE_CHECKING

from _pytask import __version__
from _pytask._hashlib import hash_value
from _pytask.build import build
from _pytask.capture_utils import CaptureMethod
from _pytask.capture_utils import ShowCapture
from _pytask.logging_utils import TaskExecutionStatus
from _pytask.logging_utils import TaskProgress


from _pytask.click import ColoredCommand
from _pytask.click import ColoredGroup
from _pytask.click import EnumChoice
from _pytask.collect_utils import parse_dependencies_from_task_function
from _pytask.collect_utils import parse_products_from_task_function
from _pytask.compat import check_for_optional_program
from _pytask.compat import import_optional_dependency
from _pytask.config.runtime import Config
from _pytask.config.converters import resolve_path
from _pytask.config.schema import ConfigSchema
from _pytask.config.schema import ConversionContext
from _pytask.config.schema import ConfigEntry
from _pytask.config.schema import Option
from _pytask.config.schema import Origin
from _pytask.config.schema import ValidationIssue
from _pytask.config.utils import is_experimental_execution
from _pytask.console import console
from _pytask.dag_command import build_dag
from _pytask.data_catalog import DataCatalog
from _pytask.exceptions import CollectionError
from _pytask.exceptions import ConfigurationError
from _pytask.exceptions import ExecutionError
from _pytask.exceptions import ExecutionStateUnknownError
from _pytask.exceptions import ImportPathMismatchError
from _pytask.exceptions import NodeNotCollectedError
from _pytask.exceptions import NodeLoadError
from _pytask.exceptions import NodeNotFoundError
from _pytask.exceptions import PytaskError
from _pytask.exceptions import ResolvingDependenciesError
from _pytask.mark import MARK_GEN as mark  # noqa: N811
from _pytask.mark import Mark
from _pytask.mark import MarkDecorator
from _pytask.mark import MarkGenerator
from _pytask.mark_utils import get_all_marks
from _pytask.mark_utils import get_marks
from _pytask.mark_utils import has_mark
from _pytask.mark_utils import remove_marks
from _pytask.mark_utils import set_marks
from _pytask.models import CollectionMetadata
from _pytask.models import NodeInfo
from _pytask.node_protocols import PNode
from _pytask.node_protocols import PPathNode
from _pytask.node_protocols import PProvisionalNode
from _pytask.node_protocols import PTask
from _pytask.node_protocols import PTaskWithPath
from _pytask.nodes import DirectoryNode
from _pytask.nodes import PathNode
from _pytask.nodes import PickleNode
from _pytask.nodes import PythonNode
from _pytask.nodes import Task
from _pytask.nodes import TaskWithoutPath, get_state_of_path
from _pytask.outcomes import CollectionOutcome
from _pytask.outcomes import Exit
from _pytask.outcomes import ExitCode
from _pytask.outcomes import Persisted
from _pytask.outcomes import Skipped
from _pytask.outcomes import SkippedAncestorFailed
from _pytask.outcomes import SkippedUnchanged
from _pytask.outcomes import TaskOutcome
from _pytask.outcomes import count_outcomes
from _pytask.pluginmanager import get_plugin_manager
from _pytask.pluginmanager import hookimpl
from _pytask.pluginmanager import storage
from _pytask.reports import CollectionReport
from _pytask.reports import DagReport
from _pytask.execute_utils import load_task_arguments, invoke_task, invoke_task_async
from _pytask.executors import Capacity
from _pytask.executors import Executor
from _pytask.executors import ExecutorRegistry
from _pytask.run_state import EXECUTOR_REGISTRY
from _pytask.executors import Resources
from _pytask.resource_requests import get_task_resources
from _pytask.reports import ExecutionReport
from _pytask.task_result import CarryOverPath
from _pytask.task_result import TaskResult
from _pytask.task_worker import TaskWorker
from _pytask.task_result import apply_task_products
from _pytask.task_result import collect_task_products
from _pytask.session import Session
from _pytask.stash import Stash
from _pytask.stash import StashKey
from _pytask.task_utils import task
from _pytask.traceback import Traceback
from _pytask.typing import Product
from _pytask.typing import TaskFunction
from _pytask.typing import is_task_function
from _pytask.warnings_utils import WarningReport
from _pytask.warnings_utils import PytaskWarning
from _pytask.warnings_utils import parse_warning_filter
from _pytask.warnings_utils import warning_record_to_str

if TYPE_CHECKING:
    from _pytask.cli import cli
else:

    def __getattr__(name: str) -> ColoredGroup:
        # Importing Option from a plugin must not rediscover that same plugin
        # while Python is still executing its module body.
        if name == "cli":
            from _pytask.cli import cli  # noqa: PLC0415

            return cli
        raise AttributeError(name)


__all__ = [
    "EXECUTOR_REGISTRY",
    "Capacity",
    "CaptureMethod",
    "CarryOverPath",
    "CollectionError",
    "CollectionMetadata",
    "CollectionOutcome",
    "CollectionReport",
    "ColoredCommand",
    "ColoredGroup",
    "Config",
    "ConfigEntry",
    "ConfigSchema",
    "ConfigurationError",
    "ConversionContext",
    "DagReport",
    "DataCatalog",
    "DirectoryNode",
    "EnumChoice",
    "ExecutionError",
    "ExecutionReport",
    "ExecutionStateUnknownError",
    "Executor",
    "ExecutorRegistry",
    "Exit",
    "ExitCode",
    "ImportPathMismatchError",
    "Mark",
    "MarkDecorator",
    "MarkGenerator",
    "NodeInfo",
    "NodeLoadError",
    "NodeNotCollectedError",
    "NodeNotFoundError",
    "Option",
    "Origin",
    "PNode",
    "PPathNode",
    "PProvisionalNode",
    "PTask",
    "PTaskWithPath",
    "PathNode",
    "Persisted",
    "PickleNode",
    "Product",
    "PytaskError",
    "PytaskWarning",
    "PythonNode",
    "ResolvingDependenciesError",
    "Resources",
    "Session",
    "ShowCapture",
    "Skipped",
    "SkippedAncestorFailed",
    "SkippedUnchanged",
    "Stash",
    "StashKey",
    "Task",
    "TaskExecutionStatus",
    "TaskFunction",
    "TaskOutcome",
    "TaskProgress",
    "TaskResult",
    "TaskWithoutPath",
    "TaskWorker",
    "Traceback",
    "ValidationIssue",
    "WarningReport",
    "__version__",
    "apply_task_products",
    "build",
    "build_dag",
    "check_for_optional_program",
    "cli",
    "collect_task_products",
    "console",
    "count_outcomes",
    "get_all_marks",
    "get_marks",
    "get_plugin_manager",
    "get_state_of_path",
    "get_task_resources",
    "has_mark",
    "hash_value",
    "hookimpl",
    "import_optional_dependency",
    "invoke_task",
    "invoke_task_async",
    "is_experimental_execution",
    "is_task_function",
    "load_task_arguments",
    "mark",
    "parse_dependencies_from_task_function",
    "parse_products_from_task_function",
    "parse_warning_filter",
    "remove_marks",
    "resolve_path",
    "set_marks",
    "storage",
    "task",
    "warning_record_to_str",
]
