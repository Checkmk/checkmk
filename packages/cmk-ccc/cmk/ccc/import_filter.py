#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Import filter that hides the files of gated Checkmk wheels.

A ``cmk-*`` wheel declares its gates as entry-point *groups*:

* ``cmk.license_options.<option>``: the wheel belongs to a license option.
* ``cmk.flags.<flag>``: the wheel is unfinished work behind a
  feature flag.

A wheel is blocked if all of its license options are disabled, *or* any of
its feature flags is disabled. Only gates known to be off block a wheel: a
name that is not among the disabled ones, such as a misspelled or removed
flag, never does.

This module only knows the convention. Which options and flags are disabled
is decided by the caller (``omd/packages/Python/sitecustomize.py``).
Since it runs at the start of every site Python process, it must only use
the standard library.

See ``packages/cmk-licensing/docs/arch-import-filter.rst``.
"""

import os
import sys
from collections.abc import Iterable, Sequence, Set
from dataclasses import dataclass
from functools import cached_property
from importlib.machinery import ModuleSpec
from importlib.metadata import Distribution
from types import ModuleType
from typing import Final, Protocol, Self

LICENSE_OPTION_GROUP_PREFIX: Final = "cmk.license_options."
FEATURE_FLAG_GROUP_PREFIX: Final = "cmk.flags."
_DISTRIBUTION_PREFIX: Final = "cmk-"


class FinderP(Protocol):
    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None: ...


@dataclass(frozen=True)
class _Gates:
    license_options: frozenset[str]
    feature_flags: frozenset[str]

    @classmethod
    def of(cls, dist: Distribution) -> Self:
        groups = {ep.group for ep in dist.entry_points}
        return cls(
            license_options=_suffixes(groups, LICENSE_OPTION_GROUP_PREFIX),
            feature_flags=_suffixes(groups, FEATURE_FLAG_GROUP_PREFIX),
        )

    def is_closed(self, *, disabled_license_options: Set[str], disabled_flags: Set[str]) -> bool:
        unlicensed = bool(self.license_options) and self.license_options <= disabled_license_options
        return unlicensed or not self.feature_flags.isdisjoint(disabled_flags)


def _suffixes(groups: Iterable[str], prefix: str) -> frozenset[str]:
    return frozenset(g.removeprefix(prefix) for g in groups if g.startswith(prefix))


def files_to_block(
    distributions: Iterable[Distribution],
    *,
    disabled_license_options: Set[str],
    disabled_flags: Set[str],
) -> frozenset[str]:
    """The files of all ``cmk-*`` distributions whose gates are closed."""
    return frozenset(
        str(file.locate())
        for dist in distributions
        if dist.name.startswith(_DISTRIBUTION_PREFIX)
        and _Gates.of(dist).is_closed(
            disabled_license_options=disabled_license_options, disabled_flags=disabled_flags
        )
        for file in (dist.files or ())
    )


def install(meta_path: Iterable[FinderP], blocked: Iterable[str]) -> list[FinderP]:
    """Wrap every finder so that it does not find modules located in ``blocked``.

    Use it as ``sys.meta_path[:] = install(sys.meta_path, ...)``.
    """
    block_list = _BlockList(frozenset(blocked))
    return [_FilterFinder(finder, block_list) for finder in meta_path]


def blocked_files() -> frozenset[str]:
    """Realpath-normalized files hidden by the filter installed in ``sys.meta_path``.

    For code that discovers files on disk instead of importing them (e.g. man pages).
    Empty if no filter is installed, consistent with what is importable.
    """
    for finder in sys.meta_path:
        if isinstance(finder, _FilterFinder):
            return finder.block_list.real_paths
    return frozenset()


@dataclass(frozen=True)
class _BlockList:
    origins: frozenset[str]

    @cached_property
    def real_paths(self) -> frozenset[str]:
        return frozenset(os.path.realpath(p) for p in self.origins)


class _FilterFinder:
    """Meta path finder that wraps another one and filters out modules based on their origin."""

    def __init__(self, wrapped: FinderP, block_list: _BlockList) -> None:
        self._wrapped = wrapped
        self.block_list: Final = block_list
        # It is not enough to implement `find_spec`.
        # While that is the documented interface,
        # implementing just that will break `importlib.metadata.version` (for instance).
        if hasattr(wrapped, "find_distributions"):
            self.find_distributions = wrapped.find_distributions

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        if (spec := self._wrapped.find_spec(fullname, path, target)) is None:
            return None
        if spec.origin is None:
            # We don't block namespace packages. Namespaces can originate from more
            # than one package (e.g. `cmk.plugins`), and they don't contain actual
            # functionality. Only block once we're down to loading an actual file.
            return spec
        if spec.origin in self.block_list.origins:
            return None  # note: raising here would fail during plugin discovery.
        return spec
