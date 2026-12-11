"""Record the tutorial CLIs in a POSIX terminal. Run just terminal-recordings."""

from __future__ import annotations

import html
import json
import os
import shutil
import sys
import time
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

import pexpect
import pyte

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs/source"
EXAMPLES = ROOT / "docs_src/tutorials"
CASTS = ROOT / ".pytask/recordings"
WIDTH, HEIGHT = 80, 32
FRAME_LIMIT = 8
SAMPLE_INTERVAL = 0.22


def prepare(project: Path, name: str) -> None:
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[tool.pytask.ini_options]\neditor_url_scheme = "no_link"\n'
    )
    if name == "capture":
        tutorial = (DOCS / "tutorials/capturing_output.md").read_text(encoding="utf-8")
        code = tutorial.split('```py title="task_capture.py"', 1)[1].split("```", 1)[0]
        (project / "task_capture.py").write_text(code.lstrip())
    elif name == "parallel":
        shutil.copy(EXAMPLES / "task_parallel.py", project)
    else:
        package = project / "src/my_project"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (project / "bld").mkdir()
        (package / "config.py").write_text(
            'from pathlib import Path\nBLD = Path(__file__).parents[2] / "bld"\n'
        )
        for kind, task in [
            ("products", "data_preparation"),
            ("dependencies", "plot_data"),
        ]:
            source = EXAMPLES / f"defining_dependencies_products_{kind}_py310.py"
            shutil.copy(source, package / f"task_{task}.py")


def run(project: Path, command: str, expected: int) -> list[tuple[float, str]]:
    env = dict(
        os.environ,
        TERM="xterm-256color",
        COLUMNS=str(WIDTH),
        LINES=str(HEIGHT),
        PYTHONPATH=os.pathsep.join([str(ROOT / "src"), str(project / "src")]),
        MPLBACKEND="Agg",
        PYTHONUTF8="1",
    )
    for key in ("CI", "NO_COLOR", "TTY_INTERACTIVE", "FORCE_COLOR", "COLORTERM"):
        env.pop(key, None)
    events = []
    with pexpect.spawn(
        str(Path(sys.executable).with_name("pytask")),
        command.split()[1:],
        cwd=str(project),
        env=env,
        encoding="utf-8",
        dimensions=(HEIGHT, WIDTH),
    ) as child:
        while True:
            try:
                chunk = child.read_nonblocking(65536, timeout=60)
            except pexpect.EOF:
                break
            events.append((time.monotonic(), chunk))
    if child.exitstatus != expected:
        raise RuntimeError("".join(chunk for _, chunk in events))
    return events


def render(screen: pyte.Screen) -> str:
    lines = []
    for y, line in enumerate(screen.display):
        cells = (screen.buffer[y][x] for x in range(len(line.rstrip())))
        parts = []
        for color, group in groupby(cells, key=lambda cell: cell.fg):
            text = html.escape("".join(cell.data for cell in group))
            parts.append(
                text
                if color == "default"
                else f'<span class="fg-{color}">{text}</span>'
            )
        lines.append("".join(parts))
    return "\n".join(lines).rstrip()


def record(name: str, commands: list[str], checks: list[str]) -> None:
    screen = pyte.Screen(WIDTH, HEIGHT)
    terminal = pyte.Stream(screen)
    cast = [json.dumps({"version": 2, "width": WIDTH, "height": HEIGHT})]
    frames = []
    elapsed = 0.0

    def emit(delay: float, output: str) -> None:
        nonlocal elapsed
        elapsed += delay
        cast.append(json.dumps([round(elapsed, 3), "o", output], ensure_ascii=False))
        # pyte does not model faint text. Use a distinct gray for the browser.
        terminal.feed(output.replace("\x1b[2m", "\x1b[90m"))

    # Match the width of /home/example so traceback borders stay aligned.
    with TemporaryDirectory(dir="/tmp", prefix="") as tmp:
        project = Path(tmp) / "my_project"
        prepare(project, name)
        for command in commands:
            emit(1 if frames else 0, ("\r\n" if frames else "") + f"$ {command}\r\n")
            frames.append(render(screen))
            events = run(project, command, int(name == "capture"))
            previous = events[0][0]
            sampled = elapsed
            for stamp, chunk in events:
                emit(min(stamp - previous, 0.4), chunk.replace(tmp, "/home/example"))
                previous = stamp
                if elapsed - sampled > SAMPLE_INTERVAL and "running" in "".join(
                    screen.display
                ):
                    frames.append(render(screen))
                    sampled = elapsed
            if name == "capture":
                # A fast failure can arrive in one read. Pause at the traceback.
                lines = render(screen).splitlines()
                stop = next(
                    i for i, line in enumerate(lines) if "Captured stdout" in line
                )
                frames.append("\n".join(lines[:stop]).rstrip())
            frames.append(render(screen))
    data = "\n".join(cast) + "\n"
    if any(path in data for path in (tmp, "file://", str(Path.home()), str(ROOT))):
        msg = f"Local path in {name}"
        raise ValueError(msg)
    for check in checks:
        if check not in data:
            msg = f"Missing {check} in {name}"
            raise ValueError(msg)
    CASTS.mkdir(parents=True, exist_ok=True)
    (CASTS / f"{name}.cast").write_text(data, encoding="utf-8")
    # Keep a bounded number of snapshots even on slow machines.
    if len(frames) > FRAME_LIMIT:
        frames = [
            frames[round(i * (len(frames) - 1) / (FRAME_LIMIT - 1))]
            for i in range(FRAME_LIMIT)
        ]
    rows = max(frame.count("\n") for frame in frames) + 1
    output = [
        f'<div class="pytask-replay" style="--rows: {rows}">',
        f'<pre class="transcript">{frames[-1]}</pre>',
        "<template>",
    ]
    output.extend(f"<pre>{frame}</pre>" for frame in frames[:-1])
    output.extend(["</template>", "</div>", ""])
    (DOCS / f"_static/md/{name}.html").write_text("\n".join(output), encoding="utf-8")


if __name__ == "__main__":
    record(
        "defining-dependencies-products",
        ["pytask", "pytask"],
        ["2 succeeded", "2 unchanged"],
    )
    record("parallel", ["pytask -n 2"], ["2 running", "3 succeeded"])
    record(
        "capture",
        ["pytask"],
        ["1 failed", "Captured stdout during call", "Debug statement"],
    )
