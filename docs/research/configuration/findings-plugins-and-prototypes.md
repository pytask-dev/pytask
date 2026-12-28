# Config handling experiments - findings (continued)

## Experiment 2 — plugin config namespacing, CLI options, hook ordering

Reference plugin files:

- `scripts/config_experiments/plugin_acme.py` (third-party-style plugin: `--acme-mode`
    click option, `pytask_parse_config` reading both flat `acme_mode` and nested
    `[tool.pytask.ini_options.acme]`, validation, logs)
- `scripts/config_experiments/plugin_beta.py` (deliberately collides on `--acme-mode`
    and config keys `acme`/`shared`)
- `scripts/config_experiments/run_with_plugins.py` (simulates installed
    `[project.entry-points.pytask]` by injecting a fake distribution into
    `importlib.metadata.distributions`)

### E2-1 (design smell): flat global config dict is the only plugin contract

Today a plugin implements:

```python
@hookimpl
def pytask_parse_config(config: dict[str, Any]) -> None:
    config["acme_mode"] = config.get("acme_mode", "off")
```

There is no registration, namespace, validation, or ownership. If the plugin wants
nested TOML (`[tool.pytask.ini_options.acme] mode = "fast"`), it must implement its own
fallback logic (our prototype plugin did). Two plugins can claim the same key; observed
with fake entry points `plugin_acme` + `plugin_beta`:

```text
beta  parse_before ... {"acme_mode": "fast", "shared": null}
beta  parse_after  {"shared": "written-by-beta", "acme": {"mode": "beta-overwrite"}}
acme  parse_before ... {"acme_mode": "fast", "acme_table": {"mode": "beta-overwrite"}}
ValueError: acme mode must be off/fast/slow, got 'beta-overwrite'
```

Hook order (pluggy LIFO): both plugins are registered from entry points in discovery
order `acme, beta`; pluggy calls `beta` first, then `acme`. Reversing the fake
entry-point order flips who runs first. `tryfirst`/`trylast` can force order, but
nothing warns about conflicting keys; the last writer silently wins if values are
compatible.

### E2-2 (bug): `--hook-module` plugin CLI options work in `--help` but not parsing

Repro with `plugin_acme.py`:

```powershell
uv run python -m pytask build --hook-module scripts/config_experiments/plugin_acme.py --help
# shows: --acme-mode  Execution mode understood by the Acme plugin.

uv run python -m pytask build --hook-module scripts/config_experiments/plugin_acme.py --acme-mode slow
```

Second command observed:

```text
Error: No such option '--acme-mode'. Did you mean '--log-file-mode'?
```

`--hook-module` is eager and registers the module during parameter processing, after the
click parser has already been built. `tests/test_hook_module.py` only asserts the option
appears in `--help`, so this is masked. Installed entry-point plugins (fake distribution
test) parse `--acme-mode slow` correctly.

### E2-3 (design smell): hook ordering differs for entry-point vs hook-module plugins

Same `plugin_acme.py` code, `pytask_parse_config` observing built-in-normalized config:

Entry-point plugin observed:

```json
{"paths_type": "list", "paths": [".../project"], "ignore_head": [".codecov.yml", ".gitignore"], "markers_has_try_first": true, "acme_mode": "fast"}
```

`--hook-module` plugin observed:

```json
{"paths_type": "list", "paths": [".../project"], "ignore_head": [], "markers_has_try_first": false, "acme_mode": "fast"}
```

Entry-point plugins are registered before built-ins, so pluggy LIFO runs built-ins
first; `--hook-module` (registered during parsing) runs before built-ins. A plugin
reading `config["ignore"]` or `config["markers"]` gets different values depending on how
it was loaded (raw user patterns/markers vs built-ins appended). This ordering is
undocumented and fragile; centralizing normalization before plugin parse hooks (or
documenting explicit ordering phases) would make plugin behavior deterministic.

### E2-4 (design smell): duplicate options/config keys are not rejected

When two entry-point plugins both append `--acme-mode`:

- `build --help` shows two `--acme-mode` rows (our count found 3 substring matches; two
    table rows plus continuation).
- Running `build --acme-mode slow` emits on stderr:

```text
UserWarning: The parameter --acme-mode is used more than once. Remove its duplicate as parameters should be unique.
```

Click still picks one; config key collisions then crash later depending on handler. No
registration-time error. A central registry/prototype rejects this early (see
`prototype_plugin_config.py`).

### E2-5 (ok / UX gaps): plugin option/default visibility

With entry-point `plugin_acme` and config `acme_mode = "fast"`:

- `build --help` shows `--acme-mode ... [default: fast]` (Click default_map integration
    works).
- Config `beta_config_key = "hello"` (no corresponding CLI option) appears nowhere in
    `--help`; nested `[tool.pytask.ini_options.acme] mode = "slow"` also does not show
    in `--help` (option shows no/existing default; `slow` not visible).
- Plugin option `--acme-mode` only exists on `build`; `collect --help` does not show it
    (expected), but config `acme_mode = "fast"` is still injected into collect's config
    dict (see E1-5).
- Invalid plugin value `acme_mode = "warp"`:
    - `build`: exit 2 with rich traceback ending
        `ValueError: acme mode must be off/fast/slow, got 'warp'`.
    - `collect`: exit 1, same traceback plus masked
        `AttributeError: 'HookRelay' object has no attribute 'pytask_unconfigure'`
        (E1-10).

______________________________________________________________________

## Experiment 3 — runtime overrides / profiles / env mapping prototype

Current state (confirmed via `01_cli_surface.py`):

- No `-o`, `--override`, `-O`, `--profile`, or environment-variable config mapping
    exists.
- `-o` is already taken on `dag` by `-o/--output-path`; adding `-o` to all commands
    would collide (Click emits duplicate-parameter warnings like E2-4).
- `-O` and `--override` are free on every command. Also no `envvar=` on any Click
    parameter and `cli.context_settings` has no `auto_envvar_prefix`.

Worked prototype: `scripts/config_experiments/prototype_overrides.py` (output in
`prototype_overrides_output.txt`).

### E3-1: parsing and applying dotted overrides

Prototype API:

```python
parse_override_value("true")  # True
parse_override_value("5")  # 5
parse_override_value('"text"')  # 'text'
parse_override_value('["a", "b"]')  # ['a', 'b']
parse_override_value('{mode = "fast"}')  # {'mode': 'fast'}
parse_override_value("notabool")  # OverrideError
```

- Uses TOML literal syntax via `tomllib.loads("value = " + raw)`; rejects bare words
    instead of silently turning typos into truthy strings. Dates parse as
    `datetime.date` (may want to restrict allowed value types).
- `deep_set` supports dotted keys (`experimental.execution-engine=true`,
    `markers.slow="slow!"`, `ignore=["a","b"]`) while preserving sibling keys.
- Conflict checks work:
    - `-O force.notabool=true` →
        `OverrideError: Cannot set force.'notabool': 'force' is not a table (it is False from file:pyproject.toml).`
    - `-O experimental=true` when file has table →
        `Cannot set 'experimental' to True: it is already a table ...`
    - `-O force=notabool` → invalid TOML literal error.
    - `-O no_equals` → must be `key=value`.
- Later repeated `-O key=...` naturally wins (applied in order).

### E3-2: profile + env mapping resolution

Prototype supports:

```toml
[tool.pytask.profiles.ci]
force = true
show_capture = "all"
experimental = { "execution-engine" = true }
```

and env:

```text
PYTASK_OVERRIDE='show_capture="stdout";markers.fast="Fast tests"'
PYTASK_FORCE=false
```

Chosen prototype precedence (lowest → highest):

```text
defaults < pyproject base < selected profile < env < -O/--override < explicit CLI flags
```

Observed resolved output for sample with profile `ci`, env overrides, `-O`
`markers.slow="Slow tests (override)"` and `force=true`:

```json
{
  "force": true,
  "show_capture": "stdout",
  "verbose": 1,
  "ignore": ["generated/*"],
  "markers": {"slow": "Slow tests (override)", "fast": "Fast tests"},
  "experimental": {"execution-engine": true}
}
```

with leaf provenance e.g. `show_capture: env`, `marks.slow: -O`,
`experimental.execution-engine: file+profile:pyproject.toml`. Missing profile errors
with available list: `Profile 'nope' not found. Available: ['ci', 'coverage']`. Profile
`paths` are resolved relative to the config file in the prototype.

### E3-3: Click integration prototype

Because `set_defaults_from_config` already uses `ctx.default_map`, overrides can feed
into the same map: resolve file+profile+env+`-O`, update `ctx.default_map`, and let
Click apply explicit command-line flags on top. Prototype `OverrideCommand` orders
`override`/`profile` params before `config` (unlike current
`_iter_params_for_processing`, which hardcodes `paths`, `config`, `hook_module` only).
Observed:

```text
-c file --show-capture no                     -> show_capture=no
-c file -O 'show_capture="stderr"'            -> show_capture=stderr
-c file -O 'show_capture="stderr"' --show-capture stdout -> show_capture=stdout
-c file -O force=notabool                         -> click error exit 2
-c file --profile ci -O experimental.execution-engine=false
  -> force=True show_capture=all experimental={'execution-engine': False}
```

UX issues found in the prototype:

- Error for invalid `-O` is currently attributed to `-c`/`--config` in Click's message
    (`Invalid value for '-c' / '--config': Invalid override value ...`) because
    resolution happens in the config callback. In a real design, parse and validate each
    `-O` in its own callback (or report it as `-O`).
- Ordering between `-O` and explicit CLI flags is a decision: prototype makes explicit
    flags win (they are more specific CLI input); alternatively `-O` could be highest as
    a "forced override". Same for env vs profile.
- Need to avoid naming conflict with existing `dag -o` and decide whether `--profile`
    clashes conceptually with the existing `pytask profile` command (option name itself
    is free).
- Simple `PYTASK_*` env mapping is ambiguous with existing env (e.g.
    `PYTASK_CONFIG_PROBE` used by our probe); a namespaced prefix or explicit
    `PYTASK_OVERRIDE` is safer.

______________________________________________________________________

## Experiment 4 — introspection/validation and `--show-config` prototype

Current state: no command/option prints resolved config or provenance. A user can only
see effective values by adding a hook module or reading session config programmatically;
`--help` shows config-file defaults only for options that are Click options on that
command (e.g. `show_capture`, `verbose`), not for `markers`, `task_files`, arbitrary
plugin keys, or `experimental`.

Prototype `prototype_show_config.py` (output: `prototype_show_config_output.txt`)
resolves a sample project with:

- file: `paths=["tasks"]`, `show_capture="no"`, `markers={slow="Slow tests"}`,
    `ignore=["generated/*"]`, `experimental={"execution-engine": false}`,
    `unknown_typo=1`
- `-O show_capture="stderr" -O experimental.execution-engine=true -O markers.slow="Very slow"`
- explicit CLI `--force --verbose 2`

Output:

```text
Configuration: ...\show_config_sample\pyproject.toml
Root:          ...\show_config_sample

KEY                          VALUE                                          SOURCE
paths                        ["C:/.../show_config_sample/tasks"]            file:pyproject.toml
ignore                       ["generated/*"]                                file:pyproject.toml
force                        true                                           cli:--force
verbose                      2                                              cli:-v/--verbose
show_capture                 "stderr"                                       -O
markers                      {"slow": "Very slow"}                          -O
experimental                 {"execution-engine": true}                     -O
unknown_typo                 1                                              file:pyproject.toml  [unknown key]
  markers.slow                 "Very slow"                                  -O
  experimental.execution-engine true                                         -O

Warnings:
  ! Unknown config option 'unknown_typo' in pyproject.toml. Check for a typo or ensure its plugin is installed.
```

JSON mode gives `{key, value, source, unknown}` entries; actual current pytask run on
the same project (`build --force --verbose 2`) via probe showed matching values except
`show_capture` stays `no` (no `-O` in current code), `unknown_typo` is silently
accepted, and `ignore` gets built-ins appended. Ideas surfaced:

- Collect provenance in layers: default, file (`pyproject.toml`), profile, env, `-O`,
    explicit CLI. Click 8.5 has `Context.get_parameter_source(name)` with
    `ParameterSource.{COMMANDLINE, ENVIRONMENT, DEFAULT_MAP, DEFAULT, PROMPT}`, which
    can provide reliable CLI/dynamic-default provenance if the Click context is threaded
    through to config resolution (currently it is not).
- Central known-key registry assembled from built-in options (Click params + non-Click
    keys like `markers`, `task_files`, `ignore`, `paths`, `stop_after_first_failure`,
    `experimental`, etc.) and plugin registrations; use it for unknown-key warnings and
    `--strict-config` behavior.
- `--show-config` should probably be an eager option on the commands (maybe
    `--show-config[=text|json]`) that exits without collecting/executing tasks.
- In current code, `ignore`/`markers` are mutated by parse hooks (built-ins appended),
    so showing both raw config-file values and effective values (or marking derived
    values) is useful.

______________________________________________________________________

## Experiment 5 — pytest mental model comparison

Script `05_pytest_compat.py` sets up a temp pytest project with `pytest.ini`,
`conftest.py`, and a test. Plugin registers typed ini options:

```python
def pytest_addoption(parser):
    parser.addini("myflag", "boolean plugin flag", type="bool", default=False)
    parser.addini("myint", "integer plugin option", type="int", default=1)
    parser.addini("mylist", "list plugin option", type="linelist", default=[])
```

Observed behaviors:

| Scenario                                       | pytest                                                                                                                                                                                 |
| ---------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `unknown_ini = 1` in config                    | warning `PytestConfigWarning: Unknown config option: unknown_ini`, test still runs; `pytest --strict-config` turns it into `ERROR: Unknown config option: unknown_ini` (exit nonzero). |
| `pytest -o myflag=true -o myint=5 -o mylist=x` | `getini` returns `True 5 ['x']`; `-o` values are strings, converted by registered ini type on read.                                                                                    |
| `pytest -o mylist=x -o mylist=y`               | Last wins → `['y']` (replaces, does not merge).                                                                                                                                        |
| `pytest -o does_not_exist=1`                   | Warning `Unknown config option: does_not_exist`, not an error (unless strict config).                                                                                                  |
| `pytest -o myflag=maybe -o myint=abc`          | Values accepted at parse; `getini("myflag")` raises `ValueError: invalid truth value 'maybe'` when consumed (ignored test error).                                                      |
| Wrong ini type from file                       | same type conversion error when consumed.                                                                                                                                              |
| Plugin option metadata                         | Central registration gives name, help, type, default; unknown names are detected.                                                                                                      |

Implications for pytask:

- Pytest's flat ini namespace is still string-based, but it has a **registry** (`addini`
    with type/default/help), unknown-key warnings, `--strict-config`, and built-in `-o`
    with last-wins semantics. Pytask's config is a flat dict with no registration or
    unknown-key detection, but typed TOML values and nested tables (e.g. `experimental`,
    `markers`) have no pytest equivalent.
- A pytask `--strict-config`/`--show-config` and `-O` override fit naturally; `-o` is
    already used by `dag`, so `-O`/`--override` is the safer spelling unless `dag`'s
    short flag is changed.

______________________________________________________________________

## Prototype code paths and API sketches that worked

1. `scripts/config_experiments/prototype_overrides.py`
    - Working: TOML-literal override parser, dotted deep merge with conflict errors,
        profile merge (`[tool.pytask.profiles.<name>]`), env override mapping, provenance
        dict, Click `default_map` integration with `-O` processed before `-c`.
    - Proposed public CLI sketch:
        `pytask build -c pyproject.toml --profile ci -O show_capture='"stdout"' -O experimental.execution-engine=true -O markers.slow='"Very slow"'`;
        use `-O`/`--override` (free) not `-o` (`dag` conflict); validate each `-O` in
        its own Click callback and report errors against `-O`, not `-c`.
1. `scripts/config_experiments/prototype_show_config.py`
    - Working `--show-config` text/JSON skeleton with per-leaf provenance and unknown-key
        warnings; uses prototype resolver and compares against actual current pytask
        output via `probe_plugin.py`.
1. `scripts/config_experiments/prototype_plugin_config.py`
    - Working central `ConfigRegistry` prototype:

        - `ConfigOption(key="acme.mode", coerce=..., default="off", help=..., owner="pytask-acme", cli=("--acme-mode",), choices=(...))`
        - duplicate `ConfigOption` key raises with both owners; duplicate CLI option raises
            against seeded built-ins (`--force`);
        - `load_toml_section()` accepts nested `[acme] mode` and flat `acme_mode`, applies
            type coercion/choices, reports unknown child keys;
        - `to_click_option()` shows generated Click metadata.

    - Proposed plugin API sketch:

        ```python
        @hookimpl
        def pytask_register_config(registry: ConfigRegistry) -> None:
            registry.register(
                ConfigOption(
                    key="acme.mode",
                    coerce=_coerce_str,
                    default="off",
                    help="Acme execution mode.",
                    owner="pytask-acme",
                    cli=("--acme-mode",),
                    choices=("off", "fast", "slow"),
                )
            )
        ```

        A real implementation could also expose `config["acme"]["mode"]` or
        `session.config` accessor views alongside the flat dict for compatibility, and
        hook the registry into `--show-config`/unknown-key validation.

## Suggested priorities

1. Fix precedence consistency (E1-1, E1-2) and decide/document list merge semantics;
    align tests (`tests/test_config.py` currently asserts config paths beat CLI paths).
1. Fix masked configuration errors (E1-10) and unify explicit `--config` error handling
    (E1-8); fix `build_dag({})` sentinel (E1-6) and help sentinel rendering (E1-7).
1. Normalize config once in a central registry (built-in + plugin) with type validation,
    unknown-key warnings/`--strict-config`, and provenance (E1-5, E1-11, E2-1, E4).
1. Fix `ignore = "..."` (E1-4) and string `paths` resolution (E1-9).
1. Design `-O/--override` + profiles/env (E3) on top of the registry; align
    `--show-config` with the same metadata.
