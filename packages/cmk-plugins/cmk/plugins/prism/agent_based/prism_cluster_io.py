#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# ported by (c) Andreas Doehler <andreas.doehler@bechtle.com/andreas.doehler@gmail.com>

from collections.abc import Mapping

from cmk.agent_based.v2 import (
    check_levels,
    CheckPlugin,
    CheckResult,
    DiscoveryResult,
    Service,
)

Section = Mapping[str, object]
Params = Mapping[str, tuple[float, float]]

_BANDWIDTH = "controller_io_bandwidth_kBps"
_IOPS = "controller_num_iops"
_LATENCY = "controller_avg_io_latency_usecs"


def _stats(section: Section) -> Mapping[str, object]:
    stats = section.get("stats")
    return stats if isinstance(stats, Mapping) else {}


def _stat(section: Section, key: str) -> float | None:
    if (raw := _stats(section).get(key)) is None:
        return None
    return float(str(raw))


def discovery_prism_cluster_io(section: Section) -> DiscoveryResult:
    if {_BANDWIDTH, _IOPS, _LATENCY} <= _stats(section).keys():
        yield Service()


def check_prism_cluster_io(params: Params, section: Section) -> CheckResult:
    if (bandwidth_kbps := _stat(section, _BANDWIDTH)) is not None:
        yield from check_levels(
            bandwidth_kbps / 10000,
            levels_upper=("fixed", params["io"]),
            metric_name="prism_cluster_iobw",
            label="I/O Bandwidth",
            render_func=lambda d: f"{d:.2f} MB/s",
        )

    if (iops := _stat(section, _IOPS)) is not None:
        yield from check_levels(
            iops / 10000,
            levels_upper=("fixed", params["iops"]),
            metric_name="prism_cluster_iops",
            label="IOPS",
        )

    if (latency_usecs := _stat(section, _LATENCY)) is not None:
        yield from check_levels(
            latency_usecs / 1000,
            levels_upper=("fixed", params["iolat"]),
            metric_name="prism_cluster_iolatency",
            label="I/O Latency",
            render_func=lambda d: f"{d:.1f} ms",
        )


check_plugin_prism_cluster_io = CheckPlugin(
    name="prism_cluster_io",
    service_name="NTNX Cluster Controller IO",
    sections=["prism_info"],
    discovery_function=discovery_prism_cluster_io,
    check_function=check_prism_cluster_io,
    check_default_parameters={
        "io": (500.0, 1000.0),
        "iops": (10000, 20000),
        "iolat": (500.0, 1000.0),
    },
    check_ruleset_name="prism_cluster_io",
)
