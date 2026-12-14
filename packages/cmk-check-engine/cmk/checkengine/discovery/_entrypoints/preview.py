#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import itertools
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from cmk import trace
from cmk.ccc.exceptions import OnError
from cmk.ccc.hostaddress import Cluster, HostAddress, HostName, MonitoredHost, RealHost
from cmk.checkengine.checkerplugin import CheckerPlugin, ConfiguredService
from cmk.checkengine.discovery._autochecks import AutochecksConfig, AutochecksStore
from cmk.checkengine.discovery._autodiscovery import (
    get_host_services_by_host_name,
    Transition,
)
from cmk.checkengine.discovery._discover.host_labels import (
    analyse_cluster_labels,
    discover_host_labels,
    HostLabelPlugin,
)
from cmk.checkengine.discovery._discover.services import discovery_by_host
from cmk.checkengine.discovery.types import QualifiedDiscovery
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
from cmk.checkengine.specs.checkresults import (
    ActiveCheckResult,
    MetricTuple,
    SubmittableServiceCheckResult,
)
from cmk.checkengine.specs.parameters import (
    TimespecificParameters,
    TimespecificParametersPreview,
)
from cmk.checkengine.summarize import SummarizerFunction
from cmk.inventory.host_labels import InventorizedHostLabelsStore
from cmk.ruleset_matcher.labels import DiscoveredHostLabelsStore, HostLabel
from cmk.utils.servicename import Item

__all__ = ["CheckPreview", "CheckPreviewEntry", "get_check_preview"]


logger = logging.getLogger(__name__)
tracer = trace.get_tracer()


@dataclass(frozen=True)
class CheckPreviewEntry:
    check_source: str
    check_plugin_name: str
    ruleset_name: str | None
    discovery_ruleset_name: str | None
    item: Item
    old_discovered_parameters: Mapping[str, object]
    new_discovered_parameters: Mapping[str, object]
    effective_parameters: TimespecificParametersPreview | Mapping[str, object]
    description: str
    state: int | None
    output: str
    # Service discovery never uses the perfdata in the check table. That entry
    # is constantly discarded, yet passed around(back and forth) as part of the
    # discovery result in the request elements. Some perfdata VALUES are not parsable
    # by ast.literal_eval such as "inf" it lead to ValueErrors. Thus keep perfdata empty
    metrics: list[MetricTuple]
    old_labels: Mapping[str, str]
    new_labels: Mapping[str, str]
    found_on_nodes: list[HostName]


@dataclass(frozen=True)
class CheckPreview:
    table: Mapping[HostName, Sequence[CheckPreviewEntry]]
    labels: QualifiedDiscovery[HostLabel]
    source_results: Sequence[ActiveCheckResult]
    kept_labels: Mapping[HostName, Sequence[HostLabel]]


def _analyse_host_labels(
    host: MonitoredHost,
    host_label_plugins: Mapping[SectionName, HostLabelPlugin],
    *,
    providers: Mapping[HostKey, Provider],
    on_error: OnError,
    discovered_host_labels_dir: Path,
    inventorized_host_labels_dir: Path,
    debug: bool,
) -> tuple[QualifiedDiscovery[HostLabel], Mapping[HostName, Sequence[HostLabel]]]:
    match host:
        case RealHost():
            host_labels = QualifiedDiscovery[HostLabel](
                preexisting=DiscoveredHostLabelsStore(host.name, discovered_host_labels_dir).load(
                    debug=debug
                ),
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
            return host_labels, {host.name: host_labels.present}
        case Cluster():
            return analyse_cluster_labels(
                host.name,
                host.nodes,
                discovered_host_labels={
                    node_name: discover_host_labels(
                        node_name,
                        host_label_plugins,
                        providers=providers,
                        on_error=on_error,
                        inventorized_host_labels=InventorizedHostLabelsStore(
                            node_name, inventorized_host_labels_dir
                        ).load(),
                    )
                    for node_name in host.nodes
                },
                existing_host_labels={
                    node_name: DiscoveredHostLabelsStore(
                        node_name, discovered_host_labels_dir
                    ).load(debug=debug)
                    for node_name in host.nodes
                },
            )


def get_check_preview(
    host: MonitoredHost,
    ip_address: HostAddress | None,
    *,
    omd_root: Path,
    parser: ParserFunction,
    fetcher: FetcherFunction,
    summarizer: SummarizerFunction,
    section_plugins: Mapping[SectionName, SectionPlugin],
    section_error_handling: Callable[[SectionName, Sequence[object]], str],
    host_label_plugins: Mapping[SectionName, HostLabelPlugin],
    discovery_plugins: Mapping[CheckPluginName, DiscoveryPlugin],
    check_plugins: Mapping[CheckPluginName, CheckerPlugin],
    autochecks_config: AutochecksConfig,
    compute_check_parameters: Callable[[HostName, AutocheckEntry], TimespecificParameters],
    enforced_services: Mapping[ServiceID, ConfiguredService],
    on_error: OnError,
    timeperiods_active: Mapping[str, bool],
    autochecks_dir: Path,
    discovered_host_labels_dir: Path,
    inventorized_host_labels_dir: Path,
    debug: bool,
) -> CheckPreview:
    """Get the list of service of a host or cluster and guess the current state of
    all services if possible. Those are for example (only?) displayed in the UI discovery page
    """
    host_name = host.name
    with tracer.span("preview.fetch", attributes={"cmk.host_name": host_name}):
        fetched = fetcher(host, ip_address=ip_address)
    with tracer.span("preview.parse", attributes={"cmk.host_name": host_name}):
        host_sections = parser(fetched)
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

    host_labels, kept_labels = _analyse_host_labels(
        host,
        host_label_plugins,
        providers=providers,
        on_error=on_error,
        discovered_host_labels_dir=discovered_host_labels_dir,
        inventorized_host_labels_dir=inventorized_host_labels_dir,
        debug=debug,
    )

    for result in itertools.chain.from_iterable(
        resolver.parsing_errors() for resolver in providers.values()
    ):
        for line in result.details:
            logger.warning(line)

    with tracer.span("preview.discover_services", attributes={"cmk.host_name": host_name}):
        discovered_services = discovery_by_host(
            host.data_hosts,
            providers,
            discovery_plugins,
            on_error,
            debug=debug,
        )
    grouped_services_by_host = get_host_services_by_host_name(
        host,
        existing_services={
            n: AutochecksStore(n, autochecks_dir).read(debug=debug) for n in host.data_hosts
        },
        discovered_services=discovered_services,
        autochecks_config=autochecks_config,
        enforced_services=enforced_services,
    )

    passive_rows_by_host = {
        h: [
            _check_preview_table_row(
                host if h == host_name else RealHost(h),
                check_plugins=check_plugins,
                service=ConfiguredService(
                    check_plugin_name=entry.newer.check_plugin_name,
                    item=entry.newer.item,
                    description=autochecks_config.service_description(h, entry.newer),
                    parameters=compute_check_parameters(h, entry.older),
                    discovered_parameters=entry.older.parameters,
                    labels=autochecks_config.service_labels(h, entry.older),
                    discovered_labels=entry.older.service_labels,
                    is_enforced=False,
                ),
                new_discovered_parameters=entry.newer.parameters,
                new_service_labels=entry.newer.service_labels,
                check_source=check_source,
                providers=providers,
                found_on_nodes=found_on_nodes,
                timeperiods_active=timeperiods_active,
                debug=debug,
            )
            for check_source, services_with_nodes in entries.items()
            for entry, found_on_nodes in services_with_nodes
        ]
        + [
            _check_preview_table_row(
                host if h == host_name else RealHost(h),
                service=service,
                new_service_labels={},
                new_discovered_parameters={},
                check_plugins=check_plugins,
                check_source="manual",  # "enforced" would be nicer
                providers=providers,
                found_on_nodes=[h],
                timeperiods_active=timeperiods_active,
                debug=debug,
            )
            for service in enforced_services.values()
        ]
        for h, entries in grouped_services_by_host.items()
    }
    return CheckPreview(
        table={h: [*passive_rows] for h, passive_rows in passive_rows_by_host.items()},
        labels=host_labels,
        source_results=list(summarizer(host_sections)),
        kept_labels=kept_labels,
    )


def _check_preview_table_row(
    host: MonitoredHost,
    *,
    service: ConfiguredService,
    new_discovered_parameters: Mapping[str, object],
    new_service_labels: Mapping[str, str],
    check_plugins: Mapping[CheckPluginName, CheckerPlugin],
    check_source: Transition | Literal["manual"],
    providers: Mapping[HostKey, Provider],
    found_on_nodes: Sequence[HostName],
    timeperiods_active: Mapping[str, bool],
    debug: bool,
) -> CheckPreviewEntry:
    check_plugin = check_plugins.get(service.check_plugin_name)
    ruleset_name = (
        str(check_plugin.ruleset_name) if check_plugin and check_plugin.ruleset_name else None
    )
    discovery_ruleset_name = (
        str(check_plugin.discovery_ruleset_name)
        if check_plugin and check_plugin.discovery_ruleset_name
        else None
    )

    result = (
        check_plugin.function(host, service, providers=providers, is_preview=True).result
        if check_plugin is not None
        else SubmittableServiceCheckResult.check_not_implemented()
    )

    def make_output() -> str:
        return (
            result.output
            or f"WAITING - {check_source.split('_')[-1].title()} check, cannot be done offline"
        )

    return CheckPreviewEntry(
        check_source=check_source,
        check_plugin_name=str(service.check_plugin_name),
        ruleset_name=ruleset_name,
        discovery_ruleset_name=discovery_ruleset_name,
        item=service.item,
        old_discovered_parameters=service.discovered_parameters,
        new_discovered_parameters=new_discovered_parameters,
        effective_parameters=service.parameters.preview(timeperiods_active.get, debug=debug),
        description=service.description,
        state=result.state,
        output=make_output(),
        metrics=[],
        old_labels=service.discovered_labels,
        new_labels=new_service_labels,
        found_on_nodes=list(found_on_nodes),
    )
