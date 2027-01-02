"""Contains all functions related to git."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any


def is_git_installed() -> bool:
    """Check if git is installed."""
    return shutil.which("git") is not None


def cmd_output(*cmd: str, **kwargs: Any) -> tuple[int, str, str]:
    """Execute a command and capture the output."""
    r = subprocess.run(cmd, capture_output=True, check=False, **kwargs)
    stdout = r.stdout.decode() if r.stdout is not None else ""
    stderr = r.stderr.decode() if r.stderr is not None else ""
    assert isinstance(stdout, str)
    assert isinstance(stderr, str)
    return r.returncode, stdout, stderr


def init_repo(path: Path) -> None:
    """Initialize a git repository."""
    subprocess.run(("git", "init"), check=False, cwd=path)


def zsplit(s: str) -> list[str]:
    """Split string which uses the NUL character as a separator."""
    s = s.strip("\0")
    if s:
        return s.split("\0")
    return []


def get_all_files(cwd: Path | None = None) -> list[Path]:
    """Get all files tracked by git - even new, staged files."""
    code, stdout, stderr = cmd_output("git", "ls-files", "--full-name", "-z", cwd=cwd)
    if code:
        msg = f"Could not list tracked Git files: {stderr.strip()}"
        raise RuntimeError(msg)
    str_paths = zsplit(stdout)
    return [Path(x) for x in str_paths]


def get_root(cwd: Path) -> Path | None:
    """Get the root path of a git repository.

    Git 2.25 introduced a change to ``rev-parse --show-toplevel`` that exposed
    underlying volumes for Windows drives mapped with ``SUBST``.  We use ``rev-parse
    --show-cdup`` to get the appropriate path.

    """
    code, stdout, stderr = cmd_output("git", "rev-parse", "--show-cdup", cwd=cwd)
    if code:
        if "not a git repository" in stderr.lower() and not has_git_marker(cwd):
            return None
        msg = f"Could not determine Git repository root: {stderr.strip()}"
        raise RuntimeError(msg)
    return (cwd / stdout.strip()).resolve()


def has_git_marker(path: Path) -> bool:
    """Check whether a directory or one of its parents contains Git metadata."""
    return any(has_git_marker_at(parent) for parent in (path, *path.parents))


def has_git_marker_at(path: Path) -> bool:
    """Check for a Git directory or a worktree's Git file."""
    marker = path / ".git"
    return marker.exists() or marker.is_symlink()
