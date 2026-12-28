# Config ecosystem research (05) - external architectures (continued)

## 6. pydantic-settings (docs)

Source: `https://docs.pydantic.dev/latest/concepts/pydantic_settings/`

- Typed `BaseSettings` model fields; sources are ordered in
    `settings_customise_sources(settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings)`.
- Priority (highest first): CLI args if `cli_parse_args` enabled > init kwargs > env
    vars > dotenv > secrets > field defaults.
- Built-in file sources: `JsonConfigSettingsSource`, `TomlConfigSettingsSource`
    (multiple files, shallow merge by default; `deep_merge=True` opt-in),
    `PyprojectTomlConfigSettingsSource` with
    `pyproject_toml_table_header=('tool','pydantic-settings')` and optional
    `pyproject_toml_depth` parent search, YAML source.
- `env_prefix='APP_'`; `env_nested_delimiter='__'` explodes `SUB_MODEL__V2=nested-2`
    into nested model; `env_nested_max_split` limits split depth when delimiter `_` is
    substring of field names; nested env vars override top-level JSON string value;
    complex env values parsed as JSON.
- Unknown env vars are silently ignored, even with `extra='forbid'` and misspelled field
    names leave defaults; only matching nested prefixes reach model validation
    (`extra_forbidden` can trigger for nested unknown keys).
- `PYDANTIC_SETTINGS_DEBUG=1` logs source maps in priority order and file resolution
    traces (debug/provenance aid).
- `settings_cached()` caches per class/process; `settings_clear_cache()`.

______________________________________________________________________

## 7. Dynaconf (docs `https://www.dynaconf.com/configuration/`)

- Layers: settings files (`settings_file`/`settings_files`), `includes`, dotenv,
    environment variables; `loaders` list controls order (env_loader appended last by
    default "ensures environment variables has the priority following Unix philosophy").
- Environments: `environments=True` activates `[default]`, `[development]`,
    `[production]` style sections; `env`/`ENV_FOR_DYNACONF` selects active env (can be
    comma-separated list in 3.2.7+); `default_env` fallback; env `env_switcher`.
- `merge_enabled=True` switches from override to global merge of nested dicts; granular
    merge strategies (`dynaconf_merge` etc. documented on merging page).
- `nested_separators="__"` for env-ish nested access; `dotted_lookup=True` (`.`
    separator); `envvar_prefix` (can comma-separate multiple prefixes); env vars cast
    using TOML parser; `auto_cast` supports `@int`, `@json`, `@format` tokens.
- Validators and `validate_on_update`; `fresh_vars` force reload.

______________________________________________________________________

## 8. Ruff (docs `https://docs.astral.sh/ruff/configuration/` + GitHub source excerpts)

- Config files: `pyproject.toml` `[tool.ruff]`, `ruff.toml`, `.ruff.toml`. Hierarchical
    discovery: closest config per file; no merging across files; explicit `extend`
    field; user-level `${config_dir}/ruff/ruff.toml` fallback.
- Dedicated CLI flags override config in every resolved file; inline `--config` accepts
    either path to config file (at most one) or arbitrary TOML `<KEY> = <VALUE>`
    snippet(s), parsed with `toml::Table::from_str` then deserialized as the same
    `Options` schema as config files (`ruff` source excerpt in search results:
    `crates/ruff/src/args.rs`, `ConfigArgumentParser`,
    `SingleConfigArgument::{FilePath, SettingsOverride}`).
- Inline `--config` uses same schema paths as TOML (`lint.dummy-variable-rgx`,
    `format.quote-style`), supports
    `--config "lint.per-file-ignores = {'some_file.py' = ['F841']}"`. Dedicated flags
    beat `--config` inline, which beats all config files.
- Multiple `--config` overrides combine; duplicate file paths error; `extend` forbidden
    in inline override because it changes discovery.
- `ruff --show-settings` displays resolved settings for a file; `ruff config`
    lists/describes available config options; rich help on invalid inline TOML or when
    overriding a table without subkey (suggests `key.subkey`).
- Error reasons distinguish invalid TOML vs valid TOML but invalid schema.

______________________________________________________________________

## 9. Snakemake config (docs `https://snakemake.readthedocs.io/en/stable/snakefiles/configuration.html`)

- `configfile: "path/to/config.yaml"` JSON/YAML; `--configfile` overrides values from
    workflow statement; `--config key=value` command-line overrides; merged dict,
    command line wins.
- Optional JSON Schema validation with
    `snakemake.utils.validate(config, "config.schema.yaml")`; schema can populate
    defaults (`default` keyword per JSON Schema); validates data frames too; schema in
    JSON or YAML.
- Profiles on CLI for cluster config (replaced old cluster config section).
- Takeaway: schema-as-artifact can be used for validation + defaults + editor
    completions (SchemaStore mentions), although workflow config itself remains dynamic
    Python dict.

______________________________________________________________________

## 10. Cargo and Git — precedence/provenance patterns

### Cargo (`https://doc.rust-lang.org/cargo/reference/config.html`)

- Hierarchical merge of `.cargo/config.toml` from cwd up to root +
    `$CARGO_HOME/config.toml`; deeper directory higher precedence; arrays joined with
    higher-precedence items later; includes (`include`) loaded first then current file
    on top.
- Env vars `CARGO_FOO_BAR` map dotted keys (dots/dashes -> underscores, uppercase), env
    beats files; not all keys support env.
- `--config KEY=VALUE` in TOML syntax or path to file, repeatable, merged left-to-right
    using same merge logic; precedence: `--config` > env vars > config files.
- Config-relative paths: paths from config file resolved relative to config location
    (with special two-level handling for `--config`), env/CLI relative to cwd. Useful
    caution for relative path semantics per source.
- Keys documented with Type/Default/Environment per key (schema-like docs).

### Git (`https://git-scm.com/docs/git-config`; verified locally with `git config --show-origin --show-scope --list`)

- Scopes: system, global, local, worktree, command (`-c key=value`); precedence from
    most local/command to system.
- `git config --show-origin` prints origin file path (or `command line:`);
    `--show-scope` prints scope (`system`, `global`, `local`, `worktree`, `command`);
    `--type=<type>` normalizes values; `--get`, `--get-all`, `--unset`, `--list`.
- Pattern for pytask: resolved-config command should expose both value and
    origin/source, not just a flat dict.

______________________________________________________________________
