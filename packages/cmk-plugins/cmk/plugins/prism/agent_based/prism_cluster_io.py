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
    render,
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
    # The legacy API reports -1 if it has no data
    if (raw := _stats(section).get(key)) is None or (value := float(str(raw))) < 0:
        return None
    return value


def _scaled(levels: tuple[float, float], factor: float) -> tuple[float, float]:
    return levels[0] * factor, levels[1] * factor


def discovery_prism_cluster_io(section: Section) -> DiscoveryResult:
    if {_BANDWIDTH, _IOPS, _LATENCY} <= _stats(section).keys():
        yield Service()


def check_prism_cluster_io(params: Params, section: Section) -> CheckResult:
    if (bandwidth_kbps := _stat(section, _BANDWIDTH)) is not None:
        yield from check_levels(
            bandwidth_kbps * 1000,
            levels_upper=("fixed", _scaled(params["io"], 1000**2)),
            metric_name="prism_cluster_iobw",
            label="I/O Bandwidth",
            render_func=render.iobandwidth,
        )

    if (iops := _stat(section, _IOPS)) is not None:
        yield from check_levels(
            iops,
            levels_upper=("fixed", params["iops"]),
            metric_name="prism_cluster_iops",
            label="IOPS",
            render_func=lambda v: f"{v:.0f}",
        )

    if (latency_usecs := _stat(section, _LATENCY)) is not None:
        yield from check_levels(
            latency_usecs / 1000**2,
            levels_upper=("fixed", _scaled(params["iolat"], 1 / 1000)),
            metric_name="prism_cluster_iolatency",
            label="I/O Latency",
            render_func=render.timespan,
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
