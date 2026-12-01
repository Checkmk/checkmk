#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""agent_prism_v4

Checkmk special agent for monitoring Nutanix Prism Central through the v4 API.
"""

import argparse
import json
import logging
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from http import HTTPStatus
from typing import Literal, NamedTuple, Protocol, Self, TextIO

from pydantic import BaseModel, ValidationError

from cmk.plugins.prism.special_agent import arguments
from cmk.plugins.prism.special_agent.session import base_url
from cmk.plugins.prism.special_agent.v4_client import (
    JsonObject,
    PrismV4Client,
    PrismV4Error,
)
from cmk.plugins.prism.special_agent.v4_versions import API_VERSIONS, ApiNamespace, newest_version
from cmk.plugins.prism.v4_models import (
    Alert,
    Cluster,
    ClusterRemoteSupport,
    ClusterStats,
    ClusterWithStats,
    DataProtectionSiteReference,
    DiskConfig,
    DiskStats,
    HaHost,
    Host,
    HostStats,
    ListedDisk,
    ListedHost,
    ListedHostNic,
    Node,
    NodeConfig,
    NodeDisk,
    PoolDisk,
    ProtectedResource,
    ProtectedVm,
    ProtectionPolicy,
    RecoveryPoint,
    StorageContainer,
    StorageContainerStats,
    StorageContainerWithStats,
    StoragePool,
    V4Model,
    Vm,
    VmDetails,
    VmProtection,
    VmReplication,
    VmWithHostName,
)
from cmk.plugins.prism.v4_sections import V4_SECTIONS
from cmk.server_side_programs.v1 import (
    AgentMessages,
    configure_logging,
    report_agent_crashes,
    Storage,
)

__version__ = "3.0.0-beta.1"

LOGGER = logging.getLogger(__name__)

CLUSTERS_PATH = "clustermgmt/config/clusters"
HOSTS_PATH = "clustermgmt/config/hosts"
ALERTS_PATH = "monitoring/serviceability/alerts"
ALERTS_QUERY = {
    "$filter": "isResolved eq false and isAcknowledged eq false",
    "$select": "severity,message,creationTime,parameters,clusterUUID,sourceEntity",
}

MAX_WORKERS = 4


@dataclass(frozen=True)
class Unroutable:
    reason: str


# None: the Prism Central host itself, str: a piggyback host
type Target = str | None | Unroutable


class Section(NamedTuple):
    name: str
    payload: object
    target: Target = None
    persist_until: int | None = None


@dataclass(frozen=True)
class ClusterRouting:
    """Cluster data goes to a piggyback host <cluster name>_<last 8 characters of its
    extId>, or <extId> if the cluster has no name; Prism Central's own data stays on
    the Prism Central host."""

    targets: Mapping[str, Target]

    @classmethod
    def from_clusters(cls, clusters: Iterable[JsonObject]) -> Self:
        targets: dict[str, Target] = {}
        for cluster in clusters:
            if not isinstance(ext_id := cluster.get("extId"), str):
                continue
            targets[ext_id] = None if _is_prism_central(cluster) else _cluster_host(cluster, ext_id)
        return cls(targets)

    def host_for(self, cluster_id: str) -> Target:
        return self.targets.get(cluster_id, Unroutable(f"unknown cluster {cluster_id}"))


def _cluster_host(cluster: JsonObject, ext_id: str) -> str:
    """Cluster names aren't unique. The extId starts with the creation time, so its end
    tells clusters created close together apart."""
    if not (name := cluster.get("name")):
        return ext_id
    return f"{name}_{ext_id[-8:]}"


def _is_prism_central(cluster: JsonObject) -> bool:
    config = cluster.get("config")
    return isinstance(config, dict) and "PRISM_CENTRAL" in (config.get("clusterFunction") or [])


class FetchOnce[T]:
    """Data that several fetchers need: the first get() fetches it, every later get() of the
    run returns the same result or raises the same error"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._result: tuple[T] | Exception | None = None

    def get(self, fetch: Callable[[], T]) -> T:
        with self._lock:
            if self._result is None:
                try:
                    self._result = (fetch(),)
                except Exception as e:
                    self._result = e
        if isinstance(self._result, Exception):
            raise self._result
        return self._result[0]


@dataclass(frozen=True)
class Disks:
    listed: Sequence[ListedDisk]
    # Of each listed disk, in the same order
    stats: Sequence[DiskStats] | PrismV4Error


@dataclass(frozen=True)
class FetchContext:
    client: PrismV4Client
    clusters: Sequence[JsonObject]
    routing: ClusterRouting
    messages: AgentMessages
    # Listed once for all fetchers. If the listing failed, fetch_hosts reports the error and
    # fetch_vms reports the VMs without host names.
    hosts: Sequence[JsonObject] | PrismV4Error = ()
    disks: FetchOnce[Disks] = field(default_factory=FetchOnce)
    ahv_vms: FetchOnce[list[JsonObject]] = field(default_factory=FetchOnce)


@dataclass(frozen=True)
class Fetcher:
    name: str
    fetch: Callable[[FetchContext], Sequence[Section]]
    # None: fetched on every run. Otherwise fetched when due, and Checkmk serves the
    # persisted sections in between. A run whose output Checkmk doesn't store ("Test agent
    # connection", cmk -d) still counts, so a new host may lack these sections for up to one
    # interval.
    refresh: timedelta | None = None


def _cluster_uuid(host: JsonObject) -> str | None:
    cluster = host.get("cluster")
    uuid = cluster.get("uuid") if isinstance(cluster, dict) else None
    return uuid if isinstance(uuid, str) else None


def _host_sections_by_cluster(
    context: FetchContext, name: str, model: type[V4Model]
) -> Sequence[Section]:
    """The listed hosts as the model, one section per cluster on the host of the cluster"""
    if isinstance(context.hosts, PrismV4Error):
        raise context.hosts
    by_cluster: dict[str | None, list[dict[str, object]]] = {}
    for host in context.hosts:
        by_cluster.setdefault(_cluster_uuid(host), []).append(
            model.model_validate(host).to_section()
        )
    return [
        Section(
            name,
            hosts,
            Unroutable("hosts without a cluster")
            if cluster_id is None
            else context.routing.host_for(cluster_id),
        )
        for cluster_id, hosts in by_cluster.items()
    ]


def fetch_hosts(context: FetchContext) -> Sequence[Section]:
    return _host_sections_by_cluster(context, "prism_hosts_v4", Host)


def fetch_ha(context: FetchContext) -> Sequence[Section]:
    """v4 has no HA object: the parse function derives the HA state from the hypervisors of
    the cluster's hosts"""
    return _host_sections_by_cluster(context, "prism_ha_v4", HaHost)


def fetch_alerts(context: FetchContext) -> Sequence[Section]:
    # Every cluster gets a section, so its service turns OK once its alerts are gone
    by_target: dict[Target, list[dict[str, object]]] = {
        None: [],
        **{target: [] for target in context.routing.targets.values()},
    }
    for alert in context.client.list_all(ALERTS_PATH, ALERTS_QUERY):
        cluster_id = alert.get("clusterUUID")
        target = (
            context.routing.host_for(cluster_id)
            if isinstance(cluster_id, str)
            else Unroutable("alerts without a cluster")
        )
        by_target.setdefault(target, []).append(Alert.model_validate(alert).to_section())
    return [Section("prism_alerts_v4", alerts, target) for target, alerts in by_target.items()]


def _fields(model: type[BaseModel]) -> list[str]:
    return [f.alias or name for name, f in model.model_fields.items()]


CONTAINERS_PATH = "clustermgmt/config/storage-containers"
CONTAINER_STATS_PATH = "clustermgmt/stats/storage-containers"
# Prism Central computes the dedup ratio every 6 hours
CONTAINER_STATS_WINDOW = timedelta(hours=12)
CONTAINER_STATS_SAMPLING = timedelta(hours=1)


def _parse_valid[M: V4Model](
    model: type[M],
    raw_entities: Iterable[JsonObject],
    what: str,
    id_key: str,
    messages: AgentMessages,
) -> list[M]:
    entities: list[M] = []
    for raw in raw_entities:
        try:
            entities.append(model.model_validate(raw))
        except ValidationError as e:
            fields = ", ".join(".".join(map(str, error["loc"])) for error in e.errors())
            name = raw.get("name") or raw.get(id_key)
            entity = f"{what} '{name}'" if name else f"a {what} without a name"
            messages.add_info(f"Skipped {entity}: Prism Central reports no valid {fields} for it")
    return entities


# The rate limits of the client set the pace, this only bounds the calls in flight: shared by
# all fetchers and together with their own calls it stays within the 10 connections requests
# keeps open per host, and still reaches 10 calls per second at 0.6 s per call
STATS_WORKERS = 6
_STATS_CALLS = threading.BoundedSemaphore(STATS_WORKERS)


def _fetch_each[T, R](items: Sequence[T], fetch_one: Callable[[T], R]) -> list[R]:
    """One call per item, in parallel

    The first call goes before the other calls of the batch (other fetchers may be calling
    meanwhile): it learns the rate limit of its endpoint, and if it fails, the others would
    fail the same way one after another.
    """

    def bounded(item: T) -> R:
        with _STATS_CALLS:
            return fetch_one(item)

    if not items:
        return []
    first = bounded(items[0])
    pool = ThreadPoolExecutor(max_workers=STATS_WORKERS)
    try:
        futures = [pool.submit(bounded, item) for item in items[1:]]
        return [first, *(future.result() for future in futures)]
    finally:
        # After an error, the calls not started yet would only fail the same way
        pool.shutdown(cancel_futures=True)


def _fetch_each_reporting[T, R](
    context: FetchContext,
    items: Sequence[T],
    fetch_one: Callable[[T], R],
    what: str,
    entities: str,
) -> list[R | PrismV4Error]:
    """One call per item like _fetch_each, but a failing call doesn't stop the others: its error
    takes the item's place, and the first error is reported once"""

    def guarded(item: T) -> R | PrismV4Error:
        try:
            return fetch_one(item)
        except PrismV4Error as e:
            return e

    results = _fetch_each(items, guarded)
    if errors := [result for result in results if isinstance(result, PrismV4Error)]:
        _report_partial_failure(
            context, f"{what} of {len(errors)} of {len(items)} {entities}", errors[0]
        )
    return results


def _container_stats(
    context: FetchContext, container: StorageContainer
) -> StorageContainerStats | None:
    """None if the container was deleted since it was listed"""
    try:
        return StorageContainerStats.model_validate(
            context.client.entity_stats(
                f"{CONTAINER_STATS_PATH}/{container.container_ext_id}",
                window=CONTAINER_STATS_WINDOW,
                sampling_interval=CONTAINER_STATS_SAMPLING,
            )
        )
    except PrismV4Error as e:
        # Any other error concerns all containers, so the whole fetcher reports it once
        if e.status != HTTPStatus.NOT_FOUND:
            raise
        LOGGER.info(
            "container %(name)s no longer exists: %(error)s",
            {"name": container.name, "error": e},
        )
        return None


def fetch_containers(context: FetchContext) -> Sequence[Section]:
    """A container that is gone, doesn't fit the model or has no usage stats is left out,
    the others are reported"""
    containers = _parse_valid(
        StorageContainer,
        context.client.list_all(
            CONTAINERS_PATH,
            {"$select": ",".join(_fields(StorageContainer))},
        ),
        "storage container",
        "containerExtId",
        context.messages,
    )
    if not containers:
        return []
    all_stats = _fetch_each(containers, partial(_container_stats, context))
    if all(stats is None for stats in all_stats):
        # Deletions don't hit every container at once, the stats endpoint itself is missing
        raise PrismV4Error("Prism Central returned 404 for the stats of every storage container")

    by_cluster: dict[str, list[dict[str, object]]] = {}
    for container, stats in zip(containers, all_stats, strict=True):
        if stats is None:
            continue
        if not stats.has_usage:
            context.messages.add_info(
                f"Skipped storage container '{container.name}': "
                "Prism Central has no usage stats for it"
            )
            continue
        by_cluster.setdefault(container.cluster_ext_id, []).append(
            StorageContainerWithStats(
                name=container.name,
                cacheDeduplication=container.cache_deduplication,
                onDiskDedup=container.on_disk_dedup,
                isCompressionEnabled=container.is_compression_enabled,
                erasureCode=container.erasure_code,
                stats=stats,
            ).to_section()
        )
    return [
        Section("prism_containers_v4", cluster_containers, context.routing.host_for(cluster_id))
        for cluster_id, cluster_containers in by_cluster.items()
    ]


def fetch_remote_support(context: FetchContext) -> Sequence[Section]:
    """Reads the cluster list, so it makes no call of its own. Prism Central lists itself
    as a cluster, so its own state goes to the Prism Central host."""
    return [
        Section(
            "prism_remote_support_v4",
            ClusterRemoteSupport.model_validate(cluster).to_section(),
            context.routing.host_for(ext_id)
            if isinstance(ext_id := cluster.get("extId"), str)
            else Unroutable("clusters without an ID"),
        )
        for cluster in context.clusters
    ]


CLUSTER_STATS_PATH = "clustermgmt/stats/clusters"
# Prism Central samples the cluster stats every 30 s, the newest sample is the current value
CLUSTER_STATS_WINDOW = timedelta(minutes=5)
CLUSTER_STATS_SAMPLING = timedelta(seconds=30)


def _cluster_stats(context: FetchContext, cluster: Cluster) -> ClusterStats:
    # No $select: for a field it doesn't know, Prism Central fails the whole call with 500
    # (CLU-10007). Without it, a missing field only costs its own service.
    return ClusterStats.model_validate(
        context.client.entity_stats(
            f"{CLUSTER_STATS_PATH}/{cluster.ext_id}",
            window=CLUSTER_STATS_WINDOW,
            sampling_interval=CLUSTER_STATS_SAMPLING,
        )
    )


def fetch_clusters(context: FetchContext) -> Sequence[Section]:
    """Every cluster of the list, Prism Central included but without stats. A cluster that
    doesn't fit the model is left out. A failed stats call costs only its cluster the stats: the
    cluster list already holds the rest of its section."""
    clusters = _parse_valid(Cluster, context.clusters, "cluster", "extId", context.messages)
    # Prism Central refuses the stats of its own entry with 400 (CLU-10008)
    with_stats = [cluster for cluster in clusters if not cluster.config.is_prism_central]
    results = _fetch_each_reporting(
        context, with_stats, partial(_cluster_stats, context), "stats", "clusters"
    )
    stats_by_id = {
        cluster.ext_id: result
        for cluster, result in zip(with_stats, results, strict=True)
        if isinstance(result, ClusterStats)
    }
    return [
        Section(
            "prism_info_v4",
            ClusterWithStats(
                name=cluster.name,
                config=cluster.config,
                nodes=cluster.nodes,
                stats=stats_by_id.get(cluster.ext_id),
            ).to_section(),
            context.routing.host_for(cluster.ext_id),
        )
        for cluster in clusters
    ]


AHV_VMS_PATH = "vmm/ahv/config/vms"
ESXI_VMS_PATH = "vmm/esxi/config/vms"
_VM_SELECT = "extId,name,powerState,description,memorySizeBytes,host/extId,cluster/extId"
# Prism Central rejects a $select with a field the model doesn't have
AHV_VM_SELECT = (
    f"{_VM_SELECT},numSockets,numCoresPerSocket,protectionType,protectionPolicyState,"
    "guestTools/version,guestTools/isInstalled,guestTools/isEnabled"
)
ESXI_VM_SELECT = (
    f"{_VM_SELECT},numCpus,"
    "nutanixGuestTools/version,nutanixGuestTools/isInstalled,nutanixGuestTools/isEnabled"
)

AHV_VM_STATS_PATH = "vmm/ahv/stats/vms"
ESXI_VM_STATS_PATH = "vmm/esxi/stats/vms"
_VM_STATS_SELECT = (
    "extId",
    "stats/controllerAvgIoLatencyMicros",
    "stats/controllerAvgReadIoLatencyMicros",
    "stats/controllerAvgWriteIoLatencyMicros",
    "stats/controllerAvgReadIoSizeKb",
    "stats/controllerAvgWriteIoSizeKb",
    "stats/hypervisorCpuUsagePpm",
    "stats/hypervisorCpuReadyTimePpm",
)
# Only AHV VMs get a memory service. memoryUsagePpm leaves out the guest's page cache, as
# Prism does; guestMemoryUsagePpm counts it as used.
AHV_VM_STATS_SELECT = (*_VM_STATS_SELECT, "stats/memoryUsagePpm")
ESXI_VM_STATS_SELECT = _VM_STATS_SELECT
# One bucket over the whole window: LAST gives the newest value of each VM, as the legacy API
# does. Prism Central records VM stats every 5 minutes, the window leaves room for a late one.
VM_STATS_WINDOW = timedelta(minutes=15)


def _host_names(hosts: Sequence[JsonObject] | PrismV4Error) -> dict[str, str]:
    if isinstance(hosts, PrismV4Error):
        return {}
    return {
        ext_id: host_name
        for host in hosts
        if isinstance(ext_id := host.get("extId"), str)
        and isinstance(host_name := host.get("hostName"), str)
    }


def _report_partial_failure(context: FetchContext, what: str, error: PrismV4Error) -> None:
    """A 404 means the API isn't there, any other error loses data"""
    if error.status == HTTPStatus.NOT_FOUND:
        context.messages.add_info(f"Could not fetch the {what}: {error}")
    else:
        context.messages.add_warning(f"Could not fetch the {what}: {error}")


def _ahv_vms(context: FetchContext) -> list[JsonObject]:
    """Listed once for the VMs and the protection policies"""
    return context.ahv_vms.get(
        lambda: context.client.list_all(AHV_VMS_PATH, {"$select": AHV_VM_SELECT})
    )


def _esxi_vms(context: FetchContext) -> list[JsonObject]:
    """The AHV VMs are reported even if Prism Central can't list the ESXi VMs"""
    try:
        return context.client.list_all(ESXI_VMS_PATH, {"$select": ESXI_VM_SELECT})
    except PrismV4Error as e:
        _report_partial_failure(context, "ESXi VMs", e)
        return []


def _vm_stats(
    context: FetchContext, path: str, select: Sequence[str], what: str
) -> dict[str, object] | None:
    """The stats of each VM by extId, None if Prism Central couldn't list them. The list also
    holds VMs that aren't in the VM list (CVMs, deleted VMs), they are never looked up."""
    try:
        entries = context.client.list_stats(
            path,
            window=VM_STATS_WINDOW,
            sampling_interval=VM_STATS_WINDOW,
            select=select,
        )
    except PrismV4Error as e:
        _report_partial_failure(context, what, e)
        return None
    return {
        ext_id: entry.get("stats")
        for entry in entries
        if isinstance(ext_id := entry.get("extId"), str)
    }


def _vm_details(
    vm: Vm,
    hypervisor: Literal["AHV", "ESXI"],
    host_name: str | None,
    stats: Mapping[str, object] | None,
) -> Section:
    return Section(
        "prism_vm_v4",
        VmDetails.model_validate(
            {
                "extId": vm.ext_id,
                "name": vm.name,
                "hypervisor": hypervisor,
                "powerState": vm.power_state,
                "hostName": host_name,
                "numVcpus": vm.num_vcpus,
                "memorySizeBytes": vm.memory_size_bytes,
                "protectionType": vm.protection_type,
                "guestTools": vm.guest_tools or vm.nutanix_guest_tools,
                # A VM missing from the stats list has no stats at all
                "stats": None if stats is None else stats.get(vm.ext_id),
            }
        ).to_section(),
        # VM names aren't unique: clones keep the name of their source
        f"{vm.name}_{vm.ext_id[:8]}",
    )


def fetch_vms(context: FetchContext) -> Sequence[Section]:
    """A VM that doesn't fit the model is left out, the others are reported"""
    ahv_vms = _parse_valid(Vm, _ahv_vms(context), "VM", "extId", context.messages)
    esxi_vms = _parse_valid(Vm, _esxi_vms(context), "VM", "extId", context.messages)
    if not ahv_vms and not esxi_vms:
        return []
    host_names = _host_names(context.hosts)

    def host_name(vm: Vm) -> str | None:
        return None if vm.host is None else host_names.get(vm.host.ext_id)

    by_cluster: dict[str, list[dict[str, object]]] = {}
    for vm in (*ahv_vms, *esxi_vms):
        by_cluster.setdefault(vm.cluster.ext_id, []).append(
            VmWithHostName(
                extId=vm.ext_id,
                name=vm.name,
                powerState=vm.power_state,
                description=vm.description,
                memorySizeBytes=vm.memory_size_bytes,
                hostName=host_name(vm),
            ).to_section()
        )
    sections = [
        Section("prism_vms_v4", cluster_vms, context.routing.host_for(cluster_id))
        for cluster_id, cluster_vms in by_cluster.items()
    ]

    ahv_stats = (
        _vm_stats(context, AHV_VM_STATS_PATH, AHV_VM_STATS_SELECT, "AHV VM stats")
        if ahv_vms
        else None
    )
    esxi_stats = (
        _vm_stats(context, ESXI_VM_STATS_PATH, ESXI_VM_STATS_SELECT, "ESXi VM stats")
        if esxi_vms
        else None
    )
    sections.extend(_vm_details(vm, "AHV", host_name(vm), ahv_stats) for vm in ahv_vms)
    sections.extend(_vm_details(vm, "ESXI", host_name(vm), esxi_stats) for vm in esxi_vms)
    return sections


DISKS_PATH = "clustermgmt/config/disks"
DISK_STATS_PATH = "clustermgmt/stats/disks"
# Prism Central samples the host and disk stats every 30 s and publishes them about 90 s late
NODE_STATS_WINDOW = timedelta(minutes=5)
NODE_STATS_SAMPLING = timedelta(seconds=30)


def _host_stats(context: FetchContext, host: ListedHost) -> HostStats | None:
    """None if the host has no cluster or is gone since it was listed"""
    if host.cluster is None:
        return None
    try:
        return HostStats.model_validate(
            context.client.entity_stats(
                f"clustermgmt/stats/clusters/{host.cluster.uuid}/hosts/{host.ext_id}",
                window=NODE_STATS_WINDOW,
                sampling_interval=NODE_STATS_SAMPLING,
                select=_fields(HostStats),
            )
        )
    except PrismV4Error as e:
        if e.status != HTTPStatus.NOT_FOUND:
            raise
        LOGGER.info(
            "host %(name)s no longer exists: %(error)s", {"name": host.host_name, "error": e}
        )
        return None


def _disk_stats(context: FetchContext, disk: ListedDisk) -> DiskStats:
    """No stats if the disk is gone since it was listed"""
    try:
        return DiskStats.model_validate(
            context.client.entity_stats(
                f"{DISK_STATS_PATH}/{disk.ext_id}",
                window=NODE_STATS_WINDOW,
                sampling_interval=NODE_STATS_SAMPLING,
            )
        )
    except PrismV4Error as e:
        if e.status != HTTPStatus.NOT_FOUND:
            raise
        LOGGER.info("disk %(id)s no longer exists: %(error)s", {"id": disk.ext_id, "error": e})
        return DiskStats()


def _fetch_disks(context: FetchContext) -> Disks:
    """A failing stats call fails only the stats, the disks are still listed"""
    listed = [
        ListedDisk.model_validate(raw)
        for raw in context.client.list_all(DISKS_PATH, {"$select": ",".join(_fields(ListedDisk))})
    ]
    try:
        return Disks(listed, _fetch_each(listed, partial(_disk_stats, context)))
    except PrismV4Error as e:
        return Disks(listed, e)


def _node_disk_stats(context: FetchContext, disks: Disks) -> Sequence[DiskStats]:
    """Only the storage tier summary needs them, so a failure loses only that"""
    if isinstance(disks.stats, PrismV4Error):
        context.messages.add_warning(f"Could not fetch the disk stats: {disks.stats}")
        return [DiskStats() for _disk in disks.listed]
    return disks.stats


def fetch_nodes(context: FetchContext) -> Sequence[Section]:
    """Each host goes to a piggyback host of its own name, with its stats and disks"""
    if isinstance(context.hosts, PrismV4Error):
        raise context.hosts
    listed_hosts = [ListedHost.model_validate(host) for host in context.hosts]
    all_stats = _fetch_each(listed_hosts, partial(_host_stats, context))
    if any(host.cluster for host in listed_hosts) and all(stats is None for stats in all_stats):
        # Deletions don't hit every host at once, the stats endpoint itself is missing
        raise PrismV4Error("Prism Central returned 404 for the stats of every host")
    hosts = [
        (host, stats)
        for host, stats in zip(listed_hosts, all_stats, strict=True)
        if stats is not None
    ]
    disks = context.disks.get(partial(_fetch_disks, context))

    disks_by_node: dict[str | None, list[NodeDisk]] = {}
    for disk, disk_stats in zip(disks.listed, _node_disk_stats(context, disks), strict=True):
        disks_by_node.setdefault(disk.node_ext_id, []).append(
            NodeDisk(config=DiskConfig.model_validate(disk.to_section()), stats=disk_stats)
        )
    return [
        Section(
            "prism_host_v4",
            Node(
                config=NodeConfig.model_validate(host.to_section()),
                stats=stats,
                disks=disks_by_node.get(host.ext_id, []),
            ).to_section(),
            Unroutable("hosts without a name") if host.host_name is None else host.host_name,
        )
        for host, stats in hosts
    ]


HOST_NICS_PATH = "clustermgmt/config/host-nics"


def fetch_host_nics(context: FetchContext) -> Sequence[Section]:
    """Each host with a cluster goes to a piggyback host of its own name, like its node
    section, even without NICs, so a NIC that is gone doesn't keep its service"""
    if isinstance(context.hosts, PrismV4Error):
        raise context.hosts
    hosts = [
        host
        for host in (ListedHost.model_validate(raw) for raw in context.hosts)
        if host.cluster is not None
    ]
    by_host: dict[str, list[dict[str, object]]] = {host.ext_id: [] for host in hosts}
    unknown: list[dict[str, object]] = []
    for nic in _parse_valid(
        ListedHostNic,
        context.client.list_all(HOST_NICS_PATH, {"$select": ",".join(_fields(ListedHostNic))}),
        "host NIC",
        "extId",
        context.messages,
    ):
        by_host.get(nic.node_uuid or "", unknown).append(
            nic.model_dump(mode="json", by_alias=True, exclude_none=True, exclude={"node_uuid"})
        )
    sections = [
        Section(
            "prism_host_networks_v4",
            by_host[host.ext_id],
            Unroutable("hosts without a name") if host.host_name is None else host.host_name,
        )
        for host in hosts
    ]
    if unknown:
        sections.append(
            Section("prism_host_networks_v4", unknown, Unroutable("host NICs without a known host"))
        )
    return sections


def fetch_storage_pools(context: FetchContext) -> Sequence[Section]:
    """v4 has no storage pool object: each pool goes to the host of its cluster with its disks.
    Without the disk stats a pool has nothing to report, so their error fails the fetcher."""
    disks = context.disks.get(partial(_fetch_disks, context))
    if isinstance(disks.stats, PrismV4Error):
        raise disks.stats
    by_cluster: dict[str | None, dict[str, list[PoolDisk]]] = {}
    for disk, stats in zip(disks.listed, disks.stats, strict=True):
        if disk.storage_pool_ext_id is None:
            continue
        by_cluster.setdefault(disk.cluster_ext_id, {}).setdefault(
            disk.storage_pool_ext_id, []
        ).append(PoolDisk.model_validate({"storageTier": disk.storage_tier, "stats": stats}))
    return [
        Section(
            "prism_storage_pools_v4",
            [
                StoragePool.model_validate({"extId": pool_id, "disks": pool_disks}).to_section()
                for pool_id, pool_disks in pools.items()
            ],
            Unroutable("storage pools without a cluster")
            if cluster_id is None
            else context.routing.host_for(cluster_id),
        )
        for cluster_id, pools in by_cluster.items()
    ]


PROTECTION_POLICIES_PATH = "datapolicies/config/protection-policies"
RECOVERY_POINTS_PATH = "dataprotection/config/recovery-points"
PROTECTED_RESOURCES_PATH = "dataprotection/config/protected-resources"


def _recovery_points_filter(vm_id: str) -> str:
    # Prism Central rejects the lambda with a space after the colon (DP-10101)
    return f"vmRecoveryPoints/any(v:v/vmExtId eq '{vm_id}')"


def _newest_recovery_point(context: FetchContext, vm_id: str) -> datetime | None:
    body = context.client.get(
        RECOVERY_POINTS_PATH,
        {"$filter": _recovery_points_filter(vm_id), "$orderby": "creationTime desc", "$limit": 1},
    )
    match body.get("data"):
        case [newest, *_]:
            try:
                return RecoveryPoint.model_validate(newest).creation_time
            except ValidationError as e:
                raise PrismV4Error(
                    f"{context.client.called_path(RECOVERY_POINTS_PATH)}: "
                    f"invalid recovery point of VM {vm_id}: {e}"
                ) from e
        case _:
            return None


def _newest_recovery_points(
    context: FetchContext, vm_ids: Sequence[str]
) -> dict[str, datetime | PrismV4Error]:
    """The newest recovery point of each VM that has one, or the error of the VM's call"""
    results = _fetch_each_reporting(
        context,
        vm_ids,
        partial(_newest_recovery_point, context),
        "recovery points",
        "protected VMs",
    )
    return {
        vm_id: result for vm_id, result in zip(vm_ids, results, strict=True) if result is not None
    }


def _protected_resource(context: FetchContext, vm_id: str) -> ProtectedResource | None:
    """None if Prism Central doesn't know the VM as a protected resource, e.g. because it was
    deleted since it was listed"""
    try:
        body = context.client.get(f"{PROTECTED_RESOURCES_PATH}/{vm_id}")
    except PrismV4Error as e:
        if e.status != HTTPStatus.NOT_FOUND:
            raise
        LOGGER.info("VM %(id)s is not a protected resource: %(error)s", {"id": vm_id, "error": e})
        return None
    try:
        return ProtectedResource.model_validate(body.get("data", {}))
    except ValidationError as e:
        raise PrismV4Error(
            f"{context.client.called_path(PROTECTED_RESOURCES_PATH)}/{vm_id}: "
            f"invalid replication states: {e}"
        ) from e


def _reports_replication_states(policy: ProtectionPolicy) -> bool:
    """Prism Central reports replication states only for VMs replicated synchronously (an RPO
    of 0) or every 1 to 15 minutes, not for hourly or longer schedules. Only the schedules from
    the primary location count: the way back applies after a failover."""
    primaries = {location.label for location in policy.replication_locations if location.is_primary}
    return any(
        configuration.remote_location_label is not None
        and (not primaries or configuration.source_location_label in primaries)
        and configuration.schedule.recovery_point_objective_time_seconds < 3600
        for configuration in policy.replication_configurations
    )


def _target(policy: ProtectionPolicy, site: DataProtectionSiteReference, prism_central: str) -> str:
    """The label of the policy's location on the site's Prism Central. If several locations
    are on it, they name their clusters, and the one naming the site's cluster is taken."""
    locations = [
        location
        for location in policy.replication_locations
        if location.domain_manager_ext_id == prism_central
    ]
    if len(locations) > 1:
        locations = [
            location
            for location in locations
            if location.replication_sub_location is not None
            and site.cluster_ext_id in location.replication_sub_location.cluster_ext_ids
        ]
    if len(locations) == 1:
        return locations[0].label
    return f"Prism Central {prism_central[-8:]}"


class _VmReplications(NamedTuple):
    states: list[VmReplication]
    # Why there are no states: not_found, none_reported or incomplete
    missing: str | None


def _replications(policy: ProtectionPolicy, resource: ProtectedResource | None) -> _VmReplications:
    if resource is None:
        return _VmReplications([], "not_found")
    of_policy = [
        state
        for state in resource.replication_states
        if state.protection_policy_ext_id in (None, policy.ext_id)
    ]
    if not of_policy:
        return _VmReplications([], "none_reported")
    states = [
        VmReplication(
            target=_target(policy, state.target_site_reference, prism_central),
            status=state.replication_status,
        )
        for state in of_policy
        if state.replication_status is not None
        and state.target_site_reference is not None
        and (prism_central := state.target_site_reference.prism_central_ext_id) is not None
    ]
    return _VmReplications(states, None if states else "incomplete")


def _replications_by_vm(
    context: FetchContext,
    policies: Sequence[ProtectionPolicy],
    vms_by_policy: Mapping[str, Sequence[VmProtection]],
) -> dict[str, _VmReplications | PrismV4Error]:
    """The replication states of each VM of a policy Prism Central reports them for, or the
    error of the VM's call"""
    replicated = [
        (policy, vm)
        for policy in policies
        if _reports_replication_states(policy)
        for vm in vms_by_policy[policy.ext_id]
    ]
    resources = _fetch_each_reporting(
        context,
        [vm.ext_id for _policy, vm in replicated],
        partial(_protected_resource, context),
        "replication states",
        "protected VMs",
    )
    return {
        vm.ext_id: resource
        if isinstance(resource, PrismV4Error)
        else _replications(policy, resource)
        for (policy, vm), resource in zip(replicated, resources, strict=True)
    }


def _is_owned_by(policy: ProtectionPolicy, prism_central_ids: set[str]) -> bool:
    """A policy without a primary location counts as owned"""
    primaries = [location for location in policy.replication_locations if location.is_primary]
    return not primaries or any(
        location.domain_manager_ext_id in prism_central_ids for location in primaries
    )


def fetch_protection_policies(context: FetchContext) -> Sequence[Section]:
    """v4 can't read protection domains, only protection policies. A policy belongs to Prism
    Central, so it goes to the Prism Central host with the VMs it protects and the newest
    recovery point of each. Recovery points name no policy, they are matched by VM. Policies of
    other Prism Centrals that replicate to this one are left to the Prism Central owning them."""
    prism_central_ids = {
        ext_id for ext_id, target in context.routing.targets.items() if target is None
    }
    policies = _parse_valid(
        ProtectionPolicy,
        context.client.list_all(PROTECTION_POLICIES_PATH),
        "protection policy",
        "extId",
        context.messages,
    )
    if prism_central_ids:
        policies = [policy for policy in policies if _is_owned_by(policy, prism_central_ids)]
    elif policies:
        context.messages.add_warning(
            "Could not tell which protection policies this Prism Central owns, as no cluster is "
            "listed as Prism Central: all policies are reported"
        )
    vms_by_policy: dict[str, list[VmProtection]] = {policy.ext_id: [] for policy in policies}
    if policies:
        for vm in _parse_valid(VmProtection, _ahv_vms(context), "VM", "extId", context.messages):
            # VMs of policies owned by another Prism Central are left out with their policies
            if vm.policy_ext_id in vms_by_policy:
                vms_by_policy[vm.policy_ext_id].append(vm)
    protected = [vm.ext_id for vms in vms_by_policy.values() for vm in vms]
    newest = _newest_recovery_points(context, protected)
    replications = _replications_by_vm(context, policies, vms_by_policy) if protected else {}

    def protected_vm(vm: VmProtection) -> ProtectedVm:
        recovery_point = newest.get(vm.ext_id)
        states = replications.get(vm.ext_id)
        return ProtectedVm(
            ext_id=vm.ext_id,
            name=vm.name or vm.ext_id,
            newest_recovery_point=None
            if isinstance(recovery_point, PrismV4Error)
            else recovery_point,
            recovery_point_unknown=True if isinstance(recovery_point, PrismV4Error) else None,
            replications=states.states if isinstance(states, _VmReplications) else None,
            replication_missing=states.missing if isinstance(states, _VmReplications) else None,
            replication_unknown=True if isinstance(states, PrismV4Error) else None,
        )

    return [
        Section(
            "prism_protection_policies_v4",
            [
                policy.model_copy(
                    update={"vms": [protected_vm(vm) for vm in vms_by_policy[policy.ext_id]]}
                ).to_section()
                for policy in policies
            ],
        )
    ]


SECTION_FETCHERS: Sequence[Fetcher] = (
    Fetcher("hosts", fetch_hosts),
    Fetcher("alerts", fetch_alerts),
    Fetcher("containers", fetch_containers),
    Fetcher("vms", fetch_vms),
    Fetcher("remote_support", fetch_remote_support),
    Fetcher("nodes", fetch_nodes),
    Fetcher("host_nics", fetch_host_nics),
    Fetcher("storage_pools", fetch_storage_pools),
    Fetcher("ha", fetch_ha),
    Fetcher("clusters", fetch_clusters),
    Fetcher("protection_policies", fetch_protection_policies),
)


class TextStore(Protocol):
    """What FetchSchedule needs from cmk.server_side_programs.v1.Storage"""

    def read[T](self, key: str, default: T) -> str | T: ...

    def write(self, key: str, content: str) -> None: ...


class FetchSchedule:
    """Remembers when a fetcher with a refresh interval last succeeded"""

    def __init__(self, store: TextStore, key_prefix: str, clock: Callable[[], float]) -> None:
        self._store = store
        self._key_prefix = key_prefix
        self._clock = clock

    def _key(self, fetcher: Fetcher) -> str:
        return f"{self._key_prefix}-{fetcher.name}"

    def is_due(self, fetcher: Fetcher) -> bool:
        if fetcher.refresh is None:
            return True
        try:
            last = float(self._store.read(self._key(fetcher), ""))
        except ValueError:
            return True
        return not 0 <= self._clock() - last < fetcher.refresh.total_seconds()

    def persist_until(self, fetcher: Fetcher) -> int | None:
        if fetcher.refresh is None:
            return None
        # One spare interval, so a single failed refresh doesn't make the services stale
        return int(self._clock() + 2 * fetcher.refresh.total_seconds())

    def record(self, fetchers: Iterable[Fetcher]) -> None:
        """Call only once the output is written: a recorded fetcher is skipped until due"""
        now = str(self._clock())
        for fetcher in fetchers:
            if fetcher.refresh is not None:
                self._store.write(self._key(fetcher), now)


class ProbedVersions(BaseModel, frozen=True):
    # The build of Prism Central: Nutanix ships new API versions only with an update of it
    prism_central: str | None
    versions: dict[ApiNamespace, str]


class _StoredVersions(BaseModel, frozen=True):
    # The versions the agent asked for: an agent that can read other versions asks again
    candidates: dict[ApiNamespace, list[str]]
    probed: ProbedVersions


class ApiVersionStore:
    """Remembers the API versions Prism Central offers, so that a run asks for them only when
    Prism Central or the versions the agent can read changed"""

    def __init__(
        self,
        store: TextStore,
        key_prefix: str,
        api_versions: Mapping[ApiNamespace, Sequence[str]] = API_VERSIONS,
    ) -> None:
        self._store = store
        self._key = f"{key_prefix}-api-versions"
        self._candidates = {name: list(versions) for name, versions in api_versions.items()}

    def read(self) -> ProbedVersions | None:
        """None if nothing usable is stored: also if the versions were asked for by an agent
        that could read other versions, or hold a version it can't read. A namespace Prism
        Central didn't answer for is missing."""
        try:
            stored = _StoredVersions.model_validate_json(self._store.read(self._key, ""))
        except ValidationError:
            return None
        if stored.candidates == self._candidates and all(
            version in self._candidates.get(name, ())
            for name, version in stored.probed.versions.items()
        ):
            return stored.probed
        return None

    def write(self, probed: ProbedVersions) -> None:
        self._store.write(
            self._key,
            _StoredVersions(candidates=self._candidates, probed=probed).model_dump_json(),
        )


def prism_central_version(clusters: Iterable[JsonObject]) -> str | None:
    """The build of Prism Central, from its own entry of the cluster list"""
    for raw in clusters:
        try:
            cluster = Cluster.model_validate(raw)
        except ValidationError:
            continue
        if cluster.config.is_prism_central:
            return cluster.config.build_info.full_version or cluster.config.build_info.version
    return None


# A list of each namespace that the agent reads anyway, to ask Prism Central for its versions
PROBE_PATHS: Mapping[ApiNamespace, str] = {
    ApiNamespace.CLUSTERMGMT: CLUSTERS_PATH,
    ApiNamespace.DATAPOLICIES: PROTECTION_POLICIES_PATH,
    ApiNamespace.DATAPROTECTION: RECOVERY_POINTS_PATH,
    ApiNamespace.MONITORING: ALERTS_PATH,
    ApiNamespace.VMM: AHV_VMS_PATH,
}


def _probed_versions(
    client: PrismV4Client,
    namespaces: Iterable[ApiNamespace],
    api_versions: Mapping[ApiNamespace, Sequence[str]],
) -> dict[ApiNamespace, str]:
    """The newest versions Prism Central offers. A namespace it didn't answer for is left out,
    so that it is asked for again on the next run."""
    probed: dict[ApiNamespace, str] = {}
    for namespace in namespaces:
        try:
            probed[namespace] = newest_version(
                client, PROBE_PATHS[namespace], api_versions[namespace]
            )
        except PrismV4Error as e:
            LOGGER.warning(
                "could not ask for the API versions of %(namespace)s: %(error)s",
                {"namespace": namespace, "error": e},
            )
    return probed


def _versions_in_use(
    known: Mapping[ApiNamespace, str],
    api_versions: Mapping[ApiNamespace, Sequence[str]],
) -> dict[ApiNamespace, str]:
    """The known versions, and the oldest one of a namespace whose version isn't known"""
    return {
        namespace: known.get(namespace, versions[-1])
        for namespace, versions in api_versions.items()
    }


def _clusters_and_probed_versions(
    client: PrismV4Client,
    stored: ProbedVersions | None,
    api_versions: Mapping[ApiNamespace, Sequence[str]],
) -> tuple[list[JsonObject], dict[ApiNamespace, str] | None]:
    """A stored version that Prism Central no longer offers answers 404: the versions are
    then asked for again"""
    try:
        return client.list_all(CLUSTERS_PATH), None
    except PrismV4Error as e:
        if stored is None or e.status != HTTPStatus.NOT_FOUND:
            raise
    probed = _probed_versions(client, api_versions, api_versions)
    client.use_versions(_versions_in_use(probed, api_versions))
    return client.list_all(CLUSTERS_PATH), probed


class FetchResult(NamedTuple):
    sections: Sequence[Section]
    succeeded: Sequence[Fetcher]


def run_fetchers(
    context: FetchContext,
    fetchers: Sequence[Fetcher],
    schedule: FetchSchedule,
    messages: AgentMessages,
    debug: bool,
) -> FetchResult:
    """A failing fetcher loses only its own sections"""
    due = [fetcher for fetcher in fetchers if schedule.is_due(fetcher)]
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = [(fetcher, pool.submit(fetcher.fetch, context)) for fetcher in due]

    sections: list[Section] = []
    succeeded: list[Fetcher] = []
    for fetcher, future in futures:
        try:
            fetched = future.result()
        except PrismV4Error as e:
            if debug:
                raise
            messages.add_warning(f"Could not fetch {fetcher.name}: {e}")
            continue
        except Exception as e:
            if debug:
                raise
            LOGGER.exception("fetcher %(name)s failed", {"name": fetcher.name})
            messages.add_warning(f"Could not fetch {fetcher.name}: {type(e).__name__}: {e}")
            continue
        persist_until = schedule.persist_until(fetcher)
        sections.extend(section._replace(persist_until=persist_until) for section in fetched)
        succeeded.append(fetcher)
    return FetchResult(sections, succeeded)


def write_sections(sections: Iterable[Section], stream: TextIO, messages: AgentMessages) -> None:
    by_host: dict[str | None, dict[str, Section]] = {}
    dropped: dict[str, set[str]] = {}
    for section in sections:
        if isinstance(section.target, Unroutable):
            dropped.setdefault(section.target.reason, set()).add(section.name)
            continue
        host_sections = by_host.setdefault(section.target, {})
        if section.name in host_sections:
            messages.add_warning(
                f"Dropped a second {section.name} section for {section.target or 'Prism Central'}"
            )
            continue
        host_sections[section.name] = section
    for reason, names in sorted(dropped.items()):
        messages.add_warning(f"Dropped {', '.join(sorted(names))}: {reason}")

    for section in by_host.pop(None, {}).values():
        _write_section(section, stream)
    for host, host_sections in by_host.items():
        stream.write(f"<<<<{host}>>>>\n")
        for section in host_sections.values():
            _write_section(section, stream)
        stream.write("<<<<>>>>\n")


def _write_section(section: Section, stream: TextIO) -> None:
    persist = "" if section.persist_until is None else f":persist({section.persist_until})"
    stream.write(f"<<<{section.name}:sep(0){persist}>>>\n{json.dumps(section.payload)}\n")


def _parse_sections(value: str) -> list[str]:
    selected = value.split(",")
    if unknown := [name for name in selected if name not in V4_SECTIONS]:
        raise argparse.ArgumentTypeError(f"unknown section(s): {', '.join(unknown)}")
    return selected


def parse_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = arguments.new_parser(__doc__)
    parser.add_argument(
        "--sections",
        type=_parse_sections,
        default=V4_SECTIONS,
        metavar="SECTION,...",
        help=(
            f"Comma-separated sections to fetch (default: all). Sections: {', '.join(V4_SECTIONS)}"
        ),
    )
    return parser.parse_args(argv)


def agent_prism_v4_main(
    args: argparse.Namespace,
    storage: TextStore,
    api_versions: Mapping[ApiNamespace, Sequence[str]] = API_VERSIONS,
) -> int:
    client = PrismV4Client(
        base_url(args.server, args.port),
        args.username,
        arguments.password(args),
        arguments.cert_check(args),
        timeout=args.timeout,
    )
    key_prefix = f"{args.port}-{args.username}"
    version_store = ApiVersionStore(storage, key_prefix, api_versions)
    stored = version_store.read()
    known = {} if stored is None else stored.versions
    probed = _probed_versions(
        client, [namespace for namespace in api_versions if namespace not in known], api_versions
    )
    client.use_versions(_versions_in_use({**known, **probed}, api_versions))
    try:
        clusters, reprobed = _clusters_and_probed_versions(client, stored, api_versions)
    except PrismV4Error as e:
        if args.debug:
            raise
        sys.stderr.write(f"Could not fetch the clusters from Prism Central: {e}\n")
        return 1
    LOGGER.info("got %(count)d clusters", {"count": len(clusters)})
    prism_central = prism_central_version(clusters)
    if reprobed is None and stored is not None and stored.prism_central != prism_central:
        reprobed = {
            **probed,
            **_probed_versions(
                client,
                [namespace for namespace in api_versions if namespace not in probed],
                api_versions,
            ),
        }
        client.use_versions(_versions_in_use({**known, **reprobed}, api_versions))
    if reprobed is not None:
        version_store.write(ProbedVersions(prism_central=prism_central, versions=reprobed))
    elif probed:
        version_store.write(
            ProbedVersions(prism_central=prism_central, versions={**known, **probed})
        )
    hosts: Sequence[JsonObject] | PrismV4Error
    try:
        # No $select: it drops hypervisor/acropolisConnectionState (Prism Central 7.5)
        hosts = client.list_all(HOSTS_PATH)
    except PrismV4Error as e:
        if args.debug:
            raise
        hosts = e

    messages = AgentMessages()
    schedule = FetchSchedule(storage, key_prefix=key_prefix, clock=time.time)
    result = run_fetchers(
        FetchContext(client, clusters, ClusterRouting.from_clusters(clusters), messages, hosts),
        [fetcher for fetcher in SECTION_FETCHERS if fetcher.name in args.sections],
        schedule,
        messages,
        args.debug,
    )
    write_sections(result.sections, sys.stdout, messages)
    sys.stdout.write(messages.render())
    sys.stdout.flush()
    schedule.record(result.succeeded)
    return 0


@report_agent_crashes("prism_v4", __version__)
def main() -> int:
    args = parse_arguments(sys.argv[1:])
    configure_logging({0: logging.WARNING, 1: logging.INFO}.get(args.verbose, logging.DEBUG))
    return agent_prism_v4_main(
        args, Storage(program_ident="agent_prism", host=args.hostname or args.server)
    )


if __name__ == "__main__":
    sys.exit(main())
