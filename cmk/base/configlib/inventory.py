#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import contextlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from cmk.base.configlib.loaded_config import BaseConfig
from cmk.ccc.hostaddress import Cluster, HostName, Hosts, RealHost, resolve_host
from cmk.checkengine.inventory import HWSWInventoryParameters
from cmk.checkengine.plugins import InventoryPlugin
from cmk.inventory.config import InvHostLabelsConfig, RawIntervalFromConfig
from cmk.ruleset_matcher.labels import LabelManager
from cmk.ruleset_matcher.matcher import RulesetMatcher


@dataclass(frozen=True)
class InventoryConfig:
    """The host/plugin configuration for the HW/SW inventory."""

    hwsw_parameters: Callable[[HostName], HWSWInventoryParameters]
    status_data_inventory: Callable[[HostName], bool]
    plugin_parameters: Callable[[HostName, InventoryPlugin], Mapping[str, object]]
    retention_intervals: Callable[[HostName], Sequence[RawIntervalFromConfig]]
    inv_host_labels_configs: Callable[[HostName], Sequence[InvHostLabelsConfig]]
    # Drop the memoized per-host values of the "Do HW/SW inventory" rule, which
    # `hwsw_parameters` and `status_data_inventory` use. Must be called whenever the
    # inputs (e.g. discovered host labels) may have changed without rebuilding
    # the config, mirroring `ConfigCache.invalidate_host_config`.
    invalidate: Callable[[], None]


def make_inventory_config(
    loaded_config: BaseConfig,
    matcher: RulesetMatcher,
    label_manager: LabelManager,
    hosts_config: Hosts,
) -> InventoryConfig:
    """Create the callbacks that resolve HW/SW inventory configuration per host."""

    def compute_rule_value(host_name: HostName) -> Mapping[str, object]:
        entries = matcher.get_host_values_all(
            host_name,
            loaded_config.active_checks.get("cmk_inv") or (),
            label_manager.labels_of_host,
        )
        return entries[0] if entries and isinstance(entries[0], dict) else {}

    rule_value_cache: dict[HostName, Mapping[str, object]] = {}

    def rule_value(host_name: HostName) -> Mapping[str, object]:
        with contextlib.suppress(KeyError):
            return rule_value_cache[host_name]
        return rule_value_cache.setdefault(host_name, compute_rule_value(host_name))

    def hwsw_parameters(host_name: HostName) -> HWSWInventoryParameters:
        return HWSWInventoryParameters.from_raw(rule_value(host_name))

    def status_data_inventory(host_name: HostName) -> bool:
        match resolve_host(hosts_config.clusters, host_name):
            case RealHost():
                return bool(rule_value(host_name).get("status_data_inventory", False))
            case Cluster():
                return False

    def plugin_parameters(host_name: HostName, plugin: InventoryPlugin) -> Mapping[str, object]:
        if plugin.ruleset_name is None:
            raise ValueError(plugin)
        return {
            **plugin.defaults,
            **matcher.get_host_values_merged(
                host_name,
                loaded_config.inv_parameters.get(str(plugin.ruleset_name), []),
                label_manager.labels_of_host,
            ),
        }

    def retention_intervals(host_name: HostName) -> Sequence[RawIntervalFromConfig]:
        return [
            *entry
            for entry in matcher.get_host_values_all(
                host_name,
                loaded_config.inv_retention_intervals,
                label_manager.labels_of_host,
            )
        ]

    def inv_host_labels_configs(host_name: HostName) -> Sequence[InvHostLabelsConfig]:
        return [
            *entry["configs"]
            for entry in matcher.get_host_values_all(
                host_name,
                loaded_config.inv_host_labels_configs,
                label_manager.labels_of_host,
            )
        ]

    return InventoryConfig(
        hwsw_parameters=hwsw_parameters,
        status_data_inventory=status_data_inventory,
        plugin_parameters=plugin_parameters,
        retention_intervals=retention_intervals,
        inv_host_labels_configs=inv_host_labels_configs,
        invalidate=rule_value_cache.clear,
    )
