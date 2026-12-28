# Config handling experiments — findings

Environment: Windows, Python 3.13.11, Click 8.5.0, pytask `0.7.2.dev34+gb564d3245`. No
tracked repository files were modified. All experiments are under
`scripts/config_experiments/`; temp projects are under
`C:\Users\tobia\AppData\Local\Temp\opencode\pytask-config-experiments\`.

Reproduce scripts (all are runnable from the repo root):

```powershell
uv run python scripts/config_experiments/01_cli_surface.py
uv run python scripts/config_experiments/02_precedence.py
uv run python scripts/config_experiments/03_types_validation.py
uv run python scripts/config_experiments/03b_build_types.py
uv run python scripts/config_experiments/04_plugin_namespacing.py
uv run --group test python scripts/config_experiments/05_pytest_compat.py
uv run python scripts/config_experiments/prototype_overrides.py
uv run python scripts/config_experiments/prototype_show_config.py
uv run python scripts/config_experiments/prototype_plugin_config.py
```

Saved outputs: `*_output.txt` next to the scripts (e.g. `02_precedence_output.txt`,
`03b_build_types_output.txt`, `04_plugin_namespacing_output.txt`,
`prototype_overrides_output.txt`, `prototype_show_config_output.txt`,
`prototype_plugin_config_output.txt`). For Windows redirected runs, prefix with
`$env:PYTHONIOENCODING='utf-8'; $env:TERM='unknown';` so Rich does not fail on cp1252
when stdout is a file.

## Executive summary

| ID    | Severity           | Issue                                                                                                                                                    |
| ----- | ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E1-1  | bug (high)         | Programmatic `build()` explicit kwargs are overwritten by `pyproject.toml` (`normalize_programmatic_config` merge order).                                |
| E1-2  | bug (high)         | CLI/API explicit `paths` are overwritten by config-file `paths`, contradicting docs. Existing test encodes the opposite expectation.                     |
| E1-4  | bug                | `ignore = "single"` (documented as valid) errors at CLI parsing.                                                                                         |
| E1-5  | bug/design smell   | Validation depends on which command is invoked: options not owned by current command bypass Click conversion and arrive raw in `config`.                 |
| E1-6  | bug                | `build_dag({})` crashes because `DEFAULTS_FROM_CLI` gives `paths = Sentinel.UNSET`.                                                                      |
| E1-7  | bug (cosmetic)     | `--help` prints `[default: <object object at 0x...>]` for `--config` and `--hook-module` on Click 8.5.                                                   |
| E1-8  | bug                | Explicit `--config` with missing section/bad TOML raises raw traceback; auto-discovery raises a friendly click error for bad TOML.                       |
| E1-9  | bug                | `paths` as a string in config is resolved relative to cwd, not config file; list form is resolved correctly.                                             |
| E1-10 | bug (high)         | Config failures in `collect`/`clean`/`profile`/`markers`/`dag` are masked by `AttributeError: 'HookRelay' object has no attribute 'pytask_unconfigure'`. |
| E1-11 | design smell       | Unknown config keys in `[tool.pytask.ini_options]` are silently accepted.                                                                                |
| E2-1  | design smell       | Plugins share one flat config dict; no namespacing/ownership/registration; collisions silently depend on hook order.                                     |
| E2-2  | bug                | `--hook-module` plugin CLI options appear in `--help` but fail with *No such option* in the same invocation.                                             |
| E2-3  | design smell       | Same plugin sees different config shapes depending on entry point vs `--hook-module`, because hook order differs.                                        |
| E2-4  | design smell       | Duplicate CLI options across plugins only emit a `UserWarning` at runtime; duplicate config keys are unchecked.                                          |
| E3-1  | design opportunity | No `-o`/`--override`, profiles, or env-var config mapping today; `-O`/`--override` are free (`-o` is taken by `dag`).                                    |
| E4-1  | design opportunity | No introspection/`--show-config`; no provenance tracking; unknown keys invisible.                                                                        |
| E5-1  | comparison         | pytest registers typed ini options, warns on unknown keys, supports `-o` overrides and `--strict-config`; pytask does none of this centrally.            |

______________________________________________________________________

## Experiment 1 — precedence matrix and resolution pipeline

### E1-1 (bug, high): config file overwrites explicit programmatic arguments

`normalize_programmatic_config` in `src/_pytask/config_utils.py` does:

```python
raw_config = {**raw_config, **config_from_file}
```

so every key present in the file wins over explicit keyword arguments passed to
`pytask.build(...)`.

Repro (project has `pyproject.toml` and a task, run from project root):

```toml
# pyproject.toml
[tool.pytask.ini_options]
force = false
max_failures = 5
show_capture = "no"
ignore = ["from_file"]
editor_url_scheme = "vscode"
verbose = 2
```

```python
from pytask import build

s = build(
    paths=".",
    force=True,
    max_failures=7,
    show_capture="all",
    ignore=["from_prog"],
    editor_url_scheme="file",
    verbose=0,
)
print(
    s.config["force"],
    s.config["max_failures"],
    s.config["show_capture"],
    s.config["ignore"][:2],
    s.config["editor_url_scheme"],
    s.config["verbose"],
)
```

Observed:

```text
force=False, max_failures=5, show_capture=ShowCapture.NO,
ignore=['from_file', '.codecov.yml'], editor_url_scheme='vscode', verbose=2
```

Expected/desired: explicit programmatic arguments should beat the config file
(consistent with explicit CLI flags), or at minimum the precedence should be documented
and tested. Also `build(paths=<root>, force=True)` with file `paths = ["sub"]` collected
only `sub/task_sub.py` and had `force=False`: programmatic `paths` is overwritten too.

### E1-2 (bug, high): config `paths` overwrites explicit CLI/API `paths`

Docs (`docs/source/reference_guides/configuration.md:170-178`) say *"Paths passed via
the command line will overwrite the configuration value."* Actual behavior is the
opposite.

Repro project: `pyproject.toml` contains `paths = ["sub"]`; both `task_root.py` and
`sub/task_sub.py` exist.

```powershell
# with config auto-discovery or explicit --config
uv run python -m pytask collect <proj>
uv run python -m pytask collect <proj>/task_root.py --config <proj>/pyproject.toml
```

Observed in both cases (also via probe plugin):

```text
paths: ["C:/.../proj/sub"]
collected: sub/task_sub.py only
```

Cause: in `set_defaults_from_config`, `options` only contains
`isinstance(param, click.Option)` parameters. `paths` is a `click.Argument`, so
`context.params.update({k: v for k, v in config_from_file.items() if k not in options})`
overwrites `context.params["paths"]` after the argument was already parsed.

Note: `tests/test_config.py::test_paths_are_relative_to_configuration_file_cli`
currently passes `["src"]` as CLI path while file has `paths = ["../tasks"]` and expects
`tasks` to be collected — i.e. the test encodes config-over-CLI behavior. Changing this
needs a test/docs decision.

### E1-3 (ok, design note): explicit CLI options beat config file on `build`

Project config has `force=false`, `max_failures=5`, `show_capture="no"`,
`ignore=["from_file"]`, `editor_url_scheme="vscode"`, `verbose=2`. Running:

```powershell
uv run python -m pytask build --config pyproject.toml --force --max-failures 9 `
  --show-capture all --ignore cli1 --ignore cli2 --editor-url-scheme file -v 0
```

Produced `force=true`, `max_failures=9.0`, `show_capture=ShowCapture.ALL`,
`editor_url_scheme='file'`, `verbose=0`. `--ignore` became
`['cli1', 'cli2', ...built-ins]` — the config list is **replaced**, not merged. That is
a reasonable choice, but should be documented/tested explicitly (and considered for
other list options).

Boolean secondary opts work: config `show_traceback=false` / `log_cli=true` are
overridden by `--show-traceback` / `--no-log-cli`. Config `force=true`, `dry_run=true`,
`strict_markers=true` all take effect; note there is no `--no-force`/`--no-dry-run`
opposite flag, so a config setting of `true` cannot be turned off from the CLI (only via
`pyproject.toml` edit or new `-o`/profiles).

### E1-4 (bug): documented `ignore = "some_file.py"` fails at CLI

`docs/source/reference_guides/configuration.md:107-113` explicitly documents a single
string value for `ignore`. Reproduce with:

```toml
[tool.pytask.ini_options]
ignore = "some_file.py"
```

```powershell
uv run python -m pytask build
```

Observed:

```text
Usage: python -m pytask build [OPTIONS] [PATHS]...
Error: Invalid value for '--ignore': Value must be an iterable.
```

Exit code 2. The same happens on `collect`. In `read_config`, only `paths` has special
list/string handling; `ignore` is passed to a Click `multiple=True` option, whose type
conversion rejects a bare string. Programmatic `pytask_parse_config` uses
`to_list(config["ignore"])`, which handles strings fine — so CLI and API also disagree
here.

### E1-5 (bug/design smell): validation depends on the active command

On `build` (owns `--verbose`, `--force`, `--max-failures`, `--n-entries-in-table`,
`--show-capture`), Click converts/validates config-file values from `default_map`:

| Config value                 | Command | Observed                                                  |
| ---------------------------- | ------- | --------------------------------------------------------- |
| `verbose = "high"`           | build   | click error exit 2: `'high' is not a valid integer range` |
| `verbose = 3`                | build   | click error exit 2: `3 is not in the range 0<=x<=2`       |
| `max_failures = 0`           | build   | click error exit 2: `0.0 is not in the range x>=1`        |
| `n_entries_in_table = "ten"` | build   | click error exit 2: `'ten' is not a valid integer range`  |
| `show_capture = "bogus"`     | build   | click error exit 2: `'bogus' is not one of ...`           |
| `force = "yes"` / `"false"`  | build   | converted to `True` / `False` by `BoolParamType`          |
| `ignore = 5`                 | build   | click error exit 2: `Value must be an iterable`           |

But on `collect` (does **not** own `--verbose`, `--force`, `--show-capture`),
`set_defaults_from_config` first puts every other command's option defaults into
`context.params`, then blindly copies config keys not in the current command's params:

```text
# collect with [tool.pytask.ini_options] verbose = "high"
# observed raw TypeError later in live.py: config["verbose"] >= 1
# verbose='high' reached probe; output ended with:
TypeError: '>=' not supported between instances of 'str' and 'int'
AttributeError: 'HookRelay' object has no attribute 'pytask_unconfigure'
```

With `force = "yes"` on `collect`, probe showed `"force": "yes"` (string, not bool) in
the final config, exit 0. `show_capture = "bogus"` on `collect` gives a `ValueError`
from the logging hook, not a Click error.

Additionally `set_defaults_from_config` injects **all** other commands' option defaults
into every command's config. Probe on `build` showed irrelevant keys from other
commands: `mode = _CleanMode.DRY_RUN`, `export = _ExportFormats.NO`, `layout = 'dot'`,
`output_path = 'dag.pdf'`, `rank_direction = _RankDirection.TB`, `nodes = False`; and
config keys `mode = "force"`, `export = "json"` arrive in `build`'s config as raw
strings.

Expected/desired: one central config key registry with types/defaults/commands, or
validate/convert all config values once before hooks, instead of relying on which Click
parameters happen to exist on the invoked subcommand.

### E1-6 (bug): `build_dag({})` fails on Click 8.5 sentinel

`_pytask.cli.DEFAULTS_FROM_CLI` contains `Sentinel.UNSET` for `paths`, `config`,
`exclude`, `hook_module` (Click 8.5 uses `Sentinel.UNSET` as argument defaults).
`normalize_programmatic_config` handles the sentinel only for `config`:

```python
raw_config = {**defaults_from_cli, **raw_config}
raw_config["paths"] = _normalize_paths_value(raw_config["paths"])
```

Repro in a project directory:

```powershell
uv run python -c "from pytask import build_dag; build_dag({})"
```

Observed:

```text
normalize_programmatic_config({}) raised:
TypeError: paths must be Path or list, got <enum 'Sentinel'>
build_dag({}) raised: ConfigurationError Failed to configure session for dag.
```

`pytask.build()` does not hit this only because its function signature always passes
`paths=()` explicitly. Direct `normalize_programmatic_config` callers and
`build_dag({})` do. `build_dag({"paths": proj})` got past configuration (failed later
only because `pygraphviz` is not installed in this env).

### E1-7 (bug, cosmetic): help page shows object repr for sentinel defaults

```powershell
uv run python -m pytask build --help
```

Observed lines:

```text
-c  --config     Path to configuration file.
                 [default: <object object at 0x000001BD22BC1180>]
    --hook-module  Path to a Python module that contains hook implementations.
                 [default: <object object at 0x000001BD22BC1180>]
```

Click 8.5's `Sentinel.UNSET` is rendered as `str(default)` by `_format_help_text` in
`src/_pytask/click.py`. Expected: no default shown, or a clean sentinel-aware formatter.
Existing `test_help_pages` only checks exit code/text fragments, so it doesn't catch
this.

### E1-8 (bug): explicit `--config` errors are raw tracebacks

Project with `pyproject.toml` containing only `[project] name = "demo"`:

```powershell
uv run python -m pytask build --config pyproject.toml
```

Observed: raw Python traceback ending

```text
File ".../_pytask/config_utils.py", line 239, in read_config
    config = config[section]
KeyError: 'tool'
```

Exit code 1. Auto-discovery of the same file without the pytask section silently ignores
it, keeps searching parents / settles at root, exit 0.

Project with malformed TOML:

- Auto-discovery: friendly
    `Error: Could not open file '...pyproject.toml': Error reading ...: Expected '=' after a key in a key/value pair (at line 2, column 6)`
    (from `find_project_root_and_config` catching `TOMLDecodeError` and raising
    `click.FileError`).
- Explicit `--config`: raw `tomllib.TOMLDecodeError` traceback, exit 1.

Expected: both paths should raise a Click `BadParameter`/`FileError` with the same
user-facing message.

### E1-9 (bug): string `paths` in config is not relative to config file

`read_config` only converts `paths` when it is a list of strings:

```python
if (
    "paths" in config
    and isinstance(config["paths"], list)
    and all(isinstance(p, str) for p in config["paths"])
):
    config["paths"] = [path.parent.joinpath(p).resolve() for p in config["paths"]]
```

Repro project `proj/` with `proj/pyproject.toml`:

```toml
[tool.pytask.ini_options]
paths = "tasks"
```

and `proj/tasks/task_x.py`.

From parent directory:

```powershell
uv run python -m pytask collect --config proj/pyproject.toml
```

Observed: `FileNotFoundError: The path 'tasks' does not exist.` (resolved against cwd),
followed by the `AttributeError` mask from E1-10. With `paths = "."` from the parent
directory, the probe showed `paths = [parent]` — it collected **all sibling projects**
in the parent directory, not `proj/`. Programmatic `build(config=proj/"pyproject.toml")`
handles the string correctly because `normalize_programmatic_config` converts it
relative to `config.parent`.

Mixed list types (`paths = ["task_root.py", 5]`) skip conversion and fail later with
`TypeError: argument should be a str or an os.PathLike...`.

### E1-10 (bug, high): config failures masked by bare `HookRelay` AttributeError

Several commands catch configuration exceptions and create
`Session(exit_code=ExitCode.CONFIGURATION_FAILED)` (a bare `HookRelay` with no hooks),
then call `session.hook.pytask_unconfigure(session=session)` unguarded:

- `src/_pytask/collect_command.py:118`
- `src/_pytask/clean.py:172`
- `src/_pytask/profile.py:173`
- `src/_pytask/mark/__init__.py:74`
- `src/_pytask/dag_command.py:124` (same pattern; path differs)
- `src/_pytask/lock.py:297-300` explicitly guards with
    `hasattr(session.hook, "pytask_unconfigure")` and comments about this exact issue.

Repro (project with `paths = ["does_not_exist"]` or any config error):

```powershell
uv run python -m pytask collect .
```

Observed tail:

```text
FileNotFoundError: The path ... does not exist.
Traceback (most recent call last):
  ...
AttributeError: 'HookRelay' object has no attribute 'pytask_unconfigure'
```

Exit code 1 instead of the intended configuration-failed exit code, and the original
error is buried in a second traceback. `build` prints the traceback and returns
`ExitCode.CONFIGURATION_FAILED` (exit 2) without this mask.

### E1-11 (design smell): unknown config keys silently accepted

With a project containing:

```toml
[tool.pytask.ini_options]
unknown_typo = 123
show_capture = "no"   # typo for show_capture
```

Building/collecting exits 0; probe shows `unknown_typo: 123` and `show_capture: "no"`
present in `session.config`. No warning, no error. Pytest warns on unknown ini keys (see
Experiment 5); a typo in pytask is just ignored.

### E1-12 (ok / design note): nested `experimental`, markers, task_files

- `experimental = { "execution-engine" = true }` and
    `[tool.pytask.ini_options.experimental]\n"execution-engine" = true` both work from
    CLI and set `_named_executors`.
- Malformed `experimental = "yes"` or `"execution-engine" = "true"` raises
    `TypeError: experimental.execution-engine must be a boolean.` exit 2 on `build` (not
    a Click `Error:` line, but printed via the exception traceback).
- Programmatic `build(experimental={"other": 1})` with file
    `experimental = { "execution-engine" = true }` results in
    `experimental == {"execution-engine": True}` — the whole nested table is replaced
    (shallow merge). If partial nested overrides should be possible, this needs a
    deep-merge policy (see prototypes).
- `markers` supports dict and list; string raises `TypeError` and invalid identifier
    (`"bad-name"`) raises `BadParameter` — both shown via traceback summary on `build`,
    exit 2.
- `task_files = "task_*.py"` raises
    `ValueError: 'task_files' must be a list of patterns.` (exit 2 on build; on collect
    this error is then masked by E1-10).
- `database_url` still raises the explicit migration `ValueError` as intended.
- `--config` with a list of relative `paths` from a different cwd works (`paths = ["."]`
    / `["tasks"]` resolved relative to config parent) — only the string form is broken
    (E1-9).
- `pytask -c <config>` with no subcommand invokes the default `build` command and works.
    `pytask -c <config> collect` does **not** parse `collect` as a command; the default
    group treats it as a path (`Path 'collect' does not exist`) because `-c` belongs to
    the build subcommand. Docs example `pytask -c config/pyproject.toml` (no trailing
    command) is fine; worth not documenting `-c ... collect` ordering.
- Auto-discovery of `pyproject.toml` without `[tool.pytask.ini_options]` continues
    searching parent directories, then uses cwd/`.git` root; that behavior is as
    documented.

### E1-13 (side finding, bug): literal glob metacharacters in paths are expanded

`parse_paths` calls `glob.glob(path.as_posix())`. An existing directory whose name
contains `[`/`]`/`*` is interpreted as a glob pattern and can resolve to an empty list
(a directory literally named `[odd]` produced
`ValueError: commonpath() arg is an empty iterable` in `collect`). This is a
path-handling edge case worth guarding (`glob.has_magic` / escape) if paths are allowed
to be literal.

______________________________________________________________________
