# Hook Specifications

[Hook specifications](../reference_guides/glossary.md#hook-specification) are the
[entry-points](../reference_guides/glossary.md#entry-point) provided by pytask to change the behavior of
the program.

The names of hooks always start with `pytask_` by convention. If you encounter hooks
which are suffixed with `_protocol`, it means that subsequent hooks are allowed to raise
exceptions which are handled and stored in a report.

## General

::: _pytask.hookspecs.pytask_add_hooks

## Command Line Interface

::: _pytask.hookspecs.pytask_extend_command_line_interface

## Configuration

::: _pytask.hookspecs.pytask_configure
::: _pytask.hookspecs.pytask_parse_config
::: _pytask.hookspecs.pytask_post_parse
::: _pytask.hookspecs.pytask_unconfigure

## Session logging

::: _pytask.hookspecs.pytask_log_session_header

Starting with pytask 0.8, return a short, plain-text string to add information
beside the project name. Return `None` to omit the contribution. In verbose or
redirected output, each contribution appears on its own line.

If your plugin currently calls `console.print` in this hook, replace that call with a
return statement to avoid a second line. Older versions ignore the return value,
so require `pytask>=0.8` if users depend on seeing it. For example, a parallel
execution plugin can report the worker count.

```python
from pytask import Session, hookimpl


@hookimpl
def pytask_log_session_header(session: Session) -> str:
    workers = session.config["n_workers"]
    return "1 worker" if workers == 1 else f"{workers} workers"
```

::: _pytask.hookspecs.pytask_log_session_footer

## Collection

::: _pytask.hookspecs.pytask_collect
::: _pytask.hookspecs.pytask_ignore_collect
::: _pytask.hookspecs.pytask_collect_modify_tasks
::: _pytask.hookspecs.pytask_collect_file_protocol
::: _pytask.hookspecs.pytask_collect_file
::: _pytask.hookspecs.pytask_collect_task_protocol
::: _pytask.hookspecs.pytask_collect_task_setup
::: _pytask.hookspecs.pytask_collect_task
::: _pytask.hookspecs.pytask_collect_task_teardown
::: _pytask.hookspecs.pytask_collect_node
::: _pytask.hookspecs.pytask_collect_log

## Execution

::: _pytask.hookspecs.pytask_execute
::: _pytask.hookspecs.pytask_execute_log_start
::: _pytask.hookspecs.pytask_execute_build
::: _pytask.hookspecs.pytask_execute_task_protocol
::: _pytask.hookspecs.pytask_execute_task_log_start
::: _pytask.hookspecs.pytask_execute_task_setup
::: _pytask.hookspecs.pytask_execute_task
::: _pytask.hookspecs.pytask_execute_task_teardown
::: _pytask.hookspecs.pytask_execute_task_process_report
::: _pytask.hookspecs.pytask_execute_task_log_end
::: _pytask.hookspecs.pytask_execute_log_end
