"""Contains everything related to debugging.

The PDB integration is adapted from pytest's ``_pytest.debugging`` module:
https://github.com/pytest-dev/pytest/blob/main/src/_pytest/debugging.py
"""

from __future__ import annotations

import functools
import importlib
import inspect
import pdb  # noqa: T100
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING
from typing import Any
from typing import ClassVar

import click

from _pytask.capture import CaptureManager
from _pytask.console import console
from _pytask.live import LiveManager
from _pytask.node_protocols import PTask
from _pytask.outcomes import Exit
from _pytask.pluginmanager import hookimpl
from _pytask.traceback import Traceback

if TYPE_CHECKING:
    from collections.abc import Generator
    from collections.abc import Mapping
    from types import FrameType
    from types import TracebackType

    from pluggy import PluginManager

    from _pytask.config.runtime import Config
    from _pytask.config.schema import ConfigSchema
    from _pytask.session import Session
    from _pytask.task_result import TaskResult


def _parse_pdbcls_config_value(value: Any, _layer: str) -> Any:
    if value is None or isinstance(value, tuple):
        return value
    return str(value)


@hookimpl
def pytask_config_schema(schema: ConfigSchema) -> None:
    """Register debugger configuration options."""
    from _pytask.config.schema import CliOption  # noqa: PLC0415
    from _pytask.config.schema import Option  # noqa: PLC0415

    schema.register(
        Option(
            "pdb",
            default=False,
            help="Start the interactive debugger on errors.",
            commands=("build",),
            cli=CliOption(("--pdb",), is_flag=True),
        ),
        Option(
            "trace",
            default=False,
            help="Enter debugger in the beginning of each task.",
            commands=("build",),
            cli=CliOption(("--trace",), is_flag=True),
        ),
        Option(
            "pdbcls",
            default=None,
            type=str,
            converter=_parse_pdbcls_config_value,
            help=(
                "Start a custom debugger on errors. For example: "
                "--pdbcls=IPython.terminal.debugger:TerminalPdb"
            ),
            commands=("build",),
            aliases=("pdb_cls",),
            alias_deprecation=False,
            cli=CliOption(
                ("--pdbcls",),
                metavar="module_name:class_name",
                callback=_pdbcls_callback,
            ),
        ),
    )


def _parse_pdbcls(value: str | None) -> tuple[str, str] | None:
    """Parse and validate pdbcls string format."""
    if value is None:
        return None
    if isinstance(value, tuple) and len(value) == 2:  # noqa: PLR2004
        return value
    if not isinstance(value, str):
        msg = "'pdbcls' must be a string in format 'module:classname', got {value!r}"
        raise TypeError(msg)
    split = value.split(":")
    if len(split) != 2:  # noqa: PLR2004
        msg = (
            f"Invalid 'pdbcls' format: {value!r}. "
            "Must be like 'IPython.terminal.debugger:TerminalPdb'"
        )
        raise ValueError(msg)
    modname, classname = split
    return modname, classname


def _pdbcls_callback(
    ctx: click.Context,  # noqa: ARG001
    name: str,  # noqa: ARG001
    value: str | None,
) -> tuple[str, str] | None:
    """Validate the debugger class string passed to pdbcls."""
    try:
        return _parse_pdbcls(value)
    except Exception as e:
        raise click.BadParameter(str(e)) from e


@hookimpl
def pytask_parse_config(config: Config) -> None:
    """Parse the debugger configuration."""
    config["pdbcls"] = _parse_pdbcls(config.get("pdbcls"))


@hookimpl(trylast=True)
def pytask_post_parse(config: Config) -> None:
    """Post parse the configuration.

    Register the plugins in this step to let other plugins influence the pdb or trace
    option and may be disable it. Especially thinking about pytask-parallel.

    """
    if config["pdb"]:
        config["pm"].register(PdbDebugger)

    if config["trace"]:
        config["pm"].register(PdbTrace)

    PytaskPDB._saved.append(
        (pdb.set_trace, PytaskPDB._pluginmanager, PytaskPDB._config)
    )
    pdb.set_trace = PytaskPDB.set_trace  # ty: ignore[invalid-assignment]
    PytaskPDB._pluginmanager = config["pm"]
    PytaskPDB._config = config


@hookimpl
def pytask_unconfigure() -> None:
    """Return the resources.

    If the
    [pdb.set_trace](https://docs.python.org/3/library/pdb.html#pdb.set_trace)
    function would not be returned, using breakpoints in test functions with pytask
    would fail.

    """
    pdb.set_trace, _, _ = PytaskPDB._saved.pop()


class PytaskPDB:
    """Pseudo PDB that defers to the real pdb."""

    _pluginmanager: PluginManager | None = None
    _config: Mapping[str, Any] | None = None
    _saved: ClassVar[list[tuple[Any, ...]]] = []
    _recursive_debug: int = 0
    _wrapped_pdb_cls: tuple[type[pdb.Pdb], type[pdb.Pdb]] | None = None

    @classmethod
    def _is_capturing(cls, capman: CaptureManager) -> bool:
        """Check if the capture manager is capturing."""
        if capman:
            return capman.is_capturing()
        return False

    @classmethod
    def _import_pdb_cls(
        cls, capman: CaptureManager, live_manager: LiveManager
    ) -> type[pdb.Pdb]:
        """Create a debugger from an imported class."""
        if not cls._config:
            import pdb  # noqa: PLC0415, T100

            # Happens when using pytask.set_trace outside of a task.
            return pdb.Pdb

        usepdb_cls = cls._config["pdbcls"]

        if cls._wrapped_pdb_cls and cls._wrapped_pdb_cls[0] == usepdb_cls:
            return cls._wrapped_pdb_cls[1]

        if usepdb_cls:
            modname, classname = usepdb_cls

            try:
                mod = importlib.import_module(modname)

                # Handle --pdbcls=pdb:pdb.Pdb (useful e.g. with pdbpp or pdbp).
                parts = classname.split(".")
                pdb_cls = getattr(mod, parts[0])
                for part in parts[1:]:
                    pdb_cls = getattr(pdb_cls, part)
            except Exception as exc:
                value = f"{modname}:{classname}"
                msg = f"--pdbcls: could not import {value!r}: {exc}."
                raise ValueError(msg) from exc
        else:
            import pdb  # noqa: PLC0415, T100

            pdb_cls = pdb.Pdb

        wrapped_cls = cls._get_pdb_wrapper_class(pdb_cls, capman, live_manager)
        cls._wrapped_pdb_cls = (usepdb_cls, wrapped_cls)
        return wrapped_cls

    @classmethod
    def _get_pdb_wrapper_class(  # noqa: C901
        cls, pdb_cls: type[pdb.Pdb], capman: CaptureManager, live_manager: LiveManager
    ) -> type[pdb.Pdb]:
        """Create a pdf wrapper class."""

        # Type ignored because mypy doesn't support "dynamic"
        # inheritance like this.
        class PytaskPdbWrapper(pdb_cls):  # type: ignore[valid-type,misc]
            _pytask_capman = capman
            _pytask_live_manager = live_manager
            _continued = False
            _pytask_async_frame: FrameType | None = None

            def user_call(self, frame: FrameType, argument_list: Any) -> None:
                # Skip only the initial call event so PDB stops on the first line.
                if frame is self._pytask_async_frame:
                    self._pytask_async_frame = None
                    return
                super().user_call(frame, argument_list)

            def do_debug(self, arg: Any) -> None:
                cls._recursive_debug += 1
                ret = super().do_debug(arg)
                cls._recursive_debug -= 1
                return ret

            if hasattr(pdb_cls, "do_debug"):
                do_debug.__doc__ = pdb_cls.do_debug.__doc__

            def do_continue(self, arg: Any) -> int:
                ret = super().do_continue(arg)
                if cls._recursive_debug == 0:
                    assert cls._config is not None
                    console.print()

                    capman = self._pytask_capman
                    capturing = PytaskPDB._is_capturing(capman)
                    if capturing:
                        console.rule(
                            "PDB continue (IO-capturing resumed)",
                            characters=">",
                            style="default",
                        )
                        assert capman is not None
                        capman.resume()
                    else:
                        console.rule("PDB continue", characters=">", style="default")

                    if not self._pytask_live_manager.is_started:
                        self._pytask_live_manager.resume()

                assert cls._pluginmanager is not None
                self._continued = True
                return ret

            if hasattr(pdb_cls, "do_continue"):
                do_continue.__doc__ = pdb_cls.do_continue.__doc__

            do_c = do_cont = do_continue

            def do_quit(self, arg: Any) -> int:
                # Raise Exit outcome when quit command is used in pdb.
                #
                # This is a bit of a hack - it would be better if BdbQuit could be
                # handled, but this would require to wrap the whole pytest run, and
                # adjust the report etc.
                ret = super().do_quit(arg)

                if cls._recursive_debug == 0:
                    msg = "Quitting debugger"
                    raise Exit(msg)

                return ret

            if hasattr(pdb_cls, "do_quit"):
                do_quit.__doc__ = pdb_cls.do_quit.__doc__

            do_q = do_quit
            do_exit = do_quit

            def setup(self, f: FrameType, tb: TracebackType) -> str:
                """Suspend on setup().

                Needed after do_continue resumed, and entering another breakpoint again.

                """
                ret = super().setup(f, tb)
                if not ret and self._continued:
                    # pdb.setup() returns True if the command wants to exit
                    # from the interaction: do not suspend capturing then.
                    if self._pytask_capman:
                        self._pytask_capman.suspend(in_=True)
                    if self._pytask_live_manager:
                        self._pytask_live_manager.pause()
                return ret

            def get_stack(self, f: FrameType, t: TracebackType) -> tuple[str, int]:
                stack, i = super().get_stack(f, t)
                if f is None:
                    # Find last non-hidden frame.
                    i = max(0, len(stack) - 1)
                    while i and stack[i][0].f_locals.get("__tracebackhide__", False):
                        i -= 1
                return stack, i

        return PytaskPdbWrapper

    @classmethod
    def _init_pdb(
        cls,
        method: str,
        *args: Any,  # noqa: ARG003
        **kwargs: Any,
    ) -> pdb.Pdb:
        """Initialize PDB debugging, dropping any IO capturing."""
        if cls._pluginmanager is None:
            capman = None
            live_manager = None
        else:
            capman = cls._pluginmanager.get_plugin("capturemanager")
            live_manager = cls._pluginmanager.get_plugin("live_manager")
        if capman:
            capman.suspend(in_=True)
        if live_manager:
            live_manager.pause()

        if cls._config:
            console.print()

            if cls._recursive_debug == 0:
                # Handle header similar to pdb.set_trace in py37+.
                header = kwargs.pop("header", None)
                if header is not None:
                    console.rule(header, characters=">", style="default")
                else:
                    assert isinstance(capman, CaptureManager)
                    capturing = cls._is_capturing(capman)
                    if capturing:
                        console.rule(
                            f"PDB {method} (IO-capturing turned off)",
                            characters=">",
                            style="default",
                        )
                    else:
                        console.rule(f"PDB {method}", characters=">", style="default")

        assert isinstance(capman, CaptureManager)
        assert isinstance(live_manager, LiveManager)
        return cls._import_pdb_cls(capman, live_manager)(**kwargs)

    @classmethod
    def set_trace(cls, *args: Any, **kwargs: Any) -> None:
        """Invoke debugging via ``Pdb.set_trace``, dropping any IO capturing."""
        frame = sys._getframe().f_back
        _pdb = cls._init_pdb("set_trace", *args, **kwargs)
        _pdb.set_trace(frame)


class PdbDebugger:
    """Namespace for debugging."""

    @staticmethod
    @hookimpl(wrapper=True)
    def pytask_execute_task(
        session: Session, task: PTask
    ) -> Generator[None, None, None]:
        """Execute a task by wrapping the function with post-mortem debugger."""
        if isinstance(task, PTask):
            wrap_function_for_post_mortem_debugging(session, task)
        return (yield)


def wrap_function_for_post_mortem_debugging(session: Session, task: PTask) -> None:
    """Wrap the function for post-mortem debugging."""
    task_function = task.function

    @functools.wraps(task_function)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        capman = session.config["pm"].get_plugin("capturemanager")
        live_manager = session.config["pm"].get_plugin("live_manager")
        try:
            return task_function(*args, **kwargs)

        except Exception as exc:
            # Order is important! Pausing the live object before the capturemanager
            # would flush the table to stdout and it will be visible in the captured
            # output.
            capman.suspend(in_=True)
            out, err = capman.read()
            live_manager.pause()

            try:
                _debug_failure(exc, out, err)
            finally:
                live_manager.resume()
                capman.resume()

            raise

    task.function = wrapper


class PdbTrace:
    """Namespace for tracing."""

    @staticmethod
    @hookimpl(wrapper=True)
    def pytask_execute_task(
        session: Session, task: PTask
    ) -> Generator[None, None, None]:
        """Wrap the task function with a tracer."""
        if isinstance(task, PTask):
            wrap_function_for_tracing(session, task)
        return (yield)


def wrap_function_for_tracing(session: Session, task: PTask) -> None:
    """Wrap the task function for tracing."""
    _pdb = PytaskPDB._init_pdb("runcall")
    task_function = task.function

    # We can't just return `partial(pdb.runcall, task_function)` because (on python <
    # 3.7.4) runcall's first param is `func`, which means we'd get an exception if one
    # of the kwargs to task_function was called `func`.
    @functools.wraps(task_function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        capman = session.config["pm"].get_plugin("capturemanager")
        live_manager = session.config["pm"].get_plugin("live_manager")

        # Order is important! Pausing the live object before the capturemanager would
        # flush the table to stdout and it will be visible in the captured output.
        capman.suspend(in_=True)
        out, err = capman.read()
        live_manager.stop()

        try:
            _show_output(out, err)
            return _pdb.runcall(task_function, *args, **kwargs)
        finally:
            live_manager.resume()
            capman.resume()

    task.function = wrapper


def _postmortem_exc_or_tb(
    exc: BaseException,
) -> TracebackType | BaseException:
    """Return an exception for modern PDB and a traceback for older versions."""
    if sys.version_info >= (3, 13):
        return exc

    assert exc.__traceback__ is not None
    return exc.__traceback__


def post_mortem(tb_or_exc: TracebackType | BaseException) -> None:
    """Start post-mortem debugging."""
    p = PytaskPDB._init_pdb("post_mortem")
    p.reset()
    # PDB accepts exceptions on Python 3.13+, but the typeshed signature only allows
    # tracebacks.
    p.interaction(None, tb_or_exc)  # ty: ignore[invalid-argument-type]
    if p.quitting:
        msg = "Quitting debugger"
        raise Exit(msg)


def _show_output(out: str, err: str) -> None:
    if out or err:
        console.print()
    for name, text in (("stdout", out), ("stderr", err)):
        if text:
            console.rule(f"Captured {name}", style="default")
            console.print(text)


def _debug_failure(exc: Exception, out: str, err: str) -> None:
    _show_output(out, err)
    console.print()
    console.rule("Traceback", characters=">", style="default")
    console.print(Traceback((type(exc), exc, exc.__traceback__)))
    post_mortem(_postmortem_exc_or_tb(exc))


def debug_result(session: Session, result: TaskResult) -> None:
    """Enter post-mortem with the original exception after worker capture ends."""
    if not session.config["pdb"] or result.exc_info is None:
        return
    exc = result.exc_info[1]
    if isinstance(exc, Exception) and exc.__traceback__ is not None:
        pm = session.config["pm"]
        live = pm.get_plugin("live_manager")
        manager = pm.get_plugin("capturemanager")
        manager.suspend(in_=True)
        live.pause()
        try:
            _debug_failure(exc, result.stdout, result.stderr)
        finally:
            manager.suspend(in_=True)
            live.resume()


@contextmanager
def trace_task(session: Session, task: PTask) -> Generator[None, None, None]:
    """Limit the tracing wrapper to one sequential invocation."""
    if not session.config["trace"]:
        yield
        return
    original = task.function
    try:
        if inspect.iscoroutinefunction(original):

            @functools.wraps(original)
            async def traced(*args: Any, **kwargs: Any) -> Any:
                coro = original(*args, **kwargs)
                if not inspect.iscoroutine(coro) or coro.cr_frame is None:
                    return await coro
                frame = coro.cr_frame
                try:
                    debugger = PytaskPDB._init_pdb("set_trace")
                    debugger._pytask_async_frame = frame  # ty: ignore[missing-attribute]
                    debugger.set_trace(frame)
                except BaseException:
                    coro.close()
                    raise
                return await coro

            task.function = traced
        else:
            wrap_function_for_tracing(session, task)
        yield
    finally:
        task.function = original
