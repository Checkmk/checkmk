#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The composition of the site import filter in sitecustomize.py."""

import importlib.util
import json
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

import pytest

from cmk.ccc.import_filter import FEATURE_FLAG_GROUP_PREFIX, LICENSE_OPTION_GROUP_PREFIX
from cmk.flags.config import flag_names

_FilesToBlock = Callable[[Path, Iterable[str]], frozenset[str]]

_SITECUSTOMIZE = Path(__file__).parent.parent / "sitecustomize.py"


@pytest.fixture(name="files_to_block_in_site")
def fixture_files_to_block_in_site(monkeypatch: pytest.MonkeyPatch) -> _FilesToBlock:
    # Load the file under another name: the test interpreter has its own sitecustomize.
    # Without OMD_ROOT, loading it installs nothing.
    monkeypatch.delenv("OMD_ROOT", raising=False)
    spec = importlib.util.spec_from_file_location("sitecustomize_under_test", _SITECUSTOMIZE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    files_to_block: _FilesToBlock = module.files_to_block_in_site
    return files_to_block


def _install_wheel(site_packages: Path, *, groups: Sequence[str]) -> str:
    """Install the metadata of a wheel ``cmk-x`` the way pip lays it out in ``site_packages``."""
    (dist_info := site_packages / "cmk_x-1.0.0.dist-info").mkdir(parents=True)
    (dist_info / "entry_points.txt").write_text(
        "".join(f"[{g}]\ncmk-x = cmk.x\n\n" for g in groups)
    )
    (dist_info / "RECORD").write_text("cmk/x.py,sha256=abc,123\n")
    return str(site_packages)


def test_a_wheel_of_a_disabled_license_option_is_blocked(
    files_to_block_in_site: _FilesToBlock, tmp_path: Path
) -> None:
    # Without a version, the site falls back to the Community edition, which has no bakery.
    wheels = _install_wheel(tmp_path / "lib", groups=[f"{LICENSE_OPTION_GROUP_PREFIX}bakery"])

    assert files_to_block_in_site(tmp_path, [wheels])


@pytest.mark.parametrize("flag", sorted(flag_names()))
def test_a_flagged_wheel_is_blocked_without_flag_file(
    files_to_block_in_site: _FilesToBlock, tmp_path: Path, flag: str
) -> None:
    wheels = _install_wheel(tmp_path / "lib", groups=[f"{FEATURE_FLAG_GROUP_PREFIX}{flag}"])

    assert files_to_block_in_site(tmp_path, [wheels])


@pytest.mark.parametrize("flag", sorted(flag_names()))
def test_a_flagged_wheel_is_open_once_the_site_switches_its_flag_on(
    files_to_block_in_site: _FilesToBlock, tmp_path: Path, flag: str
) -> None:
    (config_dir := tmp_path / "etc/check_mk").mkdir(parents=True)
    (config_dir / "feature_flags.json").write_text(json.dumps({flag: True}))
    wheels = _install_wheel(tmp_path / "lib", groups=[f"{FEATURE_FLAG_GROUP_PREFIX}{flag}"])

    assert not files_to_block_in_site(tmp_path, [wheels])
