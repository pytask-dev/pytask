# Migrate configuration

pytask 0.8 introduces a typed configuration schema, the canonical `[tool.pytask]` table,
plugin configuration namespaces, `-O/--override` runtime overrides and configuration
introspection.

Existing `[tool.pytask.ini_options]` configuration files and flat plugin aliases keep
working in pytask 0.8 and emit a deprecation warning. To migrate them:

```console
$ pytask config migrate --dry-run
$ pytask config migrate
```

## Timeline

- **pytask 0.8**: legacy `[tool.pytask.ini_options]` tables and flat plugin aliases are
    supported with deprecation warnings.
- **pytask 0.9**: runtime support for legacy `[tool.pytask.ini_options]` tables and flat
    plugin aliases is removed.
- **pytask 0.10**: `pytask config migrate` remains available through this release (or
    longer if still needed), so projects can migrate old files even after upgrading to
    pytask 0.9+.

Run `pytask config migrate --check` in CI before upgrading to pytask 0.9.

`pytask config migrate` preserves comments and formatting where possible, converts
`[tool.pytask.ini_options]` into `[tool.pytask]`, and moves recognized flat plugin keys
into `[tool.pytask.plugins.<namespace>]`. Unrecognized keys are left untouched and
reported. The migration is idempotent; use `--check` in CI to verify a repository is
migrated.

## Precedence

Configuration is resolved in this order from lowest to highest:

1. built-in defaults
1. project configuration file
1. `-O/--override KEY=VALUE`
1. explicit dedicated command-line flags
1. explicit programmatic arguments

Overrides accept dotted paths and TOML values:

```console
$ pytask build -O force=true
$ pytask build -O experimental.execution-engine=true
$ pytask build -O plugins.parallel.n_workers=4
$ pytask build -O ignore+='["build/*"]'
```

Use `pytask config show --origin` to inspect effective values and their origins,
`pytask config describe` to list all registered options, and `pytask config validate` to
validate configuration in CI.

## Plugin authors

New plugins should register typed configuration options through the
`pytask_config_schema` hook:

```python
from pytask import hookimpl


@hookimpl
def pytask_config_schema(schema):
    schema.add_option(
        "plugins.example.timeout",
        type=int,
        default=30,
        help="Timeout in seconds.",
        plugin="example",
        aliases=("timeout",),
        commands=("build",),
    )
```

Existing `pytask_extend_command_line_interface`, `pytask_parse_config` and
`pytask_post_parse` hooks continue to work for backward compatibility. Plugins can adopt
the schema hook in a separate release; until then their flat config keys continue to be
accepted in 0.8 and removed from runtime resolution in 0.9.

Plugins that define flat aliases should keep the alias metadata available through the
migration window so `pytask config migrate` can still map old keys while the migration
command remains supported.
