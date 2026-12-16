"""Time a complete dry-run cascade with uv run scripts/benchmark_cascade.py."""

from __future__ import annotations

from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from pytask import TaskOutcome
from pytask import build


def measure(size: int) -> float:
    """Include collection and scheduling, exclude source generation."""
    with TemporaryDirectory() as directory:
        root = Path(directory)
        source = "from pathlib import Path\n"
        source += "def task_0(produces=Path('0')): pass\n"
        for i in range(1, size):
            source += (
                f"def task_{i}(path=Path('{i - 1}'), produces=Path('{i}')): pass\n"
            )
        (root / f"task_{root.name}.py").write_text(source)
        start = perf_counter()
        session = build(paths=root, dry_run=True, verbose=0, database_url="sqlite://")
        elapsed = perf_counter() - start
        assert len(session.execution_reports) == size
        assert all(
            r.outcome == TaskOutcome.WOULD_BE_EXECUTED
            for r in session.execution_reports
        )
        return elapsed


if __name__ == "__main__":
    for size in (100, 300):
        seconds = median(measure(size) for _ in range(3))
        print(f"Chain of {size} tasks took {seconds:.3f}s")  # noqa: T201
