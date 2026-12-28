# Debugging

Whenever you encounter an error in one of your tasks, pytask offers multiple ways which
help you to gain more information on the root cause.

## Post-mortem debugger

Using [`pytask build --pdb`](../reference_guides/commands.md#pytask-build--pdb) enables
the post-mortem debugger. Whenever an exception is raised inside a task, the prompt will
enter the debugger enabling you to find out the cause of the exception.

--8<-- "docs/source/_static/md/pdb.html"

!!! tip

    If you do not know about the Python debugger or pdb yet, check out this
    [explanation from RealPython](https://realpython.com/python-debugging-pdb/).

!!! note

    A following tutorial explains [how to select a subset of tasks](selecting_tasks.md).
    Combine it with the
    [`pytask build --pdb`](../reference_guides/commands.md#pytask-build--pdb) flag to debug
    specific tasks.

## Tracing

If you want to enter the debugger at the start of every task, use
[`pytask build --trace`](../reference_guides/commands.md#pytask-build--trace).

--8<-- "docs/source/_static/md/trace.html"

## Tracebacks

Choose how much detail to show for failed tasks with `--tb`. For example,
`pytask --tb=line` lists the task and error on one line per failure. To inspect the
source around every call, rerun with `pytask --tb=long`.

| Mode             | Output                                                                                                                        |
| ---------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `auto` (default) | Full context for the first and last frames, and the calling line for intermediate frames. Nested exceptions appear as a tree. |
| `long`           | Rich tracebacks with source context for every frame.                                                                          |
| `short`          | Exception messages, locations, and source lines. Grouped errors show the location of each underlying failure.                 |
| `line`           | One line per failed task with its name, exception type, and message.                                                          |
| `native`         | Python's standard traceback formatting.                                                                                       |
| `no`             | Task outcomes and summary only.                                                                                               |

Both `line` and `no` omit captured output. The other modes honor `--show-capture`. The
existing `--show-no-traceback` flag takes precedence over `--tb`.

A worker may return a Rich trace or a preformatted string instead of a Python traceback.
In that case, `native` displays the worker's trace in its available format. Preformatted
strings keep their original layout in all detailed modes.

Use `--show-locals` with `auto` or `long` to see local variables. In `auto` mode, this
also expands exception groups so that their locals are visible.

--8<-- "docs/source/_static/md/show-locals.html"

## Custom debugger

If you want to use your custom debugger, make sure it is importable and use
[`pytask build --pdbcls`](../reference_guides/commands.md#pytask-build--pdbcls). Here,
we change the standard `pdb` debugger to IPython's implementation.

```console
$ pytask --pdbcls=IPython.terminal.debugger:TerminalPdb
```
