#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from cmk.ccc.version import Edition
from tests.testlib.common.version import CMKEdition
from tests.testlib.system.edition_setup import edition_setup


def _nonfree_tests_modules() -> list[str]:
    return [n for n in sys.modules if n.partition(".")[0] == "nonfree_tests"]


@pytest.fixture(name="without_nonfree_tests")
def fixture_without_nonfree_tests(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """As in a checkout without non-free/: no import root holds the package nonfree_tests."""
    monkeypatch.setattr(sys, "path", [p for p in sys.path if not Path(p, "nonfree_tests").is_dir()])
    for name in _nonfree_tests_modules():
        monkeypatch.delitem(sys.modules, name)
    yield
    for name in _nonfree_tests_modules():  # the ones the test imported itself
        del sys.modules[name]


@pytest.mark.usefixtures("without_nonfree_tests")
@pytest.mark.parametrize("edition", [Edition.COMMUNITY, Edition.PRO])
def test_edition_without_setup_module_prepares_nothing(edition: Edition, tmp_path: Path) -> None:
    setup = edition_setup(CMKEdition(edition))

    setup.prepare_host(tmp_path)

    assert not any(tmp_path.iterdir())


@pytest.mark.usefixtures("without_nonfree_tests")
def test_cloud_edition_without_setup_module_is_an_error() -> None:
    with pytest.raises(RuntimeError, match="The cloud edition needs"):
        edition_setup(CMKEdition(Edition.CLOUD))


@pytest.mark.usefixtures("without_nonfree_tests")
def test_missing_import_in_a_setup_module_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup_module = tmp_path / "nonfree_tests/testlib/system/edition_setups/pro.py"
    setup_module.parent.mkdir(parents=True)
    setup_module.write_text("import does_not_exist\n")
    # Like the fixture, so that undoing both restores the original sys.path.
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    importlib.invalidate_caches()

    with pytest.raises(ModuleNotFoundError, match="does_not_exist"):
        edition_setup(CMKEdition(Edition.PRO))
