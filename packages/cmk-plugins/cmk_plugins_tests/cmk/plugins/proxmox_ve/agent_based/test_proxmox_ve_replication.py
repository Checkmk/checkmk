#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import json

import pytest

from cmk.agent_based.v2 import (
    CheckResult,
    DiscoveryResult,
    FixedLevelsT,
    NoLevelsT,
    Result,
    Service,
    State,
)
from cmk.plugins.proxmox_ve.agent_based.proxmox_ve_replication import (
    _check_replications_with_no_errors,
    check_proxmox_ve_replication,
    discover_proxmox_ve_replication,
    Params,
    parse_proxmox_ve_replication,
)
from cmk.plugins.proxmox_ve.lib.node_info import NodeStatus, SectionNodeInfo, SubscriptionInfo
from cmk.plugins.proxmox_ve.lib.replication import Replication, SectionReplication


def test_parse_proxmox_ve_replication() -> None:
    raw = {
        "node": "node1",
        "cluster": "cluster1",
        "replications": [
            {
                "id": "r1",
                "source": "local-lvm:vm-100-disk-1",
                "target": "node2",
                "schedule": "*/5 * * * *",
                "last_sync": 1700000000,
                "last_try": 1700000300,
                "next_sync": 1700000600,
                "duration": 300.0,
                "error": "Connection timed out",
            },
        ],
        "cluster_has_replications": True,
    }

    assert parse_proxmox_ve_replication([[json.dumps(raw)]]) == SectionReplication(
        node="node1",
        cluster="cluster1",
        replications=[
            Replication(
                id="r1",
                source="local-lvm:vm-100-disk-1",
                target="node2",
                schedule="*/5 * * * *",
                last_sync=1700000000,
                last_try=1700000300,
                next_sync=1700000600,
                duration=300.0,
                error="Connection timed out",
            ),
        ],
        cluster_has_replications=True,
    )


SECTION_NO_REPLICATIONS = SectionReplication(
    node="node1",
    cluster="cluster1",
    replications=[],
    cluster_has_replications=True,
)

SECTION_CLUSTER_NO_REPLICATIONS = SectionReplication(
    node="node1",
    cluster="cluster1",
    replications=[],
    cluster_has_replications=False,
)

SECTION_NODE_WITH_NO_CLUSTER = SectionReplication(
    node="node1",
    cluster=None,
    replications=[],
    cluster_has_replications=False,
)

SECTION_WITH_ONE_ERROR = SectionReplication(
    node="node1",
    cluster="cluster1",
    replications=[
        Replication(
            id="r1",
            source="local-lvm:vm-100-disk-1",
            target="node2",
            schedule="*/5 * * * *",
            last_sync=1700000000,
            last_try=1700000300,
            next_sync=1700000600,
            duration=300.0,
            error="Connection timed out",
        ),
    ],
    cluster_has_replications=True,
)

SECTION_WITH_TWO_ERRORS = SectionReplication(
    node="node1",
    cluster="cluster1",
    replications=[
        Replication(
            id="r1",
            source="local-lvm:vm-100-disk-1",
            target="node2",
            schedule="*/5 * * * *",
            last_sync=1700000000,
            last_try=1700000300,
            next_sync=1700000600,
            duration=300.0,
            error="Connection timed out",
        ),
        Replication(
            id="r2",
            source="local-lvm:vm-100-disk-1",
            target="node2",
            schedule="*/5 * * * *",
            last_sync=1700000000,
            last_try=1700000300,
            next_sync=1700000600,
            duration=300.0,
            error="Another issue",
        ),
    ],
    cluster_has_replications=True,
)

# Proxmox VE reports some replication errors as multi-line text (crash group 4866)
SECTION_WITH_MULTILINE_ERROR = SectionReplication(
    node="node1",
    cluster="cluster1",
    replications=[
        Replication(
            id="r1",
            source="node1",
            target="node2",
            schedule="*/5",
            last_sync=0,
            last_try=1700000300,
            next_sync=1700000600,
            duration=1.3,
            error=(
                "No common base snapshot on volume(s) local-zfs:vm-100-disk-0\n"
                "Please remove the problematic volume(s) from the replication target "
                "or delete and re-create the whole job r1"
            ),
        ),
    ],
    cluster_has_replications=True,
)

SECTION_WITH_ONE_REPLICATION = SectionReplication(
    node="node1",
    cluster="cluster1",
    replications=[
        Replication(
            id="r1",
            source="local-lvm:vm-100-disk-1",
            target="node2",
            schedule="*/5 * * * *",
            last_sync=1700000000,
            last_try=1700000300,
            next_sync=1700000600,
            duration=300.0,
            error=None,
        ),
    ],
    cluster_has_replications=True,
)


@pytest.mark.parametrize(
    "section,expected_discovery_result",
    [
        pytest.param(
            SECTION_NO_REPLICATIONS,
            [Service()],
            id="No Replications, but cluster has replications",
        ),
        pytest.param(
            SECTION_CLUSTER_NO_REPLICATIONS,
            [Service()],
            id="Cluster has no replications",
        ),
        pytest.param(
            SECTION_WITH_ONE_ERROR,
            [Service()],
            id="No Replications, but cluster has replications",
        ),
        pytest.param(
            SECTION_WITH_ONE_REPLICATION,
            [Service()],
            id="Cluster has no replications",
        ),
        pytest.param(
            SECTION_NODE_WITH_NO_CLUSTER,
            [],
            id="Node with no cluster -> no service",
        ),
    ],
)
def test_discover_proxmox_ve_replication(
    section: SectionReplication,
    expected_discovery_result: DiscoveryResult,
) -> None:
    assert list(discover_proxmox_ve_replication(section, None)) == expected_discovery_result


@pytest.mark.parametrize(
    "params,section,expected_result",
    [
        pytest.param(
            {
                "time_since_last_replication": ("no_levels", None),
                "no_replications_state": 2,
            },
            SECTION_CLUSTER_NO_REPLICATIONS,
            [Result(state=State.CRIT, summary="Replication jobs not configured")],
            id="Cluster has no replications. CRIT, because of params",
        ),
        pytest.param(
            {
                "time_since_last_replication": ("no_levels", None),
                "no_replications_state": 2,
            },
            SECTION_NO_REPLICATIONS,
            [Result(state=State.OK, summary="No replication jobs found")],
            id="Cluster has replications, but none configured -> OK",
        ),
        pytest.param(
            {
                "time_since_last_replication": ("no_levels", None),
                "no_replications_state": 2,
            },
            SECTION_WITH_ONE_ERROR,
            [
                Result(
                    state=State.CRIT,
                    summary="Replication job: r1: Connection timed out",
                    details=None,
                )
            ],
            id="One replication with error -> CRIT",
        ),
        pytest.param(
            {
                "time_since_last_replication": ("no_levels", None),
                "no_replications_state": 2,
            },
            SECTION_WITH_TWO_ERRORS,
            [
                Result(
                    state=State.CRIT,
                    summary="Replication job: r1: Connection timed out",
                    details="r2: Another issue",
                )
            ],
            id="Two replications with errors -> CRIT",
        ),
        pytest.param(
            {
                "time_since_last_replication": ("no_levels", None),
                "no_replications_state": 2,
            },
            SECTION_WITH_MULTILINE_ERROR,
            [
                Result(
                    state=State.CRIT,
                    summary=(
                        "Replication job: r1: No common base snapshot on volume(s) "
                        "local-zfs:vm-100-disk-0; Please remove the problematic volume(s) "
                        "from the replication target or delete and re-create the whole job r1"
                    ),
                )
            ],
            id="Replication with multi-line error -> CRIT with error on one line",
        ),
    ],
)
def test_check_proxmox_ve_replication(
    params: Params,
    section: SectionReplication,
    expected_result: CheckResult,
) -> None:
    assert list(check_proxmox_ve_replication(params, section, None)) == expected_result


@pytest.mark.parametrize(
    "upper_levels,section,expected_result",
    [
        pytest.param(
            ("no_levels", None),
            SECTION_WITH_ONE_REPLICATION,
            [
                Result(state=State.OK, summary="All replications OK"),
                Result(
                    state=State.OK,
                    summary="Time since last replication: 2 minutes 0 seconds",
                ),
            ],
            id="One replication, no levels -> OK",
        ),
        pytest.param(
            ("fixed", (120, 240)),
            SECTION_WITH_ONE_REPLICATION,
            [
                Result(state=State.OK, summary="All replications OK"),
                Result(
                    state=State.WARN,
                    summary="Time since last replication: 2 minutes 0 seconds (warn/crit at 2 minutes 0 seconds/4 minutes 0 seconds)",
                ),
            ],
            id="One replication, fixed levels -> WARN",
        ),
    ],
)
def test_check_replications_with_no_errors(
    upper_levels: FixedLevelsT[float] | NoLevelsT,
    section: SectionReplication,
    expected_result: CheckResult,
) -> None:
    assert (
        list(
            _check_replications_with_no_errors(
                now=1700000120,
                replications=section.replications,
                upper_levels=upper_levels,
            )
        )
        == expected_result
    )


def test_a_replication_job_without_a_duration_is_checked() -> None:
    raw = {
        "node": "node1",
        "cluster": "cluster1",
        "replications": [
            {
                "id": "100-0",
                "source": "node1",
                "target": "node2",
                "schedule": "*/15",
                "last_sync": 1700000000,
                "last_try": 1700000000,
                "next_sync": 1700000900,
                "fail_count": 0,
            },
        ],
        "cluster_has_replications": True,
    }

    results = list(
        check_proxmox_ve_replication(
            Params(
                time_since_last_replication=("no_levels", None),
                no_replications_state=0,
            ),
            parse_proxmox_ve_replication([[json.dumps(raw)]]),
            None,
        )
    )

    assert results[0] == Result(state=State.OK, summary="All replications OK")


def _node_info(status: NodeStatus) -> SectionNodeInfo:
    return SectionNodeInfo(
        status=status, lxc=[], qemu=[], version="n/a", subscription=SubscriptionInfo()
    )


def test_empty_job_list_on_offline_node_is_unknown() -> None:
    params = Params(time_since_last_replication=("no_levels", None), no_replications_state=0)
    node = _node_info(NodeStatus.OFFLINE)

    results = list(check_proxmox_ve_replication(params, SECTION_NO_REPLICATIONS, node))

    assert results == [
        Result(state=State.UNKNOWN, summary="Node offline, replication status unavailable")
    ]


@pytest.mark.parametrize(
    "status",
    [
        pytest.param(NodeStatus.ONLINE, id="online"),
        pytest.param(NodeStatus.UNKNOWN, id="unknown"),
    ],
)
def test_empty_job_list_is_ok_unless_node_is_explicitly_offline(status: NodeStatus) -> None:
    params = Params(time_since_last_replication=("no_levels", None), no_replications_state=0)
    node = _node_info(status)

    results = list(check_proxmox_ve_replication(params, SECTION_NO_REPLICATIONS, node))

    assert results == [Result(state=State.OK, summary="No replication jobs found")]


def test_cluster_without_replication_keeps_configured_state_on_offline_node() -> None:
    params = Params(time_since_last_replication=("no_levels", None), no_replications_state=2)
    node = _node_info(NodeStatus.OFFLINE)

    results = list(check_proxmox_ve_replication(params, SECTION_CLUSTER_NO_REPLICATIONS, node))

    assert results == [Result(state=State.CRIT, summary="Replication jobs not configured")]


def test_node_info_alone_does_not_discover_replication() -> None:
    node = _node_info(NodeStatus.OFFLINE)

    services = list(discover_proxmox_ve_replication(None, node))

    assert services == []


def test_node_info_alone_does_not_report_replication_status() -> None:
    params = Params(time_since_last_replication=("no_levels", None), no_replications_state=0)
    node = _node_info(NodeStatus.OFFLINE)

    results = list(check_proxmox_ve_replication(params, None, node))

    assert results == []


def test_replication_error_is_still_critical_on_offline_node() -> None:
    params = Params(time_since_last_replication=("no_levels", None), no_replications_state=0)
    node = _node_info(NodeStatus.OFFLINE)

    results = list(check_proxmox_ve_replication(params, SECTION_WITH_ONE_ERROR, node))

    assert results == [
        Result(state=State.CRIT, summary="Replication job: r1: Connection timed out")
    ]
