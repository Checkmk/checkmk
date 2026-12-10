#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.agent_based.v2 import Result, Service, State, StringTable
from cmk.plugins.checkpoint.agent_based.checkpoint_tunnels import (
    check_checkpoint_tunnels,
    discover_checkpoint_tunnels,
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


def _check(item: str, string_table: StringTable) -> list[Result]:
    return [
        r
        for r in check_checkpoint_tunnels(
            item, _DEFAULT_PARAMS, parse_checkpoint_tunnels(string_table)
        )
        if isinstance(r, Result)
    ]


def test_discover_checkpoint_tunnels() -> None:
    section = parse_checkpoint_tunnels([["peer1", "3"], ["peer2", "Tunnel1 : 131"]])
    assert list(discover_checkpoint_tunnels(section)) == [
        Service(item="peer1"),
        Service(item="peer2"),
    ]


@pytest.mark.parametrize(
    "status, expected",
    [
        pytest.param("3", [Result(state=State.OK, summary="Active")], id="numeric"),
        pytest.param(
            "Tunnel1 : 3",
            [Result(state=State.OK, summary="Tunnel1: Active")],
            id="single-sub-tunnel",
        ),
        pytest.param(
            "Tunnel1 : 3 , Tunnel2 : 131",
            [
                Result(state=State.OK, summary="Tunnel1: Active"),
                Result(state=State.CRIT, summary="Tunnel2: Down"),
            ],
            id="several-sub-tunnels",
        ),
        pytest.param(
            "7",
            [Result(state=State.UNKNOWN, summary="Unknown tunnel status: 7")],
            id="unknown-code",
        ),
        pytest.param(
            "Tunnel1 : 7",
            [Result(state=State.UNKNOWN, summary="Tunnel1: Unknown tunnel status: 7")],
            id="unknown-sub-tunnel-code",
        ),
    ],
)
def test_check_checkpoint_tunnels(status: str, expected: list[Result]) -> None:
    assert _check("peer1", [["peer1", status]]) == expected


def test_check_checkpoint_tunnels_vanished_item() -> None:
    assert _check("gone", [["peer1", "3"]]) == []
