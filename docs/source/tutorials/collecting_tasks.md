# Collecting tasks

If you want to inspect your project and see a summary of all the tasks, you can use the
[`pytask collect`](../reference_guides/commands.md#pytask-collect) command.

Let us take the following task.

```py
--8 < --"docs_src/tutorials/collecting_tasks.py"
```

Now, running [`pytask collect`](../reference_guides/commands.md#pytask-collect) will
produce the following output.

--8<-- "docs/source/_static/md/collect.html"

If you want to have more information regarding the dependencies and products of the
task, append the
[`pytask collect --nodes`](../reference_guides/commands.md#pytask-collect--nodes) flag.

--8<-- "docs/source/_static/md/collect-nodes.html"

To restrict the set of tasks you are looking at, use markers, expressions and ignore
patterns as usual.

## Further reading

- Read the
    [command reference for `pytask collect`](../reference_guides/commands.md#pytask-collect).
- Read the tutorial on [selecting tasks](selecting_tasks.md).
- Paths can be ignored with [`ignore`](../reference_guides/configuration.md#ignore).
