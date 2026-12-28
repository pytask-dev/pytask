# pytask configuration redesign — implementation plan

Goal: land the new configuration foundation in **one core PR in pytask**, keeping
existing configs and plugins working, with `pytask config migrate`; then adopt the new
plugin-facing API in a small follow-up PR in `pytask-parallel`.

No tracked files were modified by the research phase.

______________________________________________________________________

## 0. Scope of the core pytask PR

### Must have in the core PR

1. Typed config schema + plugin registration hook (`pytask_config_schema`).
1. Single source-resolution pipeline with provenance (`ConfigValue`, origins, shadowed
    values).
1. Fixed precedence across file / `-O` / dedicated CLI flags / programmatic kwargs.
1. `-O/--override PATH=VALUE` with schema-aware conversion and eager validation.
1. `--strict-config`, `--no-config` / `--isolated`, fixed `--config` discovery behavior.
1. Native `[tool.pytask]` table; `[tool.pytask.ini_options]` accepted as deprecated
    compatibility bridge.
1. New `pytask config` command group: `show`, `describe`, `validate`, `migrate`.
1. All built-in options represented in the schema and validated for every command (fixes
    current cross-command leakage and subcommand-dependent validation).
1. Compatibility layer for old plugin hooks (`pytask_parse_config`, `pytask_post_parse`,
    `pytask_extend_command_line_interface`) and flat plugin config keys.
1. Fix the confirmed precedence/error bugs from the audit, each with regression tests.
1. Docs/changelog/migration guide, including generated option reference from schema if
    practical.

### Recommended follow-up (small PRs in pytask before plugin rollout, if core PR gets too large)

- Generic `PYTASK_*` environment variable layer derived from schema keys.
- Named profiles (`[tool.pytask.profiles.<name>]` + `--profile`), defined as shallow
    explicit overlays.
- Standalone `pytask.toml` discovery and run-metadata config snapshots.
- Generating all CLI flags from the schema (first PR can bind existing Click options to
    schema descriptors).

These do not need schema API changes, so they can follow immediately without affecting
plugin adoption.

### Not in this PR

- Removing legacy hooks or `ini_options`.
- Renaming core CLUI options.
- Rewriting all internal session state handling in one go; `Session.config` keeps dict
    compatibility while gaining provenance access.

______________________________________________________________________

## 1. Target model

### 1.1 Layers and precedence (lowest to highest)

```
schema default
< project config file ([tool.pytask] > legacy [tool.pytask.ini_options])
< profiles (follow-up)
< environment variables (follow-up)
< -O/--override PATH=VALUE
< dedicated CLI flags (explicit on command line only)
< explicit programmatic arguments (build(..., force=True))
```

Rules:

- Parser defaults never participate in merging; only explicitly provided values count.
    Use Click `ctx.get_parameter_source(name) == ParameterSource.COMMANDLINE` (do not
    compare against option defaults).
- A value from a higher layer replaces lower values unless the option spec declares
    `append`/`merge`.
- Explicit programmatic args always win over config files (fixes bug 1).
- CLI `paths` wins over config `paths` (fixes bug 2).
- Config-derived aliases (`s`, `stop_after_first_failure`) only apply if their target
    has no explicit value at the same or a higher layer (fixes bug 10).
- Path bases: values from a config file resolve relative to that file's directory; CLI,
    `-O`, env and programmatic paths resolve relative to CWD. Document and test this.

### 1.2 Canonical configuration layout

Core options keep their current names at root level to minimize migration:

```toml
[tool.pytask]
paths = ["tasks"]
force = true
markers = { slow = "Slow tests" }

[tool.pytask.experimental]
execution-engine = true

[tool.pytask.plugins.parallel]
n_workers = 4
parallel_backend = "loky"
```

- Core keys: `[tool.pytask]` root.
- Plugin keys: `[tool.pytask.plugins.<namespace>]`, namespace declared by plugin schema
    hook.
- Legacy flat plugin keys (`n_workers`) remain accepted as aliases with deprecation
    warnings.
- Legacy table `[tool.pytask.ini_options]` is still read; warning emitted once per run.
- If both `[tool.pytask]` and `[tool.pytask.ini_options]` contain pytask config: hard
    error with migration guidance (`pytask config migrate` can merge? start with error
    to avoid ambiguous precedence).
- Unknown keys warn by default with near-match suggestion; `--strict-config` makes them
    errors. Unknown keys passed through `-O` always error immediately.
- Keys belonging to other commands are recognized and validated, but not injected into
    the active command's config (fixes cross-command leakage). Legacy hook
    implementations still receive only fields they request or all legacy top-level keys
    as before via compat dict; no sentinel values.

### 1.3 Schema API (new hook)

```python
@hookspec
def pytask_config_schema(schema: ConfigSchema) -> None:
    """Register configuration options and namespaces."""
```

`ConfigSchema.add_option(...)` fields (initial proposal):

```python
schema.add_option(
    "plugins.parallel.n_workers",
    type=WorkerCountType(),  # or int | Literal["auto"]
    default="auto",
    help="Number of workers or 'auto'.",
    commands=("build",),  # scope; validation still applies globally
    cli_option="n_workers",  # bind existing Click option, or cli=("-n", "--n-workers")
    aliases=("n_workers",),  # deprecated legacy names with deprecation metadata
    env="auto",  # derived later (follow-up)
    merge="replace",  # replace | append | merge
    secret=False,
    deprecated=None,
)
```

Schema responsibilities:

- reject duplicate canonical keys, duplicate CLI flags, namespace collisions, and
    aliases on another owner's keys with clear owner information;
- provide lookup, prefix iteration (`for_plugin("parallel")`), alias resolution,
    `describe()` data;
- built-in options: auto-derive descriptors from existing Click command params
    (type/default/help/scope) plus explicit descriptors for config-file-only keys
    (`markers`, `task_files`, `filterwarnings`, `experimental`, `executors`, etc.). This
    avoids rewriting every Click decorator at once.
- schema built after all plugins (including `--hook-module`) are loaded.

### 1.4 Resolver and provenance

```python
@dataclass(frozen=True)
class ValueOrigin:
    layer: Literal["default", "file", "override", "cli", "programmatic", "legacy", ...]
    ref: str  # e.g. "file:/proj/pyproject.toml#tool.pytask.paths", "cli:--force", "-O:..."
    shadowed: tuple[ValueOrigin, ...]


@dataclass(frozen=True)
class ConfigValue:
    key: str
    value: Any
    origin: ValueOrigin
```

`ResolvedConfig`:

- `.get(key)` / `.value(key)` / `.origin(key)` / `.entries()`
- `.to_dict(redact=False)` with dotted keys or nested dict
- `.for_plugin(namespace)`
- `.unknown_keys`, `.deprecated_keys`, `.shadowed_keys`
- validation of all declared keys (active or other command), cross-field validators,
    conversion once.

Compatibility: `Session.config` remains a dict-like object (subclass of `dict`) so
existing code/plugins and tests using `session.config["x"]` keep working. It carries
`.origins`/provenance alongside values. Internal runtime keys (`pm`, `root`,
`lockfile_state`, `_executor_factories`, ...) are not treated as user options; they are
added through a dedicated compatibility/internal path rather than merged in the same
user namespace.

### 1.5 Pipeline order (replaces Click default_map injection)

1. Bootstrap discovery: root, config path, `--no-config`, hook modules.
    - Pre-scan argv (or dedicated bootstrap parser) for `paths`, `--config`,
        `--no-config`, `--hook-module` before full Click parse so hook-module plugins can
        register CLI options/schema before parsing (fixes hook-module CLI bug).
1. Load project file (new/legacy), record source origins; do not mutate Click context
    params/default_map.
1. Load installed plugins/schema, including hook-module plugins; build schema.
1. Click parses CLI args normally; read explicit params via
    `ParameterSource.COMMANDLINE`.
1. Parse `-O` overrides eagerly into raw values attached to source records.
1. Resolve all layers with schema into `ResolvedConfig`; validate
    types/choices/cross-field rules; emit warnings/errors with key, value, origins and
    suggestions.
1. Materialize `Session.config` compatibility dict + run legacy hooks on it
    (`pytask_parse_config`, `pytask_post_parse`), recording any mutations. New-style
    normalizers/validators run before legacy hooks.
1. Central command runner catches configuration errors uniformly for every command;
    always calls cleanup safely (`hasattr`/proper relay), no AttributeError masking.

Move or replace current core parse hooks:

- `paths`/CWD/`--config` path bug fixes -> resolver bootstrap.
- `ignore` builtins -> additive default on core `ignore` spec (explicit values append to
    builtins).
- `markers` builtins/sorting -> schema post-processor.
- `stop_after_first_failure`/`max_failures`, `s`/`capture` -> cross-field/alias rules
    respecting provenance.
- logging/capture/exclude/mark/etc. option coercion -> option specs; remove
    `context.params` sibling-default injection.
- side effects like creating `.pytask/.gitignore`, tracing setup remain in configure
    step after validation.

### 1.6 CLI additions

- `-O, --override PATH=VALUE` on commands (repeatable, last wins; `-o` stays
    `dag --output-path`). Value parsing:
    - split on first `=`; resolve PATH against schema (dotted, plugin paths included);
    - parse value with target type: strict TOML literal for bool/int/float/list/dict;
    - for string/path/enum targets, accept TOML-quoted string or bare scalar
        (`-O show_capture=stderr`);
    - reject wrong boolean/int literals (`-O force=notabool`) immediately with suggestion;
    - optional `PATH+=VALUE` for schema-declared additive options (list append/map merge;
        error on scalar);
    - unknown path -> immediate error with `difflib` nearest matches.
- `--strict-config`: escalate unknown/deprecated/shadowed warnings to errors.
- `--no-config` / `--isolated`: ignore config files for reproducible runs.
- `-c/--config FILE`: fix behavior: file-relative path resolution, root = file parent,
    missing section/malformed TOML friendly errors, default paths to CWD when no `paths`
    key present.
- Fix `ColoredCommand.parse_args` Click 8.5 sentinel cleanup and help rendering
    (`[default: <object ...>]`).
- Fix one-way boolean flags where practical by adding `--no-*` counterparts for
    config-boolean overrides (at least `force`, `debug_pytask`, `strict_markers`, etc.)
    or document/handle through `-O force=false`.

### 1.7 `pytask config` commands

- `pytask config show [KEY ...] [--origin] [--format table|json|toml]`
    - resolved values, dotted keys, provenance (`default`, `file:path#key`, `-O`,
        `cli:--flag`), warnings for unknown/deprecated keys, secret redaction.
- `pytask config describe [KEY ...] [--plugin NAME] [--format ...]`
    - all registered options: key, owner/namespace, type, default, help, commands, CLI
        flag, env/override form.
- `pytask config validate [--strict-config]`
    - resolves config without running tasks; exit 1 on errors; CI-friendly output.
- `pytask config migrate [--config FILE] [--dry-run] [--check] [--write]`
    - reads `pyproject.toml` with a format-preserving TOML writer (`tomlkit`; small new
        dependency) so comments/order survive where possible;
    - moves `[tool.pytask.ini_options]` keys to `[tool.pytask]`;
    - maps plugin flat aliases registered by installed plugins to
        `[tool.pytask.plugins.<ns>]` (e.g. `n_workers` -> `plugins.parallel.n_workers`);
    - leaves unrecognized keys at root (never deletes data), reports them;
    - refuses/clarifies if both tables exist;
    - idempotent; `--dry-run` prints unified diff; `--check` exits nonzero if not
        migrated; default applies with `--write` (or default apply; decide in PR review;
        `--dry-run` always available);
    - does not require task paths to exist.
- Ensure `pytask --help` works even with malformed config (help must not fail because
    config parsing is lazy; currently help parses config for defaults). Help for
    `--config`, `--override`, etc. fixed.

### 1.8 Backward compatibility guarantees

- Existing `[tool.pytask.ini_options]` configs keep working (deprecation warning once;
    no behavior change except bug fixes).
- Existing flat plugin keys keep working (legacy hooks and schema aliases). No plugin
    update required to run with new core.
- Existing plugin hooks continue to be called with compatible dict semantics:
    - `pytask_extend_command_line_interface` unchanged.
    - `pytask_parse_config(config)` / `pytask_post_parse(config)` receive a
        `LegacyConfigDict` (dict subclass) containing resolved values + internal keys;
        mutations are allowed and tracked as `legacy` origin. Keys accessed/written by
        legacy hooks are exempt from unknown-key warnings.
    - `pytask_configure` firstresult semantics preserved for compatibility, but core
        internals no longer depend on plugins not overriding it; add guard/deprecation
        note.
- Existing Python API (`build`, `build_dag`, `main`, etc.) signatures/behavior
    preserved; explicit kwargs fixed to outrank files; sentinel/UNSET handling fixed
    internally.
- Existing `Session.config` remains dict-like (`dict` subclass) with all keys existing
    callers expect; provenance available via new attribute/method.
- New schema hook is additive; docs mark old config hooks as legacy/deprecated for
    plugin authors, removal in a future major release.
- All existing tests pass; tests that asserted buggy behavior (e.g. CLI paths overridden
    by config) updated with migration notes.

______________________________________________________________________

## 2. File-level change plan (core repo)

New modules (suggest `_pytask/config/` package; keep `_pytask.config` imports working
via `__init__.py`):

- `config/schema.py` — `ConfigSchema`, `OptionSpec`, validation/registration,
    alias/namespace logic.
- `config/types.py` — typed converters/validators (`bool`, int/range, enums, paths,
    list, table, custom).
- `config/sources.py` — TOML/legacy table reader, CLI/param source extraction, override
    parser, env hooks.
- `config/resolver.py` — layering, merge policies, provenance, unknown/deprecated
    detection, post-processing.
- `config/legacy.py` — `LegacyConfigDict`, compatibility hook adapter, sentinel
    normalization.
- `config/commands.py` — `pytask config show/describe/validate/migrate`.
- `config/migrate.py` — tomlkit rewrite logic.
- `config/core_schema.py` — core option descriptors / Click-derived schema builder.

Modified:

- `src/_pytask/hookspecs.py` — add `pytask_config_schema`; mark legacy hooks.
- `src/_pytask/config.py` — orchestrate new resolver; remove/trim old core
    `pytask_parse_config` mutations.
- `src/_pytask/config_utils.py` — replace
    `set_defaults_from_config`/`normalize_programmatic_config` internals, keep aliases
    if needed for compatibility; fix `find_project_root_and_config`, `read_config`.
- `src/_pytask/cli.py`, `src/_pytask/click.py` — command wiring, `config` group,
    parameter handling, fix parse_args/sentinel cleanup.
- `src/_pytask/parameters.py` — bootstrap/early hook-module loading; `-O`,
    `--strict-config`, `--no-config`; click option annotations linked to schema.
- `src/_pytask/build.py`, `collect_command.py`, `dag_command.py`, `clean.py`,
    `mark/__init__.py`, `profile.py`, `lock.py` — unify error handling/cleanup; read
    values from config compat object; remove per-command duplicate configure try/except
    logic (shared helper).
- Option-owning modules (`capture.py`, `logging.py`, `debugging.py`, `live.py`,
    `warnings.py`, `executors.py`, `exclusive.py`, `skipping.py`, `persist.py`,
    `task.py`, ...) — register specs where needed; replace ad hoc config
    mutation/coercion with schema/validators.
- `src/_pytask/session.py` — `Session.config` compat/provenance access.
- `pyproject.toml` — add `tomlkit` (if migration writer uses it).
- `tests/` — new test suite + fixes.
- `docs/source/reference_guides/configuration.md`, docs_src examples, migration guide,
    CHANGELOG.
- Fix docs drift found: `hook_modules` -> `hook_module`, pixi config table, `sort_table`
    wording, string `ignore`, path semantics.

______________________________________________________________________

## 3. Test plan (core PR)

1. **Schema unit tests**: dotted lookup, namespace isolation, duplicate keys/CLI flags
    rejection, aliases, deprecation metadata, prefix iteration, `describe` snapshot.
1. **Precedence matrix** parametrized over every pair of layers
    (default/file/profile/env/-O/CLI/API) and value kinds (bool false, int, list
    replace vs append, dict merge, path); all commands.
1. **Regression tests for every confirmed bug** in the research audit: file vs
    programmatic, config vs CLI paths, error masking in all commands, subcommand
    validation, sentinel leaks/`build_dag({})`, explicit `--config` errors/no-paths
    default, string paths, `pdb_cls`, config alias override precedence, hook-module CLI
    options, unknown keys.
1. **Override tests**: TOML literals, bare strings for string targets, bad types/typos
    suggestions, unknown path errors, `+=`, repeated last-wins, nested
    `experimental.execution-engine`, plugin dotted path.
1. **Provenance tests**: `config show --origin`, shadowed history, redaction, JSON
    schema snapshot, unknown/ deprecated warnings + `--strict-config`.
1. **Migration tests**: fixture pyproject files (comments, ordering, inline tables,
    pyproject with other tools), legacy -> new, plugin flat alias mapping, unknown keys
    preserved, idempotence, `--dry-run`/`--check`, both-tables error.
1. **Legacy plugin compatibility tests**: local test plugins using old hooks and flat
    keys, hook-module plugin, plus fixture simulating pytask-parallel options
    (`n_workers`, `parallel_backend`, `-n`, parsing/validation).
1. **CLI/help tests**: `--help` with malformed config, default rendering, `--no-config`,
    `pytask config` help and exit codes, all commands config failure cleanup.
1. Run full `just check` / pre-commit; optionally CI job installing pytask-parallel (or
    a cloned branch) to run its tests against the core branch before merging.

______________________________________________________________________

## 4. pytask-parallel follow-up PR

Current state (verified from upstream):

- `plugin.py` registers `build` and `config`.
- `build.py` adds `-n/--n-workers` and `--parallel-backend` via
    `pytask_extend_command_line_interface`.
- `config.py` uses `pytask_parse_config` reading flat `n_workers`, `parallel_backend`,
    `_named_executors`; `worker_count(value)` handles `auto`/int/string;
    `_configure_experimental` mutates executors/defaults; `pytask_post_parse` registers
    backends/logging and disables parallel on debugging/dry-run/explain.
- Config tests use `[tool.pytask.ini_options]` flat keys.

Changes in plugin PR (after core release, pin `pytask>=<new version>`):

1. Add `pytask_config_schema(schema)` declaring:
    - `plugins.parallel.n_workers`: type `int | Literal["auto"]` (custom
        `WorkerCountType`), default `"auto"`, help, `commands=("build",)`, CLI binding to
        existing `-n/--n-workers`, legacy alias `n_workers`.
    - `plugins.parallel.parallel_backend`: enum `ParallelBackend`, default validation,
        CLI binding `--parallel-backend`, legacy alias `parallel_backend`.
    - Keep `build.py` CLI definitions or let core generate from schema; preserve custom
        experimental `_BackendChoice` conversion behavior either as custom type or
        post-processor.
1. Move type validation/`worker_count` resolution into schema type/post-processor; keep
    cross-option validation (`n_workers` + named executors conflict,
    debugging/dry-run/explain interplay, experimental executor normalization) in
    post-configure logic reading canonical values.
1. Accept old flat keys via declared aliases -> emit deprecation warning pointing to
    `[tool.pytask.plugins.parallel]` / dotted key; new canonical keys no warning.
1. Ensure `-O plugins.parallel.n_workers=4`, `pytask config show --origin` and
    `describe --plugin parallel` include options; `pytask config migrate` moves old
    keys to `[tool.pytask.plugins.parallel]`.
1. Keep public Python/CLI behavior: `-n/--n-workers`, `--parallel-backend`,
    `build(n_workers=...)`, experimental executor config (`executors`,
    `default_executor`, `default_async_executor`) unchanged core keys.
1. Update `tests/test_config.py` with new layout plus legacy layout tests; update
    docs/README/changelog; remove temporary git pin of pytask once core release is out.
1. Cross-repo verification: run pytask-parallel test suite against core PR branch before
    merging core; after core release run full matrix on Windows/Linux and Dask/Coiled
    optional tests.

______________________________________________________________________

## 5. Suggested commit sequence in the core PR

1. `refactor(config): add typed schema and provenance model` (new modules + unit tests,
    no behavior change yet).
1. `fix(config): resolve sources with documented precedence` (fix bugs 1/2/10,
    sentinels, path bases; integrate resolver; keep legacy hooks).
1. `feat(cli): add -O overrides, --strict-config, --no-config` (+ hook-module bootstrap
    fix, parse_args fix).
1. `feat(config): add config show/describe/validate/migrate` (+ tomlkit).
1. `refactor(config): migrate built-in options to schema` (remove sibling
    defaults/cross-command leakage; unify errors/cleanup).
1. `test: add precedence matrix, compatibility, migration snapshots`
1. `docs: add configuration migration guide and update reference/changelog`.
1. Only after this PR merges/releases: `pytask-parallel` schema adoption PR.

If core PR review becomes too big, split commits 1–2 as an internal prep PR and 3–7 as
the user-facing PR; plugin rollout still waits for core release either way.
