#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.graphing.v1 import metrics, Title

UNIT_TIME = metrics.Unit(metrics.TimeNotation())
UNIT_BYTES = metrics.Unit(metrics.IECNotation("B"))
UNIT_PERCENTAGE = metrics.Unit(metrics.DecimalNotation("%"))
UNIT_BYTES_PER_SECOND = metrics.Unit(metrics.IECNotation("B/s"))
UNIT_COUNTER = metrics.Unit(metrics.DecimalNotation(""), metrics.StrictPrecision(2))
UNIT_COUNT = metrics.Unit(metrics.DecimalNotation(""), metrics.StrictPrecision(0))

metric_pd_exclusivesnapshot = metrics.Metric(
    name="pd_exclusivesnapshot",
    title=Title("Exclusive snapshot usage"),
    unit=UNIT_BYTES,
    color=metrics.Color.CYAN,
)
metric_pd_bandwidth_tx = metrics.Metric(
    name="pd_bandwidth_tx",
    title=Title("Transmitted bandwidth"),
    unit=UNIT_BYTES_PER_SECOND,
    color=metrics.Color.RED,
)
metric_pd_bandwidth_rx = metrics.Metric(
    name="pd_bandwidth_rx",
    title=Title("Received bandwidth"),
    unit=UNIT_BYTES_PER_SECOND,
    color=metrics.Color.GREEN,
)
metric_prism_cluster_mem_used = metrics.Metric(
    name="prism_cluster_mem_used",
    title=Title("Used"),
    unit=UNIT_PERCENTAGE,
    color=metrics.Color.LIGHT_GREEN,
)
metric_prism_cluster_iobw = metrics.Metric(
    name="prism_cluster_iobw",
    title=Title("I/O bandwidth"),
    unit=UNIT_BYTES_PER_SECOND,
    color=metrics.Color.LIGHT_GREEN,
)
metric_prism_cluster_iops = metrics.Metric(
    name="prism_cluster_iops",
    title=Title("IOPS"),
    unit=UNIT_COUNTER,
    color=metrics.Color.LIGHT_GREEN,
)
metric_prism_cluster_iolatency = metrics.Metric(
    name="prism_cluster_iolatency",
    title=Title("Latency"),
    unit=UNIT_TIME,
    color=metrics.Color.LIGHT_GREEN,
)
metric_prism_protection_policy_vms = metrics.Metric(
    name="prism_protection_policy_vms",
    title=Title("Protected VMs"),
    unit=UNIT_COUNT,
    color=metrics.Color.BLUE,
)
metric_dedup_ratio = metrics.Metric(
    name="dedup_ratio",
    title=Title("Deduplication ratio"),
    unit=UNIT_COUNTER,
    color=metrics.Color.BLUE,
)
