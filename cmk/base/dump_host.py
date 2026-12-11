#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

import socket
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Literal

import cmk.utils.password_store
import cmk.utils.paths
import cmk.utils.render
from cmk.base.config import ConfigCache, CoreObjectsConfig, get_relay_id
from cmk.base.configlib.fetchers import make_parsed_snmp_fetch_intervals_config
from cmk.base.configlib.loaded_config import BaseConfig
from cmk.base.configlib.servicename import PassiveServiceNameConfig
from cmk.ccc import tty
from cmk.ccc.exceptions import OnError
from cmk.ccc.hostaddress import Cluster, HostName, MonitoredHost, RealHost
from cmk.checkengine.checkerplugin import ConfiguredService
from cmk.checkengine.fetcher_utils.secrets import StoredSecrets
from cmk.checkengine.fetchers.ipmi import IPMIFetcher
from cmk.checkengine.fetchers.piggyback import PiggybackFetcher
from cmk.checkengine.fetchers.program import ProgramFetcher
from cmk.checkengine.fetchers.snmp import NoSelectedSNMPSections, SNMPFetcher, SNMPFetcherConfig
from cmk.checkengine.fetchers.tcp import TCPFetcher, TLSConfig
from cmk.checkengine.filecache import FileCacheOptions, MaxAge
from cmk.checkengine.helper_interface import SourceType
from cmk.checkengine.plugins import AgentBasedPlugins, ServiceID
from cmk.checkengine.snmplib import SNMPBackendEnum, SNMPVersion
from cmk.checkengine.source_abc import Source
from cmk.checkengine.source_builder import SourceBuilder
from cmk.checkengine.specs.parameters import IsTimeperiodActiveCallback, TimespecificParameters
from cmk.password_store.v1 import Secret
from cmk.ruleset_matcher.tags import ComputedDataSources, HostTags
from cmk.server_side_calls_backend import ExecutableFinder
from cmk.utils.ip_lookup import IPLookup, IPLookupOptional, IPStackConfig


def dump_source(source: Source) -> str:
    fetcher = source.fetcher()
    if isinstance(fetcher, IPMIFetcher):
        description = "Management board - IPMI"
        items = []
        if fetcher.address:
            items.append("Address: %s" % fetcher.address)
        if fetcher.username:
            items.append("User: %s" % fetcher.username)
        if items:
            description = "{} ({})".format(description, ", ".join(items))
        return description

    if isinstance(fetcher, PiggybackFetcher):
        return "Process piggyback data"

    if isinstance(fetcher, ProgramFetcher):
        response = [f"Program: {fetcher.cmdline}"]
        if fetcher.stdin:
            response.extend(["  Program stdin:", fetcher.stdin])
        return "\n".join(response)

    if isinstance(fetcher, SNMPFetcher):
        snmp_config = fetcher.snmp_config
        if snmp_config.snmp_backend is SNMPBackendEnum.STORED_WALK:
            return "SNMP (use stored walk)"

        if snmp_config.snmp_version is SNMPVersion.V3:
            credentials_text = "Credentials: '%s'" % ", ".join(snmp_config.credentials)
        else:
            credentials_text = f"Community: {snmp_config.credentials!r}"

        bulk = "yes" if snmp_config.use_bulkwalk else "no"

        return "%s%s (%s, Bulkwalk: %s, Port: %d, Backend: %s)" % (
            (
                "SNMP"
                if source.source_info().source_type is SourceType.HOST
                else "Management board - SNMP"
            ),
            snmp_config.snmp_version.name.lower(),
            credentials_text,
            bulk,
            snmp_config.port,
            snmp_config.snmp_backend.value,
        )

    if isinstance(fetcher, TCPFetcher):
        return "TCP: %s:%d" % fetcher.address

    # Fallback for non-raw stuff.
    return type(fetcher).__name__


def _agent_description(cds: ComputedDataSources) -> str:
    if cds.is_all_agents_host:
        return "Normal Checkmk agent, all configured special agents"

    if cds.is_all_special_agents_host:
        return "No Checkmk agent, all configured special agents"

    if cds.is_tcp:
        return "Normal Checkmk agent, or special agent if configured"

    return "No agent"


def print_(txt: str) -> None:
    with suppress(IOError):
        sys.stdout.write(txt)
        sys.stdout.flush()


def dump_host(
    loaded_config: BaseConfig,
    host_tags: HostTags,
    config_cache: ConfigCache,
    core_objects_config: CoreObjectsConfig,
    service_name_config: PassiveServiceNameConfig,
    enforced_services_table: Callable[
        [HostName], Mapping[ServiceID, tuple[object, ConfiguredService]]
    ],
    plugins: AgentBasedPlugins,
    host: MonitoredHost,
    ip_stack_config: IPStackConfig,
    primary_family: Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6],
    *,
    ip_address_of: IPLookup,
    ip_address_of_mgmt: IPLookupOptional,
    simulation_mode: bool,
    timeperiod_active: IsTimeperiodActiveCallback,
    debug: bool,
) -> None:
    print_("\n")
    hostname = host.name
    label_manager = config_cache.label_manager

    color: str
    add_txt: str
    match host:
        case RealHost():
            color = tty.bgblue
            add_txt = ""
        case Cluster():
            color = tty.bgmagenta
            add_txt = " (cluster of " + (", ".join(host.nodes)) + ")"
    print_("%s%s%s%-78s %s\n" % (color, tty.bold, tty.white, hostname + add_txt, tty.normal))

    ipaddress = (
        None if ip_stack_config is IPStackConfig.NO_IP else ip_address_of(hostname, primary_family)
    )

    addresses: str | None = ""
    if ip_stack_config is not IPStackConfig.DUAL_STACK:
        addresses = ipaddress
    else:
        try:
            secondary = str(ip_address_of(hostname, _complementary_family(primary_family)))
        except Exception:
            secondary = "X.X.X.X"

        addresses = f"{ipaddress}, {secondary}"
        if primary_family is socket.AF_INET6:
            addresses += " (Primary: IPv6)"
        else:
            addresses += " (Primary: IPv4)"

    print_(
        tty.yellow
        + "Addresses:              "
        + tty.normal
        + (addresses if addresses is not None else "No IP")
        + "\n"
    )

    tag_template = tty.bold + "[" + tty.normal + "%s" + tty.bold + "]" + tty.normal
    tags = [(tag_template % ":".join(t)) for t in sorted(host_tags.tags(hostname).items())]
    print_(tty.yellow + "Tags:                   " + tty.normal + ", ".join(tags) + "\n")

    labels = [
        tag_template % ":".join(l) for l in sorted(label_manager.labels_of_host(hostname).items())
    ]
    print_(tty.yellow + "Labels:                 " + tty.normal + ", ".join(labels) + "\n")

    parents_list: Sequence[HostName]
    match host:
        case RealHost():
            parents_list = config_cache.parents(hostname)
        case Cluster():
            parents_list = host.nodes

    if parents_list:
        print_(
            tty.yellow + "Parents:                " + tty.normal + ", ".join(parents_list) + "\n"
        )
    print_(
        tty.yellow
        + "Host groups:            "
        + tty.normal
        + ", ".join(core_objects_config.hostgroups(hostname))
        + "\n"
    )
    print_(
        tty.yellow
        + "Contact groups:         "
        + tty.normal
        + ", ".join(core_objects_config.contactgroups(hostname))
        + "\n"
    )

    tls_config = TLSConfig(
        cas_dir=Path(cmk.utils.paths.agent_cas_dir),
        ca_store=Path(cmk.utils.paths.agent_cert_store),
        site_crt=Path(cmk.utils.paths.site_cert_file),
    )
    # Which file will be used when the datasource is actually called
    # depends on the context in which this is run (core, relay, automations helper, ...).
    # We have to make up our mind here, which file we show to the user.
    # We assume that the locally available *pending* (a.k.a. WATO) password
    # store is of most help.
    secrets_config = StoredSecrets(
        path=cmk.utils.password_store.pending_secrets_path_site(),
        # Don't show the real passwords here!
        secrets=defaultdict[str, Secret[str]](lambda: Secret("****")),
    )

    agenttypes: list[str]
    match host:
        case RealHost():
            relay_id = get_relay_id(label_manager.labels_of_host(hostname))
            agenttypes = [
                dump_source(source)
                for source in SourceBuilder(
                    plugins,
                    hostname,
                    primary_family,
                    ipaddress,
                    ip_stack_config,
                    source_config=config_cache.make_source_config(
                        config_cache.make_service_configurer(
                            plugins.check_plugins, service_name_config
                        ),
                        ip_address_of,
                        service_name_config,
                        enforced_services_table,
                        SNMPFetcherConfig(
                            on_error=OnError.RAISE,
                            missing_sys_description=config_cache.missing_sys_description,
                            selected_sections=NoSelectedSNMPSections(),
                            backend_override=None,
                            base_path=cmk.utils.paths.omd_root,
                            relative_stored_walk_path=cmk.utils.paths.relative_snmpwalks_dir,
                            relative_walk_cache_path=cmk.utils.paths.relative_walk_cache_dir,
                            relative_section_cache_path=cmk.utils.paths.relative_snmp_section_cache_dir,
                            caching_config=make_parsed_snmp_fetch_intervals_config(
                                loaded_config=loaded_config,
                                ruleset_matcher=config_cache.ruleset_matcher,
                                labels_of_host=config_cache.label_manager.labels_of_host,
                            ),
                            debug=debug,
                        ),
                    ),
                    file_cache_options=FileCacheOptions(),
                    simulation_mode=simulation_mode,
                    file_cache_max_age=MaxAge.zero(),
                    snmp_backend=config_cache.get_snmp_backend(hostname),
                    file_cache_path_base=cmk.utils.paths.omd_root,
                    file_cache_path_relative=cmk.utils.paths.relative_data_source_cache_dir,
                    tcp_cache_path_relative=cmk.utils.paths.relative_tcp_cache_dir,
                    tls_config=tls_config,
                    computed_datasources=config_cache.computed_datasources(hostname),
                    datasource_programs=config_cache.datasource_programs(hostname),
                    tag_list=host_tags.tag_list(hostname),
                    management_ip=ip_address_of_mgmt(hostname, primary_family),
                    management_protocol=config_cache.management_protocol(hostname),
                    special_agent_command_lines=config_cache.special_agent_command_lines(
                        hostname,
                        primary_family,
                        ipaddress,
                        secrets_config,
                        ip_address_of=ip_address_of,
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
                    is_pull_host=config_cache.is_pull_host(hostname),
                    check_mk_check_interval=config_cache.check_mk_check_interval(hostname),
                    metrics_association=config_cache.metrics_association(hostname),
                    omd_root=cmk.utils.paths.omd_root,
                ).sources
            ]
        case Cluster():
            agenttypes = []

    if config_cache.is_ping_host(hostname):
        agenttypes.append("PING only")

    print_(tty.yellow + "Agent mode:             " + tty.normal)
    print_(_agent_description(config_cache.computed_datasources(hostname)) + "\n")

    print_(tty.yellow + "Type of agent:          " + tty.normal)
    if len(agenttypes) == 1:
        print_(agenttypes[0] + "\n")
    else:
        print_("\n  ")
        print_("\n  ".join(agenttypes) + "\n")

    print_(tty.yellow + "Services:" + tty.normal + "\n")

    headers = ["checktype", "item", "params", "description", "groups"]
    colors = [tty.normal, tty.blue, tty.normal, tty.green, tty.normal]

    table_data = []
    for service in sorted(
        config_cache.check_table(
            hostname,
            plugins.check_plugins,
            config_cache.make_service_configurer(plugins.check_plugins, service_name_config),
            service_name_config,
            enforced_services_table,
        ).values(),
        key=lambda s: s.description,
    ):
        table_data.append(
            [
                str(service.check_plugin_name),
                str(service.item),
                _evaluate_params(service.parameters, timeperiod_active, debug=debug),
                service.description,
                ",".join(
                    core_objects_config.servicegroups_of_service(
                        hostname, service.description, service.labels
                    )
                ),
            ]
        )

    tty.print_table(headers, colors, table_data, "  ")


def _complementary_family(
    family: Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6],
) -> Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6]:
    match family:
        case socket.AddressFamily.AF_INET:
            return socket.AddressFamily.AF_INET6
        case socket.AddressFamily.AF_INET6:
            return socket.AddressFamily.AF_INET


def _evaluate_params(
    params: TimespecificParameters, timeperiod_active: IsTimeperiodActiveCallback, *, debug: bool
) -> str:
    return (
        repr(params.evaluate(timeperiod_active, debug=debug))
        if params.is_constant()
        else f"Timespecific parameters at {cmk.utils.render.date_and_time(time.time())}: {params.evaluate(timeperiod_active, debug=debug)!r}"
    )
