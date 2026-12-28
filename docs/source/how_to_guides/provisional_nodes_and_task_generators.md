# Provisional nodes and task generators

pytask's execution model can usually be separated into three phases.

1. Collection of tasks, dependencies, and products.
1. Building the [DAG](../reference_guides/glossary.md#dag).
1. Executing the tasks.

But, in some situations, pytask needs to be more flexible.

Imagine you want to download a folder with files from an online storage. Before the task
is completed you do not know the total number of files or their filenames. How can you
still describe the files as products of the task?

And how would you define another task that depends on these files?

The following sections will explain how you use pytask in these situations.

## Producing provisional nodes

As an example for the aforementioned scenario, let us write a task that downloads all
files without a file extension from the root folder of the pytask GitHub repository. The
files are downloaded to a folder called `downloads`. `downloads` is in the same folder
as the task module because it is a relative path.

```py
--8<-- "docs_src/how_to_guides/provisional_products.py"
```

Since the names of the files are not known when pytask is started, we need to use a
[`pytask.DirectoryNode`](../reference_guides/api/nodes_and_tasks.md#pytask.DirectoryNode) to define the
task's product. With a
[`pytask.DirectoryNode`](../reference_guides/api/nodes_and_tasks.md#pytask.DirectoryNode) we can specify
where pytask can find the files. The files are described with a root path (default is
the directory of the task module) and a glob pattern (default is `*`).

When we use the [`pytask.DirectoryNode`](../reference_guides/api/nodes_and_tasks.md#pytask.DirectoryNode)
as a product annotation, we get access to the `root_dir` as a
[`pathlib.Path`][] object inside the function, which allows us to store
the files.

!!! note

    The [`pytask.DirectoryNode`](../reference_guides/api/nodes_and_tasks.md#pytask.DirectoryNode) is a
    provisional node that implements
    [`pytask.PProvisionalNode`](../reference_guides/api/nodes_and_tasks.md#pytask.PProvisionalNode). A
    provisional node is not a [`pytask.PNode`](../reference_guides/api/nodes_and_tasks.md#pytask.PNode), but
    when its
    [`pytask.PProvisionalNode.collect`](../reference_guides/api/nodes_and_tasks.md#pytask.PProvisionalNode.collect)
    method is called, it returns actual nodes. A
    [`pytask.DirectoryNode`](../reference_guides/api/nodes_and_tasks.md#pytask.DirectoryNode), for example,
    returns a [`pytask.PathNode`](../reference_guides/api/nodes_and_tasks.md#pytask.PathNode).

## Depending on provisional nodes

In the next step, we want to define a task that consumes and merges all previously
downloaded files into one file.

The difficulty here is how can we reference the downloaded files before they have been
downloaded.

```py
--8<-- "docs_src/how_to_guides/provisional_task.py"
```

To reference the files that will be downloaded, we use
[`pytask.DirectoryNode`](../reference_guides/api/nodes_and_tasks.md#pytask.DirectoryNode) as a dependency.
Before the task is executed, the list of files in the folder defined by the root path
and the pattern are automatically collected and passed to the task.

If we use a [`pytask.DirectoryNode`](../reference_guides/api/nodes_and_tasks.md#pytask.DirectoryNode) with
the same `root_dir` and `pattern` in both tasks, pytask will automatically recognize
that the second task depends on the first. If that is not true, you might need to make
this dependency more explicit by using `@task(after=...)`, which is explained
[here](../tutorials/defining_dependencies_products.md#after).

## Task generators

What if we wanted to process each downloaded file separately instead of dealing with
them in one task?

For that, we have to write a task generator to define an unknown number of tasks for an
unknown number of downloaded files.

A task generator is a task function in which we define more tasks, just as if we were
writing functions in a task module.

The code snippet shows each task takes one of the downloaded files and copies its
content to a `.txt` file.

```py
--8<-- "docs_src/how_to_guides/provisional_task_generator.py"
```

!!! important

    The generated tasks need to be decorated with `@task` to be collected.

Task generators are only used to define other tasks. Their ordinary return values are
ignored. Task generators cannot define products with a `produces` function argument or
a return annotation.

### Ordering generators and consumers

Generators follow the same scheduling rules as other tasks. If a reader can
consume an existing file before a generator discovers its writer, you can order
the reader after the generator. No explicit ordering is needed when the existing
dependencies already ensure discovery happens first.

```python
from pathlib import Path

from pytask import task


@task(is_generator=True)
def task_generate():
    @task
    def task_write(produces=Path("data.csv")):
        produces.write_text("new data")


@task(after=task_generate)
def task_read(data=Path("data.csv"), produces=Path("result.csv")):
    produces.write_text(data.read_text())
```

The `after` argument makes the reader wait for discovery. The dependency on
`data.csv` then makes it wait for `task_write`. If a graph update reveals an
unfinished producer after the reader was dispatched, pytask stops the build and
identifies the dependency, producer and reader. For provisional products, use
`after` to order the reader after the task that creates the files.

For a directory input such as `DirectoryNode(pattern="*.csv")`, the reader can scan
the directory before a newly discovered writer creates its file. In that case,
`@task(after="task_generate or task_write")` selects both tasks. The reader waits
for the generator first and for the writer once it has been discovered.

### When a directory changes during a build

Suppose a new project contains an empty `old.csv` and the following module.
The reader scans the directory before the second task renames the file.

```py title="task_files.py"
from pathlib import Path

from pytask import DirectoryNode, mark


@mark.try_first
def task_read(files=DirectoryNode(pattern="*.csv")):
    for path in files:
        path.read_text()


def task_rename(produces=Path("new.csv")):
    produces.with_name("old.csv").rename(produces)
```

--8<-- "docs/source/_static/md/directory-changes.html"

Both tasks succeeded, but the build failed because the set of inputs changed.
The report groups the missing and added files under the same directory dependency.
If the reader needs the renamed file, add `@task(after="task_rename")` to
`task_read` and import `task` from `pytask`. If the renamed file is an output
only, write it outside the input directory and keep the original input available.
