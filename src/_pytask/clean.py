"""Add a command to clean the project from files unknown to pytask."""

from __future__ import annotations

import enum
import itertools
import shutil
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any

import click

from _pytask.click import ColoredCommand
from _pytask.click import EnumChoice
from _pytask.config_utils import get_linked_paths
from _pytask.console import console
from _pytask.dag import create_dag
from _pytask.exceptions import CollectionError
from _pytask.exceptions import ExecutionError
from _pytask.git import get_all_files
from _pytask.git import get_root
from _pytask.git import has_git_marker
from _pytask.git import has_git_marker_at
from _pytask.git import is_git_installed
from _pytask.lockfile import LockfileState
from _pytask.lockfile import get_lockfile_paths
from _pytask.node_protocols import PPathNode
from _pytask.node_protocols import PTask
from _pytask.node_protocols import PTaskWithPath
from _pytask.nodes import DirectoryNode
from _pytask.outcomes import ExitCode
from _pytask.path import find_common_ancestor
from _pytask.path import is_non_local_path
from _pytask.path import is_symlink_or_junction
from _pytask.path import relative_to
from _pytask.pluginmanager import hookimpl
from _pytask.pluginmanager import storage
from _pytask.provisional_utils import collect_provisional_nodes
from _pytask.session import DiscoveryState
from _pytask.session import Session
from _pytask.shared import to_list
from _pytask.traceback import Traceback
from _pytask.tree_util import tree_leaves
from _pytask.tree_util import tree_map_with_path
from _pytask.typing import is_task_generator

if TYPE_CHECKING:
    from collections.abc import Generator
    from collections.abc import Iterable
    from pathlib import Path
    from typing import NoReturn


class _CleanMode(enum.Enum):
    DRY_RUN = "dry-run"
    FORCE = "force"
    INTERACTIVE = "interactive"


_DEFAULT_EXCLUDE: list[str] = [".git", ".git/*"]


_HELP_TEXT_MODE = (
    "Choose 'dry-run' to print the paths of files/directories which would be removed, "
    "'interactive' for a confirmation prompt for every path, and 'force' to remove all "
    "unknown paths at once."
)


@hookimpl(tryfirst=True)
def pytask_extend_command_line_interface(cli: click.Group) -> None:
    """Extend the command line interface."""
    cli.add_command(clean)


@hookimpl
def pytask_parse_config(config: dict[str, Any]) -> None:
    """Parse the configuration."""
    config["exclude"] = (
        to_list(config["exclude"])
        + _DEFAULT_EXCLUDE
        # Adding the cache folder to the exclude list.
        + [config["root"].joinpath(".pytask", "*").as_posix()]
    )


@click.command(cls=ColoredCommand)
@click.option(
    "-d",
    "--directories",
    is_flag=True,
    default=False,
    help="Remove whole directories.",
)
@click.option(
    "-e",
    "--exclude",
    metavar="PATTERN",
    multiple=True,
    type=str,
    help="A filename pattern to exclude files from the cleaning process.",
)
@click.option(
    "--mode",
    default=_CleanMode.DRY_RUN,
    type=EnumChoice(_CleanMode),
    help=_HELP_TEXT_MODE,
)
@click.option(
    "-q",
    "--quiet",
    is_flag=True,
    help="Do not print the names of the removed paths.",
    default=False,
)
def clean(**raw_config: Any) -> NoReturn:
    """Clean the provided paths by removing files unknown to pytask."""
    pm = storage.get()
    raw_config["command"] = "clean"

    try:
        # Duplication of the same mechanism in `pytask.build`.
        config = pm.hook.pytask_configure(pm=pm, raw_config=raw_config)
        session = Session.from_config(config)

    except Exception:  # noqa: BLE001  # pragma: no cover
        session = Session(exit_code=ExitCode.CONFIGURATION_FAILED)
        console.print(Traceback(sys.exc_info()))

    else:
        try:
            session.hook.pytask_log_session_header(session=session)
            _collect_and_clean(session)

        except CollectionError:
            session.exit_code = ExitCode.COLLECTION_FAILED
            console.rule(style="failed")

        except ExecutionError:
            session.exit_code = ExitCode.FAILED
            console.print("[failed]Task discovery failed. Cleanup aborted.[/failed]")

        except Exception:  # noqa: BLE001  # pragma: no cover
            console.print(Traceback(sys.exc_info()))
            console.rule(style="failed")
            session.exit_code = ExitCode.FAILED

    session.hook.pytask_unconfigure(session=session)
    sys.exit(session.exit_code)


@dataclass(eq=False)
class _GitProtection:
    """Share repository boundaries between task collection and deletion."""

    root: Path | None
    tracked: set[Path]

    @classmethod
    def from_root(cls, root: Path) -> _GitProtection:
        """Read the Git index before importing any task modules."""
        if not is_git_installed():
            if has_git_marker(root):
                msg = "Git is required to clean a Git repository safely."
                raise RuntimeError(msg)
            return cls(None, set())

        git_root = get_root(root)
        if git_root is None:
            return cls(None, set())
        return cls(git_root, {git_root / path for path in get_all_files(git_root)})

    def protects_directory(self, path: Path) -> bool:
        """Skip Git metadata, nested repositories, worktrees and submodules."""
        return (
            path.name.lower() == ".git"
            or path in self.tracked
            or (path != self.root and has_git_marker_at(path))
        )

    def protects_selection(self, path: Path) -> bool:
        """Check whether an explicit path starts inside another repository."""
        for parent in (path, *path.parents):
            if parent == self.root:
                break
            if parent.is_dir() and self.protects_directory(parent):
                return True
        return False

    @hookimpl(tryfirst=True)
    def pytask_ignore_collect(self, path: Path) -> bool | None:
        """Prune protected subtrees before collecting modules or running generators."""
        if is_symlink_or_junction(path) or (
            path.is_dir() and self.protects_directory(path)
        ):
            return True
        return None


def _collect_and_clean(session: Session) -> None:
    """Apply the same boundaries before discovery and during removal."""
    paths = _skip_linked_paths(session.config["paths"])
    if not paths:
        return

    git = _GitProtection.from_root(session.config["root"])
    session.config["paths"] = [p for p in paths if not git.protects_selection(p)]
    if not session.config["paths"]:
        return

    pm = session.config["pm"]
    pm.register(git)
    try:
        session.hook.pytask_collect(session=session)
        if any(is_task_generator(task) for task in session.tasks):
            _discover_tasks(session)
    finally:
        pm.unregister(git)
    _clean_paths(session, git)


def _discover_tasks(session: Session) -> None:
    """Run generators using build simulation before deciding whether to delete."""
    root = session.config["root"]
    lockfile, _ = get_lockfile_paths(root)
    session.config.update(
        dry_run=True,
        explain=False,
        force=False,
        lockfile_path=lockfile,
        lockfile_state=LockfileState.from_path(lockfile, root),
    )
    discovery = DiscoveryState()
    session._discovery = discovery
    console.print("Running task generators to discover dependencies and products.")
    session.dag = create_dag(session=session)
    session.hook.pytask_execute(session=session)

    if (
        session.n_tasks_failed
        or session.should_stop
        or session.exit_code != ExitCode.OK
    ):
        raise ExecutionError

    # Include nested generators added while the scheduler was running.
    unresolved = [
        task.name
        for task in session.tasks
        if is_task_generator(task) and task.signature not in discovery.expanded
    ]
    if unresolved:
        if session.config["mode"] != _CleanMode.DRY_RUN:
            session.config["mode"] = _CleanMode.DRY_RUN
            session.exit_code = ExitCode.FAILED
            console.print(
                "[warning]Falling back to dry-run. No files will be removed.[/warning]"
            )
        console.print(
            "[warning]Warning: The following generators did not run. "
            "The preview may include required files.[/warning]"
        )
        for name in unresolved:
            console.print(f"  {name}", markup=False)


def _clean_paths(session: Session, git: _GitProtection) -> None:
    """Find and optionally remove paths unknown to the collected tasks."""
    known_paths = _collect_all_paths_known_to_pytask(session) | git.tracked
    unknown_paths = _find_all_unknown_paths(session, known_paths, git)
    common_ancestor = find_common_ancestor(*unknown_paths, *session.config["paths"])

    if unknown_paths:
        targets = "Files"
        if session.config["directories"]:
            targets += " and directories"
        if (
            session._discovery is not None
            and session.config["mode"] == _CleanMode.DRY_RUN
        ):
            console.print(f"\n{targets} in the cleanup preview:\n")
        else:
            console.print(f"\n{targets} which can be removed:\n")
        for path in unknown_paths:
            short_path = relative_to(path, common_ancestor)
            if session.config["mode"] == _CleanMode.DRY_RUN:
                console.print(f"Would remove {short_path}")
            else:
                should_be_deleted = session.config[
                    "mode"
                ] == _CleanMode.FORCE or click.confirm(
                    f"Would you like to remove {short_path}?"
                )
                if should_be_deleted:
                    if not session.config["quiet"]:
                        console.print(f"Remove {short_path}")
                    if path.is_dir() and not is_symlink_or_junction(path):
                        shutil.rmtree(path)
                    else:
                        path.unlink()
    else:
        console.print()
        console.print("There are no files and directories which can be deleted.")

    console.print()
    console.rule(style="default")


def _skip_linked_paths(paths: list[Path]) -> list[Path]:
    """Skip CLI and configured paths that traverse links.

    The paths in the configuration are resolved. Without this step, pytask would clean
    the target of the link.

    """
    linked_paths = get_linked_paths(click.get_current_context())
    for link in linked_paths.values():
        console.print(
            f"\nSkip {link} because it is a link. Pass the target of "
            "the link to clean it."
        )
    return [path for path in paths if path not in linked_paths]


def _collect_all_paths_known_to_pytask(
    session: Session,
) -> set[Path]:
    """Collect all paths from the session which are known to pytask.

    Paths belong to tasks and nodes and configuration values.

    """
    known_files: set[Path] = set()
    for task in session.tasks:
        known_files.update(_yield_paths_from_task(session, task))
    known_files.update(_collect_root_directories_of_directory_nodes(session))
    if session._discovery is not None:
        known_files.update(session._discovery.directory_roots)

    # If a path goes through a link, its target must be kept as well.
    known_files.update(
        [path.resolve() for path in known_files if not is_non_local_path(path)]
    )

    known_directories: set[Path] = set()
    for path in known_files:
        known_directories.update(path.parents)

    known_paths = known_files | known_directories

    if session.config["config"]:
        known_paths.add(session.config["config"])
    known_paths.add(session.config["root"])
    known_paths.update(get_lockfile_paths(session.config["root"]))

    return known_paths


def _yield_paths_from_task(
    session: Session, task: PTask
) -> Generator[Path, None, None]:
    """Yield all paths attached to a task.

    Provisional nodes are resolved to the files which exist right now.

    """
    if isinstance(task, PTaskWithPath):
        yield task.path
    for attribute in ("depends_on", "produces"):
        nodes = tree_map_with_path(
            lambda p, x: collect_provisional_nodes(session, task, x, p),
            getattr(task, attribute),
        )
        for node in tree_leaves(nodes):
            if isinstance(node, PPathNode):
                yield node.path


def _collect_root_directories_of_directory_nodes(session: Session) -> set[Path]:
    """Collect the root directories of all directory nodes.

    They are needed even if no files match the pattern right now.

    """
    root_directories: set[Path] = set()
    for task in session.tasks:
        for node in tree_leaves((task.depends_on, task.produces)):
            if isinstance(node, DirectoryNode) and node.root_dir is not None:
                root_directories.update((node.root_dir, node.root_dir.resolve()))
    return root_directories


def _find_all_unknown_paths(
    session: Session,
    known_paths: set[Path],
    git: _GitProtection,
) -> list[Path]:
    """Find all unknown paths.

    First, create a tree of `_RecursivePathNode`. Then, create a list of unknown
    paths and potentially take short-cuts if complete directories can be deleted.

    """
    recursive_nodes = [
        _RecursivePathNode.from_path(
            path,
            known_paths,
            session.config["exclude"],
            git,
        )
        for path in session.config["paths"]
    ]
    return list(
        itertools.chain.from_iterable(
            [
                _find_all_unknown_paths_per_recursive_node(
                    node, session.config["directories"]
                )
                for node in recursive_nodes
            ]
        )
    )


@dataclass(repr=False)
class _RecursivePathNode:
    """A class for a path to a file or directory which recursively instantiates itself.

    The problem is that we want to take a short-cut for unknown directories with only
    unknown contents and offer to remove the whole directory instead of all included
    files. Then, the directory node must be aware of its child nodes and be able to
    query whether all child nodes are unknown.

    Thus, this class creates subsequent nodes for all subsequent paths if it is a
    directory and stores the nodes of children.

    """

    path: Path
    sub_nodes: list[_RecursivePathNode]
    is_dir: bool
    is_file: bool
    is_unknown: bool

    @classmethod
    def from_path(
        cls,
        path: Path,
        known_paths: Iterable[Path],
        exclude: tuple[str, ...],
        git: _GitProtection,
    ) -> _RecursivePathNode:
        """Create a node from a path.

        While instantiating the class, subordinate nodes are spawned for all paths
        inside a directory.

        Links to directories are treated like files. Their contents belong to another
        location, possibly outside the project, and must not be removed.

        Protected directories are kept even if all of their contents are unknown.

        """
        is_link = is_symlink_or_junction(path)
        is_dir = path.is_dir() and not is_link
        is_file = path.is_file() or (is_link and path.is_dir())

        # A nested repository, worktree or submodule owns its contents. Never
        # descend into it or remove a parent directory containing it.
        if is_dir and git.protects_directory(path):
            return cls(path, [], is_dir, is_file, False)

        # Spawn subnodes for a directory, but only if the directory is not excluded.
        sub_nodes = (
            [
                _RecursivePathNode.from_path(
                    p,
                    known_paths,
                    exclude,
                    git,
                )
                for p in path.iterdir()
            ]
            if is_dir
            # Do not collect sub files and folders for excluded folders.
            and not any(path.match(pattern) for pattern in exclude)
            else []
        )

        is_unknown_file = is_file and not (
            path in known_paths
            # The project might refer to the target instead of the link.
            or (is_link and path.resolve() in known_paths)
            # Excluded files are also known.
            or any(path.match(pattern) for pattern in exclude)
        )
        is_unknown_directory = (
            is_dir
            and path not in known_paths
            # True for folders and ignored folders without any sub nodes.
            and all(node.is_unknown for node in sub_nodes)
            # True for not ignored paths.
            and not any(path.match(pattern) for pattern in exclude)
        )
        is_unknown = is_unknown_file or is_unknown_directory

        return cls(path, sub_nodes, is_dir, is_file, is_unknown)

    def __repr__(self) -> str:
        return f"<Node at {self.path} is {'unknown' if self.is_unknown else 'known'}>"


def _find_all_unknown_paths_per_recursive_node(
    node: _RecursivePathNode, include_directories: bool
) -> Generator[Path, None, None]:
    """Return unknown paths per recursive file node.

    If ``--directories`` is given, take a short-cut and return only the path of the
    directory and not the path of every single file in it.

    """
    if node.is_unknown and (node.is_file or (node.is_dir and include_directories)):
        yield node.path
    else:
        for n in node.sub_nodes:
            yield from _find_all_unknown_paths_per_recursive_node(
                n, include_directories
            )
