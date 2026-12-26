# Markers

pytask uses markers to attach additional information to a task. You can see all
available markers by using the
[`pytask markers`](../reference_guides/commands.md#pytask-markers) command.

--8<-- "docs/source/_static/md/markers.html"

As explained in this [tutorial](selecting_tasks.md#markers), you can use markers to
select tasks.

Register your marker in the configuration file with its name and description.

```toml
[tool.pytask.ini_options.markers]
wip = "A marker for tasks which are work-in-progress."
```
