#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import itertools
from collections import Counter
from collections.abc import Callable, Container, Mapping, Sequence
from pathlib import Path

import cmk.ccc.cleanup
from cmk.ccc import tty
from cmk.ccc.exceptions import MKGeneralException, OnError
from cmk.ccc.hostaddress import Cluster, HostName, MonitoredHost, RealHost
from cmk.checkengine.discovery._autochecks import AutochecksConfig, AutochecksStore
from cmk.checkengine.discovery._autodiscovery import (
    DiscoveryReport,
    get_host_services_by_host_name,
    get_post_discovery_autocheck_services,
    ServicesByTransition,
    set_autochecks_following_cluster,
)
from cmk.checkengine.discovery._discover.host_labels import discover_host_labels, HostLabelPlugin
from cmk.checkengine.discovery._discover.services import (
    discover_services,
    find_plugins,
)
from cmk.checkengine.discovery._utils.filters import ServiceFilters
from cmk.checkengine.discovery.types import DiscoverySettings, QualifiedDiscovery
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
from cmk.inventory.host_labels import InventorizedHostLabelsStore
from cmk.ruleset_matcher.labels import DiscoveredHostLabelsStore, HostLabel
from cmk.utils.log import console, section

__all__ = ["commandline_discovery"]


def commandline_discovery(
    host: MonitoredHost,
    *,
    parser: ParserFunction,
    fetcher: FetcherFunction,
    clear_ruleset_matcher_caches: Callable[[], object],
    section_plugins: Mapping[SectionName, SectionPlugin],
    section_error_handling: Callable[[SectionName, Sequence[object]], str],
    host_label_plugins: Mapping[SectionName, HostLabelPlugin],
    plugins: Mapping[CheckPluginName, DiscoveryPlugin],
    run_plugin_names: Container[CheckPluginName],
    autochecks_config: AutochecksConfig,
    enforced_services: Container[ServiceID],
    arg_only_new: bool,
    only_host_labels: bool = False,
    on_error: OnError,
    omd_root: Path,
    autochecks_dir: Path,
    discovered_host_labels_dir: Path,
    inventorized_host_labels_dir: Path,
    debug: bool,
) -> bool:
    """Implementing cmk -I and cmk -II for a single host or cluster

    Returns whether the discovery succeeded.  A discovery that aborted counts
    as failure, and so does one where a data source could not be contacted.
    A failed source says nothing about its services, so they must not be taken
    for vanished: for such a host '-II' falls back to '-I', adding what the
    other sources found and removing or changing nothing.  Neither aborts the
    discovery of the remaining hosts, but the caller needs to know to set a
    meaningful exit code.

    For a cluster, the discovery decides about the cluster's services over the data of all its
    nodes, and writes them into the autochecks files of the nodes. A cluster has no host labels of
    its own, so there is nothing to discover with `only_host_labels`.
    """
    if isinstance(host, Cluster) and only_host_labels:
        return True

    section.section_begin(host.name)
    failed_sources: list[str] = []
    try:
        fetched = fetcher(host, ip_address=None)
        host_sections = parser(fetched)
        for source, host_section in host_sections:
            if host_section.is_error():
                node = "" if source.hostname == host.name else f"{source.hostname} "
                failed_sources.append(f"{node}[{source.ident}] {host_section.error}")
                section.section_error(failed_sources[-1])
        host_sections_by_host = group_by_host(
            ((HostKey(s.hostname, s.source_type), r.ok) for s, r in host_sections if r.is_ok())
        )
        store_piggybacked_sections(host_sections_by_host, omd_root)
        only_new = arg_only_new or bool(failed_sources)
        if only_new and not arg_only_new:
            adding = "new services" if isinstance(host, Cluster) else "new services and host labels"
            console.warning(
                tty.format_warning(f"{host.name}: Some data sources failed, only adding {adding}")
            )
        providers = make_providers(
            host_sections_by_host,
            section_plugins,
            error_handling=section_error_handling,
            debug=debug,
        )
        match host:
            case RealHost():
                _commandline_discovery_on_host(
                    host=host,
                    host_label_plugins=host_label_plugins,
                    clear_ruleset_matcher_caches=clear_ruleset_matcher_caches,
                    providers=providers,
                    plugins=plugins,
                    run_plugin_names=run_plugin_names,
                    autochecks_config=autochecks_config,
                    enforced_services=enforced_services,
                    only_new=only_new,
                    load_labels=only_new,
                    keep_vanished_host_labels=bool(failed_sources),
                    only_host_labels=only_host_labels,
                    on_error=on_error,
                    autochecks_dir=autochecks_dir,
                    discovered_host_labels_dir=discovered_host_labels_dir,
                    inventorized_host_labels_dir=inventorized_host_labels_dir,
                    debug=debug,
                )
            case Cluster():
                _commandline_discovery_on_cluster(
                    cluster=host,
                    providers=providers,
                    plugins=plugins,
                    run_plugin_names=run_plugin_names,
                    autochecks_config=autochecks_config,
                    enforced_services=enforced_services,
                    only_new=only_new,
                    on_error=on_error,
                    autochecks_dir=autochecks_dir,
                    debug=debug,
                )

    except Exception as e:
        if debug:
            raise
        section.section_error("%s" % e)
        return False
    finally:
        cmk.ccc.cleanup.cleanup_globals()

    return not failed_sources


def _commandline_discovery_on_host(
    *,
    host: RealHost,
    host_label_plugins: Mapping[SectionName, HostLabelPlugin],
    clear_ruleset_matcher_caches: Callable[[], object],
    providers: Mapping[HostKey, Provider],
    plugins: Mapping[CheckPluginName, DiscoveryPlugin],
    run_plugin_names: Container[CheckPluginName],
    autochecks_config: AutochecksConfig,
    enforced_services: Container[ServiceID],
    only_new: bool,
    load_labels: bool,
    keep_vanished_host_labels: bool,
    only_host_labels: bool,
    on_error: OnError,
    autochecks_dir: Path,
    discovered_host_labels_dir: Path,
    inventorized_host_labels_dir: Path,
    debug: bool,
) -> None:
    section.section_step("Analyse discovered host labels")

    host_labels = QualifiedDiscovery[HostLabel](
        preexisting=(
            DiscoveredHostLabelsStore(host.name, discovered_host_labels_dir).load(debug=debug)
            if load_labels
            else ()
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

    DiscoveredHostLabelsStore(host.name, discovered_host_labels_dir).save(
        # A label may have vanished only because its data source failed.
        [*host_labels.present, *host_labels.vanished]
        if keep_vanished_host_labels
        else host_labels.present
    )
    if host_labels.new or host_labels.vanished:  # add 'changed' once it exists.
        # Rulesets for service discovery can match based on the hosts labels.
        # The ruleset matcher does not properly handle the case where the host labels
        # are changed. So we need to clear the caches of the ruleset matcher.
        # This is not something we should have to deal with here, but currently
        # the ruleset matcher can't be easily changed.
        clear_ruleset_matcher_caches()

    count = len(host_labels.new) if host_labels.new else ("no new" if only_new else "no")
    section.section_success(f"Found {count} host labels")

    if only_host_labels:
        return

    section.section_step("Analyse discovered services")

    autocheck_store = AutochecksStore(host.name, autochecks_dir)
    discovered_services = _discover_services(
        (host.name,),
        providers=providers,
        plugins=plugins,
        run_plugin_names=run_plugin_names,
        on_error=on_error,
        debug=debug,
    )

    # Route through the same transition-table layer the other discovery entrypoints use, so
    # disabled services, disabled checks and enforced-service shadowing are applied consistently
    # (werk 22108).
    services_by_transition = get_host_services_by_host_name(
        host,
        existing_services={host.name: autocheck_store.read(debug=debug)},
        discovered_services=discovered_services,
        autochecks_config=autochecks_config,
        enforced_services=enforced_services,
        run_plugin_names=run_plugin_names,
    )[host.name]

    discovery_report = DiscoveryReport()
    post_discovery_services = get_post_discovery_autocheck_services(
        host.name,
        services_by_transition,
        ServiceFilters.accept_all(),
        discovery_report,
        autochecks_config.service_description,
        _discovery_settings(only_new),
        keep_clustered_vanished_services=True,
    )
    autocheck_store.write([s.service.newer for s in post_discovery_services.values()])

    _report_services(
        services_by_transition, discovery_report, len(post_discovery_services), only_new
    )
    _warn_about_parsing_errors(providers)


def _commandline_discovery_on_cluster(
    *,
    cluster: Cluster,
    providers: Mapping[HostKey, Provider],
    plugins: Mapping[CheckPluginName, DiscoveryPlugin],
    run_plugin_names: Container[CheckPluginName],
    autochecks_config: AutochecksConfig,
    enforced_services: Container[ServiceID],
    only_new: bool,
    on_error: OnError,
    autochecks_dir: Path,
    debug: bool,
) -> None:
    section.section_step("Analyse discovered services")

    services_by_host_name = get_host_services_by_host_name(
        cluster,
        existing_services={
            node: AutochecksStore(node, autochecks_dir).read(debug=debug) for node in cluster.nodes
        },
        discovered_services=_discover_services(
            cluster.nodes,
            providers=providers,
            plugins=plugins,
            run_plugin_names=run_plugin_names,
            on_error=on_error,
            debug=debug,
        ),
        autochecks_config=autochecks_config,
        enforced_services=enforced_services,
        run_plugin_names=run_plugin_names,
    )
    settings = _discovery_settings(only_new)
    discovery_report = DiscoveryReport()
    post_discovery_services = get_post_discovery_autocheck_services(
        cluster.name,
        services_by_host_name[cluster.name],
        ServiceFilters.accept_all(),
        discovery_report,
        autochecks_config.service_description,
        settings,
        keep_clustered_vanished_services=True,
    )
    set_autochecks_following_cluster(
        cluster,
        services_by_host_name=services_by_host_name,
        kept_on_cluster=post_discovery_services,
        effective_host=autochecks_config.effective_host,
        settings=settings,
        autochecks_dir=autochecks_dir,
        debug=debug,
    )

    _report_services(
        services_by_host_name[cluster.name],
        discovery_report,
        len(post_discovery_services),
        only_new,
    )
    _warn_about_parsing_errors(providers)


def _discover_services(
    host_names: Sequence[HostName],
    *,
    providers: Mapping[HostKey, Provider],
    plugins: Mapping[CheckPluginName, DiscoveryPlugin],
    run_plugin_names: Container[CheckPluginName],
    on_error: OnError,
    debug: bool,
) -> Mapping[HostName, Sequence[AutocheckEntry]]:
    candidates = find_plugins(
        providers,
        [
            (plugin_name, plugin.sections)
            for plugin_name, plugin in plugins.items()
            if plugin_name in run_plugin_names
        ],
    )

    section.section_step("Executing discovery plugins (%d)" % len(candidates))
    console.debug(f"  Trying discovery with: {', '.join(str(n) for n in candidates)}")
    # The host name must be set for the host_name() calls commonly used to determine the
    # host name for get_host_values{_merged,} calls in the legacy checks.
    try:
        return {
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


def _discovery_settings(only_new: bool) -> DiscoverySettings:
    # '-I' (only_new) only adds new services and keeps everything else, '-II' additionally drops
    # vanished services and adopts changed parameters/labels.
    return DiscoverySettings(
        update_host_labels=False,
        add_new_services=True,
        remove_vanished_services=not only_new,
        update_changed_service_labels=not only_new,
        update_changed_service_parameters=not only_new,
    )


def _report_services(
    services_by_transition: ServicesByTransition,
    discovery_report: DiscoveryReport,
    services_present: int,
    only_new: bool,
) -> None:
    new_per_plugin = Counter(
        entry.service.newer.check_plugin_name for entry in services_by_transition.get("new", [])
    )
    for name, count in sorted(new_per_plugin.items()):
        console.verbose(f"{tty.green}{tty.bold}{count:>3}{tty.normal} {name}")

    # '-I' reports how many services were newly added, while '-II' rediscovers from scratch and
    # reports the total number of services now present.
    found: int | str
    if only_new:
        found = discovery_report.services.new if discovery_report.services.new else "no new"
    else:
        found = services_present if services_present else "no"
    section.section_success(f"Found {found} services")


def _warn_about_parsing_errors(providers: Mapping[HostKey, Provider]) -> None:
    for result in itertools.chain.from_iterable(
        resolver.parsing_errors() for resolver in providers.values()
    ):
        for line in result.details:
            console.warning(tty.format_warning(f"{line}"))
