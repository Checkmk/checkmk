#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Tests for cwz.cmk_up."""

import pytest

from cwz import cmk_up


def test_nightly_master_without_checkout_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """No spec and no defines.make: say so instead of matching no version at all."""
    monkeypatch.setattr(cmk_up, "_branch_version", lambda: None)
    with pytest.raises(cmk_up.PlaybookError, match=r"nightly-master.*spec: \"3\.0\""):
        cmk_up._load_versions({"nightly-master": {"alias": "master"}})  # noqa: SLF001


def test_nightly_master_takes_the_checkout_or_the_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    """The checkout's BRANCH_VERSION without a spec; an explicit spec always wins."""
    monkeypatch.setattr(cmk_up, "_branch_version", lambda: "3.1")
    load = cmk_up._load_versions  # noqa: SLF001
    assert load({"nightly-master": {}})["nightly-master"].spec == "3.1"
    pinned = load({"nightly-master": {"spec": "3.0"}})
    assert pinned["nightly-master"].spec == "3.0"


def test_version_prints_and_quits(capsys: pytest.CaptureFixture[str]) -> None:
    """--version exits 0 after printing the package version."""
    with pytest.raises(SystemExit) as exit_info:
        cmk_up.parse_args(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.startswith(f"cmk-up (cmk-werk-zeug) {cmk_up.package_version()}")
