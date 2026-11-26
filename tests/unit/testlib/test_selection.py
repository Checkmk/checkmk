#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Unit tests for the system suite classification in
:mod:`tests.testlib.system.pytest_helpers.selection`.

A wrong classification does not fail loudly, it silently moves a test into a
run_tests.sh target that does not set up what the test needs, or out of all of
them.
"""

import pytest

from tests.testlib.system.pytest_helpers.selection import system_suite


def test_browser_test_is_gui_even_in_a_distributed_setup() -> None:
    fixturenames = ["site", "distributed_environment", "remote_site_1", "playwright", "cmk_page"]

    suite = system_suite(fixturenames)

    assert suite == "gui"


def test_distributed_test_is_multisite() -> None:
    fixturenames = ["site", "ensure_cron", "distributed_environment", "remote_site_1"]

    suite = system_suite(fixturenames)

    assert suite == "multisite"


@pytest.mark.parametrize("fixturenames", [["site", "web"], []])
def test_other_tests_are_singlesite(fixturenames: list[str]) -> None:
    suite = system_suite(fixturenames)

    assert suite == "singlesite"
