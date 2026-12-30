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
[tool.pytask.ini_options]
hook_module = ["hooks.py"]
```

The value can be a path. If the path is relative it is assumed to be relative to the
configuration file or relative to the current working directory as a fallback.

The value can also be a module name. For example, if `hooks.py` lies your projects
package called `myproject` which is importable, then, you can also use

```toml title="pyproject.toml"
[tool.pytask.ini_options]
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

## Worker-local lifecycle hooks

Experimental executors run tasks through a serializable
[`TaskWorker`](../reference_guides/api/core_classes_and_exceptions.md) without the
coordinator's session or plugin manager. Worker plugins can add synchronous hooks that
run inside the worker process or thread:

- `pytask_worker_setup(session)` runs once before any task.
- `pytask_worker_task_setup(session, task)` runs before a task loads its inputs.
- `pytask_worker_task_teardown(session, task, result)` runs after a task loads, invokes
    and saves, including after failures.
- `pytask_worker_teardown(session)` runs once when the session closes.

Each hook receives a
[`WorkerSession`](../reference_guides/api/core_classes_and_exceptions.md) with
worker-local `state` and managed `resources`. Register cleanup callbacks with
`session.resources.callback(...)`, `session.resources.push(...)`, or context managers
with `session.resources.enter_context(...)`; cleanups run once in LIFO order, attempt
every callback even when one fails, and raise or aggregate errors. `enter_context` calls
`__exit__(None, None, None)` and ignores suppression return values; `push` registers an
`ExitStack`-style callback that receives `(None, None, None)`. Use resources for cleanup
rather than relying on teardown hook ordering. Do not store worker-scoped values in
module globals or plugin object attributes: worker discovery and hook implementations
are cached process-wide, so plugin modules/objects may be shared by sessions in the same
process. Use `session.state` and `session.resources` for session isolation.

Worker plugins are discovered from installed `pytask` entry points and from configured
`hook_module` / `--hook-module` values. Hook modules are resolved to module names by the
coordinator and imported inside the worker before `pytask_worker_setup`; they must be
importable in the worker process (for remote workers, installed in or on the remote
Python path). Config-time registrations that are not installed entry points or
`hook_module` values are not serialized to workers. Worker hooks use normal pluggy hook
dispatch, so standard `wrapper=True` and `hookwrapper=True` behavior applies; if a
worker or task teardown hook raises, pluggy stops dispatching later implementations,
while all registered `session.resources` cleanups still run.

```py title="hooks.py"
from pytask import hookimpl


@hookimpl
def pytask_worker_setup(session):
    session.state["client"] = create_client()
    session.resources.callback(session.state["client"].close)


@hookimpl
def pytask_worker_task_teardown(session, task, result):
    if result.exc_info is not None:
        session.state["client"].discard(task.name)
```

Existing executor integrations that only call `worker.run(task)` or
`worker.run_async(task)` keep their behavior: both run a fresh short-lived session for
each call. A persistent backend can instead keep one session open with
`with worker.session() as session:` (or `start()` and `close()`) and run multiple sync
and async tasks on it. Calls on one session are serialized: an async caller waits for an
active sync task without blocking its event loop, cancelling a waiter never leaks the
session lock, and `close()` prevents new work and waits for an active task before
running teardown once. Independent concurrent workers should still use independent
sessions. Setup failure from any exception is cached and prevents tasks from running. A
worker teardown failure makes a persistent `close()` raise or aggregate errors. A
short-lived run records teardown failure on the task result with `exc_info`, marks the
task failed, and clears `carry_over_products`; shared-memory nodes or files written
before teardown may already be committed, but the coordinator does not apply carried
products for a failed result. Existing task or setup failures are preserved and
annotated with teardown errors as notes. Hooks are synchronous and cannot be async. Task
hooks, and session hooks in a short-lived run, run with the same stdout, stderr,
warnings and logging capture as the task. Pass `plugin_manager=...` to
`worker.session()` (or to `worker.run()`/`worker.run_async()`) to inject a worker-local
plugin manager in tests; the injected manager must use the `pytask` pluggy project and
missing worker hook specifications are added when possible.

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
