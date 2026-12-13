"""Implement the build command."""

from __future__ import annotations

import json
import sys
from contextlib import suppress
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal
from typing import cast

import click

from _pytask.capture_utils import CaptureMethod
from _pytask.capture_utils import ShowCapture
from _pytask.click import ColoredCommand
from _pytask.config_utils import normalize_programmatic_config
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
from _pytask.traceback import TRACEBACK_MODES
from _pytask.traceback import Traceback
from _pytask.traceback import TracebackMode

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterable
    from pathlib import Path
    from typing import NoReturn

    from _pytask.node_protocols import PTask


@hookimpl(tryfirst=True)
def pytask_extend_command_line_interface(cli: click.Group) -> None:
    """Extend the command line interface."""
    cli.add_command(build_command)


@hookimpl
def pytask_post_parse(config: dict[str, Any]) -> None:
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
    capture: Literal["fd", "no", "sys", "tee-sys"] | CaptureMethod = CaptureMethod.FD,
    check_casing_of_paths: bool = True,
    config: Path | None = None,
    database_url: str = "",
    debug_pytask: bool = False,
    disable_warnings: bool = False,
    dry_run: bool = False,
    editor_url_scheme: Literal["no_link", "file", "vscode", "pycharm"]  # noqa: PYI051
    | str = "file",
    explain: bool = False,
    expression: str = "",
    force: bool = False,
    ignore: Iterable[str] = (),
    marker_expression: str = "",
    max_failures: float = float("inf"),
    n_entries_in_table: int = 15,
    paths: Path | Iterable[Path] = (),
    pdb: bool = False,
    pdb_cls: str = "",
    log_date_format: str = "%H:%M:%S",
    log_cli: bool = False,
    log_cli_date_format: str | None = None,
    log_cli_format: str | None = None,
    log_cli_level: int | str | None = None,
    log_file: Path | str | None = None,
    log_file_date_format: str | None = None,
    log_file_format: str | None = None,
    log_file_level: int | str | None = None,
    log_file_mode: Literal["w", "a"] = "w",
    log_format: str = "%(levelname)-8s %(name)s:%(filename)s:%(lineno)d %(message)s",
    log_level: int | str | None = None,
    s: bool = False,
    show_capture: Literal["no", "stdout", "stderr", "log", "all"]
    | ShowCapture = ShowCapture.ALL,
    show_errors_immediately: bool = False,
    show_locals: bool = False,
    show_traceback: bool = True,
    sort_table: bool | None = None,
    stop_after_first_failure: bool = False,
    strict_markers: bool = False,
    tasks: Callable[..., Any] | PTask | Iterable[Callable[..., Any] | PTask] = (),
    task_files: Iterable[str] = ("task_*.py",),
    tb: TracebackMode = "auto",
    trace: bool = False,
    verbose: int = 1,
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
    database_url : str, default=""
        A URL to the database that tracks the status of tasks.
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
    sort_table : bool or None, default=None
        Sort the final table alphabetically. By default, compact output preserves
        task start order and other modes sort alphabetically.
    stop_after_first_failure : bool, default=False
        Stop after the first failure.
    strict_markers : bool, default=False
        Raise errors for unknown markers.
    tasks : Callable[..., Any] | PTask | Iterable[Callable[..., Any] | PTask]
        A task or collection of tasks as callables or [`pytask.PTask`][] instances.
    task_files : Iterable[str], default=("task_*.py",)
        A pattern to describe modules that contain tasks.
    tb : {"auto", "long", "short", "line", "native", "no"}, default="auto"
        Choose the traceback format for failed tasks. Setting show_traceback to
        False suppresses tracebacks regardless of this option.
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
        raw_config = {
            "capture": capture,
            "check_casing_of_paths": check_casing_of_paths,
            "config": config,
            "database_url": database_url,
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
            "tb": tb,
            "trace": trace,
            "verbose": verbose,
        } | kwargs

        if "command" not in raw_config:
            pm = get_plugin_manager()
            storage.store(pm)
        else:
            pm = storage.get()

        # If someone called the programmatic interface, we need to do some parsing.
        if "command" not in raw_config:
            # Add defaults from cli.
            from _pytask.cli import DEFAULTS_FROM_CLI  # noqa: PLC0415

            raw_config = normalize_programmatic_config(
                raw_config,
                command="build",
                defaults_from_cli=cast("dict[str, Any]", DEFAULTS_FROM_CLI),
            )

        config_ = pm.hook.pytask_configure(pm=pm, raw_config=raw_config)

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


@click.command(cls=ColoredCommand, name="build")
@click.option(
    "--debug-pytask",
    is_flag=True,
    default=False,
    help="Trace all function calls in the plugin framework.",
)
@click.option(
    "-x",
    "--stop-after-first-failure",
    is_flag=True,
    default=False,
    help="Stop after the first failure.",
)
@click.option(
    "--max-failures",
    type=click.FloatRange(min=1),
    default=float("inf"),
    help="Stop after some failures.",
)
@click.option(
    "--show-errors-immediately",
    is_flag=True,
    default=False,
    help="Show errors with tracebacks as soon as the task fails.",
)
@click.option(
    "--tb",
    type=click.Choice(TRACEBACK_MODES),
    default="auto",
    show_default=True,
    help="Format task failures. Auto abbreviates intermediate frames and groups.",
)
@click.option(
    "--show-traceback/--show-no-traceback",
    type=bool,
    default=True,
    help="Choose whether tracebacks should be displayed or not.",
)
@click.option(
    "--dry-run", type=bool, is_flag=True, default=False, help="Perform a dry-run."
)
@click.option(
    "-f",
    "--force",
    is_flag=True,
    default=False,
    help="Execute a task even if it succeeded successfully before.",
)
@click.option(
    "--explain",
    is_flag=True,
    default=False,
    help="Explain why tasks need to be executed by showing what changed.",
)
def build_command(**raw_config: Any) -> NoReturn:
    """Collect tasks, execute them and report the results."""
    raw_config["command"] = "build"
    session = build(**raw_config)
    sys.exit(session.exit_code)
