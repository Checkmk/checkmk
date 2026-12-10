#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.agent_based.v2 import StringTable
from cmk.base.legacy_checks.checkpoint_tunnels import (
    check_checkpoint_tunnels,
    inventory_checkpoint_tunnels,
    parse_checkpoint_tunnels,
)

_DEFAULT_PARAMS = {
    "Active": 0,
    "Destroy": 1,
    "Idle": 0,
    "Phase1": 2,
    "Down": 2,
    "Init": 1,
}


def _check(item: str, string_table: StringTable) -> list[tuple[int, str]]:
    return list(
        check_checkpoint_tunnels(item, _DEFAULT_PARAMS, parse_checkpoint_tunnels(string_table))
    )


def test_inventory_checkpoint_tunnels() -> None:
    section = parse_checkpoint_tunnels([["peer1", "3"], ["peer2", "Tunnel1 : 131"]])
    assert list(inventory_checkpoint_tunnels(section)) == [
        ("peer1", {}),
        ("peer2", {}),
    ]


@pytest.mark.parametrize(
    "status, expected",
    [
        pytest.param("3", [(0, "Active")], id="numeric"),
        pytest.param("Tunnel1 : 3", [(0, "Tunnel1: Active")], id="single-sub-tunnel"),
        pytest.param(
            "Tunnel1 : 3 , Tunnel2 : 131",
            [(0, "Tunnel1: Active"), (2, "Tunnel2: Down")],
            id="several-sub-tunnels",
        ),
        pytest.param("7", [(3, "Unknown tunnel status: 7")], id="unknown-code"),
        pytest.param(
            "Tunnel1 : 7",
            [(3, "Tunnel1: Unknown tunnel status: 7")],
            id="unknown-sub-tunnel-code",
        ),
    ],
)
def test_check_checkpoint_tunnels(status: str, expected: list[tuple[int, str]]) -> None:
    assert _check("peer1", [["peer1", status]]) == expected


def test_check_checkpoint_tunnels_vanished_item() -> None:
    assert _check("gone", [["peer1", "3"]]) == []
