# Capturing output

What is capturing? Some of your tasks may use `print` statements, have progress bars,
require user input, or the libraries you are using show information during execution.

Since the output would pollute the terminal and the information shown by pytask, it
captures all the output during execution and attaches it to the report of this task by
default.

If the task fails, the output is shown along with the traceback to help you track down
the error.

## Default stdout/stderr/logging/stdin capturing behavior

Any output sent to `stdout` and `stderr` is captured during task execution. pytask
displays it only if the task fails in addition to the traceback.

Log records emitted with Python's `logging` module are also captured during task
execution and shown in their own report section for failing tasks.

In addition, `stdin` is set to a "null" object which will fail on attempts to read from
it because it is rarely desired to wait for interactive input when running automated
tasks.

By default, capturing is done by intercepting writes to low-level file descriptors. This
allows capturing output from simple `print` statements as well as output from a
subprocess started by a task.

!!! seealso

    [Manage logging](../how_to_guides/logging.md) for a dedicated guide to captured logs,
    live logs, log files, and logging configuration.

## Setting capturing methods or disabling capturing

There are three ways in which `pytask` can perform capturing:

- `fd` (file descriptor) level capturing (default): All writes going to the operating
    system file descriptors 1 and 2 will be captured.
- `sys` level capturing: Only writes to Python files `sys.stdout` and `sys.stderr` will
    be captured. No capturing of writes to file descriptors is performed.
- `tee-sys` capturing: Python writes to `sys.stdout` and `sys.stderr` will be captured.
    However, the writes will also be passed through to the actual `sys.stdout` and
    `sys.stderr`.

You can influence output-capturing mechanisms from the command line with
[`-s`](../reference_guides/commands.md#pytask-build--s) and
[`--capture`](../reference_guides/commands.md#pytask-build--capture):

```console
$ pytask -s                  # disable all capturing
$ pytask --capture=sys       # replace sys.stdout/stderr with in-mem files
$ pytask --capture=fd        # also point filedescriptors 1 and 2 to temp file
$ pytask --capture=tee-sys   # combines 'sys' and '-s', capturing sys.stdout/stderr
                             # and passing it along to the actual sys.stdout/stderr
```

## Using print statements for debugging

One primary benefit of the default capturing of stdout/stderr output is that you can use
print statements for debugging:

```py title="task_capture.py"
def task_func1():
    assert True


def task_func2():
    print("Debug statement")
    assert False
```

And running this module will show you precisely the output of the failing function and
hide the other one:

--8<-- "docs/source/_static/md/capture.html"

## Output from helper threads

With the experimental execution engine, pytask uses the current task context to
attribute output. A thread pool created by a library may run code without that context.
For example, a pool thread may have started before the task.

When capture is enabled, the following rules apply to output without task context.

- **Exclusive process.** The current task captures Python stdout, stderr and logs. File
    descriptor capture also includes native writes. Process-wide warning capture
    includes the thread's warnings. With context-aware warnings, Python uses the
    thread's own warning context instead.
- **Shared process.** Python stdout and stderr go to the original streams. Warnings
    follow Python's active filters. Unattributed logs go to configured session log
    destinations when available. They do not appear in an individual task report.
- **Shared worker without a local pytask session.** The worker's own logging handlers
    receive unattributed logs. If no handler is configured, Python's
    `logging.lastResort` normally prints warnings and higher levels to the worker's
    stderr.

Wait for helper threads to finish before returning from a task. In an exclusive process,
a thread that outlives its task can produce output during the next task.
