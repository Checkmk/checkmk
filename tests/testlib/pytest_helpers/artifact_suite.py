#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The plugins of every artifact test suite, below tests/packaging/ and
non-free/nonfree_tests/packaging/.

pytest loads a conftest only for the tests below its own directory, so the
conftest of each tree registers this module.
"""

import pytest

from tests.testlib.pytest_helpers import diagnostics, faked_artifacts, registration, timeouts


def pytest_addoption(pluginmanager: pytest.PytestPluginManager) -> None:
    registration.register_pytest_plugins(pluginmanager, diagnostics, faked_artifacts, timeouts)
