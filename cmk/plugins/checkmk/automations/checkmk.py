#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="comparison-overlap"

import abc
import ast
import glob
import io
import ipaddress
import itertools
import logging
import operator
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from contextlib import redirect_stderr, redirect_stdout, suppress
from dataclasses import asdict, dataclass
from itertools import chain, islice
from pathlib import Path
from typing import Literal, override, TYPE_CHECKING

import cmk.base.parent_scan
import cmk.ccc.cleanup
import cmk.ccc.site
import cmk.livestatus_client as livestatus
import cmk.utils.password_store
import cmk.utils.paths
import cmk.utils.timeperiod
from cmk import trace
from cmk.agent_based.v1.value_store import set_value_store_manager
from cmk.automations.engine import MKAutomationError
from cmk.automations.internal import Automation, AutomationID, NoState
from cmk.automations.results import (
    ActiveCheckResult,
    AnalyseHostResult,
    AnalyseServiceResult,
    AnalyzeHostRuleEffectivenessResult,
    AnalyzeHostRuleMatchingHostsResult,
    AnalyzeHostRulesetsIneffectiveRulesResult,
    AnalyzeHostRulesetsResult,
    AnalyzeServiceRuleMatchesResult,
    AutodiscoveryResult,
    DeleteHostsKnownRemoteResult,
    DeleteHostsResult,
    DiagCmkAgentInput,
    DiagCmkAgentResult,
    DiagHostResult,
    DiagSnmpInput,
    DiagSnmpResult,
    DiagSpecialAgentHostConfig,
    DiagSpecialAgentInput,
    DiagSpecialAgentResult,
    DiscoveredHostLabelsDict,
    GetAgentOutputResult,
    GetCheckInformationResult,
    GetConfigurationResult,
    GetSectionInformationResult,
    GetServiceNameResult,
    GetServicesLabelsResult,
    PingHostCmd,
    PingHostInput,
    PingHostResult,
    ReloadResult,
    RenameHostsResult,
    RestartResult,
    ScanParentsResult,
    ServiceDiscoveryPreviewResult,
    ServiceDiscoveryResult,
    ServiceInfo,
    SetAutochecksInput,
    SetAutochecksV2Result,
    SpecialAgentDiscoveryPreviewResult,
    SpecialAgentResult,
    UnknownCheckParameterRuleSetsResult,
    UpdateDNSCacheResult,
    UpdateHostLabelsResult,
    UpdatePasswordsMergedFileResult,
)
from cmk.base import config
from cmk.base.active_check_result import normalize_active_check_result
from cmk.base.automations.states import BaseConfigState, CommonState
from cmk.base.base_app import CheckmkBaseApp
from cmk.base.checkers import (
    CheckerConfig,
    CheckerPluginMapper,
    CMKFetcher,
    CMKParser,
    CMKSummarizer,
    DiscoveryPluginMapper,
    HostLabelPluginMapper,
    SectionPluginMapper,
    SpecialAgentFetcher,
)
from cmk.base.configlib.checkengine import CheckingConfig, DiscoveryConfig
from cmk.base.configlib.fetchers import make_parsed_snmp_fetch_intervals_config
from cmk.base.configlib.loaded_config import BaseConfig
from cmk.base.configlib.logwatch import set_global_logwatch_config
from cmk.base.configlib.servicename import (
    FinalServiceNameConfig,
    PassiveServiceNameConfig,
)
from cmk.base.core.active_config_layout import RELATIVE_PATH_SECRETS
from cmk.base.core.interface import (
    ActivationLockedError,
    build_and_activate_monitoring_config,
    config_builders,
    CoreActivationError,
)
from cmk.base.core.shared import autodetect_plugin, get_service_attributes
from cmk.base.errorhandling import create_section_crash_dump, RecordingFetcher
from cmk.base.parent_scan import ScanConfig
from cmk.ccc import version
from cmk.ccc.exceptions import (
    MKGeneralException,
    MKTimeout,
    OnError,
)
from cmk.ccc.hostaddress import HostAddress, HostName, HostNameValidationError, Hosts
from cmk.ccc.i18n import _
from cmk.ccc.timeout import Timeout
from cmk.ccc.version import edition_supports_nagvis
from cmk.checkengine import agent_protocol
from cmk.checkengine.auto_queue import AutoQueue
from cmk.checkengine.checkerplugin import ConfiguredService
from cmk.checkengine.checking import compute_check_parameters, ServiceConfigurer
from cmk.checkengine.discovery import (
    AutochecksStore,
    autodiscovery,
    CheckPreview,
    CheckPreviewEntry,
    DiscoveryReport,
    DiscoverySettings,
    get_check_preview,
    set_autochecks_for_effective_host,
)
from cmk.checkengine.discovery import (
    automation_discovery as _automation_discovery,
)
from cmk.checkengine.fetcher_abc import FetcherError, FetcherFunction, Mode
from cmk.checkengine.fetcher_utils.secrets import ActivatedSecrets, AdHocSecrets, StoredSecrets
from cmk.checkengine.fetcher_utils.trigger import PlainFetcherTrigger
from cmk.checkengine.fetchers.program import ProgramFetcher
from cmk.checkengine.fetchers.snmp import NoSelectedSNMPSections, SNMPFetcherConfig
from cmk.checkengine.fetchers.tcp import TCPFetcher, TLSConfig
from cmk.checkengine.filecache import FileCacheOptions, MaxAge, NoCache
from cmk.checkengine.helper_interface import AgentRawData, FetcherType, HelperMode, SourceType
from cmk.checkengine.parser import make_parser, NO_SELECTION, parse_raw_data, SectionStore
from cmk.checkengine.plugin_backend import (
    get_check_plugin,
    load_all_plugins,
)
from cmk.checkengine.plugins import (
    AgentBasedPlugins,
    AutocheckEntry,
    CheckPlugin,
    CheckPluginName,
    SectionName,
    ServiceID,
)
from cmk.checkengine.snmp_backend_builder import make_backend as make_snmp_backend
from cmk.checkengine.snmplib import (
    BackendOIDSpec,
    BackendSNMPTree,
    get_snmp_table,
    OID,
    oids_to_walk,
    SNMPBackend,
    SNMPContext,
    SNMPCredentials,
    SNMPHostConfig,
    SNMPVersion,
    walk_all_contexts_for_export,
)
from cmk.checkengine.source_builder import SourceBuilder
from cmk.checkengine.specs.checkresults import ServiceState
from cmk.checkengine.specs.parameters import TimespecificParameters
from cmk.checkengine.submitters import ServiceDetails
from cmk.checkengine.summarize import summarize
from cmk.checkengine.value_store import AllValueStoresStore, ValueStoreManager
from cmk.config import ConfigFileLoadError, load_raw_default_config
from cmk.core_client import CoreAction, CoreClient
from cmk.discover_plugins import (
    addons_plugins_local_path,
    discover_families,
    PluginGroup,
    plugins_local_path,
)
from cmk.inventory import tree_files as inventory_tree_files
from cmk.inventory.paths import InventoryPaths
from cmk.licensing.handler import LicensingHandlerFactory
from cmk.monitoring_config.internal import MonitoringConfigBuilder
from cmk.piggyback.backend import (
    get_messages_for as get_piggyback_messages_for,
)
from cmk.piggyback.backend import (
    move_for_host_rename as move_piggyback_for_host_rename,
)
from cmk.plugins.checkmk.automations._environment import (
    AutomationEnvironment,
    ConfigSource,
    IPLookupFailureMode,
)
from cmk.relay_protocols.tasks import (
    AdHocActiveCheckTask,
    AdHocPasswordStore,
    AdHocSiteStores,
    ResultType,
)
from cmk.ruleset_matcher.labels import DiscoveredHostLabelsStore, HostLabel, LabelManager, Labels
from cmk.ruleset_matcher.matcher import (
    BundledHostRulesetMatcher,
    RulesetMatcher,
    RulesetName,
    RuleSpec,
    SingleHostMatcher,
)
from cmk.ruleset_matcher.tags import HostTags
from cmk.server_side_calls_backend import (
    config_processing,
    ExecutableFinder,
    load_secrets_file,
    load_special_agents,
    NotSupportedError,
    relay_compatible_plugin_families,
    SecretsConfig,
    SITE_SIDE_ONLY_ACTIVE_CHECKS,
    SpecialAgent,
    SpecialAgentCommandLine,
)
from cmk.utils import config_warnings, ip_lookup, man_pages
from cmk.utils.encoding import ensure_str_with_fallback
from cmk.utils.ip_lookup import make_lookup_mgmt_board_ip_address
from cmk.utils.macros import replace_macros_in_str
from cmk.utils.password_store import make_staged_passwords_lookup
from cmk.utils.paths import (
    autochecks_dir,
    autodiscovery_dir,
    base_discovered_host_labels_dir,
    builtin_host_labels_file,
    counters_dir,
    data_source_cache_dir,
    discovered_host_labels_dir,
    inventorized_host_labels_dir,
    local_agent_based_plugins_dir,
    logwatch_dir,
    omd_root,
    precompiled_hostchecks_dir,
    snmpwalks_dir,
    tcp_cache_dir,
    tmp_dir,
    var_dir,
)
from cmk.utils.security_event import InputValidationFailureEvent, log_security_event
from cmk.utils.servicename import Item, ServiceName

if TYPE_CHECKING:
    # Lives in an enterprise package this module can only import lazily at runtime.
    from cmk.relay_fetcher_trigger.relay_client import (  # type: ignore[import-not-found, unused-ignore]
        TaskResult,
    )

HistoryFile = str
HistoryFilePair = tuple[HistoryFile, HistoryFile]

logger = logging.getLogger(__name__)
tracer = trace.get_tracer()


def _schedule_discovery_check(
    host_name: HostName,
    monitoring_core: Literal["nagios", "cmc"],
    use_new_descriptions_for: Mapping[str, bool],
    debug: bool,
) -> None:
    now = int(time.time())
    service = (
        "Check_MK Discovery"
        if use_new_descriptions_for.get("cmk_inventory", False)
        else "Check_MK inventory"
    )
    # Ignore missing check and avoid warning in cmc.log
    cmc_try = ";TRY" if monitoring_core == "cmc" else ""
    command = f"SCHEDULE_FORCED_SVC_CHECK;{host_name};{service};{now}{cmc_try}"

    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(str(cmk.utils.paths.livestatus_unix_socket))
        s.send(f"COMMAND [{now}] {command}\n".encode())
    except Exception:
        if debug:
            raise


def _trigger_discovery_check(
    config_cache: config.ConfigCache,
    hosts_config: Hosts,
    host_name: HostName,
    monitoring_core: Literal["nagios", "cmc"],
    inventory_check_autotrigger: bool,
    use_new_descriptions_for: Mapping[str, bool],
    debug: bool,
) -> None:
    """if required, schedule the "Check_MK Discovery" check"""
    if not inventory_check_autotrigger:
        return

    if config_cache.discovery_check_parameters(host_name).commandline_only:
        return

    if host_name in hosts_config.clusters:
        return

    _schedule_discovery_check(host_name, monitoring_core, use_new_descriptions_for, debug=debug)


def _extract_directive(directive: str, args: list[str]) -> tuple[bool, list[str]]:
    if directive in args:
        return True, [a for i, a in enumerate(args) if i != args.index(directive)]
    return False, args


def _automation_service_discovery(
    state: CommonState,
    args: list[str],
) -> ServiceDiscoveryResult:
    """Does discovery for a list of hosts. For possible values see DiscoverySettings
    Hosts on the list that are offline (unmonitored) will be skipped."""
    force_snmp_cache_refresh, args = _extract_directive("@scan", args)
    _prevent_scan, args = _extract_directive("@noscan", args)
    raise_errors, args = _extract_directive("@raiseerrors", args)
    on_error = OnError.RAISE if raise_errors else OnError.IGNORE

    # `force_snmp_cache_refresh` overrides `use_outdated` for SNMP.
    file_cache_options = FileCacheOptions(use_outdated=True)

    if len(args) < 2:
        raise MKAutomationError("Need two arguments: DiscoverySettings HOSTNAME")

    settings = DiscoverySettings.from_automation_arg(args[0])
    hostnames = [HostName(h) for h in islice(args, 1, None)]

    env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)
    plugins = env.plugins
    config_cache = env.config_cache
    hosts_config = env.hosts_config
    label_manager = env.label_manager
    ip_address_of = env.ip_address_of(on_failure=IPLookupFailureMode.HANDLE)
    set_global_logwatch_config(
        env.loaded_config,
        env.ruleset_matcher,
        label_manager,
        omd_root=cmk.utils.paths.omd_root,
        var_dir=cmk.utils.paths.var_dir,
        debug=state.debug,
    )

    results: dict[HostName, DiscoveryReport] = {}
    parser = CMKParser(
        config.make_parser_config(
            env.loaded_config,
            env.ruleset_matcher,
            label_manager,
            ip_address_of=config_cache.primary_ip_address_of,
        ),
        selected_sections=NO_SELECTION,
        keep_outdated=file_cache_options.keep_outdated,
        debug=state.debug,
    )
    fetcher = CMKFetcher(
        config_cache,
        env.host_tags,
        get_relay_id=lambda hn: config.get_relay_id(label_manager.labels_of_host(hn)),
        make_trigger=lambda relay_id: env.make_fetcher_trigger(
            relay_id, config_source=ConfigSource.PENDING
        ),
        source_config=config_cache.make_source_config(
            env.service_configurer,
            ip_address_of,
            env.passive_service_name_config,
            env.enforced_services_table,
            SNMPFetcherConfig(
                on_error=on_error,
                missing_sys_description=config_cache.missing_sys_description,
                selected_sections=NoSelectedSNMPSections(),
                backend_override=None,
                base_path=cmk.utils.paths.omd_root,
                relative_stored_walk_path=cmk.utils.paths.relative_snmpwalks_dir,
                relative_walk_cache_path=cmk.utils.paths.relative_walk_cache_dir,
                relative_section_cache_path=cmk.utils.paths.relative_snmp_section_cache_dir,
                caching_config=make_parsed_snmp_fetch_intervals_config(
                    env.loaded_config, env.ruleset_matcher, label_manager.labels_of_host
                ),
                debug=state.debug,
            ),
        ),
        plugins=plugins,
        clusters=env.hosts_config.clusters,
        get_ip_stack_config=env.ip_lookup_config.ip_stack_config,
        default_address_family=env.ip_lookup_config.default_address_family,
        file_cache_options=file_cache_options,
        force_snmp_cache_refresh=force_snmp_cache_refresh,
        ip_address_of=ip_address_of,
        ip_address_of_mgmt=ip_lookup.make_lookup_mgmt_board_ip_address(env.ip_lookup_config),
        mode=Mode.DISCOVERY,
        simulation_mode=env.loaded_config.simulation_mode,
        secrets_config_relay=AdHocSecrets(
            path=cmk.utils.password_store.generate_ad_hoc_secrets_path(
                cmk.utils.paths.relative_tmp_dir
            ),
            secrets=config_cache.collect_passwords(hostnames),
        ),
        secrets_config_site=StoredSecrets(
            path=(site_secrets_path := cmk.utils.password_store.pending_secrets_path_site()),
            secrets=load_secrets_file(site_secrets_path),
        ),
        debug=state.debug,
    )
    recording_fetcher = RecordingFetcher(fetcher)
    # sort clusters last, to have them operate with the new nodes host labels.
    for is_cluster, hostname in sorted((h in hosts_config.clusters, h) for h in hostnames):

        def section_error_handling(
            section_name: SectionName,
            raw_data: Sequence[object],
            host_name: HostName = hostname,
        ) -> str:
            return create_section_crash_dump(
                operation="parsing",
                section_name=section_name,
                section_content=raw_data,
                host_name=host_name,
                get_agent_output=lambda: recording_fetcher.serialized(host_name),
            )

        results[hostname] = _automation_discovery(
            hostname,
            omd_root=cmk.utils.paths.omd_root,
            is_cluster=is_cluster,
            cluster_nodes=hosts_config.clusters.get(hostname, ()),
            active_hosts={
                hn
                for hn in itertools.chain(hosts_config.hosts, hosts_config.clusters)
                if config_cache.is_active(hn) and config_cache.is_online(hn)
            },
            clear_ruleset_matcher_caches=env.ruleset_matcher.clear_caches,
            parser=parser,
            fetcher=recording_fetcher,
            summarizer=CMKSummarizer(
                hostname,
                config_cache.summary_config,
                override_non_ok_state=None,
            ),
            section_plugins=SectionPluginMapper(
                {**plugins.agent_sections, **plugins.snmp_sections}
            ),
            section_error_handling=section_error_handling,
            host_label_plugins=HostLabelPluginMapper(
                discovery_config=env.discovery_config,
                sections={**plugins.agent_sections, **plugins.snmp_sections},
            ),
            plugins=DiscoveryPluginMapper(
                discovery_config=env.discovery_config,
                check_plugins=plugins.check_plugins,
            ),
            autochecks_config=env.autochecks_config,
            settings=settings,
            keep_clustered_vanished_services=True,
            service_filters=None,
            enforced_services=env.enforced_services_table(hostname),
            on_error=on_error,
            autochecks_dir=autochecks_dir,
            discovered_host_labels_dir=discovered_host_labels_dir,
            inventorized_host_labels_dir=inventorized_host_labels_dir,
            debug=state.debug,
        )

        if results[hostname].error_text is None:
            # Trigger the discovery service right after performing the discovery to
            # make the service reflect the new state as soon as possible.
            _trigger_discovery_check(
                config_cache,
                env.hosts_config,
                hostname,
                env.loaded_config.monitoring_core,
                env.loaded_config.inventory_check_autotrigger,
                env.loaded_config.use_new_descriptions_for,
                debug=state.debug,
            )

    return ServiceDiscoveryResult(results)


def _automation_special_agent_discovery_preview(
    state: CommonState,
    args: list[str],  # noqa: ARG001
) -> SpecialAgentDiscoveryPreviewResult:
    run_settings = DiagSpecialAgentInput.deserialize(sys.stdin.read())

    env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)

    file_cache_options = FileCacheOptions(use_outdated=False, use_only_cache=False)
    ad_hoc_secrets = AdHocSecrets(
        path=cmk.utils.password_store.generate_ad_hoc_secrets_path(
            cmk.utils.paths.tmp_dir
            if run_settings.host_config.relay_id is None
            else cmk.utils.paths.relative_tmp_dir
        ),
        secrets=run_settings.passwords,
    )

    cmds = get_special_agent_commandline(
        run_settings.host_config,
        run_settings.agent_name,
        run_settings.params,
        ad_hoc_secrets,
        config_processing.GlobalProxiesWithLookup(
            global_proxies={
                name: config_processing.BackendProxy.model_validate(raw["proxy_config"])
                for name, raw in run_settings.http_proxies.items()
            },
            password_lookup=make_staged_passwords_lookup(),
        ),
        {
            ident: config_processing.OAuth2Connection(**entry)
            for ident, entry in run_settings.oauth2_connections.items()
        },
        debug=state.debug,
    )

    fetcher = SpecialAgentFetcher(
        env.make_fetcher_trigger(
            run_settings.host_config.relay_id, config_source=ConfigSource.PENDING
        ),
        ad_hoc_secrets,
        agent_name=run_settings.agent_name,
        cmds=cmds,
        is_cmc=env.loaded_config.monitoring_core == "cmc",
        debug=state.debug,
    )
    return _get_discovery_preview(
        run_settings.host_config.host_name,
        {
            run_settings.host_config.host_name: run_settings.host_config.host_primary_family
        }.__getitem__,
        {run_settings.host_config.host_name: run_settings.host_config.ip_stack_config}.__getitem__,
        OnError.RAISE,
        fetcher,
        file_cache_options,
        env.loaded_config,
        env.hosts_config,
        env.final_service_name_config,
        env.passive_service_name_config,
        env.config_cache,
        env.plugins,
        _disabled_ip_lookup,
        run_settings.host_config.ip_address,
        secrets_config=ad_hoc_secrets,
        for_relay=run_settings.host_config.relay_id is not None,
        result_type=SpecialAgentDiscoveryPreviewResult,
        debug=state.debug,
    )


def _automation_discovery_preview(
    state: CommonState,
    args: list[str],
) -> ServiceDiscoveryPreviewResult:
    prevent_fetching, args = _extract_directive("@nofetch", args)
    raise_errors, args = _extract_directive("@raiseerrors", args)
    host_name = HostName(args[0])

    # We intend to report the config warnings. Clear the global state :-(
    config_warnings.initialize()

    env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)
    if host_name not in env.hosts_config.all_configured_hosts:
        # There is no configuration to discover from, hence no data source to contact.
        # An empty preview would be indistinguishable from a host without services.
        raise MKAutomationError(f"Unknown host: {host_name}")

    config_cache = env.config_cache
    label_manager = env.label_manager
    ip_lookup_config = env.ip_lookup_config

    with env.ruleset_matcher.ruleset_optimizer.processed_hosts({host_name}):
        ip_address_of_with_fallback = env.ip_address_of(on_failure=IPLookupFailureMode.HANDLE)
        on_error = OnError.RAISE if raise_errors else OnError.WARN
        file_cache_options = FileCacheOptions(
            use_outdated=prevent_fetching, use_only_cache=prevent_fetching
        )

        # We might be checking a cluster, but the relay ID is the same for all nodes.
        relay_id = config.get_relay_id(label_manager.labels_of_host(host_name))
        secrets_config_relay = AdHocSecrets(
            path=cmk.utils.password_store.generate_ad_hoc_secrets_path(
                cmk.utils.paths.relative_tmp_dir
            ),
            secrets=config_cache.collect_passwords([host_name]),
        )
        secrets_config_site = StoredSecrets(
            path=(site_secrets_path := cmk.utils.password_store.pending_secrets_path_site()),
            secrets=load_secrets_file(site_secrets_path),
        )

        fetcher = CMKFetcher(
            config_cache,
            env.host_tags,
            get_relay_id=lambda hn: relay_id,  # noqa: ARG005
            make_trigger=lambda relay_id: env.make_fetcher_trigger(
                relay_id, config_source=ConfigSource.PENDING
            ),
            source_config=config_cache.make_source_config(
                env.service_configurer,
                ip_address_of_with_fallback,
                env.passive_service_name_config,
                env.enforced_services_table,
                SNMPFetcherConfig(
                    on_error=on_error,
                    missing_sys_description=config_cache.missing_sys_description,
                    selected_sections=NoSelectedSNMPSections(),
                    backend_override=None,
                    base_path=cmk.utils.paths.omd_root,
                    relative_stored_walk_path=cmk.utils.paths.relative_snmpwalks_dir,
                    relative_walk_cache_path=cmk.utils.paths.relative_walk_cache_dir,
                    caching_config=make_parsed_snmp_fetch_intervals_config(
                        env.loaded_config,
                        env.ruleset_matcher,
                        label_manager.labels_of_host,
                    ),
                    relative_section_cache_path=cmk.utils.paths.relative_snmp_section_cache_dir,
                    debug=state.debug,
                ),
            ),
            plugins=env.plugins,
            clusters=env.hosts_config.clusters,
            default_address_family=ip_lookup_config.default_address_family,
            file_cache_options=file_cache_options,
            force_snmp_cache_refresh=not prevent_fetching,
            get_ip_stack_config=ip_lookup_config.ip_stack_config,
            ip_address_of=ip_address_of_with_fallback,
            ip_address_of_mgmt=ip_lookup.make_lookup_mgmt_board_ip_address(ip_lookup_config),
            mode=Mode.DISCOVERY,
            simulation_mode=env.loaded_config.simulation_mode,
            secrets_config_relay=secrets_config_relay,
            secrets_config_site=secrets_config_site,
            # avoid using cache unless prevent_fetching is set (-> fetch new data for rescan
            # and tabula rasa)
            max_cachefile_age=MaxAge.zero(),
            debug=state.debug,
        )
        hosts_config = env.hosts_config
        ip_family = ip_lookup_config.default_address_family(host_name)
        ip_address = (
            None
            if host_name in hosts_config.clusters
            or ip_lookup_config.ip_stack_config(host_name) is ip_lookup.IPStackConfig.NO_IP
            # We *must* do the lookup *before* calling `get_host_attributes()`
            # because...  I don't know... global variables I guess.  In any case,
            # doing it the other way around breaks one integration test.
            # note (mo): The behavior of repeated lookups changed. The above _might_ not be true anymore.
            else ip_address_of_with_fallback(host_name, ip_family)
        )
        return _get_discovery_preview(
            host_name,
            ip_lookup_config.default_address_family,
            ip_lookup_config.ip_stack_config,
            on_error,
            fetcher,
            file_cache_options,
            env.loaded_config,
            hosts_config,
            active_service_name_config=env.final_service_name_config,
            passive_service_name_config=env.passive_service_name_config,
            config_cache=config_cache,
            plugins=env.plugins,
            ip_address_of=ip_address_of_with_fallback,
            ip_address=ip_address,
            secrets_config=secrets_config_relay if relay_id else secrets_config_site,
            for_relay=relay_id is not None,
            result_type=ServiceDiscoveryPreviewResult,
            debug=state.debug,
        )


def _get_discovery_preview[PreviewT: ServiceDiscoveryPreviewResult](
    host_name: HostName,
    default_address_family: Callable[
        [HostName], Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6]
    ],
    get_ip_stack_config: Callable[[HostName], ip_lookup.IPStackConfig],
    on_error: OnError,
    fetcher: FetcherFunction,
    file_cache_options: FileCacheOptions,
    loaded_config: BaseConfig,
    hosts_config: Hosts,
    active_service_name_config: Callable[
        [HostName, ServiceName, Callable[[HostName], Labels]], ServiceName
    ],
    passive_service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
    config_cache: config.ConfigCache,
    plugins: AgentBasedPlugins,
    ip_address_of: ip_lookup.IPLookupOptional,
    ip_address: HostAddress | None,
    secrets_config: SecretsConfig,
    *,
    for_relay: bool,
    result_type: type[PreviewT],
    debug: bool,
) -> PreviewT:
    buf = io.StringIO()

    # TODO: Do we still need the redirects?
    with redirect_stdout(buf), redirect_stderr(buf):
        check_preview = _execute_discovery(
            loaded_config=loaded_config,
            hosts_config=hosts_config,
            ruleset_matcher=config_cache.ruleset_matcher,
            label_manager=config_cache.label_manager,
            host_name=host_name,
            default_address_family=default_address_family,
            get_ip_stack_config=get_ip_stack_config,
            on_error=on_error,
            ip_address_of=ip_address_of,
            ip_address=ip_address,
            fetcher=fetcher,
            file_cache_options=file_cache_options,
            active_service_name_config=active_service_name_config,
            passive_service_name_config=passive_service_name_config,
            config_cache=config_cache,
            plugins=plugins,
            secrets_config=secrets_config,
            for_relay=for_relay,
            debug=debug,
        )

        _warn_service_name_conflicts(host_name, check_preview)

        def make_discovered_host_labels(
            labels: Sequence[HostLabel],
        ) -> DiscoveredHostLabelsDict:
            # this dict deduplicates label names! TODO: sort only if and where needed!
            return {l.name: l.to_dict() for l in sorted(labels, key=operator.attrgetter("name"))}

        changed_labels = make_discovered_host_labels(
            [
                l
                for l in check_preview.labels.vanished
                if l.name in make_discovered_host_labels(check_preview.labels.new)
            ]
        )

        return result_type(
            output=buf.getvalue(),
            check_table=check_preview.table[host_name],
            nodes_check_table={h: t for h, t in check_preview.table.items() if h != host_name},
            host_labels=make_discovered_host_labels(check_preview.labels.present),
            new_labels=make_discovered_host_labels(
                [l for l in check_preview.labels.new if l.name not in changed_labels]
            ),
            vanished_labels=make_discovered_host_labels(
                [l for l in check_preview.labels.vanished if l.name not in changed_labels]
            ),
            changed_labels=changed_labels,
            source_results=[(r.state, r.as_text()) for r in check_preview.source_results],
            labels_by_host=check_preview.kept_labels,
            config_warnings=config_warnings.get_configuration(additional_warnings=()),
        )


def _active_check_preview_rows(
    config_cache: config.ConfigCache,
    final_service_name_config: Callable[
        [HostName, ServiceName, Callable[[HostName], Labels]], ServiceName
    ],
    host_name: HostName,
    host_ip_stack_config: ip_lookup.IPStackConfig,
    host_ip_family: Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6],
    ip_address_of: ip_lookup.IPLookupOptional,
    secrets_config: SecretsConfig,
    *,
    for_relay: bool,
) -> Sequence[CheckPreviewEntry]:
    ignored_services = config.IgnoredActiveServices(config_cache, host_name)

    def make_check_source(desc: str) -> str:
        return "ignored_active" if desc in ignored_services else "active"

    def make_output(desc: str) -> str:
        pretty = make_check_source(desc).rsplit("_", maxsplit=1)[-1].title()
        return f"WAITING - {pretty} check, cannot be done offline"

    return [
        CheckPreviewEntry(
            check_source=make_check_source(active_service.description),
            check_plugin_name=active_service.plugin_name,
            ruleset_name=None,
            discovery_ruleset_name=None,
            item=active_service.description,
            old_discovered_parameters={},
            new_discovered_parameters={},
            effective_parameters=active_service.configuration,
            description=active_service.description,
            state=None,
            output=make_output(active_service.description),
            metrics=[],
            old_labels={},
            new_labels={},
            found_on_nodes=[host_name],
        )
        for active_service in config_cache.active_check_services(
            host_name,
            host_ip_stack_config,
            host_ip_family,
            config_cache.get_host_attributes(host_name, host_ip_family, ip_address_of),
            final_service_name_config,
            ip_address_of,
            secrets_config,
            for_relay=for_relay,
        )
    ]


# TODO: see if we should consolidate this with ServiceConfigurer
def _make_compute_check_parameters_of_autocheck(
    checking_config: CheckingConfig,
    service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
    label_manager: LabelManager,
    check_plugins: Mapping[CheckPluginName, CheckPlugin],
) -> Callable[[HostName, AutocheckEntry], TimespecificParameters]:
    def compute_check_parameters_of_autocheck(
        host_name: HostName, entry: AutocheckEntry
    ) -> TimespecificParameters:
        service_name = service_name_config(
            host_name,
            entry.id(),
            (
                None
                if (p := get_check_plugin(entry.check_plugin_name, check_plugins)) is None
                else p.service_name
            ),
        )
        return compute_check_parameters(
            checking_config,
            check_plugins,
            host_name,
            entry.check_plugin_name,
            entry.item,
            label_manager.labels_of_service(host_name, service_name, entry.service_labels),
            entry.parameters,
        )

    return compute_check_parameters_of_autocheck


def _execute_discovery(
    *,
    loaded_config: BaseConfig,
    hosts_config: Hosts,
    ruleset_matcher: RulesetMatcher,
    label_manager: LabelManager,
    host_name: HostName,
    default_address_family: Callable[
        [HostName], Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6]
    ],
    get_ip_stack_config: Callable[[HostName], ip_lookup.IPStackConfig],
    on_error: OnError,
    ip_address_of: ip_lookup.IPLookupOptional,
    ip_address: HostAddress | None,
    fetcher: FetcherFunction,
    file_cache_options: FileCacheOptions,
    active_service_name_config: Callable[
        [HostName, ServiceName, Callable[[HostName], Labels]], ServiceName
    ],
    passive_service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
    config_cache: config.ConfigCache,
    plugins: AgentBasedPlugins,
    secrets_config: SecretsConfig,
    for_relay: bool,
    debug: bool,
) -> CheckPreview:
    set_global_logwatch_config(
        loaded_config,
        ruleset_matcher,
        label_manager,
        omd_root=cmk.utils.paths.omd_root,
        var_dir=cmk.utils.paths.var_dir,
        debug=debug,
    )
    discovery_config = DiscoveryConfig(
        ruleset_matcher,
        label_manager.labels_of_host,
        loaded_config.discovery_parameters,
    )
    checking_config = CheckingConfig(
        ruleset_matcher,
        label_manager.labels_of_host,
        loaded_config.checkgroup_parameters,
    )
    checker_config = CheckerConfig(
        only_from=config_cache.only_from,
        effective_service_level=config_cache.service_level_config.effective,
        get_clustered_service_configuration=config_cache.clustering.get_clustered_service_configuration,
        nodes=lambda host_name: hosts_config.clusters.get(host_name, ()),
        effective_host=config_cache.clustering.effective_host,
        get_snmp_backend=config_cache.get_snmp_backend,
        timeperiods_active=cmk.utils.timeperiod.TimeperiodActiveCoreLookup(
            livestatus.get_optional_timeperiods_active_map, logger.warning
        ),
    )
    autochecks_config = config.AutochecksConfigurer(
        config_cache, plugins.check_plugins, passive_service_name_config
    )
    parser = CMKParser(
        config.make_parser_config(
            loaded_config,
            ruleset_matcher,
            label_manager,
            ip_address_of=config_cache.primary_ip_address_of,
        ),
        selected_sections=NO_SELECTION,
        keep_outdated=file_cache_options.keep_outdated,
        debug=debug,
    )

    with (
        set_value_store_manager(
            ValueStoreManager(host_name, AllValueStoresStore(counters_dir / host_name)),
            store_changes=False,
        ) as value_store_manager,
    ):
        is_cluster = host_name in hosts_config.clusters
        recording_fetcher = RecordingFetcher(fetcher)
        check_plugins = CheckerPluginMapper(
            checker_config,
            plugins.check_plugins,
            value_store_manager,
            clusters=hosts_config.clusters,
            get_agent_output=lambda: recording_fetcher.serialized(host_name),
            omd_root=cmk.utils.paths.omd_root,
            debug=debug,
        )
        passive_check_preview = get_check_preview(
            host_name,
            ip_address,
            omd_root=cmk.utils.paths.omd_root,
            is_cluster=is_cluster,
            cluster_nodes=hosts_config.clusters.get(host_name, ()),
            parser=parser,
            fetcher=recording_fetcher,
            summarizer=CMKSummarizer(
                host_name,
                config_cache.summary_config,
                override_non_ok_state=None,
            ),
            section_plugins=SectionPluginMapper(
                {**plugins.agent_sections, **plugins.snmp_sections}
            ),
            section_error_handling=lambda section_name, raw_data: create_section_crash_dump(
                operation="parsing",
                section_name=section_name,
                section_content=raw_data,
                host_name=host_name,
                get_agent_output=lambda: recording_fetcher.serialized(host_name),
            ),
            host_label_plugins=HostLabelPluginMapper(
                discovery_config=discovery_config,
                sections={**plugins.agent_sections, **plugins.snmp_sections},
            ),
            check_plugins=check_plugins,
            compute_check_parameters=_make_compute_check_parameters_of_autocheck(
                checking_config,
                passive_service_name_config,
                config_cache.label_manager,
                plugins.check_plugins,
            ),
            discovery_plugins=DiscoveryPluginMapper(
                discovery_config=discovery_config,
                check_plugins=plugins.check_plugins,
            ),
            autochecks_config=autochecks_config,
            enforced_services={
                sid: service
                for sid, (_ruleset_name, service) in config.EnforcedServicesTable(
                    enforced_services_config=BundledHostRulesetMatcher(
                        loaded_config.static_checks,
                        config_cache.ruleset_matcher,
                        config_cache.label_manager.labels_of_host,
                    ),
                    service_name_config=passive_service_name_config,
                    plugins=plugins.check_plugins,
                    labels_of_service=config_cache.label_manager.labels_of_service,
                )(host_name).items()
            },
            on_error=on_error,
            timeperiods_active=checker_config.timeperiods_active,
            autochecks_dir=autochecks_dir,
            discovered_host_labels_dir=discovered_host_labels_dir,
            inventorized_host_labels_dir=inventorized_host_labels_dir,
            debug=debug,
        )
    with tracer.span("preview.active_checks", attributes={"cmk.host_name": host_name}):
        table_with_active_checks = {
            h: [
                *table,
                *_active_check_preview_rows(
                    config_cache,
                    active_service_name_config,
                    h,
                    get_ip_stack_config(h),
                    default_address_family(h),
                    ip_address_of,
                    secrets_config,
                    for_relay=for_relay,
                ),
                *config_cache.custom_check_preview_rows(h),
            ]
            for h, table in passive_check_preview.table.items()
        }
    return CheckPreview(
        table=table_with_active_checks,
        labels=passive_check_preview.labels,
        source_results=passive_check_preview.source_results,
        kept_labels=passive_check_preview.kept_labels,
    )


_CONFLICT_IGNORED_STATES: frozenset[str] = frozenset(
    {"removed", "ignored_active", "ignored", "ignored_custom"}
)


def _warn_service_name_conflicts(host_name: HostName, check_preview: CheckPreview) -> None:
    """Emit config_warnings for services sharing a description on the same host.

    When multiple services have the same description but different check plug-in
    names, only one can ever be monitored at a time.  The service discovery page
    enforces uniqueness, so the activation-time duplicate warning never fires.
    We emit the warning here so it appears on the discovery page.
    """
    conflicts: dict[str, list[CheckPreviewEntry]] = {}
    for entry in check_preview.table.get(host_name, []):
        if entry.check_source in _CONFLICT_IGNORED_STATES:
            continue
        conflicts.setdefault(entry.description, []).append(entry)

    for description, entries in conflicts.items():
        if len(entries) < 2:
            continue
        items = ", ".join(
            e.check_plugin_name + (f" (item: {e.item!r})" if e.item is not None else "")
            for e in entries
        )
        config_warnings.warn(
            _(
                "Duplicate service name %(description)s for host %(host_name)s."
                " Only one of the following services can be monitored at a time: %(items)s."
            )
            % {"description": repr(description), "host_name": repr(host_name), "items": items}
        )


def _automation_autodiscovery(
    state: CommonState,
    args: list[str],  # noqa: ARG001
) -> AutodiscoveryResult:
    return AutodiscoveryResult(
        *_execute_autodiscovery(state.app, state.loading_result, debug=state.debug)
    )


def _make_configured_notify_relay(
    relays_present: bool,
) -> Callable[[Callable[[str], object]], None]:
    noop = lambda *a, **kw: None  # noqa: ARG005

    if not relays_present:
        return noop

    try:
        from cmk.relay_fetcher_trigger.relay_client import (  # type: ignore[import-not-found, unused-ignore]  # ruff: ignore[import-outside-top-level]
            Client,
            ClientConfig,
        )
    except ImportError:
        return noop

    config = cmk.ccc.site.get_omd_config(omd_root)
    return Client(  # type: ignore[no-any-return, unused-ignore]
        ClientConfig(
            agent_receiver_port=int(config["CONFIG_AGENT_RECEIVER_PORT"]),
            site_name=cmk.ccc.site.omd_site(),
            omd_root=cmk.utils.paths.omd_root,
        )
    ).publish_new_config


def _execute_autodiscovery(
    app: CheckmkBaseApp,
    loading_result: config.LoadingResult,
    debug: bool,
) -> tuple[Mapping[HostName, DiscoveryReport], bool]:
    file_cache_options = FileCacheOptions(use_outdated=True)

    if not (autodiscovery_queue := AutoQueue(autodiscovery_dir)):
        logger.debug("No hosts to discover, returning.")
        return {}, False

    env = AutomationEnvironment.create(app, loading_result, debug=debug)
    set_global_logwatch_config(
        env.loaded_config,
        env.ruleset_matcher,
        env.label_manager,
        omd_root=cmk.utils.paths.omd_root,
        var_dir=cmk.utils.paths.var_dir,
        debug=debug,
    )

    # error handling: we're redirecting stdout to /dev/null anyway,
    # and not using the collected errors. However, the config creation
    # expects an IPLookup that allows access to the lookup failures.
    ip_address_of = env.ip_address_of(on_failure=IPLookupFailureMode.COLLECT)
    slightly_different_ip_address_of = env.ip_address_of(on_failure=IPLookupFailureMode.HANDLE)
    ip_address_of_mgmt = ip_lookup.make_lookup_mgmt_board_ip_address(env.ip_lookup_config)

    parser = CMKParser(
        config.make_parser_config(
            env.loaded_config,
            env.ruleset_matcher,
            env.label_manager,
            ip_address_of=env.config_cache.primary_ip_address_of,
        ),
        selected_sections=NO_SELECTION,
        keep_outdated=file_cache_options.keep_outdated,
        debug=debug,
    )
    fetcher = CMKFetcher(
        env.config_cache,
        env.host_tags,
        get_relay_id=lambda hn: config.get_relay_id(env.label_manager.labels_of_host(hn)),
        make_trigger=lambda relay_id: env.make_fetcher_trigger(
            relay_id, config_source=ConfigSource.ACTIVATED
        ),
        source_config=env.config_cache.make_source_config(
            env.service_configurer,
            slightly_different_ip_address_of,
            env.passive_service_name_config,
            env.enforced_services_table,
            SNMPFetcherConfig(
                on_error=OnError.IGNORE,
                missing_sys_description=env.config_cache.missing_sys_description,
                selected_sections=NoSelectedSNMPSections(),
                backend_override=None,
                base_path=cmk.utils.paths.omd_root,
                relative_stored_walk_path=cmk.utils.paths.relative_snmpwalks_dir,
                relative_walk_cache_path=cmk.utils.paths.relative_walk_cache_dir,
                caching_config=make_parsed_snmp_fetch_intervals_config(
                    env.loaded_config,
                    env.ruleset_matcher,
                    env.label_manager.labels_of_host,
                ),
                relative_section_cache_path=cmk.utils.paths.relative_snmp_section_cache_dir,
                debug=debug,
            ),
        ),
        plugins=env.plugins,
        clusters=env.hosts_config.clusters,
        default_address_family=env.ip_lookup_config.default_address_family,
        file_cache_options=file_cache_options,
        force_snmp_cache_refresh=False,
        get_ip_stack_config=env.ip_lookup_config.ip_stack_config,
        ip_address_of=slightly_different_ip_address_of,
        ip_address_of_mgmt=ip_address_of_mgmt,
        mode=Mode.DISCOVERY,
        simulation_mode=env.loaded_config.simulation_mode,
        secrets_config_relay=StoredSecrets(
            path=cmk.utils.password_store.active_secrets_path_relay(),
            secrets=(
                secrets := load_secrets_file(
                    cmk.utils.password_store.active_secrets_path_site(
                        RELATIVE_PATH_SECRETS, env.latest_config_path
                    )
                )
            ),
        ),
        secrets_config_site=StoredSecrets(
            path=cmk.utils.password_store.active_secrets_path_site(
                RELATIVE_PATH_SECRETS, env.latest_config_path
            ),
            secrets=secrets,
        ),
        debug=debug,
    )
    recording_fetcher = RecordingFetcher(fetcher)
    section_plugins = SectionPluginMapper(
        {**env.plugins.agent_sections, **env.plugins.snmp_sections}
    )
    host_label_plugins = HostLabelPluginMapper(
        discovery_config=env.discovery_config,
        sections={**env.plugins.agent_sections, **env.plugins.snmp_sections},
    )
    discovery_plugins = DiscoveryPluginMapper(
        discovery_config=env.discovery_config,
        check_plugins=env.plugins.check_plugins,
    )
    on_error = OnError.IGNORE

    hosts_config = env.hosts_config
    all_hosts = frozenset(itertools.chain(hosts_config.hosts, hosts_config.shadow_hosts))
    for host_name in autodiscovery_queue:
        if host_name in hosts_config.clusters:
            logger.debug(
                "Removing host from autodiscovery queue: '%(host_name)s' (host is a cluster)",
                {"host_name": host_name},
            )
            autodiscovery_queue.remove(host_name)
        elif host_name not in all_hosts:
            logger.debug(
                "Removing host from autodiscovery queue: '%(host_name)s' (host not configured)",
                {"host_name": host_name},
            )
            autodiscovery_queue.remove(host_name)

    if (oldest_queued := autodiscovery_queue.oldest()) is None:
        logger.debug("No hosts marked by discovery check for autodiscovery")
        return {}, False

    queue_size_at_start = len(autodiscovery_queue)
    logger.debug("Autodiscovery: Discovering all hosts marked by discovery check:")

    activation_required = False
    rediscovery_reference_time = time.time()

    hosts_processed = set()
    discovery_results: dict[HostName, DiscoveryReport] = {}

    start = time.monotonic()
    limit = 120
    message = f"Timeout of {limit} seconds reached. Let's do the remaining hosts next time."

    try:
        with Timeout(limit + 10, message=message):
            for host_name in autodiscovery_queue:
                if time.monotonic() > start + limit:
                    raise TimeoutError(message)

                def section_error_handling(
                    section_name: SectionName,
                    raw_data: Sequence[object],
                    host_name: HostName = host_name,
                ) -> str:
                    return create_section_crash_dump(
                        operation="parsing",
                        section_name=section_name,
                        section_content=raw_data,
                        host_name=host_name,
                        get_agent_output=lambda: recording_fetcher.serialized(host_name),
                    )

                # TODO: Add host to hosts_processed AFTER it was processed!
                hosts_processed.add(host_name)
                logger.debug(
                    "Performing autodiscovery on host: %(host_name)s", {"host_name": host_name}
                )
                params = env.config_cache.discovery_check_parameters(host_name)
                if params.commandline_only:
                    logger.warning("Autodiscovery failed: discovery check is disabled")
                else:
                    autodiscovery_result = autodiscovery(
                        host_name,
                        omd_root=cmk.utils.paths.omd_root,
                        cluster_nodes=hosts_config.clusters.get(host_name, ()),
                        active_hosts={
                            hn
                            for hn in itertools.chain(hosts_config.hosts, hosts_config.clusters)
                            if env.config_cache.is_active(hn) and env.config_cache.is_online(hn)
                        },
                        clear_ruleset_matcher_caches=env.ruleset_matcher.clear_caches,
                        parser=parser,
                        fetcher=recording_fetcher,
                        summarizer=CMKSummarizer(
                            host_name,
                            env.config_cache.summary_config,
                            override_non_ok_state=None,
                        ),
                        section_plugins=section_plugins,
                        section_error_handling=section_error_handling,
                        host_label_plugins=host_label_plugins,
                        plugins=discovery_plugins,
                        autochecks_config=env.autochecks_config,
                        schedule_discovery_check=lambda host_name: _schedule_discovery_check(
                            host_name,
                            env.loaded_config.monitoring_core,
                            env.loaded_config.use_new_descriptions_for,
                            debug=debug,
                        ),
                        rediscovery_parameters=params.rediscovery,
                        invalidate_host_config=env.config_cache.invalidate_host_config,
                        reference_time=rediscovery_reference_time,
                        oldest_queued=oldest_queued,
                        enforced_services=env.enforced_services_table(host_name),
                        on_error=on_error,
                        autochecks_dir=autochecks_dir,
                        discovered_host_labels_dir=base_discovered_host_labels_dir,
                        inventorized_host_labels_dir=inventorized_host_labels_dir,
                        debug=debug,
                    )
                    if not autodiscovery_result.skipped:
                        autodiscovery_queue.remove(host_name)
                    else:
                        logger.debug(
                            "Autodiscovery: host %(host_name)s retained in queue for next run",
                            {"host_name": host_name},
                        )

                    if autodiscovery_result.discovery_result:
                        discovery_results[host_name] = autodiscovery_result.discovery_result
                        activation_required |= autodiscovery_result.activate

    except MKTimeout, TimeoutError:
        remaining_hosts = list(autodiscovery_queue)
        logger.warning(
            "Autodiscovery: timed out after %(elapsed).1fs (limit: %(limit)ds). "
            "Processed %(processed)d host(s), %(remaining)d host(s) remaining in queue: %(hosts)s",
            {
                "elapsed": time.monotonic() - start,
                "limit": limit,
                "processed": len(hosts_processed),
                "remaining": len(remaining_hosts),
                "hosts": ", ".join(remaining_hosts) if remaining_hosts else "none",
            },
        )

    logger.debug(
        "Autodiscovery: run complete: queue_start=%(queue_start)d queue_end=%(queue_end)d "
        "processed=%(processed)d results=%(results)d activation_required=%(activation_required)s",
        {
            "queue_start": queue_size_at_start,
            "queue_end": len(autodiscovery_queue),
            "processed": len(hosts_processed),
            "results": len(discovery_results),
            "activation_required": activation_required,
        },
    )

    if not activation_required:
        return discovery_results, False

    # Discovery rewrote autochecks and discovered host labels. Re-derive everything
    # below the BaseConfig (which discovery does not touch), so that the core config
    # is built from the new data.
    env = AutomationEnvironment(
        app=app,
        loading_result=config.make_loading_result(
            env.loaded_config,
            autochecks_dir=autochecks_dir,
            discovered_host_labels_dir=discovered_host_labels_dir,
            builtin_host_labels_file=builtin_host_labels_file,
            debug=debug,
        ),
        debug=debug,
    )
    ip_address_of = env.ip_address_of(on_failure=IPLookupFailureMode.COLLECT)
    ip_address_of_mgmt = ip_lookup.make_lookup_mgmt_board_ip_address(env.ip_lookup_config)

    core, core_client = app.create_core(env.loaded_config)

    hosts_config = env.hosts_config
    notify_relay = _make_configured_notify_relay(bool(env.loaded_config.relays))
    core_objects_config = config.CoreObjectsConfig(
        env.loaded_config, env.ruleset_matcher, env.label_manager
    )

    build_and_activate_monitoring_config(
        CoreAction.RELOAD if env.loaded_config.monitoring_core == "cmc" else CoreAction.RESTART,
        env.config_cache,
        core_objects_config,
        hosts_config,
        env.host_tags,
        env.final_service_name_config,
        env.passive_service_name_config,
        env.enforced_services_table,
        env.ip_lookup_config.ip_stack_config,
        env.ip_lookup_config.default_address_family,
        ip_address_of,
        ip_address_of_mgmt,
        core_client,
        env.plugins,
        config_builders=config_builders(core),
        locking_mode=env.loaded_config.restart_locking,
        hosts_to_update=None,
        service_depends_on=config.ServiceDependsOn(
            tag_list=env.host_tags.tag_list,
            service_dependencies=env.loaded_config.service_dependencies,
            debug=debug,
        ),
        duplicates=sorted(
            hosts_config.duplicates(
                lambda hn: env.config_cache.is_active(hn) and env.config_cache.is_online(hn)
            ),
        ),
        notify_relay=notify_relay,
        licensing_handler_factory=app.licensing_handler_factory,
        edition=app.edition,
        loaded_config=env.loaded_config,
        make_fetcher_trigger=app.make_fetcher_trigger,
        debug=debug,
    )

    return discovery_results, True


def _make_get_effective_host_of_autocheck_callback(
    config_cache: config.ConfigCache,
    check_plugins: Mapping[CheckPluginName, CheckPlugin],
    service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
    precomputed_service_descriptions: Mapping[tuple[HostName, CheckPluginName, Item], ServiceName],
) -> Callable[[HostName, AutocheckEntry], HostName]:
    def get_effective_host_of_autocheck(host: HostName, entry: AutocheckEntry) -> HostName:
        service_name = precomputed_service_descriptions.get(
            (host, entry.check_plugin_name, entry.item)
        ) or service_name_config(
            host,
            entry.id(),
            (
                None
                if (p := get_check_plugin(entry.check_plugin_name, check_plugins)) is None
                else p.service_name
            ),
        )
        return config_cache.clustering.effective_host(
            host,
            service_name,
            config_cache.label_manager.labels_of_service(host, service_name, entry.service_labels),
        )

    return get_effective_host_of_autocheck


# This is an incompatibly changed version of the set-autochecks command.
# The last version to support the old 'set-autochecks' was 2.4
# Consider changing the name back to 'set-autochecks' in 2.6
def _automation_set_autochecks_v2(
    state: CommonState,
    args: list[str],  # noqa: ARG001
) -> SetAutochecksV2Result:
    set_autochecks_input = SetAutochecksInput.deserialize(sys.stdin.read())

    env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)

    service_descriptions: Mapping[tuple[HostName, CheckPluginName, str | None], ServiceName] = {
        (host, autocheck_entry.check_plugin_name, autocheck_entry.item): service_name
        for host, services in {
            set_autochecks_input.discovered_host: set_autochecks_input.target_services,
            **set_autochecks_input.nodes_services,
        }.items()
        for service_name, autocheck_entry in services.items()
    }

    # This function is used to get the effective host for a service description.
    # Some of the service_descriptions are actually already passed down in which case they
    # are used directly. In case all service_descriptions are passed down, needs_checks can
    # be set to False.
    get_effective_host_of_autocheck = _make_get_effective_host_of_autocheck_callback(
        env.config_cache,
        env.plugins.check_plugins,
        env.passive_service_name_config,
        service_descriptions,
    )

    if set_autochecks_input.discovered_host not in env.hosts_config.clusters:
        set_autochecks_for_effective_host(
            autochecks_owner=set_autochecks_input.discovered_host,
            effective_host=set_autochecks_input.discovered_host,
            new_services=set_autochecks_input.target_services.values(),
            get_effective_host=get_effective_host_of_autocheck,
            autochecks_dir=autochecks_dir,
            debug=state.debug,
        )
    else:
        desired_on_cluster = {s.id() for s in set_autochecks_input.target_services.values()}
        for node, services in set_autochecks_input.nodes_services.items():
            set_autochecks_for_effective_host(
                autochecks_owner=node,
                effective_host=set_autochecks_input.discovered_host,
                new_services=(s for s in services.values() if s.id() in desired_on_cluster),
                get_effective_host=get_effective_host_of_autocheck,
                autochecks_dir=autochecks_dir,
                debug=state.debug,
            )

    _trigger_discovery_check(
        env.config_cache,
        env.hosts_config,
        set_autochecks_input.discovered_host,
        env.loaded_config.monitoring_core,
        env.loaded_config.inventory_check_autotrigger,
        env.loaded_config.use_new_descriptions_for,
        debug=state.debug,
    )

    return SetAutochecksV2Result()


def _automation_update_host_labels(
    state: CommonState,
    args: list[str],
) -> UpdateHostLabelsResult:
    """Set the new collection of discovered host labels"""
    hostname = HostName(args[0])
    DiscoveredHostLabelsStore(hostname, discovered_host_labels_dir).save(
        [
            HostLabel.from_dict(name, hl_dict)
            for name, hl_dict in ast.literal_eval(sys.stdin.read()).items()
        ]
    )

    loading_result = state.loading_result
    _trigger_discovery_check(
        loading_result.config_cache,
        loading_result.hosts_config,
        hostname,
        loading_result.loaded_config.monitoring_core,
        loading_result.loaded_config.inventory_check_autotrigger,
        loading_result.loaded_config.use_new_descriptions_for,
        debug=state.debug,
    )
    return UpdateHostLabelsResult()


class AutomationRenameHosts:
    def __init__(self) -> None:
        super().__init__()
        self._finished_history_files: dict[HistoryFilePair, list[HistoryFile]] = {}

    # WATO calls this automation when hosts have been renamed. We need to change
    # several file and directory names. This function has no argument but reads
    # Python pair-list from stdin:
    # [("old1", "new1"), ("old2", "new2")])
    def execute(
        self,
        state: CommonState,
        args: list[str],  # noqa: ARG002
    ) -> RenameHostsResult:
        renamings: list[HistoryFilePair] = ast.literal_eval(sys.stdin.read())

        env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)

        actions: list[str] = []

        # The history archive can be renamed with running core. We need to keep
        # the list of already handled history archive files, because a new history
        # file may be created by the core during this step. All unhandled files,
        # including the current history files will be handled later when the core
        # is stopped.
        for oldname, newname in renamings:
            self._finished_history_files[(oldname, newname)] = (
                self._rename_host_in_core_history_archive(oldname, newname)
            )
            if self._finished_history_files[(oldname, newname)]:
                actions.append("history")

        core, core_client = state.app.create_core(env.loaded_config)
        # At this place WATO already has changed it's configuration. All further
        # data might be changed by the still running core. So we need to stop
        # it now.
        core_was_running = core_client.is_running()
        if core_was_running:
            core_client.run(CoreAction.STOP, log=lambda x: None)  # noqa: ARG005

        try:
            for oldname, newname in renamings:
                actions += self._rename_host_files(
                    oldname, newname, env.loaded_config.monitoring_core
                )
        finally:
            # Start monitoring again
            if core_was_running:
                # force config generation to succeed. The core *must* start.
                # In this case the configuration is already locked by the caller of the automation.
                # If that is on the local site, we can not lock the configuration again during baking!
                # (If we are on a remote site now, locking *would* work, but we will not bake agents anyway.)
                hosts_config = env.hosts_config
                ip_address_of = env.ip_address_of(on_failure=IPLookupFailureMode.COLLECT)

                _execute_silently(
                    RestartContext(
                        monitoring_core=core,
                        core_client=core_client,
                        env=env,
                        hosts_config=hosts_config,
                        ip_address_of=ip_address_of,
                        ip_address_of_mgmt=ip_lookup.make_lookup_mgmt_board_ip_address(
                            env.ip_lookup_config
                        ),
                        service_depends_on=config.ServiceDependsOn(
                            tag_list=env.host_tags.tag_list,
                            service_dependencies=env.loaded_config.service_dependencies,
                            debug=state.debug,
                        ),
                        notify_relay=_make_configured_notify_relay(bool(env.loaded_config.relays)),
                        licensing_handler_factory=state.app.licensing_handler_factory,
                    ),
                    action=CoreAction.START,
                    hosts_to_update=None,
                )

                for hostname in ip_address_of.error_handler.failed_ip_lookups:
                    actions.append("dnsfail-" + hostname)

        # Convert actions into a dictionary { "what" : count }
        action_counts: dict[str, int] = {}
        for action in actions:
            action_counts.setdefault(action, 0)
            action_counts[action] += 1

        return RenameHostsResult(action_counts)

    def _rename_host_files(
        self,
        oldname: HistoryFile,
        newname: HistoryFile,
        monitoring_core: Literal["nagios", "cmc"],
    ) -> list[str]:
        actions = []

        if self._rename_host_file(str(autochecks_dir), oldname + ".mk", newname + ".mk"):
            actions.append("autochecks")

        if self._rename_host_file(
            str(discovered_host_labels_dir), oldname + ".mk", newname + ".mk"
        ):
            actions.append("host-labels")

        if self._rename_host_file(
            str(inventorized_host_labels_dir), oldname + ".json", newname + ".json"
        ):
            actions.append("inventorized-host-labels")

        # Rename temporary files of the host
        for d in ["cache", "counters"]:
            if self._rename_host_file(str(tmp_dir / d), oldname, newname):
                actions.append(d)

        actions.extend(move_piggyback_for_host_rename(cmk.utils.paths.omd_root, oldname, newname))

        # Logwatch
        if self._rename_host_dir(str(logwatch_dir), oldname, newname):
            actions.append("logwatch")

        # SNMP walks
        if self._rename_host_file(str(snmpwalks_dir), oldname, newname):
            actions.append("snmpwalk")

        # HW/SW Inventory
        actions.extend(
            inventory_tree_files.rename(
                cmk.utils.paths.omd_root,
                old_host_name=HostName(oldname),
                new_host_name=HostName(newname),
            )
        )

        # Baked agents
        baked_agents_dir = str(var_dir) + "/agents/"
        have_renamed_agent = False
        if os.path.exists(baked_agents_dir):
            for opsys in os.listdir(baked_agents_dir):
                if self._rename_host_file(baked_agents_dir + opsys, oldname, newname):
                    have_renamed_agent = True
        if have_renamed_agent:
            actions.append("agent")

        # Agent deployment
        deployment_dir = str(var_dir) + "/agent_deployment/"
        if self._rename_host_file(deployment_dir, oldname, newname):
            actions.append("agent_deployment")

        actions += self._omd_rename_host(oldname, newname, monitoring_core)

        return actions

    def _rename_host_dir(self, basedir: str, oldname: str, newname: str) -> int:
        if os.path.exists(basedir + "/" + oldname):
            if os.path.exists(basedir + "/" + newname):
                shutil.rmtree(basedir + "/" + newname)
            os.rename(basedir + "/" + oldname, basedir + "/" + newname)
            return 1
        return 0

    def _rename_host_file(self, basedir: str, oldname: str, newname: str) -> int:
        if os.path.exists(basedir + "/" + oldname):
            if os.path.exists(basedir + "/" + newname):
                os.remove(basedir + "/" + newname)
            os.rename(basedir + "/" + oldname, basedir + "/" + newname)
            return 1
        return 0

    # This functions could be moved out of Checkmk.
    def _omd_rename_host(
        self,
        oldname: str,
        newname: str,
        monitoring_core: Literal["nagios", "cmc"],
    ) -> list[str]:
        oldregex = self._escape_name_for_regex_matching(oldname)
        actions = []

        # Temporarily stop processing of performance data
        npcd_running = (omd_root / "tmp/pnp4nagios/run/npcd.pid").exists()
        if npcd_running:
            os.system("omd stop npcd >/dev/null 2>&1 </dev/null")  # noqa: S605

        rrdcache_running = (omd_root / "tmp/run/rrdcached.sock").exists()
        if rrdcache_running:
            os.system("omd stop rrdcached >/dev/null 2>&1 </dev/null")  # noqa: S605

        try:
            # Fix pathnames in XML files
            self.rename_host_in_files(
                str(omd_root / "var/pnp4nagios/perfdata" / oldname / "*.xml"),
                "/perfdata/%s/" % oldregex,
                "/perfdata/%s/" % newname,
            )

            # RRD files
            if self._rename_host_dir(str(omd_root / "var/pnp4nagios/perfdata"), oldname, newname):
                actions.append("rrd")

            # RRD files
            if self._rename_host_dir(str(omd_root / "var/check_mk/rrd"), oldname, newname):
                actions.append("rrd")

            # entries of rrdcached journal
            if self.rename_host_in_files(
                str(omd_root / "var/rrdcached/rrd.journal.*"),
                "/(perfdata|rrd)/%s/" % oldregex,
                "/\\1/%s/" % newname,
                extended_regex=True,
            ):
                actions.append("rrdcached")

            # Spoolfiles of NPCD
            if self.rename_host_in_files(  #
                "%s/var/pnp4nagios/perfdata.dump" % omd_root,
                "HOSTNAME::%s    " % oldregex,  #
                "HOSTNAME::%s    " % newname,
            ) or self.rename_host_in_files(  #
                "%s/var/pnp4nagios/spool/perfdata.*" % omd_root,
                "HOSTNAME::%s    " % oldregex,  #
                "HOSTNAME::%s    " % newname,
            ):
                actions.append("pnpspool")
        finally:
            if rrdcache_running:
                os.system("omd start rrdcached >/dev/null 2>&1 </dev/null")  # noqa: S605

            if npcd_running:
                os.system("omd start npcd >/dev/null 2>&1 </dev/null")  # noqa: S605

        self._rename_host_in_remaining_core_history_files(oldname, newname)

        # State retention (important for Downtimes, Acknowledgements, etc.)
        if monitoring_core == "nagios":
            if self.rename_host_in_files(
                "%s/var/nagios/retention.dat" % omd_root,
                "^host_name=%s$" % oldregex,
                "host_name=%s" % newname,
                extended_regex=True,
            ):
                actions.append("retention")

        else:  # CMC
            # Create a file "renamed_hosts" with the information about the
            # renaming of the hosts. The core will honor this file when it
            # reads the status file with the saved state.
            (var_dir / "core/renamed_hosts").write_text(f"{oldname}\n{newname}\n")
            actions.append("retention")

        # NagVis maps
        if edition_supports_nagvis(version.edition(omd_root)) and self.rename_host_in_files(
            "%s/etc/nagvis/maps/*.cfg" % omd_root,
            "^[[:space:]]*host_name=%s[[:space:]]*$" % oldregex,
            "host_name=%s" % newname,
            extended_regex=True,
        ):
            actions.append("nagvis")

        return actions

    def _rename_host_in_remaining_core_history_files(self, oldname: str, newname: str) -> list[str]:
        """Perform the rename operation in all history archive files that have not been handled yet"""
        finished_file_paths = self._finished_history_files[(oldname, newname)]
        all_file_paths = set(self._get_core_history_files(only_archive=False))
        todo_file_paths = list(all_file_paths.difference(finished_file_paths))
        return self._rename_host_in_core_history_files(todo_file_paths, oldname, newname)

    def _rename_host_in_core_history_archive(self, oldname: str, newname: str) -> list[str]:
        """Perform the rename operation in all history archive files"""
        file_paths = self._get_core_history_files(only_archive=True)
        return self._rename_host_in_core_history_files(file_paths, oldname, newname)

    def _get_core_history_files(self, only_archive: bool) -> list[str]:
        path_patterns = [
            "var/check_mk/core/archive/*",
            "var/nagios/archive/*",
        ]

        if not only_archive:
            path_patterns += [
                "var/check_mk/core/history",
                "var/nagios/nagios.log",
            ]

        file_paths: list[str] = []
        for path_pattern in path_patterns:
            file_paths += glob.glob(f"{omd_root}/{path_pattern}")
        return file_paths

    def _rename_host_in_core_history_files(
        self, file_paths: list[str], oldname: str, newname: str
    ) -> list[str]:
        oldregex = self._escape_name_for_regex_matching(oldname)

        # Logfiles and history files of CMC and Nagios. Problem
        # here: the exact place of the hostname varies between the
        # various log entry lines
        sed_commands = rf"""
s/(INITIAL|CURRENT) (HOST|SERVICE) STATE: {oldregex};/\1 \2 STATE: {newname};/
s/(HOST|SERVICE) (DOWNTIME |FLAPPING |)ALERT: {oldregex};/\1 \2ALERT: {newname};/
s/PASSIVE (HOST|SERVICE) CHECK: {oldregex};/PASSIVE \1 CHECK: {newname};/
s/(HOST|SERVICE) NOTIFICATION: ([^;]+);{oldregex};/\1 NOTIFICATION: \2;{newname};/
"""

        handled_files: list[str] = []

        subprocess.run(
            ["sed", "-ri", "--file=/dev/fd/0", *file_paths],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            close_fds=True,
            input=sed_commands.encode("utf-8"),
            check=False,
        )
        # TODO: error handling?

        handled_files += file_paths

        return handled_files

    # Returns True in case files were found, otherwise False
    def rename_host_in_files(
        self, path_pattern: str, old: str, new: str, extended_regex: bool = False
    ) -> bool:
        matched_paths = glob.glob(path_pattern)
        if matched_paths:
            extended = ["-r"] if extended_regex else []
            subprocess.call(
                ["sed", "-i"] + extended + [f"s@{old}@{new}@"] + matched_paths,
                stderr=subprocess.DEVNULL,
            )
            return True

        return False

    def _escape_name_for_regex_matching(self, name: str) -> str:
        return name.replace(".", "[.]")


def _automation_get_service_labels(
    state: CommonState,
    args: list[str],
) -> GetServicesLabelsResult:
    host_name, services = HostName(args[0]), args[1:]

    env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)
    with env.ruleset_matcher.ruleset_optimizer.processed_hosts({host_name}):
        # I think we might be computing something here that the caller already knew.
        discovered_services = env.service_configurer.configure_autochecks(
            host_name,
            AutochecksStore(host_name, cmk.utils.paths.autochecks_dir).read(debug=state.debug),
        )
        discovered_labels = {s.description: s.labels for s in discovered_services}

        return GetServicesLabelsResult(
            {
                service: env.label_manager.labels_of_service(
                    host_name,
                    service,
                    discovered_labels.get(service, {}),
                )
                for service in services
            }
        )


def _automation_get_service_name(
    state: CommonState,
    args: list[str],
) -> GetServiceNameResult:
    host_name = HostName(args[0])
    service_id = ServiceID(CheckPluginName(args[1]), ast.literal_eval(args[2]))

    env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)
    with env.ruleset_matcher.ruleset_optimizer.processed_hosts({host_name}):
        return GetServiceNameResult(
            service_name=env.passive_service_name_config(
                host_name,
                service_id,
                (
                    None
                    if (p := get_check_plugin(service_id.name, env.plugins.check_plugins)) is None
                    else p.service_name
                ),
            )
        )


@dataclass
class _FoundService:
    service_info: ServiceInfo
    discovered_labels: Mapping[str, str]


@dataclass(frozen=True, kw_only=True)
class ServiceSearchContext:
    """Parameter bundle for :meth:`AutomationAnalyseServices._search_service`."""

    env: AutomationEnvironment
    host_name: HostName
    host_ip_stack_config: ip_lookup.IPStackConfig
    host_ip_family: Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6]
    ip_address_of: ip_lookup.IPLookup
    timeperiod_active: Callable[[cmk.utils.timeperiod.TimeperiodName], bool | None]
    for_relay: bool


class AutomationAnalyseServices:
    def execute(
        self,
        state: CommonState,
        args: list[str],
    ) -> AnalyseServiceResult:
        host_name = HostName(args[0])
        servicedesc = args[1]

        env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)
        with env.ruleset_matcher.ruleset_optimizer.processed_hosts({host_name}):
            sctx = ServiceSearchContext(
                env=env,
                host_name=host_name,
                host_ip_stack_config=env.ip_lookup_config.ip_stack_config(host_name),
                host_ip_family=env.ip_lookup_config.default_address_family(host_name),
                ip_address_of=env.ip_address_of(on_failure=IPLookupFailureMode.HANDLE),
                timeperiod_active=cmk.utils.timeperiod.TimeperiodActiveCoreLookup(
                    livestatus.get_optional_timeperiods_active_map, log=logger.warning
                ).get,
                for_relay=config.get_relay_id(env.label_manager.labels_of_host(host_name))
                is not None,
            )

            return (
                AnalyseServiceResult(
                    service_info=found.service_info,
                    labels=env.label_manager.labels_of_service(
                        host_name,
                        servicedesc,
                        found.discovered_labels,
                    ),
                    label_sources=env.label_manager.label_sources_of_service(
                        host_name,
                        servicedesc,
                        found.discovered_labels,
                    ),
                )
                if (found := self._search_service(sctx, env.hosts_config, servicedesc))
                else AnalyseServiceResult(
                    service_info={},
                    labels={},
                    label_sources={},
                )
            )

    def _search_service(
        self,
        sctx: ServiceSearchContext,
        hosts_config: Hosts,
        servicedesc: str,
    ) -> _FoundService | None:
        config_cache = sctx.env.config_cache
        return next(
            chain(
                # special case. cheap to check, so check this first:
                self._search_checkmk_discovery_service(config_cache, sctx.host_name, servicedesc),
                self._search_enforced_checks(
                    sctx.env.enforced_services_table(sctx.host_name).values(),
                    servicedesc,
                    sctx.timeperiod_active,
                    debug=sctx.env.debug,
                ),
                self._search_discovered_checks(
                    hosts_config,
                    config_cache,
                    sctx.env.passive_service_name_config,
                    sctx.env.enforced_services_table,
                    sctx.host_name,
                    servicedesc,
                    sctx.env.plugins.check_plugins,
                    sctx.timeperiod_active,
                    debug=sctx.env.debug,
                ),
                self._search_classical_checks(config_cache, sctx.host_name, servicedesc),
                self._search_active_checks(
                    config_cache,
                    sctx.env.final_service_name_config,
                    sctx.host_name,
                    sctx.host_ip_stack_config,
                    sctx.host_ip_family,
                    sctx.ip_address_of,
                    servicedesc,
                    for_relay=sctx.for_relay,
                ),
            ),
            None,
        )

    @staticmethod
    def _search_checkmk_discovery_service(
        config_cache: config.ConfigCache, host_name: HostName, servicedesc: str
    ) -> Iterable[_FoundService]:
        if servicedesc != "Check_MK Discovery":
            return
        yield _FoundService(
            service_info={
                "origin": "active",
                "checktype": HelperMode.DISCOVERY.check_command,
                "parameters": asdict(config_cache.discovery_check_parameters(host_name)),
            },
            discovered_labels={},
        )

    @staticmethod
    def _search_enforced_checks(
        enforced_services: Iterable[tuple[str, ConfiguredService]],
        servicedesc: str,
        timeperiod_active: Callable[[cmk.utils.timeperiod.TimeperiodName], bool | None],
        debug: bool,
    ) -> Iterable[_FoundService]:
        for checkgroup_name, service in enforced_services:
            if service.description == servicedesc:
                yield _FoundService(
                    service_info={
                        "origin": "static",  # TODO: (how) can we change this to "enforced"?
                        "checkgroup": checkgroup_name,
                        "checktype": str(service.check_plugin_name),
                        "item": service.item,
                        "parameters": service.parameters.preview(timeperiod_active, debug=debug),
                    },
                    discovered_labels=service.discovered_labels,
                )
                return

    @staticmethod
    def _search_discovered_checks(
        hosts_config: Hosts,
        config_cache: config.ConfigCache,
        service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
        enforced_services_table: Callable[
            [HostName], Mapping[ServiceID, tuple[RulesetName, ConfiguredService]]
        ],
        host_name: HostName,
        servicedesc: str,
        check_plugins: Mapping[CheckPluginName, CheckPlugin],
        timeperiod_active: Callable[[cmk.utils.timeperiod.TimeperiodName], bool | None],
        debug: bool,
    ) -> Iterable[_FoundService]:
        # NOTE: Iterating over the check table would make things easier. But we might end up with
        # different information.
        service_configurer = config_cache.make_service_configurer(
            check_plugins, service_name_config
        )
        table = config_cache.check_table(
            host_name,
            check_plugins,
            service_configurer,
            service_name_config,
            enforced_services_table,
        )
        services = (
            [
                service
                for node in hosts_config.clusters[host_name]
                for service in service_configurer.configure_autochecks(
                    node, config_cache.autochecks_memoizer.read(node)
                )
                if host_name
                == config_cache.clustering.effective_host(node, service.description, service.labels)
            ]
            if host_name in hosts_config.clusters
            else service_configurer.configure_autochecks(
                host_name, config_cache.autochecks_memoizer.read(host_name)
            )
        )

        # A service the user disabled is not in the table either, and the pages asking
        # about one are exactly the pages that want to know what disabled it.
        host_service_ids = {*table, *(service.id() for service in table.ignored_services)}

        for service in services:
            if service.id() not in host_service_ids:
                continue  # this is a clustered service

            if service.description != servicedesc:
                continue

            plugin = get_check_plugin(service.check_plugin_name, check_plugins)
            if plugin is None:
                # plug-in can only be None if we looked for the "Unimplemented check..." description.
                # In this case we can run into the 'not found' case below.
                continue

            yield _FoundService(
                service_info={
                    "origin": "auto",
                    "checktype": str(plugin.name),
                    "checkgroup": str(plugin.check_ruleset_name),
                    "item": service.item,
                    "inv_parameters": service.discovered_parameters,
                    "factory_settings": plugin.check_default_parameters,
                    # effective parameters:
                    "parameters": service.parameters.preview(timeperiod_active, debug=debug),
                },
                discovered_labels=service.discovered_labels,
            )
            return

    @staticmethod
    def _search_classical_checks(
        config_cache: config.ConfigCache,
        host_name: HostName,
        servicedesc: str,
    ) -> Iterable[_FoundService]:
        for entry in config_cache.custom_checks(host_name):
            desc = entry["service_description"]
            if desc == servicedesc:
                result: ServiceInfo = {
                    "origin": "classic",
                }
                if "command_line" in entry:  # Only active checks have a command line
                    result["command_line"] = entry["command_line"]
                yield _FoundService(service_info=result, discovered_labels={})
                return

    @staticmethod
    def _search_active_checks(
        config_cache: config.ConfigCache,
        final_service_name_config: Callable[
            [HostName, ServiceName, Callable[[HostName], Labels]], ServiceName
        ],
        host_name: HostName,
        host_ip_stack_config: ip_lookup.IPStackConfig,
        host_ip_family: Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6],
        ip_address_of: ip_lookup.IPLookup,
        servicedesc: str,
        for_relay: bool,
    ) -> Iterable[_FoundService]:
        secrets_config = StoredSecrets(
            path=(p := cmk.utils.password_store.pending_secrets_path_site()),
            secrets=load_secrets_file(p),
        )

        for active_service in config_cache.active_check_services(
            host_name,
            host_ip_stack_config,
            host_ip_family,
            config_cache.get_host_attributes(host_name, host_ip_family, ip_address_of),
            final_service_name_config,
            ip_address_of,
            secrets_config=secrets_config,
            for_relay=for_relay,
        ):
            if active_service.description == servicedesc:
                yield _FoundService(
                    service_info={
                        "origin": "active",
                        "checktype": active_service.plugin_name,
                        "parameters": active_service.configuration,
                    },
                    discovered_labels={},
                )
                return


def _automation_analyse_host(
    state: CommonState,
    args: list[str],
) -> AnalyseHostResult:
    host_name = HostName(args[0])

    loading_result = state.loading_result
    ruleset_matcher = loading_result.config_cache.ruleset_matcher
    label_manager = loading_result.config_cache.label_manager

    with ruleset_matcher.ruleset_optimizer.processed_hosts({host_name}):
        return AnalyseHostResult(
            label_manager.labels_of_host(host_name),
            label_manager.label_sources_of_host(host_name),
        )


def _automation_analyze_host_rulesets(
    state: CommonState,
    args: list[str],
) -> AnalyzeHostRulesetsResult:
    host_name = HostName(args[0])
    # We read the rulesets from stdin since they could be too much for the command line
    rulesets: Mapping[RulesetName, Sequence[RuleSpec[object]]] = ast.literal_eval(sys.stdin.read())

    loading_result = state.loading_result
    hosts_config = loading_result.hosts_config
    if host_name not in hosts_config.all_configured_hosts:
        # Like the ruleset matcher: no rule matches a host that is not configured.
        return AnalyzeHostRulesetsResult({name: [] for name in rulesets})

    # The host is matched against every rule of every ruleset exactly once, so evaluating
    # the conditions directly beats the ruleset matcher, whose precomputation over the
    # configured hosts would have to be built for every call.
    matcher = SingleHostMatcher(
        host_name,
        host_tags=loading_result.host_tags.tags(host_name),
        host_path=hosts_config.host_paths.get(host_name, "/"),
        host_labels=loading_result.config_cache.label_manager.labels_of_host(host_name),
    )
    return AnalyzeHostRulesetsResult(
        {name: matcher.matching_rule_ids(ruleset) for name, ruleset in rulesets.items()}
    )


def _automation_analyze_service_rule_matches(
    state: CommonState,
    args: list[str],
) -> AnalyzeServiceRuleMatchesResult:
    host_name = HostName(args[0])
    # This is not necessarily a service description. Can also be an item name when matching
    # checkgroup rules.
    service_or_item = args[1]

    # We read the list of rules from stdin since it could be too much for the command line.
    # The identity travels with them: a service that has one is matched by it, and
    # `service_or_item` alone cannot tell us what it is.
    match_rules, service_labels, service_id = ast.literal_eval(sys.stdin.read())

    loading_result = state.loading_result
    # Rules from stdin must not enter the shared matcher: it caches by id(ruleset).
    ruleset_matcher = config.make_ruleset_matcher(
        loading_result.hosts_config, loading_result.host_tags
    )
    label_manager = loading_result.config_cache.label_manager

    with ruleset_matcher.ruleset_optimizer.processed_hosts({host_name}):
        return AnalyzeServiceRuleMatchesResult(
            {
                rules[0]["id"]: list(
                    ruleset_matcher._get_service_ruleset_values(  # noqa: SLF001
                        host_name,
                        service_or_item,
                        service_labels,
                        rules,
                        label_manager.labels_of_host,
                        service_id,
                    )
                )
                # The caller needs to get one result per rule. For this reason we can not just
                # use the list of rules with the ruleset matching functions but have to execute
                # rule matching for the rules individually. If we would use the provided list of
                # rules, then the not matching rules would not be represented in the result and
                # we would not know which matched value is related to which rule.
                for rules in match_rules
            }
        )


def _automation_analyze_host_rule_effectiveness(
    state: CommonState,
    args: list[str],  # noqa: ARG001
) -> AnalyzeHostRuleEffectivenessResult:
    # We read the list of rules from stdin since it could be too much for the command line
    match_rules = ast.literal_eval(sys.stdin.read())

    loading_result = state.loading_result

    hosts_config = loading_result.hosts_config
    config_cache = loading_result.config_cache
    # Rules from stdin must not enter the shared matcher: it caches by id(ruleset).
    ruleset_matcher = config.make_ruleset_matcher(hosts_config, loading_result.host_tags)
    label_manager = config_cache.label_manager

    host_names = list(
        filter(
            config_cache.is_online,
            itertools.chain(hosts_config.hosts, hosts_config.clusters, hosts_config.shadow_hosts),
        )
    )

    return AnalyzeHostRuleEffectivenessResult(
        {
            rules[0]["id"]: any(
                True
                for host_name in host_names
                for _value in ruleset_matcher.get_host_values_all(
                    host_name, rules, label_manager.labels_of_host
                )
            )
            # The caller needs to get one result per rule. For this reason we can not just use
            # the list of rules with the ruleset matching functions but have to execute rule
            # matching for the rules individually. If we would use the provided list of rules,
            # then the not matching rules would not be represented in the result and we would
            # not know which matched value is related to which rule.
            for rules in match_rules
        }
    )


def _automation_analyze_host_rule_matching_hosts(
    state: CommonState,
    args: list[str],  # noqa: ARG001
) -> AnalyzeHostRuleMatchingHostsResult:
    """The given hosts that at least one of the rules matches"""
    # We read the rules and host names from stdin since they could be too much for the command line
    rules, host_names = ast.literal_eval(sys.stdin.read())
    matching_hosts = _analyze_host_rulesets_matching_hosts(state, host_names, {"rules": rules})
    return AnalyzeHostRuleMatchingHostsResult(
        list({host_name for hosts in matching_hosts["rules"].values() for host_name in hosts})
    )


def _automation_analyze_host_rulesets_ineffective_rules_from_stdin(
    state: CommonState,
    args: list[str],  # noqa: ARG001
) -> AnalyzeHostRulesetsIneffectiveRulesResult:
    """The rules of each ruleset that match none of the hosts"""
    # We read the hosts and rulesets from stdin since they could be too much for the command line
    host_names, rulesets = ast.literal_eval(sys.stdin.read())
    # Only the ids travel: the hosts a rule matches would bloat the result in big installations.
    return AnalyzeHostRulesetsIneffectiveRulesResult(
        {
            name: [rule_id for rule_id, hosts in matching_hosts.items() if not hosts]
            for name, matching_hosts in _analyze_host_rulesets_matching_hosts(
                state, host_names, rulesets
            ).items()
        }
    )


def _analyze_host_rulesets_matching_hosts(
    state: CommonState,
    host_names: Sequence[HostName] | None,
    rulesets: Mapping[RulesetName, Sequence[RuleSpec[object]]],
) -> Mapping[RulesetName, Mapping[str, Set[HostName]]]:
    """For each ruleset, the hosts among the given ones each of its rules matches, by rule id

    The rule ids keep the order of the rules. Without host names every configured host
    takes part; a host that is not configured matches no rule.
    """
    loading_result = state.loading_result
    hosts_config = loading_result.hosts_config
    # The configuration's matcher is scoped to the hosts this site monitors. This matches
    # the conditions of the rules and nothing else: the site of a host plays no role.
    # Rules from stdin must not enter the shared matcher either: it caches by id(ruleset).
    ruleset_matcher = config.make_ruleset_matcher(hosts_config, loading_result.host_tags)
    labels_of_host = loading_result.config_cache.label_manager.labels_of_host
    hosts = (
        frozenset(hosts_config.all_configured_hosts)
        if host_names is None
        else frozenset(host_names)
    )

    # The rules are matched one by one: the result is per rule, and matching a ruleset as
    # a whole would not tell which of its rules matched. The matcher caches the hosts per
    # condition, so rules with the same conditions are evaluated once across all rulesets.
    # Its precomputation only covers the hosts that take part, plus the clusters and nodes
    # of those hosts: only the hosts that take part are reported.
    with ruleset_matcher.ruleset_optimizer.processed_hosts(hosts):
        return {
            name: {
                rule["id"]: hosts & ruleset_matcher.get_matching_hosts(rule, labels_of_host)
                for rule in ruleset
            }
            for name, ruleset in rulesets.items()
        }


class ABCDeleteHosts:
    def _execute(self, args: list[str]) -> None:
        for hostname_str in args:
            self._delete_host_files(HostName(hostname_str))

    @abc.abstractmethod
    def _single_file_paths(self, hostname: HostName) -> Iterable[str]:
        raise NotImplementedError

    @abc.abstractmethod
    def _delete_host_files(self, hostname: HostName) -> None:
        raise NotImplementedError

    def _delete_datasource_dirs(self, hostname: HostName) -> None:
        try:
            ds_directories = os.listdir(data_source_cache_dir)
        except FileNotFoundError:
            ds_directories = []

        for data_source_name in ds_directories:
            filename = f"{data_source_cache_dir}/{data_source_name}/{hostname}"
            self._delete_if_exists(filename)

    def _delete_baked_agents(self, hostname: HostName) -> None:
        # softlinks for baked agents. obsolete packages are removed upon next bake action
        # TODO: Move to bakery code
        baked_agents_dir = str(var_dir) + "/agents/"
        if os.path.exists(baked_agents_dir):
            for folder in os.listdir(baked_agents_dir):
                self._delete_if_exists(f"{folder}/{hostname}")

    def _delete_logwatch(self, hostname: HostName) -> None:
        with suppress(FileNotFoundError):
            shutil.rmtree(f"{logwatch_dir}/{hostname}")

    def _delete_server_side_program_files(self, host_name: HostName) -> None:
        if (base := os.getenv("SERVER_SIDE_PROGRAM_STORAGE_PATH")) is None:
            return
        with suppress(FileNotFoundError):
            shutil.rmtree(f"{base}/{host_name}")

    def _delete_if_exists(self, path: str) -> None:
        """Delete the given file or folder in case it exists"""
        try:
            os.unlink(path)
        except IsADirectoryError:
            shutil.rmtree(path)
        except FileNotFoundError:
            pass

    def _delete_robotmk_html_log_dir(self, hostname: HostName) -> None:
        with suppress(FileNotFoundError):
            shutil.rmtree(
                # Keep in sync with cmk.robotmk.html_log_dir
                omd_root / "var" / "robotmk" / "html_logs" / hostname
            )


class AutomationDeleteHosts(ABCDeleteHosts):
    def execute(
        self,
        _state: NoState,
        args: list[str],
    ) -> DeleteHostsResult:
        self._execute(args)
        return DeleteHostsResult()

    @override
    def _single_file_paths(self, hostname: HostName) -> list[str]:
        return [
            f"{precompiled_hostchecks_dir / hostname}",
            f"{precompiled_hostchecks_dir / hostname}.py",
            f"{autochecks_dir}/{hostname}.mk",
            f"{counters_dir / hostname}",
            f"{discovered_host_labels_dir}/{hostname}.mk",
            f"{inventorized_host_labels_dir}/{hostname}.json",
            f"{tcp_cache_dir / hostname}",
            f"{var_dir}/persisted/{hostname}",
            f"{var_dir}/agent_deployment/{hostname}",
        ] + [
            str(file_path)
            for file_path in InventoryPaths(cmk.utils.paths.omd_root).host_tree_files(hostname)
        ]

    @override
    def _delete_host_files(self, hostname: HostName) -> None:
        """
        The inventory_archive as well as the performance data is kept
        we do not want to loose any historic data for accidentally deleted hosts.

        These files are cleaned up by the disk space mechanism. The inventory
        archive/delta cache is cleaned up by the inventory housekeeping job.
        """
        for path in self._single_file_paths(hostname):
            self._delete_if_exists(path)

        self._delete_datasource_dirs(hostname)
        self._delete_baked_agents(hostname)
        self._delete_logwatch(hostname)
        self._delete_server_side_program_files(hostname)
        self._delete_robotmk_html_log_dir(hostname)


class AutomationDeleteHostsKnownRemote(ABCDeleteHosts):
    """Cleanup automation call for hosts that were previously located on the
    local site and are now handled by a remote site"""

    def execute(
        self,
        _state: NoState,
        args: list[str],
    ) -> DeleteHostsKnownRemoteResult:
        self._execute(args)
        return DeleteHostsKnownRemoteResult()

    @override
    def _single_file_paths(self, hostname: HostName) -> list[str]:
        return [
            f"{precompiled_hostchecks_dir / hostname}",
            f"{precompiled_hostchecks_dir / hostname}.py",
            f"{autochecks_dir}/{hostname}.mk",
            f"{counters_dir / hostname}",
            f"{tcp_cache_dir / hostname}",
            f"{var_dir}/persisted/{hostname}",
        ]

    @override
    def _delete_host_files(self, hostname: HostName) -> None:
        """
        The following locations are skipped on local sites for hosts only known
        on remote sites:
        - var/check_mk/agent_deployment
        - var/check_mk/agents
        """
        for path in self._single_file_paths(hostname):
            self._delete_if_exists(path)

        self._delete_datasource_dirs(hostname)
        self._delete_logwatch(hostname)
        self._delete_server_side_program_files(hostname)
        self._delete_robotmk_html_log_dir(hostname)


class AutomationRestart:
    def _mode(self, monitoring_core: Literal["nagios", "cmc"]) -> CoreAction:
        if monitoring_core == "cmc" and not self._check_plugins_have_changed(monitoring_core):
            return CoreAction.RELOAD
        return CoreAction.RESTART

    def execute(
        self,
        state: CommonState,
        args: list[str],
    ) -> RestartResult:
        nodes = {HostName(hn) for hn in args} if args else None

        env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)
        hosts_config = env.hosts_config

        monitoring_core, core_client = state.app.create_core(env.loaded_config)
        rctx = RestartContext(
            monitoring_core=monitoring_core,
            core_client=core_client,
            env=env,
            hosts_config=hosts_config,
            ip_address_of=env.ip_address_of(on_failure=IPLookupFailureMode.COLLECT),
            ip_address_of_mgmt=ip_lookup.make_lookup_mgmt_board_ip_address(env.ip_lookup_config),
            service_depends_on=config.ServiceDependsOn(
                tag_list=env.host_tags.tag_list,
                service_dependencies=env.loaded_config.service_dependencies,
                debug=state.debug,
            ),
            notify_relay=_make_configured_notify_relay(bool(env.loaded_config.relays)),
            licensing_handler_factory=state.app.licensing_handler_factory,
        )

        return _execute_silently(
            rctx,
            action=self._mode(env.loaded_config.monitoring_core),
            hosts_to_update=nodes,
        )

    def _check_plugins_have_changed(self, monitoring_core: Literal["nagios", "cmc"]) -> bool:
        last_time = self._time_of_last_core_restart(monitoring_core)
        return any(
            checks_path is not None
            and checks_path.exists()
            and self._last_modification(checks_path) > last_time
            for checks_path in (
                local_agent_based_plugins_dir,
                addons_plugins_local_path(),
                plugins_local_path(),
            )
        )

    def _last_modification(self, path: Path) -> float:
        max_time = path.stat().st_mtime
        return (
            max(
                (self._last_modification(path / name) for name in path.iterdir()),
                default=max_time,
            )
            if path.is_dir()
            else max_time
        )

    def _time_of_last_core_restart(self, monitoring_core: Literal["nagios", "cmc"]) -> float:
        if monitoring_core == "cmc":
            pidfile_path = omd_root / "tmp/run/cmc.pid"
        else:
            pidfile_path = omd_root / "tmp/lock/nagios.lock"

        try:
            return pidfile_path.stat().st_mtime
        except FileNotFoundError:
            return 0.0


class AutomationReload(AutomationRestart):
    @override
    def _mode(self, monitoring_core: Literal["nagios", "cmc"]) -> CoreAction:
        if self._check_plugins_have_changed(monitoring_core):
            return CoreAction.RESTART
        return CoreAction.RELOAD

    @override
    def execute(
        self,
        state: CommonState,
        args: list[str],
    ) -> ReloadResult:
        return ReloadResult(super().execute(state, args).config_warnings)


@dataclass(frozen=True, kw_only=True)
class RestartContext:
    """Parameter bundle for :func:`_execute_silently`."""

    monitoring_core: MonitoringConfigBuilder
    core_client: CoreClient
    env: AutomationEnvironment
    hosts_config: Hosts
    ip_address_of: ip_lookup.ConfiguredIPLookup[ip_lookup.CollectFailedHosts]
    ip_address_of_mgmt: ip_lookup.IPLookupOptional
    service_depends_on: Callable[[HostName, ServiceName], Sequence[ServiceName]]
    notify_relay: Callable[[Callable[[str], object]], None]
    licensing_handler_factory: LicensingHandlerFactory


def _execute_silently(
    rctx: RestartContext,
    *,
    action: CoreAction,
    hosts_to_update: set[HostName] | None,
) -> RestartResult:
    env = rctx.env
    config_cache = env.config_cache
    core_objects_config = config.CoreObjectsConfig(
        env.loaded_config, env.ruleset_matcher, env.label_manager
    )
    hosts_config = rctx.hosts_config

    try:
        build_and_activate_monitoring_config(
            action,
            config_cache,
            core_objects_config,
            hosts_config,
            env.host_tags,
            env.final_service_name_config,
            env.passive_service_name_config,
            env.enforced_services_table,
            env.ip_lookup_config.ip_stack_config,
            env.ip_lookup_config.default_address_family,
            rctx.ip_address_of,
            rctx.ip_address_of_mgmt,
            rctx.core_client,
            env.plugins,
            config_builders=config_builders(rctx.monitoring_core),
            hosts_to_update=hosts_to_update,
            service_depends_on=rctx.service_depends_on,
            locking_mode=env.loaded_config.restart_locking,
            duplicates=sorted(
                hosts_config.duplicates(
                    lambda hn: config_cache.is_active(hn) and config_cache.is_online(hn)
                )
            ),
            notify_relay=rctx.notify_relay,
            licensing_handler_factory=rctx.licensing_handler_factory,
            edition=env.app.edition,
            loaded_config=env.loaded_config,
            make_fetcher_trigger=env.app.make_fetcher_trigger,
            debug=rctx.env.debug,
        )
    except (ActivationLockedError, CoreActivationError, MKGeneralException) as e:
        raise MKAutomationError(str(e))
    except Exception as e:
        if rctx.env.debug:
            raise
        raise MKAutomationError(str(e))

    return RestartResult(
        config_warnings.get_configuration(
            additional_warnings=rctx.ip_address_of.error_handler.format_errors()
        )
    )


def _automation_get_configuration(
    _state: NoState,
    _args: object,
) -> GetConfigurationResult:
    """Automation call to get the default configuration"""
    # We read the list of variable names from stdin since
    # that could be too much for the command line
    variable_names = {str(vn) for vn in ast.literal_eval(sys.stdin.read())}

    try:
        raw_config = load_raw_default_config(omd_root=cmk.utils.paths.omd_root)
    except ConfigFileLoadError as e:
        # the engine reports an MKGeneralException as a known error
        raise MKGeneralException(str(e)) from e

    return GetConfigurationResult(
        {
            k: v
            for k in variable_names.intersection(raw_config)
            if not hasattr(v := raw_config[k], "__call__")
        }
    )


def _automation_get_check_information(
    state: NoState,
    args: list[str],  # noqa: ARG001
) -> GetCheckInformationResult:
    man_page_path_map = man_pages.make_man_page_path_map(
        discover_families(raise_errors=state.debug), PluginGroup.CHECKMAN.value
    )
    plugins = load_all_plugins(raise_errors=state.debug)

    plugin_infos: dict[str, dict[str, object]] = {}
    for plugin in plugins.check_plugins.values():
        plugin_info = plugin_infos.setdefault(
            str(plugin.name),
            {
                "title": _get_man_page_title(man_page_path_map, plugin.name, debug=state.debug),
                "name": str(plugin.name),
                "service_description": str(plugin.service_name),
            },
        )
        if plugin.check_ruleset_name:
            plugin_info["check_ruleset_name"] = str(plugin.check_ruleset_name)
            plugin_info["check_default_parameters"] = plugin.check_default_parameters
            # TODO: kept for compatibility. See if we can drop this.
            plugin_info["group"] = str(plugin.check_ruleset_name)
        if plugin.discovery_ruleset_name:
            plugin_info["discovery_ruleset_name"] = str(plugin.discovery_ruleset_name)

    return GetCheckInformationResult(plugin_infos)


def _get_man_page_title(
    man_page_path_map: Mapping[str, Path], plugin_name: CheckPluginName, *, debug: bool
) -> str:
    try:
        manfile = man_page_path_map[str(plugin_name)]
    except KeyError:
        return str(plugin_name)

    try:
        return cmk.utils.man_pages.get_title_from_man_page(manfile)
    except Exception as e:
        if debug:
            raise
        raise MKAutomationError(f"Failed to parse man page '{plugin_name}': {e}")


def _automation_get_section_information(
    state: NoState,
    args: object,  # noqa: ARG001
) -> GetSectionInformationResult:
    plugins = load_all_plugins(raise_errors=state.debug)
    section_infos = {
        str(section_name): {
            # for now, we need only these two.
            "name": str(section_name),
            "type": "agent",
        }
        for section_name in plugins.agent_sections
    }
    section_infos.update(
        {
            str(section_name): {
                "name": str(section_name),
                "type": "snmp",
            }
            for section_name in plugins.snmp_sections
        }
    )
    return GetSectionInformationResult(section_infos)


def _automation_scan_parents(
    state: CommonState,
    args: list[str],
) -> ScanParentsResult:
    settings = {
        "timeout": int(args[0]),
        "probes": int(args[1]),
        "max_ttl": int(args[2]),
        "ping_probes": int(args[3]),
    }
    hostnames = [HostName(hn) for hn in islice(args, 4, None)]
    if not cmk.base.parent_scan.traceroute_available():
        raise MKAutomationError("Cannot find binary <tt>traceroute</tt> in search path.")

    env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)

    hosts_config = env.hosts_config

    monitoring_host_name = env.loaded_config.monitoring_host
    monitoring_host = HostName(monitoring_host_name) if monitoring_host_name is not None else None

    def make_scan_config() -> Mapping[HostName, ScanConfig]:
        return {
            host: env.config_cache.make_parent_scan_config(host)
            for host in itertools.chain(
                hostnames,
                hosts_config.hosts,
                ([HostName(monitoring_host_name)] if monitoring_host_name else ()),
            )
        }

    try:
        gateway_results = cmk.base.parent_scan.scan_parents_of(
            make_scan_config(),
            hosts_config,
            monitoring_host,
            hostnames,
            silent=True,
            settings=settings,
            lookup_ip_address=ip_lookup.make_lookup_ip_address(env.ip_lookup_config),
            debug=state.debug,
        )
        return ScanParentsResult(gateway_results)
    except Exception as e:
        raise MKAutomationError("%s" % e)


def _disabled_ip_lookup(host_name: object, family: object = None) -> None:  # noqa: ARG001
    # TODO: this adds the restriction of only being able to use NO_IP hosts for now. When having an
    #  implementation for IP hosts, without using the config_cache, this restriction can be removed.

    # In some cases (e.g., during "Test Configuration" in the quick setup),
    # tags cannot be correctly resolved within config.ConfigCache.ip_stack_config, resulting in a default
    # ip_stack_config of IPStackConfig.IPv4.
    # In these cases, therefore, this function is still called for hosts that do not actually have an IP:
    # this happens for example in config.ConfigCache.get_host_attributes.
    # That is why for now we do not raise an error here but return None, instead
    return None


def get_special_agent_commandline(
    host_config: DiagSpecialAgentHostConfig,
    agent_name: str,
    params: Mapping[str, object],
    secrets_config: SecretsConfig,
    global_proxies_with_lookup: config_processing.GlobalProxiesWithLookup,
    oauth2_connections: Mapping[str, config_processing.OAuth2Connection],
    debug: bool,
) -> Iterator[SpecialAgentCommandLine]:
    special_agent = SpecialAgent(
        load_special_agents(raise_errors=debug),
        host_config.host_name,
        host_config.ip_address,
        config.get_ssc_host_config(
            host_config.host_name,
            host_config.host_alias,
            host_config.host_primary_family,
            host_config.ip_stack_config,
            host_config.host_additional_addresses_ipv4,
            host_config.host_additional_addresses_ipv6,
            host_config.macros,
            _disabled_ip_lookup,
        ),
        host_config.host_attrs,
        global_proxies_with_lookup,
        oauth2_connections,
        secrets_config,
        ExecutableFinder(
            # NOTE: we can't ignore these, they're an API promise.
            cmk.utils.paths.local_special_agents_dir,
            cmk.utils.paths.special_agents_dir,
            prefix_map=(
                () if host_config.relay_id is None else ((cmk.utils.paths.omd_root, Path()),)
            ),
        ),
        for_relay=host_config.relay_id is not None,
        relay_compatible_families=relay_compatible_plugin_families(cmk.utils.paths.local_root),
    )

    if not params:
        raise MKAutomationError("No special agent parameters provided.")

    yield from special_agent.iter_special_agent_commands(agent_name, params)


def _automation_diag_special_agent(
    state: NoState,
    args: list[str],  # noqa: ARG001
) -> DiagSpecialAgentResult:
    diag_special_agent_input = DiagSpecialAgentInput.deserialize(sys.stdin.read())
    return DiagSpecialAgentResult(
        tuple(
            SpecialAgentResult(*result)
            for result in _execute_diag_special_agent(diag_special_agent_input, debug=state.debug)
        )
    )


def _execute_diag_special_agent(
    diag_special_agent_input: DiagSpecialAgentInput,
    debug: bool,
) -> Iterator[tuple[int, str]]:
    # All passwords are provided by the automation call since we cannot rely that the password
    # store is available on the remote site.
    ad_hoc_secrets = AdHocSecrets(
        Path(
            cmk.utils.paths.tmp_dir
            if diag_special_agent_input.host_config.relay_id is None
            else cmk.utils.paths.relative_tmp_dir,
            f"passwords_temp_{uuid.uuid4()}",
        ),
        diag_special_agent_input.passwords,
    )
    try:
        cmds = get_special_agent_commandline(
            diag_special_agent_input.host_config,
            diag_special_agent_input.agent_name,
            diag_special_agent_input.params,
            ad_hoc_secrets,
            config_processing.GlobalProxiesWithLookup(
                global_proxies={
                    name: config_processing.BackendProxy.model_validate(raw["proxy_config"])
                    for name, raw in diag_special_agent_input.http_proxies.items()
                },
                password_lookup=lambda s_id: (
                    None
                    if (s := diag_special_agent_input.passwords.get(s_id)) is None
                    else s.reveal()
                ),
            ),
            {
                ident: config_processing.OAuth2Connection(**entry)
                for ident, entry in diag_special_agent_input.oauth2_connections.items()
            },
            debug=debug,
        )
    except Exception as exc:
        # this handles broken plugins.
        if debug:
            raise
        yield 1, str(exc)

    with ad_hoc_secrets.provide_file():
        for cmd in cmds:  # type: ignore[possibly-undefined]
            fetcher = ProgramFetcher(
                cmdline=cmd.cmdline,
                stdin=cmd.stdin,
                is_cmc=diag_special_agent_input.is_cmc,
            )
            with fetcher:
                fetched = fetcher.fetch(Mode.DISCOVERY)

            yield (
                (
                    0,
                    ensure_str_with_fallback(
                        fetched.ok,
                        encoding="utf-8",
                        fallback="latin-1",
                    ),
                )
                if fetched.is_ok()
                else (1, str(fetched.error))
            )


def _automation_ping_host(
    _state: NoState,
    args: list[str],  # noqa: ARG001
) -> PingHostResult:
    ping_host_input = PingHostInput.deserialize(sys.stdin.read())
    return PingHostResult(*_execute_ping(ping_host_input.ip_or_dns_name, ping_host_input.base_cmd))


def _execute_ping(ip_or_dns_name: str, base_cmd: PingHostCmd) -> tuple[int, str]:
    is_ipaddress = True
    if base_cmd in (PingHostCmd.PING, PingHostCmd.PING6):
        try:
            ipaddress.ip_address(ip_or_dns_name)
        except ValueError:
            is_ipaddress = False

    if not is_ipaddress and shutil.which("nslookup") is not None:
        nslookup_command = ["nslookup", "-type=A"]
        completed_process = subprocess.run(
            [*nslookup_command, ip_or_dns_name],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            check=False,
        )
        if completed_process.returncode != 0:
            return 2, completed_process.stdout

    ping_command = ["ping", "-6"] if base_cmd.value == PingHostCmd.PING6 else ["ping", "-4"]
    status, output = ping_target(ping_command, ip_or_dns_name)
    return (0 if status == 0 else 1), output


def _run_ping(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        check=False,
        env={**os.environ, "LC_ALL": "C"},
    )


def ping_target(
    ping_command: Sequence[str],
    target: str,
    run_ping: Callable[[Sequence[str]], subprocess.CompletedProcess[str]] = _run_ping,
) -> tuple[int, str]:
    command = [*ping_command, "-n", "-A", "-i", "0.2", "-c", "2", "-W", "5", target]
    completed = run_ping(command)
    # Echo replies to another process with the same ICMP identifier can end
    # ping before the target answers. A second ping runs with a new identifier.
    if completed.returncode == 0 and not _replied_from_target(completed.stdout):
        completed = run_ping(command)
    if completed.returncode != 0:
        return completed.returncode, completed.stdout
    if not _replied_from_target(completed.stdout):
        return 1, completed.stdout + "\nNo reply came from the pinged address.\n"
    return 0, completed.stdout


def _replied_from_target(output: str) -> bool:
    # ping also counts echo replies from other addresses.
    # Older iputils print the IPv6 header without a space: "PING ::1(::1) ..."
    if (target := re.search(r"^PING \S+? ?\(([^)]+)\)", output, re.MULTILINE)) is None:
        return False
    return f"bytes from {target[1]}:" in output


def _automation_diag_cmk_agent(
    state: NoState,
    args: list[str],  # noqa: ARG001
) -> DiagCmkAgentResult:
    diag_cmk_agent_input = DiagCmkAgentInput.deserialize(sys.stdin.read())
    host_name = diag_cmk_agent_input.host_name
    ipaddress = diag_cmk_agent_input.ip_address
    family = diag_cmk_agent_input.address_family

    def address_family_config(
        address_family: Literal["no-ip", "ip-v4-only", "ip-v6-only", "ip-v4v6"],
    ) -> Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6]:
        if address_family == "ip-v4-only":
            return socket.AddressFamily.AF_INET
        if address_family == "ip-v6-only":
            return socket.AddressFamily.AF_INET6
        # TODO What to use for DualStack?
        if address_family == "ip-v4v6":
            return socket.AddressFamily.AF_INET6
        return socket.AddressFamily.AF_INET

    if not ipaddress:
        if family == "no-ip":
            # A host with no IP address family has nothing to resolve and
            # nothing to connect to. Do not trigger a superfluous DNS lookup.
            return DiagCmkAgentResult(
                1,
                f"Host {host_name} has no IP address family configured",
            )
        try:
            resolved_address = ip_lookup.cached_dns_lookup(
                hostname=host_name,
                family=address_family_config(family),
                force_file_cache_renewal=False,
                debug=state.debug,
            )
        except Exception:
            return DiagCmkAgentResult(
                1,
                "Cannot resolve host name %s into IP address" % host_name,
            )

        if resolved_address is None:
            return DiagCmkAgentResult(  # type: ignore[unreachable]
                1,
                "Cannot resolve host name %s into IP address" % host_name,
            )

        ipaddress = resolved_address

    tls_config = TLSConfig(
        cas_dir=Path(cmk.utils.paths.agent_cas_dir),
        ca_store=Path(cmk.utils.paths.agent_cert_store),
        site_crt=Path(cmk.utils.paths.site_cert_file),
    )

    exit_state, output = 0, ""
    raw_data = (
        PlainFetcherTrigger(omd_root=omd_root)
        .get_raw_data(
            file_cache=NoCache(),
            fetcher=TCPFetcher(
                family=socket.AddressFamily.AF_INET,
                address=(ipaddress, int(diag_cmk_agent_input.agent_port)),
                timeout=float(diag_cmk_agent_input.timeout),
                host_name=host_name,
                encryption_handling=agent_protocol.TCPEncryptionHandling.ANY_AND_PLAIN,
                uuid_file=cmk.utils.paths.uuid_lookup_dir / host_name,
                pre_shared_secret=None,
                tls_config=tls_config,
            ),
            mode=Mode.CHECKING,
            secrets=ActivatedSecrets(),  # not used anyway.
            debug=state.debug,
        )
        .raw_data
    )

    if raw_data.is_ok():
        output += ensure_str_with_fallback(
            raw_data.ok,
            encoding="utf-8",
            fallback="latin-1",
        )
    else:
        exit_state = 1
        output += str(raw_data.error)

    # TODO do we need the output?
    return DiagCmkAgentResult(exit_state, output)


def _automation_diag_snmp(
    state: CommonState,
    args: list[str],  # noqa: ARG001
) -> DiagSnmpResult:
    diag_input = DiagSnmpInput.deserialize(sys.stdin.read())
    loading_result = state.loading_result
    ip_address = diag_input.ip_address

    if not ip_address:
        # Use the hostname directly and let the SNMP library resolve it.
        # This avoids issues with stale DNS caches for new/unconfigured hosts.
        ip_address = diag_input.host_name

    # Build credentials from input
    credentials: SNMPCredentials
    if diag_input.snmpv3_use is not None:
        if diag_input.snmpv3_use == "authPriv":
            credentials = (
                diag_input.snmpv3_use,
                diag_input.snmpv3_auth_proto or "",
                diag_input.snmpv3_security_name or "",
                diag_input.snmpv3_security_password or "",
                diag_input.snmpv3_privacy_proto or "",
                diag_input.snmpv3_privacy_password or "",
            )
        elif diag_input.snmpv3_use == "authNoPriv":
            credentials = (
                diag_input.snmpv3_use,
                diag_input.snmpv3_auth_proto or "",
                diag_input.snmpv3_security_name or "",
                diag_input.snmpv3_security_password or "",
            )
        else:
            # noAuthNoPriv
            credentials = (
                diag_input.snmpv3_use,
                diag_input.snmpv3_security_name or "",
            )
    elif diag_input.snmp_community:
        credentials = diag_input.snmp_community
    else:
        credentials = loading_result.loaded_config.snmp_default_community

    # Determine SNMP version
    if diag_input.snmpv3_use is not None:
        snmp_version = SNMPVersion.V3
        bulkwalk_enabled = True
    elif diag_input.snmp_version == "snmp-v1":
        snmp_version = SNMPVersion.V1
        bulkwalk_enabled = False
    else:
        snmp_version = SNMPVersion.V2C
        bulkwalk_enabled = True

    is_ipv6 = ":" in ip_address if ip_address else diag_input.address_family == "ip-v6-only"

    snmp_config = SNMPHostConfig(
        is_ipv6_primary=is_ipv6,
        hostname=diag_input.host_name,
        ipaddress=ip_address,
        credentials=credentials,
        port=diag_input.port,
        snmp_version=snmp_version,
        bulkwalk_enabled=bulkwalk_enabled,
        bulk_walk_size_of=10,
        timing={
            "timeout": diag_input.timeout,
            "retries": diag_input.retries,
        },
        oid_range_limits={},
        snmpv3_contexts=[],
        character_encoding=None,
        # Test the backend the host is configured with. Hosts that are not configured
        # (yet) get the default backend, there are no rules matching them.
        snmp_backend=loading_result.config_cache.get_snmp_backend(diag_input.host_name),
        stored_walk_path=cmk.utils.paths.snmpwalks_dir,
    )

    # Clear cached SNMP sessions so that changed port/version/timing are respected.
    # The inline SNMP session cache key does not include these parameters.
    cmk.ccc.cleanup.cleanup_globals()

    try:
        data = get_snmp_table(
            section_name=None,
            tree=BackendSNMPTree(
                base=".1.3.6.1.2.1.1",
                oids=[BackendOIDSpec(c, "string", False) for c in "1456"],
            ),
            walk_cache={},
            backend=make_snmp_backend(snmp_config),
        )
    except Exception as e:
        if state.debug:
            raise
        # The inline SNMP library reports "after N tries" but the UI exposes "retries"
        # (which is tries - 1). Rewrite the message to match.
        msg = str(e)
        match = re.search(r"after (\d+) tries", msg)
        if match:
            retries = int(match.group(1)) - 1
            msg = msg.replace(
                match.group(0),
                f"after {retries} {'retry' if retries == 1 else 'retries'}",
            )
        return DiagSnmpResult(1, msg)

    if data:
        if len(data[0]) != 4:
            return DiagSnmpResult(1, "Invalid SNMP response")
        return DiagSnmpResult(
            0,
            "sysDescr:\t%s\nsysContact:\t%s\nsysName:\t%s\nsysLocation:\t%s\n" % tuple(data[0]),
        )

    return DiagSnmpResult(1, "Got empty SNMP response")


class AutomationDiagHost:
    def execute(
        self,
        state: CommonState,
        args: list[str],
    ) -> DiagHostResult:
        host_name = HostName(args[0])
        test, ipaddress, snmp_community = args[1:4]
        ipaddress = HostAddress(ipaddress)
        agent_port, snmp_timeout, snmp_retries = map(int, args[4:7])

        env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)
        with env.ruleset_matcher.ruleset_optimizer.processed_hosts({host_name}):
            ip_address_of_bare = ip_lookup.make_lookup_ip_address(env.ip_lookup_config)

            # In 1.5 the tcp connect timeout has been added. The automation may
            # be called from a remote site with an older version. For this reason
            # we need to deal with the old args.
            if len(args) == 14:
                tcp_connect_timeout = None
                cmd = args[7]
            else:
                tcp_connect_timeout = float(args[7])
                cmd = args[8]

            snmpv3_use = None
            snmpv3_auth_proto = None
            snmpv3_security_name = None
            snmpv3_security_password = None
            snmpv3_privacy_proto = None
            snmpv3_privacy_password = None

            if len(args) > 9:
                snmpv3_use = args[9]
                if snmpv3_use in ["authNoPriv", "authPriv"]:
                    snmpv3_auth_proto, snmpv3_security_name, snmpv3_security_password = args[10:13]
                else:
                    snmpv3_security_name = args[11]
                if snmpv3_use == "authPriv":
                    snmpv3_privacy_proto, snmpv3_privacy_password = args[13:15]

            # No caching option over commandline here.
            file_cache_options = FileCacheOptions()

            ip_family = env.ip_lookup_config.default_address_family(host_name)

            if not ipaddress:
                if env.ip_lookup_config.ip_stack_config(host_name) is ip_lookup.IPStackConfig.NO_IP:
                    raise MKGeneralException("Host is configured as No-IP host: %s" % host_name)
                try:
                    ipaddress = ip_address_of_bare(host_name, ip_family)
                except Exception:
                    raise MKGeneralException(
                        "Cannot resolve host name %s into IP address" % host_name
                    )

            try:
                if test == "ping":
                    return DiagHostResult(*self._execute_ping(ipaddress, ip_family))

                if test == "agent":
                    return DiagHostResult(
                        *self._execute_agent(
                            state.app,
                            env.hosts_config,
                            env.loaded_config,
                            env.config_cache,
                            env.host_tags,
                            env.label_manager,
                            env.passive_service_name_config,
                            env.service_configurer,
                            env.plugins,
                            host_name,
                            ipaddress,
                            agent_port=agent_port,
                            cmd=cmd,
                            tcp_connect_timeout=tcp_connect_timeout,
                            file_cache_options=file_cache_options,
                            # This is needed because we might need more than just the primary IP address
                            # Also: This class might write to console. The de-serializer of the automation call will
                            # not be able to handle this I think? At best it will ignore it. We should fix this.
                            ip_address_of=env.ip_address_of(on_failure=IPLookupFailureMode.HANDLE),
                            debug=state.debug,
                        )
                    )

                if test == "traceroute":
                    return DiagHostResult(*self._execute_traceroute(ipaddress, ip_family))

                if test.startswith("snmp"):
                    if env.loaded_config.simulation_mode:
                        raise FetcherError(
                            "Simulation mode enabled. Not trying to contact snmp datasource"
                        )
                    return DiagHostResult(
                        *self._execute_snmp(
                            env.config_cache,
                            test,
                            env.config_cache.make_snmp_config(
                                host_name,
                                ip_family,
                                ipaddress,
                                SourceType.HOST,
                                backend_override=None,
                            ),
                            host_name,
                            ipaddress,
                            snmp_community,
                            snmp_timeout,
                            snmp_retries,
                            snmpv3_use,
                            snmpv3_auth_proto,
                            snmpv3_security_name,
                            snmpv3_security_password,
                            snmpv3_privacy_proto,
                            snmpv3_privacy_password,
                            env.loaded_config.snmp_default_community,
                            env.loaded_config.explicit_snmp_communities,
                        )
                    )

                return DiagHostResult(
                    1,
                    "Command not implemented",
                )

            except Exception as e:
                if state.debug:
                    raise
                return DiagHostResult(
                    1,
                    str(e),
                )

    def _execute_ping(
        self,
        ipaddress: str,
        ip_family: Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6],
    ) -> tuple[int, str]:
        return ping_target(["ping6" if ip_family is socket.AF_INET6 else "ping"], ipaddress)

    def _execute_agent(
        self,
        app: CheckmkBaseApp,
        hosts_config: Hosts,
        loaded_config: BaseConfig,
        config_cache: config.ConfigCache,
        host_tags: HostTags,
        label_manager: LabelManager,
        service_name_config: PassiveServiceNameConfig,
        service_configurer: ServiceConfigurer,
        plugins: AgentBasedPlugins,
        host_name: HostName,
        ipaddress: HostAddress,
        *,
        agent_port: int,
        cmd: str,
        tcp_connect_timeout: float | None,
        file_cache_options: FileCacheOptions,
        ip_address_of: ip_lookup.IPLookup,
        debug: bool,
    ) -> tuple[int, str]:
        if host_name in hosts_config.clusters:
            return 0, ""  # I think we never even call this for cluster hosts?

        ip_lookup_config = config_cache.ip_lookup_config()
        ip_family = ip_lookup_config.default_address_family(host_name)
        check_interval = config_cache.check_mk_check_interval(host_name)
        tls_config = TLSConfig(
            cas_dir=Path(cmk.utils.paths.agent_cas_dir),
            ca_store=Path(cmk.utils.paths.agent_cert_store),
            site_crt=Path(cmk.utils.paths.site_cert_file),
        )

        state, output = 0, ""
        host_labels = label_manager.labels_of_host(host_name)
        host_relay_id = config.get_relay_id(host_labels)
        site_secrets_path = cmk.utils.password_store.pending_secrets_path_site()
        secrets_config = (
            AdHocSecrets(
                path=cmk.utils.password_store.generate_ad_hoc_secrets_path(
                    cmk.utils.paths.relative_tmp_dir
                ),
                secrets=config_cache.collect_passwords([host_name]),
            )
            if host_relay_id
            else StoredSecrets(
                path=site_secrets_path,
                secrets=load_secrets_file(site_secrets_path),
            )
        )

        trigger = app.make_fetcher_trigger(host_relay_id, cmk.utils.paths.trusted_ca_file)
        for source in SourceBuilder(
            plugins,
            host_name,
            ip_family,
            ipaddress,
            ip_lookup_config.ip_stack_config(host_name),
            source_config=config_cache.make_source_config(
                service_configurer,
                ip_address_of,
                service_name_config,
                config.EnforcedServicesTable(
                    BundledHostRulesetMatcher(
                        loaded_config.static_checks,
                        config_cache.ruleset_matcher,
                        config_cache.label_manager.labels_of_host,
                    ),
                    service_name_config,
                    plugins.check_plugins,
                    config_cache.label_manager.labels_of_service,
                ),
                SNMPFetcherConfig(
                    on_error=OnError.RAISE,
                    missing_sys_description=config_cache.missing_sys_description,
                    selected_sections=NoSelectedSNMPSections(),
                    backend_override=None,
                    base_path=cmk.utils.paths.omd_root,
                    relative_stored_walk_path=cmk.utils.paths.relative_snmpwalks_dir,
                    relative_walk_cache_path=cmk.utils.paths.relative_walk_cache_dir,
                    caching_config=make_parsed_snmp_fetch_intervals_config(
                        loaded_config,
                        config_cache.ruleset_matcher,
                        config_cache.label_manager.labels_of_host,
                    ),
                    relative_section_cache_path=cmk.utils.paths.relative_snmp_section_cache_dir,
                    debug=debug,
                ),
            ),
            simulation_mode=loaded_config.simulation_mode,
            file_cache_options=file_cache_options,
            file_cache_max_age=MaxAge(
                checking=loaded_config.check_max_cachefile_age,
                discovery=1.5 * check_interval,
                inventory=1.5 * check_interval,
            ),
            snmp_backend=config_cache.get_snmp_backend(host_name),
            file_cache_path_base=cmk.utils.paths.omd_root,
            file_cache_path_relative=cmk.utils.paths.relative_data_source_cache_dir,
            tcp_cache_path_relative=cmk.utils.paths.relative_tcp_cache_dir,
            tls_config=tls_config,
            computed_datasources=config_cache.computed_datasources(host_name),
            datasource_programs=config_cache.datasource_programs(host_name),
            tag_list=host_tags.tag_list(host_name),
            management_ip=make_lookup_mgmt_board_ip_address(ip_lookup_config)(
                host_name, ip_lookup_config.default_address_family(host_name)
            ),
            management_protocol=config_cache.management_protocol(host_name),
            special_agent_command_lines=config_cache.special_agent_command_lines(
                host_name,
                ip_family,
                ipaddress,
                secrets_config=secrets_config,
                ip_address_of=ip_address_of,
                executable_finder=ExecutableFinder(
                    # NOTE: we can't ignore these, they're an API promise.
                    cmk.utils.paths.local_special_agents_dir,
                    cmk.utils.paths.special_agents_dir,
                    prefix_map=(
                        () if host_relay_id is None else ((cmk.utils.paths.omd_root, Path()),)
                    ),
                ),
                for_relay=host_relay_id is not None,
            ),
            is_pull_host=config_cache.is_pull_host(host_name),
            check_mk_check_interval=config_cache.check_mk_check_interval(host_name),
            metrics_association=config_cache.metrics_association(host_name),
            omd_root=cmk.utils.paths.omd_root,
        ).sources:
            source_info = source.source_info()
            if source_info.fetcher_type is FetcherType.SNMP:
                continue

            fetcher = source.fetcher()
            if source_info.fetcher_type is FetcherType.PROGRAM and cmd:
                assert isinstance(fetcher, ProgramFetcher)
                fetcher = ProgramFetcher(
                    cmdline=config_cache.translate_fetcher_commandline(
                        host_name, ip_family, ipaddress, cmd, ip_address_of
                    ),
                    stdin=fetcher.stdin,
                    is_cmc=fetcher.is_cmc,
                )
            elif source_info.fetcher_type is FetcherType.TCP:
                assert isinstance(fetcher, TCPFetcher)
                port = agent_port or fetcher.address[1]
                timeout = tcp_connect_timeout or fetcher.timeout
                fetcher = TCPFetcher(
                    family=fetcher.family,
                    address=(fetcher.address[0], port),
                    timeout=timeout,
                    host_name=fetcher.host_name,
                    encryption_handling=fetcher.encryption_handling,
                    uuid_file=cmk.utils.paths.uuid_lookup_dir / fetcher.host_name,
                    pre_shared_secret=fetcher.pre_shared_secret,
                    tls_config=tls_config,
                )

            raw_data = trigger.get_raw_data(
                source.file_cache(
                    simulation=loaded_config.simulation_mode,
                    file_cache_options=file_cache_options,
                ),
                fetcher,
                Mode.CHECKING,
                secrets_config,
                debug=debug,
            ).raw_data
            if raw_data.is_ok():
                # We really receive a byte string here. The agent sections
                # may have different encodings and are normally decoded one
                # by one (AgentChecker._parse_host_section).  For the
                # moment we use UTF-8 with fallback to latin-1 by default,
                # similar to the AgentChecker, but we do not
                # respect the ecoding options of sections.
                # If this is a problem, we would have to apply parse and
                # decode logic and unparse the decoded output again.
                output += ensure_str_with_fallback(
                    raw_data.ok,
                    encoding="utf-8",
                    fallback="latin-1",
                )
            else:
                state = 1
                output += str(raw_data.error)

        return state, output

    def _execute_traceroute(
        self,
        ipaddress: str,
        ip_family: Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6],
    ) -> tuple[int, str]:
        family_flag = "-6" if ip_family is socket.AF_INET6 else "-4"
        try:
            completed_process = subprocess.run(
                ["traceroute", family_flag, "-n", ipaddress],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8",
                check=False,
            )
        except FileNotFoundError:
            return 1, "Cannot find binary <tt>traceroute</tt>."
        return completed_process.returncode, completed_process.stdout

    def _execute_snmp(
        self,
        config_cache: config.ConfigCache,
        test: str,
        snmp_config: SNMPHostConfig,
        hostname: HostName,
        ipaddress: HostAddress,
        snmp_community: str,
        snmp_timeout: int,
        snmp_retries: int,
        snmpv3_use: str | None,
        snmpv3_auth_proto: str | None,
        snmpv3_security_name: str | None,
        snmpv3_security_password: str | None,
        snmpv3_privacy_proto: str | None,
        snmpv3_privacy_password: str | None,
        default_snmp_community: str,
        explicit_snmp_communities: Mapping[HostName | HostAddress, object],
    ) -> tuple[int, str]:
        # SNMPv3 tuples
        # ('noAuthNoPriv', "username")
        # ('authNoPriv', 'md5', '11111111', '22222222')
        # ('authPriv', 'md5', '11111111', '22222222', 'DES', '33333333')

        if test == "snmpv3":
            credentials: SNMPCredentials = snmp_config.credentials

            if snmpv3_use in ["authNoPriv", "authPriv"]:
                if (
                    not isinstance(snmpv3_auth_proto, str)
                    or not isinstance(snmpv3_security_name, str)
                    or not isinstance(snmpv3_security_password, str)
                ):
                    raise TypeError
                if snmpv3_use == "authPriv":
                    if not isinstance(snmpv3_privacy_proto, str) or not isinstance(
                        snmpv3_privacy_password, str
                    ):
                        raise TypeError
                    credentials = (
                        snmpv3_use,
                        snmpv3_auth_proto,
                        snmpv3_security_name,
                        snmpv3_security_password,
                        snmpv3_privacy_proto,
                        snmpv3_privacy_password,
                    )
                else:
                    credentials = (
                        snmpv3_use,
                        snmpv3_auth_proto,
                        snmpv3_security_name,
                        snmpv3_security_password,
                    )
            elif snmpv3_use is not None and snmpv3_use != "":
                if not isinstance(snmpv3_security_name, str):
                    raise TypeError
                credentials = (snmpv3_use, snmpv3_security_name)
            else:
                if not isinstance(credentials, str):
                    raise TypeError
                credentials = ("noAuthNoPriv", credentials)
        else:
            credentials = snmp_community or (
                snmp_config.credentials
                if isinstance(snmp_config.credentials, str)
                else default_snmp_community
            )

        # Determine SNMPv2/v3 community
        if hostname not in explicit_snmp_communities:
            cred = config_cache.snmp_credentials_of_version(
                hostname, snmp_version=3 if test == "snmpv3" else 2
            )
            if cred is not None:
                credentials = cred

        # SNMP versions
        match test:
            case "snmpv1":
                snmp_version = SNMPVersion.V1
                bulkwalk_enabled = False  # not implemented in v1 anyway
            case "snmpv2":
                snmp_version = SNMPVersion.V2C
                bulkwalk_enabled = True
            case "snmpv2_nobulk":
                snmp_version = SNMPVersion.V2C
                bulkwalk_enabled = False
            case "snmpv3":
                snmp_version = SNMPVersion.V3
                bulkwalk_enabled = True
            case other:
                return 1, f"SNMP command {other!r} not implemented"

        # TODO: What about SNMP management boards?
        # TODO: `get_snmp_table()` with some cache handling
        #       is what the SNMPFetcher already does.  Work on reducing
        #       code duplication.
        snmp_config = SNMPHostConfig(
            is_ipv6_primary=snmp_config.is_ipv6_primary,
            hostname=hostname,
            ipaddress=ipaddress,
            credentials=credentials,
            port=snmp_config.port,
            snmp_version=snmp_version,
            bulkwalk_enabled=bulkwalk_enabled,
            bulk_walk_size_of=snmp_config.bulk_walk_size_of,
            timing={
                "timeout": snmp_timeout,
                "retries": snmp_retries,
            },
            oid_range_limits=snmp_config.oid_range_limits,
            snmpv3_contexts=snmp_config.snmpv3_contexts,
            character_encoding=snmp_config.character_encoding,
            snmp_backend=snmp_config.snmp_backend,
            stored_walk_path=cmk.utils.paths.snmpwalks_dir,
        )

        data = get_snmp_table(
            section_name=None,
            tree=BackendSNMPTree(
                base=".1.3.6.1.2.1.1",
                oids=[BackendOIDSpec(c, "string", False) for c in "1456"],
            ),
            walk_cache={},
            backend=make_snmp_backend(snmp_config),
        )

        if data:
            return 0, "sysDescr:\t%s\nsysContact:\t%s\nsysName:\t%s\nsysLocation:\t%s\n" % tuple(
                data[0]
            )

        return 1, "Got empty SNMP response"


# The task timeout is the relay's execution budget: it becomes the checkhelper's
# alarm and only starts once the relay dequeues the task. The site's wait starts
# at submit and also covers transport, queueing and poll granularity, so it needs
# this margin on top - otherwise the site always gives up first and the relay's
# own timeout result, the one that says why the check failed, is never read.
_RELAY_RESULT_GRACE = 10.0


def _relay_wait_timeout(task: AdHocActiveCheckTask) -> float:
    """How long the site waits for a relay to answer an ad-hoc active check."""
    return task.timeout + _RELAY_RESULT_GRACE


class AutomationActiveCheck:
    def execute(
        self,
        state: CommonState,
        args: list[str],
    ) -> ActiveCheckResult:
        host_name = HostName(args[0])
        plugin, item = args[1:]

        env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)
        ip_family = env.ip_lookup_config.default_address_family(host_name)
        core_objects_config = config.CoreObjectsConfig(
            env.loaded_config, env.ruleset_matcher, env.label_manager
        )

        with env.ruleset_matcher.ruleset_optimizer.processed_hosts({host_name}):
            # Maybe we add some meaningfull error handling here someday?
            # This reflects the effetive behavior when the error handler was inroduced.
            ip_address_of = ip_lookup.ConfiguredIPLookup(
                ip_lookup.make_lookup_ip_address(env.ip_lookup_config),
                allow_empty=env.hosts_config.clusters,
                error_handler=lambda *a, **kw: None,  # noqa: ARG005
            )

            if plugin == "custom":
                for entry in env.config_cache.custom_checks(host_name):
                    if entry["service_description"] != item:
                        continue

                    command_line = self._replace_macros(
                        host_name,
                        ip_family,
                        entry["service_description"],
                        entry.get("command_line", ""),
                        ip_address_of,
                        discovered_labels={},
                        config_cache=env.config_cache,
                        core_objects_config=core_objects_config,
                        debug=state.debug,
                    )
                    if command_line:
                        cmd = autodetect_plugin(command_line)
                        return ActiveCheckResult(
                            *self._execute_check_plugin(cmd, debug=state.debug)
                        )

                    return ActiveCheckResult(
                        -1,
                        "Passive check - cannot be executed",
                    )

            host_attrs = env.config_cache.get_host_attributes(host_name, ip_family, ip_address_of)

            relay_id = config.get_relay_id(env.label_manager.labels_of_host(host_name))
            # The relay that runs the check; None when the site runs it.
            executing_relay = relay_id if plugin not in SITE_SIDE_ONLY_ACTIVE_CHECKS else None
            # A check run from here uses what Setup holds right now. A relay has none of
            # it, so its task ships the CAs and this host's passwords, as an ad-hoc fetch
            # does: the command refers to a per-run store the relay writes below its tmp dir.
            secrets_config: AdHocSecrets | StoredSecrets = (
                AdHocSecrets(
                    path=cmk.utils.password_store.generate_ad_hoc_secrets_path(
                        cmk.utils.paths.relative_tmp_dir
                    ),
                    secrets=env.config_cache.collect_passwords([host_name]),
                )
                if executing_relay is not None
                else StoredSecrets(
                    path=(p := cmk.utils.password_store.pending_secrets_path_site()),
                    secrets=load_secrets_file(p),
                )
            )
            try:
                for service_data in env.config_cache.active_check_services(
                    host_name,
                    env.ip_lookup_config.ip_stack_config(host_name),
                    ip_family,
                    host_attrs,
                    FinalServiceNameConfig(
                        env.ruleset_matcher,
                        illegal_chars=env.loaded_config.cmc_illegal_chars
                        if env.loaded_config.monitoring_core == "cmc"
                        else env.loaded_config.nagios_illegal_chars,
                        translations=env.loaded_config.service_description_translation,
                    ),
                    ip_address_of,
                    secrets_config=secrets_config,
                    single_plugin=plugin,
                    for_relay=relay_id is not None,
                    raise_on_unsupported=relay_id is not None,
                ):
                    if service_data.description != item:
                        continue

                    command_line = self._replace_service_macros(
                        host_name,
                        service_data.description,
                        env.label_manager.labels_of_service(
                            host_name, service_data.description, {}
                        ),
                        " ".join(service_data.command),
                        core_objects_config=core_objects_config,
                    )
                    if executing_relay is not None:
                        assert isinstance(secrets_config, AdHocSecrets)
                        return ActiveCheckResult(
                            *self._execute_check_plugin_on_relay(
                                executing_relay,
                                host_name,
                                command_line,
                                site_stores=AdHocSiteStores(
                                    ca_bundle=env.trusted_ca_path(
                                        config_source=ConfigSource.PENDING
                                    ).read_text(),
                                    passwords=_ad_hoc_password_store(secrets_config),
                                ),
                                debug=state.debug,
                            )
                        )
                    return ActiveCheckResult(
                        *self._execute_check_plugin(command_line, debug=state.debug)
                    )
            except NotSupportedError:
                return ActiveCheckResult(
                    3, f"UNKNOWN - Active check {plugin!r} is not supported on relays"
                )

            return ActiveCheckResult(
                None,
                "Failed to compute check result",
            )

    # Simulate replacing some of the more important macros of host and service. We
    # cannot use dynamic macros, of course. Note: this will not work
    # without OMD, since we do not know the value of $USER1$ and $USER2$
    # here. We could read the Nagios resource.cfg file, but we do not
    # know for sure the place of that either.
    def _replace_macros(
        self,
        hostname: HostName,
        ip_family: Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6],
        service_desc: str,
        commandline: str,
        ip_address_of: ip_lookup.IPLookup,
        discovered_labels: Mapping[str, str],
        config_cache: config.ConfigCache,
        core_objects_config: config.CoreObjectsConfig,
        debug: bool,
    ) -> str:
        macros = config.ConfigCache.get_host_macros_from_attributes(
            hostname, config_cache.get_host_attributes(hostname, ip_family, ip_address_of)
        )

        service_attrs = get_service_attributes(
            core_objects_config,
            hostname,
            service_desc,
            config_cache.label_manager.labels_of_service(hostname, service_desc, discovered_labels),
        )
        macros.update(config.ConfigCache.get_service_macros_from_attributes(service_attrs))
        macros.update(
            config.load_resource_cfg_macros(
                cmk.utils.paths.nagios_resource_cfg,
                None if debug else lambda x: None,  # noqa: ARG005
            )
        )

        return replace_macros_in_str(commandline, {k: f"{v}" for k, v in macros.items()})

    def _replace_service_macros(
        self,
        host_name: HostName,
        service_name: ServiceName,
        service_labels: Mapping[str, str],
        commandline: str,
        core_objects_config: config.CoreObjectsConfig,
    ) -> str:
        service_attrs = get_service_attributes(
            core_objects_config, host_name, service_name, service_labels
        )
        service_macros = config.ConfigCache.get_service_macros_from_attributes(service_attrs)

        return replace_macros_in_str(commandline, {k: f"{v}" for k, v in service_macros.items()})

    def _execute_check_plugin(
        self, commandline: str, *, debug: bool
    ) -> tuple[ServiceState, ServiceDetails]:
        try:
            result = subprocess.run(
                shlex.split(commandline),
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )

            return normalize_active_check_result(result.returncode, result.stdout.decode())

        except Exception as e:
            if debug:
                raise
            return 3, "UNKNOWN - Cannot execute command: %s" % e

    def _execute_check_plugin_on_relay(
        self,
        relay_id: str,
        host: HostName,
        command_line: str,
        *,
        site_stores: AdHocSiteStores | None = None,
        debug: bool,
    ) -> tuple[ServiceState, ServiceDetails]:
        try:
            task_result = self._submit_to_relay(
                relay_id, host, command_line, site_stores=site_stores
            )
            if task_result.result_type is not ResultType.OK:
                return 3, f"UNKNOWN - relay execution failed: {task_result.describe_error()}"
        except ImportError:
            return 3, "UNKNOWN - relay client is not available on this site"
        except Exception as e:  # any relay failure -> explicit UNKNOWN
            if debug:
                raise
            return 3, f"UNKNOWN - relay execution failed: {e}"

        if task_result.payload is None:
            return 3, "UNKNOWN - relay returned no result"

        # The relay runs ad-hoc active checks using the checkhelper runner
        # We need to parse this payload to extract the actual active check result
        from cmk.check_helper_protocol import (  # type: ignore[import-not-found, unused-ignore]  # ruff: ignore[import-outside-top-level]
            CheckhelperFrame,
        )

        frame = CheckhelperFrame.parse(task_result.payload)
        return normalize_active_check_result(
            frame.exit_code, frame.raw_output
        )  # normalize the actual active check result

    def _submit_to_relay(
        self,
        relay_id: str,
        host: HostName,
        command: str,
        *,
        site_stores: AdHocSiteStores | None = None,
    ) -> TaskResult:
        from cmk.relay_fetcher_trigger.relay_client import (  # type: ignore[import-not-found, unused-ignore]  # ruff: ignore[import-outside-top-level]
            Client,
            ClientConfig,
        )

        omd_config = cmk.ccc.site.get_omd_config(cmk.utils.paths.omd_root)
        client = Client(
            ClientConfig(
                agent_receiver_port=int(omd_config["CONFIG_AGENT_RECEIVER_PORT"]),
                site_name=cmk.ccc.site.omd_site(),
                omd_root=cmk.utils.paths.omd_root,
            )
        )
        task = AdHocActiveCheckTask(host=host, command=command, site_stores=site_stores)
        return client.submit_and_wait_for_result(  # type: ignore[no-any-return, unused-ignore]
            relay_id, task, timeout=_relay_wait_timeout(task)
        )


def _ad_hoc_password_store(secrets: AdHocSecrets) -> AdHocPasswordStore:
    """The pending passwords as the store the relay writes for the check."""
    return AdHocPasswordStore(
        path=str(secrets.path),
        values={name: secret.reveal() for name, secret in secrets.secrets.items()},
    )


def _automation_update_passwords_merged_file(
    state: CommonState,
    args: list[str],  # noqa: ARG001
) -> UpdatePasswordsMergedFileResult:
    loading_result = state.loading_result
    cmk.utils.password_store.save(
        {k: s.reveal() for k, s in loading_result.config_cache.collect_passwords().items()},
        cmk.utils.password_store.pending_secrets_path_site(),
    )
    return UpdatePasswordsMergedFileResult()


def _automation_update_dns_cache(
    state: CommonState,
    args: list[str],  # noqa: ARG001
) -> UpdateDNSCacheResult:
    env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)

    return UpdateDNSCacheResult(
        *ip_lookup.update_dns_cache(
            hosts=(
                hn
                for hn in frozenset(
                    itertools.chain(env.hosts_config.hosts, env.hosts_config.clusters)
                )
                if env.config_cache.is_active(hn) and env.config_cache.is_online(hn)
            ),
            get_ip_stack_config=env.ip_lookup_config.ip_stack_config,
            lookup_ip_address=ip_lookup.make_lookup_ip_address(env.ip_lookup_config),
            debug=state.debug,
        )
    )


def _execute_snmp_walk(backend: SNMPBackend, *, debug: bool) -> tuple[bytes, str]:
    """Walk all OIDs for all configured SNMPv3 contexts.

    Returns (raw_data, error_output).
    """
    lines = []
    errors = []

    def on_error(walk_oid: OID, context: SNMPContext, e: Exception) -> None:
        if debug:
            raise e
        where = f"context '{context}'" if context else "default context"
        errors.append(f"OID '{walk_oid}', {where}: {e}\n")

    for walk_oid in oids_to_walk():
        for oid, value in walk_all_contexts_for_export(
            walk_oid, backend=backend, on_error=on_error
        ):
            lines.append(f"{oid} {value}\n".encode())
    return b"".join(lines), "".join(errors)


def _automation_get_agent_output(
    state: CommonState,
    args: list[str],
) -> GetAgentOutputResult:
    # Only honoured for agent sources: the SNMP branch always does a live walk,
    # as there is no cache holding a full walk.
    cached, args = _extract_directive("@cached", args)
    # Tolerate unknown trailing options, so newer callers don't break us.
    raw_host, ty, *_ = args
    hostname = HostName(raw_host)

    # TODO: This is inconsistent.
    # On one hand we are loading the penging config,
    # # on the other hand we are using the activated secrets.
    # It is not clear if this should be using the pending or the actice config.
    # If it is the active config (I think so), then we should just
    # read the latest fetcher config and run that fetcher.
    # Also clarify: Are we running any datasource, or just the (push/pull) agent fetcher?
    # Seems we are also running the special agents here.
    # For SNMP we are not getting the output we would get during checking, but a walk.

    # This loads the pending config:
    env = AutomationEnvironment.create(state.app, state.loading_result, debug=state.debug)
    hosts_config = env.hosts_config

    ip_stack_config = env.ip_lookup_config.ip_stack_config(hostname)
    ip_family = env.ip_lookup_config.default_address_family(hostname)
    ip_address_of_bare = ip_lookup.make_lookup_ip_address(env.ip_lookup_config)
    ip_address_of_with_fallback = env.ip_address_of(on_failure=IPLookupFailureMode.HANDLE)

    active_config_path = env.latest_config_path

    file_cache_options = FileCacheOptions(use_outdated=cached)

    host_labels = env.config_cache.label_manager.labels_of_host(hostname)
    relay_id = config.get_relay_id(host_labels)
    trigger = env.make_fetcher_trigger(relay_id, config_source=ConfigSource.ACTIVATED)

    success = True
    output = ""
    info = b""

    try:
        ipaddress = (
            None
            if ip_stack_config is ip_lookup.IPStackConfig.NO_IP
            else ip_address_of_bare(hostname, ip_family)
        )
        check_interval = env.config_cache.check_mk_check_interval(hostname)
        section_cache_path = var_dir
        tls_config = TLSConfig(
            cas_dir=Path(cmk.utils.paths.agent_cas_dir),
            ca_store=Path(cmk.utils.paths.agent_cert_store),
            site_crt=Path(cmk.utils.paths.site_cert_file),
        )

        if ty == "agent":
            if hostname in hosts_config.clusters:
                return GetAgentOutputResult(success, output, AgentRawData(info))

            active_secrets_path = cmk.utils.password_store.active_secrets_path_site(
                RELATIVE_PATH_SECRETS, active_config_path
            )
            secrets = (
                StoredSecrets(
                    path=active_secrets_path,
                    secrets=load_secrets_file(active_secrets_path),
                )
                if relay_id is None
                else AdHocSecrets(
                    path=cmk.utils.password_store.active_secrets_path_relay(active_config_path),
                    secrets=load_secrets_file(active_secrets_path),
                )
            )

            for source in SourceBuilder(
                env.plugins,
                hostname,
                ip_family,
                ipaddress,
                ip_stack_config,
                source_config=env.config_cache.make_source_config(
                    env.service_configurer,
                    ip_address_of_with_fallback,
                    env.passive_service_name_config,
                    # Enforced services are only needed for the SNMP fetcher, which is not used here.
                    # But how to guarantee this? - Let's pass the real deal just in case.
                    env.enforced_services_table,
                    snmp_fetcher_config=SNMPFetcherConfig(
                        on_error=OnError.RAISE,
                        missing_sys_description=env.config_cache.missing_sys_description,
                        selected_sections=NoSelectedSNMPSections(),
                        backend_override=None,
                        base_path=cmk.utils.paths.omd_root,
                        relative_stored_walk_path=cmk.utils.paths.relative_snmpwalks_dir,
                        relative_walk_cache_path=cmk.utils.paths.relative_walk_cache_dir,
                        relative_section_cache_path=cmk.utils.paths.relative_snmp_section_cache_dir,
                        caching_config=make_parsed_snmp_fetch_intervals_config(
                            env.loaded_config,
                            env.ruleset_matcher,
                            env.config_cache.label_manager.labels_of_host,
                        ),
                        debug=state.debug,
                    ),
                ),
                simulation_mode=env.loaded_config.simulation_mode,
                file_cache_options=file_cache_options,
                file_cache_max_age=MaxAge(
                    checking=env.loaded_config.check_max_cachefile_age,
                    discovery=1.5 * check_interval,
                    inventory=1.5 * check_interval,
                ),
                snmp_backend=env.config_cache.get_snmp_backend(hostname),
                file_cache_path_base=cmk.utils.paths.omd_root,
                file_cache_path_relative=cmk.utils.paths.relative_data_source_cache_dir,
                tcp_cache_path_relative=cmk.utils.paths.relative_tcp_cache_dir,
                tls_config=tls_config,
                computed_datasources=env.config_cache.computed_datasources(hostname),
                datasource_programs=env.config_cache.datasource_programs(hostname),
                tag_list=env.host_tags.tag_list(hostname),
                management_ip=make_lookup_mgmt_board_ip_address(env.ip_lookup_config)(
                    hostname, ip_family
                ),
                management_protocol=env.config_cache.management_protocol(hostname),
                special_agent_command_lines=env.config_cache.special_agent_command_lines(
                    hostname,
                    ip_family,
                    ipaddress,
                    secrets_config=secrets,
                    ip_address_of=ip_address_of_with_fallback,
                    executable_finder=ExecutableFinder(
                        # NOTE: we can't ignore these, they're an API promise.
                        cmk.utils.paths.local_special_agents_dir,
                        cmk.utils.paths.special_agents_dir,
                        prefix_map=(
                            () if relay_id is None else ((cmk.utils.paths.omd_root, Path()),)
                        ),
                    ),
                    for_relay=relay_id is not None,
                ),
                is_pull_host=env.config_cache.is_pull_host(hostname),
                check_mk_check_interval=env.config_cache.check_mk_check_interval(hostname),
                metrics_association=env.config_cache.metrics_association(hostname),
                omd_root=cmk.utils.paths.omd_root,
            ).sources:
                source_info = source.source_info()
                if source_info.fetcher_type is FetcherType.SNMP:
                    continue

                raw_data = trigger.get_raw_data(
                    source.file_cache(
                        simulation=env.loaded_config.simulation_mode,
                        file_cache_options=file_cache_options,
                    ),
                    source.fetcher(),
                    Mode.CHECKING,
                    secrets=secrets,
                    debug=state.debug,
                ).raw_data
                host_sections = parse_raw_data(
                    make_parser(
                        config.make_parser_config(
                            env.loaded_config,
                            env.ruleset_matcher,
                            env.label_manager,
                            ip_address_of=env.config_cache.primary_ip_address_of,
                        ),
                        source_info.hostname,
                        source_info.ipaddress,
                        source_info.fetcher_type,
                        cached_at=None,
                        omd_root=cmk.utils.paths.omd_root,
                        persisted_section_dir=SectionStore.make_persisted_section_dir(
                            source_info.hostname,
                            ident=source_info.ident,
                            section_cache_path=section_cache_path,
                        ),
                        keep_outdated=file_cache_options.keep_outdated,
                        debug=state.debug,
                    ),
                    raw_data,
                    selection=NO_SELECTION,
                )
                source_results = summarize(
                    host_sections,
                    config=env.config_cache.summary_config(hostname, source_info.ident),
                    fetcher_type=source_info.fetcher_type,
                )
                if any(r.state not in (0, 1) for r in source_results):
                    success = False
                if any(r.state != 0 for r in source_results):
                    # Optionally show errors of problematic data sources
                    output += (
                        f"[{source_info.ident}] {', '.join(r.summary for r in source_results)}\n"
                    )
                if source_info.fetcher_type is FetcherType.PIGGYBACK:
                    # The PiggybackFetcher returns empty data by design.
                    # The actual piggyback data is read from disk by the
                    # PiggybackParser, so we need to read it directly here.
                    for address in (hostname, ipaddress) if ipaddress else (hostname,):
                        for msg in get_piggyback_messages_for(address, cmk.utils.paths.omd_root):
                            info += msg.raw_data
                else:
                    assert raw_data.ok is not None
                    info += raw_data.ok
        else:
            if not ipaddress:
                raise MKGeneralException("Failed to gather IP address of %s" % hostname)
            snmp_config = env.config_cache.make_snmp_config(
                hostname, ip_family, ipaddress, SourceType.HOST, backend_override=None
            )
            backend = make_snmp_backend(snmp_config, use_cache=False)

            info, walk_errors = _execute_snmp_walk(backend, debug=state.debug)
            if walk_errors:
                success = False
                output += walk_errors
    except Exception as e:
        if isinstance(e, HostNameValidationError):
            log_security_event(
                InputValidationFailureEvent(
                    summary="Host name rejected",
                    input_value=e.raw,
                    validation_entity="HostName",
                )
            )
        success = False
        output = f"Failed to fetch data from {hostname}: {e}\n"
        if state.debug:
            raise

    return GetAgentOutputResult(
        success,
        output,
        AgentRawData(info),
    )


def _automation_find_unknown_check_parameter_rule_sets(
    state: BaseConfigState,
    args: list[str],  # noqa: ARG001
) -> UnknownCheckParameterRuleSetsResult:
    plugins = load_all_plugins(raise_errors=state.debug)
    known_check_rule_sets = {
        str(plugin.check_ruleset_name)
        for plugin in plugins.check_plugins.values()
        if plugin.check_ruleset_name
    }
    return UnknownCheckParameterRuleSetsResult(
        [
            rule_set
            for rule_set in state.loaded_config.checkgroup_parameters
            if rule_set not in known_check_rule_sets
        ]
    )


automation_service_discovery = Automation(
    name=AutomationID("service-discovery"),
    state_factory=CommonState,
    handler=_automation_service_discovery,
    result=ServiceDiscoveryResult,
)
automation_special_agent_discovery_preview = Automation(
    name=AutomationID("special-agent-discovery-preview"),
    state_factory=CommonState,
    handler=_automation_special_agent_discovery_preview,
    result=SpecialAgentDiscoveryPreviewResult,
)
automation_service_discovery_preview = Automation(
    name=AutomationID("service-discovery-preview"),
    state_factory=CommonState,
    handler=_automation_discovery_preview,
    result=ServiceDiscoveryPreviewResult,
)
automation_autodiscovery = Automation(
    name=AutomationID("autodiscovery"),
    state_factory=CommonState,
    handler=_automation_autodiscovery,
    result=AutodiscoveryResult,
)
automation_set_autochecks_v2 = Automation(
    name=AutomationID("set-autochecks-v2"),
    state_factory=CommonState,
    handler=_automation_set_autochecks_v2,
    result=SetAutochecksV2Result,
)
automation_update_host_labels = Automation(
    name=AutomationID("update-host-labels"),
    state_factory=CommonState,
    handler=_automation_update_host_labels,
    result=UpdateHostLabelsResult,
)
automation_rename_hosts = Automation(
    name=AutomationID("rename-hosts"),
    state_factory=CommonState,
    handler=AutomationRenameHosts().execute,
    result=RenameHostsResult,
)
automation_get_services_labels = Automation(
    name=AutomationID("get-services-labels"),
    state_factory=CommonState,
    handler=_automation_get_service_labels,
    result=GetServicesLabelsResult,
)
automation_get_service_name = Automation(
    name=AutomationID("get-service-name"),
    state_factory=CommonState,
    handler=_automation_get_service_name,
    result=GetServiceNameResult,
)
automation_analyse_service = Automation(
    name=AutomationID("analyse-service"),
    state_factory=CommonState,
    handler=AutomationAnalyseServices().execute,
    result=AnalyseServiceResult,
)
automation_analyse_host = Automation(
    name=AutomationID("analyse-host"),
    state_factory=CommonState,
    handler=_automation_analyse_host,
    result=AnalyseHostResult,
)
automation_analyze_host_rulesets = Automation(
    name=AutomationID("analyze-host-rulesets"),
    state_factory=CommonState,
    handler=_automation_analyze_host_rulesets,
    result=AnalyzeHostRulesetsResult,
)
automation_analyze_service_rule_matches = Automation(
    name=AutomationID("analyze-service-rule-matches"),
    state_factory=CommonState,
    handler=_automation_analyze_service_rule_matches,
    result=AnalyzeServiceRuleMatchesResult,
)
automation_analyze_host_rule_effectiveness = Automation(
    name=AutomationID("analyze-host-rule-effectiveness"),
    state_factory=CommonState,
    handler=_automation_analyze_host_rule_effectiveness,
    result=AnalyzeHostRuleEffectivenessResult,
)
automation_analyze_host_rule_matching_hosts = Automation(
    name=AutomationID("analyze-host-rule-matching-hosts"),
    state_factory=CommonState,
    handler=_automation_analyze_host_rule_matching_hosts,
    result=AnalyzeHostRuleMatchingHostsResult,
)
automation_analyze_host_rulesets_ineffective_rules = Automation(
    name=AutomationID("analyze-host-rulesets-ineffective-rules"),
    state_factory=CommonState,
    handler=_automation_analyze_host_rulesets_ineffective_rules_from_stdin,
    result=AnalyzeHostRulesetsIneffectiveRulesResult,
)
automation_delete_hosts = Automation(
    name=AutomationID("delete-hosts"),
    state_factory=NoState,
    handler=AutomationDeleteHosts().execute,
    result=DeleteHostsResult,
)
automation_delete_hosts_known_remote = Automation(
    name=AutomationID("delete-hosts-known-remote"),
    state_factory=NoState,
    handler=AutomationDeleteHostsKnownRemote().execute,
    result=DeleteHostsKnownRemoteResult,
)
automation_restart = Automation(
    name=AutomationID("restart"),
    state_factory=CommonState,
    handler=AutomationRestart().execute,
    result=RestartResult,
)
automation_reload = Automation(
    name=AutomationID("reload"),
    state_factory=CommonState,
    handler=AutomationReload().execute,
    result=ReloadResult,
)
automation_get_configuration = Automation(
    name=AutomationID("get-configuration"),
    state_factory=NoState,
    handler=_automation_get_configuration,
    result=GetConfigurationResult,
)
automation_get_check_information = Automation(
    name=AutomationID("get-check-information"),
    state_factory=NoState,
    handler=_automation_get_check_information,
    result=GetCheckInformationResult,
)
automation_get_section_information = Automation(
    name=AutomationID("get-section-information"),
    state_factory=NoState,
    handler=_automation_get_section_information,
    result=GetSectionInformationResult,
)
automation_scan_parents = Automation(
    name=AutomationID("scan-parents"),
    state_factory=CommonState,
    handler=_automation_scan_parents,
    result=ScanParentsResult,
)
automation_diag_special_agent = Automation(
    name=AutomationID("diag-special-agent"),
    state_factory=NoState,
    handler=_automation_diag_special_agent,
    result=DiagSpecialAgentResult,
)
automation_ping_host = Automation(
    name=AutomationID("ping-host"),
    state_factory=NoState,
    handler=_automation_ping_host,
    result=PingHostResult,
)
automation_diag_cmk_agent = Automation(
    name=AutomationID("diag-cmk-agent"),
    state_factory=NoState,
    handler=_automation_diag_cmk_agent,
    result=DiagCmkAgentResult,
)
automation_diag_snmp = Automation(
    name=AutomationID("diag-snmp"),
    state_factory=CommonState,
    handler=_automation_diag_snmp,
    result=DiagSnmpResult,
)
automation_diag_host = Automation(
    name=AutomationID("diag-host"),
    state_factory=CommonState,
    handler=AutomationDiagHost().execute,
    result=DiagHostResult,
)
automation_active_check = Automation(
    name=AutomationID("active-check"),
    state_factory=CommonState,
    handler=AutomationActiveCheck().execute,
    result=ActiveCheckResult,
)
automation_update_passwords_merged_file = Automation(
    name=AutomationID("update-passwords-merged-file"),
    state_factory=CommonState,
    handler=_automation_update_passwords_merged_file,
    result=UpdatePasswordsMergedFileResult,
)
automation_update_dns_cache = Automation(
    name=AutomationID("update-dns-cache"),
    state_factory=CommonState,
    handler=_automation_update_dns_cache,
    result=UpdateDNSCacheResult,
)
automation_get_agent_output = Automation(
    name=AutomationID("get-agent-output"),
    state_factory=CommonState,
    handler=_automation_get_agent_output,
    result=GetAgentOutputResult,
)
automation_find_unknown_check_parameter_rule_sets = Automation(
    name=AutomationID("find-unknown-check-parameter-rule-sets"),
    state_factory=BaseConfigState,
    handler=_automation_find_unknown_check_parameter_rule_sets,
    result=UnknownCheckParameterRuleSetsResult,
)
