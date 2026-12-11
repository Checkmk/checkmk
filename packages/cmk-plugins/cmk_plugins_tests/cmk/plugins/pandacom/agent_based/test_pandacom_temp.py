#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import pytest

from cmk.agent_based.v2 import Metric, Service
from cmk.plugins.lib.temperature import TempParamDict
from cmk.plugins.pandacom.agent_based import pandacom_temp
from cmk.plugins.pandacom.agent_based.pandacom_temp import (
    check_pandacom_module_temp,
    discover_pandacom_module_temp,
    parse_pandacom_temp,
)

# slot, temperature, device warning level, device critical level
_STRING_TABLE = [["4", "30", "45", "60"], ["5", "38", "50", "70"]]


@pytest.fixture(name="value_store")
def fixture_value_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    value_store: dict[str, object] = {}
    monkeypatch.setattr(pandacom_temp, "get_value_store", lambda: value_store)
    return value_store


def test_one_service_per_module_slot_is_discovered() -> None:
    section = parse_pandacom_temp(_STRING_TABLE)

    services = list(discover_pandacom_module_temp(section))

    assert services == [Service(item="4"), Service(item="5")]


@pytest.mark.usefixtures("value_store")
def test_module_reading_is_checked_against_its_device_levels() -> None:
    section = parse_pandacom_temp(_STRING_TABLE)

    results = list(
        check_pandacom_module_temp("5", TempParamDict(device_levels_handling="devdefault"), section)
    )

    assert Metric("temp", 38.0, levels=(50.0, 70.0)) in results


def test_missing_module_yields_no_result() -> None:
    section = parse_pandacom_temp(_STRING_TABLE)

    results = list(check_pandacom_module_temp("6", TempParamDict(), section))

    assert results == []
