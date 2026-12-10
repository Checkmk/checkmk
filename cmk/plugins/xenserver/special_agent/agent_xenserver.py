#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

"""agent_xenserver

Checkmk special agent for Citrix XenServer pools.

Reads the pool name, host status, host performance counters (CPU, memory, load) and
host clock/NTP state from the XenAPI of the pool master and prints them as one JSON
document. Nothing has to be installed on the XenServer hosts.
"""

import argparse
import json
import math
import re
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, UTC
from typing import Any

import requests
import urllib3

from cmk.password_store.v1 import parser_add_secret_option, resolve_secret_option

SECTION_HEADER = "<<<xenserver:sep(0)>>>"
PASSWORD_OPTION = "password"
TIMEOUT = 30


def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--debug", action="store_true", help="Raise Python exceptions")
    parser.add_argument(
        "--url", required=True, help="XenServer pool master, e.g. https://xen.example.com"
    )
    parser.add_argument(
        "--disable-cert-verification",
        action="store_true",
        help="Do not verify the XenServer SSL certificate",
    )
    parser.add_argument("--username", required=True, help="XenAPI user name")
    parser_add_secret_option(
        parser,
        long=f"--{PASSWORD_OPTION}",
        help="XenAPI password",
        required=True,
    )
    return parser.parse_args(argv)


class XenApiError(RuntimeError):
    pass


class XenApiClient:
    """Minimal client for the JSON-RPC interface of the XenAPI."""

    def __init__(self, url: str, verify: bool) -> None:
        self.base_url = url.rstrip("/")
        self._session = requests.Session()
        self._session.verify = verify
        self._call_id = 0

    def call(self, method: str, *params: object) -> Any:
        self._call_id += 1
        response = self._session.post(
            f"{self.base_url}/jsonrpc",
            json={"jsonrpc": "2.0", "method": method, "params": params, "id": self._call_id},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        body = response.json()
        if (error := body.get("error")) is not None:
            raise XenApiError(
                " ".join([str(error.get("message", "unknown_error")), *error.get("data", [])])
            )
        return body["result"]

    def get_json(self, url: str, params: Mapping[str, str | int]) -> Any:
        response = self._session.get(
            url, params=params, headers={"Accept": "application/json"}, timeout=TIMEOUT
        )
        response.raise_for_status()
        return response.json()


def _num(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except TypeError, ValueError:
        return 0.0
    return number if math.isfinite(number) else 0.0


def parse_server_time(value: str) -> float:
    """Converts the XenAPI host time (UTC, e.g. "20260101T12:00:00Z") to a UNIX timestamp."""
    match = re.match(r"(\d{8}T\d{2}:\d{2}:\d{2})", value)
    if not match:
        raise RuntimeError(f"unexpected host time format: {value}")
    return datetime.strptime(match.group(1), "%Y%m%dT%H:%M:%S").replace(tzinfo=UTC).timestamp()


def _server_time(client: XenApiClient, session_ref: str, host_ref: str) -> float:
    return parse_server_time(str(client.call("host.get_servertime", session_ref, host_ref)))


def parse_rrd(rrd: Mapping[str, Any], hosts: Mapping[str, dict[str, Any]]) -> None:
    """Stores the latest CPU and load sample of each known host in `hosts`."""
    rows = rrd.get("data", [])
    if not rows:
        raise RuntimeError("no data rows in rrd_updates")
    latest = max(rows, key=lambda row: _num(row.get("t")))
    for name, raw_value in zip(rrd["meta"]["legend"], latest["values"]):
        parts = name.split(":")
        if len(parts) < 4 or parts[1] != "host" or parts[2] not in hosts:
            continue
        counter = ":".join(parts[3:])
        value = _num(raw_value)
        if counter == "cpu_avg":
            hosts[parts[2]]["cpu"] = round(value * 100, 2)
        elif counter == "loadavg":
            hosts[parts[2]]["load"] = round(value, 2)


def collect(client: XenApiClient, username: str, password: str) -> dict[str, Any]:
    session_ref = client.call("session.login_with_password", username, password, "1.0", "checkmk")
    try:
        pool_ref = client.call("pool.get_all", session_ref)[0]
        pool = client.call("pool.get_record", session_ref, pool_ref)
        master = client.call("pool.get_master", session_ref, pool_ref)
        host_records = client.call("host.get_all_records", session_ref)
        host_metrics = client.call("host_metrics.get_all_records", session_ref)

        hosts: dict[str, dict[str, Any]] = {}
        for ref, record in host_records.items():
            metrics = host_metrics.get(record["metrics"], {})
            live = bool(metrics.get("live"))
            software = record.get("software_version", {})
            hosts[record["uuid"]] = {
                "name": record["name_label"],
                "address": record["address"],
                "version": software.get("product_version", "Unknown"),
                "build": software.get("build_number", ""),
                "live": live,
                "cpu_count": int(_num(record.get("cpu_info", {}).get("cpu_count"))),
                "memory_total": _num(metrics.get("memory_total")),
                "memory_free": _num(metrics.get("memory_free")),
                "ntp_mode": record.get("ntp_mode", ""),
                "ntp_servers": record.get("ntp_custom_servers", []),
                "ntp_synced": (
                    bool(client.call("host.get_ntp_synchronized", session_ref, ref))
                    if live
                    else None
                ),
                "ntp_status": (
                    client.call("host.get_ntp_servers_status", session_ref, ref) if live else {}
                ),
                "clock_offset": (
                    _server_time(client, session_ref, ref) - time.time() if live else None
                ),
                "cpu": None,
                "load": None,
            }

        perf_errors: list[str] = []
        for ref, record in host_records.items():
            host = hosts[record["uuid"]]
            if not host["live"]:
                continue
            root = client.base_url if ref == master else f"https://{host['address']}"
            try:
                start = _server_time(client, session_ref, ref) - 10
                rrd = client.get_json(
                    f"{root}/rrd_updates",
                    {
                        "session_id": session_ref,
                        "start": int(start),
                        "cf": "AVERAGE",
                        "host": "true",
                    },
                )
                parse_rrd(rrd, hosts)
            except Exception as exc:  # one host without performance data must not hide the others
                perf_errors.append(f"{host['name']}: {type(exc).__name__} {exc}")

        return {
            "pool": {"uuid": pool["uuid"], "name": pool["name_label"] or pool["uuid"]},
            "hosts": hosts,
            "error": None,
            "perf_error": "; ".join(perf_errors) or None,
        }
    finally:
        client.call("session.logout", session_ref)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_arguments(sys.argv[1:] if argv is None else argv)
    if args.disable_cert_verification:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    try:
        document = collect(
            XenApiClient(args.url, verify=not args.disable_cert_verification),
            args.username,
            resolve_secret_option(args, PASSWORD_OPTION).reveal(),
        )
    except Exception as exc:  # reported by the services instead of failing the agent run
        if args.debug:
            raise
        document = {
            "pool": None,
            "hosts": {},
            "error": f"{type(exc).__name__}: {exc}",
            "perf_error": None,
        }

    sys.stdout.write(f"{SECTION_HEADER}\n{json.dumps(document, sort_keys=True)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
