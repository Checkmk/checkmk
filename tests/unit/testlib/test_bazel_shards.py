#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Unit tests for :mod:`tests.testlib.pytest_helpers.bazel_shards`.

Each test runs a pytest session of its own (``pytester``) per shard, with a
different pytest-random-order seed in every shard and rules_py's ShardPlugin
loaded with the shard options, as rules_py's pytest main does under Bazel.
"""

from dataclasses import dataclass

import pytest
from pytest_shard import ShardPlugin

from tests.testlib.pytest_helpers import bazel_shards

pytest_plugins = ["pytester"]

_TEST_COUNT = 23


@dataclass(frozen=True)
class _ShardRun:
    exit_code: int | pytest.ExitCode | None
    executed: list[str]


def _run_shard(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    total: int,
    index: int,
    *args: str,
) -> _ShardRun:
    monkeypatch.setenv("TEST_TOTAL_SHARDS", str(total))
    monkeypatch.setenv("TEST_SHARD_INDEX", str(index))
    shard_args = [f"--shard-id={index}", f"--num-shards={total}"] if total > 1 else []
    reprec = pytester.inline_run(
        "--random-order-bucket=global",
        f"--random-order-seed={1000 + index}",
        *shard_args,
        *args,
        plugins=[ShardPlugin(), bazel_shards],
    )
    return _ShardRun(
        exit_code=reprec.ret,
        executed=[
            report.nodeid
            for report in reprec.getreports("pytest_runtest_logreport")
            if report.when == "call"
        ],
    )


@pytest.fixture(name="suite")
def fixture_suite(pytester: pytest.Pytester) -> list[str]:
    pytester.makepyfile(
        **{
            f"test_module_{module}": "\n".join(
                f"def test_{case}() -> None: pass" for case in range(_TEST_COUNT)
            )
            for module in range(3)
        }
    )
    return sorted(
        f"test_module_{module}.py::test_{case}"
        for module in range(3)
        for case in range(_TEST_COUNT)
    )


@pytest.mark.parametrize("total", [pytest.param(2, id="two"), pytest.param(4, id="four")])
def test_every_test_runs_in_exactly_one_shard(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, suite: list[str], total: int
) -> None:
    executed = [
        nodeid
        for index in range(total)
        for nodeid in _run_shard(pytester, monkeypatch, total, index).executed
    ]

    assert sorted(executed) == suite


def test_an_unsharded_run_runs_every_test(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, suite: list[str]
) -> None:
    assert sorted(_run_shard(pytester, monkeypatch, 1, 0).executed) == suite


@pytest.mark.usefixtures("suite")
def test_a_filtered_sharded_run_passes_in_every_shard(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = [
        _run_shard(pytester, monkeypatch, 3, index, "-k", "test_module_1 and test_7")
        for index in range(3)
    ]

    assert [run.exit_code for run in runs] == [pytest.ExitCode.OK] * 3
    assert [nodeid for run in runs for nodeid in run.executed] == ["test_module_1.py::test_7"]
