"""Public observations of work in progress."""

from dataclasses import dataclass
from enum import Enum

from _pytask.stash import StashKey

PROGRESS_ROUTES: StashKey[set[str]] = StashKey()


class TaskExecutionStatus(Enum):
    PENDING = "pending"
    STAGING = "staging"
    SUBMITTED = "submitted"
    QUEUED = "queued"
    RUNNING = "running"
    RETRIEVING = "retrieving"
    CANCELLING = "cancelling"


@dataclass(frozen=True)
class TaskProgress:
    """Latest executor observation. Only the task report determines the outcome."""

    status: TaskExecutionStatus
    external_id: str | None = None
    detail: str | None = None
