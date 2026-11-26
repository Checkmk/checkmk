#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Pytest setup shared by all system test suites: the plugins of
tests.testlib.system.pytest_helpers.suite, plus the site (and remote sites and
browser) the features share. Feature specific setup lives in the features' own
conftests.

non-free/nonfree_tests/system/conftest.py registers the same suite module for the
non-free suites, but not the site and browser fixtures: the non-free suites
bring their own sites.
"""

import pytest

from tests.testlib.playwright import fixtures as playwright_fixtures
from tests.testlib.playwright import plugin as playwright_plugin
from tests.testlib.pytest_helpers import registration
from tests.testlib.system.pytest_helpers import distributed, shared_fixtures, sites, suite


def pytest_addoption(pluginmanager: pytest.PytestPluginManager) -> None:
    registration.register_pytest_plugins(
        pluginmanager,
        suite,
        sites,
        distributed,
        shared_fixtures,
        playwright_plugin,
        playwright_fixtures,
    )
