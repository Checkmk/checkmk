#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import sys
from collections.abc import Sequence
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType

import pytest

from cmk.ccc.import_filter import (
    blocked_files,
    FEATURE_FLAG_GROUP_PREFIX,
    files_to_block,
    install,
    LICENSE_OPTION_GROUP_PREFIX,
)


def _install_wheel(
    site_packages: Path,
    *,
    license_options: Sequence[str] = (),
    flags: Sequence[str] = (),
    files: Sequence[str] | None = ("cmk/fake/mod.py",),
    name: str = "cmk_fake_package",
) -> None:
    """Install the metadata of a wheel the way pip lays it out in ``site_packages``."""
    (dist_info := site_packages / f"{name}-1.0.0.dist-info").mkdir(parents=True)
    groups = [f"{LICENSE_OPTION_GROUP_PREFIX}{o}" for o in license_options] + [
        f"{FEATURE_FLAG_GROUP_PREFIX}{f}" for f in flags
    ]
    if groups:
        (dist_info / "entry_points.txt").write_text(
            "".join(f"[{g}]\n{name} = cmk.fake\n\n" for g in groups)
        )
    if files is not None:
        (dist_info / "RECORD").write_text("".join(f"{f},sha256=abc,123\n" for f in files))


def _blocked(
    site_packages: Path,
    *,
    disabled_license_options: frozenset[str] = frozenset(),
    disabled_flags: frozenset[str] = frozenset(),
) -> bool:
    return bool(
        files_to_block(
            [str(site_packages)],
            disabled_license_options=disabled_license_options,
            disabled_flags=disabled_flags,
        )
    )


def test_untagged_distribution_is_not_blocked(tmp_path: Path) -> None:
    _install_wheel(tmp_path)

    assert not _blocked(
        tmp_path,
        disabled_license_options=frozenset({"bakery"}),
        disabled_flags=frozenset({"exp_x"}),
    )


def test_distribution_is_blocked_when_all_license_options_are_disabled(tmp_path: Path) -> None:
    _install_wheel(tmp_path, license_options=["bakery", "relay"])

    assert _blocked(tmp_path, disabled_license_options=frozenset({"bakery", "relay"}))


def test_distribution_is_open_when_any_license_option_is_not_disabled(tmp_path: Path) -> None:
    _install_wheel(tmp_path, license_options=["bakery", "relay"])

    assert not _blocked(tmp_path, disabled_license_options=frozenset({"bakery"}))


def test_unknown_license_option_does_not_block(tmp_path: Path) -> None:
    _install_wheel(tmp_path, license_options=["checkmk"])

    assert not _blocked(tmp_path, disabled_license_options=frozenset({"bakery"}))


def test_unknown_license_option_keeps_a_distribution_open(tmp_path: Path) -> None:
    _install_wheel(tmp_path, license_options=["bakery", "checkmk"])

    assert not _blocked(tmp_path, disabled_license_options=frozenset({"bakery"}))


def test_distribution_is_blocked_when_its_flag_is_disabled(tmp_path: Path) -> None:
    _install_wheel(tmp_path, flags=["exp_x"])

    assert _blocked(tmp_path, disabled_flags=frozenset({"exp_x"}))


def test_unknown_flag_does_not_block(tmp_path: Path) -> None:
    _install_wheel(tmp_path, flags=["exp_typo"])

    assert not _blocked(tmp_path, disabled_flags=frozenset({"exp_x"}))


def test_distribution_is_blocked_when_any_of_its_flags_is_disabled(tmp_path: Path) -> None:
    _install_wheel(tmp_path, flags=["exp_a", "exp_b"])

    assert _blocked(tmp_path, disabled_flags=frozenset({"exp_b"}))


def test_open_flag_does_not_open_an_unlicensed_distribution(tmp_path: Path) -> None:
    _install_wheel(tmp_path, license_options=["bakery"], flags=["exp_x"])

    assert _blocked(tmp_path, disabled_license_options=frozenset({"bakery"}))


def test_licensed_distribution_is_blocked_by_its_flag(tmp_path: Path) -> None:
    _install_wheel(tmp_path, license_options=["bakery"], flags=["exp_x"])

    assert _blocked(tmp_path, disabled_flags=frozenset({"exp_x"}))


def test_non_checkmk_distributions_are_never_blocked(tmp_path: Path) -> None:
    _install_wheel(tmp_path, flags=["exp_x"], name="requests")

    assert not _blocked(tmp_path, disabled_flags=frozenset({"exp_x"}))


def test_all_files_of_a_blocked_distribution_are_blocked(tmp_path: Path) -> None:
    _install_wheel(tmp_path, flags=["exp_x"], files=["cmk/x/__init__.py", "cmk/x/core.py"])

    result = files_to_block(
        [str(tmp_path)], disabled_license_options=frozenset(), disabled_flags={"exp_x"}
    )

    assert result == {str(tmp_path / "cmk/x/__init__.py"), str(tmp_path / "cmk/x/core.py")}


def test_distribution_without_record_is_tolerated(tmp_path: Path) -> None:
    _install_wheel(tmp_path, flags=["exp_x"], files=None, name="cmk_broken")
    _install_wheel(tmp_path, flags=["exp_x"], files=["cmk/good.py"], name="cmk_good")

    result = files_to_block(
        [str(tmp_path)], disabled_license_options=frozenset(), disabled_flags={"exp_x"}
    )

    assert result == {str(tmp_path / "cmk/good.py")}


def test_unreadable_search_paths_are_skipped(tmp_path: Path) -> None:
    _install_wheel(tmp_path / "site-packages", flags=["exp_x"], files=["cmk/x.py"])
    (archive := tmp_path / "python.zip").touch()

    result = files_to_block(
        [str(tmp_path / "missing"), str(archive), str(tmp_path / "site-packages")],
        disabled_license_options=frozenset(),
        disabled_flags={"exp_x"},
    )

    assert result == {str(tmp_path / "site-packages/cmk/x.py")}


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
