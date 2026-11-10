#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.base.configlib.inventory import InventoryConfig, make_inventory_config
from cmk.base.configlib.loaded_config import BaseConfig
from cmk.ccc.hostaddress import HostName, Hosts
from cmk.checkengine.inventory import HWSWInventoryParameters
from cmk.ruleset_matcher.matcher import RulesetMatcher
from tests.testlib.unit.empty_config import make_trivial_label_manager

_CLUSTER = HostName("cluster")
_NODE = HostName("node")


def _inventory_config(rule_value: dict[str, object]) -> InventoryConfig:
    return make_inventory_config(
        BaseConfig(active_checks={"cmk_inv": [{"id": "1", "condition": {}, "value": rule_value}]}),
        RulesetMatcher(
            host_tags={_CLUSTER: {}, _NODE: {}},
            host_paths={},
            all_configured_hosts=frozenset((_CLUSTER, _NODE)),
            clusters_of={_NODE: (_CLUSTER,)},
            nodes_of={_CLUSTER: (_NODE,)},
        ),
        make_trivial_label_manager(),
        Hosts(hosts=(_NODE,), clusters={_CLUSTER: (_NODE,)}, shadow_hosts=(), host_paths={}),
    )


def test_hwsw_parameters_of_a_cluster_follow_its_rule() -> None:
    assert _inventory_config({"hw_changes": 2}).hwsw_parameters(
        _CLUSTER
    ) == HWSWInventoryParameters.from_raw({"hw_changes": 2})


def test_status_data_inventory_is_off_for_a_cluster() -> None:
    assert not _inventory_config({"status_data_inventory": True}).status_data_inventory(_CLUSTER)
