from __future__ import annotations

from threading import Lock
from typing import Any
from typing import assert_type

import pytest

from pytask import Stash
from pytask import StashKey


def _check_types() -> None:
    count_key = StashKey[int]()
    names_key = StashKey[list[str]]()
    stash = Stash()
    stash[count_key] = 1
    stash[names_key] = ["a"]
    assert_type(stash[count_key], int)
    assert_type(stash.get(count_key, None), int | None)
    assert_type(stash.setdefault(count_key, 2), int)
    stash[count_key] = "wrong"  # ty: ignore[invalid-assignment]


def test_stash_supports_typed_mapping_operations() -> None:
    count_key = StashKey[int]()
    name_key = StashKey[str]()
    stash = Stash()

    assert len(stash) == 0
    assert count_key not in stash
    with pytest.raises(KeyError):
        _ = stash[count_key]

    stash[count_key] = 3
    stash[name_key] = "demo"
    assert stash[count_key] == 3
    assert stash.get(count_key, 0) == 3
    assert stash.get(StashKey[int](), 0) == 0
    assert count_key in stash
    assert len(stash) == 2

    assert stash.setdefault(count_key, 10) == 3
    new_key = StashKey[bool]()
    assert stash.setdefault(new_key, True) is True
    assert stash[new_key] is True

    del stash[count_key]
    assert count_key not in stash
    with pytest.raises(KeyError):
        del stash[count_key]


def test_stash_keys_use_identity_not_names() -> None:
    first = StashKey[int]()
    second = StashKey[int]()
    assert first is not second
    assert first != second

    stash = Stash()
    stash[first] = 1
    stash[second] = 2
    assert stash[first] == 1
    assert stash[second] == 2


def test_stash_preserves_opaque_process_local_objects() -> None:
    resource_key = StashKey[Any]()
    resource = Lock()
    stash = Stash()
    stash[resource_key] = resource
    assert stash[resource_key] is resource
