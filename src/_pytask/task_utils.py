"""Contains utilities related to the [`@task`][pytask.task]."""

from __future__ import annotations
import __future__

import functools
import inspect
import sys
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict
from dataclasses import is_dataclass
from types import BuiltinFunctionType
from typing import TYPE_CHECKING
from typing import Any
from typing import ParamSpec
from typing import Protocol
from typing import TypeAlias
from typing import TypeGuard
from typing import TypeVar
from typing import cast
from typing import overload

from _pytask._inspect import get_signature
from _pytask.coiled_utils import Function
from _pytask.coiled_utils import extract_coiled_function_kwargs
from _pytask.console import get_file
from _pytask.mark import Mark
from _pytask.models import CollectionMetadata
from _pytask.models import ParsedAfter
from _pytask.nodes import Task
from _pytask.nodes import TaskWithoutPath
from _pytask.shared import find_duplicates
from _pytask.shared import unwrap_task_function
from _pytask.typing import TaskFunction
from _pytask.typing import attach_task_metadata
from _pytask.typing import is_task_decorator_target as is_task_decorator_target_runtime

if TYPE_CHECKING:
    from pathlib import Path
    from uuid import UUID

    from _pytask.node_protocols import PTask

P = ParamSpec("P")
R_co = TypeVar("R_co", covariant=True)

AfterInput: TypeAlias = str | Callable[..., Any] | list[Callable[..., Any]] | None


class TaskDecorated(Protocol[P, R_co]):
    """A callable task with collection metadata attached."""

    pytask_meta: CollectionMetadata

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> R_co: ...


def _is_task_decorator_target(obj: object) -> TypeGuard[Callable[..., Any]]:
    """Narrow objects accepted by bare ``@task`` usage to named callables."""
    return is_task_decorator_target_runtime(obj)


__all__ = [
    "COLLECTED_TASKS",
    "parse_collected_tasks_with_task_marker",
    "parse_keyword_arguments_from_signature_defaults",
    "task",
    "validate_unique_task_signatures",
]


COLLECTED_TASKS: dict[Path | None, list[TaskFunction]] = defaultdict(list)
"""A container for collecting tasks.

Tasks marked by the [`@task`][pytask.task] decorator can be generated in a loop
where one iteration overwrites the previous task. To retrieve the tasks later, use this
dictionary mapping from paths of modules to a list of tasks per module.

"""


def validate_unique_task_signatures(tasks: list[PTask]) -> None:
    """Raise an error if multiple tasks have the same signature."""
    signature_to_tasks: dict[str, list[PTask]] = defaultdict(list)
    for task_ in tasks:
        signature_to_tasks[task_.signature].append(task_)

    collisions = {
        signature: tasks_
        for signature, tasks_ in signature_to_tasks.items()
        if len(tasks_) > 1
    }
    if not collisions:
        return

    lines = ["Conflicting task identities:"]
    groups = sorted(
        collisions.values(), key=lambda group: sorted(task_.name for task_ in group)
    )
    for conflicting_tasks in groups:
        names = ", ".join(
            repr(name) for name in sorted({t.name for t in conflicting_tasks})
        )
        lines.extend(("", f"Tasks sharing an identity: {names}"))
        lines.extend(f"- {_describe_task(task_)}" for task_ in conflicting_tasks)
        if all(type(task_) is TaskWithoutPath for task_ in conflicting_tasks):
            guidance = (
                "These tasks have the same name. Choose distinct 'name' values "
                "for TaskWithoutPath tasks."
            )
        elif all(type(task_) is Task for task_ in conflicting_tasks):
            guidance = (
                "Each Task must have a unique combination of 'path' and 'base_name'. "
                "Choose distinct 'base_name' values for tasks in the same file; "
                "changing the display name does not change task identity."
            )
        else:
            guidance = (
                "These tasks share a signature. For custom task types, ensure the "
                "'signature' implementation returns a distinct, stable value for "
                "each task identity."
            )
        lines.extend(
            ("", guidance + " Alternatively, remove the duplicate registration.")
        )

    raise ValueError("\n".join(lines))


def _describe_task(task_: PTask) -> str:
    """Return a task description which distinguishes conflicting definitions."""
    function = unwrap_task_function(task_.function)
    while isinstance(function, functools.partial):
        function = unwrap_task_function(function.func)
    callable_name = getattr(function, "__qualname__", type(function).__qualname__)
    module = getattr(function, "__module__", None)
    if module:
        callable_name = f"{module}.{callable_name}"

    try:
        path = get_file(function)
        line_number = inspect.getsourcelines(function)[1]
    except (OSError, TypeError):
        location = "<unknown>"
    else:
        location = f"{path.as_posix()}:{line_number}" if path else "<unknown>"
    return f"{task_.name!r}: {callable_name} ({location})"


@overload
def task(
    name: Callable[P, R_co],
    /,
) -> TaskDecorated[P, R_co]: ...


@overload
def task(
    name: str | None = None,
    *,
    after: AfterInput = None,
    executor: str | None = None,
    resources: dict[str, int | float | str] | None = None,
    is_generator: bool = False,
    id: str | None = None,
    kwargs: dict[Any, Any] | None = None,
    produces: Any | None = None,
) -> Callable[[Callable[P, R_co]], TaskDecorated[P, R_co]]: ...


def task(  # noqa: C901, PLR0913
    name: str | Callable[P, R_co] | None = None,
    *,
    after: AfterInput = None,
    executor: str | None = None,
    resources: dict[str, int | float | str] | None = None,
    is_generator: bool = False,
    id: str | None = None,  # noqa: A002
    kwargs: dict[Any, Any] | None = None,
    produces: Any | None = None,
) -> TaskDecorated[P, R_co] | Callable[[Callable[P, R_co]], TaskDecorated[P, R_co]]:
    """Decorate a task function.

    This decorator declares every callable as a pytask task.

    The function also attaches some metadata to the function like parsed kwargs and
    markers.

    Parameters
    ----------
    name
        Use it to override the name of the task that is, by default, the name of the
        task function. Read
        [customize task names](../../tutorials/write_a_task.md#customize-task-names)
        for more information.
    after
        An expression or a task function or a list of task functions that need to be
        executed before this task can be executed. See
        [after](../../tutorials/defining_dependencies_products.md#after) for more
        information.
    resources
        Per-task requests overriding experimental executor defaults by name.
    executor
        Name of the configured experimental executor for this task.
    is_generator
        An indicator whether this task is a task generator.
    id
        An id for the task if it is part of a repetition. Otherwise, an automatic id
        will be generated. See
        [this section](
        ../../tutorials/repeating_tasks_with_different_inputs.md#how-to-repeat-a-task-with-different-inputs-the-id
        ) for more information.
    kwargs
        A dictionary containing keyword arguments which are passed to the task function.
        These can be dependencies or products of the task. Read
        [task kwargs](
        ../../how_to_guides/interfaces_for_dependencies_products.md#task-kwargs
        ) for more information.
    produces
        Use this argument to parse the return of the task function as a product. See
        [this how-to guide](../../how_to_guides/using_task_returns.md) or
        [task produces](
        ../../how_to_guides/interfaces_for_dependencies_products.md#task-produces
        ) for more information.

    Examples
    --------
    To mark a function without the ``task_`` prefix as a task, attach the decorator.

    ```python
    from pathlib import Path
    from typing import Annotated

    from pytask import task


    @task()
    def create_text_file() -> Annotated[str, Path("file.txt")]:
        return "Hello, World!"
    ```

    """
    # Snapshot definition-local bindings, including stringified annotations. Like
    # Pydantic, keep future annotations at module scope tied to current globals.
    # Retain snapshots for native lazy annotations in module-level task loops.
    caller_frame = sys._getframe(1)
    has_future_annotations = bool(
        caller_frame.f_code.co_flags & __future__.annotations.compiler_flag
    )
    caller_locals = (
        None
        if has_future_annotations and caller_frame.f_code.co_name == "<module>"
        else caller_frame.f_locals.copy()
    )

    def wrapper(func: Callable[P, R_co]) -> TaskDecorated[P, R_co]:
        # Omits frame when a builtin function is wrapped.
        _rich_traceback_omit = True

        # When @task is used without parentheses, name is the function, not a string.
        effective_name = name if isinstance(name, str) else None

        for arg, arg_name in ((effective_name, "name"), (id, "id")):
            if not (isinstance(arg, str) or arg is None):
                msg = (
                    f"Argument {arg_name!r} of @task must be a str, but it is {arg!r}."
                )
                raise ValueError(msg)

        unwrapped = unwrap_task_function(func)
        if isinstance(unwrapped, Function):
            coiled_kwargs = extract_coiled_function_kwargs(unwrapped)
            unwrapped = unwrap_task_function(unwrapped.function)
        else:
            coiled_kwargs = None

        # We do not allow builtins as functions because we would need to use
        # ``inspect.stack`` to infer their caller location and they are unable to carry
        # the pytask metadata.
        if isinstance(unwrapped, BuiltinFunctionType):
            msg = (
                "Builtin functions cannot be wrapped with '@task'. If necessary, wrap "
                "the builtin function in a function or lambda expression."
            )
            raise NotImplementedError(msg)
        if not is_task_decorator_target_runtime(unwrapped):
            msg = "Task functions must be user-defined callables or functools.partial."
            raise TypeError(msg)

        path = get_file(unwrapped)

        parsed_kwargs = {} if kwargs is None else kwargs
        parsed_name = _parse_name(unwrapped, effective_name)
        parsed_after = _parse_after(after)

        if isinstance(unwrapped, TaskFunction):
            unwrapped.pytask_meta.after = parsed_after
            unwrapped.pytask_meta.is_generator = is_generator
            unwrapped.pytask_meta.id_ = id
            unwrapped.pytask_meta.kwargs = parsed_kwargs
            unwrapped.pytask_meta.markers.append(Mark("task", (), {}))
            unwrapped.pytask_meta.name = parsed_name
            unwrapped.pytask_meta.produces = produces
            unwrapped.pytask_meta.annotation_locals = caller_locals
        else:
            attach_task_metadata(
                unwrapped,
                CollectionMetadata(
                    after=parsed_after,
                    annotation_locals=caller_locals,
                    is_generator=is_generator,
                    id_=id,
                    kwargs=parsed_kwargs,
                    markers=[Mark("task", (), {})],
                    name=parsed_name,
                    produces=produces,
                ),
            )
            assert isinstance(unwrapped, TaskFunction)

        if resources is not None:
            unwrapped.pytask_meta.attributes["resources"] = resources
        if executor is not None:
            unwrapped.pytask_meta.attributes["executor"] = executor
        if coiled_kwargs:
            unwrapped.pytask_meta.attributes["coiled_kwargs"] = coiled_kwargs

        # Store it in the global variable ``COLLECTED_TASKS`` to avoid garbage
        # collection when the function definition is overwritten in a loop.
        COLLECTED_TASKS[path].append(unwrapped)

        # Runtime validation and metadata attachment establish the protocol, but the
        # relationship to the input signature cannot be narrowed automatically.
        return cast("TaskDecorated[P, R_co]", unwrapped)

    # When decorator is used without parentheses, call wrapper directly.
    if _is_task_decorator_target(name) and kwargs is None:
        func = cast("Callable[P, R_co]", name)
        return wrapper(func)
    return wrapper


def _parse_name(func: Callable[..., Any], name: str | None) -> str:
    """Parse name from task function."""
    if name:
        return name

    if isinstance(func, functools.partial):
        func = func.func

    if hasattr(func, "__name__"):
        return str(func.__name__)

    msg = "Cannot infer name for task function."
    raise NotImplementedError(msg)


def _parse_after(
    after: AfterInput,
) -> ParsedAfter:
    if not after:
        return []
    if isinstance(after, str):
        return after
    if callable(after):
        after = [after]
    if isinstance(after, list):
        new_after: list[UUID] = []
        for func in after:
            if not isinstance(func, TaskFunction):
                func = task()(func)  # noqa: PLW2901
                # This registration frame is not the callable's definition scope.
                func.pytask_meta.annotation_locals = None
            new_after.append(func.pytask_meta._id)
        return new_after
    msg = (
        "'after' should be an expression string, a task, or a list of tasks. Got "
        f"{after}, instead."
    )
    raise TypeError(msg)


def parse_collected_tasks_with_task_marker(
    tasks: list[TaskFunction],
) -> dict[str, TaskFunction]:
    """Parse collected tasks with a task marker."""
    parsed_tasks = _parse_tasks_with_preliminary_names(tasks)
    all_names = {i[0] for i in parsed_tasks}
    duplicated_names = find_duplicates([i[0] for i in parsed_tasks])

    collected_tasks = {}
    for name in all_names:
        if name in duplicated_names:
            selected_tasks = [i for i in parsed_tasks if i[0] == name]
            names_to_functions = _generate_ids_for_tasks(selected_tasks)
            collected_tasks.update(names_to_functions)
        else:
            collected_tasks[name] = next(i[1] for i in parsed_tasks if i[0] == name)

    return collected_tasks


def _parse_tasks_with_preliminary_names(
    tasks: list[TaskFunction],
) -> list[tuple[str, TaskFunction]]:
    """Parse tasks and generate preliminary names for tasks.

    The names are preliminary since they can be duplicated and need to be extended to
    properly parametrized ids.

    """
    parsed_tasks = []
    for task in tasks:
        name, function = _parse_task(task)
        parsed_tasks.append((name, function))
    return parsed_tasks


def _parse_task(task: TaskFunction) -> tuple[str, TaskFunction]:
    """Parse a single task."""
    meta = task.pytask_meta
    task_name = getattr(task, "__name__", "_")

    if meta.name is None and task_name == "_":
        msg = (
            "A task function either needs 'name' passed by the '@task' "
            "decorator or the function name of the task function must not be '_'."
        )
        raise ValueError(msg)

    parsed_name = task_name if meta.name is None else meta.name
    parsed_kwargs = _parse_task_kwargs(meta.kwargs)

    signature_kwargs = parse_keyword_arguments_from_signature_defaults(task)
    meta.kwargs = signature_kwargs | parsed_kwargs

    return parsed_name, task


def _parse_task_kwargs(kwargs: Any) -> dict[str, Any]:
    """Parse task kwargs."""
    if isinstance(kwargs, dict):
        return kwargs
    # Handle namedtuples.
    if callable(getattr(kwargs, "_asdict", None)):
        return kwargs._asdict()
    if is_dataclass(kwargs) and not isinstance(kwargs, type):
        return asdict(kwargs)
    msg = (
        "'@task(kwargs=...) needs to be a dictionary, namedtuple or an "
        "instance of a dataclass."
    )
    raise ValueError(msg)


def parse_keyword_arguments_from_signature_defaults(
    task: Callable[..., Any],
) -> dict[str, Any]:
    """Parse keyword arguments from signature defaults."""
    parameters = get_signature(task).parameters
    kwargs = {}
    for parameter in parameters.values():
        if parameter.default is not parameter.empty:
            kwargs[parameter.name] = parameter.default
    return kwargs


def _generate_ids_for_tasks(
    tasks: list[tuple[str, TaskFunction]],
) -> dict[str, TaskFunction]:
    """Generate unique ids for parametrized tasks."""
    parameters = get_signature(tasks[0][1]).parameters

    out: dict[str, TaskFunction] = {}
    for i, (name, task) in enumerate(tasks):
        if task.pytask_meta.id_ is not None:
            id_ = f"{name}[{task.pytask_meta.id_}]"
        elif not parameters:
            id_ = f"{name}[{i}]"
        else:
            stringified_args = [
                _arg_value_to_id_component(
                    arg_name=parameter,
                    arg_value=task.pytask_meta.kwargs.get(parameter),
                    i=i,
                    id_func=None,
                )
                for parameter in parameters
            ]
            id_ = "-".join(stringified_args)
            id_ = f"{name}[{id_}]"

        if id_ in out:
            msg = (
                f"The task {name!r} with the id {id_!r} is duplicated. This can happen "
                "if you create the exact same tasks multiple times or passed the same "
                "the same id to multiple tasks via '@task(id=...)'."
            )
            raise ValueError(msg)
        out[id_] = task
    return out


def _arg_value_to_id_component(
    arg_name: str, arg_value: Any, i: int, id_func: Callable[..., Any] | None
) -> str:
    """Create id component from the name and value of the argument.

    First, transform the value of the argument with a user-defined function if given.
    Otherwise, take the original value. Then, if the value is a `bool`,
    `float`, `int`, or `str`, cast it to a string. Otherwise, define a
    placeholder value from the name of the argument and the iteration.

    Parameters
    ----------
    arg_name : str
        Name of the parametrized function argument.
    arg_value : Any
        Value of the argument.
    i : int
        The ith iteration of the parametrization.
    id_func : Union[Callable[..., Any], None]
        A callable which maps argument values to `bool`, `float`, `int`,
        or `str` or anything else. Any object with a different dtype than the first
        will be mapped to an auto-generated id component.

    Returns
    -------
    id_component : str
        A part of the final parametrized id.

    """
    id_component = id_func(arg_value) if id_func is not None else None
    if isinstance(id_component, (bool, float, int, str)):
        id_component = str(id_component)
    elif isinstance(arg_value, (bool, float, int, str)):
        id_component = str(arg_value)
    else:
        id_component = arg_name + str(i)
    return id_component
