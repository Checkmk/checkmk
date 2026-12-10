#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence

import pytest

from cmk.ccc.hostaddress import HostName
from cmk.inventory.merging import merge_trees
from cmk.inventory.trees import ImmutableTree, SDNodeName
from cmk_inventory_tests.component._fixtures import sample_tree_store


def _is_filled(tree: ImmutableTree, kind: str, path: Sequence[str]) -> bool:
    node = tree.get_tree(tuple(SDNodeName(p) for p in path))
    match kind:
        case "attributes":
            return len(node.attributes) > 0
        case "table":
            return len(node.table) > 0
        case _:
            return bool(node)


@pytest.mark.parametrize(
    "tree_name, filled",
    [
        (
            HostName("tree_old_arrays"),
            [
                ("node", ["hardware"]),
                ("node", ["networking"]),
                ("attributes", ["hardware", "memory", "arrays", "0"]),
                ("table", ["hardware", "memory", "arrays", "0", "devices"]),
                ("table", ["hardware", "memory", "arrays", "1", "others"]),
            ],
        ),
        (
            HostName("tree_new_memory"),
            [
                ("node", ["hardware"]),
                ("node", ["networking"]),
                ("attributes", ["hardware", "memory"]),
            ],
        ),
        (
            HostName("tree_new_interfaces"),
            [
                ("node", ["hardware"]),
                ("node", ["networking"]),
                ("node", ["software"]),
                ("table", ["hardware", "components", "backplanes"]),
                ("table", ["hardware", "components", "chassis"]),
                ("table", ["hardware", "components", "containers"]),
                ("table", ["hardware", "components", "fans"]),
                ("table", ["hardware", "components", "modules"]),
                ("table", ["hardware", "components", "others"]),
                ("table", ["hardware", "components", "psus"]),
                ("table", ["hardware", "components", "sensors"]),
                ("attributes", ["hardware", "system"]),
                ("attributes", ["software", "applications", "check_mk", "cluster"]),
                ("attributes", ["software", "os"]),
            ],
        ),
    ],
)
def test_merged_tree_keeps_the_content_of_the_right_tree(
    tree_name: HostName, filled: Sequence[tuple[str, Sequence[str]]]
) -> None:
    tree_store = sample_tree_store()
    tree = merge_trees(
        tree_store.load_inventory_tree(host_name=HostName("tree_old_addresses")),
        tree_store.load_inventory_tree(host_name=tree_name),
    )
    assert [(kind, path) for kind, path in filled if not _is_filled(tree, kind, path)] == []


def test_merged_tree_contains_the_status_data_table() -> None:
    tree_store = sample_tree_store()
    table = (
        merge_trees(
            tree_store.load_inventory_tree(host_name=HostName("tree_inv")),
            tree_store.load_inventory_tree(host_name=HostName("tree_status")),
        )
        .get_tree((SDNodeName("foobar"),))
        .table
    )
    assert (len(table), len(table.rows)) == (19, 5)
