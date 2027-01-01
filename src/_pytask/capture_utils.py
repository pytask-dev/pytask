"""A module for enums shared across the codebase."""

from __future__ import annotations

import enum

from _pytask.stash import StashKey

SHARED_CAPTURE: StashKey[bool] = StashKey()


class ShowCapture(enum.Enum):
    NO = "no"
    STDOUT = "stdout"
    STDERR = "stderr"
    LOG = "log"
    ALL = "all"


class CaptureMethod(enum.Enum):
    FD = "fd"
    NO = "no"
    SYS = "sys"
    TEE_SYS = "tee-sys"
