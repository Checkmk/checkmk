#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Locked, atomic reading and writing of files.

This is the part of :mod:`cmk.ccc.store` that only needs the standard library.
Use it directly where :mod:`cmk.ccc.store` is too heavy, for example in code
that runs on startup of every site Python process (see ``sitecustomize.py``).
"""

from ._file import (
    BytesSerializer,
    DimSerializer,
    FileIo,
    ObjectStore,
    PickleSerializer,
    RealIo,
    Serializer,
    TextSerializer,
)
from ._locks import (
    acquire_lock,
    cleanup_locks,
    have_lock,
    leave_locked_unless_exception,
    lock_checkmk_configuration,
    locked,
    release_all_locks,
    release_lock,
    try_acquire_lock,
    try_locked,
)

__all__ = [
    "BytesSerializer",
    "DimSerializer",
    "FileIo",
    "ObjectStore",
    "PickleSerializer",
    "RealIo",
    "Serializer",
    "TextSerializer",
    "acquire_lock",
    "cleanup_locks",
    "have_lock",
    "leave_locked_unless_exception",
    "lock_checkmk_configuration",
    "locked",
    "release_all_locks",
    "release_lock",
    "try_acquire_lock",
    "try_locked",
]
