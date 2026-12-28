# Config ecosystem research (05) - synthesis and API proposals

# Synthesis: concrete API proposals for pytask

Goal: preserve hook-based plugin extensibility and existing `session.config`
compatibility while adding typed schema, namespaces, runtime overrides, provenance,
layering and deprecation. Precedent: PR #582 already prototyped typed-settings groups +
`[tool.pytask]` + `PYTASK_` env + deprecation mapping for `ini_options`; issue #231/#258
asked for typed/validated/unknown-warning config. Design below can be built
incrementally.

## 1. Central typed config schema, per-group/plugin namespaces

Add a registration hook (name suggestion `pytask_register_config`) called after
CLI/plugin discovery and before parsing values. Each plugin registers a namespace/group
(possibly multiple) with typed keys:

```python
@hookimpl
def pytask_register_config(spec: ConfigSpec) -> None:
    g = spec.group(
        "build", description="Build behavior"
    )  # or namespace "plugins.parallel"
    g.add(
        "show_capture",
        Enum(ShowCapture),
        default=ShowCapture.ALL,
        description="Captured output shown for failed tasks.",
        aliases=("show-capture",),
        deprecated=...,
    )
    g.add("max_failures", float, default=math.inf, validator=lambda v: v >= 1)
    g.add("ignore", list[str], default=[], merge="extend")
```

Each key metadata: `type`/parser, `default` (value or callable), `description`,
`namespace`, `aliases`, `choices/enum`, constraints/validator, `merge` policy
(`replace`, `extend`/`append`, `deep`), `deprecated` info (`since`, `removed_in`,
`replacement`), maybe `source_mode` (`file`, `cli`, `env` allowed). Supported from
PR582/traitlets/tox/sphinx:

- core groups mirror modules (PR582 `settings.pyi`: `common`, `build`, `capture`,
    `clean`, `collect`, `dag`, `debugging`, `live`, `logging`, `markers`, `profile`,
    `warnings`; plus new `experimental`/`executors`) or keep top-level common keys flat
    for backwards compat;
- plugin groups e.g. `[tool.pytask.plugins.parallel]` or `[tool.pytask.parallel]` (avoid
    collision with core names; explicit owner/namespace registry checking duplicate
    ownership like pytest addini/tox duplicate check);
- expose typed resolved object via `session.settings` (attribute/dict access) while
    keeping `session.config` dict for compatibility (deprecate gradual);
- hooks `pytask_parse_config`/`pytask_post_parse` remain for normalization and
    cross-plugin decisions but operate on typed/resolved config or receive both.

Implementation options: (a) finish PR #582 approach with `typed-settings` + attrs
dataclasses (note dependency weight, current repo removed attrs in #744 for models,
typed-settings adds attrs + cattrs); (b) lightweight stdlib `dataclass`+Tomllib schema
registry with converter functions (no new runtime dep); (c) pydantic-settings only if
willing heavy dependency. Given pytask lightweight core and PR582 stalled on plugin
typing/lazy loading, a stdlib schema registry + optional typed dataclasses is likely
lower risk; can still adopt typed-settings patterns (toml section mapping, loader
ordering, deprecation warnings). Keep existing config hooks API working through an
adapter.

## 2. Unified precedence/layering for all entry points

Define and document one precedence (highest -> lowest), mirroring
Cargo/Dynaconf/pydantic/ruff:

1. explicit programmatic keyword arguments to `build(...)` / API calls (only values
    actually supplied, not signature defaults);
1. explicit CLI flags (`--force`, ...);
1. runtime dotted overrides (`-o/--override key=value`, or `--config key=value` TOML
    snippet as ruff/cargo) + `TOX_OVERRIDE`-like env `PYTASK_OVERRIDE`;
1. environment variables `PYTASK_<GROUP>__<KEY>` (`__` nested delimiter);
1. project config file(s) (or explicit `-c/--config PATH`) + optional profile overlay
    selected by `--profile`/`PYTASK_PROFILE`;
1. defaults from schema.

Problems in current code to fix:

- unify CLI and programmatic paths so `build(force=True)` is not overwritten by file
    `force=false`; `normalize_programmatic_config` currently merges file over raw_config
    (`config_utils.py:122`). Need distinguish explicit kwargs from defaults: use `UNSET`
    sentinel defaults (typing `bool | Unset = UNSET`) or functional wrapper collecting
    kwargs; apply config after resolving which args supplied.
- stop relying on Click `default_map`/`context.params` dual mechanism; read
    file/env/overrides into an intermediate source mapping, resolve typed values once,
    then feed CLI parameter defaults/help explicitly (or let Click defaults show
    resolved values). Keep Click `ParameterSource` or own provenance for explicit CLI
    detection.
- programmatic API validation must run same converters/validators (not bypass Click type
    casting, e.g. string `"false"` should error, not stay truthy).

## 3. Runtime overrides: `-o/--override` and/or `--config KEY=VALUE`

Adopt tox/ruff style dotted overrides:

- `pytask build -o build.show_capture=all -o logging.log_level=DEBUG`
- support `-o` append multiple, last wins; `key+=value` (tox) or repeated extend/append
    syntax for list/container keys; dotted paths map through group hierarchy; validate
    through same schema and type conversion; error suggests known keys / table subkeys
    (ruff) and valid choices (pytask EnumChoice);
- programmatic equivalent e.g. `build(overrides={"build.show_capture": "all"})` or
    keyword overrides; maybe `pytask.override(...)` reusable;
- alternatively `--config path|KEY=VALUE` (ruff/cargo) if `-c` path kept for
    compatibility: `-c` remains path; add `-o/--set`/`--override` for inline to avoid
    overloading. `ruff`/`cargo` examples show strong ergonomics but distinguish file vs
    TOML snippet carefully (ruff requires quoted TOML `--config "lint.foo = 'bar'"`; tox
    `-x ns.key=value` simpler for occasional overrides). Recommend
    `-o/--override ns.key=value` simple string coercion + documented quoting for complex
    values, or ruff-style TOML snippet if TOML types needed (e.g. list/dict). Could
    support both `-o` simple scalar and `--config key=value` TOML snippet? Avoid
    ambiguity; one clear API better.

## 4. Provenance-aware resolved config + `pytask config` / `--show-config`

Implement value wrapper analogous to pytest 9.1.1 `ConfigValue` and git `--show-origin`:

```python
@dataclass(frozen=True)
class ConfigValue:
    value: Any
    source: Literal[
        "default", "file", "env", "cli", "override", "programmatic", "profile"
    ]
    origin: str | Path | None  # file path, env var name, arg snippet, "<api>"
    key_path: str  # canonical dotted key e.g. "build.show_capture"
    deprecated: str | None = None
```

- keep `config.value(key)` returning plain value for hooks/session; optionally
    `session.config_values` / `get_with_origin`.
- Add `pytask config` command (or `pytask build --show-config` and root flag) printing
    table of effective values with origin, like
    `git config --list --show-origin --show-scope`, traitlets `--show-config`
    (`application.py:476-508`), ruff `--show-settings`, tox config. Options `--json`,
    `--key dotted.path` / `--origin`, `--show-origin`, maybe `--show-scope`. Use
    `ctx.get_parameter_source` for CLI vs default_map where applicable.
- Log source of conflicting/overridden values at debug/verbose; warnings for same key
    set in multiple layers; include config files loaded in session header (already
    prints config file path `logging.py:191-193`, could list all loaded files and
    profiles like traitlets).
- Unknown keys: validate after all plugins register (pytest model), warn with
    close-match suggestions (traitlets `difflib.get_close_matches`) pointing to TOML
    file/key; add `strict_config` / `--strict-config` to turn unknown keys into
    configuration error; report deprecated keys separately.

## 5. TOML layout, aliases and backwards-compatible migration

- Support `[tool.pytask]` native TOML schema (PR582 target), preserving
    `[tool.pytask.ini_options]` as deprecated alias mapping flat keys -> canonical
    dotted keys. Example:
    - old `[tool.pytask.ini_options] show_capture = "all"` ->
        `[tool.pytask.build] show_capture = "all"` (or core group choice);
    - `[tool.pytask.ini_options.markers]` -> `[tool.pytask.markers]` table / `markers`
        key;
    - `[tool.pytask.ini_options.experimental] execution-engine = true` -> canonical nested
        path.
- Use deprecation metadata on key/section to emit one warning per key/section with
    replacement path; print migration snippet maybe only when `-v`/once (old #313
    printed TOML snippet; PR582 `TomlFormat.deprecated` printed once). Run warnings
    inside `catch_configured_warnings` so configured filters apply (#974).
- Keep aliases with canonical-name precedence (pytest `_ini_aliases` + origin
    precedence), and make unknown key warning not fire for aliases.
- Resolve `paths` relative to the file that defines them, CLI/env/override relative to
    cwd (Cargo model); keep current behavior for existing flat keys.
- Consider supporting `pytask.toml` (and maybe `.pytask.toml`) in discovery alongside
    `pyproject.toml`, optional `-c PATH` any name; fix docs pixi example (either
    document `pyproject.toml` `[tool.pixi]` + `[tool.pytask]` or support `pixi.toml` if
    desired). At minimum align docs with actual discovery.
- Deprecation/removal metadata also handles removed keys like `database_url` (currently
    hardcoded `ValueError` in `config.py:72-77`) and `--database-url` (#1112);
    error/warning includes replacement/migration text.
- Auto-generate docs reference/help from registered schema (description, type, default,
    choices, group) to prevent current drift (`hook_modules` typo, missing
    logging/experimental options). `pytask config`/`--help` can show effective defaults
    from config as current test expects `[default: stdout]` (`tests/test_cli.py:34-57`).

## 6. Environment and profiles (second phase)

- Env: `PYTASK_<GROUP>__<KEY>` with `__` nested delimiter
    (traitlets/dynaconf/pydantic/PR582 has `prefix="PYTASK_", nested_delimiter="_"`;
    `__` avoids underscore collision in group/key names; or PR582's single `_` with max
    split). Precedence env above config files below CLI/overrides (pydantic/Cargo
    consistent; traitlets loads env then re-merges cli_config). Cast env values via
    schema (bool/int/enum/list JSON or comma separated) and error with key + env var
    name; unknown `PYTASK_*` vars should warn (unlike pydantic's silent ignore) or at
    least under strict config.
- Profiles/layers: `--profile NAME` / `PYTASK_PROFILE` selecting
    `[tool.pytask.profiles.NAME]` or `[tool.pytask.profile.NAME]` overlay merged at
    clearly lower priority than CLI/env/overrides? Typically profile is a selected
    project layer between base file and env/CLI; Dynaconf environment sections
    `[default]` + `[development]`/`[production]`, Snakemake profiles. Useful for
    machine/cluster-specific settings (e.g. executor config). Merge semantics: scalar
    replace, lists replace by default with explicit extend opt (`+=` / `extend` like
    tox/traitlets `LazyConfigValue`); dict deep merge with conflict reporting or
    deterministic replace. Avoid implicit global merge of all config files (Ruff doesn't
    merge parents, uses explicit `extend`; Cargo merges hierarchy). For pytask simplest:
    base config + selected profile + explicit `-c` file overrides? Define order
    explicitly in docs.

## 7. Plugin namespace / state separation

- Register per-plugin schema/namespace; plugin gets typed settings object and emits
    config docs automatically. Avoid plugins reading arbitrary flat keys from shared
    dict (collisions, typo invisibility).
- Keep plugin runtime/internal state out of `session.config` (issue #1119 suggests typed
    stash); e.g. `session.config["_parallel_executor"]` should become private plugin
    state/stash, while config holds only declared user settings with provenance.
- `pytask_parse_config`/`pytask_post_parse` hooks still needed for cross-plugin
    reconciliation (e.g. parallel disables if debugging), but schema registration should
    happen before parsing/validation (like pytest `addoption`/`addini` in plugin
    loading, tox plugin `tox_add_option` + ConfigSet registration).
- Plugin-specific aliases and deprecations: allow
    `spec.add_alias(old, new, deprecated=...)`; plugin namespace e.g. `plugins.parallel`
    and/or short `parallel` registered uniquely; doc example for plugin authors.

## 8. Suggested incremental roadmap

1. **Schema foundation + validation**: introduce ConfigSpec/registry for core keys +
    hook for plugins; wrap `read_config`/programmatic/CLI paths into one source/merge
    pipeline with `ConfigValue` provenance; warn unknown keys with suggestions + strict
    mode; fix programmatic precedence and type validation.
1. **Runtime overrides + show-config**: add `-o/--override dotted.path=value` (and maybe
    `--config TOML` later), `pytask config`/`--show-config` with origin; preserve `-c`
    path; tests for CLI/file/env/programmatic precedence.
1. **TOML layout migration**: add `[tool.pytask]` grouped tables, keep
    `[tool.pytask.ini_options]` alias with deprecation warnings & path mapping (reuse
    PR582 concepts); auto-generate docs from schema, fix docs typos/pixi.
1. **Env/profiles + plugin namespaces**: `PYTASK_` env loader (schema-cast),
    `--profile`/`PYTASK_PROFILE`; plugin registration namespaces and typed settings
    access; separate internal plugin state (stash).
1. **Cleanup/deprecations**: remove legacy flat keys/ini section per schedule,
    declarative deprecation for removed keys (`database_url`), delete old
    `normalize_programmatic_config` duplication once unified pipeline stable.

______________________________________________________________________

## Quick reference links

- pytest source local:
    `.venv/Lib/site-packages/_pytest/config/{__init__,argparsing,findpaths}.py`
- Click docs: https://click.palletsprojects.com/en/stable/commands-and-groups/
- Click local: `.venv/Lib/site-packages/click/core.py`
- traitlets local:
    `.venv/Lib/site-packages/traitlets/config/{loader,configurable,application}.py`
- Sphinx config:
    https://raw.githubusercontent.com/sphinx-doc/sphinx/master/sphinx/config.py
- Sphinx CLI `-D`:
    https://raw.githubusercontent.com/sphinx-doc/sphinx/master/sphinx/cmd/build.py
- tox source: https://github.com/tox-dev/tox/tree/main/src/tox/config
- Ruff config docs: https://docs.astral.sh/ruff/configuration/
- pydantic-settings docs: https://docs.pydantic.dev/latest/concepts/pydantic_settings/
- dynaconf docs: https://www.dynaconf.com/configuration/
- snakemake config docs:
    https://snakemake.readthedocs.io/en/stable/snakefiles/configuration.html
- Cargo config docs: https://doc.rust-lang.org/cargo/reference/config.html
- git config docs: https://git-scm.com/docs/git-config
- pytask files:
    `src/_pytask/{config.py,config_utils.py,click.py,parameters.py,build.py,cli.py,session.py,executors.py,exclusive.py}`,
    `tests/test_config.py`, `tests/test_config_utils.py`, `tests/test_cli.py`
- pytask issues/PRs: #231, #258, #244, #253, #313, #539, #553, #582, #717, #718, #722,
    #723, #767, #868, #974, #1072, #1112, #1119
