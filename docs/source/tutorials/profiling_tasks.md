# Profiling tasks

pytask records execution times and product sizes for successful tasks during a build. To
display the recorded data, enter

```console
$ pytask profile
```

Here is an example

--8<-- "docs/source/_static/md/profiling-tasks.html"

In an interactive terminal, pytask groups tasks under their module name and shows their
execution time and product size.

To export the profile for further analysis, use `--export csv` or `--export json`. This
writes `profile.csv` or `profile.json` to the project root.

```console
$ pytask profile --export csv
```
