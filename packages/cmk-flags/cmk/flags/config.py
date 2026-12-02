#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The feature flags: which ones exist, their state, and where it is stored.

A feature flag hides a feature, or the old behavior it replaces, during one stage of
its life cycle (see ``cmk.flags.descriptions``). Flags are persisted as JSON in
``$OMD_ROOT/etc/check_mk/feature_flags.json``.

:class:`ConfigurableFlags` declares the flags, one abstract property each. Every
view on the flags derives from it, so a flag that is missing in one of them
fails type checking and instantiation:

* :class:`FlagConfig` -- the state of the flags, as read from the file.
* ``cmk.flags.descriptions.FlagDescriptions`` -- what each flag gates and its removal ticket.

``sitecustomize.py`` reads the flags at the start of every site Python process,
so this module must stay cheap to import: no pydantic, only the standard library.
:mod:`cmk.ccc.fileio` is imported lazily: only :func:`write` needs it.
"""

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Final, Self

# important: keeps sitecustomize fast.
lazy from cmk.ccc.fileio import ObjectStore, TextSerializer

__all__ = [
    "CONFIG_FILENAME",
    "ConfigurableFlags",
    "FlagConfig",
    "STAGED_CONFIG_FILENAME",
    "dumps",
    "flag_names",
    "read",
    "site_config_file",
    "site_staged_config_file",
    "stored_flag_names",
    "write",
]

CONFIG_FILENAME: Final = "feature_flags.json"
# The flags changed in the GUI but not yet activated
STAGED_CONFIG_FILENAME: Final = "_pending_feature_flags.json"


class ConfigurableFlags[T](ABC):
    """The single source of truth for which flags exist.

    Declare a flag as an abstract property here, then implement it in every
    subclass. ``T`` is what a subclass holds per flag, so type checking also
    catches an implementation of the wrong type. The name is the key in
    ``feature_flags.json``, so renaming a flag drops its state (see
    ``packages/cmk-flags/docs/arch-comp-feature-flags.rst``). Flags are
    independent of each other (see the same document).
    """

    @property
    @abstractmethod
    def exp_ai_assistant(self) -> T: ...

    @property
    @abstractmethod
    def exp_prism_phase2(self) -> T: ...


@dataclass(frozen=True)
class FlagConfig(ConfigurableFlags[bool]):
    """The state of the flags. Every flag is off by default.

    Besides the configurable flags of :class:`ConfigurableFlags`, this class may
    hold derived flags, each the negation of exactly one configurable flag; there
    are no other derived flags. One gates an alternative wheel, or keeps the flag
    of a feature that became the default, as the negation of its fallback flag.
    Declare such a flag with ``field(init=False)`` and set it in
    ``__post_init__`` via ``object.__setattr__``, as the class is frozen. It is
    never stored, but :meth:`disabled` names it.
    """

    exp_ai_assistant: bool = False
    exp_prism_phase2: bool = False

    def disabled(self) -> frozenset[str]:
        """The names of all flags, derived ones included, that are not on."""
        return frozenset(f.name for f in fields(self) if not getattr(self, f.name))

    @classmethod
    def parse(cls, raw: object) -> Self:
        """The flags in ``raw``, the content of a config file.

        Only a literal ``true`` switches a flag on.
        Names of flags that do not exist (any more) are dropped.
        """
        if not isinstance(raw, dict):
            return cls()
        return cls(**{name: raw.get(name) is True for name in flag_names()})


def flag_names() -> frozenset[str]:
    """The names of the configurable flags."""
    return frozenset(ConfigurableFlags.__abstractmethods__)


def site_config_file(omd_root: Path) -> Path:
    """The file that holds the active flags of the site in ``omd_root``."""
    return omd_root / "etc/check_mk" / CONFIG_FILENAME


def site_staged_config_file(omd_root: Path) -> Path:
    """The file that holds the flags changed in the GUI but not activated yet."""
    return omd_root / "etc/check_mk" / STAGED_CONFIG_FILENAME


def read(path: Path) -> FlagConfig:
    """The flags stored in ``path``.

    A missing or broken file switches all configurable flags off; derived flags
    follow their configurable flag.
    """
    try:
        return FlagConfig.parse(json.loads(path.read_text()))
    except OSError, ValueError:
        return FlagConfig()


def stored_flag_names(path: Path) -> frozenset[str]:
    """The names stored in ``path``, whether they are declared or not.

    A missing or broken file stores none.
    """
    try:
        raw = json.loads(path.read_text())
    except OSError, ValueError:
        return frozenset()
    return frozenset(raw) if isinstance(raw, dict) else frozenset()


def dumps(config: FlagConfig) -> str:
    """The content of a config file that holds all declared flags of ``config``.

    For writers that cannot use :func:`write`, e.g. the system tests, which write
    the file of a site as its user. Keeps the file format in one place.
    """
    return (
        json.dumps({name: getattr(config, name) for name in sorted(flag_names())}, indent=2) + "\n"
    )


def write(config: FlagConfig, path: Path) -> None:
    """Store the flags in ``path``."""
    store = ObjectStore(path, serializer=TextSerializer())
    with store.locked():
        store.write_obj(dumps(config))
