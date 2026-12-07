#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import datetime
import logging
import os
import time
from collections.abc import Callable, Container, Iterable, Iterator, Mapping, Sequence
from io import StringIO
from pathlib import Path
from typing import override
from zoneinfo import ZoneInfo

import pytest
import time_machine

import cmk.ccc.resulttype as result
from cmk.agent_based.v1 import HostLabel
from cmk.ccc.exceptions import OnError
from cmk.ccc.hostaddress import Cluster, HostAddress, HostName, MonitoredHost, RealHost
from cmk.checkengine.auto_queue import AutoQueue
from cmk.checkengine.checkerplugin import AggregatedResult, CheckerPlugin, ConfiguredService
from cmk.checkengine.discovery import (
    AutocheckServiceWithNodes,
    AutochecksStore,
    autodiscovery,
    automation_discovery,
    DiscoveryCheckParameters,
    DiscoveryReport,
    DiscoverySettingFlags,
    DiscoverySettings,
    get_check_preview,
    get_host_services_by_host_name,
    HostLabelPlugin,
    rediscovery_waiting_since,
    RediscoveryParameters,
    remove_hosts_never_rediscovered,
    TransitionCounter,
)
from cmk.checkengine.discovery._autodiscovery import (
    _may_rediscover,
    _node_service_source,
    AutodiscoveryResult,
    BasicTransition,
    Transition,
)
from cmk.checkengine.discovery.types import DiscoveredItem
from cmk.checkengine.fetcher_abc import FetcherFunction, FetchResult
from cmk.checkengine.helper_interface import FetcherType, HostKey, SourceInfo, SourceType
from cmk.checkengine.parser import AgentRawDataSection, HostSections, ParserFunction
from cmk.checkengine.plugins import (
    AutocheckEntry,
    CheckPluginName,
    DiscoveryPlugin,
    ParsedSectionName,
    SectionName,
)
from cmk.checkengine.sectionparser import Provider, SectionPlugin
from cmk.checkengine.specs.checkresults import SubmittableServiceCheckResult
from cmk.checkengine.specs.parameters import TimespecificParameters
from cmk.ruleset_matcher.labels import DiscoveredHostLabelsStore
from cmk.ruleset_matcher.labels import HostLabel as StoredHostLabel

NODE_1 = HostAddress("node1")
NODE_2 = HostAddress("node2")
NODE_3 = HostAddress("node3")
CLUSTER = HostAddress("cluster")

AUTOCHECK_1A = AutocheckEntry(
    CheckPluginName("check_plugin_1"),
    "Item",
    {"parameter_common": "1A", "parameter_1a": "1A"},
    {"label_common": "1A", "label_1a": "1A"},
)
AUTOCHECK_1B = AutocheckEntry(
    CheckPluginName("check_plugin_1"),
    "Item",
    {"parameter_common": "1B", "parameter_1b": "1B"},
    {"label_common": "1B", "label_1b": "1B"},
)
AUTOCHECK_1MERGED = AutocheckEntry(
    CheckPluginName("check_plugin_1"),
    "Item",
    {"parameter_common": "1A", "parameter_1a": "1A", "parameter_1b": "1B"},
    {"label_common": "1A", "label_1a": "1A", "label_1b": "1B"},
)
AUTOCHECK_2 = AutocheckEntry(
    CheckPluginName("check_plugin_2"),
    "Item",
    {"parameter_common": "2", "parameter_2": "2"},
    {"label_common": "2", "label_2": "2"},
)
AUTOCHECK_3A = AutocheckEntry(
    CheckPluginName("check_plugin_3"),
    "Item",
    {"parameter_common": "a"},
    {"label_common": "a"},
)
AUTOCHECK_3B = AutocheckEntry(
    CheckPluginName("check_plugin_3"),
    "Item",
    {"parameter_common": "b"},
    {"label_common": "b"},
)
AUTOCHECK_3C = AutocheckEntry(
    CheckPluginName("check_plugin_3"),
    "Item",
    {"parameter_common": "c"},
    {"label_common": "c"},
)


class _AutochecksConfigDummy:
    def __init__(self, *, effective_host: HostName) -> None:
        self._effective_host = effective_host

    def ignore_plugin(self, hn: HostName, plugin: CheckPluginName) -> bool:  # noqa: ARG002
        return False

    def ignore_service(self, hn: HostName, entry: AutocheckEntry) -> bool:  # noqa: ARG002
        return False

    def effective_host(self, host_name: HostName, entry: AutocheckEntry) -> HostName:  # noqa: ARG002
        return self._effective_host

    def service_description(self, host_name: HostName, entry: AutocheckEntry) -> str:  # noqa: ARG002
        return f"{entry.check_plugin_name} / {entry.item}"

    def service_labels(self, host_name: HostName, entry: AutocheckEntry) -> Mapping[str, str]:  # noqa: ARG002
        return {}


class _AutochecksConfigIgnoreAll(_AutochecksConfigDummy):
    """AutochecksConfig where every service and plugin matches a disabled rule."""

    @override
    def ignore_plugin(self, hn: HostName, plugin: CheckPluginName) -> bool:
        return True

    @override
    def ignore_service(self, hn: HostName, entry: AutocheckEntry) -> bool:
        return True


class _AutochecksConfigIgnoreOn(_AutochecksConfigDummy):
    """AutochecksConfig where a disabled rule matches every service on the given hosts."""

    def __init__(self, *, effective_host: HostName, ignored_on: Container[HostName]) -> None:
        super().__init__(effective_host=effective_host)
        self._ignored_on = ignored_on

    @override
    def ignore_service(self, hn: HostName, entry: AutocheckEntry) -> bool:
        return hn in self._ignored_on


def test_get_host_services_by_host_name_vanished_on_node() -> None:
    assert get_host_services_by_host_name(
        RealHost(NODE_1),
        existing_services={NODE_1: [AUTOCHECK_1A]},
        discovered_services={NODE_1: []},
        autochecks_config=_AutochecksConfigDummy(effective_host=NODE_1),
        enforced_services={},
    ) == {
        NODE_1: {
            "vanished": [
                AutocheckServiceWithNodes(
                    service=DiscoveredItem(previous=AUTOCHECK_1A, new=None),
                    nodes=[NODE_1],
                ),
            ]
        }
    }


def test_vanished_service_matching_disabled_rule_is_discovered_as_vanished() -> None:
    """A service absent from the agent output must be classified as 'vanished' even when a
    disabled-services rule matches it.  Previously the ignore rule won and the service was
    hidden as 'ignored', masking the fact that it had disappeared from the host."""
    assert get_host_services_by_host_name(
        RealHost(NODE_1),
        existing_services={NODE_1: [AUTOCHECK_1A]},
        discovered_services={NODE_1: []},
        autochecks_config=_AutochecksConfigIgnoreAll(effective_host=NODE_1),
        enforced_services={},
    ) == {
        NODE_1: {
            "vanished": [
                AutocheckServiceWithNodes(
                    service=DiscoveredItem(previous=AUTOCHECK_1A, new=None),
                    nodes=[NODE_1],
                ),
            ]
        }
    }


def test_get_host_services_by_host_name_unchanged_on_node() -> None:
    assert get_host_services_by_host_name(
        RealHost(NODE_1),
        existing_services={NODE_1: [AUTOCHECK_1A]},
        discovered_services={NODE_1: [AUTOCHECK_1A]},
        autochecks_config=_AutochecksConfigDummy(effective_host=NODE_1),
        enforced_services={},
    ) == {
        NODE_1: {
            "unchanged": [
                AutocheckServiceWithNodes(
                    service=DiscoveredItem(previous=AUTOCHECK_1A, new=AUTOCHECK_1A),
                    nodes=[NODE_1],
                ),
            ]
        }
    }


def test_get_host_services_by_host_name_changed_on_node() -> None:
    assert get_host_services_by_host_name(
        RealHost(NODE_1),
        existing_services={NODE_1: [AUTOCHECK_1A]},
        discovered_services={NODE_1: [AUTOCHECK_1B]},
        autochecks_config=_AutochecksConfigDummy(effective_host=NODE_1),
        enforced_services={},
    ) == {
        NODE_1: {
            "changed": [
                AutocheckServiceWithNodes(
                    service=DiscoveredItem(previous=AUTOCHECK_1A, new=AUTOCHECK_1B),
                    nodes=[NODE_1],
                ),
            ]
        }
    }


def test_get_host_services_by_host_name_new_on_node() -> None:
    assert get_host_services_by_host_name(
        RealHost(NODE_1),
        existing_services={NODE_1: []},
        discovered_services={NODE_1: [AUTOCHECK_1B]},
        autochecks_config=_AutochecksConfigDummy(effective_host=NODE_1),
        enforced_services={},
    ) == {
        NODE_1: {
            "new": [
                AutocheckServiceWithNodes(
                    service=DiscoveredItem(previous=None, new=AUTOCHECK_1B),
                    nodes=[NODE_1],
                ),
            ]
        }
    }


def test_vanished_cluster_service_matching_disabled_rule_is_discovered_as_vanished() -> None:
    """A cluster service absent from all nodes must be classified as 'vanished' even
    when a disabled-services rule matches it on the cluster."""
    assert get_host_services_by_host_name(
        Cluster(CLUSTER, (NODE_1, NODE_2)),
        existing_services={
            NODE_1: [AUTOCHECK_1A],
            NODE_2: [],
        },
        discovered_services={
            NODE_1: [],
            NODE_2: [],
        },
        autochecks_config=_AutochecksConfigIgnoreAll(effective_host=CLUSTER),
        enforced_services={},
    )[CLUSTER] == {
        "vanished": [
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=AUTOCHECK_1A, new=None),
                nodes=[],
            )
        ],
    }


def test_get_host_services_by_host_name_vanished_on_cluster() -> None:
    assert get_host_services_by_host_name(
        Cluster(CLUSTER, (NODE_1, NODE_2)),
        existing_services={
            NODE_1: [AUTOCHECK_1A],
            NODE_2: [],
        },
        discovered_services={
            NODE_1: [],
            NODE_2: [],
        },
        autochecks_config=_AutochecksConfigDummy(effective_host=CLUSTER),
        enforced_services={},
    )[CLUSTER] == {
        "vanished": [
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=AUTOCHECK_1A, new=None),
                nodes=[],
            )
        ],
    }


def test_get_host_services_by_host_name_unchanged_on_cluster() -> None:
    assert get_host_services_by_host_name(
        Cluster(CLUSTER, (NODE_1, NODE_2)),
        existing_services={
            NODE_1: [AUTOCHECK_1A],
            NODE_2: [AUTOCHECK_1A],
        },
        discovered_services={
            NODE_1: [AUTOCHECK_1A],
            NODE_2: [],
        },
        autochecks_config=_AutochecksConfigDummy(effective_host=CLUSTER),
        enforced_services={},
    )[CLUSTER] == {
        "unchanged": [
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=AUTOCHECK_1A, new=AUTOCHECK_1A),
                nodes=[NODE_1],
            )
        ],
    }


def test_get_host_services_by_host_name_changed_on_cluster() -> None:
    assert get_host_services_by_host_name(
        Cluster(CLUSTER, (NODE_1, NODE_2)),
        existing_services={
            NODE_1: [AUTOCHECK_1A],
            NODE_2: [AUTOCHECK_1A],
        },
        discovered_services={
            NODE_1: [AUTOCHECK_1A],
            NODE_2: [AUTOCHECK_1B],
        },
        autochecks_config=_AutochecksConfigDummy(effective_host=CLUSTER),
        enforced_services={},
    )[CLUSTER] == {
        "changed": [
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=AUTOCHECK_1A, new=AUTOCHECK_1MERGED),
                nodes=[NODE_1, NODE_2],
            )
        ],
    }


def test_get_host_services_by_host_name_new_on_cluster() -> None:
    assert get_host_services_by_host_name(
        Cluster(CLUSTER, (NODE_1, NODE_2)),
        existing_services={
            NODE_1: [],
            NODE_2: [],
        },
        discovered_services={
            NODE_1: [AUTOCHECK_1A],
            NODE_2: [],
        },
        autochecks_config=_AutochecksConfigDummy(effective_host=CLUSTER),
        enforced_services={},
    )[CLUSTER] == {
        "new": [
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=None, new=AUTOCHECK_1A),
                nodes=[NODE_1],
            )
        ],
    }


def test_get_host_services_by_host_name_swaps_on_cluster() -> None:
    assert get_host_services_by_host_name(
        Cluster(CLUSTER, (NODE_1, NODE_2)),
        existing_services={
            NODE_1: [AUTOCHECK_1A],
            NODE_2: [],
        },
        discovered_services={
            NODE_1: [],
            NODE_2: [AUTOCHECK_1A],
        },
        autochecks_config=_AutochecksConfigDummy(effective_host=CLUSTER),
        enforced_services={},
    )[CLUSTER] == {
        "unchanged": [
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=AUTOCHECK_1A, new=AUTOCHECK_1A),
                nodes=[NODE_2],
            )
        ],
    }


def test_get_host_services_by_host_name_params_prio_on_active_nodes() -> None:
    assert get_host_services_by_host_name(
        Cluster(CLUSTER, (NODE_1, NODE_2)),
        existing_services={
            NODE_1: [AUTOCHECK_3A],
            NODE_2: [AUTOCHECK_3B],
        },
        discovered_services={
            NODE_1: [],
            NODE_2: [AUTOCHECK_3B],
        },
        autochecks_config=_AutochecksConfigDummy(effective_host=CLUSTER),
        enforced_services={},
    )[CLUSTER] == {
        "changed": [
            # I believe the above must be "changed". The service *now* is discovered on NODE_2,
            # but that does not mean we should prioritize NODE_2 over NODE_1 when computing the
            # previous service. When both nodes had the service in the autochecks, the checking
            # will have prioritized NODE_1, so the transition described here is a change.
            AutocheckServiceWithNodes(
                service=DiscoveredItem(
                    previous=AUTOCHECK_3A,
                    new=AUTOCHECK_3B,
                ),
                nodes=[NODE_2],
            )
        ],
    }


def test_get_host_services_by_host_name_params_prio_on_active_nodes_multiple_nodes() -> None:
    assert get_host_services_by_host_name(
        Cluster(CLUSTER, (NODE_1, NODE_2, NODE_3)),
        existing_services={
            NODE_1: [AUTOCHECK_3A, AUTOCHECK_1A],
            NODE_2: [AUTOCHECK_3B],
            NODE_3: [AUTOCHECK_3C],
        },
        discovered_services={
            NODE_1: [AUTOCHECK_1A],
            NODE_2: [AUTOCHECK_3B],
            NODE_3: [],
        },
        autochecks_config=_AutochecksConfigDummy(effective_host=CLUSTER),
        enforced_services={},
    )[CLUSTER] == {
        "unchanged": [
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=AUTOCHECK_1A, new=AUTOCHECK_1A),
                nodes=[NODE_1],
            )
        ],
        "changed": [
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=AUTOCHECK_3A, new=AUTOCHECK_3B),
                nodes=[NODE_2],
            ),
        ],
    }


def test_get_host_services_by_host_name_move_mutiple_nodes_and_autochecks() -> None:
    assert get_host_services_by_host_name(
        Cluster(CLUSTER, (NODE_1, NODE_2, NODE_3)),
        existing_services={
            NODE_1: [AUTOCHECK_1A, AUTOCHECK_2],
            NODE_2: [],
            NODE_3: [],
        },
        discovered_services={
            NODE_1: [],
            NODE_2: [AUTOCHECK_1A],
            NODE_3: [AUTOCHECK_2],
        },
        autochecks_config=_AutochecksConfigDummy(effective_host=CLUSTER),
        enforced_services={},
    )[CLUSTER] == {
        "unchanged": [
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=AUTOCHECK_2, new=AUTOCHECK_2),
                nodes=[NODE_3],
            ),
            AutocheckServiceWithNodes(
                service=DiscoveredItem(previous=AUTOCHECK_1A, new=AUTOCHECK_1A),
                nodes=[NODE_2],
            ),
        ],
    }


@pytest.mark.parametrize(
    "ignored_on, expected",
    [
        pytest.param((NODE_1, CLUSTER), "clustered_ignored", id="rule matches both"),
        pytest.param((CLUSTER,), "clustered_ignored", id="rule matches the cluster only"),
        pytest.param((NODE_1,), "clustered_old", id="rule matches the node only"),
    ],
)
def test_clustered_service_on_the_node_is_disabled_by_the_clusters_rule(
    ignored_on: tuple[HostName, ...], expected: Transition
) -> None:
    assert set(
        get_host_services_by_host_name(
            RealHost(NODE_1),
            existing_services={NODE_1: [AUTOCHECK_1A]},
            discovered_services={NODE_1: [AUTOCHECK_1A]},
            autochecks_config=_AutochecksConfigIgnoreOn(
                effective_host=CLUSTER, ignored_on=ignored_on
            ),
            enforced_services={},
        )[NODE_1]
    ) == {expected}


@pytest.mark.parametrize(
    "ignored_on, expected",
    [
        pytest.param((NODE_1, CLUSTER), "ignored", id="rule matches both"),
        pytest.param((CLUSTER,), "ignored", id="rule matches the cluster only"),
        pytest.param((NODE_1,), "unchanged", id="rule matches the node only"),
    ],
)
def test_clustered_service_on_the_cluster_is_disabled_by_the_clusters_rule(
    ignored_on: tuple[HostName, ...], expected: Transition
) -> None:
    assert set(
        get_host_services_by_host_name(
            Cluster(CLUSTER, (NODE_1,)),
            existing_services={NODE_1: [AUTOCHECK_1A]},
            discovered_services={NODE_1: [AUTOCHECK_1A]},
            autochecks_config=_AutochecksConfigIgnoreOn(
                effective_host=CLUSTER, ignored_on=ignored_on
            ),
            enforced_services={},
        )[CLUSTER]
    ) == {expected}


def _setup_buffered_logging() -> StringIO:
    logger = logging.getLogger("cmk")
    buffer = StringIO()
    handler = logging.StreamHandler(stream=buffer)
    handler.setLevel(logging.DEBUG)
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    return buffer


def test_may_rediscover_relies_on_time_zone_when_disallowing() -> None:

    rediscovery_parameters = RediscoveryParameters(
        {"excluded_time": [((9, 15), (9, 45))], "group_time": 3600},
    )
    buffer = _setup_buffered_logging()
    with time_machine.travel(
        datetime.datetime(2026, 1, 6, 9, 30, tzinfo=ZoneInfo("Europe/Berlin")),
        tick=False,
    ):
        assert (
            _may_rediscover(
                host_name=NODE_1,
                rediscovery_parameters=rediscovery_parameters,
                reference_time=time.mktime(time.localtime()),
                oldest_queued=0.0,
            )
            is False
        )
    log_messages = buffer.getvalue().strip("\n").split("\n")
    assert len(log_messages) == 1
    assert "disallowed at this time of day" in log_messages[0]


def test_may_rediscover_relies_on_time_zone_when_allowing() -> None:

    rediscovery_parameters = RediscoveryParameters(
        {"excluded_time": [((9, 15), (9, 45))], "group_time": 3600},
    )
    buffer = _setup_buffered_logging()

    with time_machine.travel(
        datetime.datetime(2026, 1, 6, 10, 30, tzinfo=ZoneInfo("Europe/Berlin")),
        tick=False,
    ):
        assert (
            _may_rediscover(
                host_name=NODE_1,
                rediscovery_parameters=rediscovery_parameters,
                reference_time=time.mktime(time.localtime()),
                oldest_queued=0.0,
            )
            is True
        )
    assert buffer.getvalue().strip("\n").split("\n") == [""]


_AUTOMATIC_UPDATES = RediscoveryParameters(activation=True, excluded_time=[], group_time=900)
_NO_AUTOMATIC_UPDATES = RediscoveryParameters()
_NOON = time.mktime((2026, 1, 6, 12, 0, 0, 0, 0, -1))


def _discovery_check_parameters(
    rediscovery: RediscoveryParameters, *, commandline_only: bool = False
) -> DiscoveryCheckParameters:
    return DiscoveryCheckParameters(
        commandline_only=commandline_only,
        check_interval=0 if commandline_only else 120,
        severity_new_services=1,
        severity_vanished_services=0,
        severity_changed_service_labels=0,
        severity_changed_service_params=0,
        severity_new_host_labels=1,
        rediscovery=rediscovery,
    )


def _queue(queue_dir: Path, host_name: HostName, queued_at: float) -> None:
    AutoQueue(queue_dir).add(host_name)
    os.utime(queue_dir / host_name, (queued_at, queued_at))


@pytest.mark.parametrize(
    "parameters",
    [
        pytest.param(_discovery_check_parameters(_NO_AUTOMATIC_UPDATES), id="no automatic updates"),
        pytest.param(
            _discovery_check_parameters(_AUTOMATIC_UPDATES, commandline_only=True),
            id="no discovery check",
        ),
    ],
)
def test_a_host_that_periodic_discovery_never_discovers_leaves_the_queue(
    tmp_path: Path, parameters: DiscoveryCheckParameters
) -> None:
    _queue(tmp_path, NODE_1, _NOON)

    remove_hosts_never_rediscovered(AutoQueue(tmp_path), lambda host_name: parameters)  # noqa: ARG005

    assert list(AutoQueue(tmp_path)) == []


def test_a_host_with_automatic_updates_stays_in_the_queue(tmp_path: Path) -> None:
    _queue(tmp_path, NODE_1, _NOON)

    remove_hosts_never_rediscovered(
        AutoQueue(tmp_path),
        lambda host_name: _discovery_check_parameters(_AUTOMATIC_UPDATES),  # noqa: ARG005
    )

    assert list(AutoQueue(tmp_path)) == [NODE_1]


def test_a_host_in_one_of_its_excluded_time_ranges_does_not_count_as_waiting(
    tmp_path: Path,
) -> None:
    _queue(tmp_path, NODE_1, _NOON - 7200)
    _queue(tmp_path, NODE_2, _NOON - 60)
    parameters = {
        NODE_1: _discovery_check_parameters(
            RediscoveryParameters(
                activation=True, excluded_time=[((0, 0), (23, 59))], group_time=900
            )
        ),
        NODE_2: _discovery_check_parameters(_AUTOMATIC_UPDATES),
    }

    waiting_since = rediscovery_waiting_since(AutoQueue(tmp_path), parameters.__getitem__, _NOON)

    assert waiting_since == _NOON - 60


def test_waiting_counts_from_the_host_queued_first(tmp_path: Path) -> None:
    _queue(tmp_path, NODE_1, _NOON - 600)
    _queue(tmp_path, NODE_2, _NOON - 60)

    waiting_since = rediscovery_waiting_since(
        AutoQueue(tmp_path),
        lambda host_name: _discovery_check_parameters(_AUTOMATIC_UPDATES),  # noqa: ARG005
        _NOON,
    )

    assert waiting_since == _NOON - 600


def test_a_host_without_automatic_updates_does_not_count_as_waiting(tmp_path: Path) -> None:
    _queue(tmp_path, NODE_1, _NOON - 7200)
    _queue(tmp_path, NODE_2, _NOON - 60)
    parameters = {
        NODE_1: _discovery_check_parameters(_NO_AUTOMATIC_UPDATES),
        NODE_2: _discovery_check_parameters(_AUTOMATIC_UPDATES),
    }

    waiting_since = rediscovery_waiting_since(AutoQueue(tmp_path), parameters.__getitem__, _NOON)

    assert waiting_since == _NOON - 60


def test_no_host_counts_as_waiting_while_each_queued_host_is_in_an_excluded_time_range(
    tmp_path: Path,
) -> None:
    _queue(tmp_path, NODE_1, _NOON - 7200)
    parameters = _discovery_check_parameters(
        RediscoveryParameters(activation=True, excluded_time=[((0, 0), (23, 59))], group_time=900)
    )

    waiting_since = rediscovery_waiting_since(
        AutoQueue(tmp_path),
        lambda host_name: parameters,  # noqa: ARG005
        _NOON,
    )

    assert waiting_since is None


_BASIC_TRANSITIONS: tuple[BasicTransition, ...] = ("new", "unchanged", "changed", "vanished")


def _classify(
    host_name: HostName,
    *,
    check_source: BasicTransition,
    service_ignored_on: Container[HostName] = (),
    plugin_ignored_on: Container[HostName] = (),
) -> Transition:
    """Classify one service of `CLUSTER`, as seen from `host_name`.

    `service_ignored_on` / `plugin_ignored_on` are the hosts a *Disabled services* resp. plugin
    rule matches on -- which host the classifier consults is itself part of the behaviour under
    test.
    """
    return _node_service_source(
        host_name,
        AUTOCHECK_1A,
        ignore_service=lambda host_name, _entry: host_name in service_ignored_on,
        ignore_plugin=lambda host_name, _plugin_name: host_name in plugin_ignored_on,
        check_source=check_source,
        cluster_name=CLUSTER,
    )


def test_node_service_source_emits_every_transition() -> None:
    """Characterization of the classifier's whole output space.

    `clustered_ignored` had no producer from `692c918bf86` (2021-02-05) until CMK-38591: an early
    `return "ignored"` had replaced a mutate-then-prefix, silently reverting werk 7128. See
    `packages/cmk-check-engine/docs/SERVICE_DISCOVERY_BEHAVIOUR_MATRIX.md` §2.1 and §10.13.
    """
    produced = {
        _classify(
            host_name,
            check_source=check_source,
            service_ignored_on=(CLUSTER, NODE_1) if service_ignored else (),
            plugin_ignored_on=(CLUSTER, NODE_1) if plugin_ignored else (),
        )
        for host_name in (CLUSTER, NODE_1)
        for check_source in _BASIC_TRANSITIONS
        for service_ignored in (True, False)
        for plugin_ignored in (True, False)
    }

    assert produced == {
        "new",
        "unchanged",
        "changed",
        "vanished",
        "ignored",
        "clustered_new",
        "clustered_old",
        "clustered_vanished",
        "clustered_ignored",
    }


@pytest.mark.parametrize("check_source", ["new", "unchanged", "changed"])
def test_clustered_service_is_only_disabled_by_a_rule_matching_the_cluster(
    check_source: BasicTransition,
) -> None:
    """For a node row the classifier consults the rule on the **cluster**, not on the node.

    The cluster owns the service, so the cluster's rules decide whether it is disabled; a rule
    matching only the node has no effect (CMK-38591).
    """
    assert _classify(NODE_1, check_source=check_source, service_ignored_on=(NODE_1,)) not in (
        "ignored",
        "clustered_ignored",
    )
    assert (
        _classify(NODE_1, check_source=check_source, service_ignored_on=(CLUSTER,))
        == "clustered_ignored"
    )


@pytest.mark.parametrize("host_name", [CLUSTER, NODE_1])
def test_node_service_source_never_turns_a_vanished_service_into_ignored(
    host_name: HostName,
) -> None:
    """A service absent from the agent output stays `vanished`, disabled-services rule or not.

    Intended behaviour, not characterization: this is the classifier-side reason why `vanished`
    admits no `disable` command -- the state the command would produce is one the classifier never
    assigns to a not-discovered service. See the behaviour matrix §11.3 and §10.16.
    """
    assert (
        _classify(
            host_name,
            check_source="vanished",
            service_ignored_on=(CLUSTER, NODE_1),
            plugin_ignored_on=(CLUSTER, NODE_1),
        )
        != "ignored"
    )


_ITEMS_SECTION = SectionName("items")
_ITEMS_PLUGIN = CheckPluginName("items")
_OTHER_CLUSTER = HostName("other_cluster")

_REMOVE_VANISHED = DiscoverySettings(
    update_host_labels=False,
    add_new_services=False,
    remove_vanished_services=True,
    update_changed_service_labels=False,
    update_changed_service_parameters=False,
)
_ADD_NEW = DiscoverySettings(
    update_host_labels=False,
    add_new_services=True,
    remove_vanished_services=False,
    update_changed_service_labels=False,
    update_changed_service_parameters=False,
)
_UPDATE_LABELS_ONLY = DiscoverySettings(
    update_host_labels=False,
    add_new_services=False,
    remove_vanished_services=False,
    update_changed_service_labels=True,
    update_changed_service_parameters=False,
)
_UPDATE_PARAMETERS_ONLY = DiscoverySettings(
    update_host_labels=False,
    add_new_services=False,
    remove_vanished_services=False,
    update_changed_service_labels=False,
    update_changed_service_parameters=True,
)
_EVERY_SERVICE_UPDATE = DiscoverySettings(
    update_host_labels=False,
    add_new_services=True,
    remove_vanished_services=True,
    update_changed_service_labels=True,
    update_changed_service_parameters=True,
)
_TABULA_RASA = DiscoverySettings(
    update_host_labels=True,
    add_new_services=True,
    remove_vanished_services=True,
    update_changed_service_labels=True,
    update_changed_service_parameters=True,
)
_HOST_LABELS_ONLY = DiscoverySettings(
    update_host_labels=True,
    add_new_services=False,
    remove_vanished_services=False,
    update_changed_service_labels=False,
    update_changed_service_parameters=False,
)


class _AutochecksConfigByItemPrefix(_AutochecksConfigDummy):
    """AutochecksConfig that assigns a service to the host its item names before a slash

    "cluster/Alpha" belongs to the host "cluster". An item without a slash stays on the node.
    """

    def __init__(self) -> None:
        super().__init__(effective_host=CLUSTER)

    @override
    def effective_host(self, host_name: HostName, entry: AutocheckEntry) -> HostName:
        owner, slash, _name = (entry.item or "").partition("/")
        return HostName(owner) if slash else host_name


class _AutochecksConfigClusteringSharedRole(_AutochecksConfigDummy):
    """AutochecksConfig whose "Clustered services" rule matches the service label "role:shared"

    A service with that label belongs to the given effective host. Any other service stays on the
    node.
    """

    @override
    def effective_host(self, host_name: HostName, entry: AutocheckEntry) -> HostName:
        if entry.service_labels.get("role") == "shared":
            return super().effective_host(host_name, entry)
        return host_name


class _NoFetcher(FetcherFunction):
    @override
    def __call__(
        self, host: MonitoredHost, *, ip_address: HostAddress | None
    ) -> Sequence[FetchResult]:
        return ()


def _discover_items(
    check_plugin_name: CheckPluginName, section: Sequence[Sequence[str]]
) -> Iterable[AutocheckEntry]:
    """One service per row: its item, followed by its service labels as "name:value"."""
    for item, *labels in section:
        yield AutocheckEntry(
            check_plugin_name,
            item,
            {},
            {name: value for name, _colon, value in (label.partition(":") for label in labels)},
        )


def _service(
    item: str, *, labels: Mapping[str, str] | None = None, level: str | None = None
) -> AutocheckEntry:
    return AutocheckEntry(
        _ITEMS_PLUGIN,
        item,
        {} if level is None else {"level": level},
        dict(labels or {}),
    )


def _autochecks_dir(tmp_path: Path) -> Path:
    (path := tmp_path / "autochecks").mkdir(exist_ok=True)
    return path


def _write_autochecks(
    tmp_path: Path, host_name: HostName, entries: Sequence[AutocheckEntry]
) -> None:
    AutochecksStore(host_name, _autochecks_dir(tmp_path)).write(entries)


def _read_autochecks(tmp_path: Path, host_name: HostName) -> list[AutocheckEntry]:
    entries = AutochecksStore(host_name, _autochecks_dir(tmp_path)).read(debug=True)
    return sorted(entries, key=lambda entry: entry.item or "")


_SECTION_PLUGINS = {_ITEMS_SECTION: SectionPlugin.trivial(_ITEMS_SECTION)}
_DISCOVERY_PLUGINS = {
    _ITEMS_PLUGIN: DiscoveryPlugin(
        sections=[ParsedSectionName(str(_ITEMS_SECTION))],
        function=_discover_items,
        parameters=lambda host_name: None,  # noqa: ARG005
    )
}


def _finding_host_labels(labels: Mapping[str, str]) -> Mapping[SectionName, HostLabelPlugin]:
    """Host label plug-ins that find the given labels on every host with agent output"""

    def discover(section: Sequence[Sequence[str]]) -> Iterator[HostLabel]:  # noqa: ARG001
        yield from (HostLabel(name, value) for name, value in labels.items())

    return {
        _ITEMS_SECTION: HostLabelPlugin(function=discover, parameters=lambda host_name: None)  # noqa: ARG005
    }


def _write_host_labels(tmp_path: Path, host_name: HostName, labels: Mapping[str, str]) -> None:
    DiscoveredHostLabelsStore(host_name, tmp_path / "discovered_host_labels").save(
        StoredHostLabel(name, value, str(_ITEMS_SECTION)) for name, value in labels.items()
    )


def _agent_output(agent_rows: Mapping[HostName, Sequence[Sequence[str]]]) -> ParserFunction:
    """A parser that delivers the given rows of the items section for each host"""

    def parse(
        fetched: Iterable[FetchResult],  # noqa: ARG001
    ) -> Sequence[tuple[SourceInfo, result.Result[HostSections[AgentRawDataSection], Exception]]]:
        return [
            (
                SourceInfo(host_name, None, "agent", FetcherType.PROGRAM, SourceType.HOST),
                result.OK(
                    HostSections[AgentRawDataSection](
                        sections={_ITEMS_SECTION: [list(row) for row in rows]}
                    )
                ),
            )
            for host_name, rows in agent_rows.items()
        ]

    return parse


def _discover_cluster(
    tmp_path: Path,
    *,
    agent_rows: Mapping[HostName, Sequence[Sequence[str]]],
    settings: DiscoverySettings,
    autochecks_config: _AutochecksConfigDummy | None = None,
) -> DiscoveryReport:
    return automation_discovery(
        Cluster(CLUSTER, (NODE_1, NODE_2)),
        omd_root=tmp_path,
        active_hosts={CLUSTER, NODE_1, NODE_2},
        clear_ruleset_matcher_caches=lambda: None,
        parser=_agent_output(agent_rows),
        fetcher=_NoFetcher(),
        summarizer=lambda host_sections: (),  # noqa: ARG005
        section_plugins=_SECTION_PLUGINS,
        host_label_plugins={},
        plugins=_DISCOVERY_PLUGINS,
        autochecks_config=autochecks_config or _AutochecksConfigByItemPrefix(),
        settings=settings,
        service_filters=None,
        enforced_services=(),
        on_error=OnError.RAISE,
        section_error_handling=lambda section_name, raw_data: "",  # noqa: ARG005
        autochecks_dir=_autochecks_dir(tmp_path),
        discovered_host_labels_dir=tmp_path / "discovered_host_labels",
        inventorized_host_labels_dir=tmp_path / "inventorized_host_labels",
        debug=True,
    )


def test_cluster_discovery_removes_a_vanished_clustered_service_from_the_nodes(
    tmp_path: Path,
) -> None:
    for node in (NODE_1, NODE_2):
        _write_autochecks(tmp_path, node, [_service("cluster/Alpha"), _service("cluster/Beta")])

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [["cluster/Alpha"]], NODE_2: [["cluster/Alpha"]]},
        settings=_REMOVE_VANISHED,
    )

    assert [_read_autochecks(tmp_path, node) for node in (NODE_1, NODE_2)] == [
        [_service("cluster/Alpha")],
        [_service("cluster/Alpha")],
    ]


def test_cluster_discovery_keeps_a_vanished_clustered_service_unless_removing(
    tmp_path: Path,
) -> None:
    for node in (NODE_1, NODE_2):
        _write_autochecks(tmp_path, node, [_service("cluster/Alpha"), _service("cluster/Beta")])

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [["cluster/Alpha"]], NODE_2: [["cluster/Alpha"]]},
        settings=_ADD_NEW,
    )

    assert [_read_autochecks(tmp_path, node) for node in (NODE_1, NODE_2)] == [
        [_service("cluster/Alpha"), _service("cluster/Beta")],
        [_service("cluster/Alpha"), _service("cluster/Beta")],
    ]


def test_cluster_discovery_keeps_the_entry_of_a_node_that_lost_a_service_another_node_still_has(
    tmp_path: Path,
) -> None:
    for node in (NODE_1, NODE_2):
        _write_autochecks(tmp_path, node, [_service("cluster/Alpha")])

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [], NODE_2: [["cluster/Alpha"]]},
        settings=_REMOVE_VANISHED,
    )

    assert _read_autochecks(tmp_path, NODE_1) == [_service("cluster/Alpha")]


def test_cluster_discovery_does_not_add_a_new_clustered_service_unless_adding(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, NODE_1, [_service("cluster/Alpha")])

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [["cluster/Alpha"], ["cluster/Gamma"]], NODE_2: []},
        settings=_REMOVE_VANISHED,
    )

    assert _read_autochecks(tmp_path, NODE_1) == [_service("cluster/Alpha")]


def test_cluster_discovery_adds_a_new_clustered_service_with_the_labels_of_each_node(
    tmp_path: Path,
) -> None:
    _discover_cluster(
        tmp_path,
        agent_rows={
            NODE_1: [["cluster/Gamma", "origin:node1"]],
            NODE_2: [["cluster/Gamma", "origin:node2"]],
        },
        settings=_ADD_NEW,
    )

    assert [_read_autochecks(tmp_path, node) for node in (NODE_1, NODE_2)] == [
        [_service("cluster/Gamma", labels={"origin": "node1"})],
        [_service("cluster/Gamma", labels={"origin": "node2"})],
    ]


@pytest.mark.parametrize(
    "settings, expected",
    [
        pytest.param(
            _REMOVE_VANISHED,
            _service("cluster/Alpha", labels={"origin": "old"}, level="old"),
            id="neither labels nor parameters",
        ),
        pytest.param(_UPDATE_LABELS_ONLY, _service("cluster/Alpha", level="old"), id="labels only"),
        pytest.param(
            _UPDATE_PARAMETERS_ONLY,
            _service("cluster/Alpha", labels={"origin": "old"}),
            id="parameters only",
        ),
    ],
)
def test_cluster_discovery_updates_a_changed_clustered_service_only_as_far_as_the_settings_ask(
    tmp_path: Path, settings: DiscoverySettings, expected: AutocheckEntry
) -> None:
    _write_autochecks(
        tmp_path, NODE_1, [_service("cluster/Alpha", labels={"origin": "old"}, level="old")]
    )

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [["cluster/Alpha"]], NODE_2: []},
        settings=settings,
    )

    assert _read_autochecks(tmp_path, NODE_1) == [expected]


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("", id="services of the node itself"),
        pytest.param(f"{_OTHER_CLUSTER}/", id="services of another cluster"),
    ],
)
def test_cluster_discovery_leaves_services_alone_that_do_not_belong_to_the_cluster(
    tmp_path: Path, prefix: str
) -> None:
    existing = [
        _service(f"{prefix}Changed", labels={"origin": "old"}),
        _service(f"{prefix}Vanished"),
    ]
    _write_autochecks(tmp_path, NODE_1, existing)

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [[f"{prefix}Changed"], [f"{prefix}New"]], NODE_2: []},
        settings=_TABULA_RASA,
    )

    assert _read_autochecks(tmp_path, NODE_1) == existing


def test_cluster_discovery_leaves_a_node_service_alone_that_shares_its_id_with_a_clustered_one(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, NODE_2, [_service("Data", labels={"role": "shared"})])

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [["Data"]], NODE_2: [["Data", "role:shared"]]},
        settings=_ADD_NEW,
        autochecks_config=_AutochecksConfigClusteringSharedRole(effective_host=CLUSTER),
    )

    assert _read_autochecks(tmp_path, NODE_1) == []


def test_cluster_discovery_keeps_a_clustered_service_whose_new_labels_assign_it_to_the_node(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, NODE_1, [_service("Data", labels={"role": "shared"})])

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [["Data", "role:local"]], NODE_2: []},
        settings=_ADD_NEW,
        autochecks_config=_AutochecksConfigClusteringSharedRole(effective_host=CLUSTER),
    )

    assert _read_autochecks(tmp_path, NODE_1) == [_service("Data", labels={"role": "shared"})]


def test_cluster_discovery_removes_a_disabled_clustered_service_from_the_nodes(
    tmp_path: Path,
) -> None:
    """The nodes keep a disabled service of their cluster: only the cluster removes it"""
    _write_autochecks(tmp_path, NODE_1, [_service("Alpha")])

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [["Alpha"]], NODE_2: []},
        settings=_ADD_NEW,
        autochecks_config=_AutochecksConfigIgnoreOn(effective_host=CLUSTER, ignored_on=(CLUSTER,)),
    )

    assert _read_autochecks(tmp_path, NODE_1) == []


def _discover_node(
    tmp_path: Path,
    *,
    agent_rows: Sequence[Sequence[str]],
    settings: DiscoverySettings,
    autochecks_config: _AutochecksConfigDummy | None = None,
    host_label_plugins: Mapping[SectionName, HostLabelPlugin] | None = None,
) -> DiscoveryReport:
    """Discover node1 on its own, as a bulk or periodic service discovery does"""
    return automation_discovery(
        RealHost(NODE_1),
        omd_root=tmp_path,
        active_hosts={NODE_1},
        clear_ruleset_matcher_caches=lambda: None,
        parser=_agent_output({NODE_1: agent_rows}),
        fetcher=_NoFetcher(),
        summarizer=lambda host_sections: (),  # noqa: ARG005
        section_plugins=_SECTION_PLUGINS,
        host_label_plugins=host_label_plugins or {},
        plugins=_DISCOVERY_PLUGINS,
        autochecks_config=autochecks_config or _AutochecksConfigByItemPrefix(),
        settings=settings,
        service_filters=None,
        enforced_services=(),
        on_error=OnError.RAISE,
        section_error_handling=lambda section_name, raw_data: "",  # noqa: ARG005
        autochecks_dir=_autochecks_dir(tmp_path),
        discovered_host_labels_dir=tmp_path / "discovered_host_labels",
        inventorized_host_labels_dir=tmp_path / "inventorized_host_labels",
        debug=True,
    )


def _discover_node_periodically(
    tmp_path: Path,
    *,
    agent_rows: Sequence[Sequence[str]],
    settings: DiscoverySettings,
    host_label_plugins: Mapping[SectionName, HostLabelPlugin] | None = None,
    clusters_of_host: Sequence[HostName] = (),
    unmonitored_hosts: Container[HostName] = (),
    clear_ruleset_matcher_caches: Callable[[], object] = lambda: None,
    debug: bool = True,
) -> AutodiscoveryResult:
    """Run the periodic service discovery of node1, with activation of changes switched on"""
    return _discover_periodically(
        tmp_path,
        RealHost(NODE_1),
        agent_rows={NODE_1: agent_rows},
        settings=settings,
        host_label_plugins=host_label_plugins,
        clusters_of_host=clusters_of_host,
        unmonitored_hosts=unmonitored_hosts,
        clear_ruleset_matcher_caches=clear_ruleset_matcher_caches,
        debug=debug,
    )


def _autodiscovery_queue(tmp_path: Path) -> AutoQueue:
    return AutoQueue(tmp_path / "autodiscovery")


def _discover_periodically(
    tmp_path: Path,
    host: MonitoredHost,
    *,
    agent_rows: Mapping[HostName, Sequence[Sequence[str]]],
    settings: DiscoverySettings,
    host_label_plugins: Mapping[SectionName, HostLabelPlugin] | None = None,
    clusters_of_host: Sequence[HostName] = (),
    unmonitored_hosts: Container[HostName] = (),
    clear_ruleset_matcher_caches: Callable[[], object] = lambda: None,
    debug: bool = True,
) -> AutodiscoveryResult:
    """Run the periodic service discovery of a host, with activation of changes switched on

    All hosts involved are monitored by this site, except the `unmonitored_hosts`.
    """
    return autodiscovery(
        host,
        omd_root=tmp_path,
        clusters_of_host=clusters_of_host,
        queue=_autodiscovery_queue(tmp_path),
        active_hosts={
            hn
            for hn in (host.name, *host.data_hosts, *clusters_of_host)
            if hn not in unmonitored_hosts
        },
        clear_ruleset_matcher_caches=clear_ruleset_matcher_caches,
        fetcher=_NoFetcher(),
        parser=_agent_output(agent_rows),
        summarizer=lambda host_sections: (),  # noqa: ARG005
        section_plugins=_SECTION_PLUGINS,
        section_error_handling=lambda section_name, raw_data: "",  # noqa: ARG005
        host_label_plugins=host_label_plugins or {},
        plugins=_DISCOVERY_PLUGINS,
        autochecks_config=_AutochecksConfigByItemPrefix(),
        schedule_discovery_check=lambda host_name: None,  # noqa: ARG005
        rediscovery_parameters=RediscoveryParameters(
            activation=True,
            excluded_time=[],
            group_time=0,
            mode=(
                "custom",
                DiscoverySettingFlags(
                    add_new_services=settings.add_new_services,
                    remove_vanished_services=settings.remove_vanished_services,
                    update_host_labels=settings.update_host_labels,
                    update_changed_service_labels=settings.update_changed_service_labels,
                    update_changed_service_parameters=settings.update_changed_service_parameters,
                ),
            ),
        ),
        invalidate_host_config=lambda: None,
        reference_time=0.0,
        oldest_queued=0.0,
        enforced_services=(),
        on_error=OnError.RAISE,
        autochecks_dir=_autochecks_dir(tmp_path),
        discovered_host_labels_dir=tmp_path / "discovered_host_labels",
        inventorized_host_labels_dir=tmp_path / "inventorized_host_labels",
        debug=debug,
    )


@pytest.mark.parametrize(
    "stored, agent_rows",
    [
        pytest.param([_service("cluster/Alpha")], [["cluster/Alpha"], ["cluster/Gamma"]], id="new"),
        pytest.param(
            [_service("cluster/Alpha", labels={"origin": "old"}, level="old")],
            [["cluster/Alpha", "origin:new"]],
            id="changed",
        ),
        pytest.param([_service("cluster/Beta")], [], id="vanished"),
    ],
)
def test_node_discovery_leaves_the_services_of_its_cluster_as_they_are_stored(
    tmp_path: Path, stored: Sequence[AutocheckEntry], agent_rows: Sequence[Sequence[str]]
) -> None:
    _write_autochecks(tmp_path, NODE_1, stored)

    _discover_node(tmp_path, agent_rows=agent_rows, settings=_EVERY_SERVICE_UPDATE)

    assert _read_autochecks(tmp_path, NODE_1) == list(stored)


def test_node_discovery_does_not_write_a_disabled_service_of_its_cluster_that_is_not_stored(
    tmp_path: Path,
) -> None:
    _discover_node(
        tmp_path,
        agent_rows=[["Alpha"]],
        settings=_EVERY_SERVICE_UPDATE,
        autochecks_config=_AutochecksConfigIgnoreOn(effective_host=CLUSTER, ignored_on=(CLUSTER,)),
    )

    assert _read_autochecks(tmp_path, NODE_1) == []


def test_node_discovery_moves_its_service_to_the_cluster_when_taking_over_the_new_labels(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, NODE_1, [_service("Data", labels={"role": "local"})])

    _discover_node(
        tmp_path,
        agent_rows=[["Data", "role:shared"]],
        settings=_EVERY_SERVICE_UPDATE,
        autochecks_config=_AutochecksConfigClusteringSharedRole(effective_host=CLUSTER),
    )

    assert _read_autochecks(tmp_path, NODE_1) == [_service("Data", labels={"role": "shared"})]


def test_node_discovery_counts_a_move_to_the_cluster_as_a_changed_service(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, NODE_1, [_service("Data", labels={"role": "local"})])

    report = _discover_node(
        tmp_path,
        agent_rows=[["Data", "role:shared"]],
        settings=_EVERY_SERVICE_UPDATE,
        autochecks_config=_AutochecksConfigClusteringSharedRole(effective_host=CLUSTER),
    )

    assert report.services.changed == 1


def test_node_discovery_leaves_a_service_of_its_cluster_alone_whose_new_labels_assign_it_to_the_node(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, NODE_1, [_service("Data", labels={"role": "shared"})])

    _discover_node(
        tmp_path,
        agent_rows=[["Data", "role:local"]],
        settings=_EVERY_SERVICE_UPDATE,
        autochecks_config=_AutochecksConfigClusteringSharedRole(effective_host=CLUSTER),
    )

    assert _read_autochecks(tmp_path, NODE_1) == [_service("Data", labels={"role": "shared"})]


def test_cluster_discovery_moves_its_service_to_the_node_when_taking_over_the_new_labels(
    tmp_path: Path,
) -> None:
    """The cluster doesn't remove the service as vanished"""
    _write_autochecks(tmp_path, NODE_1, [_service("Data", labels={"role": "shared"})])

    _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [["Data", "role:local"]], NODE_2: []},
        settings=_EVERY_SERVICE_UPDATE,
        autochecks_config=_AutochecksConfigClusteringSharedRole(effective_host=CLUSTER),
    )

    assert _read_autochecks(tmp_path, NODE_1) == [_service("Data", labels={"role": "local"})]


def test_cluster_discovery_does_not_list_a_service_of_a_node_whose_new_labels_assign_it_to_the_cluster(
    tmp_path: Path,
) -> None:
    """Only the node can move the service to the cluster, by taking over the new labels"""
    _write_autochecks(tmp_path, NODE_1, [_service("Data", labels={"role": "local"})])

    report = _discover_cluster(
        tmp_path,
        agent_rows={NODE_1: [["Data", "role:shared"]], NODE_2: []},
        settings=_EVERY_SERVICE_UPDATE,
        autochecks_config=_AutochecksConfigClusteringSharedRole(effective_host=CLUSTER),
    )

    assert report.services.total == 0


def test_periodic_discovery_of_a_cluster_removes_a_vanished_clustered_service_from_the_nodes(
    tmp_path: Path,
) -> None:
    """The option "Vanished clustered services" doesn't protect the services of a cluster from
    its own discovery"""
    _write_autochecks(tmp_path, NODE_1, [_service("cluster/Alpha"), _service("cluster/Beta")])
    _write_autochecks(tmp_path, NODE_2, [_service("cluster/Beta")])

    _discover_periodically(
        tmp_path,
        Cluster(CLUSTER, (NODE_1, NODE_2)),
        agent_rows={NODE_1: [["cluster/Alpha"]], NODE_2: []},
        settings=_REMOVE_VANISHED,
    )

    assert (_read_autochecks(tmp_path, NODE_1), _read_autochecks(tmp_path, NODE_2)) == (
        [_service("cluster/Alpha")],
        [],
    )


def test_periodic_discovery_of_a_node_activates_nothing_for_the_services_of_its_cluster(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, NODE_1, [_service("cluster/Alpha"), _service("cluster/Beta")])

    discovery = _discover_node_periodically(
        tmp_path, agent_rows=[["cluster/Alpha"], ["cluster/Gamma"]], settings=_EVERY_SERVICE_UPDATE
    )

    assert (discovery.skipped, discovery.activate) == (False, False)


@pytest.mark.parametrize(
    "settings, expected",
    [
        pytest.param(
            _REMOVE_VANISHED,
            "Removed service: Check plug-in 'items' / item 'Beta'.",
            id="removing",
        ),
        pytest.param(_ADD_NEW, "Nothing was changed.", id="not removing"),
    ],
)
def test_discovery_diff_lists_a_vanished_service_only_when_it_is_removed(
    tmp_path: Path, settings: DiscoverySettings, expected: str
) -> None:
    _write_autochecks(tmp_path, NODE_1, [_service("Alpha"), _service("Beta")])

    report = _discover_node(tmp_path, agent_rows=[["Alpha"]], settings=settings)

    assert report.diff_text == expected


@pytest.mark.parametrize(
    "settings, expected",
    [
        pytest.param(_ADD_NEW, "Added service: Check plug-in 'items' / item 'Gamma'.", id="adding"),
        pytest.param(_REMOVE_VANISHED, "Nothing was changed.", id="not adding"),
    ],
)
def test_discovery_diff_lists_a_new_service_only_when_it_is_added(
    tmp_path: Path, settings: DiscoverySettings, expected: str
) -> None:
    _write_autochecks(tmp_path, NODE_1, [_service("Alpha")])

    report = _discover_node(tmp_path, agent_rows=[["Alpha"], ["Gamma"]], settings=settings)

    assert report.diff_text == expected


def test_node_discovery_diff_lists_no_service_of_its_cluster(tmp_path: Path) -> None:
    _write_autochecks(tmp_path, NODE_1, [_service("cluster/Alpha"), _service("cluster/Beta")])

    report = _discover_node(
        tmp_path, agent_rows=[["cluster/Alpha"], ["cluster/Gamma"]], settings=_EVERY_SERVICE_UPDATE
    )

    assert report.diff_text == "Nothing was changed."


@pytest.mark.parametrize(
    "settings, expected",
    [
        pytest.param(
            _REMOVE_VANISHED,
            "Removed service: Check plug-in 'items' / item 'cluster/Beta'.",
            id="removing",
        ),
        pytest.param(_ADD_NEW, "Nothing was changed.", id="not removing"),
    ],
)
def test_cluster_discovery_diff_lists_a_vanished_clustered_service_only_when_it_is_removed(
    tmp_path: Path, settings: DiscoverySettings, expected: str
) -> None:
    for node in (NODE_1, NODE_2):
        _write_autochecks(tmp_path, node, [_service("cluster/Beta")])

    report = _discover_cluster(tmp_path, agent_rows={NODE_1: [], NODE_2: []}, settings=settings)

    assert report.diff_text == expected


def _checker_reporting_its_host() -> CheckerPlugin:
    def check(
        host: MonitoredHost,
        service: ConfiguredService,
        *,
        providers: Mapping[HostKey, Provider],  # noqa: ARG001
        is_preview: bool,  # noqa: ARG001
    ) -> AggregatedResult:
        return AggregatedResult(
            service=service,
            data_received=True,
            result=SubmittableServiceCheckResult(0, repr(host)),
            cache_info=None,
        )

    return CheckerPlugin(
        sections=[ParsedSectionName(str(_ITEMS_SECTION))],
        function=check,
        default_parameters=None,
        ruleset_name=None,
        discovery_ruleset_name=None,
    )


def test_cluster_preview_checks_the_services_of_a_node_on_the_node(tmp_path: Path) -> None:
    cluster = Cluster(CLUSTER, (NODE_1, NODE_2))
    preview = get_check_preview(
        cluster,
        None,
        omd_root=tmp_path,
        parser=_agent_output({NODE_1: [["cluster/Alpha"], ["Beta"]], NODE_2: [["Gamma"]]}),
        fetcher=_NoFetcher(),
        summarizer=lambda host_sections: (),  # noqa: ARG005
        section_plugins=_SECTION_PLUGINS,
        section_error_handling=lambda section_name, raw_data: "",  # noqa: ARG005
        host_label_plugins={_ITEMS_SECTION: HostLabelPlugin.trivial()},
        discovery_plugins=_DISCOVERY_PLUGINS,
        check_plugins={_ITEMS_PLUGIN: _checker_reporting_its_host()},
        autochecks_config=_AutochecksConfigByItemPrefix(),
        compute_check_parameters=lambda host_name, entry: TimespecificParameters(),  # noqa: ARG005
        enforced_services={},
        on_error=OnError.RAISE,
        timeperiods_active={},
        autochecks_dir=_autochecks_dir(tmp_path),
        discovered_host_labels_dir=tmp_path / "discovered_host_labels",
        inventorized_host_labels_dir=tmp_path / "inventorized_host_labels",
        debug=True,
    )

    assert {
        host_name: {e.output for e in entries} for host_name, entries in preview.table.items()
    } == {
        CLUSTER: {repr(cluster)},
        NODE_1: {repr(RealHost(NODE_1))},
        NODE_2: {repr(RealHost(NODE_2))},
    }


def test_discovery_that_only_updates_host_labels_reports_how_they_changed(tmp_path: Path) -> None:
    _write_host_labels(tmp_path, NODE_1, {"os": "linux", "env": "prod"})

    report = _discover_node(
        tmp_path,
        agent_rows=[["Alpha"]],
        settings=_HOST_LABELS_ONLY,
        host_label_plugins=_finding_host_labels({"os": "linux", "role": "db"}),
    )

    assert report.host_labels == TransitionCounter(new=1, changed=0, removed=1, kept=1)


def test_periodic_discovery_that_only_updates_host_labels_activates_a_new_host_label(
    tmp_path: Path,
) -> None:
    result = _discover_node_periodically(
        tmp_path,
        agent_rows=[["Alpha"]],
        settings=_HOST_LABELS_ONLY,
        host_label_plugins=_finding_host_labels({"role": "db"}),
    )

    assert result.activate


def test_periodic_discovery_of_a_node_queues_its_clusters_when_its_host_labels_change(
    tmp_path: Path,
) -> None:
    _write_host_labels(tmp_path, NODE_1, {"role": "web"})

    _discover_node_periodically(
        tmp_path,
        agent_rows=[["Alpha"]],
        settings=_HOST_LABELS_ONLY,
        host_label_plugins=_finding_host_labels({"role": "db"}),
        clusters_of_host=(CLUSTER, _OTHER_CLUSTER),
    )

    assert set(_autodiscovery_queue(tmp_path)) == {CLUSTER, _OTHER_CLUSTER}


def test_periodic_discovery_of_a_node_that_changes_only_its_services_queues_no_cluster(
    tmp_path: Path,
) -> None:
    _write_host_labels(tmp_path, NODE_1, {"role": "db"})

    _discover_node_periodically(
        tmp_path,
        agent_rows=[["Alpha"]],
        settings=_TABULA_RASA,
        host_label_plugins=_finding_host_labels({"role": "db"}),
        clusters_of_host=(CLUSTER,),
    )

    assert list(_autodiscovery_queue(tmp_path)) == []


def test_periodic_discovery_of_a_node_queues_no_cluster_that_this_site_does_not_monitor(
    tmp_path: Path,
) -> None:
    _write_host_labels(tmp_path, NODE_1, {"role": "web"})

    _discover_node_periodically(
        tmp_path,
        agent_rows=[["Alpha"]],
        settings=_HOST_LABELS_ONLY,
        host_label_plugins=_finding_host_labels({"role": "db"}),
        clusters_of_host=(CLUSTER, _OTHER_CLUSTER),
        unmonitored_hosts=(_OTHER_CLUSTER,),
    )

    assert list(_autodiscovery_queue(tmp_path)) == [CLUSTER]


def test_periodic_discovery_of_a_node_queues_its_clusters_if_it_fails_after_storing_host_labels(
    tmp_path: Path,
) -> None:
    _write_host_labels(tmp_path, NODE_1, {"role": "web"})

    def fail_after_storing_host_labels() -> None:
        raise RuntimeError("discovery failed")

    discovery = _discover_node_periodically(
        tmp_path,
        agent_rows=[["Alpha"]],
        settings=_TABULA_RASA,
        host_label_plugins=_finding_host_labels({"role": "db"}),
        clusters_of_host=(CLUSTER,),
        clear_ruleset_matcher_caches=fail_after_storing_host_labels,
        debug=False,
    )

    assert (discovery.error, list(_autodiscovery_queue(tmp_path))) == (True, [CLUSTER])
