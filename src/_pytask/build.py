"""Implement the build command."""

from __future__ import annotations

import json
import sys
from contextlib import suppress
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal

import click

from _pytask.click import ColoredCommand
from _pytask.config.runtime import prepare_programmatic_invocation
from _pytask.config.runtime import reset_active_invocation
from _pytask.config.runtime import set_active_invocation
from _pytask.config.schema import UNSET
from _pytask.config.schema import is_unset
from _pytask.console import console
from _pytask.dag import create_dag
from _pytask.exceptions import CollectionError
from _pytask.exceptions import ConfigurationError
from _pytask.exceptions import ExecutionError
from _pytask.exceptions import ResolvingDependenciesError
from _pytask.outcomes import ExitCode
from _pytask.path import HashPathCache
from _pytask.pluginmanager import get_plugin_manager
from _pytask.pluginmanager import hookimpl
from _pytask.pluginmanager import storage
from _pytask.session import Session
from _pytask.traceback import Traceback

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterable
    from pathlib import Path
    from typing import NoReturn

    from _pytask.capture_utils import CaptureMethod
    from _pytask.capture_utils import ShowCapture
    from _pytask.config.runtime import Config
    from _pytask.config.schema import ConfigSchema
    from _pytask.node_protocols import PTask


@hookimpl(tryfirst=True)
def pytask_extend_command_line_interface(cli: click.Group) -> None:
    """Extend the command line interface."""
    cli.add_command(build_command)


@hookimpl
def pytask_post_parse(config: Config) -> None:
    """Fill cache of file hashes with stored hashes."""
    with suppress(Exception):
        path = config["root"] / ".pytask" / "file_hashes.json"
        cache = json.loads(path.read_text())

        for key, value in cache.items():
            HashPathCache.add(key, value)


@hookimpl
def pytask_unconfigure(session: Session) -> None:
    """Save calculated file hashes to file."""
    path = session.config["root"] / ".pytask" / "file_hashes.json"
    path.write_text(json.dumps(HashPathCache._cache))


def build(  # noqa: PLR0913
    *,
    capture: Literal["fd", "no", "sys", "tee-sys"] | CaptureMethod = UNSET,
    check_casing_of_paths: bool = UNSET,
    config: Path | None = UNSET,
    debug_pytask: bool = UNSET,
    disable_warnings: bool = UNSET,
    dry_run: bool = UNSET,
    editor_url_scheme: Literal["no_link", "file", "vscode", "pycharm"]  # noqa: PYI051
    | str = UNSET,
    explain: bool = UNSET,
    expression: str = UNSET,
    force: bool = UNSET,
    ignore: Iterable[str] = UNSET,
    marker_expression: str = UNSET,
    max_failures: float = UNSET,
    n_entries_in_table: int = UNSET,
    paths: Path | Iterable[Path] = UNSET,
    pdb: bool = UNSET,
    pdb_cls: str = UNSET,
    log_date_format: str = UNSET,
    log_cli: bool = UNSET,
    log_cli_date_format: str | None = UNSET,
    log_cli_format: str | None = UNSET,
    log_cli_level: int | str | None = UNSET,
    log_file: Path | str | None = UNSET,
    log_file_date_format: str | None = UNSET,
    log_file_format: str | None = UNSET,
    log_file_level: int | str | None = UNSET,
    log_file_mode: Literal["w", "a"] = UNSET,
    log_format: str = UNSET,
    log_level: int | str | None = UNSET,
    s: bool = UNSET,
    show_capture: Literal["no", "stdout", "stderr", "log", "all"] | ShowCapture = UNSET,
    show_errors_immediately: bool = UNSET,
    show_locals: bool = UNSET,
    show_traceback: bool = UNSET,
    sort_table: bool = UNSET,
    stop_after_first_failure: bool = UNSET,
    strict_markers: bool = UNSET,
    tasks: Callable[..., Any] | PTask | Iterable[Callable[..., Any] | PTask] = UNSET,
    task_files: Iterable[str] = UNSET,
    trace: bool = UNSET,
    verbose: int = UNSET,
    **kwargs: Any,
) -> Session:
    """Run pytask.

    This function is the programmatic interface to ``pytask build``.

    Parameters
    ----------
    capture : Literal["fd", "no", "sys", "tee-sys"] | CaptureMethod
        The capture method for stdout and stderr.
    check_casing_of_paths : bool, default=True
        Whether errors should be raised when file names have different casings.
    config : Path | None, default=None
        A path to the configuration file.
    debug_pytask : bool, default=False
        Whether debug information should be shown.
    disable_warnings : bool, default=False
        Whether warnings should be disabled and not displayed.
    dry_run : bool, default=False
        Whether a dry-run should be performed that shows which tasks need to be rerun.
    editor_url_scheme : Literal["no_link", "file", "vscode", "pycharm"] | str
        A URL scheme that allows task, node, and file names to become clickable links.
    explain : bool, default=False
        Explain why tasks need to be executed by showing what changed.
    expression : str, default=""
        Same as ``-k`` on the command line. Select tasks via expressions on task ids.
    force : bool, default=False
        Run tasks even though they would be skipped since nothing has changed.
    ignore : Iterable[str], default=()
        A pattern to ignore files or directories. Refer to ``pathlib.Path.match`` for
        more information.
    marker_expression : str, default=""
        Same as ``-m`` on the command line. Select tasks via marker expressions.
    max_failures : float, default=float("inf")
        Stop after some failures.
    n_entries_in_table : int, default=15
        How many entries to display in the table during the execution. Tasks which are
        running are always displayed.
    paths : Path | Iterable[Path], default=()
        A path or collection of paths where pytask looks for the configuration and
        tasks.
    pdb : bool, default=False
        Start the interactive debugger on errors.
    pdb_cls : str, default=""
        Start a custom debugger on errors. For example:
        ``--pdbcls=IPython.terminal.debugger:TerminalPdb``
    log_date_format : str, default="%H:%M:%S"
        The date format used for captured logs.
    log_cli : bool, default=False
        Whether log records should be streamed to the terminal while tasks run.
    log_cli_date_format : str | None, default=None
        The date format used for live logs. Falls back to ``log_date_format``.
    log_cli_format : str | None, default=None
        The format used for live logs. Falls back to ``log_format``.
    log_cli_level : int | str | None, default=None
        The level of messages streamed live to the terminal. Falls back to
        ``log_level``.
    log_file : Path | str | None, default=None
        A path to a file where logs from executed tasks should be written.
    log_file_date_format : str | None, default=None
        The date format used for exported logs. Falls back to ``log_date_format``.
    log_file_format : str | None, default=None
        The format used for exported logs. Falls back to ``log_format``.
    log_file_level : int | str | None, default=None
        The level of messages written to the log file. Falls back to ``log_level``.
    log_file_mode : Literal["w", "a"], default="w"
        The file mode used for the exported log file.
    log_format : str, default="%(levelname)-8s %(name)s:%(filename)s:%(lineno)d "
        "%(message)s"
        The format used for captured logs.
    log_level : int | str | None, default=None
        The level of messages to capture. If not set, the logger configuration is used.
    s : bool, default=False
        Shortcut for ``capture="no"``.
    show_capture : Literal["no", "stdout", "stderr", "log", "all"] | ShowCapture
        Choose which captured output should be shown for failed tasks.
    show_errors_immediately : bool, default=False
        Show errors with tracebacks as soon as the task fails.
    show_locals : bool, default=False
        Show local variables in tracebacks.
    show_traceback : bool, default=True
        Choose whether tracebacks should be displayed or not.
    sort_table : bool, default=True
        Sort the table of tasks at the end of the execution.
    stop_after_first_failure : bool, default=False
        Stop after the first failure.
    strict_markers : bool, default=False
        Raise errors for unknown markers.
    tasks : Callable[..., Any] | PTask | Iterable[Callable[..., Any] | PTask]
        A task or collection of tasks as callables or [`pytask.PTask`][] instances.
    task_files : Iterable[str], default=("task_*.py",)
        A pattern to describe modules that contain tasks.
    trace : bool, default=False
        Enter debugger in the beginning of each task.
    verbose : int, default=1
        Set pytask verbosity: 0 = quiet, 1 = default, 2 = verbose.
    **kwargs : Any
        Additional configuration forwarded to pytask's configuration pipeline.

    Returns
    -------
    Session
        The session captures all the information of the current run.

    """
    try:
        values = {
            "capture": capture,
            "check_casing_of_paths": check_casing_of_paths,
            "config": config,
            "debug_pytask": debug_pytask,
            "disable_warnings": disable_warnings,
            "dry_run": dry_run,
            "editor_url_scheme": editor_url_scheme,
            "explain": explain,
            "expression": expression,
            "force": force,
            "ignore": ignore,
            "marker_expression": marker_expression,
            "max_failures": max_failures,
            "n_entries_in_table": n_entries_in_table,
            "paths": paths,
            "pdb": pdb,
            "pdb_cls": pdb_cls,
            "log_date_format": log_date_format,
            "log_cli": log_cli,
            "log_cli_date_format": log_cli_date_format,
            "log_cli_format": log_cli_format,
            "log_cli_level": log_cli_level,
            "log_file": log_file,
            "log_file_date_format": log_file_date_format,
            "log_file_format": log_file_format,
            "log_file_level": log_file_level,
            "log_file_mode": log_file_mode,
            "log_format": log_format,
            "log_level": log_level,
            "s": s,
            "show_capture": show_capture,
            "show_errors_immediately": show_errors_immediately,
            "show_locals": show_locals,
            "show_traceback": show_traceback,
            "sort_table": sort_table,
            "stop_after_first_failure": stop_after_first_failure,
            "strict_markers": strict_markers,
            "tasks": tasks,
            "task_files": task_files,
            "trace": trace,
            "verbose": verbose,
        }
        raw_config = {
            key: value for key, value in values.items() if not is_unset(value)
        } | kwargs

        if "command" not in raw_config:
            pm = get_plugin_manager()
            storage.store(pm)
            invocation = prepare_programmatic_invocation(raw_config, command="build")
            token = set_active_invocation(invocation)
        else:
            pm = storage.get()
            invocation = None
            token = None

        try:
            config_ = pm.hook.pytask_configure(pm=pm, raw_config=raw_config)
        finally:
            if token is not None:
                reset_active_invocation(token)

        session = Session.from_config(config_)

    except (ConfigurationError, Exception):  # noqa: BLE001
        console.print(Traceback(sys.exc_info()))
        session = Session(exit_code=ExitCode.CONFIGURATION_FAILED)

    else:
        try:
            session.hook.pytask_log_session_header(session=session)
            session.hook.pytask_collect(session=session)
            session.dag = create_dag(session=session)
            session.hook.pytask_execute(session=session)

        except CollectionError:
            session.exit_code = ExitCode.COLLECTION_FAILED

        except ResolvingDependenciesError:
            session.exit_code = ExitCode.DAG_FAILED

        except ExecutionError:
            session.exit_code = ExitCode.FAILED

        except Exception:  # noqa: BLE001
            console.print(Traceback(sys.exc_info(), show_locals=True))
            session.exit_code = ExitCode.FAILED

        session.hook.pytask_unconfigure(session=session)
    return session


@hookimpl
def pytask_config_schema(schema: ConfigSchema) -> None:
    """Register build configuration options."""
    from _pytask.config.schema import CliOption  # noqa: PLC0415
    from _pytask.config.schema import Option  # noqa: PLC0415

    schema.register(
        Option(
            "debug_pytask",
            default=False,
            help="Trace all function calls in the plugin framework.",
            commands=("build",),
            cli=CliOption(("--debug-pytask",), is_flag=True),
        ),
        Option(
            "stop_after_first_failure",
            default=False,
            help="Stop after the first failure.",
            commands=("build",),
            cli=CliOption(("-x", "--stop-after-first-failure"), is_flag=True),
        ),
        Option(
            "max_failures",
            default=float("inf"),
            type=click.FloatRange(min=1),
            help="Stop after some failures.",
            commands=("build",),
            cli=CliOption(("--max-failures",)),
        ),
        Option(
            "show_errors_immediately",
            default=False,
            help="Show errors with tracebacks as soon as the task fails.",
            commands=("build",),
            cli=CliOption(("--show-errors-immediately",), is_flag=True),
        ),
        Option(
            "show_traceback",
            default=True,
            help="Choose whether tracebacks should be displayed or not.",
            commands=("build",),
            cli=CliOption(("--show-traceback/--show-no-traceback",), is_flag=True),
        ),
        Option(
            "dry_run",
            default=False,
            help="Perform a dry-run.",
            commands=("build", "lock"),
            cli=(
                CliOption(("--dry-run",), commands=("build",), is_flag=True),
                CliOption(
                    ("--dry-run",),
                    commands=("lock accept",),
                    help=(
                        "Show which recorded states would be updated without writing "
                        "changes."
                    ),
                    is_flag=True,
                ),
                CliOption(
                    ("--dry-run",),
                    commands=("lock reset",),
                    help=(
                        "Show which recorded states would be removed without writing "
                        "changes."
                    ),
                    is_flag=True,
                ),
                CliOption(
                    ("--dry-run",),
                    commands=("lock clean",),
                    help=(
                        "Show which stale entries would be removed "
                        "without writing changes."
                    ),
                    is_flag=True,
                ),
            ),
        ),
        Option(
            "force",
            default=False,
            help="Execute a task even if it succeeded successfully before.",
            commands=("build",),
            cli=CliOption(("-f", "--force"), is_flag=True),
        ),
        Option(
            "explain",
            default=False,
            help="Explain why tasks need to be executed by showing what changed.",
            commands=("build",),
            cli=CliOption(("--explain",), is_flag=True),
        ),
    )


@click.command(cls=ColoredCommand, name="build")
@click.option("-vv", "very_verbose", is_flag=True, hidden=True)
def build_command(**raw_config: Any) -> NoReturn:
    """Collect tasks, execute them and report the results."""
    if raw_config.pop("very_verbose"):
        raw_config["verbose"] = 2
    raw_config["command"] = "build"
    session = build(**raw_config)
    sys.exit(session.exit_code)
