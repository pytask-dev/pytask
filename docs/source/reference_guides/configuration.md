# The configuration

This document lists all options to configure pytask with a `pyproject.toml` file.

## The basics

To learn about the basics visit the [tutorial](../tutorials/configuration.md).

Examples for the TOML specification be found [here](https://toml.io/en/) or in
[PEP 518](https://peps.python.org/pep-0518/).

The configuration values are set under the `[tool.pytask.ini_options]` section to mimic
the old ini configurations and to allow pytask leveraging the full potential of the TOML
format in the future.

```toml
[tool.pytask.ini_options]
editor_url_scheme = "vscode"
```

## The options

### `check_casing_of_paths`

Since pytask encourages platform-independent reproducibility, it will raise a warning if
you used a path with incorrect casing on a case-insensitive file system. For example,
the path `TeXt.TxT` will match the actual file `text.txt` on case-insensitive file
systems (usually Windows and macOS), but not on case-sensitive systems (usually Linux).

If you have very strong reasons for relying on this inaccuracy, although, it is strongly
discouraged, you can deactivate the warning in the configuration file with

```toml
check_casing_of_paths = false
```

!!! note

    An error is only raised on Windows when a case-insensitive path is used. Contributions
    are welcome to also support macOS.

### `database_url`

SQLite is the legacy state format. pytask uses `pytask.lock` as the primary state
backend for change detection. When no lockfile exists, pytask reads the configured
database and writes `pytask.lock`. For downgrade compatibility,
[`pytask build`](commands.md#pytask-build) also keeps the legacy database state updated.

The `database_url` option remains for backward compatibility and controls the legacy
database location and dialect
([supported by sqlalchemy](https://docs.sqlalchemy.org/en/latest/core/engines.html#backend-specific-urls)).

```toml
database_url = "sqlite:///.pytask/pytask.sqlite3"
```

Relative paths for SQLite databases are interpreted as either relative to the
configuration file or the root directory.

### `editor_url_scheme`

Depending on your terminal, pytask is able to turn task ids into clickable links to the
modules in which tasks are defined. By default, following the link will open the module
with your default application. It is done with

```toml
editor_url_scheme = "file"
```

If you use `vscode` or `pycharm` instead, the file will be opened in the specified
editor and the cursor will also jump to the corresponding line.

```toml
editor_url_scheme = "vscode"

# or

editor_url_scheme = "pycharm"
```

For complete flexibility, you can also enter a custom url which can use the variables
`path` and `line_number` to open the file.

```toml
editor_url_scheme = "editor://{path}:{line_number}"
```

Maybe you want to contribute this URL scheme to make it available to more people.

To disable links, use

```toml
editor_url_scheme = "no_link"
```

### `hook_module`

Register additional modules containing
[hook implementations](../reference_guides/glossary.md#hook-implementation).

```toml
hook_modules = ["myproject.hooks", "hooks.py"]
```

You can use module names and paths as values. Relative paths are assumed to be relative
to the configuration file or the current working directory.

[This how-to guide](../how_to_guides/extending_pytask.md#hook-module) has more
information.

### `ignore`

pytask can ignore files and directories and exclude some tasks or reduce the duration of
the collection.

To ignore some file/folder via the command line, use the
[`--ignore`](commands.md#pytask-build--ignore) flag multiple times.

```console
$ pytask --ignore some_file.py --ignore some_directory/*
```

Or, use the configuration file:

```toml
# For single entries only.
ignore = "some_file.py"

# Or single and multiple entries.
ignore = ["some_directory/*", "some_file.py"]
```

### `filterwarnings`

You can configure how pytask handles warnings during a build with the `filterwarnings`
option. The value can be a string or a list of strings using the same colon-separated
warning filter syntax as Python's
[`warnings`](https://docs.python.org/3/library/warnings.html#the-warnings-filter)
module.

```toml
filterwarnings = [
    "error",
    "ignore::UserWarning",
]
```

The [capture warnings](../how_to_guides/capture_warnings.md) guide explains the
available fields and shows more examples.

### `markers`

pytask uses markers to attach additional information to task functions. To see which
markers are available, use the [`pytask markers`](commands.md#pytask-markers) command.

```console
$ pytask markers
```

If you use a marker which has not been configured, you will get a warning. To silence
the warning and document the marker, provide the following information in your pytask
configuration file.

```toml
[tool.pytask.ini_options.markers]
wip = "Work-in-progress. These are tasks which I am currently working on."
```

### `n_entries_in_table`

You can set the number of entries displayed in the live table during the execution to
any positive integer including zero.

```console
$ pytask build --n-entries-in-table 10
```

### `sort_table`

You can decide whether the entries displayed in the live table are sorted alphabetically
once all tasks have been executed, which can be helpful when working with many tasks.
Use either `true` or `false`. This option is only supported in the configuration file.

```toml
sort_table = false  # default: true
```

### `paths`

If you want to collect tasks from specific paths without passing the names via the
command line, you can add the paths to the configuration file. Paths passed via the
command line will overwrite the configuration value.

```toml
paths = ["folder_1", "folder_2/task_2.py"]
```

### `pdbcls`

If you want to use a custom debugger instead of the standard Python debugger, you can
specify it with the `pdbcls` option. The value must be in the format
`module_name:class_name`.

```console
$ pytask build --pdbcls=IPython.terminal.debugger:TerminalPdb
```

Or, use the configuration file:

```toml
pdbcls = "IPython.terminal.debugger:TerminalPdb"
```

This is particularly useful when working with enhanced debuggers like `pdbpp` or `pdbp`
that provide additional features such as syntax highlighting and tab completion:

```toml
pdbcls = "pdbp:Pdb"
```

The custom debugger will be used when you invoke the
[`--pdb`](commands.md#pytask-build--pdb) flag for post-mortem debugging or when using
`breakpoint()` in your task code.

### `show_errors_immediately`

If you want to print the exception and tracebacks of errors as soon as they occur, set
this value to true.

```console
pytask build --show-errors-immediately
```

```toml
show_errors_immediately = true
```

### `show_locals`

If you want to print local variables of each stack frame in the tracebacks, set this
value to true.

```console
pytask build --show-locals
```

```toml
show_locals = true
```

### `strict_markers`

If you want to raise an error for unregistered markers, pass

```console
pytask build --strict-markers
```

or set the option to a truthy value.

```toml
strict_markers = true
```

### `task_files`

Change the pattern which identify task files.

```toml
task_files = ["task_*.py"]  # default

task_files = ["task_*.py", "tasks_*.py"]
```

## Build integrity checks

Before recording a successful execution, pytask rechecks the input nodes observed at
task setup. If an input changed or disappeared, the task fails and pytask skips its
downstream consumers. The next build must run the task again. This check covers files
already collected from a directory. Newly matching files are detected at build
completion. A failed check cannot undo files written or other side effects.

At the end of a build, pytask compares dependency and product states with the values
observed during task setup and completion. This includes tasks skipped as unchanged. A
mismatch fails the build and invalidates the affected task's saved result. The build
reports these errors in `session.dag_integrity_errors` and preserves each task's
original outcome and the count of failed tasks. File edits that preserve modification
times can go undetected because pytask uses its normal state cache. Custom nodes should
provide repeatable states. Dry runs and explanations skip these checks.

A declared file product must not match the same task's `DirectoryNode` input pattern.
pytask checks this when constructing the DAG, even if the file does not exist yet.
Narrow the pattern or write outputs to a separate directory. At build completion, pytask
rescans built-in directory inputs and reports added or removed paths. Custom provisional
nodes and products are not rescanned.

pytask also checks the final graph against task setup and completion events. A producer
finishing after consumer setup begins is an error even if the consumer finishes last.
Only recorded intervals are compared. This check cannot find undeclared inputs.
