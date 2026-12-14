#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.inventory.raw_paths import (
    InventoryPath,
    parse_internal_raw_path,
    parse_visible_raw_path,
    TreeSource,
)
from cmk.inventory.trees import SDKey, SDNodeName, SDPath


@pytest.mark.parametrize(
    "raw_path, expected_path, expected_node_name",
    [
        pytest.param(
            "",
            InventoryPath(
                path=(),
                source=TreeSource.node,
            ),
            "",
            id="empty",
        ),
        pytest.param(
            ".",
            InventoryPath(
                path=(),
                source=TreeSource.node,
            ),
            "",
            id="root",
        ),
        pytest.param(
            ".hardware.",
            InventoryPath(
                path=(SDNodeName("hardware"),),
                source=TreeSource.node,
            ),
            "hardware",
            id="node",
        ),
        pytest.param(
            ".hardware",
            InventoryPath(
                path=(),
                source=TreeSource.attributes,
                key=SDKey("hardware"),
            ),
            "",
            id="attribute of the root",
        ),
        pytest.param(
            ".hardware.cpu.",
            InventoryPath(
                path=(SDNodeName("hardware"), SDNodeName("cpu")),
                source=TreeSource.node,
            ),
            "cpu",
            id="nested node",
        ),
        pytest.param(
            ".hardware.cpu.model",
            InventoryPath(
                path=(SDNodeName("hardware"), SDNodeName("cpu")),
                source=TreeSource.attributes,
                key=SDKey("model"),
            ),
            "cpu",
            id="attribute",
        ),
        pytest.param(
            ".software.packages:",
            InventoryPath(
                path=(SDNodeName("software"), SDNodeName("packages")),
                source=TreeSource.table,
            ),
            "packages",
            id="table",
        ),
        pytest.param(
            ".hardware.memory.arrays:*.",
            InventoryPath(
                (
                    SDNodeName("hardware"),
                    SDNodeName("memory"),
                    SDNodeName("arrays"),
                    SDNodeName("*"),
                ),
                source=TreeSource.node,
            ),
            "*",
            id="node below a table",
        ),
        pytest.param(
            ".software.packages:17.name",
            InventoryPath(
                path=(SDNodeName("software"), SDNodeName("packages")),
                source=TreeSource.table,
                key=SDKey("name"),
            ),
            "packages",
            id="column of a table row",
        ),
        pytest.param(
            ".software.packages:*.name",
            InventoryPath(
                path=(SDNodeName("software"), SDNodeName("packages")),
                source=TreeSource.table,
                key=SDKey("name"),
            ),
            "packages",
            id="column of any table row",
        ),
        pytest.param(
            ".hardware.memory.arrays:*.devices:*.speed",
            InventoryPath(
                path=(
                    SDNodeName("hardware"),
                    SDNodeName("memory"),
                    SDNodeName("arrays"),
                    SDNodeName("*"),
                    SDNodeName("devices"),
                ),
                source=TreeSource.table,
                key=SDKey("speed"),
            ),
            "devices",
            id="column of a nested table",
        ),
        pytest.param(
            ".path:*.to.node.key",
            InventoryPath(
                path=(SDNodeName("path"), SDNodeName("*"), SDNodeName("to"), SDNodeName("node")),
                source=TreeSource.attributes,
                key=SDKey("key"),
            ),
            "node",
            id="attribute below a table",
        ),
    ],
)
def test_parse_internal_raw_path(
    raw_path: str, expected_path: InventoryPath, expected_node_name: str
) -> None:
    inventory_path = parse_internal_raw_path(raw_path)
    assert (inventory_path, inventory_path.node_name) == (expected_path, expected_node_name)


@pytest.mark.parametrize(
    "raw_path, expected_path",
    [
        pytest.param("", (), id="root"),
        pytest.param("path-to.node_1", ("path-to", "node_1"), id="nested node"),
    ],
)
def test_parse_visible_tree_path(raw_path: str, expected_path: SDPath) -> None:
    assert parse_visible_raw_path(raw_path) == expected_path
