"""Contains the code to format output on the command line."""

from __future__ import annotations

import functools
import inspect
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import Literal
from typing import cast

from rich.console import Console
from rich.console import RenderableType
from rich.padding import Padding
from rich.panel import Panel
from rich.segment import Segment
from rich.style import Style
from rich.table import Table
from rich.text import Text
from rich.theme import Theme
from rich.tree import Tree

from _pytask.data_catalog_utils import DATA_CATALOG_NAME_FIELD
from _pytask.node_protocols import PNode
from _pytask.node_protocols import PPathNode
from _pytask.node_protocols import PProvisionalNode
from _pytask.node_protocols import PTaskWithPath
from _pytask.path import shorten_path

if TYPE_CHECKING:
    from collections.abc import Callable
    from collections.abc import Iterable
    from collections.abc import Sequence

    from rich.align import AlignMethod

    from _pytask.node_protocols import PTask
    from _pytask.outcomes import CollectionOutcome
    from _pytask.outcomes import TaskOutcome


__all__ = [
    "console",
    "create_panel_title",
    "create_summary_panel",
    "create_url_style_for_path",
    "create_url_style_for_task",
    "format_strings_as_flat_tree",
    "format_task_name",
    "get_file",
    "get_icon",
    "render_to_string",
    "unify_styles",
]


_HORIZONTAL_PADDING = (0, 1, 0, 1)


_SKIPPED_PATHS = [Path(__file__).parent.joinpath("debugging.py")]
"""List[Path]: List of paths to skip when tracing down the path to the source of a task
function.

"""

ARROW_DOWN_ICON = "⬇"
ARROW_RIGHT_ICON = "↳"
BULLET_ICON = "•"
CHECK_MARK_ICON = "✓"
ELLIPSIS_ICON = "…"
FILE_ICON = "📄 "
HEART_ICON = "♥"
LINE_ICON = "───"
PYTHON_ICON = "🐍 "
SEPARATOR_ICON = "·"
TASK_ICON = "📝 "
VERTICAL_ELLIPSIS_ICON = "⋮"


_ASCII_FALLBACKS = {
    ARROW_DOWN_ICON: "v",
    ARROW_RIGHT_ICON: "->",
    BULLET_ICON: "*",
    CHECK_MARK_ICON: "+",
    ELLIPSIS_ICON: "...",
    FILE_ICON: "",
    HEART_ICON: "<3",
    LINE_ICON: "---",
    PYTHON_ICON: "",
    SEPARATOR_ICON: "-",
    TASK_ICON: "",
    VERTICAL_ELLIPSIS_ICON: ":",
}
"""Dict[str, str]: ASCII fallbacks for outputs which are not encoded in UTF-8."""


_EDITOR_URL_SCHEMES: dict[str, str] = {
    "no_link": "",
    "file": "file://{path}",
    "vscode": "vscode://file/{path}:{line_number}",
    "pycharm": "pycharm://open?file={path}&line={line_number}",
}


theme = Theme(
    {
        # Statuses
        "failed": "#BF2D2D",
        "failed.textonly": "#f2f2f2 on #BF2D2D",
        "neutral": "",
        "skipped": "#F4C041",
        "skipped.textonly": "#0c0c0c on #F4C041",
        "success": "#137C39",
        "success.textonly": "#f2f2f2 on #137C39",
        "warning": "#F4C041",
        # Help page.
        "command": "bold #137C39",
        "option": "bold #F4C041",
        "switch": "bold #D54523",
        "metavar": "bold #FFFF00",
    }
)


class _Console(Console):
    """A console which draws rules in encodings without box-drawing characters."""

    def rule(
        self,
        title: str | Text = "",
        *,
        characters: str = "─",
        style: str | Style = "rule.line",
        align: AlignMethod = "center",
    ) -> None:
        """Draw a line with an optional title.

        rich does not fall back to ASCII characters for rules without a title and raises
        an ``UnicodeEncodeError``. See https://github.com/Textualize/rich/issues/4249.

        """
        if self.options.ascii_only and not characters.isascii():
            characters = "-"
        super().rule(title, characters=characters, style=style, align=align)


console: Console = _Console(theme=theme)


def get_icon(icon: str) -> str:
    """Return the icon or its ASCII fallback if the output is not encoded in UTF-8."""
    return _ASCII_FALLBACKS[icon] if console.options.ascii_only else icon


def render_to_string(
    renderable: RenderableType,
    console: Console,
    *,
    strip_styles: bool = False,
) -> str:
    """Render text with rich to string including ANSI codes, etc..

    This function allows to render text with is not automatically printed with rich. For
    example, render warnings with colors or text in exceptions.

    """
    render_console = console
    if not strip_styles and console.no_color and console.color_system is not None:
        theme: Theme | None
        try:
            theme = Theme(console._theme_stack._entries[-1])
        except (AttributeError, IndexError, TypeError):
            theme = None
        render_console = Console(
            color_system=cast(
                "Literal['auto', 'standard', '256', 'truecolor', 'windows'] | None",
                console.color_system,
            ),
            force_terminal=True,
            width=console.width,
            no_color=False,
            markup=getattr(console, "_markup", True),
            theme=theme,
        )

    buffer = render_console.render(renderable)
    if strip_styles:
        buffer = Segment.strip_styles(buffer)
    return render_console._render_buffer(buffer)


def format_task_name(task: PTask, editor_url_scheme: str) -> Text:
    """Format a task id."""
    url_style = create_url_style_for_task(task.function, editor_url_scheme)

    if isinstance(task, PTaskWithPath):
        path, task_name = task.name.split("::")
        return Text.assemble(
            Text(path + "::", style="dim"), Text(task_name, style=url_style)
        )

    return Text(task.name, style=url_style)


def format_node_name(
    node: PNode | PProvisionalNode, paths: Sequence[Path] = ()
) -> Text:
    """Format the name of a node."""
    if isinstance(node, PPathNode):
        if node.name != node.path.as_posix():
            # For example, any node added to a data catalog has its name set to the key.
            if data_catalog_name := getattr(node, "attributes", {}).get(
                DATA_CATALOG_NAME_FIELD
            ):
                return Text(f"{data_catalog_name}::{node.name}")
            return Text(node.name)
        name = shorten_path(node.path, paths)
        return Text(name)

    if "::" in node.name:
        with suppress(Exception):
            path, rest = node.name.split("::", maxsplit=1)
            reduced_name = shorten_path(Path(path), paths)
            return Text(f"{reduced_name}::{rest}")

    # Python or other custom nodes that are not PathNodes.
    if data_catalog_name := getattr(node, "attributes", {}).get(
        DATA_CATALOG_NAME_FIELD
    ):
        return Text(f"{data_catalog_name}::{node.name}")
    return Text(node.name)


def format_strings_as_flat_tree(
    strings: Iterable[str], title: str = "", icon: str = ""
) -> str:
    """Format list of strings as flat tree."""
    tree = Tree(title)
    for name in strings:
        tree.add(Text.assemble(icon, name))
    return render_to_string(tree, console=console)


def create_url_style_for_task(
    task_function: Callable[..., Any], editor_url_scheme: str
) -> Style:
    """Create the style to add a link to a task id."""
    url_scheme = _EDITOR_URL_SCHEMES.get(editor_url_scheme, editor_url_scheme)

    if not url_scheme:
        return Style()

    try:
        info = {
            "path": get_file(task_function),
            "line_number": _get_source_lines(task_function),
        }
    except (OSError, TypeError):
        style = Style()
    else:
        style = Style(link=url_scheme.format(**info))

    return style


def create_url_style_for_path(path: Path, editor_url_scheme: str) -> Style:
    """Create the style to add a link to a task id."""
    url_scheme = _EDITOR_URL_SCHEMES.get(editor_url_scheme, editor_url_scheme)
    return (
        Style()
        if not url_scheme
        else Style(link=url_scheme.format(path=path, line_number="1"))
    )


def get_file(  # noqa: PLR0911
    function: Callable[..., Any], skipped_paths: list[Path] | None = None
) -> Path | None:
    """Get path to module where the function is defined.

    When the ``pdb`` or ``trace`` mode is activated, every task function is wrapped with
    a decorator which we need to skip to get to the underlying task function. Thus, the
    special case.

    Raises
    ------
    TypeError
        If the object is a builtin module, class, or function.

    """
    if skipped_paths is None:
        skipped_paths = _SKIPPED_PATHS

    if isinstance(function, functools.partial):
        return get_file(function.func)
    if hasattr(function, "__wrapped__"):
        source_file = inspect.getsourcefile(function)
        if source_file and Path(source_file) in skipped_paths:
            wrapped = cast("Callable[..., Any]", function.__wrapped__)
            return get_file(wrapped)
    source_file = inspect.getsourcefile(function)
    if source_file:  # pragma: no cover
        if "<stdin>" in source_file or "ipykernel" in source_file:
            return None
        if "<string>" in source_file:
            try:
                globals_dict = cast(
                    "dict[str, Any]", getattr(function, "__globals__", {})
                )
                return Path(globals_dict["__file__"]).absolute().resolve()
            except KeyError:
                return None
        return Path(source_file).absolute().resolve()
    return None


def _get_source_lines(function: Callable[..., Any]) -> int:
    """Get the source line number of the function."""
    if isinstance(function, functools.partial):
        return _get_source_lines(function.func)
    if hasattr(function, "__wrapped__"):
        wrapped = cast("Callable[..., Any]", function.__wrapped__)
        return _get_source_lines(wrapped)
    return inspect.getsourcelines(function)[1]


def unify_styles(*styles: str | Style) -> Style:
    """Unify styles."""
    parsed_styles = []
    for style in styles:
        if isinstance(style, str) and style in theme.styles:
            parsed_styles.append(theme.styles[style])
        elif isinstance(style, str):
            parsed_styles.append(Style.parse(style))
        else:
            parsed_styles.append(style)
    return Style.combine(parsed_styles)


def create_summary_panel(
    counts: dict[CollectionOutcome | TaskOutcome, int],
    outcome_enum: type[CollectionOutcome | TaskOutcome],
    description_total: str,
    *,
    dag_integrity_errors: int = 0,
) -> Panel:
    """Create a summary panel."""
    n_total = sum(counts.values())

    grid = Table.grid("", "", "")
    grid.add_row(
        Padding(str(n_total), pad=_HORIZONTAL_PADDING),
        Padding(description_total, pad=_HORIZONTAL_PADDING),
        Padding("", pad=_HORIZONTAL_PADDING),
        style="#f2f2f2",
    )
    for outcome, value in counts.items():
        if value:
            percentage = f"({100 * value / n_total:.1f}%)"
            grid.add_row(
                Padding(str(value), pad=_HORIZONTAL_PADDING),
                Padding(
                    outcome.description,
                    pad=_HORIZONTAL_PADDING,
                ),
                Padding(
                    percentage,
                    pad=_HORIZONTAL_PADDING,
                ),
                style=outcome.style_textonly,
            )

    if dag_integrity_errors:
        label = (
            "DAG integrity error"
            if dag_integrity_errors == 1
            else "DAG integrity errors"
        )
        grid.add_row(
            Padding(str(dag_integrity_errors), pad=_HORIZONTAL_PADDING),
            Padding(label, pad=_HORIZONTAL_PADDING),
            "",
            style=outcome_enum.FAIL.style_textonly,
        )

    return Panel(
        grid,
        title=create_panel_title("Summary"),
        expand=False,
        style="none",
        border_style=outcome_enum.FAIL.style
        if counts[outcome_enum.FAIL] or dag_integrity_errors
        else outcome_enum.SUCCESS.style,
    )


def create_panel_title(title: str) -> Text:
    """Create a title for a panel."""
    return Text(title, style="bold #f2f2f2")
