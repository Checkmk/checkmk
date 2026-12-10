#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cmk.agent_based.v2 import (
    AgentSection,
    check_levels,
    CheckPlugin,
    CheckResult,
    DiscoveryResult,
    LevelsT,
    Metric,
    render,
    Result,
    Service,
    State,
    StringTable,
)


@dataclass(frozen=True)
class Section:
    pool: Mapping[str, Any] | None
    hosts: Mapping[str, Mapping[str, Any]]
    error: str | None
    perf_error: str | None

    def hosts_by_name(self) -> Mapping[str, Mapping[str, Any]]:
        return {host["name"]: host for host in self.hosts.values()}


def parse_xenserver(string_table: StringTable) -> Section | None:
    if not string_table or not string_table[0]:
        return None
    document = json.loads(string_table[0][0])
    return Section(
        pool=document.get("pool"),
        hosts=document.get("hosts", {}),
        error=document.get("error"),
        perf_error=document.get("perf_error"),
    )


agent_section_xenserver = AgentSection(
    name="xenserver",
    parse_function=parse_xenserver,
)


def _agent_error(error: str) -> Result:
    return Result(state=State.UNKNOWN, summary=f"XenServer agent error: {error}")


def discover_xenserver_pool(section: Section) -> DiscoveryResult:
    if section.error is None and section.pool:
        yield Service(item=section.pool["name"])


def check_xenserver_pool(item: str, section: Section) -> CheckResult:
    if section.error is not None:
        yield _agent_error(section.error)
        return
    if not section.pool or section.pool["name"] != item:
        return
    yield Result(state=State.OK, summary=f"{len(section.hosts)} hosts in pool")
    if section.perf_error:
        yield Result(state=State.WARN, summary=f"Performance data incomplete: {section.perf_error}")


check_plugin_xenserver_pool = CheckPlugin(
    name="xenserver_pool",
    sections=["xenserver"],
    service_name="XenServer Pool %s",
    discovery_function=discover_xenserver_pool,
    check_function=check_xenserver_pool,
)


def discover_xenserver_host(section: Section) -> DiscoveryResult:
    if section.error is None:
        for name in section.hosts_by_name():
            yield Service(item=name)


def check_xenserver_host(item: str, params: Mapping[str, Any], section: Section) -> CheckResult:
    if section.error is not None:
        yield _agent_error(section.error)
        return
    if (host := section.hosts_by_name().get(item)) is None:
        return

    if not host["live"]:
        yield Result(state=State.CRIT, summary="Host is not live")
        return

    upper: Mapping[str, LevelsT[float]] = params
    if (total := host["memory_total"]) > 0:
        yield from check_levels(
            100.0 * (total - host["memory_free"]) / total,
            levels_upper=upper.get("memory_upper"),
            metric_name="mem_used_percent",
            render_func=render.percent,
            label="Memory usage",
        )
        yield Result(state=State.OK, notice=f"Memory total: {render.bytes(total)}")

    if host["cpu"] is not None:
        yield from check_levels(
            host["cpu"],
            levels_upper=upper.get("cpu_upper"),
            metric_name="util",
            render_func=render.percent,
            label="CPU utilization",
        )

    if host["load"] is not None:
        yield Metric("load1", host["load"])
        if host["cpu_count"] > 0:
            yield from check_levels(
                host["load"] / host["cpu_count"],
                levels_upper=upper.get("load_per_cpu_upper"),
                render_func=lambda v: f"{v:.2f}",
                label="Load per CPU",
            )

    if host["clock_offset"] is not None:
        yield from check_levels(
            abs(host["clock_offset"]),
            levels_upper=upper.get("clock_offset_upper"),
            metric_name="time_offset",
            render_func=render.time_offset,
            label="Clock offset to Checkmk server",
        )
        servers = ", ".join(host["ntp_servers"]) or "none"
        yield Result(state=State.OK, notice=f"NTP mode: {host['ntp_mode']}, servers: {servers}")

    if host["ntp_synced"] is not None:
        status = (
            ", ".join(f"{server}: {state}" for server, state in sorted(host["ntp_status"].items()))
            or "no servers"
        )
        if host["ntp_synced"]:
            yield Result(state=State.OK, summary="NTP synchronized", details=status)
        else:
            yield Result(state=State.WARN, summary="NTP not synchronized", details=status)


check_plugin_xenserver_host = CheckPlugin(
    name="xenserver_host",
    sections=["xenserver"],
    service_name="XenServer Host %s",
    discovery_function=discover_xenserver_host,
    check_function=check_xenserver_host,
    check_default_parameters={
        "memory_upper": ("fixed", (80.0, 90.0)),
        "cpu_upper": ("fixed", (80.0, 90.0)),
        "load_per_cpu_upper": ("fixed", (3.0, 4.0)),
        "clock_offset_upper": ("fixed", (30.0, 60.0)),
    },
    check_ruleset_name="xenserver_host",
)
