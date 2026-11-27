#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The composition of the site import filter in sitecustomize.py."""

import importlib.util
import json
from collections.abc import Callable, Iterable, Sequence
from importlib.metadata import Distribution, EntryPoint, EntryPoints, PackagePath, PathDistribution
from pathlib import Path
from typing import override

import pytest

from cmk.ccc.import_filter import FEATURE_FLAG_GROUP_PREFIX, LICENSE_OPTION_GROUP_PREFIX
from cmk.flags.config import flag_names

_FilesToBlock = Callable[[Path, Iterable[Distribution]], frozenset[str]]


@pytest.fixture(name="files_to_block_in_site")
def fixture_files_to_block_in_site(monkeypatch: pytest.MonkeyPatch) -> _FilesToBlock:
    # Load the file under another name: the test interpreter has its own sitecustomize.
    # Without OMD_ROOT, loading it installs nothing.
    monkeypatch.delenv("OMD_ROOT", raising=False)
    spec = importlib.util.spec_from_file_location(
        "sitecustomize_under_test", Path(__file__).parent.parent / "sitecustomize.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    files_to_block: _FilesToBlock = module.files_to_block_in_site
    return files_to_block


class _Wheel(PathDistribution):
    def __init__(self, *, groups: Sequence[str]) -> None:
        self._groups = groups
        self._path = Path("/cmk_x-1.0.0.dist-info")
        self._file = PackagePath("/site/cmk/x.py")
        self._file.dist = self

    @property
    @override
    def name(self) -> str:
        return "cmk-x"

    @property
    @override
    def entry_points(self) -> EntryPoints:
        return EntryPoints(EntryPoint(name="x", value="cmk.x", group=g) for g in self._groups)

    @property
    @override
    def files(self) -> list[PackagePath]:
        return [self._file]


def test_a_wheel_of_a_disabled_license_option_is_blocked(
    files_to_block_in_site: _FilesToBlock, tmp_path: Path
) -> None:
    # Without a version, the site falls back to the Community edition, which has no bakery.
    wheel = _Wheel(groups=[f"{LICENSE_OPTION_GROUP_PREFIX}bakery"])

    assert files_to_block_in_site(tmp_path, [wheel])


@pytest.mark.parametrize("flag", sorted(flag_names()))
def test_a_flagged_wheel_is_blocked_without_flag_file(
    files_to_block_in_site: _FilesToBlock, tmp_path: Path, flag: str
) -> None:
    wheel = _Wheel(groups=[f"{FEATURE_FLAG_GROUP_PREFIX}{flag}"])

    assert files_to_block_in_site(tmp_path, [wheel])


@pytest.mark.parametrize("flag", sorted(flag_names()))
def test_a_flagged_wheel_is_open_once_the_site_switches_its_flag_on(
    files_to_block_in_site: _FilesToBlock, tmp_path: Path, flag: str
) -> None:
    (config_dir := tmp_path / "etc/check_mk").mkdir(parents=True)
    (config_dir / "feature_flags.json").write_text(json.dumps({flag: True}))
    wheel = _Wheel(groups=[f"{FEATURE_FLAG_GROUP_PREFIX}{flag}"])

    assert not files_to_block_in_site(tmp_path, [wheel])
