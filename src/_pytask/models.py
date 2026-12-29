"""Contains code on models, containers and there like."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING
from typing import Any
from typing import NamedTuple
from typing import TypeAlias
from uuid import UUID
from uuid import uuid4

if TYPE_CHECKING:
    from pathlib import Path

    from _pytask.mark import Mark
    from _pytask.tree_util import PyTree


ParsedAfter: TypeAlias = str | list[UUID]
"""A parsed ``after`` expression or temporary IDs of preceding tasks."""


@dataclass
class CollectionMetadata:
    """A class for carrying metadata from functions to tasks.

    Attributes
    ----------
    after
        An expression or a list of temporary task IDs that identify tasks which need
        to be executed before this task can.
    id_
        An id for the task if it is part of a parametrization. Otherwise, an automatic
        id will be generated. See
        [this tutorial](../../tutorials/repeating_tasks_with_different_inputs.md) for
        more information.
    is_generator
        An indicator for whether a task generates other tasks or not.
    kwargs
        A dictionary containing keyword arguments which are passed to the task when it
        is executed.
    annotation_locals
        A shallow snapshot of definition-local bindings captured during decoration
        which helps evaluate deferred annotations later on. Values are shared, and
        the snapshot is released after task collection.
    markers
        A list of markers that are attached to the task.
    name
        Use it to override the name of the task that is, by default, the name of the
        callable.
    produces
        Definition of products to parse the function returns and store them. See
        [this how-to guide](../../how_to_guides/using_task_returns.md) for more
        information.
    """

    after: ParsedAfter = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)
    annotation_locals: dict[str, Any] | None = None
    is_generator: bool = False
    id_: str | None = None
    kwargs: dict[str, Any] = field(default_factory=dict)
    markers: list[Mark] = field(default_factory=list)
    name: str | None = None
    produces: PyTree[Any] | None = None
    _id: UUID = field(default_factory=uuid4)


class NodeInfo(NamedTuple):
    arg_name: str
    path: tuple[str | int, ...]
    task_path: Path | None
    task_name: str
    value: Any
