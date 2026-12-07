#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterable, Sequence

import pytest

from cmk.agent_based.v1 import Attributes, TableRow
from cmk.ccc.exceptions import MKTimeout
from cmk.ccc.hostaddress import HostName
from cmk.checkengine.helper_interface import HostKey, SourceType
from cmk.checkengine.inventory import (
    _check_trees,
    _create_trees_from_inventory_plugin_items,
    HWSWInventoryParameters,
    inventorize_status_data_of_real_host,
    ItemsOfInventoryPlugin,
)
from cmk.checkengine.parser import AgentRawDataSection, HostSections
from cmk.checkengine.plugins import (
    InventoryPlugin,
    InventoryPluginName,
    ParsedSectionName,
    SectionName,
)
from cmk.checkengine.sectionparser import make_providers, SectionPlugin
from cmk.checkengine.specs.checkresults import ActiveCheckResult
from cmk.discover_plugins import PluginLocation
from cmk.inventory.trees import ImmutableTree, MutableTree, SDKey, SDNodeName


@pytest.mark.parametrize(
    "parameters, expected_results",
    [
        pytest.param(
            HWSWInventoryParameters(0, 0, 0, 0, 0, 1, 2, 0),
            [
                ActiveCheckResult(
                    state=0,
                    summary="Found 2 inventory entries",
                    details=(),
                    metrics=(),
                ),
            ],
            id="OK",
        ),
        pytest.param(
            HWSWInventoryParameters(0, 0, 1, 0, 0, 1, 2, 0),
            [
                ActiveCheckResult(
                    state=0,
                    summary="Found 2 inventory entries",
                    details=(),
                    metrics=(),
                ),
                ActiveCheckResult(
                    state=1,
                    summary="software packages information is missing",
                    details=(),
                    metrics=(),
                ),
            ],
            id="missing-sw",
        ),
    ],
)
def test__check_trees(
    parameters: HWSWInventoryParameters, expected_results: Sequence[ActiveCheckResult]
) -> None:
    inventory_tree = MutableTree()
    inventory_tree.add(path=(), pairs=[{SDKey("a"): "A", SDKey("b"): "B"}])
    assert (
        list(
            _check_trees(
                parameters=parameters,
                inventory_tree=inventory_tree,
                status_data_tree=MutableTree(),
                previous_tree=ImmutableTree(),
            )
        )
        == expected_results
    )


def test__check_trees_hardware_or_software_changes() -> None:
    inventory_tree = MutableTree()
    inventory_tree.add(
        path=(SDNodeName("hardware"),),
        pairs=[{SDKey("h1"): "H 1", SDKey("h2"): "H 2"}],
    )
    inventory_tree.add(
        path=(SDNodeName("software"),),
        pairs=[{SDKey("s1"): "S 1", SDKey("s2"): "S 2"}],
    )
    inventory_tree.add(
        path=(SDNodeName("networking"),),
        pairs=[{SDKey("n1"): "N 1", SDKey("n2"): "N 2"}],
    )
    assert list(
        _check_trees(
            parameters=HWSWInventoryParameters(1, 2, 0, 3, 0, 1, 2, 0),
            inventory_tree=inventory_tree,
            status_data_tree=MutableTree(),
            previous_tree=ImmutableTree(),
        )
    ) == [
        ActiveCheckResult(
            state=0,
            summary="Found 6 inventory entries",
            details=(),
            metrics=(),
        ),
        ActiveCheckResult(
            state=2,
            summary="software changes",
            details=(),
            metrics=(),
        ),
        ActiveCheckResult(
            state=1,
            summary="hardware changes",
            details=(),
            metrics=(),
        ),
        ActiveCheckResult(
            state=3,
            summary="networking changes",
            details=(),
            metrics=(),
        ),
    ]


def test__create_trees_from_inventory_plugin_items_only_key_columns() -> None:
    trees = _create_trees_from_inventory_plugin_items(
        [
            ItemsOfInventoryPlugin(
                [
                    TableRow(
                        path=["path-to-node"],
                        key_columns={"key": "value"},
                    )
                ],
                None,
            ),
        ]
    )
    assert trees.inventory
    assert not trees.status_data


def test__create_trees_from_inventory_plugin_items_key_and_inventory_columns() -> None:
    trees = _create_trees_from_inventory_plugin_items(
        [
            ItemsOfInventoryPlugin(
                [
                    TableRow(
                        path=["path-to-node"],
                        key_columns={"kkey": "kvalue"},
                        inventory_columns={"ikey": "ivalue"},
                    )
                ],
                None,
            ),
        ]
    )
    assert trees.inventory
    assert not trees.status_data


def test__create_trees_from_inventory_plugin_items_key_and_status_columns() -> None:
    trees = _create_trees_from_inventory_plugin_items(
        [
            ItemsOfInventoryPlugin(
                [
                    TableRow(
                        path=["path-to-node"],
                        key_columns={"kkey": "kvalue"},
                        status_columns={"skey": "svalue"},
                    )
                ],
                None,
            ),
        ]
    )
    assert not trees.inventory
    assert trees.status_data


def test__create_trees_from_inventory_plugin_items() -> None:
    trees = _create_trees_from_inventory_plugin_items(
        [
            ItemsOfInventoryPlugin(
                [
                    TableRow(
                        path=["path-to-node"],
                        key_columns={"kkey": "kvalue"},
                        inventory_columns={"ikey": "ivalue"},
                        status_columns={"skey": "svalue"},
                    )
                ],
                None,
            ),
        ]
    )
    assert trees.inventory
    assert trees.status_data


def test_hwsw_inventory_parameters_from_raw_reads_the_rule_keys() -> None:
    assert HWSWInventoryParameters.from_raw(
        {
            "hw_changes": 1,
            "sw_changes": 2,
            "sw_missing": 3,
            "nw_changes": 0,
            "fail_status": 2,
            "new_labels": 0,
            "vanished_labels": 1,
            "changed_labels": 2,
        }
    ) == HWSWInventoryParameters(1, 2, 3, 0, 2, 0, 1, 2)


def test_hwsw_inventory_parameters_from_raw_defaults_missing_entries() -> None:
    assert HWSWInventoryParameters.from_raw({}) == HWSWInventoryParameters(0, 0, 0, 0, 1, 1, 0, 1)


def test_hwsw_inventory_parameters_from_raw_defaults_an_unusable_entry() -> None:
    assert HWSWInventoryParameters.from_raw({"hw_changes": ["not a state"]}) == (
        HWSWInventoryParameters(0, 0, 0, 0, 1, 1, 0, 1)
    )


def test_status_data_inventory_ends_when_its_time_is_up() -> None:
    def run_out_of_time(**_kw: object) -> Iterable[Attributes]:
        raise MKTimeout("the time of the job is up")

    host_name = HostName("heute")
    plugin_name = InventoryPluginName("data")

    with pytest.raises(MKTimeout):
        inventorize_status_data_of_real_host(
            host_name,
            inventory_parameters=lambda _host_name, _plugin: {},
            providers=make_providers(
                {
                    HostKey(host_name, SourceType.HOST): HostSections[AgentRawDataSection](
                        sections={SectionName("data"): [["x"]]}
                    )
                },
                {SectionName("data"): SectionPlugin.trivial(SectionName("data"))},
                error_handling=lambda _section_name, _raw_data: "",
                debug=False,
            ),
            inventory_plugins={
                plugin_name: InventoryPlugin(
                    name=plugin_name,
                    sections=[ParsedSectionName("data")],
                    function=run_out_of_time,
                    ruleset_name=None,
                    defaults={},
                    location=PluginLocation("test", "data"),
                )
            },
            run_plugin_names={plugin_name},
            debug=False,
        )
