from __future__ import annotations

import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any
from typing import NamedTuple

import pytest
from click.testing import CliRunner
from packaging import version

import _pytask.config as pytask_config
from pytask import console
from pytask import hookimpl
from pytask import storage

if TYPE_CHECKING:
    from nbmake.pytest_items import NotebookItem as _NotebookItem

NotebookItem: type[Any] | None
try:
    from nbmake.pytest_items import NotebookItem as _NotebookItem
except ImportError:
    NotebookItem = None
else:
    NotebookItem = _NotebookItem


@pytest.fixture(autouse=True)
def _add_objects_to_doctest_namespace(doctest_namespace):
    doctest_namespace["Path"] = Path


@pytest.fixture(autouse=True, scope="session")
def _path_for_snapshots():
    console.width = 80


def _remove_variable_info_from_output(data: str, path: Any) -> str:  # noqa: ARG001
    lines = data.splitlines()

    # Remove dynamic versions.
    index_root = next(i for i, line in enumerate(lines) if line.startswith("Root:"))
    new_info_line = " ".join(line.strip() for line in lines[1:index_root])
    for platform in ("linux", "win32", "darwin"):
        new_info_line = new_info_line.replace(platform, "<platform>")
    pattern = re.compile(version.VERSION_PATTERN, flags=re.IGNORECASE | re.VERBOSE)
    new_info_line = re.sub(pattern=pattern, repl="<version>", string=new_info_line)
    new_info_line = new_info_line.replace("pluggy  <version>", "pluggy <version>")

    # Remove dynamic root path
    index_collected = next(
        i for i, line in enumerate(lines) if line.startswith("Collected")
    )
    new_root_line = "Root: <path>"

    new_lines = [lines[0], new_info_line, new_root_line, *lines[index_collected:]]
    return "\n".join(new_lines)


@pytest.fixture
def snapshot_cli(snapshot):
    return snapshot.with_defaults(matcher=_remove_variable_info_from_output)


class SysPathsSnapshot:
    """A snapshot for sys.path."""

    def __init__(self) -> None:
        self.__saved = sys.path.copy(), sys.meta_path.copy()

    def restore(self) -> None:
        sys.path[:], sys.meta_path[:] = self.__saved


class SysModulesSnapshot:
    """A snapshot for sys.modules."""

    def __init__(self) -> None:
        self.__saved = sys.modules.copy()

    def restore(self) -> None:
        sys.modules.clear()
        sys.modules.update(self.__saved)


@contextmanager
def restore_sys_path_and_module_after_test_execution():
    sys_path_snapshot = SysPathsSnapshot()
    sys_modules_snapshot = SysModulesSnapshot()
    yield
    sys_modules_snapshot.restore()
    sys_path_snapshot.restore()


@pytest.fixture(autouse=True)
def _restore_sys_path_and_module_after_test_execution():
    """Restore sys.path and sys.modules after every test execution.

    This fixture became necessary because most task modules in the tests are named
    `task_example`. Since the change in #424, the same module is not reimported which
    solves errors with parallelization. At the same time, modules with the same name in
    the tests are overshadowing another and letting tests fail.

    The changes to `sys.path` might not be necessary to restore, but we do it anyways.

    """
    with restore_sys_path_and_module_after_test_execution():
        yield


class CustomCliRunner(CliRunner):
    def invoke(self, *args, **kwargs):
        """Restore sys.path and sys.modules after an invocation."""
        storage.create()
        with restore_sys_path_and_module_after_test_execution():
            return super().invoke(*args, **kwargs)


@pytest.fixture
def runner():
    return CustomCliRunner()


class Result(NamedTuple):
    """A named tuple to store the result of a command."""

    exit_code: int
    stdout: str
    stderr: str


def run_in_subprocess(cmd: tuple[str, ...], cwd: Path | None = None) -> Result:
    """Run a command in a subprocess and return the output."""
    result = subprocess.run(
        cmd,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        env=os.environ | {"PYTHONIOENCODING": "utf-8", "TERM": "unknown"}
        if sys.platform == "win32"
        else None,
        encoding="utf-8" if sys.platform == "win32" else None,
    )
    return Result(
        exit_code=result.returncode, stdout=result.stdout, stderr=result.stderr
    )


def pytest_collection_modifyitems(session, config, items) -> None:  # noqa: ARG001
    """Add markers to Jupyter notebook tests."""
    if NotebookItem is None:
        return
    for item in items:
        if isinstance(item, NotebookItem):
            if item.path.name == "test_task_generator.ipynb":
                continue
            item.add_marker(pytest.mark.xfail(reason="The tests are flaky."))


@contextmanager
def enter_directory(path: Path):
    """Enter a directory and return to the old one after the context is left."""
    old_cwd = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old_cwd)


def noop() -> None:
    """A no-op function for use in tests that need a Task with a function."""


def pytest_addoption(parser):
    parser.addoption(
        "--experimental-execution",
        action="store_true",
        help="Default in-process pytask builds to the experimental execution engine.",
    )


@pytest.fixture(autouse=True)
def _execution_engine(pytestconfig, monkeypatch):
    if not pytestconfig.getoption("--experimental-execution"):
        return

    configure = pytask_config.pytask_configure

    @hookimpl
    def pytask_configure(pm, raw_config):
        __tracebackhide__ = True
        # Both the CLI and build() arrive here. Respect explicit engine choices.
        raw_config.setdefault("experimental", {"execution-engine": True})
        return configure(pm, raw_config)

    monkeypatch.setattr(pytask_config, "pytask_configure", pytask_configure)
