#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence

import pytest

from cmk.inventory.delta import compare_trees, ImmutableDeltaTable, SDDeltaValue
from cmk.inventory.serialization import deserialize_tree
from cmk.inventory.trees import ImmutableTree, MutableTree, SDKey, SDNodeName
from cmk_inventory_tests.unit._fixtures import (
    empty_immutable_tree,
    filled_immutable_tree,
    immutable_tree,
)


@pytest.mark.parametrize(
    "left, right, expected_counts",
    [
        pytest.param(empty_immutable_tree(), empty_immutable_tree(), (0, 0, 0), id="empty-itself"),
        pytest.param(
            filled_immutable_tree(), filled_immutable_tree(), (0, 0, 0), id="filled-itself"
        ),
        pytest.param(empty_immutable_tree(), filled_immutable_tree(), (0, 0, 12), id="all-removed"),
        pytest.param(filled_immutable_tree(), empty_immutable_tree(), (12, 0, 0), id="all-new"),
    ],
)
def test_compare_trees_counts_new_changed_and_removed_entries(
    left: ImmutableTree, right: ImmutableTree, expected_counts: tuple[int, int, int]
) -> None:
    stats = compare_trees(left, right).get_stats()
    assert (stats["new"], stats["changed"], stats["removed"]) == expected_counts


@pytest.mark.parametrize(
    "previous_pairs, current_pairs, result",
    [
        pytest.param({}, {}, (0, 0, 0), id="both empty"),
        pytest.param({"k0": "v0"}, {"k0": "v0"}, (0, 0, 0), id="unchanged"),
        pytest.param({"k0": "v0"}, {}, (0, 0, 1), id="pair removed"),
        pytest.param({}, {"k0": "v0"}, (1, 0, 0), id="pair new"),
        pytest.param({"k0": "v00"}, {"k0": "v01"}, (0, 1, 0), id="value changed"),
        pytest.param(
            {
                "k0": "v0",
                "k1": "v1",
            },
            {"k1": "v1"},
            (0, 0, 1),
            id="one of two pairs removed",
        ),
        pytest.param(
            {"k1": "v1"},
            {
                "k0": "v0",
                "k1": "v1",
            },
            (1, 0, 0),
            id="second pair new",
        ),
        pytest.param(
            {
                "k0": "v00",
                "k1": "v1",
            },
            {
                "k0": "v01",
                "k1": "v1",
            },
            (0, 1, 0),
            id="one of two values changed",
        ),
    ],
)
def test_compare_trees_counts_pair_changes(
    previous_pairs: Mapping[SDKey, str],
    current_pairs: Mapping[SDKey, str],
    result: tuple[int, int, int],
) -> None:
    previous_tree = MutableTree()
    previous_tree.add(path=(), pairs=[previous_pairs])

    current_tree = MutableTree()
    current_tree.add(path=(), pairs=[current_pairs])

    stats = compare_trees(immutable_tree(current_tree), immutable_tree(previous_tree)).get_stats()
    assert (stats["new"], stats["changed"], stats["removed"]) == result


@pytest.mark.parametrize(
    "previous_rows, current_rows, result",
    [
        pytest.param([], [], (0, 0, 0), id="both empty"),
        pytest.param([{"id": "1", "val": 0}], [], (0, 0, 2), id="row removed"),
        pytest.param([], [{"id": "1", "val": 0}], (2, 0, 0), id="row new"),
        pytest.param([{"id": "1", "val": 0}], [{"id": "1", "val": 0}], (0, 0, 0), id="unchanged"),
        pytest.param(
            [{"id": "1", "val": 0}, {"id": "2", "val": 1}],
            [{"id": "1", "val": 0}],
            (0, 0, 2),
            id="one of two rows removed",
        ),
        pytest.param(
            [{"id": "1", "val": 0}],
            [{"id": "1", "val": 0}, {"id": "2", "val": 1}],
            (2, 0, 0),
            id="second row new",
        ),
        pytest.param(
            [{"id": "1", "val1": 1}],
            [{"id": "1", "val1": 1, "val2": 1}],
            (1, 0, 0),
            id="column new",
        ),
        pytest.param(
            [{"id": "1", "val": 0}], [{"id": "1", "val": 1}], (0, 1, 0), id="value changed"
        ),
        pytest.param(
            [{"id": "1", "val1": 1, "val2": -1}],
            [{"id": "1", "val1": 1}],
            (0, 0, 1),
            id="column removed",
        ),
        pytest.param(
            [{"id": "1", "val1": 0}, {"id": "2", "val1": 0, "val2": 0}, {"id": "3", "val1": 0}],
            [{"id": "1", "val1": 1}, {"id": "2", "val1": 0}, {"id": "3", "val1": 0, "val2": 1}],
            (1, 1, 1),
            id="new, changed and removed columns",
        ),
        pytest.param(
            [{"id": "1", "val1": 1}, {"id": "2", "val1": 1}],
            [{"id": "1", "val1": 1, "val2": -1}, {"id": "2", "val1": 1, "val2": -1}],
            (2, 0, 0),
            id="column new in each row",
        ),
        pytest.param(
            [{"id": "1", "val": 1}, {"id": "2", "val": 3}],
            [{"id": "1", "val": 2}, {"id": "2", "val": 4}],
            (0, 2, 0),
            id="value changed in each row",
        ),
        pytest.param(
            [{"id": "1", "val1": 1, "val2": -1}, {"id": "2", "val1": 1, "val2": -1}],
            [{"id": "1", "val1": 1}, {"id": "2", "val1": 1}],
            (0, 0, 2),
            id="column removed in each row",
        ),
        pytest.param(
            [{"id": "2", "val": 1}, {"id": "3", "val": 3}, {"id": "1", "val": 0}],
            [{"id": "2", "val": 2}, {"id": "1", "val": 0}, {"id": "3", "val": 4}],
            (0, 2, 0),
            id="values changed in reordered rows",
        ),
        pytest.param(
            [{"id": "1", "val": 1}, {"id": "2", "val": 3}, {"id": "3", "val": 0}],
            [
                {"id": "0", "val": 2},
                {"id": "1", "val": 0},
                {"id": "2", "val": 4},
                {"id": "3", "val": 1},
            ],
            (2, 3, 0),
            id="rows new and changed",
        ),
    ],
)
def test_compare_trees_counts_row_changes(
    previous_rows: Sequence[Mapping[SDKey, str | int]],
    current_rows: Sequence[Mapping[SDKey, str | int]],
    result: tuple[int, int, int],
) -> None:
    previous_tree = MutableTree()
    previous_tree.add(path=(), key_columns=[SDKey("id")], rows=previous_rows)

    current_tree = MutableTree()
    current_tree.add(path=(), key_columns=[SDKey("id")], rows=current_rows)

    stats = compare_trees(immutable_tree(current_tree), immutable_tree(previous_tree)).get_stats()
    assert (stats["new"], stats["changed"], stats["removed"]) == result


@pytest.mark.parametrize(
    "previous_row, current_row, expected_keys",
    [
        pytest.param({}, {}, set(), id="both empty"),
        pytest.param({"id": "id", "val": "val"}, {"id": "id", "val": "val"}, set(), id="unchanged"),
        pytest.param({"id": "id", "val": "val"}, {"id": "id"}, {"id", "val"}, id="removed column"),
        pytest.param({"id": "id"}, {"id": "id", "val": "val"}, {"id", "val"}, id="new column"),
        pytest.param(
            {"id": "id1", "val": "val"},
            {"id": "id2", "val": "val"},
            {"id", "val"},
            id="different id",
        ),
    ],
)
def test_compare_trees_lists_the_keys_of_changed_rows(
    previous_row: Mapping[SDKey, str],
    current_row: Mapping[SDKey, str],
    expected_keys: set[str],
) -> None:
    previous_tree = MutableTree()
    previous_tree.add(path=(), key_columns=[SDKey("id")], rows=[previous_row])

    current_tree = MutableTree()
    current_tree.add(path=(), key_columns=[SDKey("id")], rows=[current_row])

    delta_tree = compare_trees(immutable_tree(current_tree), immutable_tree(previous_tree))
    assert {*r for r in delta_tree.table.rows} == expected_keys


def test_compare_trees_reports_new_removed_and_changed_pairs() -> None:
    assert compare_trees(
        deserialize_tree(
            {
                "Attributes": {"Pairs": {"key1": "val1", "key2": "val2", "key4": "val4-new"}},
                "Table": {},
                "Nodes": {},
            }
        ),
        deserialize_tree(
            {
                "Attributes": {"Pairs": {"key1": "val1", "key3": "val3", "key4": "val4-old"}},
                "Table": {},
                "Nodes": {},
            }
        ),
    ).attributes.pairs == {
        SDKey("key2"): SDDeltaValue(old=None, new="val2"),
        SDKey("key3"): SDDeltaValue(old="val3", new=None),
        SDKey("key4"): SDDeltaValue(old="val4-old", new="val4-new"),
    }


def test_compare_trees_reports_a_changed_row_with_its_unchanged_values() -> None:
    assert compare_trees(
        deserialize_tree(
            {
                "Attributes": {},
                "Table": {
                    "KeyColumns": ["key1"],
                    "Rows": [{"key1": "val1", "key2": "val2", "key4": "val4-new"}],
                },
                "Nodes": {},
            }
        ),
        deserialize_tree(
            {
                "Attributes": {},
                "Table": {
                    "KeyColumns": ["key1"],
                    "Rows": [{"key1": "val1", "key3": "val3", "key4": "val4-old"}],
                },
                "Nodes": {},
            }
        ),
    ).table.rows == [
        {
            SDKey("key1"): SDDeltaValue(old="val1", new="val1"),
            SDKey("key2"): SDDeltaValue(old=None, new="val2"),
            SDKey("key3"): SDDeltaValue(old="val3", new=None),
            SDKey("key4"): SDDeltaValue(old="val4-old", new="val4-new"),
        }
    ]


def test_a_node_only_in_the_previous_tree_is_removed() -> None:
    previous_tree = MutableTree()
    previous_tree.add(path=(SDNodeName("node"),), pairs=[{SDKey("key"): "value"}])

    delta_tree = compare_trees(ImmutableTree(), immutable_tree(previous_tree))

    assert delta_tree.get_tree((SDNodeName("node"),)).attributes.pairs == {
        SDKey("key"): SDDeltaValue(old="value", new=None)
    }


def test_an_unchanged_table_has_no_key_columns() -> None:
    previous_tree = MutableTree()
    previous_tree.add(
        path=(),
        pairs=[{SDKey("key"): "old"}],
        key_columns=[SDKey("id")],
        rows=[{SDKey("id"): "1", SDKey("value"): "same"}],
    )
    current_tree = MutableTree()
    current_tree.add(
        path=(),
        pairs=[{SDKey("key"): "new"}],
        key_columns=[SDKey("id")],
        rows=[{SDKey("id"): "1", SDKey("value"): "same"}],
    )

    assert (
        compare_trees(immutable_tree(current_tree), immutable_tree(previous_tree)).table
        == ImmutableDeltaTable()
    )
