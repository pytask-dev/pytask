# Markers

pytask uses markers to attach additional information to a task. You can see all
available markers by using the
[`pytask markers`](../reference_guides/commands.md#pytask-markers) command.

--8<-- "docs/source/_static/md/markers.html"

!!! note

    The `task` marker is applied automatically by `@task`. Use `from pytask import task`
    instead of `@pytask.mark.task`.

As explained in this [tutorial](selecting_tasks.md#markers), you can use markers to
select tasks.

Register your marker in the configuration file with its name and description.

```toml
[tool.pytask.ini_options.markers]
wip = "A marker for tasks which are work-in-progress."
```

## Run memory-intensive tasks in exclusive groups

Suppose your executor has four workers, but each model fit needs half the machine's
memory. Use an exclusive group to run up to two fits together and keep other tasks on
that executor waiting until the fits finish.

Enable the experimental execution engine in `pyproject.toml`.

```toml
[tool.pytask.ini_options.experimental]
execution-engine = true
```

Mark each member with the same group name. The limit defaults to one. You can specify a
positive integer on one or more members if all declarations agree.

```python
from pytask import mark
from pytask import task

for country in ("de", "fr", "it"):

    @task(id=country)
    @mark.exclusive_group("estimation", max_concurrent=2)
    def task_estimate(country=country): ...
```

To choose a limit for a particular machine, omit `max_concurrent` from **all** markers
in that group and configure it in `pyproject.toml`. Setting a limit in both places is an
error, even when the values agree.

```toml
[tool.pytask.ini_options.exclusive_groups.default.estimation]
max_concurrent = 2
```

With pytask-parallel, `pytask -n 4` uses the executor named `default`. For a named
executor, replace `default` with its name. Each executor enforces its own groups, even
if several executors use the same machine. Route competing tasks to the same executor. A
task may belong to only one group.

Task generators run one at a time on the coordinator. They follow the usual priority
rules and can run while an exclusive group occupies an executor. Set `executor` and
`@mark.exclusive_group` on the generated tasks. Applying either to the generator itself
raises a collection error.

When an exclusive task reaches the front of the queue, pytask lets incompatible work
finish before starting it. Among equally prioritized tasks, it prefers ready members of
the active group. Higher-priority work, such as a task marked `@mark.try_first`, can
stop the group from admitting new members. Running tasks finish normally. Members still
waiting for dependencies do not reserve workers.

Priorities affect only tasks that pytask has yet to submit. An executor with unlimited
capacity can accept all ready tasks at once. For example, if pytask has already
submitted 1,000 ordinary tasks when a high-priority exclusive task becomes ready, all
1,000 must finish before the exclusive task can start. This includes tasks still queued
on the remote cluster. Pytask stops submitting incompatible work and lets the submitted
tasks finish without cancelling or reordering them.

Pytask makes no further ordering guarantees for ties. If one task must finish before
another starts, express that dependency through inputs and products or use
`@task(after=...)`.

The limit controls how many tasks pytask submits at once. It cannot increase the
executor's capacity or enforce a memory limit inside a task.

## Schedule tasks with different resource needs

With the experimental execution engine, use
`@task(resources={"cpus": 4, "memory": "8GiB", "licenses": 1})` to request resources.
Set `resources` on a named executor to limit the sum of its outstanding requests. Set
`default_resources` there to provide per-task defaults. A task overrides each field
independently, including with zero. Every task still needs one worker slot.

CPU and GPU counts (`cpus` and `gpus`) are nonnegative integers. Memory accepts whole
bytes or integer sizes such as `8GB` and `512MiB`. Custom names accept nonnegative
numbers. An omitted limit leaves a resource unconstrained. A zero limit prevents
positive requests. Requests above a declared limit fail during route resolution.

Each executor considers its highest ready priority first. A smaller task at that
priority can run while a larger one waits. Lower priorities wait. Exclusive groups still
apply. Reservations last through result handling. They do not enforce operating system
limits or assign GPU devices.
