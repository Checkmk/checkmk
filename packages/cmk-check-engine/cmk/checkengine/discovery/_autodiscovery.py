#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import dataclasses
import logging
import time
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from pathlib import Path
from typing import assert_never, Literal

from cmk.ccc.exceptions import MKGeneralException, MKTimeout, OnError
from cmk.ccc.hostaddress import Cluster, HostName, MonitoredHost, RealHost
from cmk.checkengine.auto_queue import AutoQueue
from cmk.checkengine.fetcher_abc import FetcherFunction
from cmk.checkengine.helper_interface import HostKey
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
from cmk.inventory.host_labels import InventorizedHostLabelsStore
from cmk.ruleset_matcher.labels import DiscoveredHostLabelsStore, HostLabel, merge_cluster_labels
from cmk.utils.everythingtype import EVERYTHING
from cmk.utils.servicename import ServiceName

from ._autochecks import (
    AutochecksConfig,
    AutocheckServiceWithNodes,
    AutochecksStore,
    merge_cluster_autochecks,
    set_autochecks_of_cluster,
    set_autochecks_of_real_hosts,
)
from ._discover.host_labels import discover_host_labels, HostLabelPlugin
from ._discover.services import analyse_services, discover_services, find_plugins
from ._utils.filters import RediscoveryParameters, ServiceFilters
from ._utils.params import DiscoveryCheckParameters
from .types import DiscoveredItem, DiscoverySettings, QualifiedDiscovery

__all__ = ["get_host_services_by_host_name", "discovery_by_host"]
logger = logging.getLogger(__name__)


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
    clustered_ignored: int = 0  # disabled, so not kept

    # None  -> No error occurred
    # ""    -> Not monitored (disabled host)
    # "..." -> An error message about the failed discovery
    error_text: str | None = None

    # An optional text to describe the services changed by the operation
    diff_text: str | None = None


BasicTransition = Literal["changed", "unchanged", "new", "vanished"]
Transition = (
    BasicTransition
    | Literal[
        "ignored", "clustered_old", "clustered_new", "clustered_vanished", "clustered_ignored"
    ]
)


@dataclasses.dataclass
class ServicesTableEntry[L: str]:
    transition: L
    autocheck: DiscoveredItem[AutocheckEntry]
    hosts: list[HostName]


type ServicesTable[L: str] = dict[ServiceID, ServicesTableEntry[L]]
ServicesByTransition = dict[Transition, list[AutocheckServiceWithNodes]]


def _stored_host_labels(
    host: MonitoredHost, discovered_host_labels_dir: Path, *, debug: bool
) -> Sequence[HostLabel]:
    match host:
        case RealHost():
            return DiscoveredHostLabelsStore(host.name, discovered_host_labels_dir).load(
                debug=debug
            )
        case Cluster():
            return merge_cluster_labels(
                [
                    DiscoveredHostLabelsStore(node, discovered_host_labels_dir).load(debug=debug)
                    for node in host.nodes
                ]
            )


def _unchanged_host_labels(
    host: MonitoredHost, discovered_host_labels_dir: Path, *, debug: bool
) -> QualifiedDiscovery[HostLabel]:
    stored = _stored_host_labels(host, discovered_host_labels_dir, debug=debug)
    return QualifiedDiscovery(preexisting=stored, current=stored)


# determine changed services on host.
# param servic_filter: if a filter is set, it controls whether items are touched by the discovery.
#                       if it returns False for a new item it will not be added, if it returns
#                       False for a vanished item, that item is kept
def automation_discovery(
    host: MonitoredHost,
    *,
    omd_root: Path,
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
    service_filters: ServiceFilters | None,
    enforced_services: Container[ServiceID],
    on_error: OnError,
    section_error_handling: Callable[[SectionName, Sequence[object]], str],
    autochecks_dir: Path,
    discovered_host_labels_dir: Path,
    inventorized_host_labels_dir: Path,
    debug: bool,
) -> DiscoveryReport:
    logger.debug("Doing discovery with '%(settings)s'", {"settings": settings})
    result = DiscoveryReport()
    host_name = host.name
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
        fetched = fetcher(host, ip_address=None)
        host_sections = parser(fetched)
        if failed_sources_results := [r for r in summarizer(host_sections) if r.state != 0]:
            return DiscoveryReport(error_text=", ".join(r.summary for r in failed_sources_results))

        host_sections_by_host = group_by_host(
            ((HostKey(s.hostname, s.source_type), r.ok) for s, r in host_sections if r.is_ok())
        )
        store_piggybacked_sections(host_sections_by_host, omd_root)
        providers = make_providers(
            host_sections_by_host,
            section_plugins,
            error_handling=section_error_handling,
            debug=debug,
        )

        host_labels: QualifiedDiscovery[HostLabel]
        match host:
            case RealHost():
                if settings.update_host_labels:
                    host_labels = QualifiedDiscovery[HostLabel](
                        preexisting=DiscoveredHostLabelsStore(
                            host.name, discovered_host_labels_dir
                        ).load(debug=debug),
                        current=discover_host_labels(
                            host.name,
                            host_label_plugins,
                            providers=providers,
                            on_error=on_error,
                            inventorized_host_labels=InventorizedHostLabelsStore(
                                host.name, inventorized_host_labels_dir
                            ).load(),
                        ),
                    )
                    DiscoveredHostLabelsStore(host.name, discovered_host_labels_dir).save(
                        host_labels.present
                    )
                    if not service_changes_requested:
                        result.diff_text = _make_diff(host_labels.vanished, host_labels.new, (), ())
                        return result
                else:
                    host_labels = _unchanged_host_labels(
                        host, discovered_host_labels_dir, debug=debug
                    )
            case Cluster():
                host_labels = _unchanged_host_labels(host, discovered_host_labels_dir, debug=debug)

        if host_labels.new or host_labels.vanished or host_labels.changed:
            # Rulesets for service discovery can match based on the hosts labels.
            clear_ruleset_matcher_caches()

        discovered_services = discovery_by_host(
            host.data_hosts,
            providers,
            plugins,
            on_error,
            debug=debug,
        )
        services: ServicesByTransition
        final_services: Mapping[ServiceID, AutocheckServiceWithNodes]
        match host:
            case RealHost():
                services = get_host_services_by_host_name(
                    host,
                    existing_services={
                        host_name: AutochecksStore(host_name, autochecks_dir).read(debug=debug)
                    },
                    discovered_services=discovered_services,
                    autochecks_config=autochecks_config,
                    enforced_services=enforced_services,
                )[host_name]
                final_services = get_post_discovery_autocheck_services(
                    host_name,
                    services,
                    service_filters or ServiceFilters.accept_all(),
                    result,
                    autochecks_config.service_description,
                    settings,
                    keep_clustered_vanished_services,
                )
                set_autochecks_of_real_hosts(
                    host_name, list(final_services.values()), autochecks_dir, debug=debug
                )
            case Cluster():
                services, final_services = apply_cluster_discovery(
                    host,
                    discovered_services=discovered_services,
                    autochecks_config=autochecks_config,
                    enforced_services=enforced_services,
                    run_plugin_names=EVERYTHING,
                    settings=settings,
                    service_filters=service_filters or ServiceFilters.accept_all(),
                    report=result,
                    autochecks_dir=autochecks_dir,
                    debug=debug,
                )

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
                for s in (
                    *it
                    for it in (services.get("vanished", ()), services.get("clustered_vanished", ()))
                )
                if s.service.newer.id() not in final_services
            ),
            (
                s.service
                for s in (
                    *it for it in (services.get("new", ()), services.get("clustered_new", ()))
                )
                if s.service.newer.id() in final_services
            ),
        )

    except MKTimeout:
        raise  # let general timeout through

    except Exception as e:
        logger.exception("Discovery failed")
        if debug:
            raise
        result.error_text = str(e)

    return result


def apply_cluster_discovery(
    cluster: Cluster,
    *,
    discovered_services: Mapping[HostName, Sequence[AutocheckEntry]],
    autochecks_config: AutochecksConfig,
    enforced_services: Container[ServiceID],
    run_plugin_names: Container[CheckPluginName],
    settings: DiscoverySettings,
    service_filters: ServiceFilters,
    report: DiscoveryReport,
    autochecks_dir: Path,
    debug: bool,
) -> tuple[ServicesByTransition, Mapping[ServiceID, AutocheckServiceWithNodes]]:
    """Decide about the services of a cluster and write them into the autochecks files of its nodes

    A cluster has no autochecks file of its own. Its services are stored in the files of its
    nodes, and the nodes' own services stay as they are.

    The decision follows the given settings and service filters. `discovered_services` holds what
    the plugins in `run_plugin_names` found on each node; services of other plugins stay as they
    are. The report counts the cluster's services.

    Returns the cluster's services by transition and the services the cluster has after the
    discovery.
    """
    services_by_host_name = get_host_services_by_host_name(
        cluster,
        existing_services={
            node: AutochecksStore(node, autochecks_dir).read(debug=debug) for node in cluster.nodes
        },
        discovered_services=discovered_services,
        autochecks_config=autochecks_config,
        enforced_services=enforced_services,
        run_plugin_names=run_plugin_names,
    )
    services = services_by_host_name[cluster.name]
    kept_on_cluster = get_post_discovery_autocheck_services(
        cluster.name,
        services,
        service_filters,
        report,
        autochecks_config.service_description,
        settings,
        # The cluster's own table has no clustered services, so this has no effect.
        keep_clustered_vanished_services=True,
    )
    _set_autochecks_following_cluster(
        cluster,
        services_by_host_name=services_by_host_name,
        kept_on_cluster=kept_on_cluster,
        effective_host=autochecks_config.effective_host,
        settings=settings,
        autochecks_dir=autochecks_dir,
        debug=debug,
    )
    return services, kept_on_cluster


def _set_autochecks_following_cluster(
    cluster: Cluster,
    *,
    services_by_host_name: Mapping[HostName, ServicesByTransition],
    kept_on_cluster: Container[ServiceID],
    effective_host: Callable[[HostName, AutocheckEntry], HostName],
    settings: DiscoverySettings,
    autochecks_dir: Path,
    debug: bool,
) -> None:
    """Write what the discovery of a cluster decided into the autochecks files of its nodes

    A cluster has no autochecks file of its own. Each node keeps its own entry for every service
    that the cluster keeps. The services of the nodes themselves stay as they are.
    """
    set_autochecks_of_cluster(
        cluster.nodes,
        cluster.name,
        {
            node: _node_services_following_cluster(
                node,
                cluster.name,
                node_services=services_by_host_name[node],
                kept_on_cluster=kept_on_cluster,
                effective_host=effective_host,
                settings=settings,
            )
            for node in cluster.nodes
        },
        effective_host,
        autochecks_dir,
        debug=debug,
    )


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


def get_post_discovery_autocheck_services(
    host_name: HostName,
    services: ServicesByTransition,
    service_filters: ServiceFilters,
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
                # there (see werk 19806).  Drop them from the post-discovery output;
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
                # Like "ignored": disabled services are not persisted (see werk 19806).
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
    host: MonitoredHost,
    *,
    omd_root: Path,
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
    autochecks_dir: Path,
    discovered_host_labels_dir: Path,
    inventorized_host_labels_dir: Path,
    debug: bool,
) -> AutodiscoveryResult:
    if not _may_rediscover(
        host_name=host.name,
        rediscovery_parameters=rediscovery_parameters,
        reference_time=reference_time,
        oldest_queued=oldest_queued,
    ):
        return AutodiscoveryResult(discovery_result=None, activate=False, skipped=True, error=False)

    result = automation_discovery(
        host,
        omd_root=omd_root,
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
        service_filters=ServiceFilters.from_settings(rediscovery_parameters),
        enforced_services=enforced_services,
        on_error=on_error,
        autochecks_dir=autochecks_dir,
        discovered_host_labels_dir=discovered_host_labels_dir,
        inventorized_host_labels_dir=inventorized_host_labels_dir,
        debug=debug,
    )
    if result.error_text is not None:
        # for offline hosts the error message is empty. This is to remain
        # compatible with the automation code
        logger.warning(
            "Autodiscovery on host %(host_name)s failed: %(reason)s",
            {"host_name": host.name, "reason": result.error_text or "host is offline"},
        )
        return AutodiscoveryResult(discovery_result=None, activate=False, skipped=False, error=True)

    something_changed = (
        result.services.has_changes
        or result.host_labels.has_changes
        or result.clustered_new != 0
        or result.clustered_vanished != 0
    )

    if not something_changed:
        logger.debug("Nothing changed for host %(host_name)s", {"host_name": host.name})
        activation_required = False
    else:
        logger.info(
            "%(services_total)s services (%(services_added)s added, %(services_changed)s changed, "
            "%(services_removed)s removed, %(services_kept)s kept, %(services_clustered_new)s clustered new, "
            "%(services_clustered_vanished)s  clustered vanished) "
            "and %(host_labels_total)s host labels (%(host_labels_added)s added, %(host_labels_changed)s changed, "
            "%(host_labels_removed)s removed, %(host_labels_kept)s kept). ",
            {
                "services_total": result.services.total,
                "services_added": result.services.new,
                "services_changed": result.services.changed,
                "services_removed": result.services.removed,
                "services_kept": result.services.kept,
                "services_clustered_new": result.clustered_new,
                "services_clustered_vanished": result.clustered_vanished,
                "host_labels_total": result.host_labels.total,
                "host_labels_added": result.host_labels.new,
                "host_labels_changed": result.host_labels.changed,
                "host_labels_removed": result.host_labels.removed,
                "host_labels_kept": result.host_labels.kept,
            },
        )

        activation_required = bool(rediscovery_parameters["activation"])

        # Enforce base code creating a new host config object after this change
        invalidate_host_config()

        # Now ensure that the discovery service is updated right after the changes
        schedule_discovery_check(host.name)

    if something_changed:
        return AutodiscoveryResult(
            discovery_result=result,
            activate=activation_required,
            skipped=False,
            error=False,
        )
    return AutodiscoveryResult(discovery_result=None, activate=False, skipped=False, error=False)


def remove_hosts_never_rediscovered(
    queue: AutoQueue,
    discovery_check_parameters: Callable[[HostName], DiscoveryCheckParameters],
) -> None:
    """Remove the hosts from the queue that periodic service discovery never discovers

    These are the hosts without a discovery check or without automatic updates of the service
    configuration. Such a host would otherwise stay in the queue forever.
    """
    for host_name in queue:
        if not _discovers_periodically(discovery_check_parameters(host_name)):
            logger.debug(
                "Removing host from autodiscovery queue: '%(host_name)s'"
                " (never discovered periodically)",
                {"host_name": host_name},
            )
            queue.remove(host_name)


def rediscovery_waiting_since(
    queue: AutoQueue,
    discovery_check_parameters: Callable[[HostName], DiscoveryCheckParameters],
    reference_time: float,
) -> float | None:
    """When the host that has waited longest for periodic service discovery was queued

    The group time counts from this moment. A host that is never discovered, or that is in one of
    its excluded time ranges at `reference_time`, doesn't count. None if no queued host counts.
    """
    return queue.oldest(
        among={
            host_name
            for host_name in queue
            if _discovers_periodically(parameters := discovery_check_parameters(host_name))
            and not _in_excluded_time(parameters.rediscovery, reference_time)
        }
    )


def _discovers_periodically(parameters: DiscoveryCheckParameters) -> bool:
    return not parameters.commandline_only and _updates_automatically(parameters.rediscovery)


def _updates_automatically(rediscovery_parameters: RediscoveryParameters) -> bool:
    return set(rediscovery_parameters) >= {"excluded_time", "group_time"}


def _may_rediscover(
    host_name: HostName,
    rediscovery_parameters: RediscoveryParameters,
    reference_time: float,
    oldest_queued: float,
) -> bool:
    if not _updates_automatically(rediscovery_parameters):
        logger.debug(
            "Automatic discovery disabled for host '%(host_name)s'", {"host_name": host_name}
        )
        return False

    if _in_excluded_time(rediscovery_parameters, reference_time):
        logger.debug(
            "Automatic discovery disallowed at this time of day for host '%(host_name)s'",
            {"host_name": host_name},
        )
        return False

    if reference_time - oldest_queued < rediscovery_parameters["group_time"]:
        logger.debug("Automatic discovery disallowed as last activation is too recent")
        return False

    return True


def _in_excluded_time(rediscovery_parameters: RediscoveryParameters, reference_time: float) -> bool:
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
            return True

    return False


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
    host: MonitoredHost,
    *,
    existing_services: Mapping[HostName, Sequence[AutocheckEntry]],
    discovered_services: Mapping[HostName, Sequence[AutocheckEntry]],
    autochecks_config: AutochecksConfig,
    enforced_services: Container[ServiceID],
    run_plugin_names: Container[CheckPluginName] = EVERYTHING,
) -> dict[HostName, ServicesByTransition]:
    # `run_plugin_names` restricts which plugins were actually (re)discovered.  Existing
    # services of plugins that were not run are always remembered and kept, so they keep their
    # "unchanged" transition instead of surfacing as "vanished".  This is what allows the
    # commandline entrypoint to honour `cmk -II --plugins ...` without dropping services of the
    # plugins that were not selected.  The other callers discover every plugin and rely on the
    # `EVERYTHING` default.
    services_by_host_name: Mapping[HostName, ServicesTable[Transition]]
    match host:
        case RealHost():
            services_by_host_name = {
                host.name: make_table(
                    host.name,
                    analyse_services(
                        existing_services=existing_services[host.name],
                        discovered_services=discovered_services[host.name],
                        run_plugin_names=run_plugin_names,
                        forget_existing=False,
                        keep_vanished=False,
                    ),
                    autochecks_config,
                )
            }
        case Cluster():
            services_by_host_name = _get_cluster_services(
                host,
                existing_services=existing_services,
                discovered_services=discovered_services,
                autochecks_config=autochecks_config,
                run_plugin_names=run_plugin_names,
            )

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
    debug: bool,
) -> Mapping[HostName, Sequence[AutocheckEntry]]:
    candidates = find_plugins(
        providers,
        [(plugin_name, plugin.sections) for plugin_name, plugin in plugins.items()],
    )
    logger.debug(
        "Executing discovery plugins: %(plugins)s (total: %(total)d)",
        {"plugins": candidates, "total": len(candidates)},
    )

    try:
        discovered_services = {
            host_name: discover_services(
                host_name,
                candidates,
                providers=providers,
                plugins=plugins,
                on_error=on_error,
                debug=debug,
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
) -> ServicesTable[Transition]:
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
    check_source: BasicTransition,
    cluster_name: HostName,
) -> Transition:
    if host_name == cluster_name:
        if check_source != "vanished" and (
            ignore_plugin(host_name, entry.check_plugin_name) or ignore_service(host_name, entry)
        ):
            return "ignored"
        return check_source

    # A clustered service is disabled by the rules of the cluster, not by those of the node.
    if check_source != "vanished" and (
        ignore_service(cluster_name, entry) or ignore_plugin(cluster_name, entry.check_plugin_name)
    ):
        return "clustered_ignored"

    if check_source == "vanished":
        return "clustered_vanished"
    if check_source in ("changed", "unchanged"):
        return "clustered_old"
    return "clustered_new"


def _make_cluster_table(
    entries: QualifiedDiscovery[AutocheckEntry],
    node_tables: Mapping[HostName, ServicesTable[Transition]],
    is_ignored_on_cluster: Callable[[AutocheckEntry], bool],
) -> ServicesTable[Transition]:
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
    transition_services: ServicesTable[Transition],
) -> ServicesByTransition:
    services_by_transition: ServicesByTransition = {}
    for service in transition_services.values():
        services_by_transition.setdefault(
            service.transition,
            [],
        ).append(AutocheckServiceWithNodes(service.autocheck, service.hosts))
    return services_by_transition


def _get_cluster_services(
    cluster: Cluster,
    *,
    existing_services: Mapping[HostName, Sequence[AutocheckEntry]],
    discovered_services: Mapping[HostName, Sequence[AutocheckEntry]],
    autochecks_config: AutochecksConfig,
    run_plugin_names: Container[CheckPluginName] = EVERYTHING,
) -> dict[HostName, ServicesTable[Transition]]:
    # should/can we move these up the stack?
    def is_ignored(hn: HostName, entry: AutocheckEntry) -> bool:
        if autochecks_config.ignore_plugin(hn, entry.check_plugin_name):
            return True
        return autochecks_config.ignore_service(hn, entry)

    # No ignore filter here: a clustered service is disabled by the rules of the
    # cluster, and those are applied when the cluster's table is made.
    def appears_on_cluster(node_name: HostName, entry: AutocheckEntry) -> bool:
        return autochecks_config.effective_host(node_name, entry) == cluster.name

    nodes_discovery_results = {
        node: analyse_services(
            existing_services=existing_services[node],
            discovered_services=discovered_services[node],
            run_plugin_names=run_plugin_names,
            forget_existing=False,
            keep_vanished=False,
        )
        for node in cluster.nodes
    }
    node_tables = {
        hn: make_table(hn, entries, autochecks_config)
        for hn, entries in nodes_discovery_results.items()
    }
    clusters_discovery_result = QualifiedDiscovery(
        preexisting=merge_cluster_autochecks(
            {hn: q.preexisting for hn, q in nodes_discovery_results.items()},
            appears_on_cluster,
        ),
        current=merge_cluster_autochecks(
            {hn: q.current for hn, q in nodes_discovery_results.items()},
            appears_on_cluster,
        ),
    )

    return {
        cluster.name: _make_cluster_table(
            clusters_discovery_result,
            node_tables,
            is_ignored_on_cluster=lambda entry: is_ignored(cluster.name, entry),
        ),
        **node_tables,
    }
