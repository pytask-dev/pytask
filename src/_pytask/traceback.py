"""Process tracebacks."""

from __future__ import annotations

import linecache
from copy import copy
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
from pathlib import Path
from traceback import format_exception
from types import TracebackType
from typing import TYPE_CHECKING
from typing import ClassVar
from typing import Literal
from typing import get_args

import pluggy
from rich.console import Group
from rich.text import Text
from rich.traceback import Stack
from rich.traceback import Trace
from rich.traceback import Traceback as RichTraceback
from rich.tree import Tree

import _pytask
from _pytask.outcomes import Exit
from _pytask.tree_util import TREE_UTIL_LIB_DIRECTORY

if TYPE_CHECKING:
    from collections.abc import Generator
    from typing import TypeAlias

    from rich.console import Console
    from rich.console import ConsoleOptions
    from rich.console import RenderResult


__all__ = [
    "Traceback",
    "remove_traceback_from_exc_info",
]


assert pluggy.__file__ is not None
assert _pytask.__file__ is not None
_PLUGGY_DIRECTORY = Path(pluggy.__file__).parent
_PYTASK_DIRECTORY = Path(_pytask.__file__).parent


ExceptionInfo: TypeAlias = tuple[
    type[BaseException], BaseException, TracebackType | None
]
OptionalExceptionInfo: TypeAlias = (
    tuple[type[BaseException], BaseException, TracebackType | Trace | str | None]
    | tuple[None, None, None]
)


TracebackMode: TypeAlias = Literal["auto", "long", "short", "line", "native", "no"]
TRACEBACK_MODES = get_args(TracebackMode)


def _leaf_count(error: BaseException) -> int:
    if isinstance(error, BaseExceptionGroup):
        return sum(_leaf_count(child) for child in error.exceptions)
    return 1


def exception_summary(info: OptionalExceptionInfo | None) -> str:
    """Summarize a failure without formatting or expanding its traceback."""
    if not info or info[0] is None:
        return "Failed"
    error = info[1]
    label = info[0].__name__
    if isinstance(error, BaseExceptionGroup):
        count = _leaf_count(error)
        label += f" · {count} error" if count == 1 else f" · {count} errors"
    if error is not None:
        try:
            value = (
                error.message if isinstance(error, BaseExceptionGroup) else str(error)
            )
        except Exception:  # noqa: BLE001
            value = "<exception str() failed>"
        for line in value.splitlines():
            if line.strip():
                label += ": " + line.strip()
                break
    return label


class _AutoTraceback(RichTraceback):
    """Reuse Rich's syntax and locals rendering with per-frame context."""

    def _render_stack(self, stack: Stack) -> Group:
        if not stack.frames[1:-1]:
            return super()._render_stack(stack)
        middle = copy(self)
        middle.extra_lines = 0
        return Group(
            super()._render_stack(replace(stack, frames=stack.frames[:1])),
            RichTraceback._render_stack(
                middle, replace(stack, frames=stack.frames[1:-1])
            ),
            super()._render_stack(replace(stack, frames=stack.frames[-1:])),
        )


def _stack_label(stack: Stack, *, grouped: bool) -> Text:
    label = Text(stack.exc_type, style="bold red")
    if stack.exc_value:
        label.append(f": {stack.exc_value}", style="default")
    for note in getattr(stack, "notes", ()):
        label.append(f"\n{note}", style="dim")
    frames = stack.frames[-1:] if grouped else stack.frames
    for frame in frames:
        label.append(f"\n{frame.filename}:{frame.lineno} in {frame.name}", style="dim")
        if not grouped:
            source = frame.line or linecache.getline(frame.filename, frame.lineno)
            if source.strip():
                label.append(f"\n  {source.strip()}", style="default")
    if stack.syntax_error:
        syntax = stack.syntax_error
        label.append(f"\n{syntax.filename}:{syntax.lineno}\n  {syntax.line.strip()}")
    return label


def _short_trace(
    trace: Trace, *, grouped: bool = False
) -> Generator[Text | Tree, None, None]:
    """Keep cause chains, notes and group structure without repeated panels."""
    for stack in reversed(trace.stacks):
        children = getattr(stack, "exceptions", ())
        label = _stack_label(stack, grouped=grouped)
        if children:
            tree = Tree(label, guide_style="dim")
            for child in children:
                tree.add(Group(*_short_trace(child, grouped=True)))
            yield tree
        else:
            yield label
        if stack is not trace.stacks[0]:
            yield Text(
                "The above exception caused:" if stack.is_cause else "During handling:",
                style="dim",
            )


@dataclass
class Traceback:
    exc_info: OptionalExceptionInfo
    show_locals: bool = field(default_factory=lambda: Traceback._show_locals)
    mode: TracebackMode = "long"

    _show_locals: ClassVar[bool] = False
    suppress: ClassVar[tuple[Path, ...]] = (
        _PLUGGY_DIRECTORY,
        _PYTASK_DIRECTORY,
        TREE_UTIL_LIB_DIRECTORY,
    )

    def extract(self) -> Trace | None:
        """Extract a Rich trace using pytask's frame filtering and locals setting.

        Return an existing Rich trace as is, or return None for a preformatted
        string or missing exception information.
        """
        exc_info = self.exc_info
        if isinstance(exc_info[1], Exit):
            exc_info = remove_traceback_from_exc_info(exc_info)

        exc_type, exc_value, traceback = exc_info
        if isinstance(traceback, Trace):
            return traceback
        if isinstance(traceback, str) or exc_type is None or exc_value is None:
            return None

        _, _, filtered_traceback = _remove_internal_traceback_frames_from_exc_info(
            exc_info, suppress=self.suppress
        )
        assert filtered_traceback is None or isinstance(
            filtered_traceback, TracebackType
        )
        return RichTraceback.extract(
            exc_type, exc_value, filtered_traceback, show_locals=self.show_locals
        )

    def __rich_console__(
        self, console: Console, console_options: ConsoleOptions
    ) -> RenderResult:
        exc_info = self.exc_info
        if isinstance(exc_info[1], Exit):
            exc_info = remove_traceback_from_exc_info(exc_info)

        filtered_exc_info = _remove_internal_traceback_frames_from_exc_info(
            exc_info, suppress=self.suppress
        )

        kind, error, tb = filtered_exc_info
        if self.mode == "no":
            return
        if self.mode == "line":
            yield Text(exception_summary(filtered_exc_info))
            return
        if isinstance(tb, str):
            yield Text(tb)
            return
        if isinstance(tb, Trace):
            trace = tb
        elif kind is not None and error is not None:
            if self.mode == "native" or (
                isinstance(error, BaseExceptionGroup) and not hasattr(Stack, "is_group")
            ):
                yield Text("".join(format_exception(kind, error, tb)).rstrip())
                return
            trace = RichTraceback.extract(kind, error, tb, show_locals=self.show_locals)
        else:
            return

        grouped = any(getattr(stack, "exceptions", ()) for stack in trace.stacks)
        if self.mode == "short" or (
            self.mode == "auto" and grouped and not self.show_locals
        ):
            yield from _short_trace(trace)
        else:
            renderer = _AutoTraceback if self.mode == "auto" else RichTraceback
            yield renderer(trace=trace, show_locals=self.show_locals)


def remove_traceback_from_exc_info(
    exc_info: OptionalExceptionInfo,
) -> OptionalExceptionInfo:
    """Remove traceback from exception."""
    if exc_info[0] is None or exc_info[1] is None:
        return (None, None, None)
    return (exc_info[0], exc_info[1], None)


def _remove_internal_traceback_frames_from_exc_info(
    exc_info: OptionalExceptionInfo,
    suppress: tuple[Path, ...] = (
        _PLUGGY_DIRECTORY,
        TREE_UTIL_LIB_DIRECTORY,
        _PYTASK_DIRECTORY,
    ),
) -> OptionalExceptionInfo:
    """Remove internal traceback frames from exception info.

    If a non-internal traceback frame is found, return the traceback from the first
    occurrence downwards.

    """
    if isinstance(exc_info[1], Exception) and exc_info[1].__cause__ is not None:
        exc_info[1].__cause__ = _remove_internal_traceback_frames_from_exception(
            exc_info[1].__cause__
        )

    if isinstance(exc_info[2], TracebackType):
        # If exc_info[2] is TracebackType, we know exc_info is ExceptionInfo, not
        # (None, None, None)  # noqa: ERA001
        assert exc_info[0] is not None
        assert exc_info[1] is not None
        # Create properly typed tuple for type checker
        exception_info: ExceptionInfo = (exc_info[0], exc_info[1], exc_info[2])
        filtered_traceback = _filter_internal_traceback_frames(exception_info, suppress)
        exc_info = (exc_info[0], exc_info[1], filtered_traceback)
    return exc_info


def _remove_internal_traceback_frames_from_exception(
    exc: BaseException | None,
) -> BaseException | None:
    """Remove internal traceback frames from exception.

    The conversion between exceptions and ``sys.exc_info`` is explained here:
    https://stackoverflow.com/a/59041463/7523785.

    """
    if exc is None:
        return exc

    _, _, tb = _remove_internal_traceback_frames_from_exc_info(
        (type(exc), exc, exc.__traceback__)
    )
    assert tb is None or isinstance(tb, TracebackType)
    exc.__traceback__ = tb
    return exc


def _is_internal_or_hidden_traceback_frame(
    frame: TracebackType,
    exc_info: ExceptionInfo,
    suppress: tuple[Path, ...] = (
        _PLUGGY_DIRECTORY,
        TREE_UTIL_LIB_DIRECTORY,
        _PYTASK_DIRECTORY,
    ),
) -> bool:
    """Return ``True`` if traceback frame belongs to internal packages or is hidden.

    Internal packages are ``_pytask`` and ``pluggy``. A hidden frame is indicated by a
    local variable called ``__tracebackhide__ = True``.

    """
    is_hidden = frame.tb_frame.f_locals.get("__tracebackhide__", False)

    if callable(is_hidden):
        return is_hidden(exc_info)
    if is_hidden:
        return True

    path = Path(frame.tb_frame.f_code.co_filename)
    return any(root in path.parents for root in suppress)


def _filter_internal_traceback_frames(
    exc_info: ExceptionInfo, suppress: tuple[Path, ...]
) -> TracebackType | None:
    """Filter internal traceback frames from traceback.

    If the first external frame is visited, return the frame. Else return ``None``.

    """
    frame = exc_info[2]
    for frame_ in _yield_traceback_frames(frame):
        if frame_ is None or not _is_internal_or_hidden_traceback_frame(
            frame_, exc_info, suppress
        ):
            break
    return frame_


def _yield_traceback_frames(
    frame: TracebackType | None,
) -> Generator[TracebackType | None, None, None]:
    """Yield traceback frames."""
    yield frame
    assert frame
    yield from _yield_traceback_frames(frame.tb_next)
