"""Contains utility functions for warnings."""

from __future__ import annotations

import functools
import importlib
import re
import sys
import textwrap
import warnings
from contextlib import contextmanager
from typing import TYPE_CHECKING
from typing import Any
from typing import NamedTuple
from typing import cast

from _pytask.mark_utils import get_marks
from _pytask.outcomes import Exit
from _pytask.run_state import SHARED_CAPTURE

if TYPE_CHECKING:
    from collections.abc import Generator
    from collections.abc import Mapping

    from _pytask.node_protocols import PTask
    from _pytask.session import Session


__all__ = [
    "WarningReport",
    "catch_configured_warnings",
    "catch_warnings_for_item",
    "parse_filterwarnings",
    "parse_warning_filter",
]


class WarningReport(NamedTuple):
    message: str
    fs_location: tuple[str, int]
    id_: str | None


class PytaskWarning(UserWarning):
    """Warning about a potentially unintended pytask configuration."""


class PytaskDeprecationWarning(DeprecationWarning):
    """A pytask deprecation, including deprecations in option converters."""


@functools.lru_cache(maxsize=50)
def parse_warning_filter(  # noqa: C901
    arg: str, *, escape: bool
) -> tuple[warnings._ActionKind, str, type[Warning], str, int]:
    """Parse a warnings filter string.

    This is copied from warnings._setoption with the following changes:

    - Does not apply the filter.
    - Escaping is optional.
    - Raises UsageError so we get nice error messages on failure.

    """
    __tracebackhide__ = True
    error_template = textwrap.dedent(
        f"""\
        while parsing the following warning configuration:
          {arg}
        This error occurred:
        {{error}}
        """
    )

    if not isinstance(arg, str):
        raise Exit(error_template.format(error="arg is not a string."))

    parts = arg.split(":")
    if len(parts) > 5:  # noqa: PLR2004
        doc_url = (
            "https://docs.python.org/3/library/warnings.html#describing-warning-filters"
        )
        error = textwrap.dedent(
            f"""\
            Too many fields ({len(parts)}), expected at most 5 separated by colons:
              action:message:category:module:line
            For more information please consult: {doc_url}
            """
        )
        raise Exit(error_template.format(error=error))

    while len(parts) < 5:  # noqa: PLR2004
        parts.append("")
    action_, message, category_, module, lineno_ = (s.strip() for s in parts)
    try:
        action: warnings._ActionKind
        action = warnings._getaction(action_)  # type: ignore[attr-defined]
    except warnings._OptionError as e:
        raise Exit(error_template.format(error=str(e)))  # noqa: B904
    try:
        category: type[Warning] = _resolve_warning_category(category_)
    except Exit as e:
        raise Exit(str(e))  # noqa: B904
    if message and escape:
        message = re.escape(message)
    if module and escape:
        module = re.escape(module) + r"\Z"
    if lineno_:
        try:
            lineno = int(lineno_)
            if lineno < 0:
                msg = "number is negative"
                raise ValueError(msg)  # noqa: TRY301
        except ValueError as e:
            raise Exit(  # noqa: B904
                error_template.format(error=f"invalid lineno {lineno_!r}: {e}")
            )
    else:
        lineno = 0
    return action, message, category, module, lineno


def _resolve_warning_category(category: str) -> type[Warning]:
    """Resolve the category of a warning.

    Copied from `warnings._getcategory`, but changed so it lets exceptions
    (specially ImportErrors) propagate so we can get access to their tracebacks (pytest-
    dev/pytask/#9218).

    """
    __tracebackhide__ = True
    if not category:
        return Warning

    if "." not in category:
        import builtins as m  # noqa: PLC0415

        klass = category
    else:
        module, _, klass = category.rpartition(".")
        m = importlib.import_module(module)
    cat = getattr(m, klass)
    if not issubclass(cat, Warning):
        msg = f"{cat} is not a Warning subclass"
        raise TypeError(msg)
    return cast("type[Warning]", cat)


def warning_record_to_str(warning_message: warnings.WarningMessage) -> str:
    """Convert a warnings.WarningMessage to a string."""
    return warnings.formatwarning(
        message=warning_message.message,
        category=warning_message.category,
        filename=warning_message.filename,
        lineno=warning_message.lineno,
        line=warning_message.line,
    )


def parse_filterwarnings(x: str | list[str] | None) -> list[str]:
    """Parse and validate configured warning filters."""
    if x is None:
        return []
    if isinstance(x, (list, tuple)):
        filters = [i.strip() for i in x]
        for item in filters:
            parse_warning_filter(item, escape=False)
        return filters
    msg = "'filterwarnings' must be a str, list[str] or None."
    raise TypeError(msg)


@contextmanager
def catch_configured_warnings(
    config: Mapping[str, Any], *, record: bool
) -> Generator[list[warnings.WarningMessage] | None, None, None]:
    """Apply configured warning filters in a warnings-catching context."""
    with warnings.catch_warnings(record=record) as log:
        for arg in parse_filterwarnings(config.get("filterwarnings")):
            warnings.filterwarnings(*parse_warning_filter(arg, escape=False))

        yield log


@contextmanager
def capture_task_warnings(
    task: PTask,
    filters: tuple[str, ...],
    reports: list[WarningReport],
    *,
    exclusive_process: bool,
) -> Generator[None, None, None]:
    """Keep process-global warning state untouched during concurrent calls."""
    marks = get_marks(task, "filterwarnings")
    if not exclusive_process and not context_aware_warnings():
        if marks:
            msg = (
                f"Task {task.name!r} uses filterwarnings in a shared process. "
                "Choose a process executor or start Python 3.14+ with "
                "-X context_aware_warnings=1."
            )
            raise ValueError(msg)
        yield
        return

    with catch_configured_warnings({"filterwarnings": filters}, record=True) as log:
        assert log is not None
        for mark in marks:
            for arg in mark.args:
                warnings.filterwarnings(*parse_warning_filter(arg, escape=False))
        try:
            yield
        finally:
            reports.extend(
                WarningReport(
                    message=warning_record_to_str(record),
                    fs_location=(record.filename, record.lineno),
                    id_=getattr(task, "display_name", task.name),
                )
                for record in log
            )


def context_aware_warnings() -> bool:
    """Check the interpreter flag in the process executing the task."""
    return bool(getattr(sys.flags, "context_aware_warnings", False))


@contextmanager
def catch_warnings_for_item(
    session: Session,
    task: PTask | None = None,
    when: str | None = None,
) -> Generator[None, None, None]:
    """Context manager that catches warnings generated in the contained execution block.

    ``item`` can be None if we are not in the context of an item execution.

    """
    if task is not None and session.config.stash.get(SHARED_CAPTURE, None):
        # Inline generators can overlap pool workers in the same process.
        with capture_task_warnings(
            task,
            tuple(session.config["filterwarnings"]),
            session.warnings,
            exclusive_process=False,
        ):
            yield
        return
    with catch_configured_warnings(session.config, record=True) as log:
        assert log is not None

        # apply filters from "filterwarnings" marks
        if task is not None:
            for mark in get_marks(task, "filterwarnings"):
                for arg in mark.args:
                    warnings.filterwarnings(*parse_warning_filter(arg, escape=False))

        yield

        id_ = task.name if task is not None else when

        for warning_message in log:
            fs_location = warning_message.filename, warning_message.lineno
            session.warnings.append(
                WarningReport(
                    message=warning_record_to_str(warning_message),
                    fs_location=fs_location,
                    id_=id_,
                )
            )
