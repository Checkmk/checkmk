#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.agent_based.v2 import Result, Service, State
from cmk.plugins.pandacom.agent_based.pandacom_fan import (
    check_pandacom_fan,
    discover_pandacom_fan,
    parse_pandacom_fan,
)


def test_fans_not_available_or_not_installed_are_not_discovered() -> None:
    section = parse_pandacom_fan([["1", "3"], ["2", "0"], ["3", "5"], ["4", "6"]])

    services = list(discover_pandacom_fan(section))

    assert services == [Service(item="1"), Service(item="4")]


@pytest.mark.parametrize(
    "fan_state, expected",
    [
        pytest.param("1", Result(state=State.OK, summary="Operational status: on"), id="on"),
        pytest.param("2", Result(state=State.CRIT, summary="Operational status: off"), id="off"),
        pytest.param("3", Result(state=State.OK, summary="Operational status: pass"), id="pass"),
        pytest.param("4", Result(state=State.CRIT, summary="Operational status: fail"), id="fail"),
        pytest.param("6", Result(state=State.OK, summary="Operational status: auto"), id="auto"),
    ],
)  # fmt: skip
def test_fan_status_maps_to_service_state(fan_state: str, expected: Result) -> None:
    section = parse_pandacom_fan([["1", fan_state]])

    results = list(check_pandacom_fan("1", section))

    assert results == [expected]


def test_missing_fan_yields_no_result() -> None:
    section = parse_pandacom_fan([["1", "3"]])

    results = list(check_pandacom_fan("2", section))

    assert results == []
