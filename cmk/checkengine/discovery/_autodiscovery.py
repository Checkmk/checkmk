#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from __future__ import annotations

import dataclasses
import itertools
import logging
import time
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from typing import assert_never, Generic, Literal, TypeVar

import cmk.ccc.debug
from cmk.ccc.exceptions import MKGeneralException, MKTimeout, OnError
from cmk.ccc.hostaddress import HostName
from cmk.checkengine.fetcher import FetcherFunction, HostKey
from cmk.checkengine.parser import group_by_host, ParserFunction
from cmk.checkengine.plugins import (
    AutocheckEntry,
    CheckPluginName,
    DiscoveryPlugin,
    SectionName,
    ServiceID,
)
from cmk.checkengine.sectionparser import (
    make_providers,
    Provider,
    SectionPlugin,
    store_piggybacked_sections,
)
from cmk.checkengine.summarize import SummarizerFunction
from cmk.utils.everythingtype import EVERYTHING
from cmk.utils.labels import DiscoveredHostLabelsStore, HostLabel, merge_cluster_labels
from cmk.utils.log import console, section
from cmk.utils.paths import omd_root
from cmk.utils.servicename import ServiceName

from ._autochecks import (
    AutochecksConfig,
    AutocheckServiceWithNodes,
    AutochecksStore,
    merge_cluster_autochecks,
    set_autochecks_of_cluster,
    set_autochecks_of_real_hosts,
)
from ._filters import RediscoveryParameters
from ._filters import ServiceFilters as _ServiceFilters
from ._host_labels import discover_host_labels, HostLabelPlugin
from ._services import analyse_services, discover_services, find_plugins
from ._utils import DiscoveredItem, DiscoverySettings, QualifiedDiscovery

_logger = logging.getLogger("cmk.base.discovery")

__all__ = ["get_host_services_by_host_name", "discovery_by_host"]


@dataclasses.dataclass
class TransitionCounter:
    new: int = 0
    changed: int = 0
    removed: int = 0
    kept: int = 0

    @property
    def total(self) -> int:
        return self.new + self.changed + self.removed + self.kept

    @property
    def has_changes(self) -> bool:
        return self.new > 0 or self.changed > 0 or self.removed > 0

    def __iadd__(self, other: TransitionCounter) -> TransitionCounter:
        self.new += other.new
        self.changed += other.changed
        self.removed += other.removed
        self.kept += other.kept
        return self

    def __add__(self, other: TransitionCounter) -> TransitionCounter:
        return TransitionCounter(
            new=self.new + other.new,
            changed=self.changed + other.changed,
            removed=self.removed + other.removed,
            kept=self.kept + other.kept,
        )


@dataclasses.dataclass
class DiscoveryReport:
    services: TransitionCounter = dataclasses.field(default_factory=TransitionCounter)
    host_labels: TransitionCounter = dataclasses.field(default_factory=TransitionCounter)
    # The services of a cluster, as found in the discovery of one of its nodes
    clustered_new: int = 0  # added
    clustered_old: int = 0  # found and kept
    clustered_vanished: int = 0  # vanished, whether kept or removed
    clustered_ignored: int = 0  # disabled, but kept

    # None  -> No error occurred
    # ""    -> Not monitored (disabled host)
    # "..." -> An error message about the failed discovery
    error_text: str | None = None

    # An optional text to describe the services changed by the operation
    diff_text: str | None = None


_BasicTransition = Literal["changed", "unchanged", "new", "vanished"]
_Transition = (
    _BasicTransition
    | Literal[
        "ignored", "clustered_old", "clustered_new", "clustered_vanished", "clustered_ignored"
    ]
)


_L = TypeVar("_L", bound=str)


@dataclasses.dataclass
class ServicesTableEntry(Generic[_L]):
    transition: _L
    autocheck: DiscoveredItem[AutocheckEntry]
    hosts: list[HostName]


ServicesTable = dict[ServiceID, ServicesTableEntry[_L]]
ServicesByTransition = dict[_Transition, list[AutocheckServiceWithNodes]]


# determine changed services on host.
# param servic_filter: if a filter is set, it controls whether items are touched by the discovery.
#                       if it returns False for a new item it will not be added, if it returns
#                       False for a vanished item, that item is kept
def automation_discovery(
    host_name: HostName,
    *,
    # in the bulk discovery case, we might be dealing with a cluster
    is_cluster: bool,
    cluster_nodes: Sequence[HostName],
    active_hosts: Container[HostName],
    clear_ruleset_matcher_caches: Callable[[], object],
    parser: ParserFunction,
    fetcher: FetcherFunction,
    summarizer: SummarizerFunction,
    section_plugins: Mapping[SectionName, SectionPlugin],
    host_label_plugins: Mapping[SectionName, HostLabelPlugin],
    plugins: Mapping[CheckPluginName, DiscoveryPlugin],
    autochecks_config: AutochecksConfig,
    settings: DiscoverySettings,
    keep_clustered_vanished_services: bool,
    service_filters: _ServiceFilters | None,
    enforced_services: Container[ServiceID],
    on_error: OnError,
    section_error_handling: Callable[[SectionName, Sequence[object]], str],
) -> DiscoveryReport:
    console.verbose(f"  Doing discovery with '{settings!r}'...")
    _logger.debug(f"  Doing discovery with '{settings!r}'...")
    result = DiscoveryReport()
    if host_name not in active_hosts:
        result.error_text = ""
        return result

    service_changes_requested = (
        settings.add_new_services
        or settings.remove_vanished_services
        or settings.update_changed_service_labels
        or settings.update_changed_service_parameters
    )

    try:
        fetched = fetcher(host_name, ip_address=None)
        host_sections = parser((f[0], f[1]) for f in fetched)
        if failed_sources_results := [r for r in summarizer(host_sections) if r.state != 0]:
            return DiscoveryReport(error_text=", ".join(r.summary for r in failed_sources_results))

        def _log(msg: str) -> None:
            console.debug(msg)
            _logger.debug(msg)

        host_sections_by_host = group_by_host(
            ((HostKey(s.hostname, s.source_type), r.ok) for s, r in host_sections if r.is_ok()),
            _log,
        )
        store_piggybacked_sections(host_sections_by_host, omd_root)
        providers = make_providers(
            host_sections_by_host,
            section_plugins,
            error_handling=section_error_handling,
        )

        if settings.update_host_labels and not is_cluster:
            host_labels = QualifiedDiscovery[HostLabel](
                preexisting=DiscoveredHostLabelsStore(host_name).load(),
                current=discover_host_labels(
                    host_name,
                    host_label_plugins,
                    providers=providers,
                    on_error=on_error,
                ),
            )
            DiscoveredHostLabelsStore(host_name).save(host_labels.present)
            if not service_changes_requested:
                result.diff_text = _make_diff(host_labels.vanished, host_labels.new, (), ())
                return result
        else:
            unchanged_labels = (
                merge_cluster_labels(
                    [DiscoveredHostLabelsStore(node).load() for node in cluster_nodes]
                )
                if is_cluster
                else DiscoveredHostLabelsStore(host_name).load()
            )
            host_labels = QualifiedDiscovery(
                preexisting=unchanged_labels,
                current=unchanged_labels,
            )

        if host_labels.new or host_labels.vanished or host_labels.changed:
            # Rulesets for service discovery can match based on the hosts labels.
            clear_ruleset_matcher_caches()

        # Compute current state of new and existing checks
        services_by_host_name = get_host_services_by_host_name(
            host_name,
            existing_services=(
                {n: AutochecksStore(n).read() for n in cluster_nodes}
                if is_cluster
                else {host_name: AutochecksStore(host_name).read()}
            ),
            discovered_services=discovery_by_host(
                cluster_nodes if is_cluster else (host_name,),
                providers,
                plugins,
                on_error,
            ),
            is_cluster=is_cluster,
            cluster_nodes=cluster_nodes,
            autochecks_config=autochecks_config,
            enforced_services=enforced_services,
        )

        services = services_by_host_name[host_name]

        # Create new list of checks
        final_services = _get_post_discovery_autocheck_services(
            host_name,
            services,
            service_filters or _ServiceFilters.accept_all(),
            result,
            autochecks_config.service_description,
            settings,
            keep_clustered_vanished_services,
        )
        if is_cluster:
            set_autochecks_of_cluster(
                cluster_nodes,
                host_name,
                {
                    node: _node_services_following_cluster(
                        node,
                        host_name,
                        node_services=services_by_host_name[node],
                        kept_on_cluster=final_services,
                        effective_host=autochecks_config.effective_host,
                        settings=settings,
                    )
                    for node in cluster_nodes
                },
                autochecks_config.effective_host,
            )
        else:
            set_autochecks_of_real_hosts(host_name, list(final_services.values()))

        result.host_labels = TransitionCounter(
            new=len(host_labels.new),
            changed=len(host_labels.changed),
            removed=len(host_labels.vanished),
            kept=len(host_labels.unchanged),
        )
        # A discovery adds only new services and removes only vanished ones. Disabled services are
        # dropped from the file too, but the report counts them as kept.
        result.diff_text = _make_diff(
            host_labels.vanished,
            host_labels.new,
            (
                s.service
                for s in itertools.chain(
                    services.get("vanished", ()), services.get("clustered_vanished", ())
                )
                if s.service.newer.id() not in final_services
            ),
            (
                s.service
                for s in itertools.chain(services.get("new", ()), services.get("clustered_new", ()))
                if s.service.newer.id() in final_services
            ),
        )

    except MKTimeout:
        raise  # let general timeout through

    except Exception as e:
        if cmk.ccc.debug.enabled():
            raise
        result.error_text = str(e)

    return result


def _node_services_following_cluster(
    node: HostName,
    cluster: HostName,
    *,
    node_services: ServicesByTransition,
    kept_on_cluster: Container[ServiceID],
    effective_host: Callable[[HostName, AutocheckEntry], HostName],
    settings: DiscoverySettings,
) -> list[AutocheckServiceWithNodes]:
    """Select the node's entries for the services the cluster keeps

    The decision about a clustered service is made on the cluster's table. The node's table only
    supplies the node's own entry for it, so that each node keeps its own parameters and labels.
    A node that newly reports a service the cluster keeps gets its own entry for it, regardless of
    the settings. The node's own discovery adds this entry only as the settings ask for new
    services, so the two differ until a node no longer decides about the services of its cluster.
    """

    def belongs_to_cluster(entry: AutocheckServiceWithNodes) -> bool:
        # The old entry counts too: newly discovered labels may assign a clustered service to the
        # node, while the cluster's table still lists it as vanished. Without this, a service that
        # the cluster keeps would disappear from the node.
        return cluster in (
            effective_host(node, entry.service.older),
            effective_host(node, entry.service.newer),
        )

    return [
        _adopt_changes(entry, settings)
        for entries in node_services.values()
        for entry in entries
        if entry.service.newer.id() in kept_on_cluster and belongs_to_cluster(entry)
    ]


def _adopt_changes(
    entry: AutocheckServiceWithNodes, settings: DiscoverySettings
) -> AutocheckServiceWithNodes:
    """Take over the newly discovered parameters and labels only as far as the settings ask

    A service that is only discovered or only remembered is returned as it is.
    """
    previous, new = entry.service.previous, entry.service.new
    if previous is None or new is None:
        return entry
    return AutocheckServiceWithNodes(
        service=DiscoveredItem[AutocheckEntry](
            new=AutocheckEntry(
                check_plugin_name=new.check_plugin_name,
                item=new.item,
                parameters=(
                    new.parameters
                    if settings.update_changed_service_parameters
                    else previous.parameters
                ),
                service_labels=(
                    new.service_labels
                    if settings.update_changed_service_labels
                    else previous.service_labels
                ),
            ),
            previous=previous,
        ),
        nodes=entry.nodes,
    )


def _get_post_discovery_autocheck_services(
    host_name: HostName,
    services: ServicesByTransition,
    service_filters: _ServiceFilters,
    result: DiscoveryReport,
    get_service_description: Callable[[HostName, AutocheckEntry], ServiceName],
    settings: DiscoverySettings,
    keep_clustered_vanished_services: bool,
) -> Mapping[ServiceID, AutocheckServiceWithNodes]:
    """
    The output contains a selection of services in the states "new", "unchanged", "changed",
     "ignored", "vanished" and "clustered_*", depending on the settings.

    Service in with the state "custom", "active" and "manual" are currently not checked.

    Note:

        Discovered services that are shadowed by enforces services will vanish that way.

    """
    post_discovery_services = {}
    for check_transition, discovered_services_with_nodes in services.items():
        match check_transition:
            case "new":
                if settings.add_new_services:
                    new = {
                        s.service.newer.id(): s
                        for s in discovered_services_with_nodes
                        if service_filters.new(get_service_description(host_name, s.service.newer))
                    }
                    result.services.new += len(new)
                    post_discovery_services.update(new)

            case "unchanged":
                # keep currently existing valid services in any case
                post_discovery_services.update(
                    (s.service.newer.id(), s) for s in discovered_services_with_nodes
                )
                result.services.kept += len(discovered_services_with_nodes)

            case "ignored":
                # services matched by a "Disabled services" rule must not be persisted
                # to the autochecks file -- only monitored services are supposed to be
                # there (see werk 19800).  Drop them from the post-discovery output;
                # the disabled-services rule itself remains in place.
                result.services.kept += len(discovered_services_with_nodes)

            case "changed":
                for entry in discovered_services_with_nodes:
                    assert entry.service.previous is not None and entry.service.new is not None
                    new_entry = _adopt_changes(entry, settings)
                    post_discovery_services[entry.service.newer.id()] = new_entry
                    if new_entry.service.new != new_entry.service.previous:
                        result.services.changed += 1
                    else:
                        result.services.kept += 1

            case "vanished":
                # keep item, if we are currently only looking for new services
                # otherwise fix it: remove ignored and non-longer existing services
                for entry in discovered_services_with_nodes:
                    if settings.remove_vanished_services and service_filters.vanished(
                        get_service_description(host_name, entry.service.newer)
                    ):
                        result.services.removed += 1
                    else:
                        post_discovery_services[entry.service.newer.id()] = entry

                        result.services.kept += 1

            case "clustered_ignored":
                # Unlike "ignored", these are kept. Werk 19806 left them unchanged.
                post_discovery_services.update(
                    (s.service.newer.id(), s) for s in discovered_services_with_nodes
                )
                result.clustered_ignored += len(discovered_services_with_nodes)

            # The node writes the services of its cluster like its own: the settings decide
            # whether a new one is added and which changes are taken over.
            case "clustered_new":
                if settings.add_new_services:
                    clustered_new = {
                        s.service.newer.id(): s
                        for s in discovered_services_with_nodes
                        if service_filters.new(get_service_description(host_name, s.service.newer))
                    }
                    result.clustered_new += len(clustered_new)
                    post_discovery_services.update(clustered_new)

            case "clustered_old":
                post_discovery_services.update(
                    (s.service.newer.id(), _adopt_changes(s, settings))
                    for s in discovered_services_with_nodes
                )
                result.clustered_old += len(discovered_services_with_nodes)

            case "clustered_vanished":
                if keep_clustered_vanished_services:
                    post_discovery_services.update(
                        (s.service.newer.id(), s) for s in discovered_services_with_nodes
                    )
                result.clustered_vanished += len(discovered_services_with_nodes)

            case _:
                assert_never(check_transition)

    return post_discovery_services


def _make_diff(
    labels_vanished: Iterable[HostLabel],
    labels_new: Iterable[HostLabel],
    services_vanished: Iterable[DiscoveredItem[AutocheckEntry]],
    services_new: Iterable[DiscoveredItem[AutocheckEntry]],
) -> str:
    """Textual representation of what changed

    This is very similar to `cmk.utils.object_diff.make_object_diff`, but the rendering is easier to
    read (since we have objects of different type), and we already know the new/removed items.
    """
    return (
        "\n".join(
            [
                *(f"Removed host label: '{l.label}'." for l in labels_vanished),
                *(f"Added host label: '{l.label}'." for l in labels_new),
                *(
                    (
                        f"Removed service: Check plug-in '{s.newer.check_plugin_name}'."
                        if s.newer.item is None
                        else f"Removed service: Check plug-in '{s.newer.check_plugin_name}' / item '{s.newer.item}'."
                    )
                    for s in services_vanished
                ),
                *(
                    (
                        f"Added service: Check plug-in '{s.newer.check_plugin_name}'."
                        if s.newer.item is None
                        else f"Added service: Check plug-in '{s.newer.check_plugin_name}' / item '{s.newer.item}'."
                    )
                    for s in services_new
                ),
            ]
        )
        or "Nothing was changed."
    )


@dataclasses.dataclass(frozen=True)
class AutodiscoveryResult:
    discovery_result: DiscoveryReport | None
    activate: bool
    skipped: bool
    error: bool


def autodiscovery(
    host_name: HostName,
    *,
    cluster_nodes: Sequence[HostName],
    active_hosts: Container[HostName],
    clear_ruleset_matcher_caches: Callable[[], object],
    fetcher: FetcherFunction,
    parser: ParserFunction,
    summarizer: SummarizerFunction,
    section_plugins: Mapping[SectionName, SectionPlugin],
    section_error_handling: Callable[[SectionName, Sequence[object]], str],
    host_label_plugins: Mapping[SectionName, HostLabelPlugin],
    plugins: Mapping[CheckPluginName, DiscoveryPlugin],
    autochecks_config: AutochecksConfig,
    schedule_discovery_check: Callable[[HostName], object],
    rediscovery_parameters: RediscoveryParameters,
    invalidate_host_config: Callable[[], object],
    reference_time: float,
    oldest_queued: float,
    enforced_services: Container[ServiceID],
    on_error: OnError,
) -> AutodiscoveryResult:
    reason = _may_rediscover(
        rediscovery_parameters=rediscovery_parameters,
        reference_time=reference_time,
        oldest_queued=oldest_queued,
    )
    if reason:
        console.verbose(f"  skipped: {reason}")
        _logger.debug(f"autodiscovery: {host_name}  skipped: {reason}")
        return AutodiscoveryResult(discovery_result=None, activate=False, skipped=True, error=False)

    result = automation_discovery(
        host_name,
        is_cluster=False,
        cluster_nodes=cluster_nodes,
        active_hosts=active_hosts,
        clear_ruleset_matcher_caches=clear_ruleset_matcher_caches,
        parser=parser,
        fetcher=fetcher,
        summarizer=summarizer,
        section_plugins=section_plugins,
        section_error_handling=section_error_handling,
        host_label_plugins=host_label_plugins,
        plugins=plugins,
        autochecks_config=autochecks_config,
        settings=DiscoverySettings.from_vs(rediscovery_parameters.get("mode")),
        keep_clustered_vanished_services=rediscovery_parameters.get(
            "keep_clustered_vanished_services", True
        ),
        service_filters=_ServiceFilters.from_settings(rediscovery_parameters),
        enforced_services=enforced_services,
        on_error=on_error,
    )
    if result.error_text is not None:
        # for offline hosts the error message is empty. This is to remain
        # compatible with the automation code
        console.verbose(f"  failed: {result.error_text or 'host is offline'}")
        _logger.warning(
            f"autodiscovery: {host_name} failed: {result.error_text or 'host is offline'}"
        )
        return AutodiscoveryResult(discovery_result=None, activate=False, skipped=False, error=True)

    something_changed = (
        result.services.has_changes
        or result.host_labels.has_changes
        or result.clustered_new != 0
        or result.clustered_vanished != 0
    )

    if not something_changed:
        console.verbose("  nothing changed.")
        _logger.debug(f"autodiscovery: {host_name}: nothing changed.")
        activation_required = False
    else:
        console.verbose_no_lf(
            f"{result.services.total} services ({result.services.new} added, {result.services.changed} changed, "
            f"{result.services.removed} removed, {result.services.kept} kept, {result.clustered_new} clustered new, "
            f"{result.clustered_vanished}  clustered vanished) "
            f"and {result.host_labels.total} host labels ({result.host_labels.new} added, {result.host_labels.changed} changed, "
            f"{result.host_labels.removed} removed, {result.host_labels.kept} kept). "
        )
        _logger.info(
            f"autodiscovery: {host_name}:"
            f"{result.services.total} services ({result.services.new} added, {result.services.changed} changed, "
            f"{result.services.removed} removed, {result.services.kept} kept, {result.clustered_new} clustered new, "
            f"{result.clustered_vanished}  clustered vanished) "
            f"and {result.host_labels.total} host labels ({result.host_labels.new} added, {result.host_labels.changed} changed, "
            f"{result.host_labels.removed} removed, {result.host_labels.kept} kept). "
        )

        # Note: Even if the actual mark-for-discovery flag may have been created by a cluster host,
        #       the activation decision is based on the discovery configuration of the node
        activation_required = bool(rediscovery_parameters["activation"])

        # Enforce base code creating a new host config object after this change
        invalidate_host_config()

        # Now ensure that the discovery service is updated right after the changes
        schedule_discovery_check(host_name)

    if something_changed:
        return AutodiscoveryResult(
            discovery_result=result,
            activate=activation_required,
            skipped=False,
            error=False,
        )
    else:
        return AutodiscoveryResult(
            discovery_result=None, activate=False, skipped=False, error=False
        )


def _may_rediscover(
    rediscovery_parameters: RediscoveryParameters,
    reference_time: float,
    oldest_queued: float,
) -> str:
    if not set(rediscovery_parameters) >= {"excluded_time", "group_time"}:
        return "automatic discovery disabled for this host"

    now = time.localtime(reference_time)
    for start_hours_mins, end_hours_mins in rediscovery_parameters["excluded_time"]:
        start_time = time.struct_time(
            (
                now.tm_year,
                now.tm_mon,
                now.tm_mday,
                start_hours_mins[0],
                start_hours_mins[1],
                0,
                now.tm_wday,
                now.tm_yday,
                now.tm_isdst,
            )
        )

        end_time = time.struct_time(
            (
                now.tm_year,
                now.tm_mon,
                now.tm_mday,
                end_hours_mins[0],
                end_hours_mins[1],
                0,
                now.tm_wday,
                now.tm_yday,
                now.tm_isdst,
            )
        )

        if start_time <= now <= end_time:
            return "we are currently in a disallowed time of day"

    if reference_time - oldest_queued < rediscovery_parameters["group_time"]:
        return "last activation is too recent"

    return ""


# Creates a table of all services that a host has or could have according
# to service discovery. The result is a tuple of services / labels, where
# the services are in a dictionary of the form
# service_transition -> List[Service]
# service_transition is the reason/state/source of the service:
#    "new"           : Check is discovered but currently not yet monitored
#    "unchanged"     : Check is discovered and already monitored (most common)
#    "changed"       : Check is discovered and already monitored but changed
#    "vanished"      : Check had been discovered previously, but item has vanished
#    "ignored"       : discovered or static, but disabled via ignored_services
#    "clustered_new" : New service found on a node that belongs to a cluster
#    "clustered_old" : Old service found on a node that belongs to a cluster
# This function is cluster-aware
def get_host_services_by_host_name(
    host_name: HostName,
    *,
    existing_services: Mapping[HostName, Sequence[AutocheckEntry]],
    discovered_services: Mapping[HostName, Sequence[AutocheckEntry]],
    is_cluster: bool,
    cluster_nodes: Iterable[HostName],
    autochecks_config: AutochecksConfig,
    enforced_services: Container[ServiceID],
) -> dict[HostName, ServicesByTransition]:
    services_by_host_name: dict[HostName, ServicesTable[_Transition]]
    if is_cluster:
        services_by_host_name = {
            **_get_cluster_services(
                host_name,
                existing_services=existing_services,
                discovered_services=discovered_services,
                cluster_nodes=cluster_nodes,
                autochecks_config=autochecks_config,
            )
        }
    else:
        services_by_host_name = {
            host_name: {
                **make_table(
                    host_name,
                    analyse_services(
                        existing_services=existing_services[host_name],
                        discovered_services=discovered_services[host_name],
                        run_plugin_names=EVERYTHING,
                        forget_existing=False,
                        keep_vanished=False,
                    ),
                    autochecks_config,
                )
            }
        }

    # remove the ones shadowed by enforced services
    return {
        h: _group_by_transition({k: v for k, v in s.items() if k not in enforced_services})
        for h, s in services_by_host_name.items()
    }


def discovery_by_host(  # should go to a different file, I think.
    host_names: Sequence[HostName],
    providers: Mapping[HostKey, Provider],
    plugins: Mapping[CheckPluginName, DiscoveryPlugin],
    on_error: OnError,
) -> Mapping[HostName, Sequence[AutocheckEntry]]:
    candidates = find_plugins(
        providers,
        [(plugin_name, plugin.sections) for plugin_name, plugin in plugins.items()],
    )

    section.section_step("Executing discovery plugins (%d)" % len(candidates))
    console.debug(f"  Trying discovery with: {', '.join(str(n) for n in candidates)}")
    _logger.debug(f"  Trying discovery with: {', '.join(str(n) for n in candidates)}")

    try:
        discovered_services = {
            host_name: discover_services(
                host_name, candidates, providers=providers, plugins=plugins, on_error=on_error
            )
            for host_name in host_names
        }
    except KeyboardInterrupt:
        raise MKGeneralException("Interrupted by Ctrl-C.")

    return discovered_services


def make_table(
    host_name: HostName,
    entries: QualifiedDiscovery[AutocheckEntry],
    autochecks_config: AutochecksConfig,
) -> ServicesTable[_Transition]:
    return {
        entry.newer.id(): ServicesTableEntry(
            transition=_node_service_source(
                host_name,
                entry.newer,
                ignore_service=autochecks_config.ignore_service,
                ignore_plugin=autochecks_config.ignore_plugin,
                check_source=service_transition,
                cluster_name=autochecks_config.effective_host(host_name, entry.newer),
            ),
            autocheck=entry,
            hosts=[host_name],
        )
        for service_transition, entry in entries.chain_with_transition()
    }


def _node_service_source(
    host_name: HostName,
    entry: AutocheckEntry,
    *,
    ignore_service: Callable[[HostName, AutocheckEntry], bool],
    ignore_plugin: Callable[[HostName, CheckPluginName], bool],
    check_source: _BasicTransition,
    cluster_name: HostName,
) -> _Transition:
    if host_name == cluster_name:
        if check_source != "vanished" and (
            ignore_plugin(host_name, entry.check_plugin_name) or ignore_service(host_name, entry)
        ):
            return "ignored"
        return check_source

    # TODO: this does not make much sense. If the service is clustered, but ignored _on that cluster_, it should be shown there.
    if check_source != "vanished" and (
        ignore_service(cluster_name, entry) or ignore_plugin(cluster_name, entry.check_plugin_name)
    ):
        return "ignored"

    if check_source == "vanished":
        return "clustered_vanished"
    if check_source in ("changed", "unchanged"):
        return "clustered_old"
    return "clustered_new"


def _make_cluster_table(
    entries: QualifiedDiscovery[AutocheckEntry],
    node_tables: Mapping[HostName, ServicesTable[_Transition]],
    is_ignored_on_cluster: Callable[[AutocheckEntry], bool],
) -> ServicesTable[_Transition]:
    return {
        (sid := entry.newer.id()): ServicesTableEntry(
            transition="ignored"
            if service_transition != "vanished" and is_ignored_on_cluster(entry.newer)
            else service_transition,
            autocheck=entry,
            hosts=[
                hn
                for hn, entries in node_tables.items()
                if sid in entries and entries[sid].autocheck.new is not None
            ],
        )
        for service_transition, entry in entries.chain_with_transition()
    }


def _group_by_transition(
    transition_services: ServicesTable[_Transition],
) -> ServicesByTransition:
    services_by_transition: ServicesByTransition = {}
    for service in transition_services.values():
        services_by_transition.setdefault(
            service.transition,
            [],
        ).append(AutocheckServiceWithNodes(service.autocheck, service.hosts))
    return services_by_transition


def _get_cluster_services(
    host_name: HostName,
    *,
    cluster_nodes: Iterable[HostName],
    existing_services: Mapping[HostName, Sequence[AutocheckEntry]],
    discovered_services: Mapping[HostName, Sequence[AutocheckEntry]],
    autochecks_config: AutochecksConfig,
) -> dict[HostName, ServicesTable[_Transition]]:
    # should/can we move these up the stack?
    def is_ignored(hn: HostName, entry: AutocheckEntry) -> bool:
        if autochecks_config.ignore_plugin(hn, entry.check_plugin_name):
            return True
        return autochecks_config.ignore_service(hn, entry)

    def appears_on_cluster(node_name: HostName, entry: AutocheckEntry) -> bool:
        return (
            not is_ignored(node_name, entry)
            and autochecks_config.effective_host(node_name, entry) == host_name
        )

    def was_on_cluster(node_name: HostName, entry: AutocheckEntry) -> bool:
        # Like appears_on_cluster but without the ignore filter: a service that
        # previously existed on this cluster must be included in the preexisting
        # list even when a disabled rule now matches it, so that it can surface
        # as "vanished" rather than being silently dropped.
        return autochecks_config.effective_host(node_name, entry) == host_name

    nodes_discovery_results = {
        node: analyse_services(
            existing_services=existing_services[node],
            discovered_services=discovered_services[node],
            run_plugin_names=EVERYTHING,
            forget_existing=False,
            keep_vanished=False,
        )
        for node in cluster_nodes
    }
    node_tables = {
        hn: make_table(hn, entries, autochecks_config)
        for hn, entries in nodes_discovery_results.items()
    }
    clusters_discovery_result = QualifiedDiscovery(
        preexisting=merge_cluster_autochecks(
            {hn: q.preexisting for hn, q in nodes_discovery_results.items()},
            was_on_cluster,
        ),
        current=merge_cluster_autochecks(
            {hn: q.current for hn, q in nodes_discovery_results.items()},
            appears_on_cluster,
        ),
    )

    return {
        host_name: _make_cluster_table(
            clusters_discovery_result,
            node_tables,
            is_ignored_on_cluster=lambda entry: is_ignored(host_name, entry),
        ),
        **node_tables,
    }
