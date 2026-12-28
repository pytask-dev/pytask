# pytask configuration redesign: research synthesis

Date: 2026-12-28. Untracked research artifacts only; no tracked files modified.

- Current-state audit: synthesized below (full detail from subagent 1; key probes
    reproduced by subagent 4).
- Hands-on experiments + prototypes: `scripts/config_experiments/` (start with
    `FINDINGS.md`).
- Ecosystem implementation deep-dive and history:
    `ecosystem-external.md, ecosystem-pytask-implementation.md, ecosystem-proposals.md`.
- Peer-tool survey and design-writing bibliography: summarized below with citations.

______________________________________________________________________

## 1. Executive summary

pytask's configuration is a single flat, untyped, mutable `dict[str, Any]` assembled by
three separate mechanisms: Click option callbacks (`set_defaults_from_config` +
`context.default_map`), programmatic normalization (`normalize_programmatic_config`),
and pluggy config hooks (`pytask_configure` -> `pytask_parse_config` ->
`pytask_post_parse`). Because there is no schema/registry, no provenance, and no single
merge point:

- **Precedence is inconsistent and sometimes inverted.** Config files beat explicit
    programmatic kwargs and even explicit CLI `paths`; derived aliases from config (`s`,
    `stop_after_first_failure`) beat explicit CLI primary options; CLI list options
    replace config lists; programmatic and CLI paths resolve differently.
- **Validation depends on which subcommand is invoked.** Option values are only typed by
    Click when the active command owns that option; config keys for other commands leak
    raw into unrelated sessions.
- **Plugin config has no namespace or ownership.** Plugins read/write arbitrary
    top-level keys; collisions are silent; `hook_module` plugins see unnormalized config
    and hook order differs by loading mechanism.
- **There are several crash/error-handling bugs** (masking `AttributeError` in most
    commands after config failure, raw `KeyError`/`TOMLDecodeError` for explicit
    `--config`, Click `Sentinel.UNSET` leaks, `build_dag({})` failing).
- **No introspection, strict mode, env vars, generic runtime overrides, or deprecation
    machinery exists.** Unknown keys are silently accepted (`issue #258` still open
    since 2020). A stale draft PR `#582` (`typed-settings-v2`) already sketched
    namespaced typed settings and `[tool.pytask]` with env loading.

The rest of the ecosystem has converged on a clear recipe (pytest 9, tox 4, uv, Ruff,
Cargo, Datasette, Traitlets, Pydantic Settings, Sphinx): **declare typed options in a
central registry; merge layered sources with one documented precedence ladder and
per-type merge semantics; carry provenance on every value; validate the merged result
once; namespace plugin config structurally; provide dotted runtime overrides; expose the
resolved configuration with origins; and fail loudly on unknown/invalid keys.**

______________________________________________________________________

## 2. Confirmed current-state findings

### 2.1 High-severity bugs (all reproduced by subagent 4; see `findings-precedence.md / findings-plugins-and-prototypes.md`)

| #   | Bug                                                                                                                                                                                                                                                                                                                                          | Location                                                                                                                              | Evidence                                                                                                                                                                                               |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 1   | **Config file overrides explicit programmatic kwargs.** `raw_config = {**raw_config, **config_from_file}`                                                                                                                                                                                                                                    | `src/_pytask/config_utils.py:122`                                                                                                     | `build(paths=..., force=True, max_failures=7, show_capture="all", ignore=["from_prog"])` with `force=false`, `max_failures=5`, `show_capture="no"` in TOML returns `False, 5, NO, ['from_file', ...]`. |
| 2   | **Config `paths` overrides explicit CLI/API paths**, contradicting docs (`docs/.../configuration.md:170-174`). Only `click.Option`s are excluded from the manual `context.params` copy, not `click.Argument` `paths`.                                                                                                                        | `config_utils.py:87-94`                                                                                                               | `pytask collect <proj>/task_root.py --config <proj>/pyproject.toml` with `paths=["sub"]` collects only `sub/task_sub.py`.                                                                              |
| 3   | **Config errors masked by `AttributeError` in collect/clean/dag/markers/profile.** Fallback `Session` has bare `HookRelay` without `pytask_unconfigure`; only `lock` guards it.                                                                                                                                                              | `collect_command.py:118`, `clean.py:172`, `dag_command.py:124`, `mark/__init__.py:74`, `profile.py:173` vs guard at `lock.py:297-300` | `paths=["does_not_exist"]` -> original `FileNotFoundError` then `AttributeError: 'HookRelay' object has no attribute 'pytask_unconfigure'`, exit 1.                                                    |
| 4   | **Validation depends on active subcommand.** `verbose="high"` errors cleanly on `build`; on `collect` it reaches config raw and raises `TypeError: '>=' not supported between 'str' and 'int'`. `force="yes"` stays a string. Sibling command defaults (`mode`, `export`, `output_path`, `nodes`, `rank_direction`) leak into every session. | `config_utils.py:41-55`; Click typing only for declared options                                                                       | Confirmed in `03_types_validation` / `03b_build_types`.                                                                                                                                                |
| 5   | **Explicit `--config` with missing section/malformed TOML raises raw tracebacks** (`KeyError: 'tool'`, `TOMLDecodeError`); auto-discovery wraps malformed TOML in `click.FileError`.                                                                                                                                                         | `config_utils.py:77-80` vs `193-208`                                                                                                  | Confirmed.                                                                                                                                                                                             |
| 6   | **`--config` without `paths` collects zero tasks**: truthy `--config` branch skips default CWD and path parsing. Same for programmatic `build(config=...)`.                                                                                                                                                                                  | `config_utils.py:57-59`                                                                                                               | `pytask build -c sub/pyproject.toml` from `sub` -> `Collected 0 tasks.`                                                                                                                                |
| 7   | **String `paths` resolved against CWD on CLI, config parent programmatically.** Only list-of-strings converted in `read_config`.                                                                                                                                                                                                             | `config_utils.py:114-120` vs `243-248`                                                                                                | `paths="../tasks"` resolves relative to CWD; list form works.                                                                                                                                          |
| 8   | **Click `Sentinel.UNSET` leaks into config/DEFAULTS_FROM_CLI.** `build_dag({})` raises `TypeError: paths must be Path or list, got <enum 'Sentinel'>`; `exclude` contains `Sentinel.UNSET` in every non-clean session; `--help` shows `[default: <object object at 0x...>]`.                                                                 | `config_utils.py:127-163`, `click.py:182-205` (custom `parse_args` skips Click 8.5 cleanup)                                           | Confirmed.                                                                                                                                                                                             |
| 9   | **`pdb_cls` vs `pdbcls` mismatch.** `build(..., pdb_cls=...)` silently ignored; config `pdb_cls` ignored. CLI option is `--pdbcls`.                                                                                                                                                                                                          | `build.py:85,154-156,234` vs `debugging.py:106,171`                                                                                   | Confirmed.                                                                                                                                                                                             |
| 10  | **Config-derived aliases override explicit CLI options.** `s = true` overrides `--capture=fd`; `stop_after_first_failure = true` overrides `--max-failures=5`.                                                                                                                                                                               | `capture.py:100-102`, `config.py:159-160`                                                                                             | Confirmed.                                                                                                                                                                                             |
| 11  | **`--hook-module` plugin CLI options are broken in practice.** `--help` shows `--acme-mode`, then `--acme-mode slow` fails `No such option '--acme-mode'`; existing tests only check `--help`. Programmatic `hook_module` never loads hooks at all.                                                                                          | `parameters.py:86-147`, `build.py:261-278`                                                                                            | Confirmed.                                                                                                                                                                                             |

### 2.2 Design smells / gaps

- **Flat namespace + mutable bag**: no schema, no unknown-key detection
    (`unknown_typo = 123` silently accepted), internal state (`pm`, `lockfile_state`,
    `_executor_factories`, ...) shares the same dict as user config.
- **No provenance**: nowhere records whether a value came from default, file, env, CLI,
    or runtime; Click's `ctx.get_parameter_source()` is available but not threaded into
    config.
- **Cross-command hook execution**: every plugin's `parse_config`/`post_parse` runs for
    every command, forcing the sibling-default injection hack and leaking unrelated
    keys. `pytask_configure` is `firstresult=True`, so a plugin can bypass the core
    orchestrator.
- **Hook ordering is implicit** and differs between entry-point plugins and
    `--hook-module` plugins (LIFO registration: builtins run before entry-point plugins
    but after hook-module plugins). Marker merge direction differs per plugin.
- **No runtime overrides**: no `-o/--override` equivalent; config-only keys
    (`experimental.execution-engine`, `executors`, `exclusive_groups`, `task_files`,
    `markers`, `filterwarnings`) cannot be changed from CLI at all. Note `-o` is already
    taken by `dag --output-path`, so `-O/--override` is free.
- **One-way boolean flags** cannot be disabled from CLI when enabled in config (only
    `show_traceback`, `log_cli`, `sort_table` have `--no-*` counterparts).
- **No env-var support, profiles, `--no-config`/`--isolated`, `strict_config`, or
    resolved-config dump.**
- **Inconsistent path bases**: CLI/programmatic paths from CWD, config list paths from
    config parent, string paths (CLI) from CWD, `log_file` from config root,
    `dag.output_path` from CWD, ignore/exclude anchored to absolute paths.
- **Docs and tests drift**: `hook_modules` typo (key is `hook_module`),
    `ignore = "file"` documented but fails on CLI, `sort_table` claimed config-only but
    has CLI flags, pixi example uses `[tool.pytask.ini_options]` in `pixi.toml` though
    only `pyproject.toml` is read, docs omit ~60 supported keys including experimental
    tables, changelog claims deprecation of string `paths` with no warning.
- **Legacy/history**: issue #231 (big-dict merge), #258 (warn unknown config, still
    open), #313 (removed INI), #717/#718 (duplicate CLI-vs-config parsing of `pdbcls`),
    #723 (Click Sentinel defaults), #767 (programmatic defaults), #1072 (explicit
    CLI-over-config fix that was incomplete), #974 (warning filters during config), #868
    (marker global state), #1119 (plugin runtime state mixed into config). Draft PR #582
    `typed-settings-v2` proposed namespaced settings groups (`build`, `capture`,
    `logging`, ...), `[tool.pytask]`, `PYTASK_` env loader, and legacy `ini_options`
    deprecation with path rewriting.

______________________________________________________________________

## 3. How other tools do it (highlights)

Full comparison and citations in the subagent reports; key mechanisms:

| Tool                   | Registry / schema                                                                                    | Namespacing                                     | Runtime overrides                                                          | Validation / unknown keys                                            | Introspection / provenance                                                                                          |
| ---------------------- | ---------------------------------------------------------------------------------------------------- | ----------------------------------------------- | -------------------------------------------------------------------------- | -------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| **pytest 9**           | `addini(name, help, type, default, aliases)`, typed incl. `Literal`/unions, `getini`                 | Flat `[pytest]`; plugins must prefix names      | `-o name=value` repeatable, flat keys only, last wins                      | unknown warns; `--strict-config` errors; invalid values `UsageError` | internal `ConfigValue(value, origin, mode)`; no public dump command                                                 |
| **tox 4**              | `ConfigSet.add_config(keys, of_type, default, desc, post_process)`, plugin hook `tox_add_env_config` | single typed set per env; factor conditionals   | `-x/--override` dotted, `=` and `+=`, format-dependent paths               | unused keys shown in `tox config` / warnings with `-v`               | `tox config --format json/toml/ini`, masks secrets; no per-key origin                                               |
| **Ruff**               | typed settings; subsections `[tool.ruff.lint.flake8-quotes]`                                         | structural subsections                          | `--config key=value` inline TOML or file; dedicated flags win              | schema validation; `--isolated`                                      | `ruff config` catalog; `--show-settings` resolved dump                                                              |
| **Cargo**              | config schema per key; `include`                                                                     | hierarchical merge dir-up-to-root, deeper wins  | `--config KEY=VALUE` or file; `--config > env > files`                     | typed; unknown handled by deserializer                               | `cargo config get` unstable only                                                                                    |
| **uv**                 | schema; `[tool.uv]` or `uv.toml`                                                                     | `[tool.uv.pip]` per-command scope               | env > config > files; `--config-file` replaces discovery; `--no-config`    | unknown top-level keys warn; `required-version`                      | `uv` docs; no dump                                                                                                  |
| **Invoke**             | collection config; env/CLI/runtime layers                                                            | sub-collection namespaces (outer wins)          | runtime config file, CLI flags                                             | env vars only override existing keys; type from lower value          | explicit precedence ladder documented                                                                               |
| **DVC**                | versioned schema; named subsections `['remote "x"']`                                                 | subsections                                     | 4 layers (local/project/global/system) + some env vars                     | validation                                                           | `dvc config --list --show-origin`                                                                                   |
| **Datasette (pluggy)** | per-plugin config via `ds.plugin_config(name, database=, table=)`                                    | `plugins.<plugin-name>.*` root/db/table scopes  | CLI `--setting plugins.plugin-name.key val`                                | plugin validates in startup                                          | `/-/config` endpoint                                                                                                |
| **Traitlets**          | `Configurable` traits (`config=True`), typed, inherited                                              | `c.ClassName.attr` / `--Class.attr=value`       | CLI config re-merged over files                                            | unknown warnings with difflib suggestions; typed `from_string`       | `--show-config`/`--show-config-json`, `generate_config_file()`                                                      |
| **Sphinx**             | `_Opt(default, rebuild, valid_types, description)`, duplicate rejection                              | flat conf.py names                              | `-D section.key=value`, type inferred from default, `-C/--isolated`        | unknown override warning; post-init validation hook                  | docs + warnings                                                                                                     |
| **Pydantic Settings**  | settings class, nested models                                                                        | `env_nested_delimiter="__"`                     | customizable source order (CLI > init > env > dotenv > secrets > defaults) | strict validation; **silently ignores unknown env vars** (pitfall)   | `PYDANTIC_SETTINGS_DEBUG=1` logs each source                                                                        |
| **Dynaconf / Hydra**   | layered files + env sections / config groups                                                         | sections (`[default]`, `[env]`) / config groups | Hydra `+key`, `++key`, `~key`, sweeps, brackets                            | OmegaConf structured/struct modes; validators in Dynaconf            | `dynaconf inspect` history; Hydra `.hydra/config.yaml` + `overrides.yaml` snapshots                                 |
| **Snakemake**          | workflow config + JSON Schema `validate()`                                                           | top-level keys (profiles shallow-merge)         | `--config k=v`, `--configfile`, `--profile`, `--replace-workflow-config`   | schema validation                                                    | `.snakemake` metadata/profile                                                                                       |
| **Nx / Git / pip**     | target defaults / scoped config                                                                      | plugin target defaults                          | CLI > env > files                                                          | stringency per tool                                                  | `nx show ... --verbose` (file/plugin origin per value), `git config --show-origin --show-scope`, `pip config debug` |

**Design-writing takeaways** (from clig.dev, Google SRE workbook ch. 14, Configuration
Complexity Clock, pytest issue #1556, etc.):

- Config is a user interface and a public API: version it, deprecate it, document merge
    semantics per key.
- Discovery (which files) and precedence (which values) are separate concerns; make
    discovery deterministic and warn on shadowed files (pytest #13330: `pytest.ini`
    silently shadowed `pyproject.toml` and wasted hours).
- Keep config declarative value-only; no conditionals/loops/DSL. Workflow logic belongs
    in Python tasks/hooks.
- Prefer explicit named layers/profiles over combinatorial environment matrices;
    document merge depth.
- Avoid `addopts`-style "CLI argv as a config string" (pytest 9 regression #14442 shows
    ordering/circularity bugs).
- Strongest recurring lesson: **fail loud, show origins, make resolution inspectable**.

______________________________________________________________________
