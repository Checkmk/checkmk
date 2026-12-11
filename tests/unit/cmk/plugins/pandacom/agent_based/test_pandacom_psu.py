#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.agent_based.v2 import Result, Service, State, StringTable
from cmk.plugins.pandacom.agent_based.pandacom_psu import (
    check_pandacom_psu,
    discover_pandacom_psu,
    parse_pandacom_psu,
)


def _string_table(
    psu1: tuple[str, str] = ("8", "3"),
    psu2: tuple[str, str] = ("8", "3"),
    psu3: tuple[str, str] = ("0", "0"),
) -> StringTable:
    """One row per OID below SPEEDCARRIER-MIB::nmCarrier, psuN = (type, status)."""
    return [
        ["M9-2"],  # nmCarrierName
        ["4"],  # nmCarrierType
        [psu1[1]],  # nmPSU1Status
        [psu2[1]],  # nmPSU2Status
        ["3"],  # nmFanState
        [psu1[0]],  # nmCarrierPSU1Type
        [psu2[0]],  # nmCarrierPSU2Type
        [""],  # nmCarrierPSU1Text
        [""],  # nmCarrierPSU2Text
        [""],  # nmCarrierPSU3Text
        [psu3[0]],  # nmCarrierPSU3Type
        [psu3[1]],  # nmPSU3Status
    ]


def test_no_data_yields_no_section() -> None:
    assert parse_pandacom_psu([]) is None


def test_psus_not_installed_or_not_available_are_not_discovered() -> None:
    section = parse_pandacom_psu(
        _string_table(psu1=("8", "3"), psu2=("0", "0"), psu3=("255", "255"))
    )
    assert section is not None

    services = list(discover_pandacom_psu(section))

    assert services == [Service(item="1")]


def test_third_psu_is_discovered_when_installed() -> None:
    section = parse_pandacom_psu(_string_table(psu3=("10", "3")))
    assert section is not None

    services = list(discover_pandacom_psu(section))

    assert services == [Service(item="1"), Service(item="2"), Service(item="3")]


@pytest.mark.parametrize(
    "status, expected_state, expected_text",
    [
        pytest.param("1", State.CRIT, "fail", id="fail"),
        pytest.param("2", State.WARN, "temperature warning", id="temperature warning"),
        pytest.param("3", State.OK, "pass", id="pass"),
    ],
)
def test_psu_status_maps_to_service_state(
    status: str, expected_state: State, expected_text: str
) -> None:
    section = parse_pandacom_psu(_string_table(psu2=("8", status)))
    assert section is not None

    results = list(check_pandacom_psu("2", section))

    assert results == [
        Result(
            state=expected_state,
            summary=f"[230 V AC 250 W] Operational status: {expected_text}",
        )
    ]


@pytest.mark.parametrize(
    "psu_type, expected_name",
    [
        pytest.param("9", "48 V DC 1100 W", id="1100 W DC, werk 14691"),
        pytest.param("10", "230 V AC 1100 W", id="1100 W AC, werk 14691"),
        pytest.param("65025", "48 V DC 60 W", id="first extended type, werk 16167"),
        pytest.param("65033", "230 V AC 1200W 1 UH", id="last extended type, werk 16167"),
    ],
)
def test_psu_type_is_reported_by_name(psu_type: str, expected_name: str) -> None:
    section = parse_pandacom_psu(_string_table(psu1=(psu_type, "3")))
    assert section is not None

    results = list(check_pandacom_psu("1", section))

    assert results == [
        Result(state=State.OK, summary=f"[{expected_name}] Operational status: pass")
    ]
