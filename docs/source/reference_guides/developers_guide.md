# Developer's Guide

## Testing

Run pytest to execute the test suite.

The test suite creates many temporary directories. There is usually a limit on the
number of open file descriptors on Unix systems, which causes some tests and the end of
the test suite to fail. If that happens, increase the limit with the following command.

```console
ulimit -n 4096
```

## How to release

The following list covers all steps of a release cycle. Releases are cut from `main` by
pushing an annotated tag; hatch-vcs derives the version from the tag, so no version file
needs updating.

- Every change is pushed to the repository's main branch and will make it into the next
    release. Add entries for user-visible changes to `CHANGELOG.md` under
    `## <version> - Unreleased` as they are merged.

- Once all additions to a release are merged, prepare the release in a pull request.
    Rename the unreleased changelog heading to `## <version> - YYYY-MM-DD`, review the
    entries and pull request links, and update the pytask version displayed in the
    terminal animations under `docs/source/_static/md/` (for example `pytask 0.7.1` and
    `v0.7.1`). Run `just check` and `just docs`, then merge once CI is green.

- Before tagging, build a candidate wheel of the release commit and run the test suites
    of the latest released versions of the pytask-dev plugins (`pytask-julia`,
    `pytask-latex`, `pytask-parallel`, `pytask-r`, `pytask-stata`, and `pytask-vscode`)
    against it. Resolve detected incompatibilities before releasing.

- On the updated `main` branch, set a new annotated tag with
    `git tag vx.x.x -m "vx.x.x"` and push it with `git push origin vx.x.x`.

- Creating the tag triggers a pipeline that builds the package, uploads it to PyPI,
    signs the artifacts with Sigstore, and creates a GitHub release under
    [releases](https://github.com/pytask-dev/pytask/releases). The PyPI upload also
    triggers a new release on conda-forge.

- Edit the GitHub release and fill in the release notes summarizing the changes and
    linking to the full changelog, for example
    `https://github.com/pytask-dev/pytask/blob/vx.x.x/CHANGELOG.md` and the comparison
    against the previous tag.

- If any step of the release process fails, including checks, plugin compatibility
    tests, the publish workflow, or downstream PyPI/conda-forge/GitHub releases, report
    the failure and coordinate with the maintainer before retrying or changing a tag.

## Profiling the application

### `cProfile`

To profile pytask, you can follow this
[video](https://www.youtube.com/watch?v=qiZyDLEJHh0) (it also features explanations for
`git bisect`, caching, and profiling tools). We use `cProfile` with

```console
$ python -m cProfile -o log.pstats -m pytask directory/with/tasks
```

The profile can be visualized with

```console
$ uv add yelp-gprof2dot

# or

$ pixi add --pypi yelp-gprof2dot
$ gprof2dot log.pstats | dot -T svg -o out.svg
```

### `importtime`

To measure how long it takes to import pytask, use

```console
$ python -X importtime -c "import pytask"
```
