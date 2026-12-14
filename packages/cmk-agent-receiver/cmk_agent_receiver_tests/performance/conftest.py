#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""One agent receiver, one site that answers at once, one host registered to call it.

The receiver runs as the real Gunicorn process with the worker a site starts, because the
measurement is about that process: its memory, and how it serves requests that arrive
together. Behind it answers the stub of
:mod:`cmk.testlib.agent_receiver.performance.site_stub`, so the numbers describe the
receiver rather than a site.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from cmk.testlib.agent_receiver.builder import AgentReceiverConfigBuilder, AgentReceiverSite
from cmk.testlib.agent_receiver.performance.registration import register_agent, RegisteredAgent
from cmk.testlib.agent_receiver.performance.report import Measurement, report_lines
from cmk.testlib.agent_receiver.performance.site_stub import agent_package, SiteStub
from cmk.testlib.agent_receiver.runner import AgentReceiverRunner
from tests.performance.sysmon import track_resources

SITE_NAME: Final = "perftest"
HOST_NAME: Final = "perf-host"

#: The measurements of the run, for the table printed at the end of it.
_MEASUREMENTS: list[Measurement] = []


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("agent update performance")
    group.addoption(
        "--package-size-mib",
        action="store",
        type=float,
        default=2.0,
        help=(
            "Size of the agent package the site hands out. The receiver holds every package "
            "it forwards in memory, so this times the number of parallel downloads is what "
            "the measurement asks of the machine."
        ),
    )
    group.addoption(
        "--rounds",
        action="store",
        type=int,
        default=3,
        help="How often each measurement is repeated. The benchmark reports their mean.",
    )
    group.addoption(
        "--request-timeout",
        action="store",
        type=float,
        default=300.0,
        help=(
            "Seconds a single request may take before it counts as unanswered. The default is "
            "the timeout of the agent controller, which is when a real caller gives up."
        ),
    )


@pytest.fixture(name="measurements", scope="session")
def fixture_measurements() -> list[Measurement]:
    return _MEASUREMENTS


@pytest.fixture(name="package_size_bytes")
def fixture_package_size_bytes(pytestconfig: pytest.Config) -> int:
    return int(float(pytestconfig.getoption("package_size_mib")) * 1024 * 1024)


@pytest.fixture(name="rounds")
def fixture_rounds(pytestconfig: pytest.Config) -> int:
    return int(pytestconfig.getoption("rounds"))


@pytest.fixture(name="request_timeout")
def fixture_request_timeout(pytestconfig: pytest.Config) -> float:
    return float(pytestconfig.getoption("request_timeout"))


@pytest.fixture(name="site_stub")
def fixture_site_stub(package_size_bytes: int) -> Iterator[SiteStub]:
    stub = SiteStub(agent_package(package_size_bytes))
    stub.start()
    try:
        yield stub
    finally:
        stub.stop()


@pytest.fixture(name="ar_site")
def fixture_ar_site(site_stub: SiteStub, tmp_path: Path) -> AgentReceiverSite:
    return AgentReceiverConfigBuilder(
        omd_root=tmp_path / SITE_NAME,
        site_name=SITE_NAME,
        apache_address="127.0.0.1",
        apache_port=site_stub.port,
        edition="ultimate",
    ).build()


@pytest.fixture(name="ar_runner")
def fixture_ar_runner(ar_site: AgentReceiverSite) -> Iterator[AgentReceiverRunner]:
    runner = AgentReceiverRunner(ar_site)
    with runner.running():
        runner.wait_for_running()
        yield runner


@pytest.fixture(name="registered_agent")
def fixture_registered_agent(ar_site: AgentReceiverSite, tmp_path: Path) -> RegisteredAgent:
    return register_agent(ar_site, HOST_NAME, tmp_path)


@pytest.fixture(name="track_system_resources")
def fixture_track_system_resources(request: pytest.FixtureRequest) -> Iterator[None]:
    """Sample the machine's resource usage while the test runs.

    The upload stores a benchmark only together with these samples, under the test's name.
    """
    with track_resources(request.node.name):
        yield


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if lines := report_lines(_MEASUREMENTS):
        terminalreporter.write_sep("=", "agent updates through the agent receiver")
        for line in lines:
            terminalreporter.write_line(line)
