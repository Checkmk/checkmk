#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Split the tests of a sharded Bazel target before pytest-random-order shuffles them.

rules_py's pytest main shards by position, after pytest-random-order has shuffled
the tests with a seed of its own in every shard, so the shards overlap and miss
tests. This plugin takes over: it shards the unshuffled collection and turns the
rules_py sharding into a no-op.

Bazel starts every shard, and the split happens before ``--test_filter`` (``-k``)
deselects tests, so a shard can be left without a test to run. pytest exits with
``NO_TESTS_COLLECTED`` then, which would fail the target although every selected
test passed. In a sharded run that exit status therefore counts as success.

Register from a conftest's `pytest_addoption` via `registration.register_pytest_plugins`.
"""

import os

import pytest


def _total_shards() -> int:
    return int(os.environ.get("TEST_TOTAL_SHARDS", "1"))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    total_shards = _total_shards()
    if total_shards <= 1:
        return
    items[:] = items[int(os.environ["TEST_SHARD_INDEX"]) :: total_shards]
    config.option.shard_id = 0
    config.option.num_shards = 1


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int | pytest.ExitCode) -> None:
    if exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED and _total_shards() > 1:
        session.exitstatus = pytest.ExitCode.OK
