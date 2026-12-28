# Config ecosystem research (05) — external architectures + pytask history/docs/issues

Scope: (A) best-in-class config systems from installed packages/source/docs, and (B)
pytask's own config history, docs, changelog and GitHub issues/PRs.

Environment: Windows, pytask repo `C:\Users\tobia\git\pytask`, Python 3.13.11, pytest
9.1.1, click 8.5.0, pluggy 1.7.0, traitlets 5.14.3, IPython/jupyter_core installed. No
tracked files modified. Scratch probe was run in a temp directory outside the repo.

______________________________________________________________________

# Part A — external implementations

## 1. pytest (installed 9.1.1) — registered typed INI registry + origin-aware values

Files:

- `.venv/Lib/site-packages/_pytest/config/argparsing.py`
- `.venv/Lib/site-packages/_pytest/config/__init__.py`
- `.venv/Lib/site-packages/_pytest/config/findpaths.py`
- `.venv/Lib/site-packages/_pytest/helpconfig.py`

### 1.1 Registry: `Parser.addini(name, help, type=None, default=NOTSET, aliases=())`

`argparsing.py:181-262` stores `_inidict[name] = (help, type, default)` and
`_ini_aliases[alias] = name`. Types are a closed set: `string`, `paths`, `pathlist`,
`args`, `linelist`, `bool`, `int`, `float`. Defaults are inferred from type
(`__init__.py:1690-1700`):

```text
paths/pathlist/args/linelist -> []
bool -> False
string -> ""
int -> 0
float -> 0.0
```

`getini(name)` (`__init__.py:1676-1711`) resolves aliases to canonical names, caches in
`_inicache`, and raises `ValueError("unknown configuration value")` if unregistered.
This registration is the plugin extension point: any plugin adds INI options with
`parser.addini(...)` in `pytest_addoption`.

### 1.2 Config sources / discovery

`findpaths.py:22-43` defines provenance-aware value wrapper:

```python
@dataclass(frozen=True)
class ConfigValue:
    value: object
    origin: Literal["file", "override"]
    mode: Literal["ini", "toml"]
```

`load_config_dict_from_file` (`findpaths.py:58-155`) supports:

- `.ini`: `[pytest]` section (or `pytest.ini`/`.pytest.ini` always valid)
- `.cfg`: `[tool:pytest]` only; plain `[pytest]` in setup.cfg raises
- `.toml`:
    - `pytest.toml`/`.pytest.toml` -> `[pytest]` native TOML mode
    - `pyproject.toml` -> `[tool.pytest]` native TOML mode, or legacy
        `[tool.pytest.ini_options]` converted to strings ("ini mode")
    - both `[tool.pytest]` and `[tool.pytest.ini_options]` simultaneously is an error.

`locate_config` (`findpaths.py:158-202`) searches directories upward in order:
`pytest.toml`, `.pytest.toml`, `pytest.ini`, `.pytest.ini`, `pyproject.toml`, `tox.ini`,
`setup.cfg`. It records `ignored_config_files` when a lower-priority config already
exists in the same directory. Parent walk stops at the first valid config (not
necessarily `.git`). `determine_setup` (`findpaths.py:278-342`) handles `--inifile`,
`--rootdir`, common ancestor.

### 1.3 `-o/--override-ini`

CLI registration (`helpconfig.py:112-119`):

```python
group._addoption(
    "-o",
    "--override-ini",
    dest="override_ini",
    action="append",
    help='Override configuration option with "option=value" style, ...',
)
```

Parsing (`findpaths.py:253-272`):

- splits each occurrence on the first `=` only; missing `=` raises `UsageError`;
- last `-o key=value` for same key wins; stored as
    `ConfigValue(user_value, origin="override", mode="ini")`;
- override values are always strings in "ini" mode, so they go through the registered
    type coercion in `_getini_ini` (bool via `_strtobool`, int, float, args via
    `shlex.split`, linelist split on newlines, paths relative to config dir or cwd if no
    config).

`Config.parse` (`__init__.py:1512-1631`):

- first parses known args (`parse_known_args`, argparse) to obtain rootdir / inifile /
    `override_ini`;
- `determine_setup` applies overrides into `_inicfg`;
- plugins loaded later can add more `addini` registrations/options;
- `addopts` is read from ini and prepended to args (one-level only; may add more
    overrides which then update `_inicfg` and clear `_inicache`, lines 1559-1572);
- final parse runs after plugin loading.

Key subtlety: alias precedence in `_getini` (`__init__.py:1722-1757`) chooses best
candidate by `(origin == "override", is_canonical)`, so a CLI override of either
alias/canonical beats file values.

### 1.4 Unknown keys and strict validation

`_validate_config_options` runs after collection (`__init__.py:1440-1464`):

```python
def _validate_config_options(self) -> None:
    for key in sorted(self._get_unknown_ini_keys()):
        self._warn_or_fail_if_strict(f"Unknown config option: {key}\n")
```

`_get_unknown_ini_keys` = `_inicfg.keys() - (_inidict.keys() | _ini_aliases.keys())`.
`_warn_or_fail_if_strict` (`__init__.py:1499-1506`) raises `UsageError` if
`strict_config` (or legacy `strict`) is set, otherwise emits `PytestConfigWarning`. This
catches typo'd keys after late-loading plugins had a chance to register their options.

### 1.5 Type validation / modes

`_getini_ini` (`__init__.py:1759-1818`) coerces from string; `_getini_toml`
(`__init__.py:1820-1902`) validates native TOML types strictly (bool is not accepted as
int, list items must be strings, etc.). This is a useful pattern: legacy string mode vs
native typed TOML mode.

### 1.6 Other useful APIs

- `Config.fromdictargs(option_dict, args)` (`__init__.py:1284-1292`): create config for
    subprocesses by injecting parsed options.
- `--trace-config` (`helpconfig.py:94-100, 275-293`): prints active plugins and
    config-related trace.
- `PYTEST_ADDOPTS` env var is parsed with `shlex.split` and prepended to CLI args
    (`__init__.py:1522-1528`).
- `--override-ini` can also be triggered from `addopts` via a custom `OverrideIniAction`
    (`argparsing.py:469-503`).

______________________________________________________________________

## 2. Sphinx — registered config values with types + CLI `-D` dotted overrides

Sources fetched from GitHub `sphinx-doc/sphinx` master:

- `https://raw.githubusercontent.com/sphinx-doc/sphinx/master/sphinx/config.py`
- `https://raw.githubusercontent.com/sphinx-doc/sphinx/master/sphinx/cmd/build.py`

### 2.1 Registration schema (`sphinx/config.py`)

`Config.config_values` maps each name to
`_Opt(default, rebuild, valid_types, description)`. Extension API
`Config.add(name, default, rebuild, types, description)` (`sphinx/config.py`,
`Config.add`) rejects duplicates with
`ExtensionError("Config value %r already present")`. `valid_types` may be a frozenset of
types or an `ENUM(...)` candidate set. Values are exposed as attributes on `app.config`.

Precedence in `Config.__getattr__`:

1. CLI overrides (`_overrides`, converted from strings);
1. `conf.py` (`_raw_config`);
1. registered default (callable defaults evaluated with config).

### 2.2 CLI `-D` parsing and dotted keys

`build.py:_parse_confoverrides` splits each `-D name=value` on first `=` (`partition`),
stores string into `confoverrides`; `-A` adds `html_context.*` entries.

`sphinx/config.py:Config.__init__` handles dotted overrides:

```python
for name in list(self._overrides.keys()):
    if "." in name:
        real_name, _, key = name.partition(".")
        raw_config.setdefault(real_name, {})[key] = self._overrides.pop(name)
```

Only `real_name` is validated against `self._options`; nested dict elements are applied
into `raw_config` (and later type checked by `check_confval_types`). Unknown override
names are warned in `_report_override_warnings`:
`"unknown config value %r in override, ignoring"`.

`Config.convert_overrides` converts string override according to default/valid types:
bool accepts `'0'`/`'1'` (or any string if multiple valid types), list split on commas,
int -> `int(value)`, dict directly cannot be overridden (error recommends
`name.key=value`), str/None unchanged, callable defaults pass through.

`check_confval_types` runs on `config-inited` and warns with expected vs actual types
(or ENUM candidates). `Config.__setattr__` maintains aliases (`master_doc`/`root_doc`,
`copyright`/`project_copyright`).

Takeaways: registered schema + default-type-driven conversion + warnings for unknown
keys + conditional validation hook (`config-inited`).

______________________________________________________________________

## 3. traitlets 5.14.3 (`Configurable` / `Application`) — hierarchy, dotted traits, env, generated config, show-config

Files:

- `.venv/Lib/site-packages/traitlets/config/loader.py`
- `.venv/Lib/site-packages/traitlets/config/configurable.py`
- `.venv/Lib/site-packages/traitlets/config/application.py`
- jupyter_core `application.py` for `--generate-config` writing.

### 3.1 Typed traits are registrations

Traits declared as class attributes with `.tag(config=True)` and `help=...` define type,
default, validation (trait machinery) and documentation:

```python
log_level = Enum(
    (0, 10, 20, ...),
    default_value=logging.WARN,
    help="Set the log level by value or name.",
).tag(config=True)
```

`Application.classes = [ClassA, ClassB]` lists configurable classes whose config traits
are exposed on CLI, config file generator, and config loading.

### 3.2 `Config` dotted mapping and merge

`loader.py:224-376`: `Config` is nested dict-like with capitalization convention for
sections (`Class.trait`). `Config.merge` recursively merges `Config` sections and
special `LazyConfigValue` append/extend/update operations; plain values overwrite.
`collisions()` returns conflicts for logging warnings.

`LazyConfigValue` (`loader.py:85-217`) supports:

- list: append/extend/prepend/insert
- dict/set: update/add
- merges lower-priority values with higher-priority list operations instead of replacing
    whole containers.

### 3.3 Loading / precedence

`Application.parse_command_line` (`application.py:840-888`):

- builds CLI loader (`KVArgParseConfigLoader`) with aliases/flags + arbitrary
    `--Class.trait=value`;
- stores result in `self.cli_config` then `update_config(self.cli_config)`.

`KVArgParseConfigLoader` (`loader.py:989-1140`):

- scans all registered classes' config traits and creates argparse options for aliases
    and `--Class.trait` (dot handling `_DOT_REPLACEMENT`);
- recognizes arbitrary `--Class.trait=value` via `_DefaultOptionDict`
    (`loader.py:742-778`) -> `_KVAction`);
- values wrapped as `DeferredConfigString` / `DeferredConfigList` and converted when
    installed on traits (trait `from_string`/`from_string_list`), allowing type-specific
    parsing;
- unrecognized alias only logs warning by default.

Config file loading (`application.py:891-971`):

- `_load_config_files` searches `basefilename.py` and `.json` in path order;
- `load_config_file` merges files, then re-merges `self.cli_config` at the end
    specifically to preserve CLI priority over later-loaded files (comment line 969);
- logs collisions between config files.

Environment loading (`application.py:973-993`):

- `PREFIX = self.name.upper().replace("-", "_")`;
- splits env var names on `__` for nested sections, e.g. `PREFIX_SECTION__KEY=value` ->
    `config.Section.key`;
- wraps values as `DeferredConfigString`, then merges `cli_config` on top.

`Configurable._load_config` (`configurable.py:163-214`):

- selects config sections along MRO + parent chain (`Bar`, `Foo.Bar`, `Tim.Foo.Bar`)
    highest priority last (`_find_my_config`, lines 138-161);
- applies each trait with deepcopy; unknown config key emits warning with
    `difflib.get_close_matches` typo suggestions ("Did you mean ...?").

### 3.4 Help / config generation / show-config

- `Application.emit_alias_help` / `print_help` generates help from traits.
- `Application.generate_config_file` (`application.py:1037-1047`) ->
    `class_config_section` (`configurable.py:380-418`) emits commented default config
    with help, enum choices, default, and `c.Class.trait = default`. jupyter_core
    `write_default_config` (`application.py:134-164`) writes to file for
    `--generate-config` (Jupyter application flag).
- flags `--show-config` / `--show-config-json` (`application.py:380-395`) call
    `start_show_config` (`application.py:476-508`): prints loaded config files, then
    sorted class/trait values (or JSON). This is a model for a `pytask config` /
    `--show-config` command.
- `loaded_config_files` property tracks files loaded.

______________________________________________________________________

## 4. Click 8.5 (`Context.default_map`, `ParameterSource`)

Local `.venv/Lib/site-packages/click/core.py`; docs
`https://click.palletsprojects.com/en/stable/commands-and-groups/` (sections "Parameter
Source Priority" and "Detecting the Source of a Parameter").

### 4.1 Source priority and provenance

`ParameterSource` IntEnum (`core.py:169-202`):
`PROMPT < COMMANDLINE < ENVIRONMENT < DEFAULT_MAP < DEFAULT` (ordered most explicit to
least explicit; comparison operators work).

`Parameter.consume_value` (`core.py:2481-2527`):

1. parser/CLI value -> COMMANDLINE
1. envvar -> ENVIRONMENT
1. `ctx.lookup_default(self.name)` -> DEFAULT_MAP
1. param default -> DEFAULT

`ctx.get_parameter_source("name")` returns the source for resolved params. Caveat:
default_map is consulted after env vars, so env beats config file; and take precedence
over only the per-param default.

### 4.2 default_map behavior/caveats

- Keys must be `param.name` (underscores), not CLI flag strings; unknown keys are
    silently ignored.
- For commands, a parent group can supply nested maps keyed by subcommand name
    (`Context.__init__`, `core.py:387-394`: `parent.default_map.get(info_name)`). Pytask
    sets default_map directly on the command context, flat.
- Values are type-cast by Click on `process_value` (`Parameter.process_value`
    `core.py:2603-2630`, `type_cast_value` 2529+), so invalid types fail with Click
    `BadParameter`. Multi-value string default_map values are split via
    `type.split_envvar_value` only when `self.nargs != 1` (`core.py:2516-2519`).
- `default_map` does not apply before eager callbacks unless those callbacks have
    already set it; order of parameter processing matters (pytask controls this in
    `_iter_params_for_processing`).
- `--help` reads param defaults via `get_default` which checks default_map first
    (`core.py:2445-2476`), so file values alter displayed defaults.

______________________________________________________________________

## 5. tox 4 (source from `tox-dev/tox` main)

Sources:

- `https://raw.githubusercontent.com/tox-dev/tox/main/src/tox/config/source/api.py`
- `.../source/discover.py`
- `.../loader/api.py`
- `.../config/sets.py`
- directory listing: `https://api.github.com/repos/tox-dev/tox/contents/src/tox/config`

### 5.1 Sources + discovery

`Source` ABC (`source/api.py`) abstracts a config source (ini, setup.cfg,
pyproject.toml, tox.toml, legacy). It yields `Loader` chains per section, with base
sections inheritance via `get_base_sections`, and lazily builds loaders per config set.

`discover_source` (`source/discover.py`):

- candidate order
    `_SOURCE_TYPES = (ToxIni, SetupCfg, TomlPyProject, LegacyToml, TomlTox)`;
- explicit `-c` path: exact filename match to known source type, else suffix `.toml`
    recognized; otherwise error;
- walks cwd upward checking each `base / src_type.FILENAME`, skipping sources that raise
    `MissingRequiredConfigKeyError` (e.g. pyproject without tox table);
- no config -> default empty `ToxIni(cwd/tox.ini, content="")` warning.

### 5.2 Typed config definitions per set

`ConfigSet.add_config(keys, of_type, default, desc, post_process=None, factory=None)`
(`sets.py`):

- registers primary key + aliases (`keys` can be sequence; first is primary);
- `of_type` used for conversion/validation; `default` callable or value;
- `post_process` transforms relative paths etc.;
- duplicate primary key raises `ValueError` unless `_on_duplicate_conf` override (core
    allows repeated definitions first wins);
- frozen/final sets reject later additions (`mark_finalized`).

`ConfigSet.unused()` (`sets.py`): returns sorted keys found in config source loaders but
not registered — detects typos/obsolete config keys! Loader parent chains are accounted
so inherited sections aren't reported.

`CoreConfigSet.register_config` registers e.g. `env_list`/`envlist` aliases,
`tox_root`/`toxinidir`, `work_dir`/`toxworkdir`, with descriptions and path
post-processing. `EnvConfigSet.register_config` registers `set_env`/`setenv` with custom
factory.

### 5.3 Overrides: `-x/--override`, `TOX_OVERRIDE`

`loader/api.py`:

- `Override` parses `[namespace.]key[+]=value`; supports escaped dots `\.` in key
    segments; `key += value` append flag; namespace is dotted section path.
- `tox_add_option` adds `-x`, `--override`,
    `action="append", type=Override, default=[]`; help example:
    `-x testenv:pypy3.ignore_errors=True`.
- `Loader.load`:
    - loads raw value from source;
    - applies overrides in order, converting each override value using the declared
        `of_type`;
    - `+=` appends to list/dict/set (or specialized set_env/deps types) with
        `_append_override`, otherwise replaces;
    - handles override-only keys via `AppendOverridesError` so `key+=` works even when
        source has no base value;
    - errors wrapped as `failed to load <env>.<key>: ...` -> `HandledError` (user-facing,
        no traceback).
- `apply_overrides_to_raw` reapplies overrides for substitution references.

Takeaway: dotted namespaced override syntax + `+=` container semantics + reflection over
source keys (`unused()`) for typo detection.

______________________________________________________________________
