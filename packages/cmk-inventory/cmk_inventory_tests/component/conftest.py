#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping
from pathlib import Path

import pytest

from cmk.inventory.serialization import SDRawTree
from cmk.inventory.tree_store import TreeStore
from cmk.inventory.trees import RetentionInterval, SDKey, SDRowIdent


@pytest.fixture(name="sample_tree_store")
def _sample_tree_store() -> TreeStore:
    return TreeStore(Path(__file__).parent / "tree_test_data")


@pytest.fixture(name="tree_with_table_retentions")
def _tree_with_table_retentions() -> SDRawTree:
    return SDRawTree(
        Attributes={},
        Table={
            "KeyColumns": [SDKey("kc")],
            "Rows": [{SDKey("kc"): "KC", SDKey("c1"): "C1"}],
            "Retentions": {("KC",): {SDKey("c1"): (1, 2, 3, "current")}},
        },
        Nodes={},
    )


@pytest.fixture(name="table_retentions")
def _table_retentions() -> Mapping[SDRowIdent, Mapping[SDKey, RetentionInterval]]:
    return {("KC",): {SDKey("c1"): RetentionInterval(1, 2, 3, "current")}}
