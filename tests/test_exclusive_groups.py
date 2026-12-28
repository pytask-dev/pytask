from __future__ import annotations

import pytest

from pytask import ExitCode
from pytask import build

OPT_IN = {"execution-engine": True}


@pytest.mark.parametrize(
    ("declarations", "configured", "expected"),
    [
        ([None, None], None, 1),
        ([None, 2], None, 2),
        ([2, 2], None, 2),
        ([None, None], 3, 3),
        ([2, 4], None, None),
        ([2], 2, None),
        ([2], 4, None),
    ],
)
def test_resolve_group(tmp_path, declarations, configured, expected):
    lines = ["from pytask import mark"]
    for i, limit in enumerate(declarations):
        option = "" if limit is None else f", max_concurrent={limit}"
        lines.extend([f'@mark.exclusive_group("fit"{option})', f"def task_{i}(): pass"])
    (tmp_path / "task_group.py").write_text("\n".join(lines))
    groups = (
        {}
        if configured is None
        else {"default": {"fit": {"max_concurrent": configured}}}
    )
    session = build(paths=tmp_path, experimental=OPT_IN, exclusive_groups=groups)
    if expected is None:
        assert session.exit_code == ExitCode.COLLECTION_FAILED
    else:
        assert session.exit_code == ExitCode.OK
        assert len(session.tasks) == len(declarations)
        for task in session.tasks:
            assert task.attributes["_exclusive_group"] == ("fit", expected)


@pytest.mark.parametrize(
    "arguments",
    [
        "",
        "42",
        "' '",
        "'g', 2",
        "'g', max_concurrent=0",
        "'g', max_concurrent=True",
        "'g', limit=2",
        "'a')\n@mark.exclusive_group('b'",
    ],
)
def test_invalid_marker(tmp_path, arguments):
    (tmp_path / "task_bad.py").write_text(
        "from pytask import mark\n"
        f"@mark.exclusive_group({arguments})\ndef task_a(): pass"
    )
    session = build(paths=tmp_path, experimental=OPT_IN)
    assert session.exit_code == ExitCode.COLLECTION_FAILED


@pytest.mark.parametrize(
    "groups",
    [
        [],
        {"unknown": {}},
        {"default": {"g": 2}},
        {"default": {"g": {"limit": 1}}},
        {"default": {"g": {"max_concurrent": -1}}},
        {"default": {"g": {"max_concurrent": 1.5}}},
    ],
)
def test_invalid_config(tmp_path, groups):
    session = build(paths=tmp_path, experimental=OPT_IN, exclusive_groups=groups)
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED


def test_requires_opt_in(tmp_path):
    session = build(paths=tmp_path, experimental={}, exclusive_groups={})
    assert session.exit_code == ExitCode.CONFIGURATION_FAILED
