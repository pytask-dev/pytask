# Cleaning projects

Projects usually become cluttered with obsolete files after some time.

To clean the project, type
[`pytask clean`](../reference_guides/commands.md#pytask-clean).

--8<-- "docs/source/_static/md/clean-dry-run.md"

pytask performs a dry-run by default and lists all removable files.

If you want to remove the files, use
[`pytask clean --mode`](../reference_guides/commands.md#pytask-clean--mode) with one of
the following modes.

- `force` removes all files suggested in the `dry-run` without any confirmation.
- `interactive` allows you to decide for every file whether to keep it or not.

If you want to delete complete folders instead of single files, use
[`pytask clean --directories`](../reference_guides/commands.md#pytask-clean--directories).

--8<-- "docs/source/_static/md/clean-dry-run-directories.md"

## Excluding files

pytask excludes files that are under version control with git.

`pytask.lock`, the contents of linked directories, and files that currently match a
[`pytask.DirectoryNode`](../reference_guides/api/nodes_and_tasks.md#pytask.DirectoryNode)
of a task are not removed either. The same is true for the `root_dir` of the node. If
you pass a link to a directory, like `pytask clean link`, it is skipped. Pass the target
of the link to clean it.

Use the
[`pytask clean --exclude`](../reference_guides/commands.md#pytask-clean--exclude) option
or the `exclude` key in the configuration file to exclude files and directories.

Values can be Unix filename patterns that, for example, support the wildcard character
`*` for any characters. You find the documentation in `fnmatch`.

Here is an example for excluding a folder.

```console
$ pytask clean --exclude obsolete_folder
```

or

```toml
[tool.pytask.ini_options]
exclude = ["obsolete_folder"]
```

## Further reading

- [command reference for `pytask clean`](../reference_guides/commands.md#pytask-clean).
