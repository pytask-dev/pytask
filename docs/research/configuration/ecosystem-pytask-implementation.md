# Config ecosystem research (05) - pytask current state, history, docs, issues

# Part B — pytask current config implementation, history, docs, issues

## 1. Current architecture (pytask 0.7.2.dev34, working tree Dec 2026)

### Flow (CLI)

1. Click group `cli` (`src/_pytask/cli.py:41-52`) built with `ColoredGroup` (extends
    `click_default_group.DefaultGroup`), commands extended by plugins via
    `pytask_extend_command_line_interface` (`cli.py:25-30`). Options sorted
    alphabetically (`cli.py:33-38`).
1. Every relevant command gets shared params in `src/_pytask/parameters.py`:
    - `_CONFIG_OPTION` `-c/--config`: eager, callback=`set_defaults_from_config`,
        `expose_value=False`, path resolved (`parameters.py:25-41`).
    - `--hook-module` (`hook_module`): eager, multiple, callback imports/registers hook
        modules (`parameters.py:86-147`).
    - `paths` argument: eager, `nargs=-1`, exists (`parameters.py:57-63`).
    - `--ignore`, `--editor-url-scheme`, `-v/--verbose` attached per command
        (`parameters.py:150-178`).
1. `ColoredCommand.parse_args` (`src/_pytask/click.py:182-205`) uses custom
    `_iter_params_for_processing` (`click.py:153-176`) forcing order: `paths` (-3),
    `config` (-2), `hook_module` (-1), then eager then normal.
1. `set_defaults_from_config` (`src/_pytask/config_utils.py:31-96`):
    - copies defaults from all *other* commands' params into `context.params` because all
        config hooks run later and expect all CLI defaults present
        (`config_utils.py:37-55`);
    - if `-c` given, sets `config` and `root=config.parent`; else resolves paths and
        calls `find_project_root_and_config` (`config_utils.py:57-75`);
    - reads TOML via `read_config`; merges into `context.default_map`
        (`config_utils.py:82-84`);
    - recent #1072 fix: pre-fills `context.params` only with file keys that are not
        exposed Click option names; Click handles exposed options through `default_map`,
        so explicit CLI values win (`config_utils.py:85-94`);
    - returns config path (callback argument signature for config option).
1. Build command callback (`src/_pytask/build.py:358-362`) sets `command = "build"` and
    calls `build(**raw_config)`. `build` (`build.py:66-307`) has explicit keyword args
    for all core options; constructs `raw_config` dict with all current values
    (`build.py:217-259`), attaches kwargs.
1. If called programmatically (`"command" not in raw_config`, `build.py:261-276`), calls
    `normalize_programmatic_config` with `DEFAULTS_FROM_CLI` (`cli.py:55-59`) and
    command name.
1. `pm.hook.pytask_configure(pm=pm, raw_config=raw_config)` is `firstresult` hookspec
    implemented by `_pytask/config.py:pytask_configure` (`config.py:69-123`):
    - rejects removed `database_url` with `ValueError` (`config.py:72-77`);
    - validates markers mapping/list (`config.py:78-85`);
    - `config = {"pm": pm, "markers": {}} | raw_config`; parse markers;
    - validates `experimental.execution-engine` bool and gates `exclusive_groups` / named
        executor keys (`config.py:86-107`);
    - runs `pytask_parse_config` hooks then `pytask_post_parse` hooks inside
        `catch_configured_warnings` (`config.py:109-115`);
    - if experimental execution, binds executor config into registry and
        `parse_group_limits` (`config.py:117-121`).
1. `Session.from_config(config)` (`session.py:91-95`) stores plain `dict[str, Any]`
    `session.config` (`session.py:57`); other commands call `pytask_configure`
    similarly (`clean.py`, `collect_command.py`, `dag_command.py`, `lock.py`,
    `mark/__init__.py`, `profile.py`).
1. Core `pytask_parse_config` (`config.py:126-168`) creates `.pytask` dir and
    `.gitignore`, parses paths/markers/ignore/task_files, handles
    `stop_after_first_failure -> max_failures=1`, coerces `check_casing_of_paths` via
    `bool(...)`, enables plugin tracing for `debug_pytask`.
1. `pytask_post_parse` (`config.py:170-186`) sorts markers and warns if a passed file
    path does not match `task_files`.

### File discovery / reading (`src/_pytask/config_utils.py:166-250`)

`find_project_root_and_config(paths)`:

- commonpath of paths (or cwd on ValueError; if file -> parent);
- walks `[common_ancestor, *parents]`;
- only looks for `parent / "pyproject.toml"`; if it parses and has
    `[tool.pytask.ini_options]`, returns that file & root;
- if pyproject exists but lacks section (`KeyError`), silently continues upward;
- stops at first directory containing `.git` if no config found yet;
- malformed TOML/OSError -> `click.FileError`; other errors propagate.
- does NOT search `pixi.toml`, `pytask.toml`, `setup.cfg`, `tox.ini`.

`read_config(path, sections="tool.pytask.ini_options")`:

- `tomllib.loads` then split section string on `.` and index nested dicts (`KeyError` if
    absent);
- only converts `paths` when it is already a list of all strings: resolves relative to
    config file parent (`config_utils.py:241-248`); otherwise leaves value for
    later/Click handling.
- returns native TOML types (bool/int/list) from `ini_options` — unlike pytest 9.1.1's
    "ini mode" string conversion.

### Programmatic normalization (`config_utils.py:99-163`)

`normalize_programmatic_config(raw_config, *, command, defaults_from_cli)`:

- `{**defaults_from_cli, **raw_config}`, sets command, normalizes paths (tuple -> list,
    parse_paths checks existence/globs), resolves config path or uses
    `find_project_root_and_config`;
- if config file exists, **reads it and does
    `raw_config = {**raw_config, **config_from_file}`** (`config_utils.py:122`) — config
    file currently overwrites explicit programmatic keyword args!
- `_is_click_sentinel` handles Click `Sentinel.UNSET` leaked into programmatic defaults
    (`config_utils.py:138-163`, added for Click 8.2 sentinel issue).

### Config keys inventory / hooks

Keys are flat strings in `config` dict, except nested tables `markers`, `experimental`,
`executors`, `exclusive_groups`. Examples:

- core: `root`, `config`, `paths`, `ignore`, `task_files`, `markers`,
    `check_casing_of_paths`, `strict_markers`, `max_failures`,
    `stop_after_first_failure`, `debug_pytask`, `command`, `force`, `dry_run`,
    `explain`, `capture`, `s`, `show_capture`, `show_locals`, `show_traceback`,
    `show_errors_immediately`, `verbose`, `n_entries_in_table`, `sort_table`,
    `expression`, `marker_expression`, `pdb`, `pdbcls`, `log_*` options,
    `disable_warnings`, `filterwarnings`, `editor_url_scheme`, `hook_module`.
- experimental: `experimental = { execution-engine = true }`; `executors` table named
    configs; `exclusive_groups.<executor>.<group>.max_concurrent`; `default_executor`,
    `default_async_executor` (`config.py:86-107`, `executors.py:179-239`,
    `exclusive.py:29-48`).
- `database_url` explicitly rejected (`config.py:72-77`).

Hook implementations registering/parsing config: `capture.py:93-103`,
`logging.py:148-166`, `warnings.py:51-56`, `debugging.py:104-...` (`pdbcls`),
`mark/__init__.py:111-...`, `clean.py`, `collect_command.py`, `profile.py`, `build.py`,
`lockfile.py`, `execute.py`, `live.py`, `skipping.py`, `persist.py`, `task.py`,
`lock.py`. Plugins can only mutate the same dict in `pytask_parse_config` /
`pytask_post_parse`; there is no registration API or namespacing.

Validation is ad hoc per hook: e.g. `parse_markers`, `parse_filterwarnings`,
`convert_to_enum`, `_parse_pdbcls`; many keys have no type/unknown-key check.

### Important code-level pain points observed

1. **Two different merge implementations with different precedence**:
    - CLI: defaults -> config file into `default_map`/params -> explicit CLI wins (recent
        #1072).
    - Programmatic: `normalize_programmatic_config` does
        `{**raw_config, **config_from_file}` -> file wins over explicit kwargs.
    - Empirical probe (`temp` dir): pyproject `force = false`, call
        `build(paths=root, config=pyproject, force=True, strict_markers=True)`: result
        `session.config["force"] is False`, `session.config["strict_markers"] == "false"`
        (explicit kwarg overridden by file; and string not coerced).
        `session.config["force_typo"] is True` silently present; no warning. This
        demonstrates both precedence divergence and missing schema/type validation in
        programmatic path.
1. **Click default_map workaround**: `set_defaults_from_config` copies file keys without
    exposed options into `context.params` and relies on `default_map` for the rest. The
    comment at `config_utils.py:85-86` documents the bug fixed in #1072. Eager callback
    ordering is manually hardcoded in `click.py:153-176`.
1. **Unvalidated / unknown config keys silently accepted**: `raw_config` dict spreads
    into `config`; no set of known keys; typo in TOML can sit in `session.config`
    forever. Issue #258 explicitly asked for warnings for unknown config values, still
    unimplemented.
1. **No config namespace for plugins**: plugin config keys must be globally unique flat
    names; plugins extend CLI but cannot declare config schema;
    `session.config["_parallel_executor"]` mixes plugin runtime state into config
    (issue #1119).
1. **Docs drift** related to manual key lists:
    - `docs/source/reference_guides/configuration.md:84` says
        `hook_modules = ["myproject.hooks", "hooks.py"]` (plural) but actual registered
        key/option is `hook_module` (singular; `parameters.py:140-147`, tests
        `tests/test_hook_module.py:45` use `hook_module`). Plural typo would be silently
        ignored today.
    - `docs/source/tutorials/set_up_a_project.md` pixi tab says create `pixi.toml` with
        `[tool.pytask.ini_options]`, but pytask only searches `pyproject.toml`
        (`config_utils.py:194`), so that config would not be read.
    - reference configuration page lists only subset of accepted keys (omits logging
        options, capture, force/explain/dry_run, experimental/executors/
        exclusive_groups, etc.); logging how-to says all logging options can be
        configured in `pyproject.toml`.
    - `tool.pytask.ini_options` naming rationale (`configuration.md:12-14`) says "to
        mimic old ini configurations and allow pytask leveraging full potential of TOML
        in future"; still only `ini_options` accepted.
1. **No runtime override / env / show-config**: no `-o/--override` (config CLI only
    `-c/--config PATH`); no `PYTASK_*` env support; no `pytask config` /
    `--show-config` / provenance API; `--debug-pytask` only traces pluggy hooks.
1. **Multiple validation paths**: `pdbcls` had callback validation only on CLI and raw
    string from config crashed (#717), fixed in #718 by adding `pytask_parse_config`
    parser (`debugging.py` diff).
1. **Global mutable plugin state leaks**: marker config stored globally and needed reset
    in `pytask_unconfigure` (#868); warnings filters needed `catch_configured_warnings`
    around config hooks (#974).

______________________________________________________________________

## 2. History / git log highlights

Relevant commits on `src/_pytask/config.py`, `config_utils.py`, `click.py`,
`parameters.py` (from `git log --oneline --all -- ...`):

| Commit     | PR/issue    | What changed / lesson                                                                                                                                                                                                                        |
| ---------- | ----------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `5098fbe5` | #17         | subcommands + `-c/--config` + clean command (config path originates here)                                                                                                                                                                    |
| `514f5f8a` | #23         | paths config option, docs                                                                                                                                                                                                                    |
| `4a53f8c2` | #253        | `Add support for pyproject.toml`; added `_read_toml_config` + `get_config_reader`                                                                                                                                                            |
| `8a97a1eb` | #313 / #258 | `Deprecate INI configurations`: removed `pytask.ini`/`tox.ini`/`setup.cfg` reading, removed `get_first_non_none_value` merge helper, moved to config hooks (`config_utils.py` + `config.py`), deprecated old INI with generated TOML snippet |
| `060f3c85` | #180        | fix parsing relative paths from config file                                                                                                                                                                                                  |
| `655f62b3` | #553        | forbid strings for `paths` in config file (must list), paths relative to config file; docs updated                                                                                                                                           |
| `62077ed5` | #517 / #514 | error when non-existing path in config                                                                                                                                                                                                       |
| `d9cd0239` | #539        | `hook_module` config option + `--hook-module`, custom eager ordering in click.py; gives plugins config-time hook registration                                                                                                                |
| `3d98726e` | #718 / #717 | `Properly parse pdbcls from configuration`: added `pytask_parse_config` hook parser because callback only handled CLI value; config value was raw string                                                                                     |
| `fc8c6977` | #723        | Click Sentinel crash in Python 3.14: add explicit `default=None` to `-m`/`-k` options; later `_is_click_sentinel` in config_utils for programmatic                                                                                           |
| `8dbdfbb3` | #767        | `Normalize programmatic build_dag config defaults`: added `normalize_programmatic_config`, `_normalize_paths_value`, `_normalize_config_value`, sentinel handling; still merges file over raw_config                                         |
| `c3f1796a` | #1072       | `fix: let explicit CLI options override project defaults`: changed `context.params.update(config_from_file)` to default_map for exposed Click options, prefill only non-option keys; regression test in `tests/test_config.py:120-134`       |
| `c43bfe21` | #974        | apply configured warning filters to warnings emitted inside config hooks (`catch_configured_warnings`)                                                                                                                                       |
| `d644e5eb` | #868        | reset marker global config during `pytask_unconfigure`                                                                                                                                                                                       |
| `893a0618` | #1112       | remove database-backed state; `database_url` config rejected in `pytask_configure` (`config.py:72-77`), breaking changelog entry in 0.8.0                                                                                                    |

Git show details:

- #1072 diff:
    ```diff
    -    context.params.update(config_from_file)
    +    options = {
    +        param.name
    +        for param in context.command.params
    +        if isinstance(param, click.Option) and param.expose_value
    +    }
    +    context.params.update(
    +        {k: v for k, v in config_from_file.items() if k not in options}
    +    )
    ```
    PR body: "Let Click resolve declared options through its default map. Preserve
    configuration keys without a corresponding exposed option. Regression test verifies
    show_capture = 'no' suppresses output until --show-capture=all."
- #313 (2022) old `config.py` used
    `get_first_non_none_value(config_from_cli, config_from_file, key=..., default=..., callback=...)`
    everywhere; #231 complained about big dict with scattered
    merge/validation/conversion.

______________________________________________________________________
