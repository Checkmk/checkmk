#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Options and markers that narrow down which tests of a suite run, and how.

Register from a conftest's `pytest_addoption` via
`tests.testlib.pytest_helpers.registration.register_pytest_plugins`.
"""

from collections.abc import Collection
from typing import Final, Literal

import pytest

type SystemSuite = Literal["singlesite", "multisite", "gui"]
SYSTEM_SUITES: Final[tuple[SystemSuite, ...]] = ("singlesite", "multisite", "gui")

# The fixtures a test's suite is told by, see system_suite().
BROWSER_FIXTURE: Final = "playwright"  # from pytest-playwright
DISTRIBUTED_FIXTURE: Final = "distributed_environment"


def system_suite(fixturenames: Collection[str]) -> SystemSuite:
    """The run_tests.sh system test suite a test belongs to, told by the fixtures it uses.

    Tests that drive a browser are "gui", even in a distributed setup. Of the
    others, those that need remote sites are "multisite", all the rest are
    "singlesite". Pass the transitive fixture closure (`item.fixturenames`).
    """
    if BROWSER_FIXTURE in fixturenames:
        return "gui"
    if DISTRIBUTED_FIXTURE in fixturenames:
        return "multisite"
    return "singlesite"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--no-skip",
        action="store_true",
        default=False,
        help="Disable any skip or skipif markers.",
    )
    parser.addoption(
        "--system-suite",
        action="append",
        choices=SYSTEM_SUITES,
        default=None,
        help=(
            "Select only the tests of this system suite (repeatable), told by the "
            "fixtures they use: 'gui' uses a browser, 'multisite' a distributed "
            "environment, 'singlesite' neither. Without it, all tests are selected."
        ),
    )
    parser.addoption(
        "--limit",
        action="store",
        default=None,
        type=int,
        help="Select only the first N tests from the collection list.",
    )
    parser.addoption(
        "--medium-chain",
        action="store_true",
        default=False,
        help=(
            "Mark this run as part of the gated medium chain, which skips tests "
            "carrying skip_if_medium_chain. A plain option and not a '-m' filter "
            "on purpose: the make targets in run_tests.sh set their own '-m' after "
            "TEST_FILTER, and pytest lets the last '-m' win."
        ),
    )
    parser.addoption(
        "--dry-run",
        action="store_true",
        default=False,
        help="Simulate test execution. XFail all tests that would be executed.",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "medium_test_chain: marks tests as part of the medium-test-chain CI job",
    )
    config.addinivalue_line(
        "markers",
        "skip_if_medium_chain: skip test when --medium-chain is set. For tests "
        "that cannot work pre-submit, not for tests that merely fail",
    )


@pytest.hookimpl(tryfirst=True)  # the limit applies to the collection, before any sharding
def pytest_collection_modifyitems(items: list[pytest.Function], config: pytest.Config) -> None:
    if suites := config.getoption("--system-suite"):
        selected: list[pytest.Function] = []
        deselected: list[pytest.Function] = []
        for item in items:
            (selected if system_suite(item.fixturenames) in suites else deselected).append(item)
        if deselected:
            config.hook.pytest_deselected(items=deselected)
        items[:] = selected
    items[:] = items[0 : config.getoption("--limit")]
    if config.getoption("--no-skip"):
        for item in items:
            item.own_markers = [_ for _ in item.own_markers if _.name not in ("skip", "skipif")]


@pytest.hookimpl  # plain, like pytest's runner: anything later would run the fixtures first
def pytest_runtest_setup(item: pytest.Item) -> None:
    if item.config.getoption("--dry-run"):
        pytest.xfail("*** DRY-RUN ***")

    if item.get_closest_marker("skip_if_medium_chain") and item.config.getoption("--medium-chain"):
        pytest.skip(f"{item.nodeid}: Not reachable in the gated medium chain!")
