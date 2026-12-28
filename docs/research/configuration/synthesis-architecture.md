# pytask configuration redesign: synthesis - architecture and references

## 4. Proposed target architecture for pytask

### 4.1 Core pieces

1. **Typed option registry (schema) populated by plugins.** A core hook (e.g.
    `pytask_add_options` / `pytask_config_schema`) where plugins register descriptors:
    canonical dotted key, owner/namespace, type (incl. literals/choices), default,
    help, aliases/deprecations, merge policy (`replace` / `append` / `deep_merge`),
    sensitivity flag, optional CLI flag binding and env binding. Core owns allocation
    and rejects duplicate keys/namespaces/CLI flags at registration time with
    diagnostics.

    ```python
    # illustrative
    @hookimpl
    def pytask_config_schema(schema: ConfigSchema) -> None:
        schema.add(
            "plugins.acme.mode",
            type=Literal["fast", "slow"],
            default="fast",
            help="Acme execution mode",
            merge="replace",
            cli="--acme-mode",
            env="PYTASK_PLUGIN_ACME_MODE",
        )
    ```

    Namespacing is structural: `[tool.pytask.plugins.<name>]` (or a plugin-declared
    namespace) rather than flat top-level keys. Compatibility aliases map old flat keys
    (`acme_mode`) to the new path with a deprecation warning.

1. **Declarative source layers with one resolver and provenance.** Compute a single list
    of source layers and merge them into `ResolvedConfig` objects carrying
    `{value, key, layer, origin, detail}` and shadowed history. Suggested ladder
    (lowest -> highest):

    `defaults < project config file < explicit --config file? < profiles < local/user config < env < CLI overrides (-O) < dedicated CLI flags < programmatic explicit args < runtime API overrides`

    Exact placement of explicit `--config` vs project/local is a design choice; the key
    requirements are one documented ladder and that **explicit call-site values always
    win** (fixing bugs 1/2/10). Keep selection flags (`--config`, `--no-config`,
    `--profile`) out of config files to avoid bootstrap cycles.

1. **Merge semantics explicit per option type.**

    - Scalars replace; explicit `False`/`0` preserved via unset sentinel (never
        parser-defaults overwriting lower layer).
    - Mappings deep-merge by default, lists replace by default unless option declared
        additive (`ignore`) or override uses `+=`; document each in the schema and
        generated reference.
    - Use Click `ParameterSource` and/or an internal source record; do not rely on Click
        `default_map` for values that are not Click options (that is where cross-command
        leakage and skipped validation originate).

1. **One validation pass over the merged result, before collection/execution.** Convert
    strings for env/CLI overrides using the registered target type (no
    YAML/literal_eval guessing); validate cross-field constraints
    (`experimental.execution-engine` requirements, `stop_after_first_failure` vs
    `max_failures`, etc.). Aggregate errors with dotted key, offending value, source
    file/flag, expected type, and optional docs link. Give configuration failures a
    dedicated exit path that never crashes in cleanup.

1. **Runtime overrides: schema-aware dotted `-O/--override KEY=VALUE`.** Repeatable,
    last wins; split on first `=`; parse value with the leaf's declared type (or TOML
    literal for structured leaves); unknown paths are immediate errors with
    nearest-match suggestions; support `+=` for additive leaves if needed. Reserve `-O`
    because `-o` is used by `dag --output-path`. Dedicated flags bind to the same
    resolver and beat `-O` for the same leaf. Also offer env vars derived from schema
    metadata (`PYTASK_...`, nested delimiter) and named profiles
    (`[tool.pytask.profiles.<name>]`, selected via `--profile`, shallow-merge
    explicitly documented) only after the schema exists.

1. **Introspection & diagnostics.**

    - `pytask config show [KEY ...] [--origin] [--format toml|json]` printing effective
        values, source layer, file path/key or env var or CLI flag, unknown/unused keys,
        and deprecated aliases; redact sensitive keys.
    - `pytask config describe [--plugin NAME]` listing all registered options with
        type/default/help/cli/env/override spellings; `pytask config validate` for CI.
    - Optional `--write-config`/run snapshot of resolved config + override list in run
        metadata.
    - Warn by default on unknown keys, shadowed config files, and deprecated keys with
        replacement + removal version; provide `strict_config`/`--strict-config` to turn
        warnings into errors. Unknown keys in CLI overrides and wrong types always error.

1. **Configuration file format and migration.**

    - Make `[tool.pytask]` the native typed TOML table; keep `[tool.pytask.ini_options]`
        as a deprecated compatibility bridge (alias mapping + warnings), error if both
        present. Consider standalone `pytask.toml` (like
        `ruff.toml`/`uv.toml`/`pytest.toml`) and `--no-config`/`--isolated`.
    - Resolve relative paths by source: config-file values relative to that file
        (including string `paths`), CLI/env/ `-O` relative to cwd; state this in docs and
        test it.
    - Fix error handling/masking bugs as part of the migration; separate user config from
        runtime/internal state (e.g. `ResolvedConfig` + `SessionState`, or at minimum
        stop injecting internal keys into the same namespace).

1. **Testing as a public interface.** Build a precedence-matrix suite across all source
    pairs (default/file/profile/env/`-O`/dedicated flag/programmatic), all merge kinds
    (scalar/bool false/list/dict), every command (shared validation),
    unknown/shadowed/deprecated keys, path resolution, plugin namespace
    collisions/missing plugin blocks, and snapshot tests for
    `config show --format json` + generated reference/schema.

### 4.2 Suggested phasing

1. **Stabilize with bug fixes + tests now** (independent of redesign): config file vs
    explicit CLI/API precedence (bugs 1, 2, 10), error masking in non-build commands
    (3), sentinel leaks/`build_dag({})` (8), `pdb_cls` (9), explicit `--config` error
    handling + no-paths default (5, 6), string paths relative to config (7), docs
    typos.
1. **Introduce typed schema/registry + single resolver with provenance** for core
    options first, keep CLI behavior but route all commands through schema validation;
    add unknown-key warnings and `strict_config`.
1. **Add `-O/--override`, env vars, `pytask config show/describe/validate`,
    shadowing/deprecation warnings**, and namespaced plugin schema hook with a
    migration alias layer.
1. **Migrate config format/UX**: `[tool.pytask]` native table (deprecate `ini_options`),
    optional `pytask.toml`, `--no-config`, profiles/snapshots; update docs (ideally
    generated) and tests.

### 4.3 Experiments already available

- `findings-precedence.md / findings-plugins-and-prototypes.md` — detailed findings,
    repro commands, severity table.
- `scripts/config_experiments/prototype_overrides.py` — dotted `-O` parser, type-aware
    TOML-literal values, deep merge, precedence ladder
    (`defaults < file < profile < env < -O < CLI flags`), profile lookup, `PYTASK_*` env
    mapping, Click integration notes.
- `scripts/config_experiments/prototype_show_config.py` — provenance table/JSON
    (`file:...`, `-O`, `cli:...`, `default`, unknown-key marking).
- `scripts/config_experiments/prototype_plugin_config.py` — typed namespaced
    `ConfigRegistry` (`acme.mode`), duplicate key/CLI rejection with owner info,
    nested/flat TOML lookup, type/choice errors, Click metadata generation.
- `scripts/config_experiments/02_precedence.py`, `03_types_validation.py`,
    `03b_build_types.py`, `04_plugin_namespacing.py`, `05_pytest_compat.py` +
    `*_output.txt` — repeatable repro suites.

______________________________________________________________________

## 5. Key references

- clig.dev Command Line Interface Guidelines — https://clig.dev/
- Google SRE Workbook ch. 14 Configuration Design —
    https://sre.google/workbook/configuration-design/
- Configuration Complexity Clock —
    http://mikehadlow.blogspot.com/2012/05/configuration-complexity-clock.html
- Twelve-Factor App config + critiques — https://12factor.net/config ,
    https://allenap.me/posts/12-factor-app-config-in-the-environment-is-bad-advice
- pytest configuration / plugin API —
    https://docs.pytest.org/en/stable/reference/customize.html ,
    https://docs.pytest.org/en/stable/reference/reference.html ; issues #1556, #13330,
    #13743, #14442
- tox configuration/overrides/config command —
    https://tox.wiki/en/latest/reference/config.html ,
    https://tox.wiki/en/latest/how-to/usage.html ; issue #3609
- Ruff configuration — https://docs.astral.sh/ruff/configuration/
- uv configuration files — https://docs.astral.sh/uv/concepts/configuration-files/
- Cargo configuration — https://doc.rust-lang.org/cargo/reference/config.html
- DVC configuration — https://dvc.org/doc/user-guide/project-structure/configuration
- Invoke configuration — https://docs.pyinvoke.org/en/stable/concepts/configuration.html
- Snakemake config/profile/schema —
    https://snakemake.readthedocs.io/en/stable/snakefiles/configuration.html
- Datasette plugin config — https://docs.datasette.io/en/latest/plugins.html
- Traitlets config — https://traitlets.readthedocs.io/en/stable/config.html
- Sphinx configuration / `-D` —
    https://www.sphinx-doc.org/en/master/usage/configuration.html
- Pydantic Settings —
    https://pydantic.dev/docs/validation/latest/concepts/pydantic_settings/
- Dynaconf merging/inspection — https://dynaconf.com/merging/ ,
    https://dynaconf.com/cli/
- Hydra override grammar — https://hydra.cc/docs/advanced/override_grammar/basic/
- Nx configuration/provenance — https://nx.dev/docs/concepts/types-of-configuration
- Git config origin/scope — https://git-scm.com/docs/git-config
- PEP 518 / pyproject `[tool]` spec — https://peps.python.org/pep-0518/ ,
    https://packaging.python.org/en/latest/specifications/pyproject-toml/
- TOML v1.0.0 keys/dotted-key rules — https://toml.io/en/v1.0.0#keys
- Typed Settings rationale — https://typed-settings.readthedocs.io/en/latest/why.html
