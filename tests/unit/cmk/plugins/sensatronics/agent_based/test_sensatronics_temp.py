#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import pytest

from cmk.agent_based.v2 import Metric, Service, StringTable
from cmk.plugins.lib.temperature import TempParamDict
from cmk.plugins.sensatronics.agent_based import sensatronics_temp
from cmk.plugins.sensatronics.agent_based.sensatronics_temp import (
    check_sensatronics_temp,
    discover_sensatronics_temp,
    parse_sensatronics_temp,
)


def _string_table(*tables: StringTable) -> list[StringTable]:
    """One table of (sensor name, reading) rows per probe slot, 16 slots in total."""
    return [*tables, *([[]] * (16 - len(tables)))]


@pytest.fixture(name="value_store")
def fixture_value_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    value_store: dict[str, object] = {}
    monkeypatch.setattr(sensatronics_temp, "get_value_store", lambda: value_store)
    return value_store


def test_sensors_are_discovered_per_probe_slot() -> None:
    section = parse_sensatronics_temp(_string_table([["Probe", "21.5"]], [["Probe", "22.0"]]))

    services = list(discover_sensatronics_temp(section))

    assert services == [Service(item="0.Probe"), Service(item="1.Probe")]


def test_sensor_without_numeric_reading_is_not_discovered() -> None:
    section = parse_sensatronics_temp(_string_table([["Probe", "n/a"]]))

    services = list(discover_sensatronics_temp(section))

    assert services == []


@pytest.mark.usefixtures("value_store")
def test_sensor_temperature_is_reported() -> None:
    section = parse_sensatronics_temp(_string_table([["Probe", "21.5"]]))

    results = list(check_sensatronics_temp("0.Probe", TempParamDict(), section))

    assert Metric("temp", 21.5) in results


def test_missing_sensor_yields_no_result() -> None:
    section = parse_sensatronics_temp(_string_table([["Probe", "21.5"]]))

    results = list(check_sensatronics_temp("1.Probe", TempParamDict(), section))

    assert results == []
