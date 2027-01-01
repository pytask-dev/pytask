"""Contains the command and code for drawing the DAG."""

from __future__ import annotations

import enum
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import cast

import click
from rich.text import Text

from _pytask.click import ColoredCommand
from _pytask.click import EnumChoice
from _pytask.compat import check_for_optional_program
from _pytask.compat import import_optional_dependency
from _pytask.config.converters import _resolve_source_path
from _pytask.config.runtime import prepare_programmatic_invocation
from _pytask.config.runtime import reset_active_invocation
from _pytask.config.runtime import set_active_invocation
from _pytask.console import console
from _pytask.dag import create_dag
from _pytask.exceptions import CollectionError
from _pytask.exceptions import ConfigurationError
from _pytask.exceptions import ResolvingDependenciesError
from _pytask.outcomes import ExitCode
from _pytask.pluginmanager import get_plugin_manager
from _pytask.pluginmanager import hookimpl
from _pytask.pluginmanager import storage
from _pytask.session import Session
from _pytask.shared import reduce_names_of_multiple_nodes
from _pytask.traceback import Traceback

if TYPE_CHECKING:
    import networkx as nx

    from _pytask.config.schema import ConfigSchema
    from _pytask.config.schema import ConversionContext
    from _pytask.dag_graph import DAG


class _RankDirection(enum.Enum):
    TB = "TB"
    LR = "LR"
    BT = "BT"
    RL = "RL"


@hookimpl(tryfirst=True)
def pytask_extend_command_line_interface(cli: click.Group) -> None:
    """Extend the command line interface."""
    cli.add_command(dag)


_HELP_TEXT_LAYOUT: str = (
    "The layout determines the structure of the graph. Here you find an overview of "
    "all available layouts: https://graphviz.org/docs/layouts."
)


_HELP_TEXT_OUTPUT: str = (
    "The output path of the visualization. The format is inferred from the file "
    "extension."
)


_HELP_TEXT_RANK_DIRECTION: str = (
    "The direction of the directed graph. It can be ordered from top to bottom, TB, "
    "left to right, LR, bottom to top, BT, or right to left, RL."
)


def _parse_output_path(value: Any, context: ConversionContext) -> Path:
    return Path(
        click.Path(file_okay=True, dir_okay=False)(_resolve_source_path(value, context))
    )


@hookimpl
def pytask_register_config_options(schema: ConfigSchema) -> None:
    """Register DAG configuration options."""
    from _pytask.config.schema import Option  # noqa: PLC0415

    schema.register(
        Option[str](
            "layout",
            default="dot",
            help=_HELP_TEXT_LAYOUT,
            commands=("dag",),
            cli=click.Option(["-l", "--layout"]),
        ),
        Option[Path](
            "output_path",
            default=Path("dag.pdf"),
            converter=_parse_output_path,
            help=_HELP_TEXT_OUTPUT,
            commands=("dag",),
            cli=click.Option(["-o", "--output-path"]),
        ),
        Option[_RankDirection](
            "rank_direction",
            default=_RankDirection.TB,
            help=_HELP_TEXT_RANK_DIRECTION,
            commands=("dag",),
            cli=click.Option(
                ["-r", "--rank-direction"], type=EnumChoice(_RankDirection)
            ),
        ),
    )


@click.command(cls=ColoredCommand)
def dag(**raw_config: Any) -> int:
    """Create a visualization of the directed acyclic graph."""
    try:
        pm = storage.get()
        config = pm.hook.pytask_configure(pm=pm, raw_config=raw_config)
        session = Session.from_config(config)

    except (ConfigurationError, Exception):  # noqa: BLE001  # pragma: no cover
        console.print_exception()
        session = Session(exit_code=ExitCode.CONFIGURATION_FAILED)

    else:
        try:
            session.hook.pytask_log_session_header(session=session)
            import_optional_dependency("networkx")
            import_optional_dependency("pygraphviz")
            check_for_optional_program(
                session.config["layout"],
                extra="The layout program is part of the graphviz package which you "
                "can install with conda.",
            )
            session.hook.pytask_collect(session=session)
            session.dag = create_dag(session=session)
            dag = _to_visualization_graph(session)
            _write_graph(dag, session.config["output_path"], session.config["layout"])

        except CollectionError:  # pragma: no cover
            session.exit_code = ExitCode.COLLECTION_FAILED

        except ResolvingDependenciesError:  # pragma: no cover
            session.exit_code = ExitCode.DAG_FAILED

        except Exception:  # noqa: BLE001
            session.exit_code = ExitCode.FAILED
            console.print()
            console.print(Traceback(sys.exc_info()))
            console.rule(style="failed")

    if hasattr(session.hook, "pytask_unconfigure"):
        session.hook.pytask_unconfigure(session=session)
    sys.exit(session.exit_code)


def build_dag(raw_config: dict[str, Any]) -> nx.DiGraph:
    """Build the DAG.

    This function is the programmatic interface to ``pytask dag``.

    Parameters
    ----------
    raw_config : dict[str, Any]
        The configuration usually received from the CLI. For example, use ``{"paths":
        "example-directory/"}`` to collect tasks from a directory.

    Returns
    -------
    nx.DiGraph
        A refined DAG which can be customized or converted to ``pygraphviz.AGraph``
        before exporting.

    """
    try:
        pm = get_plugin_manager()
        storage.store(pm)

        token = None
        if "command" not in raw_config:
            invocation = prepare_programmatic_invocation(raw_config, command="dag")
            token = set_active_invocation(invocation)
        try:
            config = pm.hook.pytask_configure(pm=pm, raw_config=raw_config)
        finally:
            if token is not None:
                reset_active_invocation(token)

        session = Session.from_config(config)

    except (ConfigurationError, Exception) as e:  # pragma: no cover
        console.print_exception()
        msg = "Failed to configure session for dag."
        raise ConfigurationError(msg) from e

    else:
        session.hook.pytask_log_session_header(session=session)
        import_optional_dependency("networkx")
        import_optional_dependency("pygraphviz")
        check_for_optional_program(
            session.config["layout"],
            extra="The layout program is part of the graphviz package that you "
            "can install with conda.",
        )
        session.hook.pytask_collect(session=session)
        session.dag = create_dag(session=session)
        if hasattr(session.hook, "pytask_unconfigure"):
            session.hook.pytask_unconfigure(session=session)
        return _to_visualization_graph(session)


def _refine_dag(session: Session) -> DAG:
    """Refine the dag for plotting."""
    dag = _shorten_node_labels(session.dag, session.config["paths"])
    return _clean_dag(dag)


def _to_visualization_graph(session: Session) -> nx.DiGraph:
    """Convert the internal DAG to a styled networkx graph for visualization."""
    nx = cast("Any", import_optional_dependency("networkx"))
    dag = _refine_dag(session).to_networkx()
    dag.graph["graph"] = {"rankdir": session.config["rank_direction"].name}
    shapes = {name: "hexagon" if "::task_" in name else "box" for name in dag.nodes}
    nx.set_node_attributes(dag, shapes, "shape")
    return dag


def _shorten_node_labels(dag: DAG, paths: list[Path]) -> DAG:
    """Shorten the node labels in the graph for a better experience."""
    node_names = dag.nodes
    short_names = reduce_names_of_multiple_nodes(node_names, dag, paths)
    short_names = [i.plain if isinstance(i, Text) else i for i in short_names]
    old_to_new = dict(zip(node_names, short_names, strict=False))
    return dag.relabel_nodes(old_to_new)


def _clean_dag(dag: DAG) -> DAG:
    """Clean the DAG."""
    return dag


def _write_graph(dag: nx.DiGraph, path: Path, layout: str) -> None:
    """Write the graph to disk."""
    nx = cast("Any", import_optional_dependency("networkx"))
    path.parent.mkdir(exist_ok=True, parents=True)
    graph = nx.nx_agraph.to_agraph(dag)
    graph.draw(path, prog=layout)
    console.print()
    console.print(f"Written to {path}.")
