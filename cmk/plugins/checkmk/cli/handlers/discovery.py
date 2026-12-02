#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import contextlib
import itertools
import sys
from collections.abc import Collection, Container, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import override, Protocol

import cmk.utils.password_store
import cmk.utils.paths
from cmk.base import config
from cmk.base.app import make_app
from cmk.base.checkers import (
    CMKFetcher,
    CMKParser,
    CMKSummarizer,
    DiscoveryPluginMapper,
    HostLabelPluginMapper,
    SectionPluginMapper,
)
from cmk.base.configlib.checkengine import DiscoveryConfig
from cmk.base.configlib.logwatch import set_global_logwatch_config
from cmk.base.configlib.servicename import make_final_service_name_config
from cmk.base.core.active_config_layout import (
    RELATIVE_PATH_SECRETS,
    RELATIVE_PATH_TRUSTED_CAS,
)
from cmk.base.errorhandling import (
    CheckResultErrorHandler,
    create_section_crash_dump,
    RecordingFetcher,
    serialize_fetched,
)
from cmk.ccc.config_path import VersionedConfigPath
from cmk.ccc.cpu_tracking import CPUTracker
from cmk.ccc.exceptions import MKGeneralException, OnError
from cmk.ccc.hostaddress import (
    Cluster,
    HostAddress,
    HostName,
    Hosts,
    MonitoredHost,
    RealHost,
    resolve_host,
)
from cmk.checkengine.checking import make_timing_results
from cmk.checkengine.discovery import (
    AutochecksStore,
    commandline_discovery,
    execute_check_discovery,
)
from cmk.checkengine.fetcher_abc import FetcherFunction, FetchResult
from cmk.checkengine.fetcher_abc import Mode as FetchMode
from cmk.checkengine.fetcher_utils.secrets import AdHocSecrets, StoredSecrets
from cmk.checkengine.fetchers.snmp import NoSelectedSNMPSections
from cmk.checkengine.filecache import FileCacheOptions, MaxAge
from cmk.checkengine.parser import NO_SELECTION
from cmk.checkengine.plugins import CheckPluginName, SectionName
from cmk.checkengine.specs.checkresults import ActiveCheckResult, ServiceState
from cmk.cli.internal import Context as CLIContext
from cmk.cli.internal import ExitCode as CLIExitCode
from cmk.cli.internal import Handler as CLIHandler
from cmk.plugins.checkmk.cli.discovery import (
    CheckDiscoveryRequest,
    cli_command_check_discovery,
    cli_command_discover,
    DiscoverRequest,
)
from cmk.ruleset_matcher.matcher import BundledHostRulesetMatcher
from cmk.ruleset_matcher.tags import expand_host_specs, HostSelectionError
from cmk.server_side_calls_backend import load_secrets_file
from cmk.utils import ip_lookup
from cmk.utils.log import console

from ._exit_code import state_exit_code
from ._file_cache import make_file_cache_options
from ._snmp_fetcher import snmp_fetcher_config, snmp_section_selection
from .agent_based import extract_plugin_selection, load_checks, PluginSelectionError
from .host_selection import monitored_hosts


def _write_active_check_result(check_result: ActiveCheckResult) -> ServiceState:
    with suppress(IOError):
        sys.stdout.write(check_result.as_text() + "\n")
        sys.stdout.flush()
    return check_result.state


class _CheckDiscovery(Protocol):
    def __call__(
        self, host: HostAddress, /, request: CheckDiscoveryRequest, *, omd_root: Path, debug: bool
    ) -> ActiveCheckResult: ...


def _check_discovery(
    hostname: HostAddress, request: CheckDiscoveryRequest, *, omd_root: Path, debug: bool
) -> ActiveCheckResult:
    app = make_app(omd_root)
    file_cache_options = make_file_cache_options(request.fetch.file_cache)

    # We do not resolve the `latest` link here, as any given serial might be removed by the core.
    latest_config_path = VersionedConfigPath.make_latest_path(omd_root)

    plugins = load_checks(debug=debug)
    loading_result = config.load(validate_hosts=True, omd_root=omd_root, debug=debug)
    loaded_config = loading_result.loaded_config
    config_cache = loading_result.config_cache
    ruleset_matcher = config_cache.ruleset_matcher
    label_manager = config_cache.label_manager
    hosts_config = loading_result.hosts_config
    if hostname not in hosts_config.all_configured_hosts:
        # There is no configuration to discover from, hence no data source to contact.
        # Such a host must not be reported as "all up to date".
        return ActiveCheckResult(state=3, summary=f"Unknown host: {hostname}")

    host_tags = loading_result.host_tags
    set_global_logwatch_config(
        loaded_config,
        ruleset_matcher,
        label_manager,
        omd_root=omd_root,
        var_dir=cmk.utils.paths.var_dir,
        debug=debug,
    )

    with ruleset_matcher.ruleset_optimizer.processed_hosts({hostname}):
        service_name_config = config_cache.make_passive_service_name_config(
            make_final_service_name_config(loaded_config, ruleset_matcher)
        )
        autochecks_config = config.AutochecksConfigurer(
            config_cache, plugins.check_plugins, service_name_config
        )
        enforced_services_table = config.EnforcedServicesTable(
            BundledHostRulesetMatcher(
                loaded_config.static_checks,
                ruleset_matcher,
                label_manager.labels_of_host,
            ),
            service_name_config,
            plugins.check_plugins,
            label_manager.labels_of_service,
        )

        discovery_config = DiscoveryConfig(
            ruleset_matcher,
            label_manager.labels_of_host,
            loaded_config.discovery_parameters,
        )
        ip_lookup_config = config_cache.ip_lookup_config(fake_dns=request.fetch.fake_dns)
        ip_address_of = ip_lookup.ConfiguredIPLookup(
            ip_lookup.make_lookup_ip_address(ip_lookup_config),
            allow_empty=hosts_config.clusters,
            error_handler=config.handle_ip_lookup_failure,
        )
        check_interval = config_cache.check_mk_check_interval(hostname)
        discovery_file_cache_max_age = (
            1.5 * check_interval if file_cache_options.use_outdated else 0
        )
        fetcher = CMKFetcher(
            config_cache,
            host_tags,
            get_relay_id=lambda hn: config.get_relay_id(label_manager.labels_of_host(hn)),
            make_trigger=lambda relay_id: app.make_fetcher_trigger(
                relay_id, latest_config_path / RELATIVE_PATH_TRUSTED_CAS
            ),
            source_config=config_cache.make_source_config(
                config_cache.make_service_configurer(plugins.check_plugins, service_name_config),
                ip_address_of,
                service_name_config,
                enforced_services_table,
                snmp_fetcher_config(
                    loading_result,
                    NoSelectedSNMPSections(),
                    omd_root=omd_root,
                    on_error=OnError.RAISE,
                    backend_override=request.fetch.snmp_backend,
                    force_stored_walks=request.fetch.usewalk,
                    debug=debug,
                ),
            ),
            plugins=plugins,
            default_address_family=ip_lookup_config.default_address_family,
            file_cache_options=file_cache_options,
            # Query SNMP devices live, as the discovery check of the Checkmk Micro Core does.
            # Otherwise "--cache" would let an existing SNMP cache file be used at any age, and
            # new SNMP services would never show up. Only "--no-tcp" forbids the query.
            # For a cluster, CMKFetcher ignores this and reads the SNMP caches that the nodes'
            # own discovery checks keep fresh.
            force_snmp_cache_refresh=not file_cache_options.use_only_cache,
            get_ip_stack_config=ip_lookup_config.ip_stack_config,
            ip_address_of=ip_address_of,
            ip_address_of_mgmt=ip_lookup.make_lookup_mgmt_board_ip_address(ip_lookup_config),
            mode=FetchMode.DISCOVERY,
            simulation_mode=loaded_config.simulation_mode,
            max_cachefile_age=MaxAge(
                checking=loaded_config.check_max_cachefile_age,
                discovery=discovery_file_cache_max_age,
                inventory=1.5 * check_interval,
            ),
            secrets_config_relay=AdHocSecrets(
                path=cmk.utils.password_store.active_secrets_path_relay(),
                secrets=(
                    secrets := load_secrets_file(
                        cmk.utils.password_store.active_secrets_path_site(RELATIVE_PATH_SECRETS)
                    )
                ),
            ),
            secrets_config_site=StoredSecrets(
                path=cmk.utils.password_store.active_secrets_path_site(RELATIVE_PATH_SECRETS),
                secrets=secrets,
            ),
            debug=debug,
        )
        parser = CMKParser(
            config.make_parser_config(
                loading_result.loaded_config,
                ruleset_matcher,
                config_cache.label_manager,
                ip_address_of=config_cache.primary_ip_address_of,
            ),
            selected_sections=NO_SELECTION,
            keep_outdated=file_cache_options.keep_outdated,
            debug=debug,
        )
        summarizer = CMKSummarizer(
            hostname,
            config_cache.summary_config,
            override_non_ok_state=None,
        )
        host = resolve_host(hosts_config.clusters, hostname)
        recording_fetcher = RecordingFetcher(fetcher)
        error_handler = CheckResultErrorHandler(
            exit_spec=config_cache.exit_code_spec(hostname),
            host=host,
            service_name="Check_MK Discovery",
            plugin_name="discover",
            snmp_backend=config_cache.get_snmp_backend(hostname),
            keepalive=False,
            get_agent_output=lambda: recording_fetcher.serialized(hostname),
            debug=debug,
        )

        check_results: Sequence[ActiveCheckResult] = []
        with error_handler:
            fetched = recording_fetcher(host, ip_address=None)
            with CPUTracker(console.debug) as tracker:
                check_results = execute_check_discovery(
                    host,
                    omd_root=omd_root,
                    autodiscovery_dir=cmk.utils.paths.autodiscovery_dir,
                    params=config_cache.discovery_check_parameters(hostname),
                    fetched=fetched,
                    parser=parser,
                    summarizer=summarizer,
                    section_plugins=SectionPluginMapper(
                        {**plugins.agent_sections, **plugins.snmp_sections}
                    ),
                    section_error_handling=lambda section_name, raw_data: create_section_crash_dump(
                        operation="parsing",
                        section_name=section_name,
                        section_content=raw_data,
                        host_name=hostname,
                        get_agent_output=lambda: serialize_fetched(
                            (f.source, f.raw_data) for f in fetched
                        ),
                    ),
                    host_label_plugins=HostLabelPluginMapper(
                        discovery_config=discovery_config,
                        sections={**plugins.agent_sections, **plugins.snmp_sections},
                    ),
                    plugins=DiscoveryPluginMapper(
                        discovery_config=discovery_config,
                        check_plugins=plugins.check_plugins,
                    ),
                    autochecks_config=autochecks_config,
                    enforced_services=enforced_services_table(hostname),
                    read_autochecks=lambda hn: AutochecksStore(
                        hn, cmk.utils.paths.autochecks_dir
                    ).read(debug=debug),
                    read_discovered_host_labels=label_manager.discovered_labels_of_host,
                    debug=debug,
                )
            check_results = [
                *check_results,
                make_timing_results(
                    tracker.duration,
                    tuple((f.source, f.duration) for f in fetched),
                    perfdata_with_times=loaded_config.check_mk_perfdata_with_times,
                ),
            ]

        if error_handler.result is not None:
            check_results = (error_handler.result,)

        return ActiveCheckResult.from_subresults(*check_results)


@dataclass(frozen=True, kw_only=True)
class _CheckDiscoveryCommand:
    check_discovery: _CheckDiscovery

    def run(self, context: CLIContext, request: CheckDiscoveryRequest) -> CLIExitCode:
        assert request.host is not None
        try:
            check_result = self.check_discovery(
                request.host, request, omd_root=context.omd_root, debug=context.global_options.debug
            )
        except MKGeneralException as e:
            context.logger.error("%(error)s", {"error": e})  # noqa: TRY400
            if context.global_options.debug:
                raise
            return CLIExitCode.UNKNOWN
        return state_exit_code(_write_active_check_result(check_result))


def hosts_to_discover(
    arg_host_names: Collection[HostName],
    *,
    hosts_config: Hosts,
    monitored: Container[HostName],
    only_host_labels: bool,
) -> Sequence[MonitoredHost]:
    """The hosts and clusters to discover, in the order of their discovery

    Without host names, these are all monitored hosts and clusters. A named cluster stands for
    its nodes and for itself. Clusters come after all hosts, so that the discovery of a cluster
    sees the services that the discoveries of its nodes wrote into their autochecks files. A
    cluster has no host labels of its own, so with `only_host_labels` only its nodes count.
    """
    svc = "" if only_host_labels else "services and "
    if arg_host_names:
        hosts = {
            node_name
            for host_name in arg_host_names
            for node_name in resolve_host(hosts_config.clusters, host_name).data_hosts
        }
        clusters = {host_name for host_name in arg_host_names if host_name in hosts_config.clusters}
        console.verbose(f"Discovering {svc}host labels on: {', '.join(sorted(hosts))}")
    else:
        hosts = {hn for hn in hosts_config.hosts if hn in monitored}
        clusters = {hn for hn in hosts_config.clusters if hn in monitored}
        console.verbose(f"Discovering {svc}host labels on all hosts")

    if only_host_labels:
        return [resolve_host(hosts_config.clusters, hn) for hn in sorted(hosts)]
    if clusters:
        console.verbose(f"Discovering services on the clusters: {', '.join(sorted(clusters))}")
    return [resolve_host(hosts_config.clusters, hn) for hn in (*sorted(hosts), *sorted(clusters))]


class NodeDataReusingFetcher(FetcherFunction):
    """Fetch the data of each node of the given clusters only once

    The data of a cluster is the data of its nodes. A node that was fetched before, on its own or
    for one of its clusters, is not contacted again: its data is reused, and kept as long as the
    fetcher exists. Other hosts are fetched every time, and their data is not kept.
    """

    def __init__(self, fetcher: FetcherFunction, clusters: Iterable[Cluster]) -> None:
        self._fetcher = fetcher
        self._nodes = frozenset(node for cluster in clusters for node in cluster.nodes)
        self._fetched: dict[HostName, Sequence[FetchResult]] = {}

    @override
    def __call__(
        self, host: MonitoredHost, *, ip_address: HostAddress | None
    ) -> Sequence[FetchResult]:
        match host:
            case RealHost():
                if host.name not in self._nodes:
                    return self._fetcher(host, ip_address=ip_address)
                if host.name not in self._fetched:
                    self._fetched[host.name] = self._fetcher(host, ip_address=ip_address)
                return self._fetched[host.name]
            case Cluster():
                return [
                    fetched
                    for node in host.nodes
                    for fetched in self(RealHost(node), ip_address=None)
                ]


class _Discover(Protocol):
    def __call__(self, request: DiscoverRequest, *, omd_root: Path, debug: bool) -> bool: ...


def _discover(request: DiscoverRequest, *, omd_root: Path, debug: bool) -> bool:
    app = make_app(omd_root)
    plugins = load_checks(debug=debug)
    loading_result = config.load(validate_hosts=True, omd_root=omd_root, debug=debug)
    loaded_config = loading_result.loaded_config
    hosts_config = loading_result.hosts_config
    host_tags = loading_result.host_tags
    ruleset_matcher = loading_result.config_cache.ruleset_matcher
    label_manager = loading_result.config_cache.label_manager
    config_cache = loading_result.config_cache
    set_global_logwatch_config(
        loaded_config,
        ruleset_matcher,
        label_manager,
        omd_root=omd_root,
        var_dir=cmk.utils.paths.var_dir,
        debug=debug,
    )

    discovery_config = DiscoveryConfig(
        ruleset_matcher,
        label_manager.labels_of_host,
        loaded_config.discovery_parameters,
    )
    service_name_config = config_cache.make_passive_service_name_config(
        make_final_service_name_config(loaded_config, ruleset_matcher)
    )
    enforced_services_table = config.EnforcedServicesTable(
        BundledHostRulesetMatcher(
            loaded_config.static_checks,
            ruleset_matcher,
            label_manager.labels_of_host,
        ),
        service_name_config,
        plugins.check_plugins,
        label_manager.labels_of_service,
    )
    ip_lookup_config = config_cache.ip_lookup_config(fake_dns=request.fetch.fake_dns)
    ip_address_of = ip_lookup.ConfiguredIPLookup(
        ip_lookup.make_lookup_ip_address(ip_lookup_config),
        allow_empty=hosts_config.clusters,
        error_handler=config.handle_ip_lookup_failure,
    )

    monitored = monitored_hosts(hosts_config, config_cache)
    hostnames: Sequence[HostName]
    if request.hosts:
        hostnames = expand_host_specs(
            request.hosts,
            choose_from=monitored,
            host_tags=host_tags,
        )
        # In case of discovery with host restriction, do not use the cache
        # file by default as -I and -II are used for debugging.
        file_cache_options = FileCacheOptions(disabled=True, use_outdated=False)
    else:
        # No hosts specified: hosts_to_discover defaults to all hosts.
        hostnames = ()
        # In case of discovery without host restriction, use the cache file
        # by default. Otherwise Checkmk would have to connect to ALL hosts.
        file_cache_options = FileCacheOptions(disabled=False, use_outdated=True)

    with (
        ruleset_matcher.ruleset_optimizer.processed_hosts(hostnames)
        if hostnames
        else contextlib.nullcontext()
    ):
        file_cache_options = make_file_cache_options(
            request.fetch.file_cache, defaults=file_cache_options
        )

        on_error = OnError.RAISE if debug else OnError.WARN
        selected_sections, run_plugin_names = extract_plugin_selection(
            detect_plugins=request.plugin_selection.detect_plugins,
            detect_sections=request.plugin_selection.detect_sections,
            selected_plugins=request.plugin_selection.plugins,
            plugins=plugins.check_plugins,
            sections=itertools.chain(
                plugins.agent_sections.values(), plugins.snmp_sections.values()
            ),
            type_=CheckPluginName,
        )
        parser = CMKParser(
            config.make_parser_config(
                loaded_config,
                ruleset_matcher,
                label_manager,
                ip_address_of=config_cache.primary_ip_address_of,
            ),
            selected_sections=selected_sections,
            keep_outdated=file_cache_options.keep_outdated,
            debug=debug,
        )
        fetcher = CMKFetcher(
            config_cache,
            host_tags,
            get_relay_id=lambda hn: config.get_relay_id(label_manager.labels_of_host(hn)),
            make_trigger=lambda relay_id: app.make_fetcher_trigger(
                relay_id, cmk.utils.paths.trusted_ca_file
            ),
            source_config=config_cache.make_source_config(
                config_cache.make_service_configurer(plugins.check_plugins, service_name_config),
                ip_address_of,
                service_name_config,
                enforced_services_table,
                snmp_fetcher_config(
                    loading_result,
                    snmp_section_selection(selected_sections, plugins.snmp_sections),
                    omd_root=omd_root,
                    on_error=on_error,
                    backend_override=request.fetch.snmp_backend,
                    force_stored_walks=request.fetch.usewalk,
                    debug=debug,
                ),
            ),
            plugins=plugins,
            default_address_family=ip_lookup_config.default_address_family,
            file_cache_options=file_cache_options,
            force_snmp_cache_refresh=False,
            get_ip_stack_config=ip_lookup_config.ip_stack_config,
            ip_address_of=ip_address_of,
            ip_address_of_mgmt=ip_lookup.make_lookup_mgmt_board_ip_address(ip_lookup_config),
            mode=(
                FetchMode.DISCOVERY
                if selected_sections is NO_SELECTION
                else FetchMode.FORCE_SECTIONS
            ),
            simulation_mode=loaded_config.simulation_mode,
            secrets_config_relay=AdHocSecrets(
                path=cmk.utils.password_store.generate_ad_hoc_secrets_path(
                    cmk.utils.paths.relative_tmp_dir
                ),
                secrets=(
                    secrets := load_secrets_file(
                        cmk.utils.password_store.pending_secrets_path_site()
                    )
                ),
            ),
            secrets_config_site=StoredSecrets(
                path=cmk.utils.password_store.pending_secrets_path_site(),
                secrets=secrets,
            ),
            debug=debug,
        )
        hosts = hosts_to_discover(
            hostnames,
            hosts_config=hosts_config,
            monitored=monitored,
            only_host_labels=request.only_host_labels,
        )
        # A cluster is discovered after its nodes. Without cache files, it works with the data just
        # fetched for them, so that no node is contacted twice. With cache files, it reads the
        # files that the discoveries of its nodes used.
        recording_fetcher = RecordingFetcher(
            NodeDataReusingFetcher(fetcher, [host for host in hosts if isinstance(host, Cluster)])
            if file_cache_options.disabled
            else fetcher
        )
        any_failed = False
        known_hosts = frozenset(hosts_config.all_configured_hosts)
        for host in hosts:
            if host.name not in known_hosts:
                sys.stderr.write(f"unknown host: {host.name}\n")
                any_failed = True
                continue

            def section_error_handling(
                section_name: SectionName,
                raw_data: Sequence[object],
                host_name: HostName = host.name,
            ) -> str:
                return create_section_crash_dump(
                    operation="parsing",
                    section_name=section_name,
                    section_content=raw_data,
                    host_name=host_name,
                    get_agent_output=lambda: recording_fetcher.serialized(host_name),
                )

            succeeded = commandline_discovery(
                host,
                clear_ruleset_matcher_caches=ruleset_matcher.clear_caches,
                parser=parser,
                fetcher=recording_fetcher,
                section_plugins=SectionPluginMapper(
                    {**plugins.agent_sections, **plugins.snmp_sections}
                ),
                section_error_handling=section_error_handling,
                host_label_plugins=HostLabelPluginMapper(
                    discovery_config=discovery_config,
                    sections={**plugins.agent_sections, **plugins.snmp_sections},
                ),
                plugins=DiscoveryPluginMapper(
                    discovery_config=discovery_config,
                    check_plugins=plugins.check_plugins,
                ),
                run_plugin_names=run_plugin_names,
                autochecks_config=config.AutochecksConfigurer(
                    config_cache, plugins.check_plugins, service_name_config
                ),
                enforced_services=enforced_services_table(host.name),
                arg_only_new=request.discover == 1,
                only_host_labels=request.only_host_labels,
                on_error=on_error,
                omd_root=omd_root,
                autochecks_dir=cmk.utils.paths.autochecks_dir,
                discovered_host_labels_dir=cmk.utils.paths.discovered_host_labels_dir,
                inventorized_host_labels_dir=cmk.utils.paths.inventorized_host_labels_dir,
                debug=debug,
            )
            any_failed |= not succeeded

        return not any_failed


@dataclass(frozen=True, kw_only=True)
class _DiscoverCommand:
    discover: _Discover

    def run(self, context: CLIContext, request: DiscoverRequest) -> CLIExitCode:
        try:
            succeeded = self.discover(
                request, omd_root=context.omd_root, debug=context.global_options.debug
            )
        except (HostSelectionError, MKGeneralException, PluginSelectionError) as e:
            context.logger.error("%(error)s", {"error": e})  # noqa: TRY400
            if context.global_options.debug:
                raise
            return CLIExitCode.UNKNOWN
        return CLIExitCode.SUCCESS if succeeded else CLIExitCode.FAILURE


cli_handler_check_discovery = CLIHandler(
    command=cli_command_check_discovery,
    run=_CheckDiscoveryCommand(check_discovery=_check_discovery).run,
)

cli_handler_discover = CLIHandler(
    command=cli_command_discover, run=_DiscoverCommand(discover=_discover).run
)
