#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""What an agent update costs the agent receiver, alone and with a fleet asking at once.

The integrated agent updater asks the receiver for its update status and downloads the
package through it; the Python updater did neither. A large environment updates in one
go, so the question is not what one request costs but what the receiver does when many
arrive together: how long each caller waits, and how much memory the receiver holds while
it serves them - it keeps every package it forwards in memory.

The requests come from one registered host, as many connections as the measurement has
requests. This is not a fleet of hosts: registration, certificates and the site are the
same for every request, so what the numbers describe is the receiver, not a site.

Run it::

    bazel test //packages/cmk-agent-receiver/cmk_agent_receiver_tests/performance \
        --test_output=all

With a package of the size the environment really hands out, and more rounds::

    bazel test //packages/cmk-agent-receiver/cmk_agent_receiver_tests/performance \
        --test_output=all --test_arg=--package-size-mib=12 --test_arg=--rounds=5
"""

from typing import Final

import pytest
from pytest_benchmark.fixture import BenchmarkFixture

from cmk.testlib.agent_receiver.performance.load import (
    check_open_files_limit,
    Load,
    LoadResult,
    run_load,
    tree_rss_bytes,
)
from cmk.testlib.agent_receiver.performance.registration import RegisteredAgent
from cmk.testlib.agent_receiver.performance.report import Measurement
from cmk.testlib.agent_receiver.runner import AgentReceiverRunner

#: The sizes the acceptance criteria of CMK-42427 ask for.
PARALLEL_REQUESTS: Final = (100, 1000)

STATUS_REQUEST: Final[dict[str, object]] = {
    "platform": "linux_deb",
    "installed_aghash": "fedcba9876543210",
}
DOWNLOAD_REQUEST: Final[dict[str, object]] = {
    "platform": "linux_deb",
    "aghash": "0123456789abcdef",
}


def _measure(
    *,
    name: str,
    endpoint: str,
    body: dict[str, object],
    parallel: int,
    benchmark: BenchmarkFixture,
    runner: AgentReceiverRunner,
    agent: RegisteredAgent,
    rounds: int,
    request_timeout: float,
    measurements: list[Measurement],
) -> LoadResult:
    """Time `rounds` batches of `parallel` requests, and keep the last batch for the table.

    One warmup batch runs first and is not timed: the first requests after a start pay for
    imports and caches in the receiver, which a fleet updating a running site does not.
    """
    check_open_files_limit(parallel, runner.pid)
    rss_baseline = tree_rss_bytes(runner.pid)
    load = Load(
        url=(
            f"{runner.base_url}/{runner.site.config.site_name}"
            f"/agent-receiver/agent_update/{endpoint}/{agent.uuid}"
        ),
        body=body,
        ssl_context=agent.ssl_context,
        parallel=parallel,
        timeout_seconds=request_timeout,
    )
    results: list[LoadResult] = []
    benchmark.pedantic(  # type: ignore[no-untyped-call]
        lambda: results.append(run_load(load, runner.pid, rss_baseline)),
        rounds=rounds,
        iterations=1,
        warmup_rounds=1,
    )
    measurements.append(Measurement(name=name, result=results[-1]))
    return results[-1]


@pytest.mark.usefixtures("track_system_resources")
def test_agent_update_status(
    benchmark: BenchmarkFixture,
    ar_runner: AgentReceiverRunner,
    registered_agent: RegisteredAgent,
    rounds: int,
    request_timeout: float,
    measurements: list[Measurement],
) -> None:
    """One status request, with nothing else going on"""
    result = _measure(
        name="status, one request",
        endpoint="status",
        body=STATUS_REQUEST,
        parallel=1,
        benchmark=benchmark,
        runner=ar_runner,
        agent=registered_agent,
        rounds=rounds,
        request_timeout=request_timeout,
        measurements=measurements,
    )

    assert result.failures == 0


@pytest.mark.usefixtures("track_system_resources")
def test_agent_update_download(
    benchmark: BenchmarkFixture,
    ar_runner: AgentReceiverRunner,
    registered_agent: RegisteredAgent,
    rounds: int,
    request_timeout: float,
    package_size_bytes: int,
    measurements: list[Measurement],
) -> None:
    """One package download, with nothing else going on"""
    result = _measure(
        name="download, one request",
        endpoint="agent",
        body=DOWNLOAD_REQUEST,
        parallel=1,
        benchmark=benchmark,
        runner=ar_runner,
        agent=registered_agent,
        rounds=rounds,
        request_timeout=request_timeout,
        measurements=measurements,
    )

    assert result.failures == 0
    assert result.bytes_received == package_size_bytes


@pytest.mark.parametrize("parallel", PARALLEL_REQUESTS)
@pytest.mark.usefixtures("track_system_resources")
def test_agent_update_status_in_parallel(
    parallel: int,
    benchmark: BenchmarkFixture,
    ar_runner: AgentReceiverRunner,
    registered_agent: RegisteredAgent,
    rounds: int,
    request_timeout: float,
    measurements: list[Measurement],
) -> None:
    """Status requests of a whole environment, all in flight at once"""
    result = _measure(
        name=f"status, {parallel} parallel",
        endpoint="status",
        body=STATUS_REQUEST,
        parallel=parallel,
        benchmark=benchmark,
        runner=ar_runner,
        agent=registered_agent,
        rounds=rounds,
        request_timeout=request_timeout,
        measurements=measurements,
    )

    assert result.failures == 0


@pytest.mark.parametrize("parallel", PARALLEL_REQUESTS)
@pytest.mark.usefixtures("track_system_resources")
def test_agent_update_download_in_parallel(
    parallel: int,
    benchmark: BenchmarkFixture,
    ar_runner: AgentReceiverRunner,
    registered_agent: RegisteredAgent,
    rounds: int,
    request_timeout: float,
    package_size_bytes: int,
    measurements: list[Measurement],
) -> None:
    """Package downloads of a whole environment, all in flight at once"""
    result = _measure(
        name=f"download, {parallel} parallel",
        endpoint="agent",
        body=DOWNLOAD_REQUEST,
        parallel=parallel,
        benchmark=benchmark,
        runner=ar_runner,
        agent=registered_agent,
        rounds=rounds,
        request_timeout=request_timeout,
        measurements=measurements,
    )

    assert result.failures == 0
    assert result.bytes_received == parallel * package_size_bytes
