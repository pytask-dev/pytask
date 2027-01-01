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
- **pytask 0.9**: runtime support for legacy `[tool.pytask.ini_options]` tables is
    removed. Plugins control the lifetime of their flat aliases. `pytask config migrate`
    remains available so projects can migrate old files after upgrading.
- **pytask 0.10**: `pytask config migrate` is planned to be removed in pytask 0.10
    unless it is still needed for another reason.

Migrate before upgrading to pytask 0.10 and run `pytask config migrate --check` in CI.
Migrate legacy tables before upgrading to pytask 0.9.

`pytask config migrate` converts `[tool.pytask.ini_options]` into `[tool.pytask]` and
moves recognized flat plugin keys into `[tool.pytask.plugins.<namespace>]`. It preserves
comments, inline comments, blank lines, quote style, multiline arrays, and existing
section order. A standalone comment directly above a moved flat plugin key stays in
`[tool.pytask]` rather than moving with the key. Newly created plugin tables are
inserted inside the `[tool.pytask]` section, after existing plugin tables and before any
following sections or their comments. Unrecognized keys are left untouched and reported.

Before rewriting a file, migration validates that the result is valid TOML and that
nothing outside `[tool.pytask]` changed. It then writes atomically and keeps the
original file as `<name>.bak` (for example `pyproject.toml.bak`) so you can restore it
easily. Migration refuses to overwrite an existing backup. Use `--dry-run` to preview
the diff or `--check` in CI to verify a repository is migrated. If the file contains an
option marked as secret by an installed plugin, migration lists the affected keys and
hides the diff. The migration is idempotent.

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
`pytask_register_config_options` hook:

```python
from typing import Annotated

import click
from msgspec import Meta
from pytask import ConfigSchema, Option, hookimpl

TIMEOUT = Option[Annotated[int, Meta(ge=1, le=300)]](
    "plugins.example.timeout",
    default=30,
    help="Timeout in seconds.",
    aliases=("timeout",),
    commands=("build",),
    cli=click.Option(["--timeout"], type=int, metavar="SECONDS"),
)


@hookimpl
def pytask_register_config_options(schema: ConfigSchema) -> None:
    schema.register(TIMEOUT)
```

Register CLI flags through `cli=click.Option(...)` so pytask derives the configuration
binding from the Click declaration. The configuration `Option` owns the default and
single-argument converter, and supplies inherited help and command scope; the
`click.Option` owns CLI parsing and presentation. Specify the resolved type in
`Option[T]`. Pytask converts each input and validates the merged result against that
type using strict `msgspec` validation. For example, write `false` instead of `"false"`
in TOML for a boolean setting. Existing `pytask_extend_command_line_interface` options
are still ingested for backward compatibility during the transition.

Existing `pytask_extend_command_line_interface`, `pytask_parse_config` and
`pytask_post_parse` hooks continue to work for backward compatibility. They receive a
mutable `Config` compatibility view of effective legacy values; use
`session.config.settings` for a read-only snapshot of the original resolved settings and
`config.stash` for typed process-local derived runtime state. Plugins can adopt the
schema hook in a separate release; until then their flat config keys continue to be
accepted in 0.8 and removed from runtime resolution in 0.9.

Plugins that define flat aliases should keep the alias metadata available through the
migration window so `pytask config migrate` can still map old keys while the migration
command remains supported.

Configuration inspection uses registered options and validation hooks. It never runs
`pytask_parse_config` to discover undeclared keys. A legacy plugin can still read its
own undeclared key during a build. Register the key in `pytask_register_config_options`
to make it available to strict validation and inspection.

The `pytask config` commands discover installed plugins. They do not import a project's
local `hook_module` files. If only a local hook declares an option, inspection can
report it as unknown and migration cannot recognize its aliases or mark its value as
secret. Install the hook as a plugin before relying on those checks in CI.
