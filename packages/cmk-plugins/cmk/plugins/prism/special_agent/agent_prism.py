#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="no-any-return"

"""agent_prism

Checkmk special agent for monitoring Nutanix Prism.
"""

import argparse
import base64
import json
import logging
import sys
from collections.abc import Iterable, Mapping, Sequence
from http import HTTPStatus
from typing import Any, NotRequired, TypedDict

import requests

from cmk.plugins.prism.special_agent import arguments
from cmk.plugins.prism.special_agent.session import base_url, new_session
from cmk.server_side_programs.v1 import (
    configure_logging,
    report_agent_crashes,
)

__version__ = "3.0.0-beta.1"

AGENT = "prism"

LOGGING = logging.getLogger(f"agent_{AGENT}")


class GatewayData(TypedDict):
    # TODO: typing should be improved when switching to newer Prism API V4
    containers: dict[str, Any]
    alerts: dict[str, Any]
    cluster: dict[str, Any]
    storage_pools: dict[str, Any]
    vms: dict[str, Any]
    hosts: dict[str, Any]
    # The following data is not query-able on prism central
    # The corresponding endpoints would return: 412 Client Error: PRECONDITION FAILED
    protection_domains: NotRequired[dict[str, Any]]
    remote_support: NotRequired[dict[str, Any]]
    ha: NotRequired[dict[str, Any]]
    hosts_networks: NotRequired[dict[str, Any]]


class SessionManager:
    def __init__(
        self, username: str, password: str, timeout: int, cert_check: bool | str, base_url: str
    ) -> None:
        self._session = new_session(base_url, cert_check)
        auth_encoded = base64.b64encode(f"{username}:{password}".encode()).decode()
        self._session.headers.update({"Authorization": f"Basic {auth_encoded}"})
        self._verify = cert_check is not False
        self._timeout = timeout

    def get(self, url: str, params: dict[str, str] | None = None) -> Any:
        resp = self._session.get(url, params=params, verify=self._verify, timeout=self._timeout)
        resp.raise_for_status()
        return resp.json()


def _is_ahv_exclusive(hosts_obj: Mapping[str, Iterable[Mapping[str, str]]]) -> bool:
    return all(
        host.get("hypervisor_type", "") in ("kAcropolis", "kKvm")
        for host in hosts_obj.get("entities", [])
    )


def parse_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    return arguments.parse_arguments(argv, __doc__)


def fetch_ha(
    session_manager: SessionManager,
    base_url_v2: str,
    hosts_obj: dict[str, Any],  # noqa: ARG001
) -> dict[str, Any]:
    try:
        return session_manager.get(f"{base_url_v2}/ha")
    except requests.exceptions.HTTPError as e:
        if e.response is not None and e.response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR:
            LOGGING.warning("HA endpoint not available, assuming non-HA setup")
            return {}
        raise e


def fetch_from_gateway(
    server: str, port: int, username: str, password: str, timeout: int, cert_check: bool | str
) -> GatewayData:
    LOGGING.info("setup HTTPS connection..")
    url = base_url(server, port)
    session_manager = SessionManager(
        username=username,
        password=password,
        timeout=timeout,
        cert_check=cert_check,
        base_url=url,
    )
    base_url_v1 = f"{url}/PrismGateway/services/rest/v1"
    base_url_v2 = f"{url}/PrismGateway/services/rest/v2.0"

    hosts_obj = session_manager.get(f"{base_url_v2}/hosts")
    hosts_networks = {}
    for element in hosts_obj.get("entities", []):
        networks = session_manager.get(f"{base_url_v2}/hosts/{element['uuid']}/host_nics")
        hosts_networks[element["uuid"]] = networks

    LOGGING.info("fetching data from gateway..")

    cluster = session_manager.get(f"{base_url_v2}/cluster")
    is_prism_central = cluster["multicluster"]
    prism_objects: GatewayData = {
        "containers": session_manager.get(f"{base_url_v1}/containers"),
        "cluster": cluster,
        "alerts": session_manager.get(
            f"{base_url_v2}/alerts", params={"resolved": "false", "acknowledged": "false"}
        ),
        "storage_pools": session_manager.get(f"{base_url_v1}/storage_pools"),
        "vms": session_manager.get(f"{base_url_v1}/vms"),
        "hosts": hosts_obj,
    }
    if not is_prism_central:
        prism_objects.update(
            {
                "protection_domains": session_manager.get(f"{base_url_v2}/protection_domains"),
                "remote_support": session_manager.get(f"{base_url_v2}/cluster/remote_support"),
                "ha": (
                    fetch_ha(session_manager, base_url_v2, hosts_obj)
                    if _is_ahv_exclusive(hosts_obj)
                    else {}
                ),
                "hosts_networks": hosts_networks,
            }
        )

    LOGGING.debug(
        "got %(count)d containers", {"count": len(prism_objects["containers"]["entities"])}
    )
    LOGGING.debug("got %(count)d alerts", {"count": len(prism_objects["alerts"]["entities"])})
    LOGGING.debug("got %(count)d keys", {"count": len(prism_objects["cluster"].keys())})
    LOGGING.debug(
        "got %(count)d entities", {"count": len(prism_objects["storage_pools"]["entities"])}
    )

    return prism_objects


def output_vms(vms: dict[str, Any]) -> None:
    output_entities(vms, "vms")

    for element in vms.get("entities", []):
        sys.stdout.write(f"<<<<{element.get('vmName') or ''}>>>>\n")
        output_entities(element, "vm")
        sys.stdout.write("<<<<>>>>\n")


def output_hosts(hosts: dict[str, Any], hosts_networks: dict[str, Any]) -> None:
    output_entities(hosts, "hosts")
    for element in hosts.get("entities", []):
        sys.stdout.write(f"<<<<{element['name'] or ''}>>>>\n")
        output_entities(element, "host")
        if networks := hosts_networks.get(element["uuid"]):
            output_entities(networks, "host_networks")
        sys.stdout.write("<<<<>>>>\n")


def output_entities(entities: dict[str, Any], target_name: str) -> None:
    sys.stdout.write(f"<<<prism_{target_name}:sep(0)>>>\n")
    sys.stdout.write(f"{json.dumps(entities)}\n")


def agent_prism_main(args: argparse.Namespace) -> int:
    """Establish a connection to a Prism server and process containers, alerts, clusters and
    storage_pools"""
    password = arguments.password(args)
    cert_check = arguments.cert_check(args)

    try:
        gateway_objs = fetch_from_gateway(
            server=args.server,
            port=args.port,
            username=args.username,
            password=password,
            timeout=args.timeout,
            cert_check=cert_check,
        )
    except (
        requests.exceptions.ReadTimeout,
        requests.exceptions.HTTPError,
        requests.exceptions.ConnectionError,
    ):
        LOGGING.exception("Error fetching data from gateway")
        return 1

    output_entities(gateway_objs["containers"], "containers")
    output_entities(gateway_objs["alerts"], "alerts")
    output_entities(gateway_objs["cluster"], "info")
    output_entities(gateway_objs["storage_pools"], "storage_pools")
    output_hosts(gateway_objs["hosts"], gateway_objs.get("hosts_networks", {}))
    output_vms(gateway_objs["vms"])

    for key in ("protection_domains", "remote_support", "ha"):
        if key in gateway_objs and (value := gateway_objs[key]):
            output_entities(value, key)

    LOGGING.info("all done. bye.")
    return 0


@report_agent_crashes(AGENT, __version__)
def main() -> int:
    """Main entry point to be used"""
    args = parse_arguments(sys.argv[1:])
    configure_logging({0: logging.WARNING, 1: logging.INFO}.get(args.verbose, logging.DEBUG))
    return agent_prism_main(args)


if __name__ == "__main__":
    sys.exit(main())
