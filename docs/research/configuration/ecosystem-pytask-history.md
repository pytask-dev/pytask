# Config ecosystem research (05) - pytask issues, docs and empirical probes

## 3. GitHub issues / PRs relevant to config (checked via `gh`, Dec 2026)

Open:

- **#582** (open, stale since 2024-06-09) **"Use typed-settings to parse configuration
    files and build the CLI."** https://github.com/pytask-dev/pytask/pull/582 Branch
    `typed-settings-v2` (head commit `2be45e26...`). Body: "Partially blocked by lazy
    loading of config values. Add docs on how to solve the typing issue with the
    settings class for plugins. Use partial stubs as explained by pep516?" No review
    comments visible. Files touched included `src/_pytask/settings.py`, `settings.pyi`,
    `settings_utils.py`, all core modules, `config.py`, `config_utils.py`,
    `parameters.py`, docs, tests. Raw files from branch:
    - `settings.py`: `@ts.settings class Settings: ...`
    - `settings.pyi`: namespaced groups: `build`, `capture`, `clean`, `collect`, `common`,
        `dag`, `debugging`, `live`, `logging`, `markers`, `profile`, `warnings` (each
        mapped to module class).
    - `settings_utils.py`:
        - `SettingsBuilder.build_settings()` combines `"Settings"`, `Settings`, option
            groups; `ts.load_settings(..., create_settings_loaders(kwargs), converter=...)`.
        - `TomlFormat(section, exclude, deprecated)` custom typed-settings loader: reads
            TOML, descends section, supports deprecation message printed once, injects
            `common.config_file` and `common.root`, rewrites paths of options, maps old
            option names to new dotted group paths and prints
            `"DeprecationWarning: The path of the option {name!r} changed from [{section}] to the new path [tool.pytask.{subsection}]"`.
        - `create_settings_loaders` layering order: legacy `tool.pytask.ini_options`
            (deprecated) -> `tool.pytask` (`exclude=["ini_options"]`) ->
            `ts.EnvLoader(prefix="PYTASK_", nested_delimiter="_")` -> `DictLoader(kwargs)`.
        - `DictLoader` splits long names `group.name` into nested groups.
        - `_rewrite_paths_of_options` maps legacy flat names to dotted paths.
        - demo config target: `[tool.pytask]` native TOML; deprecated
            `[tool.pytask.ini_options]`.
- **#1119** (open, Dec 2026) **"Explore typed plugin state and serialization-safe
    stashes"** https://github.com/pytask-dev/pytask/issues/1119 Notes
    `session.config["_parallel_executor"]` mixes plugin internals with user-facing
    options; suggests typed, plugin-owned state/stash with serialization semantics.
    Relevant to separating resolved config from plugin runtime state.
- **#786** (open) "ENH: a few design ideas" — mostly ignore marker/task IDs, not
    config-specific (mentions config option for ignoring tasks).

Closed / historical:

- **#231** "ENH: Refactor the configuration." (closed 2022-12) —
    https://github.com/pytask-dev/pytask/issues/231 Describes flat dict created by
    merging CLI/file/default with `get_first_non_none_value` all over; plugins
    dynamically extend CLI/config; candidate solutions typed-settings, pydantic,
    attrs.make_class + typed-settings; comments point to #253 pyproject support and #313
    removing INI as stepping stones.
- **#258** "ENH: Deprecate `.ini` configurations." (closed 2022-04 → implemented #313) —
    https://github.com/pytask-dev/pytask/issues/258 Desired solution list: remove `.ini`
    parsing, use ward-like approach to overwrite CLI defaults, remove defaults from help
    strings and add automatically, **"Warnings for unknown config values."** The last
    item is still not implemented in current code.
- **#244** (closed draft PR 2022) "Draft: Implementing typed-settings."
    https://github.com/pytask-dev/pytask/pull/244 — open points: flags vs switches, help
    texts with attrs, empty settings classes, defaults in CLI, path parsing/precedence;
    replaced by #582 attempt.
- **#717** (closed bug 2025-10) "pytask throws error when entering custom debugger."
    https://github.com/pytask-dev/pytask/issues/717 — `pdbcls` from
    `[tool.pytask.ini_options]` arrived as string not tuple; fixed #718 by parsing in
    config hook.
- **#722** (closed bug 2025-11) "object of type 'Sentinel' has no len()"
    https://github.com/pytask-dev/pytask/issues/722 — Click sentinel default leaking
    into `pytask dag`; fixed #723 by setting `default=None` on options (and later
    sentinel handling in config_utils).
- **#531/#570** project structure discussions, not config API.
- **#514** non-existing path config (→ #517).
- **#339** "Why does `import config` not work?" unrelated user config.py.
- **#342** default path change in 0.3.0 (`pytask` vs `pytask .`) — related to default
    paths/config root behavior from #337.
- **#868** marker config reset during unconfigure (PR merged, #868).

PRs merged related to config:

- #253 pyproject support
- #313 deprecate INI
- #517 config paths error
- #539 hook_module
- #553 forbid string paths
- #718 pdbcls config parsing
- #723 Click Sentinel
- #767 normalize programmatic build_dag config
- #974 warning filters during config
- #1072 CLI override project defaults
- #868 reset marker config

______________________________________________________________________

## 4. Docs scan (`docs/`, `docs_src/`, `CHANGELOG.md`)

- `docs/source/tutorials/configuration.md`: only explains `[tool.pytask.ini_options]`
    header, `paths` example, location discovery (common dir -> parents -> stop at `.git`
    or valid config), `pytask -c config/pyproject.toml`.
- `docs/source/reference_guides/configuration.md`: documents 14 options
    (`check_casing_of_paths`, `editor_url_scheme`, `hook_module` \[example typo
    `hook_modules`\], `ignore`, `filterwarnings`, `markers`, `n_entries_in_table`,
    `sort_table`, `paths`, `pdbcls`, `show_errors_immediately`, `show_locals`,
    `strict_markers`, `task_files`) + build integrity notes. Says values under
    `[tool.pytask.ini_options]` mimic old ini format; full TOML potential "in the
    future".
- `docs/source/tutorials/markers.md`: uses nested
    `[tool.pytask.ini_options.experimental] execution-engine = true` and
    `[tool.pytask.ini_options.exclusive_groups.default.estimation] max_concurrent = 2`;
    mentions `pytask-parallel` `-n 4` executor named `default`.
- `docs/source/how_to_guides/extending_pytask.md`: plugin config hooks live in
    `plugin.config` module; recommends plugin package entry point `pytask`; only hook
    interface documented, no config key declaration API. Example plugin appends
    `click.Option(["--hello"])` to `cli.commands["build"].params`.
- `docs/source/how_to_guides/logging.md:209`: "All logging options can be configured in
    `pyproject.toml`" — not listed in config reference.
- `docs/source/tutorials/set_up_a_project.md`: pixi tab uses `pixi.toml` with
    `[tool.pytask.ini_options]` (see mismatch above).
- `docs_src/`: no checked-in `pyproject.toml`/`pixi.toml` config fixtures found (search
    returned none).
- `CHANGELOG.md`:
    - 0.8.0 unreleased: `#1112` removes database state; remove `database_url` and
        `--database-url`; public DB exports removed.
    - 0.7.1: `#1072` explicit CLI options override project defaults.
    - 0.7.0: `#974` warning filters applied during configuration; `#1022` min Python 3.11.
    - 0.6.0: `#868` marker config reset.
    - 0.5.7: `#723` Click option defaults/Sentinel fix.
    - 0.5.6: `#718` pdbcls parsed from config (`#717`).
    - 0.4.x / earlier: `#553` paths deprecation/string forbid, `#539` hook_module, `#517`
        config path errors, `#485` unconfigure, `#313` deprecate INI, `#261` sort_table
        config, `#253` pyproject support, `#180` fix relative paths from config, `#23`
        paths config, `#17` subcommands + `-c/--config`.

______________________________________________________________________

## 5. Empirical probe notes (temp dir, not repo)

Probe script created `pyproject.toml`:

```toml
[tool.pytask.ini_options]
force = false
strict_markers = "false"
sort_table = "false"
force_typo = true
```

Then:

- `build(paths=root, config=pyproject, force=True, strict_markers=True)`: exit 0;
    `session.config["force"] == False`, `session.config["strict_markers"] == "false"`,
    `session.config["sort_table"] == "false"`, `session.config["force_typo"] == True`.
    No warning about typo.
- CLI `pytask build --force <root>`: exit 0, task executed (CLI override works).
- Note: first probe invocation in same process after programmatic `build` printed weird
    output/exit 2 due to Rich/console state/captured stdout in same process; isolated
    CLI subprocess/invocation worked; not a clean bug claim.

______________________________________________________________________
