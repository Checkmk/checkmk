#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Pytest setup shared by all system test suites: the plugins of
tests.testlib.system.pytest_helpers.suite and the site fixtures of its sites
and distributed modules. Suite specific setup lives in the suites' own
conftests.

non-free/nonfree_tests/system/conftest.py registers the same suite module for the
non-free suites. The site fixtures (`sites`, `distributed`) are registered here
only: the non-free suites bring their own sites.
"""

import pytest

from tests.testlib.pytest_helpers import registration
from tests.testlib.system.pytest_helpers import distributed, sites, suite


def pytest_addoption(pluginmanager: pytest.PytestPluginManager) -> None:
    registration.register_pytest_plugins(pluginmanager, suite, sites, distributed)
