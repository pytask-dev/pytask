"""Contains custom exceptions."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from _pytask.config.schema import ValidationIssue


class PytaskError(Exception):
    """Base exception for pytask which should be inherited by all other exceptions."""


class NodeNotFoundError(PytaskError):
    """Exception for missing dependencies."""


class NodeNotCollectedError(PytaskError):
    """Exception for nodes which could not be collected."""


class NodeLoadError(PytaskError):
    """Exception for nodes whose value could not be loaded."""


class ConfigurationError(PytaskError):
    """Exception during the configuration."""

    def __init__(
        self,
        message: str,
        *,
        issues: Sequence[ValidationIssue] = (),
    ) -> None:
        super().__init__(message)
        self.issues = tuple(issues)


class CollectionError(PytaskError):
    """Exception during collection."""


class ResolvingDependenciesError(PytaskError):
    """Exception during resolving dependencies."""


class ExecutionError(PytaskError):
    """Exception during execution."""


class ExecutionStateUnknownError(ExecutionError):
    """An executor lost track of work that may still run.

    Raise on submission or complete the future with this exception when safe
    tracking is no longer possible. Include any external job identity in the
    message. The experimental scheduler stops admission regardless of the
    failure limit. Keep the future pending during transient outages.
    """


class ImportPathMismatchError(ImportError):
    """Exception for a cached module imported from a different path."""
