#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

import json
from collections.abc import Mapping
from typing import Any

import pytest
import requests
import responses

from cmk.plugins.xenserver.special_agent.agent_xenserver import (
    collect,
    parse_rrd,
    parse_server_time,
    XenApiClient,
    XenApiError,
)

_URL = "https://xen.example.com"

_RESULTS: Mapping[str, object] = {
    "session.login_with_password": "OpaqueRef:session",
    "pool.get_all": ["OpaqueRef:pool"],
    "pool.get_record": {"uuid": "pool-uuid", "name_label": "pool1"},
    "pool.get_master": "OpaqueRef:host",
    "host.get_all_records": {
        "OpaqueRef:host": {
            "uuid": "host-uuid",
            "name_label": "xen1",
            "address": "10.0.0.1",
            "metrics": "OpaqueRef:metrics",
            "software_version": {"product_version": "9.0", "build_number": "1"},
            "cpu_info": {"cpu_count": "8"},
            "ntp_mode": "Custom",
            "ntp_custom_servers": ["ntp1"],
        }
    },
    "host_metrics.get_all_records": {
        "OpaqueRef:metrics": {"live": True, "memory_total": "1000", "memory_free": "250"}
    },
    "host.get_ntp_synchronized": True,
    "host.get_ntp_servers_status": {"ntp1": "synced"},
    "host.get_servertime": "20260101T12:00:00Z",
    "session.logout": "",
}


def _jsonrpc(request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
    assert request.body is not None
    call = json.loads(request.body)
    return (
        200,
        {},
        json.dumps({"jsonrpc": "2.0", "result": _RESULTS[call["method"]], "id": call["id"]}),
    )


@responses.activate
def test_collect() -> None:
    responses.add_callback(responses.POST, f"{_URL}/jsonrpc", callback=_jsonrpc)
    responses.get(
        f"{_URL}/rrd_updates",
        json={
            "meta": {
                "legend": ["AVERAGE:host:host-uuid:cpu_avg", "AVERAGE:host:host-uuid:loadavg"]
            },
            "data": [{"t": 1, "values": [0.5, 2.0]}],
        },
    )

    document = collect(XenApiClient(_URL, verify=True), "user", "secret")

    host = document["hosts"]["host-uuid"]
    assert document["pool"] == {"uuid": "pool-uuid", "name": "pool1"}
    assert document["perf_error"] is None
    assert (host["name"], host["cpu_count"], host["memory_free"]) == ("xen1", 8, 250.0)
    assert (host["cpu"], host["load"], host["ntp_synced"]) == (50.0, 2.0, True)
    assert json.loads(responses.calls[0].request.body or "")["params"] == [
        "user",
        "secret",
        "1.0",
        "checkmk",
    ]
    assert json.loads(responses.calls[-1].request.body or "")["method"] == "session.logout"


@responses.activate
def test_api_error() -> None:
    responses.post(
        f"{_URL}/jsonrpc",
        json={
            "jsonrpc": "2.0",
            "error": {"code": 1, "message": "SESSION_AUTHENTICATION_FAILED", "data": ["user"]},
            "id": 1,
        },
    )
    with pytest.raises(XenApiError, match="SESSION_AUTHENTICATION_FAILED user"):
        XenApiClient(_URL, verify=True).call("session.login_with_password", "user", "wrong")


def _hosts() -> dict[str, dict[str, Any]]:
    return {"uuid-a": {"cpu": None, "load": None}, "uuid-b": {"cpu": None, "load": None}}


def test_parse_rrd_uses_latest_sample_of_known_hosts() -> None:
    hosts = _hosts()
    parse_rrd(
        {
            "meta": {
                "legend": [
                    "AVERAGE:host:uuid-a:cpu_avg",
                    "AVERAGE:host:uuid-a:loadavg",
                    "AVERAGE:host:uuid-unknown:cpu_avg",
                    "AVERAGE:vm:uuid-a:cpu0",
                ]
            },
            "data": [
                {"t": 200, "values": [0.25, 1.5, 0.9, 0.9]},
                {"t": 100, "values": [0.75, 3.0, 0.9, 0.9]},
            ],
        },
        hosts,
    )
    assert hosts == {"uuid-a": {"cpu": 25.0, "load": 1.5}, "uuid-b": {"cpu": None, "load": None}}


def test_parse_rrd_ignores_non_finite_values() -> None:
    hosts = _hosts()
    parse_rrd(
        {
            "meta": {"legend": ["AVERAGE:host:uuid-a:cpu_avg"]},
            "data": [{"t": 1, "values": ["NaN"]}],
        },
        hosts,
    )
    assert hosts["uuid-a"]["cpu"] == 0.0


def test_parse_rrd_without_data_raises() -> None:
    with pytest.raises(RuntimeError, match="no data rows"):
        parse_rrd({"meta": {"legend": []}, "data": []}, _hosts())


def test_parse_server_time() -> None:
    assert parse_server_time("20260101T12:00:00Z") == 1767268800.0


def test_parse_server_time_invalid() -> None:
    with pytest.raises(RuntimeError, match="unexpected host time format"):
        parse_server_time("yesterday")
