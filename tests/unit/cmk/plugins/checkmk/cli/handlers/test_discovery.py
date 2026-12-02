#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence
from pathlib import Path
from typing import override

import pytest

import cmk.ccc.resulttype as result
from cmk.ccc.cpu_tracking import Snapshot
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import Cluster, HostAddress, HostName, Hosts, MonitoredHost, RealHost
from cmk.checkengine.fetcher_abc import FetcherFunction, FetchResult
from cmk.checkengine.helper_interface import AgentRawData, FetcherType, SourceInfo, SourceType
from cmk.checkengine.specs.checkresults import ActiveCheckResult
from cmk.cli.internal import ExitCode as CLIExitCode
from cmk.plugins.checkmk.cli.discovery import CheckDiscoveryRequest, DiscoverRequest
from cmk.plugins.checkmk.cli.handlers.agent_based import PluginSelectionError
from cmk.plugins.checkmk.cli.handlers.discovery import (
    _CheckDiscoveryCommand,
    _DiscoverCommand,
    hosts_to_discover,
    NodeDataReusingFetcher,
)
from cmk.plugins.checkmk.cli.options import FetchRequest, FileCacheRequest, PluginSelectionRequest
from cmk.ruleset_matcher.tags import HostSelectionError

from ._context import context, OMD_ROOT

_FILE_CACHE = FileCacheRequest(cache=False, no_cache=False, no_tcp=False)


def _check_discovery_request(host: HostAddress) -> CheckDiscoveryRequest:
    return CheckDiscoveryRequest(
        fetch=FetchRequest(file_cache=_FILE_CACHE, usewalk=False, snmp_backend=None, fake_dns=None),
        host=host,
    )


class _FakeCheckDiscovery:
    def __init__(self, result: ActiveCheckResult) -> None:
        self.asked: list[tuple[HostAddress, CheckDiscoveryRequest, Path, bool]] = []
        self._result = result

    def __call__(
        self, host: HostAddress, request: CheckDiscoveryRequest, *, omd_root: Path, debug: bool
    ) -> ActiveCheckResult:
        self.asked.append((host, request, omd_root, debug))
        return self._result


def test_the_discovery_of_the_requested_host_is_checked() -> None:
    check = _FakeCheckDiscovery(ActiveCheckResult(state=0, summary="All services monitored"))

    _CheckDiscoveryCommand(check_discovery=check).run(
        context(), _check_discovery_request(HostAddress("myhost"))
    )

    assert check.asked == [
        (
            HostAddress("myhost"),
            _check_discovery_request(HostAddress("myhost")),
            OMD_ROOT,
            False,
        )
    ]


def test_the_discovery_check_writes_its_result(capsys: pytest.CaptureFixture[str]) -> None:
    check = _FakeCheckDiscovery(ActiveCheckResult(state=0, summary="All services monitored"))

    _CheckDiscoveryCommand(check_discovery=check).run(
        context(), _check_discovery_request(HostAddress("myhost"))
    )

    assert capsys.readouterr().out == "All services monitored\n"


def test_the_discovery_check_exits_with_its_state() -> None:
    check = _FakeCheckDiscovery(ActiveCheckResult(state=1, summary="Unmonitored services"))

    assert (
        _CheckDiscoveryCommand(check_discovery=check).run(
            context(), _check_discovery_request(HostAddress("myhost"))
        )
        == CLIExitCode.FAILURE
    )


_DISCOVER_REQUEST = DiscoverRequest(
    fetch=FetchRequest(file_cache=_FILE_CACHE, usewalk=False, snmp_backend=None, fake_dns=None),
    discover=1,
    plugin_selection=PluginSelectionRequest(
        detect_sections=None, plugins=None, detect_plugins=None
    ),
    only_host_labels=False,
    hosts=("myhost",),
)


class _FakeDiscover:
    def __init__(self, *, succeeded: bool, error: Exception | None = None) -> None:
        self.asked: list[tuple[DiscoverRequest, Path, bool]] = []
        self._succeeded = succeeded
        self._error = error

    def __call__(self, request: DiscoverRequest, *, omd_root: Path, debug: bool) -> bool:
        self.asked.append((request, omd_root, debug))
        if self._error is not None:
            raise self._error
        return self._succeeded


def test_the_requested_hosts_are_discovered() -> None:
    discover = _FakeDiscover(succeeded=True)

    _DiscoverCommand(discover=discover).run(context(), _DISCOVER_REQUEST)

    assert discover.asked == [(_DISCOVER_REQUEST, OMD_ROOT, False)]


def test_a_failed_discovery_exits_one() -> None:
    assert (
        _DiscoverCommand(discover=_FakeDiscover(succeeded=False)).run(context(), _DISCOVER_REQUEST)
        == CLIExitCode.FAILURE
    )


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(MKGeneralException("Cannot load the configuration"), id="config-not-loadable"),
        pytest.param(HostSelectionError("No such host"), id="unknown-host"),
        pytest.param(PluginSelectionError("Unknown plug-in"), id="unknown-plugin"),
    ],
)
def test_an_aborted_discovery_exits_three(error: Exception) -> None:
    assert (
        _DiscoverCommand(discover=_FakeDiscover(succeeded=True, error=error)).run(
            context(), _DISCOVER_REQUEST
        )
        == CLIExitCode.UNKNOWN
    )


_HOSTS_WITH_A_CLUSTER = Hosts(
    hosts=[HostName("node1"), HostName("node2"), HostName("plain")],
    clusters={HostName("cluster"): [HostName("node1"), HostName("node2")]},
    shadow_hosts=[],
    host_paths={},
)
_ALL_MONITORED = {HostName("node1"), HostName("node2"), HostName("plain"), HostName("cluster")}
_CLUSTER = Cluster(HostName("cluster"), (HostName("node1"), HostName("node2")))


def test_a_named_cluster_is_discovered_after_its_nodes() -> None:
    hosts = hosts_to_discover(
        [HostName("cluster")],
        hosts_config=_HOSTS_WITH_A_CLUSTER,
        monitored=_ALL_MONITORED,
        only_host_labels=False,
    )

    assert hosts == [RealHost(HostName("node1")), RealHost(HostName("node2")), _CLUSTER]


def test_a_named_cluster_stands_for_its_nodes_when_only_host_labels_are_discovered() -> None:
    hosts = hosts_to_discover(
        [HostName("cluster")],
        hosts_config=_HOSTS_WITH_A_CLUSTER,
        monitored=_ALL_MONITORED,
        only_host_labels=True,
    )

    assert hosts == [RealHost(HostName("node1")), RealHost(HostName("node2"))]


def test_a_named_node_is_discovered_without_its_cluster() -> None:
    hosts = hosts_to_discover(
        [HostName("node1")],
        hosts_config=_HOSTS_WITH_A_CLUSTER,
        monitored=_ALL_MONITORED,
        only_host_labels=False,
    )

    assert hosts == [RealHost(HostName("node1"))]


def test_without_host_names_an_unmonitored_cluster_is_not_discovered() -> None:
    hosts = hosts_to_discover(
        [],
        hosts_config=_HOSTS_WITH_A_CLUSTER,
        monitored={HostName("node1"), HostName("node2"), HostName("plain")},
        only_host_labels=False,
    )

    assert hosts == [
        RealHost(HostName("node1")),
        RealHost(HostName("node2")),
        RealHost(HostName("plain")),
    ]


def test_without_host_names_all_monitored_hosts_are_discovered_before_the_clusters() -> None:
    hosts = hosts_to_discover(
        [],
        hosts_config=_HOSTS_WITH_A_CLUSTER,
        monitored={HostName("node1"), HostName("node2"), HostName("cluster")},
        only_host_labels=False,
    )

    assert hosts == [RealHost(HostName("node1")), RealHost(HostName("node2")), _CLUSTER]


def _fetch_result(host_name: HostName) -> FetchResult:
    return FetchResult(
        source=SourceInfo(host_name, None, "agent", FetcherType.PROGRAM, SourceType.HOST),
        raw_data=result.OK(AgentRawData(f"<<<items>>>\n{host_name}".encode())),
        duration=Snapshot.null(),
        cached_at=None,
    )


class _CountingFetcher(FetcherFunction):
    """Delivers one result per host and remembers which hosts it had to contact"""

    def __init__(self) -> None:
        self.contacted: list[MonitoredHost] = []

    @override
    def __call__(
        self, host: MonitoredHost, *, ip_address: HostAddress | None
    ) -> Sequence[FetchResult]:
        self.contacted.append(host)
        return [_fetch_result(host.name)]


def test_a_cluster_gets_the_data_fetched_for_its_nodes() -> None:
    fetcher = NodeDataReusingFetcher(_CountingFetcher(), [_CLUSTER])
    fetcher(RealHost(HostName("node1")), ip_address=None)
    fetcher(RealHost(HostName("node2")), ip_address=None)

    fetched = fetcher(_CLUSTER, ip_address=None)

    assert fetched == [_fetch_result(HostName("node1")), _fetch_result(HostName("node2"))]


def test_a_node_is_contacted_only_once_for_itself_and_its_cluster() -> None:
    counting_fetcher = _CountingFetcher()
    fetcher = NodeDataReusingFetcher(counting_fetcher, [_CLUSTER])

    fetcher(RealHost(HostName("node1")), ip_address=None)
    fetcher(_CLUSTER, ip_address=None)

    assert counting_fetcher.contacted == [RealHost(HostName("node1")), RealHost(HostName("node2"))]


def test_a_host_that_is_no_node_is_contacted_every_time() -> None:
    counting_fetcher = _CountingFetcher()
    fetcher = NodeDataReusingFetcher(counting_fetcher, [_CLUSTER])

    fetcher(RealHost(HostName("plain")), ip_address=None)
    fetcher(RealHost(HostName("plain")), ip_address=None)

    assert counting_fetcher.contacted == [RealHost(HostName("plain")), RealHost(HostName("plain"))]
