#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Configure an initial Kubernetes inventory through the Checkmk REST API."""

import fcntl
import json
import logging
import math
import os
import shlex
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from pathlib import Path
from typing import TypedDict

logger = logging.getLogger(__name__)


class RuleProperties(TypedDict, total=False):
    description: str


class HostAttributes(TypedDict, total=False):
    labels: dict[str, str]


class APIExtensions(TypedDict, total=False):
    attributes: HostAttributes
    properties: RuleProperties
    is_running: bool


class APIObject(TypedDict, total=False):
    id: str
    value: list["APIObject"]
    extensions: APIExtensions


class APIError(RuntimeError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status


class CheckmkAPI:
    def __init__(self, site: str, password: str) -> None:
        self.base = f"http://127.0.0.1:5000/{site}/check_mk/api/1.0/"
        self.authorization = f"Bearer cmkadmin {password}"
        self.known_hosts: set[str] | None = None

    def request(
        self, method: str, path: str, body: dict[str, object] | None = None, etag: str | None = None
    ) -> tuple[APIObject, str | None]:
        headers = {"Authorization": self.authorization, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if etag is not None:
            headers["If-Match"] = etag
        request = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            # The URL always uses the fixed local HTTP origin above.
            with urllib.request.urlopen(request, timeout=300) as response:  # nosec B310
                data = response.read()
                return (json.loads(data) if data else {}, response.headers.get("ETag"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode()
            raise APIError(error.code, f"{method} {path}: HTTP {error.code}: {detail}") from error

    def create_host(self, name: str, *, cluster: bool) -> bool:
        if self.known_hosts is None:
            hosts, _ = self.request("GET", "domain-types/host_config/collections/all")
            self.known_hosts = {host["id"] for host in hosts["value"]}
        if name in self.known_hosts:
            return False
        self.request(
            "POST",
            "domain-types/host_config/collections/all",
            {
                "host_name": name,
                "folder": "/",
                "attributes": {
                    "tag_address_family": "no-ip",
                    "tag_agent": "cmk-agent" if cluster else "no-agent",
                    "tag_piggyback": "auto-piggyback" if cluster else "piggyback",
                    "labels": {"checkmk/helm": "kubernetes"},
                },
            },
        )

        self.known_hosts.add(name)
        return True

    def activate(self, site: str) -> None:
        pending, etag = self.request(
            "GET", "domain-types/activation_run/collections/pending_changes"
        )
        if not pending.get("value"):
            return
        activation, _ = self.request(
            "POST",
            "domain-types/activation_run/actions/activate-changes/invoke",
            {"sites": [site], "force_foreign_changes": False, "redirect": False},
            etag=etag,
        )
        path = f"objects/activation_run/{activation['id']}"
        for _ in range(120):
            state, _ = self.request("GET", path)
            if not state["extensions"]["is_running"]:
                remaining, _ = self.request(
                    "GET", "domain-types/activation_run/collections/pending_changes"
                )
                if remaining.get("value"):
                    raise RuntimeError("Activation finished with pending changes; inspect Checkmk")
                return
            time.sleep(2)
        raise TimeoutError("Checkmk activation did not complete within 240 seconds")


def site_command(site: str, *arguments: str) -> None:
    subprocess.run(
        ["su", "-", site, "-c", shlex.join(arguments)], check=True, stdout=subprocess.DEVNULL
    )


def current_object_hosts(
    cluster: str,
    include_terminal: bool = False,
    service_account: Path = Path("/var/run/secrets/kubernetes.io/serviceaccount"),
) -> set[str]:
    context = ssl.create_default_context(cafile=str(service_account / "ca.crt"))
    headers = {"Authorization": "Bearer " + (service_account / "token").read_text().strip()}
    hosts: set[str] = set()
    for kind, path in (
        ("pod", "/api/v1/pods"),
        ("node", "/api/v1/nodes"),
        ("namespace", "/api/v1/namespaces"),
        ("deployment", "/apis/apps/v1/deployments"),
        ("daemonset", "/apis/apps/v1/daemonsets"),
        ("statefulset", "/apis/apps/v1/statefulsets"),
    ):
        request = urllib.request.Request("https://kubernetes.default.svc" + path, headers=headers)
        # The fixed Kubernetes HTTPS origin is authenticated using its mounted CA.
        with urllib.request.urlopen(request, context=context, timeout=60) as response:  # nosec B310
            objects = json.load(response)["items"]
        for item in objects:
            if (
                kind == "pod"
                and not include_terminal
                and item["status"]["phase"] in {"Failed", "Succeeded"}
            ):
                continue
            metadata = item["metadata"]
            namespace = metadata.get("namespace")
            prefix = f"{kind}_{cluster}_" + (f"{namespace}_" if namespace else "")
            hosts.add(prefix + metadata["name"])
    return hosts


def load_inventory(path: Path) -> dict[str, float]:
    if not path.exists():
        return {}
    value = json.loads(path.read_text())
    if not isinstance(value, dict) or not all(
        isinstance(name, str)
        and not isinstance(timestamp, bool)
        and isinstance(timestamp, (int, float))
        and math.isfinite(timestamp)
        and timestamp >= 0
        for name, timestamp in value.items()
    ):
        raise ValueError("Invalid managed inventory state; refusing to prune hosts")
    return value


def expired_hosts(
    managed: dict[str, float], current: set[str], now: float, grace_hours: int
) -> list[str]:
    if grace_hours <= 0:
        return []
    return sorted(
        name
        for name, last_seen in managed.items()
        if name not in current and now - last_seen >= grace_hours * 3600
    )


def synchronize() -> None:
    site = os.environ["CMK_SITE_ID"]
    cluster = os.environ["CMK_CLUSTER_NAME"]
    cluster_host = f"kubernetes-{cluster}"
    password_file = os.environ.get("CMK_API_PASSWORD_FILE")
    password = (
        Path(password_file).read_text().strip() if password_file else os.environ["CMK_PASSWORD"]
    )
    api = CheckmkAPI(site, password)
    pending, _ = api.request("GET", "domain-types/activation_run/collections/pending_changes")
    if pending.get("value"):
        raise RuntimeError("Pending Checkmk changes exist; refusing unattended activation")
    state_file = Path("/omd/sites") / site / "var" / "kubernetes-inventory.json"
    managed = load_inventory(state_file)
    now = time.time()
    api.create_host(cluster_host, cluster=True)
    rules, _ = api.request(
        "GET", "domain-types/rule/collections/all?ruleset_name=datasource_programs"
    )
    description = f"Helm Kubernetes inventory: {cluster}"
    if not any(
        rule["extensions"]["properties"].get("description") == description
        for rule in rules["value"]
    ):
        api.request(
            "POST",
            "domain-types/rule/collections/all",
            {
                "folder": "/",
                "ruleset": "datasource_programs",
                "properties": {"description": description},
                "value_raw": repr(
                    shlex.join(
                        ["env", f"CMK_CLUSTER_NAME={cluster}", "/opt/checkmk-kubernetes/agent.sh"]
                    )
                ),
                "conditions": {"host_name": {"match_on": [cluster_host], "operator": "one_of"}},
            },
        )
    api.activate(site)
    # Fetch through Checkmk so its regular parser persists the piggyback data.
    site_command(site, "cmk", "-I", cluster_host)
    piggyback = Path("/omd/sites") / site / "tmp" / "check_mk/piggyback"
    current_hosts = current_object_hosts(
        cluster, os.environ.get("CMK_INCLUDE_TERMINAL_PODS", "false") == "true"
    )
    hosts = []
    for directory in sorted(piggyback.iterdir()):
        if directory.name not in current_hosts:
            continue
        if directory.is_dir() and (directory / cluster_host).is_file():
            created = api.create_host(directory.name, cluster=False)
            if created or directory.name in managed:
                managed[directory.name] = now
            hosts.append(directory.name)
    if not hosts:
        raise RuntimeError("The Kubernetes agent produced no piggyback hosts")
    prune_hours = int(os.environ.get("CMK_PRUNE_AFTER_HOURS", "0"))
    for name in expired_hosts(managed, current_hosts, now, prune_hours):
        # Only hosts created by this inventory are candidates for removal.
        try:
            host, etag = api.request("GET", "objects/host_config/" + name)
        except APIError as error:
            if error.status != HTTPStatus.NOT_FOUND:
                raise
            del managed[name]
            continue
        if (
            host["extensions"].get("attributes", {}).get("labels", {}).get("checkmk/helm")
            != "kubernetes"
        ):
            del managed[name]
            continue
        api.request("DELETE", "objects/host_config/" + name, etag=etag)
        del managed[name]
    api.activate(site)
    with tempfile.NamedTemporaryFile(mode="w", dir=state_file.parent, delete=False) as temporary:
        temporary.write(json.dumps(managed, sort_keys=True) + "\n")
        temporary.flush()
        os.fsync(temporary.fileno())
    replacement = Path(temporary.name)
    replacement.chmod(0o644)  # No credentials; the site user must include this in native backups.
    replacement.replace(state_file)
    site_command(site, "cmk", "-I", *hosts)
    site_command(site, "cmk", "-R")
    logger.warning(
        "Kubernetes inventory ready: %(count)d objects and cluster %(host)s.",
        {"count": len(hosts), "host": cluster_host},
    )


def main() -> None:
    if Path("/omd/sites/.checkmk-maintenance").exists():
        return
    site = os.environ["CMK_SITE_ID"]
    lock_path = Path("/omd/sites") / site / "var" / "kubernetes-inventory.lock"
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.warning("An inventory or backup is already running")
            return
        synchronize()


if __name__ == "__main__":
    main()
