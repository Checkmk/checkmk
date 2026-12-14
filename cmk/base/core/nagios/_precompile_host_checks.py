#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""
Precompiling creates on dedicated Python file per host, which just
contains that code and information that is needed for executing all
checks of that host. Also static data that cannot change during the
normal monitoring process is being precomputed and hard coded. This
all saves substantial CPU resources as opposed to running Checkmk
in adhoc mode (about 75%).
"""

import enum
import os
import py_compile
import re
import socket
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import assert_never

import cmk.checkengine.plugin_backend as agent_based_register
from cmk.base.config import ConfigCache, FilterMode
from cmk.ccc import store, tty
from cmk.ccc.exceptions import MKIPAddressLookupError
from cmk.ccc.hostaddress import Cluster, HostAddress, HostName, Hosts, RealHost, resolve_host
from cmk.checkengine.checkerplugin import ConfiguredService
from cmk.checkengine.plugins import (
    AgentBasedPlugins,
    CheckPlugin,
    InventoryPlugin,
    SectionPlugin,
    ServiceID,
)
from cmk.discover_plugins import PluginLocation
from cmk.utils.ip_lookup import IPLookup, IPStackConfig
from cmk.utils.log import console
from cmk.utils.servicename import ServiceName

from ._host_check_config import HostCheckConfig

_TEMPLATE_FILE = Path(__file__).parent / "_host_check_template.py"

_INSTANTIATION_PATTERN = re.compile(
    f" = {HostCheckConfig.__name__}\\(.*?\n\\)",
    re.DOTALL,
)


class PrecompileMode(enum.Enum):
    DELAYED = enum.auto()
    INSTANT = enum.auto()


class HostCheckStore:
    """Caring about persistence of the precompiled host check files"""

    @staticmethod
    def host_check_file_path(config_path: Path, hostname: HostName) -> Path:
        return config_path / "host_checks" / hostname

    @staticmethod
    def host_check_source_file_path(config_path: Path, hostname: HostName) -> Path:
        # TODO: Use append_suffix(".py") once we are on Python 3.10
        path = HostCheckStore.host_check_file_path(config_path, hostname)
        return path.with_suffix(path.suffix + ".py")

    def write(
        self,
        config_path: Path,
        hostname: HostName,
        host_check: str,
        *,
        precompile_mode: PrecompileMode,
    ) -> None:
        compiled_filename = self.host_check_file_path(config_path, hostname)
        source_filename = self.host_check_source_file_path(config_path, hostname)

        compiled_filename.parent.mkdir(mode=0o770, exist_ok=True, parents=True)
        store.save_text_to_file(source_filename, host_check)

        # compile python (either now or delayed - see host_check code for delay_precompile handling)
        match precompile_mode:
            case PrecompileMode.DELAYED:
                compiled_filename.symlink_to(hostname + ".py")
            case PrecompileMode.INSTANT:
                py_compile.compile(
                    file=str(source_filename),
                    cfile=str(compiled_filename),
                    dfile=str(compiled_filename),
                    doraise=True,
                )
                os.chmod(compiled_filename, 0o750)  # noqa: S103
            case other:
                assert_never(other)

        console.verbose(f" ==> {compiled_filename}.", file=sys.stderr)


def precompile_hostchecks(
    config_path: Path,
    hosts_config: Hosts,
    config_cache: ConfigCache,
    passive_service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
    enforced_services_table: Callable[
        [HostName], Mapping[ServiceID, tuple[object, ConfiguredService]]
    ],
    plugins: AgentBasedPlugins,
    get_ip_stack_config: Callable[[HostName], IPStackConfig],
    ip_address_of: IPLookup,
    *,
    precompile_mode: PrecompileMode,
    debug: bool,
) -> None:
    console.verbose("Precompiling host checks...")

    host_check_store = HostCheckStore()
    for hostname in {
        # Inconsistent with `create_config` above.
        hn
        for hn in (*it for it in (hosts_config.hosts, hosts_config.clusters))
        if config_cache.is_active(hn) and config_cache.is_online(hn)
    }:
        try:
            console.verbose_no_lf(
                f"{tty.bold}{tty.blue}{hostname:<16}{tty.normal}:", file=sys.stderr
            )
            host_check = dump_precompiled_hostcheck(
                hosts_config,
                config_cache,
                passive_service_name_config,
                enforced_services_table,
                config_path,
                hostname,
                get_ip_stack_config,
                plugins,
                ip_address_of=ip_address_of,
                precompile_mode=precompile_mode,
            )

            host_check_store.write(
                config_path, hostname, host_check, precompile_mode=precompile_mode
            )
        except MKIPAddressLookupError as e:
            console.error(f"Error precompiling checks for host {hostname}: {e}", file=sys.stderr)
        except Exception as e:
            if debug:
                raise
            console.error(f"Error precompiling checks for host {hostname}: {e}", file=sys.stderr)
            sys.exit(5)


def dump_precompiled_hostcheck(
    hosts_config: Hosts,
    config_cache: ConfigCache,
    passive_service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
    enforced_services_table: Callable[
        [HostName], Mapping[ServiceID, tuple[object, ConfiguredService]]
    ],
    config_path: Path,
    hostname: HostName,
    get_ip_stack_config: Callable[[HostName], IPStackConfig],
    plugins: AgentBasedPlugins,
    *,
    ip_address_of: IPLookup,
    verify_site_python: bool = True,
    precompile_mode: PrecompileMode,
) -> str:
    locations = _make_needed_plugins_locations(
        hosts_config,
        config_cache,
        passive_service_name_config,
        enforced_services_table,
        hostname,
        plugins,
    )
    ip_stack_config = get_ip_stack_config(hostname)

    # IP addresses
    needed_ipaddresses: dict[HostName, HostAddress] = {}
    needed_ipv6addresses: dict[HostName, HostAddress] = {}
    match host := resolve_host(hosts_config.clusters, hostname):
        case RealHost():
            if IPStackConfig.IPv4 in ip_stack_config:
                needed_ipaddresses[hostname] = ip_address_of(hostname, socket.AddressFamily.AF_INET)

            if IPStackConfig.IPv6 in ip_stack_config:
                needed_ipv6addresses[hostname] = ip_address_of(
                    hostname, socket.AddressFamily.AF_INET6
                )
        case Cluster():
            for node in host.nodes:
                node_ip_stack_config = get_ip_stack_config(node)
                if IPStackConfig.IPv4 in node_ip_stack_config:
                    needed_ipaddresses[node] = ip_address_of(node, socket.AddressFamily.AF_INET)

                if IPStackConfig.IPv6 in node_ip_stack_config:
                    needed_ipv6addresses[node] = ip_address_of(node, socket.AddressFamily.AF_INET6)

            try:
                if IPStackConfig.IPv4 in ip_stack_config:
                    needed_ipaddresses[hostname] = ip_address_of(
                        hostname, socket.AddressFamily.AF_INET
                    )
            except Exception:
                pass

            try:
                if IPStackConfig.IPv6 in ip_stack_config:
                    needed_ipv6addresses[hostname] = ip_address_of(
                        hostname, socket.AddressFamily.AF_INET6
                    )
            except Exception:
                pass

    # assign the values here, just to let the type checker do its job
    host_check_config = HostCheckConfig(
        delay_precompile=precompile_mode
        is PrecompileMode.DELAYED,  # propagation of enum would break b/c of the repr() below :-(
        src=str(HostCheckStore.host_check_source_file_path(config_path, hostname)),
        dst=str(HostCheckStore.host_check_file_path(config_path, hostname)),
        verify_site_python=verify_site_python,
        locations=locations,
        disabled_service_ids=_get_disabled_service_ids(
            config_cache,
            passive_service_name_config,
            enforced_services_table,
            hostname,
            plugins,
        ),
        ipaddresses=needed_ipaddresses,
        ipv6addresses=needed_ipv6addresses,
        hostname=hostname,
    )

    template = _TEMPLATE_FILE.read_text()
    if (m_placeholder := _INSTANTIATION_PATTERN.search(template)) is None:
        raise ValueError(f"broken template at: {_TEMPLATE_FILE})")

    return template.replace(
        m_placeholder.group(0),
        f" = {host_check_config!r}",
    )


def _make_needed_plugins_locations(
    hosts_config: Hosts,
    config_cache: ConfigCache,
    passive_service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
    enforced_services_table: Callable[
        [HostName], Mapping[ServiceID, tuple[object, ConfiguredService]]
    ],
    hostname: HostName,
    plugins: AgentBasedPlugins,
) -> list[PluginLocation]:  # we need `list` for the weird template replacement technique
    needed_agent_based_plugins = _get_needed_plugins(
        config_cache, passive_service_name_config, enforced_services_table, hostname, plugins
    )

    if isinstance(host := resolve_host(hosts_config.clusters, hostname), Cluster):
        for node in host.nodes:
            # we're deduplicating later.
            needed_agent_based_plugins.extend(
                _get_needed_plugins(
                    config_cache,
                    passive_service_name_config,
                    enforced_services_table,
                    node,
                    plugins,
                )
            )

    needed_agent_based_sections = agent_based_register.filter_relevant_raw_sections(
        consumers=needed_agent_based_plugins,
        sections=(*it for it in (plugins.agent_sections.values(), plugins.snmp_sections.values())),
    ).values()

    return _get_needed_agent_based_locations(
        *it for it in (needed_agent_based_sections, needed_agent_based_plugins)
    )


def _get_needed_plugins(
    config_cache: ConfigCache,
    passive_service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
    enforced_services_table: Callable[
        [HostName], Mapping[ServiceID, tuple[object, ConfiguredService]]
    ],
    host_name: HostName,
    agent_based_plugins: AgentBasedPlugins,
) -> list[CheckPlugin | InventoryPlugin]:
    # Collect the needed check plug-in names using the host check table.
    # Even auto-migrated checks must be on the list of needed *agent based* plugins:
    # In those cases, the module attribute will be `None`, so nothing will
    # be imported; BUT: we need it in the list, because it must be considered
    # when determining the needed *section* plugins.
    # This matters in cases where the section is migrated, but the check
    # plugins are not.
    return [
        *(
            plugin
            for name in config_cache.check_table(
                host_name,
                agent_based_plugins.check_plugins,
                config_cache.make_service_configurer(
                    agent_based_plugins.check_plugins, passive_service_name_config
                ),
                passive_service_name_config,
                enforced_services_table,
                filter_mode=FilterMode.INCLUDE_CLUSTERED,
            ).needed_check_names()
            if (
                plugin := agent_based_register.get_check_plugin(
                    name, agent_based_plugins.check_plugins
                )
            )
        ),
        *(
            agent_based_plugins.inventory_plugins.values()
            if config_cache.inventory_config.status_data_inventory(host_name)
            else ()
        ),
    ]


def _get_disabled_service_ids(
    config_cache: ConfigCache,
    passive_service_name_config: Callable[[HostName, ServiceID, str | None], ServiceName],
    enforced_services_table: Callable[
        [HostName], Mapping[ServiceID, tuple[object, ConfiguredService]]
    ],
    host_name: HostName,
    agent_based_plugins: AgentBasedPlugins,
) -> list[ServiceID]:
    """Determine the services excluded by the "Disabled services" ruleset.

    The host check must not compute results for these: they have no counterpart
    in the core configuration, so nagios would log a warning for every result it
    cannot assign.  It cannot determine them itself, because we only ship the
    plug-ins needed for the services it is supposed to check (see
    `_get_needed_plugins`), and the ruleset matches on the service name, which is
    not available without the plug-in.
    """
    return [
        # Same table as in `_get_needed_plugins`, so that we report exactly
        # those services whose plug-ins we are about to leave out.
        service.id()
        for service in config_cache.check_table(
            host_name,
            agent_based_plugins.check_plugins,
            config_cache.make_service_configurer(
                agent_based_plugins.check_plugins, passive_service_name_config
            ),
            passive_service_name_config,
            enforced_services_table,
            filter_mode=FilterMode.INCLUDE_CLUSTERED,
        ).ignored_services
    ]


def _get_needed_agent_based_locations(
    plugins: Iterable[SectionPlugin | CheckPlugin | InventoryPlugin],
) -> list[PluginLocation]:
    modules = {plugin.location for plugin in plugins}
    return sorted(modules, key=str)
