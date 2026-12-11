#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path

import cmk.utils.password_store
import cmk.utils.paths
from cmk.base import config
from cmk.base.app import make_app
from cmk.base.base_app import CheckmkBaseApp
from cmk.base.checkers import (
    CMKFetcher,
    CMKParser,
    CMKSummarizer,
    SectionPluginMapper,
)
from cmk.base.configlib.fetchers import make_parsed_snmp_fetch_intervals_config
from cmk.base.configlib.servicename import make_final_service_name_config
from cmk.base.core.active_config_layout import RELATIVE_PATH_SECRETS, RELATIVE_PATH_TRUSTED_CAS
from cmk.base.errorhandling import CheckResultErrorHandler, RecordingFetcher
from cmk.base.inventory import (
    execute_active_check_inventory,
    execute_active_check_inventory_of_cluster,
)
from cmk.ccc.config_path import VersionedConfigPath
from cmk.ccc.cpu_tracking import CPUTracker
from cmk.ccc.exceptions import OnError
from cmk.ccc.hostaddress import Cluster, HostName, MonitoredHost, RealHost, resolve_host
from cmk.checkengine.checking import make_timing_results
from cmk.checkengine.discovery import DiscoverySettings
from cmk.checkengine.fetcher_abc import FetchResult
from cmk.checkengine.fetcher_abc import Mode as FetchMode
from cmk.checkengine.fetcher_utils.secrets import StoredSecrets
from cmk.checkengine.fetchers.snmp import NoSelectedSNMPSections, SNMPFetcherConfig
from cmk.checkengine.filecache import FileCacheOptions
from cmk.checkengine.helper_interface import AgentRawData, HelperMode
from cmk.checkengine.inventory import HWSWInventoryParameters
from cmk.checkengine.parser import NO_SELECTION
from cmk.checkengine.plugin_backend import (
    load_all_plugins,
    load_selected_plugins,
    plugin_index,
)
from cmk.checkengine.plugins import AgentBasedPlugins
from cmk.checkengine.specs.checkresults import ActiveCheckResult, ServiceState
from cmk.ruleset_matcher.matcher import BundledHostRulesetMatcher
from cmk.server_side_calls_backend import load_secrets_file
from cmk.utils.ip_lookup import (
    ConfiguredIPLookup,
    make_lookup_ip_address,
    make_lookup_mgmt_board_ip_address,
)

logger = logging.getLogger(__name__)

_MONITORING_STATES = (0, 1, 2, 3)


def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="check_cmk_inv",
        description="""Check Checkmk HW/SW Inventory""",
    )

    parser.add_argument(
        "hostname",
        type=str,
        metavar="HOSTNAME",
        help="Host for which the HW/SW Inventory is executed",
    )

    parser.add_argument(
        "--use-indexed-plugins",
        action="store_true",
        help="Precompiled plugin index file",
    )

    parser.add_argument(
        "--inv-fail-status",
        type=int,
        choices=_MONITORING_STATES,
        default=1,
        help="State when HW/SW Inventory fails",
    )

    parser.add_argument(
        "--hw-changes",
        type=int,
        choices=_MONITORING_STATES,
        default=0,
        help="State when hardware changes are detected",
    )

    parser.add_argument(
        "--sw-changes",
        type=int,
        choices=_MONITORING_STATES,
        default=0,
        help="State when software changes are detected",
    )

    parser.add_argument(
        "--sw-missing",
        type=int,
        choices=_MONITORING_STATES,
        default=0,
        help="State when software packages info is missing",
    )

    parser.add_argument(
        "--nw-changes",
        type=int,
        choices=_MONITORING_STATES,
        default=0,
        help="State when networking changes are detected",
    )

    parser.add_argument(
        "--new-labels",
        type=int,
        choices=_MONITORING_STATES,
        default=1,
        help="State when new inventory host labels are detected",
    )

    parser.add_argument(
        "--vanished-labels",
        type=int,
        choices=_MONITORING_STATES,
        default=0,
        help="State when vanished inventory host labels are detected",
    )

    parser.add_argument(
        "--changed-labels",
        type=int,
        choices=_MONITORING_STATES,
        default=1,
        help="State when changed inventory host labels are detected",
    )

    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = parse_arguments(argv or sys.argv[1:])
    parameters = HWSWInventoryParameters(
        hw_changes=args.hw_changes,
        sw_changes=args.sw_changes,
        sw_missing=args.sw_missing,
        nw_changes=args.nw_changes,
        fail_status=args.inv_fail_status,
        new_labels=args.new_labels,
        vanished_labels=args.vanished_labels,
        changed_labels=args.changed_labels,
    )

    # This is not race condition free, but we can not resolve the latest link:
    # The core may choose to remove the currently latest one at any time.
    omd_root = cmk.utils.paths.omd_root
    active_config_path = VersionedConfigPath.make_latest_path(omd_root)

    return _inventory_as_check(
        make_app(omd_root),
        parameters,
        active_config_path,
        args.hostname,
        load_plugins_from_index(active_config_path) if args.use_indexed_plugins else load_checks(),
        omd_root=omd_root,
    )


def _inventory_as_check(
    app: CheckmkBaseApp,
    parameters: HWSWInventoryParameters,
    latest_config_path: Path,
    hostname: HostName,
    plugins: AgentBasedPlugins,
    *,
    omd_root: Path,
) -> ServiceState:
    loading_result = config.load(validate_hosts=True, omd_root=omd_root, debug=False)
    with loading_result.config_cache.ruleset_matcher.ruleset_optimizer.processed_hosts({hostname}):
        match host := resolve_host(loading_result.hosts_config.clusters, hostname):
            case RealHost():
                return _report(
                    _inventory_of_real_host(
                        app,
                        loading_result,
                        parameters,
                        latest_config_path,
                        host,
                        plugins,
                        omd_root=omd_root,
                    )
                )
            case Cluster():
                return _report(
                    _inventory_of_cluster(loading_result, parameters, host, omd_root=omd_root)
                )


def _report(check_results: Sequence[ActiveCheckResult]) -> ServiceState:
    check_result = ActiveCheckResult.from_subresults(*check_results)
    with suppress(IOError):
        sys.stdout.write(check_result.as_text() + "\n")
        sys.stdout.flush()
    return check_result.state


def _inventory_error_handler(
    config_cache: config.ConfigCache,
    host: MonitoredHost,
    *,
    get_agent_output: Callable[[], AgentRawData | None],
) -> CheckResultErrorHandler:
    return CheckResultErrorHandler(
        exit_spec=config_cache.exit_code_spec(host.name),
        host=host,
        service_name="Check_MK HW/SW Inventory",
        plugin_name=HelperMode.INVENTORY.crash_plugin_name,
        snmp_backend=config_cache.get_snmp_backend(host.name),
        keepalive=False,
        get_agent_output=get_agent_output,
        debug=False,
    )


def _run_inventory(
    error_handler: CheckResultErrorHandler,
    fetch: Callable[[], Sequence[FetchResult]],
    inventorize: Callable[[Sequence[FetchResult]], Sequence[ActiveCheckResult]],
    *,
    perfdata_with_times: bool,
) -> Sequence[ActiveCheckResult]:
    check_results: Sequence[ActiveCheckResult] = []
    with error_handler:
        fetched = fetch()
        with CPUTracker(logger.debug) as tracker:
            check_results = inventorize(fetched)
        check_results = [
            *check_results,
            make_timing_results(
                tracker.duration,
                tuple((f.source, f.duration) for f in fetched),
                perfdata_with_times=perfdata_with_times,
            ),
        ]
    if error_handler.result is not None:
        return (error_handler.result,)
    return check_results


def _inventory_of_cluster(
    loading_result: config.LoadingResult,
    parameters: HWSWInventoryParameters,
    cluster: Cluster,
    *,
    omd_root: Path,
) -> Sequence[ActiveCheckResult]:
    return _run_inventory(
        _inventory_error_handler(
            loading_result.config_cache, cluster, get_agent_output=lambda: None
        ),
        lambda: (),
        lambda _fetched: execute_active_check_inventory_of_cluster(
            cluster.name,
            omd_root=omd_root,
            nodes=cluster.nodes,
            parameters=parameters,
        ),
        perfdata_with_times=loading_result.loaded_config.check_mk_perfdata_with_times,
    )


def _inventory_of_real_host(
    app: CheckmkBaseApp,
    loading_result: config.LoadingResult,
    parameters: HWSWInventoryParameters,
    latest_config_path: Path,
    host: RealHost,
    plugins: AgentBasedPlugins,
    *,
    omd_root: Path,
) -> Sequence[ActiveCheckResult]:
    hostname = host.name
    loaded_config = loading_result.loaded_config
    config_cache = loading_result.config_cache
    ruleset_matcher = config_cache.ruleset_matcher
    label_manager = config_cache.label_manager
    hosts_config = loading_result.hosts_config
    service_name_config = config_cache.make_passive_service_name_config(
        make_final_service_name_config(loaded_config, ruleset_matcher)
    )
    enforced_service_table = config.EnforcedServicesTable(
        BundledHostRulesetMatcher(
            loaded_config.static_checks, ruleset_matcher, label_manager.labels_of_host
        ),
        service_name_config,
        plugins.check_plugins,
        label_manager.labels_of_service,
    )

    ip_lookup_config = config_cache.ip_lookup_config()
    ip_address_of_bare = make_lookup_ip_address(ip_lookup_config)
    ip_address_of = ConfiguredIPLookup(
        ip_address_of_bare,
        allow_empty=hosts_config.clusters,
        error_handler=config.handle_ip_lookup_failure,
    )
    file_cache_options = FileCacheOptions()

    fetcher = CMKFetcher(
        config_cache,
        loading_result.host_tags,
        get_relay_id=lambda hn: config.get_relay_id(label_manager.labels_of_host(hn)),
        make_trigger=lambda relay_id: app.make_fetcher_trigger(
            relay_id, latest_config_path / RELATIVE_PATH_TRUSTED_CAS
        ),
        source_config=config_cache.make_source_config(
            config_cache.make_service_configurer(plugins.check_plugins, service_name_config),
            ip_address_of,
            service_name_config,
            enforced_service_table,
            SNMPFetcherConfig(
                on_error=OnError.RAISE,
                missing_sys_description=config_cache.missing_sys_description,
                selected_sections=NoSelectedSNMPSections(),
                backend_override=None,
                base_path=omd_root,
                relative_stored_walk_path=cmk.utils.paths.relative_snmpwalks_dir,
                relative_walk_cache_path=cmk.utils.paths.relative_walk_cache_dir,
                relative_section_cache_path=cmk.utils.paths.relative_snmp_section_cache_dir,
                caching_config=make_parsed_snmp_fetch_intervals_config(
                    loaded_config, ruleset_matcher, label_manager.labels_of_host
                ),
                debug=False,
            ),
        ),
        plugins=plugins,
        default_address_family=ip_lookup_config.default_address_family,
        file_cache_options=file_cache_options,
        force_snmp_cache_refresh=False,
        get_ip_stack_config=ip_lookup_config.ip_stack_config,
        ip_address_of=ip_address_of,
        ip_address_of_mandatory=ip_address_of_bare,
        ip_address_of_mgmt=make_lookup_mgmt_board_ip_address(ip_lookup_config),
        mode=FetchMode.INVENTORY,
        simulation_mode=loaded_config.simulation_mode,
        secrets_config_relay=StoredSecrets(
            path=cmk.utils.password_store.active_secrets_path_relay(),
            secrets=(
                secrets := load_secrets_file(
                    cmk.utils.password_store.active_secrets_path_site(
                        RELATIVE_PATH_SECRETS, config_path=latest_config_path
                    )
                )
            ),
        ),
        secrets_config_site=StoredSecrets(
            path=cmk.utils.password_store.active_secrets_path_site(
                RELATIVE_PATH_SECRETS, config_path=latest_config_path
            ),
            secrets=secrets,
        ),
        debug=False,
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
        debug=False,
    )
    summarizer = CMKSummarizer(
        hostname,
        config_cache.summary_config,
        override_non_ok_state=parameters.fail_status,
    )
    recording_fetcher = RecordingFetcher(fetcher)
    return _run_inventory(
        _inventory_error_handler(
            config_cache, host, get_agent_output=lambda: recording_fetcher.serialized(hostname)
        ),
        lambda: recording_fetcher(host, ip_address=None),
        lambda fetched: execute_active_check_inventory(
            hostname,
            omd_root=omd_root,
            fetched=fetched,
            parser=parser,
            summarizer=summarizer,
            section_plugins=SectionPluginMapper(
                {**plugins.agent_sections, **plugins.snmp_sections}
            ),
            inventory_plugins=plugins.inventory_plugins,
            inventory_parameters=config_cache.inventory_config.plugin_parameters,
            parameters=parameters,
            raw_intervals_from_config=config_cache.inventory_config.retention_intervals(hostname),
            inv_host_labels_configs=config_cache.inventory_config.inv_host_labels_configs(hostname),
            rediscovery=DiscoverySettings.from_vs(
                config_cache.discovery_check_parameters(hostname).rediscovery.get("mode")
            ),
            inventorized_host_labels_dir=cmk.utils.paths.inventorized_host_labels_dir,
            discovered_host_labels_dir=cmk.utils.paths.discovered_host_labels_dir,
            autodiscovery_dir=cmk.utils.paths.autodiscovery_dir,
            debug=False,
        ),
        perfdata_with_times=loaded_config.check_mk_perfdata_with_times,
    )


def load_checks() -> AgentBasedPlugins:
    plugins = load_all_plugins(raise_errors=False)
    for error_msg in plugins.errors:
        logger.error(error_msg)
    return plugins


def load_plugins_from_index(config_path: Path) -> AgentBasedPlugins:
    plugin_idx = plugin_index.load_plugin_index(config_path)
    return load_selected_plugins(plugin_idx.locations, validate=False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
