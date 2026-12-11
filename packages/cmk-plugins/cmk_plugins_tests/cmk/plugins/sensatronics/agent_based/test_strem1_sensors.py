#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import pytest

from cmk.agent_based.v2 import Metric, Result, Service, State, StringTable
from cmk.plugins.sensatronics.agent_based.strem1_sensors import (
    check_strem1_sensors,
    discover_strem1_sensors,
    parse_strem1_sensors,
)


def _string_table(temperature: str = "24.0") -> list[StringTable]:
    """Temperature unit, then one column per sensor group: name, then (type, value, raw) per sensor.

    The second group is not plugged in, which the device reports as -999.9.
    """
    return [
        [["C"]],
        [
            ["Sensor 1", "Sensor 2"],
            ["Temperature", "Temperature"],
            [temperature, "-999.9"],
            ["240", "-9999"],
            ["Humidity", "Humidity"],
            ["45.0", "-999.9"],
            ["450", "-9999"],
        ],
    ]


def test_plugged_in_sensors_are_discovered() -> None:
    section = parse_strem1_sensors(_string_table())

    services = list(discover_strem1_sensors(section))

    assert services == [Service(item="Sensor 1 Temperature"), Service(item="Sensor 1 Humidity")]


def test_temperature_is_reported_in_the_device_unit() -> None:
    section = parse_strem1_sensors(_string_table())

    results = list(check_strem1_sensors("Sensor 1 Temperature", section))

    assert results == [
        Result(state=State.OK, summary="Temperature is: 24.0C (warn at 28.0C, crit at 32.0C)"),
        Metric("temperature", 24.0, levels=(28.0, 32.0)),
    ]


@pytest.mark.parametrize(
    "temperature, expected_state",
    [
        pytest.param("27.9", State.OK, id="below warn"),
        pytest.param("28.0", State.WARN, id="at warn"),
        pytest.param("32.0", State.CRIT, id="at crit"),
    ],
)
def test_temperature_state_follows_fixed_levels(temperature: str, expected_state: State) -> None:
    section = parse_strem1_sensors(_string_table(temperature))

    result, *_ = check_strem1_sensors("Sensor 1 Temperature", section)

    assert isinstance(result, Result) and result.state is expected_state


def test_humidity_is_reported_without_levels() -> None:
    section = parse_strem1_sensors(_string_table())

    results = list(check_strem1_sensors("Sensor 1 Humidity", section))

    assert results == [
        Result(state=State.OK, summary="Humidity is: 45.0%"),
        Metric("humidity", 45.0),
    ]


def test_missing_sensor_is_unknown() -> None:
    section = parse_strem1_sensors(_string_table())

    results = list(check_strem1_sensors("Sensor 3 Temperature", section))

    assert results == [Result(state=State.UNKNOWN, summary="Sensor not found")]
