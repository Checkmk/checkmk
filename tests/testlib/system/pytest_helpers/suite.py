#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The plugins of every system test suite, below tests/system/ and non-free/nonfree_tests/system/.

System tests run against a Checkmk site (or container) under test. These plugins are
about that: which package is tested, how long a run may take, what to report when it
fails. pytest loads a conftest only for the tests below its own directory, so the
conftest of each tree registers this module.
"""

import pytest

from tests.testlib.pytest_helpers import (
    diagnostics,
    faked_artifacts,
    flake_reporter,
    registration,
    timeouts,
)
from tests.testlib.system.pytest_helpers import cmk_package, selection, sharding


def pytest_addoption(pluginmanager: pytest.PytestPluginManager) -> None:
    registration.register_pytest_plugins(
        pluginmanager,
        cmk_package,
        diagnostics,
        faked_artifacts,
        flake_reporter,
        selection,
        sharding,
        timeouts,
    )
