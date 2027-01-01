# Extending pytask

pytask can be extended since it is built upon
[pluggy](https://pluggy.readthedocs.io/en/latest/), a
[plugin](../reference_guides/glossary.md#plugin) system for Python.

How does it work? Throughout the execution, pytask arrives at
[entry-points](../reference_guides/glossary.md#entry-point), called hook functions. When
pytask calls a hook function it loops through
[hook implementations](../reference_guides/glossary.md#hook-implementation) and each
hook implementation can alter the result of the entrypoint.

The full list of hook functions is specified in
[hookspecs](../reference_guides/hookspecs.md).

More general information about pluggy can be found in its
[documentation](https://pluggy.readthedocs.io/en/latest/).

There are two ways to add new
[hook implementations](../reference_guides/glossary.md#hook-implementation).

1. Using the
    [`pytask build --hook-module`](../reference_guides/commands.md#pytask-build--hook-module)
    commandline option or the `hook_module` configuration value.
1. Packaging your [plugin](../reference_guides/glossary.md#plugin) as a Python package
    to publish and share it.

<a id="hook-module"></a>

## Using `--hook-module` and `hook_module`

The easiest and quickest way to extend pytask is to create a module, for example,
`hooks.py` and register it temporarily via the commandline option or permanently via the
configuration.

```console
pytask --hook-module hooks.py
```

or

```toml title="pyproject.toml"
[tool.pytask]
hook_module = ["hooks.py"]
```

The value can be a path. If the path is relative it is assumed to be relative to the
configuration file or relative to the current working directory as a fallback.

The value can also be a module name. For example, if `hooks.py` lies your projects
package called `myproject` which is importable, then, you can also use

```toml title="pyproject.toml"
[tool.pytask]
hook_module = ["myproject.hooks"]
```

In `hooks.py` we can add another commandline option to
[`pytask build`](../reference_guides/commands.md#pytask-build) by providing an
additional [hook implementation](../reference_guides/glossary.md#hook-implementation)
for the [hook specification](../reference_guides/glossary.md#hook-specification)
`_pytask.hookspecs.pytask_extend_command_line_interface`.

```py title="hooks.py"
import click
from _pytask.pluginmanager import hookimpl


@hookimpl
def pytask_extend_command_line_interface(cli):
    """Add parameters to the command line interface."""
    cli.commands["build"].params.append(click.Option(["--hello"]))
```

## Adding configuration options

Plugins should register typed configuration options through the
`pytask_register_config_options` hook. Options are namespaced under
`[tool.pytask.plugins.<namespace>]` and automatically participate in validation,
`-O/--override`, `pytask config show/describe` and `pytask config migrate`.

```py title="my_plugin.py"
from typing import Annotated

import click
from msgspec import Meta
from pytask import ConfigSchema, Option, hookimpl

TIMEOUT = Option[Annotated[int, Meta(ge=1, le=300)]](
    "plugins.my_plugin.timeout",
    default=30,
    help="Timeout in seconds.",
    deprecated_aliases=("timeout",),
    commands=("build",),
    cli=click.Option(["--timeout"], type=int, metavar="SECONDS"),
)


@hookimpl
def pytask_register_config_options(schema: ConfigSchema) -> None:
    schema.register(TIMEOUT)
```

The declaration carries the type through registration, reads, and writes
(`config[TIMEOUT]` returns a typed value). `TIMEOUT.key` is the canonical string
`plugins.my_plugin.timeout`. The schema infers the plugin owner from this key. Existing
projects can still use `timeout` during the 0.8 migration period. New projects should
use the canonical name. Use `deprecated_aliases` for legacy names that should emit a
deprecation warning; use `aliases` for permanent alternative names.

Declare the resolved type explicitly with `Option[T]`. pytask validates defaults and
input values against `T` using strict `msgspec` validation. Use types that `msgspec`
supports, such as `bool`, `list[str]` and `str | None`. Use `Annotated` with
`msgspec.Meta` for constraints. In the example above, Click parses the argument as an
integer and pytask enforces the range for every source.

Mapping options that should accept nested overrides immediately should use `default={}`
instead of `default=None`, because nested overrides modify an existing mapping and do
not replace `None`.

Supply `converter=` only when inputs need a transformation. pytask validates its result.
A converter can take the value alone or the value and a `ConversionContext`. pytask
passes the context when both positional arguments are required. Optional arguments and
`*args` do not request a context. A default of `None` skips the converter but still
requires a nullable type. An explicit `None` from Python goes through the converter. A
converter must also accept the declared non-null default.

The context provides the canonical key, origin, project root (`ctx.root`) and source
directory (`ctx.base_dir`). `ctx.root` is the project root. `ctx.base_dir` is the
configuration file's directory for file values and the project root for other sources.
Use `ctx.deprecate` to report an obsolete input. pytask includes the source and treats
the deprecation as an error in strict configuration mode.

```python
from pytask import ConversionContext
from pytask import Option


def parse_mode(value: str, ctx: ConversionContext) -> str:
    if value == "legacy":
        ctx.deprecate("Use 'standard' instead.")
        return "standard"
    return value


MODE = Option[str]("plugins.demo.mode", default="standard", converter=parse_mode)
```

Plugins resolve paths with their own converters. Choose `ctx.base_dir` to resolve
configuration-file values relative to the configuration file and other values relative
to the project root, or choose `ctx.root` to always anchor relative paths at the project
root.

```python title="my_plugin.py"
from pathlib import Path

from pytask import ConversionContext
from pytask import Option


def resolve_output_path(
    value: str | Path | None, ctx: ConversionContext
) -> Path | None:
    if value is None:
        return None
    path = Path(value)
    return (path if path.is_absolute() else ctx.base_dir / path).resolve()


OUTPUT = Option[Path | None](
    "plugins.demo.output", default=None, converter=resolve_output_path
)
```

pytask reports independent option errors together with their sources before execution.
Configuration-file values are parsed by pytask rather than Click defaults, so they are
validated once and attributed to the configuration source. Values are converted and
merged (for example with explicit `+=` overrides or nested mapping overrides) before the
final validation runs, so constraints also cover the merged result. A malformed TOML
document or a Click parsing error for an explicit CLI argument can stop processing
before validation begins. Within one option, validation stops at the first error.
Resolution failures raise `ConfigurationError` with structured `ValidationIssue` objects
in `issues`, each carrying an option key (when known), its `Origin`, and the diagnostic
message.

`cli=` is optional. Without it, the option is config-only. With `cli=`, provide a normal
`click.Option`; pytask copies it onto the commands selected by `Option.commands`. Click
owns CLI parsing, flags, repeatability, callbacks, environment variables, prompting, and
other CLI presentation, while `Option` owns configuration defaults, conversion,
validation, aliases, and secrets. A `click.Option` help string overrides the shared
`Option.help`; otherwise the configuration help is used. Configuration defaults are
never passed through Click conversion and are displayed in help from the configuration
declaration. Secret options always hide their defaults. `expose_value=False` and
`required=True` are rejected because configuration values must be able to supply the
option; use `pytask_extend_command_line_interface` for CLI-only actions. Each command
receives its own copy of the `click.Option`, while custom callbacks and `ParamType`
instances are shared.

For example, a repeatable flag uses the normal Click metadata while configuration files
still store the resulting integer or list:

```python
schema.register(
    Option[Annotated[int, Meta(ge=0, le=2)]](
        "verbose",
        default=0,
        commands=("build",),
        cli=click.Option(["-v", "--verbose"], count=True),
    )
)
```

For backward compatibility, Click options added through
`pytask_extend_command_line_interface` are still turned into configuration options
automatically. New plugins should use `pytask_register_config_options` with `cli=`
metadata so there is one source of truth. The explicit Click hook remains necessary for
CLI-only plumbing such as control flags (`--config`, `--no-config`, `--strict-config`,
`-O`, `--help`) and positional arguments.

Plugins can read their options through the schema-aware config accessors. Aliases are
resolved automatically and values expose provenance:

```py
from pytask import Config, StashKey, hookimpl

MY_PLUGIN_STATE = StashKey[dict[str, int]]()


@hookimpl
def pytask_parse_config(config: Config) -> None:
    timeout: int = config[TIMEOUT]
    origin = config.get_origin(TIMEOUT)

    # Store derived runtime state separately from the raw user input.
    config.stash[MY_PLUGIN_STATE] = {"effective_timeout": timeout * 2}


@hookimpl
def pytask_post_parse(config: Config) -> None:
    state = config.stash[MY_PLUGIN_STATE]
    ...
```

`config.stash` is process-local and is not serialized to workers. Store only
coordinator-side derived state there, and create stash keys once at module level.

Use `pytask_validate_config(config: Config)` for pure cross-option validation that
should run both in `pytask config validate` and before execution. Validators must not
initialize backends, register plugins, or mutate configuration.

Keep configuration responsibilities separate so `pytask config validate` sees the same
decisions as a build:

| Operation                                    | Location                                     |
| -------------------------------------------- | -------------------------------------------- |
| Transform or normalize an individual value   | `Option.converter`                           |
| Validate an individual value                 | `Option[T]` and `msgspec` constraints        |
| Validate relationships between options       | `pytask_validate_config`                     |
| Construct runtime state and register plugins | `pytask_parse_config` or `pytask_post_parse` |

`pytask_parse_config` and `pytask_post_parse` are runtime hooks and do not run during
`pytask config validate`. Do not defer parsing or validation of an individual option to
those hooks.

Legacy flat-key access (`config["timeout"]`, `config.get(...)`) and mutations remain
supported for backward compatibility. `config` exposes effective legacy state.
`config.stash` holds typed process-local derived plugin state. See the
[configuration migration guide](migrating_configuration.md#plugin-authors).

Experimental execution plugins can register a backend during `pytask_post_parse` through
`config.stash[EXECUTOR_REGISTRY].register("name", factory)`. Import `EXECUTOR_REGISTRY`
from `pytask`. The registry owns effective executor definitions.

## Packaging a plugin

### Preparation

Before you start implementing your plugin, the following notes may help you.

- [cookiecutter-pytask-plugin](https://github.com/pytask-dev/cookiecutter-pytask-plugin)
    is a template if you want to create a plugin.
- Check whether there exist plugins which offer similar functionality. For example, many
    plugins provide convenient interfaces to run another program with inputs via the
    command line. Naturally, there is a lot of overlap in the structure of the program
    and even the test battery. Finding the right plugin as a template may save you a lot
    of time.
- Make a list of hooks you want to implement. Think about how this plugin relates to
    functionality defined in pytask and other plugins. Maybe skim the documentation on
    [pluggy](../explanations/pluggy.md) to see whether there is advanced pattern which
    makes your implementation easier.
- File an issue on [Github](https://github.com/pytask-dev/pytask) and make a proposal
    for your plugin to get feedback from other developers. Your proposal should be
    concise and explain what problem you want to solve and how.

### Writing your plugin

This section explains some steps which are required for all plugins.

#### Set up the setuptools entry-point

pytask discovers plugins via `setuptools`
[entry-points](../reference_guides/glossary.md#entry-point). Following the approach
advocated for by [setuptools_scm](https://github.com/pypa/setuptools_scm), the
entry-point is specified in `pyproject.toml`.

```toml title="pyproject.toml"
[project]
name = "pytask-plugin"

[tool.setuptools.package-dir]
"" = "src"

[tool.setuptools.packages.find]
where = ["src"]
namespaces = false

[project.entry-points.pytask]
pytask_plugin = "pytask_plugin.plugin"
```

For `setuptools_scm` you also need the following additions in `pyproject.toml`.

```toml title="pyproject.toml"
[build-system]
requires = ["setuptools>=45", "wheel", "setuptools_scm[toml]>=6.0"]

[tool.setuptools_scm]
write_to = "src/pytask_plugin/_version.py"
```

For a complete example with `setuptools_scm` and `pyproject.toml` see the
[pytask-parallel repo](https://github.com/pytask-dev/pytask-parallel/blob/main/pyproject.toml).

The entry-point for pytask is called `"pytask"` and points to a module called
`pytask_plugin.plugin`.

#### `plugin.py`

`plugin.py` is the [entry-point](../reference_guides/glossary.md#entry-point) for pytask
to your package. You can put all of your hook implementations in this module, but it is
recommended to imitate the structure of pytask and its modules. For example, all hook
implementations which change the configuration should be implemented in
`pytask_plugin.config`.

If you follow the recommendations, the only content in `plugin.py` is a single hook
implementation which registers other hook implementations of your plugin. The following
example registers all hooks implemented in `config.py`.

```py title="plugin.py"
from pytask import hookimpl
from pytask_plugin import config


@hookimpl
def pytask_add_hooks(pm):
    pm.register(config)
```
