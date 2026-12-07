#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The edition the site is licensed for, as a small file of its own.

The full verification response needs pydantic and cryptography to parse.
``sitecustomize.py`` decides on the license options at the start of every
site Python process, so it reads this summary instead. Keep this module
free of anything beyond the standard library and :mod:`cmk.ccc.fileio`.
The latter is imported lazily, so that it is only loaded once a file is read
or written.
"""

from enum import auto, Enum
from pathlib import Path

# important: keeps sitecustomize fast.
lazy from cmk.ccc.fileio import ObjectStore, TextSerializer

__all__ = ["CheckmkEdition", "read_licensed_edition", "write_licensed_edition"]


class CheckmkEdition(Enum):
    cee = auto()
    cce = auto()
    cme = auto()
    cse = auto()


def write_licensed_edition(path: Path, edition: CheckmkEdition) -> None:
    """Store ``edition`` in ``path``."""
    path.parent.mkdir(mode=0o770, parents=True, exist_ok=True)
    store = ObjectStore(path, serializer=TextSerializer())
    with store.locked():
        store.write_obj(edition.name + "\n")


def read_licensed_edition(path: Path) -> CheckmkEdition | None:
    """The edition stored in ``path``, or ``None`` if the file is missing or broken."""
    # No lock: writers replace the file atomically, so a reader never sees a
    # partial file. Locking would also create the file if it is missing, in
    # every site Python process.
    try:
        return CheckmkEdition[
            ObjectStore(path, serializer=TextSerializer()).read_obj(default="", debug=False).strip()
        ]
    except OSError, ValueError, KeyError, TypeError:
        return None
