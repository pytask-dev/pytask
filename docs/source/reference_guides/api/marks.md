# Marks

Built-in marks are exposed dynamically via `pytask.mark`. Import the marker namespace
with `from pytask import mark` as shown in the examples below.

## Built-In Marks

### `pytask.mark.persist`

```python
from pytask import mark

@mark.persist
```

Prevent execution of a task when all neighboring nodes exist, even if something changed.
See [making tasks persist](../../tutorials/making_tasks_persist.md).

### `pytask.mark.filterwarnings`

```python
from pytask import mark

@mark.filterwarnings("ignore:warning message")
```

Add warning filters to a task.
See [capture warnings](../../how_to_guides/capture_warnings.md).

### `pytask.mark.skip`

```python
from pytask import mark

@mark.skip(reason="...")
```

Skip a task and all downstream tasks. The optional `reason` is recorded on the skipped
task.
See [skipping tasks](../../tutorials/skipping_tasks.md).

### `pytask.mark.skipif`

```python
from pytask import mark

@mark.skipif(condition, reason="...")
```

Skip a task and all downstream tasks when `condition` is `True`. `reason` is required.
See [skipping tasks](../../tutorials/skipping_tasks.md).

### `pytask.mark.exclusive_group`

```python
from pytask import mark

@mark.exclusive_group("estimation", max_concurrent=2)
```

Run tasks with the same group name together on one executor. The optional
`max_concurrent` limits how many members of the group run at once. This marker requires
the experimental execution engine.
See [markers](../../tutorials/markers.md#run-memory-intensive-tasks-in-exclusive-groups).

### `pytask.mark.try_first`

```python
from pytask import mark

@mark.try_first
```

Prefer running a task as early as possible in the DAG.
See [how to influence build order](../../how_to_guides/how_to_influence_build_order.md).

### `pytask.mark.try_last`

```python
from pytask import mark

@mark.try_last
```

Prefer running a task as late as possible in the DAG.
See [how to influence build order](../../how_to_guides/how_to_influence_build_order.md).

!!! note

    The `task` marker listed by `pytask markers` is applied automatically by `@task`.
    Use `from pytask import task` instead of `@pytask.mark.task`.

## Mark Classes

::: pytask.Mark
    show_root_heading: true
    show_signature: true
::: pytask.mark
::: pytask.MarkDecorator
::: pytask.MarkGenerator

## Mark Utilities

::: pytask.get_all_marks
::: pytask.get_marks
::: pytask.has_mark
::: pytask.remove_marks
::: pytask.set_marks
