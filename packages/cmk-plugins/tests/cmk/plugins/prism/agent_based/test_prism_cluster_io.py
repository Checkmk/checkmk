#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from collections.abc import Callable, Mapping, Sequence

import pytest

from cmk.agent_based.v2 import Metric, Result, Service, State, StringTable
from cmk.plugins.prism.agent_based.prism_cluster_io import (
    check_prism_cluster_io,
    discovery_prism_cluster_io,
)
from cmk.plugins.prism.agent_based.prism_info import parse_prism_info_v4

SECTION = {
    "stats": {
        "controller_avg_io_latency_usecs": "1246",
        "controller_avg_read_io_latency_usecs": "321",
        "controller_avg_read_io_size_kbytes": "44",
        "controller_avg_write_io_latency_usecs": "1406",
        "controller_avg_write_io_size_kbytes": "81",
        "controller_io_bandwidth_kBps": "33307",
        "controller_num_io": "13153",
        "controller_num_iops": "438",
        "controller_num_random_io": "-1",
        "controller_num_read_io": "1943",
        "controller_num_read_iops": "64",
        "controller_num_seq_io": "-1",
        "controller_num_write_io": "11210",
        "controller_num_write_iops": "373",
        "controller_random_io_ppm": "-1",
        "controller_read_io_bandwidth_kBps": "2869",
        "controller_read_io_ppm": "147722",
        "controller_seq_io_ppm": "-1",
        "controller_timespan_usecs": "30000000",
        "controller_write_io_bandwidth_kBps": "30437",
        "controller_write_io_ppm": "852277",
        "hypervisor_avg_io_latency_usecs": "0",
        "hypervisor_avg_read_io_latency_usecs": "0",
        "hypervisor_avg_write_io_latency_usecs": "0",
        "hypervisor_cpu_usage_ppm": "135137",
        "hypervisor_io_bandwidth_kBps": "0",
        "hypervisor_memory_usage_ppm": "737407",
        "hypervisor_read_io_bandwidth_kBps": "0",
        "hypervisor_timespan_usecs": "29824927",
    },
}


@pytest.mark.parametrize(
    ["section", "expected_discovery_result"],
    [
        pytest.param(
            SECTION,
            [
                Service(),
            ],
            id="The check is discovered if the cluster provides stats data.",
        ),
        pytest.param(
            {},
            [],
            id="If there is no stats data, nothing is discovered.",
        ),
    ],
)
def test_discovery_prism_cluster_io(
    section: Mapping[str, object],
    expected_discovery_result: Sequence[Service],
) -> None:
    assert list(discovery_prism_cluster_io(section)) == expected_discovery_result


IO_PARAMS = {"io": (500.0, 1000.0), "iops": (10000, 20000), "iolat": (500.0, 1000.0)}


def test_legacy_cluster_io_is_in_the_units_of_prism() -> None:
    assert list(check_prism_cluster_io(params=IO_PARAMS, section=SECTION)) == [
        Result(state=State.OK, summary="I/O Bandwidth: 33.3 MB/s"),
        Metric("prism_cluster_iobw", 33307000.0, levels=(500000000.0, 1000000000.0)),
        Result(state=State.OK, summary="IOPS: 438"),
        Metric("prism_cluster_iops", 438.0, levels=(10000.0, 20000.0)),
        Result(state=State.OK, summary="I/O Latency: 1 millisecond"),
        Metric("prism_cluster_iolatency", 0.001246, levels=(0.5, 1.0)),
    ]


def test_levels_apply_to_the_iops_of_prism() -> None:
    section = {"stats": {"controller_num_iops": "12000"}}

    assert list(check_prism_cluster_io(params=IO_PARAMS, section=section)) == [
        Result(state=State.WARN, summary="IOPS: 12000 (warn/crit at 10000/20000)"),
        Metric("prism_cluster_iops", 12000.0, levels=(10000.0, 20000.0)),
    ]


def test_legacy_value_without_data_is_not_shown() -> None:
    section = {"stats": {"controller_num_iops": "-1"}}

    assert not list(check_prism_cluster_io(params=IO_PARAMS, section=section))


def test_v4_cluster_io_is_its_newest_samples(
    v4_cluster_section: Callable[[str], StringTable],
) -> None:
    section = parse_prism_info_v4(v4_cluster_section("cluster-a"))

    assert list(check_prism_cluster_io(params=IO_PARAMS, section=section)) == [
        Result(state=State.OK, summary="I/O Bandwidth: 9.59 MB/s"),
        Metric("prism_cluster_iobw", 9594000.0, levels=(500000000.0, 1000000000.0)),
        Result(state=State.OK, summary="IOPS: 237"),
        Metric("prism_cluster_iops", 237.0, levels=(10000.0, 20000.0)),
        Result(state=State.OK, summary="I/O Latency: 1 millisecond"),
        Metric("prism_cluster_iolatency", 0.001009, levels=(0.5, 1.0)),
    ]


def test_v4_idle_cluster_shows_zero_io() -> None:
    sample = [{"value": 0, "timestamp": "2026-10-28T15:00:00Z"}]
    idle = {
        "stats": {
            "ioBandwidthKbps": sample,
            "controllerNumIops": sample,
            "controllerAvgIoLatencyUsecs": sample,
        }
    }

    section = parse_prism_info_v4([[json.dumps(idle)]])

    assert list(check_prism_cluster_io(params=IO_PARAMS, section=section)) == [
        Result(state=State.OK, summary="I/O Bandwidth: 0.00 B/s"),
        Metric("prism_cluster_iobw", 0.0, levels=(500000000.0, 1000000000.0)),
        Result(state=State.OK, summary="IOPS: 0"),
        Metric("prism_cluster_iops", 0.0, levels=(10000.0, 20000.0)),
        Result(state=State.OK, summary="I/O Latency: 0 seconds"),
        Metric("prism_cluster_iolatency", 0.0, levels=(0.5, 1.0)),
    ]
