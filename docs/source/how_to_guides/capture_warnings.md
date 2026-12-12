# Capture warnings

pytask captures warnings during the execution.

Here is an example with the most infamous warning in the world of scientific Python.

```py title="task_example.py"
--8 < --"docs_src/how_to_guides/capturing_warnings_1.py"
```

Running pytask produces

--8<-- "docs/source/_static/md/warning.html"

## Controlling warnings

You can use the [`filterwarnings`](../reference_guides/configuration.md#filterwarnings)
option in `pyproject.toml` to configure pytask's behavior when it comes to warnings.

The syntax for specifying warnings filters is the same as in the
[Python standard library](https://docs.python.org/3/library/warnings.html#the-warnings-filter),
i.e., a sequence of fields separated by colons:

```text
action:message:category:module:line
```

You can specify a list of such filters. When a warning matches more than one option, the
action for the last matching option is performed.

For example, the configuration below will ignore specific deprecation warnings matching
a regex, all user warnings, and transform all other warnings into errors.

```toml title="pyproject.toml"
[tool.pytask.ini_options]
filterwarnings = [
    "error",
    "ignore::UserWarning",
    # note the use of single quote below to denote "raw" strings in TOML
    'ignore:function ham\(\) is deprecated:DeprecationWarning',
]
```

The syntax is explained in more detail in
[this section](https://docs.python.org/3/library/warnings.html#the-warnings-filter) of
the Python documentation and there are also
[more examples](https://docs.python.org/3/library/warnings.html#describing-warning-filters).

## `@pytask.mark.filterwarnings`

You can use [`@pytask.mark.filterwarnings`](../reference_guides/api/marks.md#pytaskmarkfilterwarnings)
to add warning filters to specific test items, allowing you to have finer control of
which warnings should be captured at the test, class or even module level:

```py title="task_example.py"
--8 < --"docs_src/how_to_guides/capturing_warnings_2.py"
```

Filters applied using a mark take precedence over filters passed on the command line or
configured by the `filterwarnings` configuration option.

!!! important

    Note that the type of warning needs to be importable. For example, `UserWarning` is a
    built-in warning with no module specified.
    [`pandas.errors.SettingWithCopyWarning`](https://pandas.pydata.org/docs/reference/api/pandas.errors.SettingWithCopyWarning.html)
    though needs to be imported from
    [`pandas.errors`](https://pandas.pydata.org/docs/reference/api/pandas.errors.html).

## Disabling warnings summary

Although not recommended, you can use the
[`--disable-warnings`](../reference_guides/commands.md#pytask-build--disable-warnings) command-line option to suppress the
warning summary entirely from the test run output.

## Debugging warnings

Sometimes it is not clear which line of code triggered a warning. To find the location,
you can turn warnings into exceptions and then use the
[`pytask build --pdb`](../reference_guides/commands.md#pytask-build--pdb) flag to enter the debugger.

You can use the configuration to convert warnings to errors by setting

```toml title="pyproject.toml"
[tool.pytask.ini_options]
filterwarnings = ["error:.*"]
```

and then run `pytask`.

Or, you use a temporary environment variable. Here is an example for bash.

```console
$ PYTHONWARNINGS=error pytask --pdb
```
