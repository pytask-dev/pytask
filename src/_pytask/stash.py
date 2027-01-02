"""A typed process-local stash for plugin state."""

from __future__ import annotations

from typing import Any
from typing import Generic
from typing import TypeVar
from typing import cast

__all__ = ["Stash", "StashKey"]

T = TypeVar("T")
D = TypeVar("D")


class StashKey(Generic[T]):
    """Identity key for one value in a :class:`Stash`.

    Create keys at module level so all hooks, plugins and tasks in one process share
    the same key object. Keys are process-local: do not serialize them or objects
    containing them and expect the same key identity in another process.
    """

    __slots__ = ()


class Stash:
    """A typed heterogeneous mutable mapping for process-local plugin state.

    A stash is not a dictionary of user configuration. It is intended for run-scoped
    state such as cached lookup tables, open resources or derived runtime objects. It
    is not serialized to workers and its keys rely on object identity, which does not
    survive pickle, cloudpickle or deepcopy.

    Keys are created once at module level with :class:`StashKey`; values are looked up
    with the key's static type.
    """

    __slots__ = ("_storage",)

    def __init__(self) -> None:
        self._storage: dict[StashKey[Any], object] = {}

    def __setitem__(self, key: StashKey[T], value: T) -> None:
        """Store a value under a stash key."""
        self._storage[key] = value

    def __getitem__(self, key: StashKey[T]) -> T:
        """Return the value for a stash key."""
        return cast("T", self._storage[key])

    def get(self, key: StashKey[T], default: D) -> T | D:
        """Return the value for a key or a default when the key is absent."""
        try:
            return self[key]
        except KeyError:
            return default

    def setdefault(self, key: StashKey[T], default: T) -> T:
        """Return an existing value or store and return a default."""
        try:
            return self[key]
        except KeyError:
            self[key] = default
            return default

    def __delitem__(self, key: StashKey[T]) -> None:
        """Remove the value stored under a stash key."""
        del self._storage[key]

    def __contains__(self, key: StashKey[T]) -> bool:
        """Return whether a value is stored under a stash key."""
        return key in self._storage

    def __len__(self) -> int:
        """Return the number of stored values."""
        return len(self._storage)
