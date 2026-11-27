#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The experimental flags: which ones exist, their state, and where it is stored.

An experimental flag lets us merge unfinished work to the master and 2.5 branches
without exposing it to users. Flags are persisted as JSON in
``$OMD_ROOT/etc/check_mk/release_flag.json``.

:class:`ConfigurableFlags` declares the flags, one abstract property each. Every
view on the flags derives from it, so a flag that is missing in one of them
fails type checking and instantiation:

* :class:`FlagConfig` -- the state of the flags, as read from the file.
* ``cmk.flags.gui.descriptions.FlagDescriptions`` -- what the GUI shows.

``sitecustomize.py`` reads the flags at the start of every site Python process,
so this module must stay cheap to import: no pydantic, only the standard library
and modules that ``sitecustomize.py`` loads anyway (``cmk.ccc.store``).
"""

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Final, Self

from cmk.ccc import store

__all__ = [
    "CONFIG_FILENAME",
    "ConfigurableFlags",
    "FlagConfig",
    "STAGED_CONFIG_FILENAME",
    "flag_names",
    "read",
    "site_config_file",
    "write",
]

# Kept as "release_flag.json" (not "experimental_flag.json"): this filename is
# replicated verbatim to remote sites during activate_changes, and a mismatch
# between a central and a remote site running different versions raises a hard
# KeyError there. Renaming it requires a dual-registration alias spanning a
# major version boundary; see CMK-38694 / the 2026-09-09 revert of #22265.
CONFIG_FILENAME: Final = "release_flag.json"
# The flags changed in the GUI but not yet activated
STAGED_CONFIG_FILENAME: Final = "_pending_release_flag.json"


class ConfigurableFlags[T](ABC):
    """The single source of truth for which flags exist.

    Declare a flag as an abstract property here, then implement it in every
    subclass. ``T`` is what a subclass holds per flag, so type checking also
    catches an implementation of the wrong type. The name is part of the wire
    contract of ``release_flag.json`` (see ``packages/cmk-flags/README.md``).
    """

    @property
    @abstractmethod
    def exp_ai_assistant(self) -> T: ...


@dataclass(frozen=True)
class FlagConfig(ConfigurableFlags[bool]):
    """The state of the flags. Every flag is off by default.

    Besides the configurable flags of :class:`ConfigurableFlags`, this class may
    hold derived flags, e.g. the negation of another flag, so that a wheel can be
    gated by it. Declare such a flag with ``field(init=False)`` and set it in
    ``__post_init__`` via ``object.__setattr__``. It is never stored, but
    :meth:`disabled` names it.
    """

    exp_ai_assistant: bool = False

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


def read(path: Path) -> FlagConfig:
    """The flags stored in ``path``. A missing or broken file switches all flags off."""
    try:
        return FlagConfig.parse(json.loads(path.read_text()))
    except OSError, ValueError:
        return FlagConfig()


def write(config: FlagConfig, path: Path) -> None:
    """Store the flags in ``path``."""
    store.save_text_to_file(
        path,
        json.dumps({name: getattr(config, name) for name in sorted(flag_names())}, indent=2) + "\n",
    )
