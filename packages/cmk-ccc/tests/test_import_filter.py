#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import sys
from collections.abc import Sequence
from importlib.machinery import ModuleSpec
from importlib.metadata import EntryPoint, EntryPoints, PackagePath, PathDistribution
from pathlib import Path
from types import ModuleType
from typing import override

import pytest

from cmk.ccc.import_filter import (
    blocked_files,
    FEATURE_FLAG_GROUP_PREFIX,
    files_to_block,
    install,
    LICENSE_OPTION_GROUP_PREFIX,
)


class _FakeDistribution(PathDistribution):
    def __init__(
        self,
        *,
        license_options: Sequence[str] = (),
        flags: Sequence[str] = (),
        files: Sequence[str] | None = ("/site/pkg/mod.py",),
        name: str = "cmk-fake-package",
    ) -> None:
        self._entry_points = EntryPoints(
            [
                EntryPoint(name="name", value="value", group=f"{LICENSE_OPTION_GROUP_PREFIX}{o}")
                for o in license_options
            ]
            + [
                EntryPoint(name="name", value="value", group=f"{FEATURE_FLAG_GROUP_PREFIX}{f}")
                for f in flags
            ]
        )
        self._files = None if files is None else [PackagePath(p) for p in files]
        self._name = name
        self._path = Path(f"/{name}-1.0.0.dist-info")
        for f in self._files or []:
            f.dist = self

    @property
    @override
    def entry_points(self) -> EntryPoints:
        return self._entry_points

    @property
    @override
    def files(self) -> list[PackagePath] | None:
        return self._files

    @property
    @override
    def name(self) -> str:
        return self._name


class _StaticFinder:
    def __init__(self, *origins: str | None) -> None:
        self._specs = {
            f"mod{i}": ModuleSpec(f"mod{i}", None, origin=origin)
            for i, origin in enumerate(origins)
        }

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        del path, target
        return self._specs.get(fullname)


def _blocked(
    dist: _FakeDistribution,
    *,
    disabled_license_options: frozenset[str] = frozenset(),
    disabled_flags: frozenset[str] = frozenset(),
) -> bool:
    return bool(
        files_to_block(
            [dist],
            disabled_license_options=disabled_license_options,
            disabled_flags=disabled_flags,
        )
    )


def test_untagged_distribution_is_not_blocked() -> None:
    assert not _blocked(
        _FakeDistribution(),
        disabled_license_options=frozenset({"bakery"}),
        disabled_flags=frozenset({"exp_x"}),
    )


def test_distribution_is_blocked_when_all_license_options_are_disabled() -> None:
    dist = _FakeDistribution(license_options=["bakery", "relay"])

    assert _blocked(dist, disabled_license_options=frozenset({"bakery", "relay"}))


def test_distribution_is_open_when_any_license_option_is_not_disabled() -> None:
    dist = _FakeDistribution(license_options=["bakery", "relay"])

    assert not _blocked(dist, disabled_license_options=frozenset({"bakery"}))


def test_unknown_license_option_does_not_block() -> None:
    dist = _FakeDistribution(license_options=["checkmk"])

    assert not _blocked(dist, disabled_license_options=frozenset({"bakery"}))


def test_unknown_license_option_keeps_a_distribution_open() -> None:
    dist = _FakeDistribution(license_options=["bakery", "checkmk"])

    assert not _blocked(dist, disabled_license_options=frozenset({"bakery"}))


def test_distribution_is_blocked_when_its_flag_is_disabled() -> None:
    dist = _FakeDistribution(flags=["exp_x"])

    assert _blocked(dist, disabled_flags=frozenset({"exp_x"}))


def test_unknown_flag_does_not_block() -> None:
    dist = _FakeDistribution(flags=["exp_typo"])

    assert not _blocked(dist, disabled_flags=frozenset({"exp_x"}))


def test_distribution_is_blocked_when_any_of_its_flags_is_disabled() -> None:
    dist = _FakeDistribution(flags=["exp_a", "exp_b"])

    assert _blocked(dist, disabled_flags=frozenset({"exp_b"}))


def test_open_flag_does_not_open_an_unlicensed_distribution() -> None:
    dist = _FakeDistribution(license_options=["bakery"], flags=["exp_x"])

    assert _blocked(dist, disabled_license_options=frozenset({"bakery"}))


def test_licensed_distribution_is_blocked_by_its_flag() -> None:
    dist = _FakeDistribution(license_options=["bakery"], flags=["exp_x"])

    assert _blocked(dist, disabled_flags=frozenset({"exp_x"}))


def test_non_checkmk_distributions_are_never_blocked() -> None:
    dist = _FakeDistribution(flags=["exp_x"], name="requests")

    assert not _blocked(dist, disabled_flags=frozenset({"exp_x"}))


def test_all_files_of_a_blocked_distribution_are_blocked() -> None:
    dist = _FakeDistribution(flags=["exp_x"], files=["/site/x/__init__.py", "/site/x/core.py"])

    result = files_to_block([dist], disabled_license_options=frozenset(), disabled_flags={"exp_x"})

    assert result == {"/site/x/__init__.py", "/site/x/core.py"}


def test_distribution_without_record_is_tolerated() -> None:
    dists = [
        _FakeDistribution(flags=["exp_x"], files=None),
        _FakeDistribution(flags=["exp_x"], files=["/site/good.py"]),
    ]

    result = files_to_block(dists, disabled_license_options=frozenset(), disabled_flags={"exp_x"})

    assert result == {"/site/good.py"}


def test_installed_filter_hides_blocked_modules() -> None:
    (finder,) = install([_StaticFinder("/site/open.py", "/site/blocked.py")], {"/site/blocked.py"})

    assert finder.find_spec("mod1", None) is None


def test_installed_filter_finds_open_modules() -> None:
    (finder,) = install([_StaticFinder("/site/open.py", "/site/blocked.py")], {"/site/blocked.py"})

    assert finder.find_spec("mod0", None) is not None


def test_every_installed_finder_hides_every_blocked_module() -> None:
    wrapped_finders = install(
        [
            _StaticFinder("/site/a/open.py", "/site/a/blocked.py", "/site/a/also_blocked.py"),
            _StaticFinder("/site/b/blocked.py", "/site/b/open.py"),
        ],
        {"/site/a/blocked.py", "/site/a/also_blocked.py", "/site/b/blocked.py"},
    )

    assert [
        [wrapped.find_spec(name, None) is not None for name in ("mod0", "mod1", "mod2")]
        for wrapped in wrapped_finders
    ] == [[True, False, False], [False, True, False]]


def test_installed_filter_passes_namespace_packages() -> None:
    (finder,) = install([_StaticFinder(None)], {"/site/blocked.py"})

    assert finder.find_spec("mod0", None) is not None


def test_blocked_files_are_empty_without_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "meta_path", [_StaticFinder()])

    assert blocked_files() == frozenset()


def test_blocked_files_reports_the_installed_filter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "real.py").touch()
    (tmp_path / "link.py").symlink_to(tmp_path / "real.py")
    monkeypatch.setattr(sys, "meta_path", install([_StaticFinder()], {str(tmp_path / "link.py")}))

    assert blocked_files() == {str(tmp_path / "real.py")}
