#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

import json
from typing import Any

from cmk.agent_based.v2 import Metric, Result, Service, State
from cmk.plugins.xenserver.agent_based.xenserver import (
    check_plugin_xenserver_host,
    check_xenserver_host,
    check_xenserver_pool,
    discover_xenserver_host,
    discover_xenserver_pool,
    parse_xenserver,
    Section,
)

_PARAMS: dict[str, Any] = dict(check_plugin_xenserver_host.check_default_parameters or {})


def _host(**overrides: Any) -> dict[str, Any]:
    return {
        "name": "xen1",
        "address": "10.0.0.1",
        "version": "9.0",
        "build": "1",
        "live": True,
        "cpu_count": 4,
        "memory_total": 100.0,
        "memory_free": 15.0,
        "ntp_mode": "DHCP",
        "ntp_servers": [],
        "ntp_synced": True,
        "ntp_status": {"ntp1": "synced"},
        "clock_offset": -0.5,
        "cpu": 50.0,
        "load": 2.0,
        **overrides,
    }


def _section(*hosts: dict[str, Any], perf_error: str | None = None) -> Section:
    section = parse_xenserver(
        [
            [
                json.dumps(
                    {
                        "pool": {"uuid": "pool-uuid", "name": "pool1"},
                        "hosts": {f"uuid-{i}": host for i, host in enumerate(hosts)},
                        "error": None,
                        "perf_error": perf_error,
                    }
                )
            ]
        ]
    )
    assert section is not None
    return section


_ERROR_SECTION = Section(pool=None, hosts={}, error="ConnectionRefusedError: nope", perf_error=None)


def test_discovery() -> None:
    section = _section(_host(), _host(name="xen2"))
    assert list(discover_xenserver_pool(section)) == [Service(item="pool1")]
    assert list(discover_xenserver_host(section)) == [Service(item="xen1"), Service(item="xen2")]


def test_no_discovery_on_agent_error() -> None:
    assert not list(discover_xenserver_pool(_ERROR_SECTION))
    assert not list(discover_xenserver_host(_ERROR_SECTION))


def test_check_pool() -> None:
    assert list(check_xenserver_pool("pool1", _section(_host(), perf_error="xen2: timeout"))) == [
        Result(state=State.OK, summary="1 hosts in pool"),
        Result(state=State.WARN, summary="Performance data incomplete: xen2: timeout"),
    ]


def test_check_agent_error() -> None:
    expected = [
        Result(state=State.UNKNOWN, summary="XenServer agent error: ConnectionRefusedError: nope")
    ]
    assert list(check_xenserver_pool("pool1", _ERROR_SECTION)) == expected
    assert list(check_xenserver_host("xen1", _PARAMS, _ERROR_SECTION)) == expected


def test_check_host() -> None:
    results = list(check_xenserver_host("xen1", _PARAMS, _section(_host())))
    metrics = {r.name: r.value for r in results if isinstance(r, Metric)}
    states = [r.state for r in results if isinstance(r, Result)]
    assert metrics == {"mem_used_percent": 85.0, "util": 50.0, "load1": 2.0, "time_offset": 0.5}
    assert State.WARN in states  # memory usage 85% is above the default warning level of 80%
    assert State.CRIT not in states


def test_check_host_not_live() -> None:
    assert list(check_xenserver_host("xen1", _PARAMS, _section(_host(live=False)))) == [
        Result(state=State.CRIT, summary="Host is not live")
    ]


def test_check_host_ntp_not_synchronized() -> None:
    results = list(check_xenserver_host("xen1", _PARAMS, _section(_host(ntp_synced=False))))
    assert (
        Result(state=State.WARN, summary="NTP not synchronized", details="ntp1: synced") in results
    )
