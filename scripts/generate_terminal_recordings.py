"""Record the tutorial CLIs in a POSIX terminal. Run just terminal-recordings."""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import time
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

import pexpect
import pyte
from matplotlib import get_data_path
from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs/source"
EXAMPLES = ROOT / "docs_src/tutorials"
GUIDES = EXAMPLES.parent / "how_to_guides"
CASTS = ROOT / ".pytask/recordings"
WIDTH, HEIGHT = 80, 48
FRAME_MS = 50


def snippet(path: Path, marker: str, index: int = 1) -> str:
    return (
        path.read_text(encoding="utf-8").split(marker)[index].split("```")[0].lstrip()
    )


def prepare(project: Path, name: str) -> None:
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[tool.pytask.ini_options]\neditor_url_scheme = "no_link"\n'
    )
    if name.startswith(("clean-", "collect", "lock-", "persist-")):
        prepare_files(project, name)
    elif name in {
        "write-a-task",
        "trace",
        "pdb",
        "show-locals",
        "profiling-tasks",
        "defining-dependencies-products",
    }:
        prepare_data(project, name)
    elif name in {
        "dry-run",
        "explain",
        "repeating-tasks",
        "markers",
        "help-page",
        "parallel",
    }:
        prepare_commands(project, name)
    else:
        prepare_guide(project, name)


def prepare_guide(project: Path, name: str) -> None:
    guides = DOCS / "how_to_guides"
    if name == "readme":
        (project / "task_hello.py").write_text(
            snippet(ROOT / "README.md", "```python\n# Content of task_hello.py.")
        )
    elif name == "unmatched-after":
        source = DOCS / "tutorials/defining_dependencies_products.md"
        (project / "task_plot_data.py").write_text(
            snippet(source, 'py title="task_plot_data.py"')
        )
    elif name == "directory-changes":
        source = guides / "provisional_nodes_and_task_generators.md"
        (project / "old.csv").touch()
        (project / "task_files.py").write_text(
            snippet(source, 'py title="task_files.py"')
        )
    elif name.startswith("try-"):
        source = guides / "how_to_influence_build_order.md"
        (project / "task_example.py").write_text(
            snippet(
                source, 'py title="task_example.py"', 1 if name == "try-first" else 2
            )
        )
    elif name == "logging-live":
        (project / "task_logging.py").write_text(
            snippet(guides / "logging.md", 'py title="task_logging.py"')
        )
    elif name == "warning":
        shutil.copy(GUIDES / "capturing_warnings_1.py", project / "task_example.py")
    elif name == "migrating-from-scripts-to-pytask":
        (project / "data.csv").write_text("x,y\n1,2\n")
        shutil.copy(
            GUIDES / "migrating_from_scripts_to_pytask_4.py",
            project / "task_data_management.py",
        )
    elif name == "capture":
        tutorial = (DOCS / "tutorials/capturing_output.md").read_text(encoding="utf-8")
        code = tutorial.split('```py title="task_capture.py"', 1)[1].split("```", 1)[0]
        (project / "task_capture.py").write_text(code.lstrip())


def prepare_files(project: Path, name: str) -> None:
    if name.startswith("clean-"):
        folder = project / "svgs/obsolete_folder"
        folder.mkdir(parents=True)
        (folder.parent / "keep.txt").touch()
        for i in range(1, 4):
            ((folder.parent if i == 1 else folder) / f"obsolete_file_{i}.md").touch()
        (project / "task_example.py").write_text(
            "from pathlib import Path\n"
            "def task_example(path=Path('svgs/keep.txt')): pass\n"
        )
    elif name.startswith("collect"):
        (project / "in.txt").touch()
        shutil.copy(EXAMPLES / "collecting_tasks.py", project / "task_module.py")
    elif name.startswith("lock-"):
        task = project / "task_train.py"
        task.write_text(
            "from pathlib import Path\n"
            'def task_train(produces=Path("model.txt")):\n'
            '    produces.write_text("model")\n'
            'def task_evaluate(depends_on=Path("model.txt"),'
            ' produces=Path("score.txt")):\n'
            '    produces.write_text("score")\n'
        )
        if name == "lock-clean":
            run(project, "pytask", 0)
            task.rename(project / "task_model.py")
        else:
            (project / "model.txt").write_text("model")
            (project / "score.txt").write_text("score")
    elif name.startswith("persist-"):
        task = project / "task_persist.py"
        shutil.copy(EXAMPLES / "making_tasks_persist.py", task)
        (project / "input.md").write_text("Here is the text.")
        if name != "persist-executed":
            run(project, "pytask", 0)
            task.write_text(task.read_text().replace(" + ", "+"))
        if name == "persist-skipped":
            run(project, "pytask", 0)


def prepare_commands(project: Path, name: str) -> None:
    if name == "repeating-tasks":
        example = (
            EXAMPLES / "repeating_tasks_with_different_inputs1_py310.py"
        ).read_text()
        (project / "task_repeating.py").write_text(
            "import pandas as pd\nimport numpy as np\n"
            + example.replace(
                " ...",
                "\n        rng = np.random.default_rng(seed)\n"
                '        pd.DataFrame({"x": rng.normal(size=100)}).to_pickle(path)',
            )
        )
    elif name in {"dry-run", "explain"}:
        (project / "task_data.py").write_text(
            "import pytask\nfrom pathlib import Path\n"
            'def task_create_data(produces=Path("data.txt")):\n'
            '    produces.write_text("data")\n'
            'def task_analyze(depends_on=Path("data.txt")):\n'
            "    print(depends_on.read_text())\n"
            "def task_plot(): pass\n"
        )
        run(project, "pytask -k task_plot", 0)
    elif name in {"markers", "help-page"}:
        return
    elif name == "parallel":
        shutil.copy(EXAMPLES / "task_parallel.py", project)


def prepare_data(project: Path, name: str) -> None:
    package = project / "src/my_project"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (project / "bld").mkdir()
    (package / "config.py").write_text(
        'from pathlib import Path\nBLD = Path(__file__).parents[2] / "bld"\n'
    )
    if name in {"write-a-task", "trace", "pdb", "show-locals"}:
        code = (EXAMPLES / "write_a_task_py310.py").read_text()
        if name in {"pdb", "show-locals"}:
            code = code.replace("beta = 2", "beta = 2 / 0")
        (package / "task_data_preparation.py").write_text(code)
        return
    for kind, task in [
        ("products", "data_preparation"),
        ("dependencies", "plot_data"),
    ]:
        source = EXAMPLES / f"defining_dependencies_products_{kind}_py310.py"
        shutil.copy(source, package / f"task_{task}.py")

    if name == "profiling-tasks":
        run(project, "pytask", 0)


def run(project: Path, command: str, expected: int) -> list[tuple[float, str]]:
    env = dict(
        os.environ,
        TERM="xterm-256color",
        COLUMNS=str(WIDTH),
        LINES=str(HEIGHT),
        PYTHONPATH=os.pathsep.join([str(ROOT / "src"), str(project / "src")]),
        MPLBACKEND="Agg",
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    for key in ("CI", "NO_COLOR", "TTY_INTERACTIVE", "FORCE_COLOR", "COLORTERM"):
        env.pop(key, None)
    events = []
    replies = ["y", "y"] if command == "pytask lock clean" else ["y", "n"]
    pending = ""
    debugging = False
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
            if not debugging:
                events.append((time.monotonic(), chunk))
            pending += chunk
            if "[y/N]" in pending:
                child.sendline(replies.pop(0))
                pending = ""
            if "(Pdb)" in pending:
                debugging = True
                child.sendline("continue")
                pending = ""
    if child.exitstatus != expected:
        raise RuntimeError("".join(chunk for _, chunk in events))
    return events


def render(screen: pyte.Screen) -> str:
    lines = []
    for y in range(screen.lines):
        row = screen.buffer[y]
        end = max((x + 1 for x in row if row[x].data.strip()), default=0)
        cells = (row[x] for x in range(end))
        parts = []
        for (color, bold), group in groupby(
            cells, key=lambda cell: (cell.fg, cell.bold)
        ):
            text = html.escape("".join(cell.data for cell in group))
            text = re.sub(
                r"([\u2713\u2717\u2771\u2800-\u28ff])",
                r'<span class="sym">\1</span>',
                text,
            )
            if color != "default":
                text = f'<span class="fg-{color}">{text}</span>'
            if bold:
                text = f"<strong>{text}</strong>"
            parts.append(text)
        lines.append("".join(parts).rstrip())
    return "\n".join(lines).rstrip()


def save_readme(frames: list[tuple[int, str]], rows: int) -> None:
    """Render the same terminal frames for GitHub, which cannot run the replay JS."""
    font = ImageFont.truetype(
        str(Path(get_data_path()) / "fonts/ttf/DejaVuSansMono.ttf"), 22
    )
    bold_font = ImageFont.truetype(
        str(Path(get_data_path()) / "fonts/ttf/DejaVuSansMono-Bold.ttf"), 22
    )
    colors = {"cyan": "#56dace", "green": "#80d49a", "brightblack": "#a4afbf"}
    images = []
    durations = []
    for duration, frame in frames:
        image = Image.new("RGB", (WIDTH * 14 + 72, rows * 34 + 64), "#14181f")
        draw = ImageDraw.Draw(image)
        for row, line in enumerate(frame.splitlines()):
            x = 36
            color = "#e6ebf0"
            face = font
            stripped_line = re.sub(r'<span class="sym">([^<])</span>', r"\1", line)
            for part in re.split(
                r'(<span class="fg-[^"]+">|</span>|</?strong>)', stripped_line
            ):
                if part.startswith("<span"):
                    color = colors.get(part[16:-2], "#e6ebf0")
                elif part in {"<strong>", "</strong>"}:
                    face = bold_font if part == "<strong>" else font
                elif part == "</span>":
                    color = "#e6ebf0"
                else:
                    for char in html.unescape(part):
                        draw.text((x, 30 + row * 34), char, font=face, fill=color)
                        x += 14
        images.append(image)
        durations.append(duration)
    images[0].save(
        DOCS / "_static/images/readme.gif",
        save_all=True,
        append_images=images[1:],
        duration=durations,
        loop=0,
    )


def add_frame(frames: list[tuple[int, str]], text: str, duration: int) -> None:
    """Hold identical screens without writing duplicate frames."""
    if frames and frames[-1][1] == text:
        frames[-1] = (frames[-1][0] + duration, text)
    else:
        frames.append((duration, text))


def playback(cast: list[str]) -> list[tuple[int, str]]:
    """Compile the asciicast into timed screens without shipping a terminal emulator."""
    screen = pyte.Screen(WIDTH, HEIGHT)
    stream = pyte.Stream(screen)
    frames = []
    last = 0
    for event in cast[1:]:
        stamp, _, output = json.loads(event)
        now = round(stamp * 1000)
        if output.lstrip("\r\n").startswith("$ pytask"):
            prefix = render(screen)
            if prefix:
                add_frame(frames, prefix, 1000)
            prefix = prefix + "\n\n" if prefix else ""
            command = output.strip()
            for end in range(2, len(command), max(1, len(command) // 16)):
                add_frame(frames, prefix + command[:end], FRAME_MS)
            add_frame(frames, prefix + command, 500)
            last = now
        elif now - last >= FRAME_MS:
            # Show the previous state for the elapsed interval before this write.
            text = render(screen)
            add_frame(
                frames,
                text,
                600 if text.endswith(("[y/N]:", "[y/N]")) else min(now - last, 500),
            )
            last = now
        stream.feed(output.replace("\x1b[2m", "\x1b[90m"))
    final = render(screen)
    add_frame(frames, final, 3500)
    return frames


def record(name: str, commands: list[str], checks: list[str]) -> None:
    if len(sys.argv) > 1 and name not in sys.argv[1:]:
        return
    cast = [json.dumps({"version": 2, "width": WIDTH, "height": HEIGHT})]
    elapsed = 0.0
    with TemporaryDirectory(dir="/tmp", prefix="") as tmp:
        project = Path(tmp) / "my_project"
        prepare(project, name)
        for command in commands:
            prompt = ("\r\n" if elapsed else "") + f"$ {command}\r\n"
            cast.append(json.dumps([elapsed, "o", prompt]))
            events = run(
                project,
                command,
                int(
                    name
                    in {
                        "capture",
                        "logging-live",
                        "pdb",
                        "show-locals",
                        "directory-changes",
                    }
                ),
            )
            start = events[0][0]
            for stamp, chunk in events:
                output = chunk.replace(tmp, "/home/example")
                cast.append(
                    json.dumps(
                        [round(elapsed + stamp - start, 3), "o", output],
                        ensure_ascii=False,
                    )
                )
            elapsed += events[-1][0] - start + 1
    save_recording(name, checks, cast, tmp)


def encode_frames(frames: list[tuple[int, str]]) -> tuple[str, str]:
    """Intern colored lines once and send only changed row positions per frame."""
    rows: dict[str, int] = {}
    timeline = []
    previous = []
    commands = [
        line for line in frames[-1][1].splitlines() if line.startswith("$ pytask")
    ]
    for duration, text in frames[:-1]:
        current = text.split("\n")
        changes = []
        for i, line in enumerate(current):
            if i < len(previous) and line == previous[i]:
                continue
            # Store each command once, even while typing.
            source = next(
                (
                    cmd
                    for cmd in commands
                    if line.startswith("$ ") and cmd.startswith(line)
                ),
                line,
            )
            change = [i, rows.setdefault(source, len(rows))]
            if source != line:
                change.append(len(line))
            changes.append(change)
        timeline.append([duration, len(current), changes])
        previous = current
    return json.dumps(timeline, separators=(",", ":")), "".join(
        f"<pre>{line}</pre>" for line in rows
    )


def save_recording(
    name: str,
    checks: list[str],
    cast: list[str],
    tmp: str,
) -> None:
    data = "\n".join(cast) + "\n"
    if any(path in data for path in (tmp, "file://", str(Path.home()), str(ROOT))):
        msg = f"Local path in {name}"
        raise ValueError(msg)
    frames = playback(cast)
    screen_text = html.unescape(re.sub("<[^>]+>", "", frames[-1][1]))
    for check in checks:
        if check not in data and check not in screen_text:
            msg = f"Missing {check} in {name}"
            raise ValueError(msg)
    CASTS.mkdir(parents=True, exist_ok=True)
    (CASTS / f"{name}.cast").write_text(data, encoding="utf-8")
    rows = max(frame.count("\n") for _, frame in frames) + 1
    if name == "readme":
        save_readme(frames, rows)
        return
    timeline, lines = encode_frames(frames)
    output = [
        f'<div class="pytask-replay" style="--rows: {rows}">',
        f'<pre class="transcript">{frames[-1][1]}</pre>',
        f'<template data-timeline="{timeline}">{lines}</template>',
        "</div>",
        "",
    ]
    # Stretch vertical box strokes independently of the replay's text spacing.
    markup = "\n".join(output).replace("│", '<span class="pipe">│</span>')
    (DOCS / f"_static/md/{name}.html").write_text(markup, encoding="utf-8")


if __name__ == "__main__":
    record("readme", ["pytask", "pytask"], ["task_hello_earth", "unchanged"])
    record("clean-dry-run", ["pytask clean"], ["obsolete_file_2"])
    record(
        "clean-dry-run-directories", ["pytask clean --directories"], ["obsolete_folder"]
    )
    record("collect", ["pytask collect"], ["task_write_file"])
    record("collect-nodes", ["pytask collect --nodes"], ["in.txt", "out.txt"])
    record("dry-run", ["pytask --dry-run"], ["task_create_data", "1 unchanged"])
    record("explain", ["pytask --explain"], ["task_analyze", "No changes detected"])
    record("unmatched-after", ["pytask"], ["PytaskWarning", "random_date"])
    record(
        "directory-changes", ["pytask"], ["old.csv", "new.csv", "1 DAG integrity error"]
    )
    record("help-page", ["pytask --help"], ["Usage"])
    record("markers", ["pytask markers"], ["persist"])
    record(
        "lock-accept-dry-run",
        ["pytask lock accept -k train --dry-run"],
        ["Would accept"],
    )
    record("lock-accept-interactive", ["pytask lock accept -k train"], ["[y/N]"])
    record("lock-clean", ["pytask lock clean"], ["[y/N]"])
    record(
        "logging-live",
        ["pytask --log-cli --log-cli-level=INFO --show-capture=log --verbose 0"],
        ["preparing report.txt", "simulated publish failure", "Captured log"],
    )
    record("migrating-from-scripts-to-pytask", ["pytask"], ["task_prepare_data"])
    record("pdb", ["pytask --pdb"], ["(Pdb)"])
    record("trace", ["pytask --trace"], ["(Pdb)"])
    record("show-locals", ["pytask --show-locals"], ["ZeroDivisionError"])
    record("persist-executed", ["pytask"], ["succeeded"])
    record("persist-persisted", ["pytask"], ["1 persisted"])
    record("persist-skipped", ["pytask"], ["unchanged"])
    record("profiling-tasks", ["pytask profile"], ["task_plot_data", "KB"])
    record("repeating-tasks", ["pytask"], ["10 succeeded"])
    record("try-first", ["pytask -s"], ["first.", "second."])
    record("try-last", ["pytask -s"], ["first.", "second."])
    record("warning", ["pytask"], ["ChainedAssignmentError"])
    record("write-a-task", ["pytask"], ["task_create_random_data"])
    record(
        "defining-dependencies-products",
        ["pytask", "pytask"],
        ["2 succeeded", "2 unchanged"],
    )
    record(
        "parallel",
        ["pytask -n 2"],
        ["my_project · 2 workers · 3 tasks", "2 running", "3 succeeded"],
    )
    record(
        "capture",
        ["pytask"],
        ["1 failed", "Captured stdout during call", "Debug statement"],
    )
