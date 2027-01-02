from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

from _pytask import git
from _pytask.git import init_repo
from pytask import ExitCode
from pytask import cli
from tests.conftest import enter_directory


@pytest.fixture
def project(tmp_path):
    """Create a sample project to be cleaned."""
    content = """
    import pytask
    from pathlib import Path

    def task_write_text(path=Path("in.txt"), produces=Path("out.txt")):
        produces.write_text("a")
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(content))
    tmp_path.joinpath("in.txt").touch()

    tmp_path.joinpath("to_be_deleted_file_1.txt").touch()
    tmp_path.joinpath("to_be_deleted_folder_1").mkdir()
    tmp_path.joinpath("to_be_deleted_folder_1", "to_be_deleted_file_2.txt").touch()

    return tmp_path


@pytest.fixture
def git_project(tmp_path):
    """Create a sample project to be cleaned."""
    content = """
    import pytask
    from pathlib import Path

    def task_write_text(path=Path("in_tracked.txt"), produces=Path("out.txt")):
        produces.write_text("a")
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(content))
    tmp_path.joinpath("in_tracked.txt").touch()
    tmp_path.joinpath("tracked.txt").touch()

    init_repo(tmp_path)
    subprocess.run(
        ("git", "add", "task_module.py", "in_tracked.txt", "tracked.txt"),
        cwd=tmp_path,
        check=False,
    )
    subprocess.run(("git", "commit", "-m", "'COMMIT'"), cwd=tmp_path, check=False)

    return tmp_path


def test_clean_ignores_legacy_database(project, runner):
    (project / ".pytask").mkdir(exist_ok=True)
    (project / ".pytask" / "pytask.sqlite3").touch()
    with enter_directory(project):
        result = runner.invoke(cli, ["build"])
        assert result.exit_code == ExitCode.OK
        result = runner.invoke(cli, ["clean"])
        assert result.exit_code == ExitCode.OK

    text_without_linebreaks = result.output.replace("\n", "")
    assert "to_be_deleted_file_1.txt" in text_without_linebreaks
    assert "to_be_deleted_file_2.txt" in text_without_linebreaks
    assert "pytask.sqlite3" not in text_without_linebreaks


def test_clean_with_auto_collect(project, runner):
    with enter_directory(project):
        result = runner.invoke(cli, ["clean"])
        assert result.exit_code == ExitCode.OK

    assert result.exit_code == ExitCode.OK
    text_without_linebreaks = result.output.replace("\n", "")
    assert "to_be_deleted_file_1.txt" in text_without_linebreaks
    assert "to_be_deleted_file_2.txt" in text_without_linebreaks


@pytest.mark.parametrize("flag", ["-e", "--exclude"])
@pytest.mark.parametrize("pattern", ["*_1.txt", "to_be_deleted_file_[1]*"])
def test_clean_with_excluded_file(project, runner, flag, pattern):
    result = runner.invoke(cli, ["clean", flag, pattern, project.as_posix()])

    assert result.exit_code == ExitCode.OK
    text_without_linebreaks = result.output.replace("\n", "")
    assert "to_be_deleted_file_1.txt" not in text_without_linebreaks
    assert "to_be_deleted_file_2.txt" in text_without_linebreaks


@pytest.mark.parametrize("flag", ["-e", "--exclude"])
@pytest.mark.parametrize("pattern", ["*_1.txt", "to_be_deleted_file_[1]*"])
def test_clean_with_excluded_file_via_config(project, runner, flag, pattern):
    project.joinpath("pyproject.toml").write_text(
        f"[tool.pytask.ini_options]\nexclude = [{pattern!r}]"
    )

    result = runner.invoke(cli, ["clean", flag, pattern, project.as_posix()])

    assert result.exit_code == ExitCode.OK
    text_without_linebreaks = result.output.replace("\n", "")
    assert "to_be_deleted_file_1.txt" not in text_without_linebreaks
    assert "to_be_deleted_file_2.txt" in text_without_linebreaks
    assert "pyproject.toml" in text_without_linebreaks


@pytest.mark.parametrize("flag", ["-e", "--exclude"])
def test_clean_with_excluded_directory(project, runner, flag):
    result = runner.invoke(
        cli, ["clean", flag, "to_be_deleted_folder_1/*", project.as_posix()]
    )

    assert result.exit_code == ExitCode.OK
    assert "deleted_folder_1/" not in result.output
    assert "deleted_file_1.txt" in result.output.replace("\n", "")


def test_clean_with_nothing_to_remove(tmp_path, runner):
    result = runner.invoke(cli, ["clean", "--exclude", "*", tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert "There are no files and directories which can be deleted." in result.output


def test_clean_dry_run(project, runner):
    result = runner.invoke(cli, ["clean", project.as_posix()])

    assert result.exit_code == ExitCode.OK
    text_without_linebreaks = result.output.replace("\n", "")
    assert "Would remove" in text_without_linebreaks
    assert "to_be_deleted_file_1.txt" in text_without_linebreaks
    assert project.joinpath("to_be_deleted_file_1.txt").exists()
    assert "to_be_deleted_file_2.txt" in text_without_linebreaks
    assert project.joinpath(
        "to_be_deleted_folder_1", "to_be_deleted_file_2.txt"
    ).exists()


def test_clean_dry_run_w_directories(project, runner):
    result = runner.invoke(cli, ["clean", "-d", project.as_posix()])

    assert result.exit_code == ExitCode.OK
    text_without_linebreaks = result.output.replace("\n", "")
    assert "Would remove" in text_without_linebreaks
    assert "to_be_deleted_file_1.txt" in text_without_linebreaks
    assert "to_be_deleted_file_2.txt" not in text_without_linebreaks
    assert "to_be_deleted_folder_1" in text_without_linebreaks


def test_clean_force(project, runner):
    result = runner.invoke(cli, ["clean", "--mode", "force", project.as_posix()])

    assert result.exit_code == ExitCode.OK
    text_without_linebreaks = result.output.replace("\n", "")
    assert "Remove" in result.output
    assert "to_be_deleted_file_1.txt" in text_without_linebreaks
    assert not project.joinpath("to_be_deleted_file_1.txt").exists()
    assert "to_be_deleted_file_2.txt" in text_without_linebreaks
    assert not project.joinpath(
        "to_be_deleted_folder_1", "to_be_deleted_file_2.txt"
    ).exists()


def test_clean_force_w_directories(project, runner):
    result = runner.invoke(cli, ["clean", "-d", "--mode", "force", project.as_posix()])

    assert result.exit_code == ExitCode.OK
    text_without_linebreaks = result.output.replace("\n", "")
    assert "Remove" in text_without_linebreaks
    assert "to_be_deleted_file_1.txt" in text_without_linebreaks
    assert "to_be_deleted_file_2.txt" not in text_without_linebreaks
    assert "to_be_deleted_folder_1" in text_without_linebreaks


def test_clean_interactive(project, runner):
    result = runner.invoke(
        cli,
        ["clean", "--mode", "interactive", project.as_posix()],
        # Three instead of two because the compiled .pyc file is also present.
        input="y\ny\ny",
    )

    assert result.exit_code == ExitCode.OK
    assert "Remove" in result.output
    assert "to_be_deleted_file_1.txt" in result.output
    assert not project.joinpath("to_be_deleted_file_1.txt").exists()
    assert "to_be_deleted_file_2.txt" in result.output
    assert not project.joinpath(
        "to_be_deleted_folder_1", "to_be_deleted_file_2.txt"
    ).exists()


def test_clean_interactive_w_directories(project, runner):
    result = runner.invoke(
        cli,
        ["clean", "-d", "--mode", "interactive", project.as_posix()],
        # Three instead of two because the compiled .pyc file is also present.
        input="y\ny\ny",
    )

    assert result.exit_code == ExitCode.OK
    assert "Remove" in result.output
    assert "to_be_deleted_file_1.txt" in result.output
    assert not project.joinpath("to_be_deleted_file_1.txt").exists()
    assert "to_be_deleted_file_2.txt" not in result.output
    assert "to_be_deleted_folder_1" in result.output
    assert not project.joinpath("to_be_deleted_folder_1").exists()


def test_configuration_failed(runner, tmp_path):
    result = runner.invoke(
        cli, ["clean", tmp_path.joinpath("non_existent_path").as_posix()]
    )
    assert result.exit_code == ExitCode.CONFIGURATION_FAILED


def test_collection_failed(runner, tmp_path):
    source = """
    raise Exception
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, ["clean", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.COLLECTION_FAILED


def test_dont_remove_files_tracked_by_git(runner, git_project):
    result = runner.invoke(cli, ["clean", git_project.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert "tracked.txt" not in result.output
    assert "in_tracked.txt" not in result.output
    assert ".git" not in result.output


def test_clean_git_files_if_git_is_not_installed(monkeypatch, runner, git_project):
    monkeypatch.setattr(
        "_pytask.clean.is_git_installed",
        lambda *x: False,  # noqa: ARG005
    )

    result = runner.invoke(cli, ["clean", "--mode", "force", git_project.as_posix()])

    assert result.exit_code == ExitCode.FAILED
    assert "Git is required" in result.output
    assert (git_project / "tracked.txt").exists()


def test_clean_git_files_if_git_is_installed_but_git_root_is_not_found(
    runner, tmp_path
):
    (tmp_path / "unknown.txt").touch()
    result = runner.invoke(cli, ["clean", "--mode", "force", tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert not (tmp_path / "unknown.txt").exists()


def _create_directory_link(link, target):
    """Create a link to a directory, a junction on Windows."""
    if sys.platform == "win32":
        import _winapi  # noqa: PLC0415

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("flags", [(), ("--directories",)])
def test_clean_keeps_files_of_provisional_dependency(runner, tmp_path, flags):
    source = """
    from pathlib import Path
    from typing import Annotated
    from pytask import DirectoryNode

    def task_merge(
        paths: Annotated[
            list[Path], DirectoryNode(root_dir=Path("data"), pattern="*.txt")
        ],
        produces=Path("out.txt"),
    ):
        produces.write_text("".join(path.read_text() for path in paths))
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    data = tmp_path / "data"
    data.mkdir()
    for name in ("a.txt", "b.txt", "unknown.csv"):
        data.joinpath(name).touch()

    result = runner.invoke(
        cli, ["clean", "--mode", "force", *flags, tmp_path.as_posix()]
    )

    assert result.exit_code == ExitCode.OK
    assert sorted(path.name for path in data.iterdir()) == ["a.txt", "b.txt"]


def test_clean_keeps_files_of_provisional_product(runner, tmp_path):
    source = """
    from pathlib import Path
    from typing import Annotated
    from pytask import DirectoryNode, Product

    def task_create(
        path: Annotated[
            Path, DirectoryNode(root_dir=Path("data"), pattern="*.txt"), Product
        ],
    ):
        path.joinpath("a.txt").touch()
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, ["build", tmp_path.as_posix()])
    assert result.exit_code == ExitCode.OK

    result = runner.invoke(cli, ["clean", "--mode", "force", tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert tmp_path.joinpath("data", "a.txt").exists()


def test_clean_keeps_lockfile_and_journal(project, runner):
    project.joinpath("pyproject.toml").write_text("[tool.pytask.ini_options]")
    result = runner.invoke(cli, ["build", project.as_posix()])
    assert result.exit_code == ExitCode.OK
    project.joinpath("pytask.lock.journal").touch()

    result = runner.invoke(cli, ["clean", "--mode", "force", project.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert not project.joinpath("to_be_deleted_file_1.txt").exists()
    assert project.joinpath("pytask.lock").exists()
    assert project.joinpath("pytask.lock.journal").exists()


@pytest.mark.parametrize("flags", [(), ("--directories",)])
def test_clean_removes_link_but_not_its_target(runner, tmp_path, flags):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.joinpath("data.txt").touch()
    project = tmp_path / "project"
    project.mkdir()
    link = project / "link"
    _create_directory_link(link, shared)

    result = runner.invoke(
        cli, ["clean", "--mode", "force", *flags, project.as_posix()]
    )

    assert result.exit_code == ExitCode.OK
    assert not link.exists()
    assert shared.joinpath("data.txt").exists()


@pytest.mark.parametrize("directory", ["link", "../shared"])
def test_clean_keeps_link_used_by_task(runner, tmp_path, directory):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.joinpath("in.txt").touch()
    shared.joinpath("other.txt").touch()
    project = tmp_path / "project"
    project.mkdir()
    # The check on Windows resolves links and rejects paths which contain them.
    project.joinpath("pyproject.toml").write_text(
        "[tool.pytask.ini_options]\ncheck_casing_of_paths = false"
    )
    link = project / "link"
    _create_directory_link(link, shared)
    source = f"""
    from pathlib import Path

    def task_example(path=Path("{directory}/in.txt"), produces=Path("out.txt")):
        produces.touch()
    """
    project.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, ["clean", "--mode", "force", project.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert link.joinpath("in.txt").exists()
    assert shared.joinpath("other.txt").exists()


@pytest.mark.parametrize("flags", [(), ("--directories",)])
def test_clean_keeps_target_of_explicitly_passed_link(runner, tmp_path, flags):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.joinpath("data.txt").touch()
    project = tmp_path / "project"
    project.mkdir()
    project.joinpath("unknown.txt").touch()
    link = tmp_path / "link"
    _create_directory_link(link, shared)

    result = runner.invoke(
        cli,
        ["clean", "--mode", "force", *flags, link.as_posix(), project.as_posix()],
    )

    assert result.exit_code == ExitCode.OK
    assert "because it is a link" in " ".join(result.output.split())
    assert link.exists()
    assert shared.joinpath("data.txt").exists()
    assert not project.joinpath("unknown.txt").exists()


@pytest.mark.parametrize("is_link", [False, True])
@pytest.mark.parametrize("annotation", ["list[Path], {}", "Path, {}, Product"])
def test_clean_keeps_root_dir_of_directory_node(runner, tmp_path, annotation, is_link):
    node = 'DirectoryNode(root_dir=Path("nested/data"), pattern="*.txt")'
    source = f"""
    from pathlib import Path
    from typing import Annotated
    from pytask import DirectoryNode, Product

    def task_example(path: Annotated[{annotation.format(node)}]): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))
    # The check on Windows resolves links and rejects paths which contain them.
    tmp_path.joinpath("pyproject.toml").write_text(
        "[tool.pytask.ini_options]\ncheck_casing_of_paths = false"
    )
    nested = tmp_path / "nested"
    if is_link:
        tmp_path.joinpath("target").mkdir()
        _create_directory_link(nested, tmp_path / "target")
    else:
        nested.mkdir()
    data = nested / "data"
    data.mkdir()
    data.joinpath("unknown.csv").touch()
    tmp_path.joinpath("unknown").mkdir()

    for _ in range(2):
        result = runner.invoke(
            cli, ["clean", "--mode", "force", "--directories", tmp_path.as_posix()]
        )

        assert result.exit_code == ExitCode.OK
        assert data.is_dir()
        assert not data.joinpath("unknown.csv").exists()
        assert not tmp_path.joinpath("unknown").exists()


def test_clean_keeps_file_used_through_link_in_project(runner, tmp_path):
    tmp_path.joinpath("pyproject.toml").write_text(
        "[tool.pytask.ini_options]\ncheck_casing_of_paths = false"
    )
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.joinpath("in.txt").touch()
    _create_directory_link(tmp_path / "link", shared)
    source = """
    from pathlib import Path

    def task_example(path=Path("link/in.txt"), produces=Path("out.txt")): ...
    """
    tmp_path.joinpath("task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, ["clean", "--mode", "force", tmp_path.as_posix()])

    assert result.exit_code == ExitCode.OK
    assert shared.joinpath("in.txt").exists()


@pytest.mark.parametrize("flags", [(), ("--directories",)])
def test_clean_subproject_keeps_git_tracked_files(runner, tmp_path, flags):
    init_repo(tmp_path)
    project = tmp_path / "subproject"
    project.mkdir()
    (project / "pyproject.toml").write_text("[tool.pytask.ini_options]")
    (project / "tracked.txt").touch()
    (project / "unknown.txt").touch()
    subprocess.run(("git", "add", "subproject/tracked.txt"), cwd=tmp_path, check=True)

    result = runner.invoke(
        cli, ["clean", "--mode", "force", *flags, project.as_posix()]
    )

    assert result.exit_code == ExitCode.OK
    assert (project / "tracked.txt").exists()
    assert not (project / "unknown.txt").exists()


@pytest.mark.parametrize("flags", [(), ("--directories",)])
@pytest.mark.parametrize("marker", ["directory", "file"])
def test_clean_preserves_nested_git_repositories(runner, tmp_path, flags, marker):
    init_repo(tmp_path)
    parent = tmp_path / "unknown_parent"
    nested = parent / "nested"
    nested.mkdir(parents=True)
    if marker == "directory":
        init_repo(nested)
    else:
        (nested / ".git").write_text("gitdir: ../external-git")
    (nested / "untracked.txt").touch()
    (parent / "remove.txt").touch()

    result = runner.invoke(
        cli, ["clean", "--mode", "force", *flags, tmp_path.as_posix()]
    )

    assert result.exit_code == ExitCode.OK
    assert (nested / ".git").exists()
    assert (nested / "untracked.txt").exists()
    assert not (parent / "remove.txt").exists()


@pytest.mark.parametrize("command", ["rev-parse", "ls-files"])
def test_clean_fails_closed_when_git_fails(runner, tmp_path, monkeypatch, command):
    init_repo(tmp_path)
    (tmp_path / "tracked.txt").touch()
    subprocess.run(("git", "add", "tracked.txt"), cwd=tmp_path, check=True)
    original = git.cmd_output

    def failing_command(*args, **kwargs):
        if args[1] == command:
            return 1, "", "simulated Git failure"
        return original(*args, **kwargs)

    monkeypatch.setattr(git, "cmd_output", failing_command)
    result = runner.invoke(cli, ["clean", "--mode", "force", tmp_path.as_posix()])

    assert result.exit_code == ExitCode.FAILED
    assert "simulated Git failure" in result.output
    assert (tmp_path / "tracked.txt").exists()


@pytest.mark.parametrize("outer_git", [False, True])
@pytest.mark.parametrize("flags", [(), ("--directories",)])
def test_clean_preserves_explicit_path_inside_nested_repository(
    runner, tmp_path, outer_git, flags
):
    (tmp_path / "pyproject.toml").write_text("[tool.pytask.ini_options]")
    if outer_git:
        init_repo(tmp_path)
    nested = tmp_path / "nested"
    nested.mkdir()
    init_repo(nested)
    selected = nested / "subdirectory"
    selected.mkdir()
    (selected / "tracked.txt").touch()
    (selected / "untracked.txt").touch()
    subprocess.run(("git", "add", "subdirectory/tracked.txt"), cwd=nested, check=True)

    result = runner.invoke(
        cli,
        ["clean", "--mode", "force", *flags, tmp_path.as_posix(), selected.as_posix()],
    )

    assert result.exit_code == ExitCode.OK
    assert (selected / "tracked.txt").exists()
    assert (selected / "untracked.txt").exists()


@pytest.mark.parametrize("flags", [(), ("--directories",)])
@pytest.mark.parametrize("source", ["cli", "config", "single"])
@pytest.mark.parametrize("selected", ["link", "link/sub"])
def test_clean_skips_paths_through_directory_links(
    runner, tmp_path, flags, source, selected
):
    project = tmp_path / "project"
    local = project / "local"
    local.mkdir(parents=True)
    (local / "unknown.txt").touch()
    shared = tmp_path / "shared"
    (shared / "sub").mkdir(parents=True)
    external = shared / "sub" / "raw.csv"
    external.write_text("original")
    _create_directory_link(project / "link", shared)

    config = "[tool.pytask.ini_options]\n"
    args = ["clean", "--mode", "force", *flags]
    if source == "config":
        config += f'paths = ["{selected}", "local"]'
    elif source == "single":
        config += f'paths = "{selected}"'
    else:
        args.extend([selected, "local"])
    (project / "pyproject.toml").write_text(config)

    with enter_directory(project):
        result = runner.invoke(cli, args)

    assert result.exit_code == ExitCode.OK, result.output
    assert external.read_text() == "original"
    assert (project / "link").exists()
    assert (local / "unknown.txt").exists() == (source == "single")


def _create_file_link(link, target):
    try:
        link.symlink_to(target)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows requires privileges to create symbolic links.")
        raise


@pytest.mark.parametrize("source", ["cli", "config", "single"])
@pytest.mark.parametrize("flags", [(), ("--directories",)])
def test_clean_skips_explicit_file_symlinks(runner, tmp_path, source, flags):
    project = tmp_path / "project"
    project.mkdir()
    target = tmp_path / "external.csv"
    target.write_text("original")
    link = project / "link.csv"
    _create_file_link(link, target)
    args = ["clean", "--mode", "force", *flags]
    config = "[tool.pytask.ini_options]\n"
    if source == "cli":
        args.append("link.csv")
    elif source == "config":
        config += 'paths = ["link.csv"]'
    else:
        config += 'paths = "link.csv"'
    (project / "pyproject.toml").write_text(config)

    with enter_directory(project):
        result = runner.invoke(cli, args)

    assert result.exit_code == ExitCode.OK, result.output
    assert target.read_text() == "original"
    assert link.is_symlink()
    assert "Skip" in result.output


@pytest.fixture(params=[False, True], ids=["legacy", "experimental"])
def generator_project(tmp_path, request, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytask.ini_options]\n"
        f"experimental.execution-engine = {str(request.param).lower()}\n"
    )
    for name in ("raw.csv", "out.txt", "unknown.txt"):
        (tmp_path / name).write_text(name)
    return tmp_path


@pytest.mark.parametrize("mode", ["dry-run", "force", "interactive"])
@pytest.mark.parametrize(
    ("mark", "skipped"),
    [
        ("", False),
        ("@mark.skip", True),
        ("@mark.skipif(True, reason='skip')", True),
        ("@mark.skipif(False, reason='run')", False),
    ],
)
def test_clean_discovers_generated_files(
    generator_project, runner, mode, mark, skipped
):
    project = generator_project
    source = f"""
    from pathlib import Path
    from pytask import mark, task

    {mark}
    @task(is_generator=True)
    def task_generate():
        @task
        def task_child(path=Path("raw.csv"), produces=Path("out.txt")):
            raise AssertionError("Ordinary tasks must not run.")
    """
    (project / "task_module.py").write_text(textwrap.dedent(source))

    result = runner.invoke(
        cli, ["clean", "--mode", mode, "--directories"], input="y\n" * 10
    )

    fallback = skipped and mode != "dry-run"
    assert result.exit_code == (ExitCode.FAILED if fallback else ExitCode.OK), (
        result.output
    )
    assert ("Falling back to dry-run" in result.output) == fallback
    assert ("Would remove" in result.output) == (skipped or mode == "dry-run")
    assert ("did not run" in result.output) == skipped
    assert "Succeeded in" not in result.output
    if skipped:
        assert "cleanup preview" in result.output
        assert "Would you like" not in result.output
    assert (project / "raw.csv").read_text() == "raw.csv"
    assert (project / "out.txt").read_text() == "out.txt"
    assert (project / "unknown.txt").exists() == (skipped or mode == "dry-run")
    if not skipped:
        assert "raw.csv" not in result.output
        assert "out.txt" not in result.output


@pytest.mark.parametrize("upstream", ["fresh", "stale", "unbuilt"])
def test_clean_checks_generator_predecessors(generator_project, runner, upstream):
    project = generator_project
    source = """
    from pathlib import Path
    from pytask import task

    def task_prepare(seed=Path("seed"), produces=Path("manifest")):
        produces.write_text(seed.read_text())

    @task(is_generator=True)
    def task_generate(manifest=Path("manifest")):
        @task
        def task_child(path=Path(manifest.read_text()), produces=Path("out.txt")):
            produces.write_text(path.read_text())
    """
    (project / "task_module.py").write_text(textwrap.dedent(source))
    (project / "seed").write_text("raw.csv")
    if upstream != "unbuilt":
        build = runner.invoke(cli, ["build"])
        assert build.exit_code == ExitCode.OK, build.output
        lock = (project / "pytask.lock").read_bytes()
    if upstream == "stale":
        (project / "seed").write_text("unknown.txt")

    result = runner.invoke(cli, ["clean", "--mode", "force"])

    if upstream == "fresh":
        assert result.exit_code == ExitCode.OK, result.output
        assert not (project / "unknown.txt").exists()
    else:
        assert result.exit_code == ExitCode.FAILED, result.output
        assert "Falling back to dry-run" in result.output
        assert "task_generate" in result.output
        assert "Would remove" in result.output
        assert (project / "unknown.txt").exists()
    assert (project / "raw.csv").exists()
    assert (project / "out.txt").exists()
    if upstream == "unbuilt":
        assert not (project / "manifest").exists()
    else:
        assert (project / "manifest").read_text() == "raw.csv"
        assert (project / "pytask.lock").read_bytes() == lock
    assert not (project / "pytask.lock.journal").exists()


@pytest.mark.parametrize("skip_nested", [True, False])
def test_clean_discovers_nested_generators(generator_project, runner, skip_nested):
    project = generator_project
    source = f"""
    from pathlib import Path
    from pytask import task, mark

    @task(is_generator=True)
    def task_outer():
        @mark.skipif({skip_nested}, reason="paused")
        @task(is_generator=True)
        def task_inner():
            @task
            def task_child(path=Path("raw.csv"), produces=Path("out.txt")):
                raise AssertionError
    """
    (project / "task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, ["clean", "--mode", "force"])

    assert result.exit_code == (ExitCode.FAILED if skip_nested else ExitCode.OK), (
        result.output
    )
    assert (project / "unknown.txt").exists() == skip_nested
    assert (project / "raw.csv").exists()
    assert (project / "out.txt").exists()
    if skip_nested:
        assert "task_inner" in result.output
        assert "Falling back to dry-run" in result.output


def test_clean_aborts_failed_discovery(generator_project, runner):
    project = generator_project
    source = """
    from pytask import task

    @task(is_generator=True)
    def task_generate():
        raise ValueError("Generator failed")
    """
    (project / "task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, ["clean", "--mode", "force"])

    assert result.exit_code == ExitCode.FAILED
    assert "Generator failed" in result.output
    assert "Cleanup aborted" in result.output
    assert "Would remove" not in result.output
    assert (project / "unknown.txt").exists()


def test_clean_preserves_directory_roots_and_build_state(generator_project, runner):
    project = generator_project
    (project / "empty").mkdir()
    source = """
    from pathlib import Path
    from typing import Annotated
    from pytask import DirectoryNode, mark, task

    @mark.persist
    def task_existing(produces=Path("out.txt")):
        raise AssertionError

    @task(is_generator=True)
    def task_generate(
        paths: Annotated[list[Path], DirectoryNode(root_dir=Path("empty"))],
    ):
        @task
        def task_child(path=Path("raw.csv"), produces=Path("new/out.txt")):
            raise AssertionError
    """
    (project / "task_module.py").write_text(textwrap.dedent(source))
    result = runner.invoke(cli, ["clean", "--mode", "force", "--directories"])

    assert result.exit_code == ExitCode.OK, result.output
    assert (project / "empty").is_dir()
    assert not (project / "new").exists()
    assert not (project / "pytask.lock").exists()
    assert not (project / "pytask.lock.journal").exists()
    assert not (project / "unknown.txt").exists()


@pytest.mark.parametrize("mode", ["dry-run", "force"])
@pytest.mark.parametrize(
    "selection",
    ["cli", "config", "parent", "file", "nested", "worktree", "nested-child"],
)
def test_clean_restricts_discovery_to_cleanup_paths(tmp_path, runner, mode, selection):
    project = tmp_path / "project"
    project.mkdir()
    protected = tmp_path / "external"
    config = "[tool.pytask.ini_options]\n"
    args = ["clean", "--mode", mode]
    if selection in ("nested", "worktree", "nested-child"):
        protected = project / "nested"
        protected.mkdir()
        if selection == "worktree":
            (protected / ".git").write_text("gitdir: ../metadata")
        else:
            init_repo(protected)
        if selection == "nested-child":
            protected = protected / "sub"
            protected.mkdir()
            args.extend([".", "nested/sub"])
    else:
        protected.mkdir()
        if selection != "file":
            _create_directory_link(project / "link", protected)
        if selection == "cli":
            args.append("link")
        elif selection == "config":
            config += 'paths = ["link"]'

    (project / "pyproject.toml").write_text(config)
    source = """
    from pathlib import Path
    from pytask import task

    Path(__file__).with_name("imported").touch()

    @task(is_generator=True)
    def task_generate():
        Path(__file__).with_name("executed").touch()

        @task
        def task_child():
            pass
    """
    module = protected / "task_outside.py"
    module.write_text(textwrap.dedent(source))
    if selection == "file":
        _create_file_link(project / "task_link.py", module)
    with enter_directory(project):
        result = runner.invoke(cli, args)

    assert not (protected / "imported").exists()
    assert not (protected / "executed").exists()
    assert not (project / "imported").exists()
    assert not (project / "executed").exists()
    assert result.exit_code == ExitCode.OK, result.output
    assert "Running task generators" not in result.output
    assert module.exists()
    assert not (protected / ".pytask").exists()


def test_clean_discovers_only_local_generators(generator_project, runner):
    project = generator_project
    external = project.with_name(f"{project.name}-external")
    external.mkdir()
    _create_directory_link(project / "link", external)
    (external / "task_external.py").write_text("raise AssertionError")
    source = """
    from pathlib import Path
    from pytask import task

    @task(is_generator=True)
    def task_local():
        @task
        def task_child(path=Path("raw.csv"), produces=Path("out.txt")):
            raise AssertionError
    """
    (project / "task_local.py").write_text(textwrap.dedent(source))

    result = runner.invoke(cli, ["clean", "--mode", "force", ".", "link"])

    assert result.exit_code == ExitCode.OK, result.output
    assert (project / "raw.csv").exists()
    assert (project / "out.txt").exists()
    assert not (project / "unknown.txt").exists()
    assert (external / "task_external.py").exists()
