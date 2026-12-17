"""Contains custom exceptions."""

from __future__ import annotations


class PytaskError(Exception):
    """Base exception for pytask which should be inherited by all other exceptions."""


class NodeNotFoundError(PytaskError):
    """Exception for missing dependencies."""

    missing_input: str | None = None


class NodeNotCollectedError(PytaskError):
    """Exception for nodes which could not be collected."""


class NodeLoadError(PytaskError):
    """Exception for nodes whose value could not be loaded."""


class ConfigurationError(PytaskError):
    """Exception during the configuration."""


class CollectionError(PytaskError):
    """Exception during collection."""


class ResolvingDependenciesError(PytaskError):
    """Exception during resolving dependencies."""


class ExecutionError(PytaskError):
    """Exception during execution."""


class ImportPathMismatchError(ImportError):
    """Exception for a cached module imported from a different path."""
