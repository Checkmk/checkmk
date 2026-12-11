#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from cmk.agent_based.v2 import Metric, Service
from cmk.plugins.lib.temperature import TempParamDict
from cmk.plugins.pandacom.agent_based.pandacom_sys_temp import (
    check_pandacom_sys_temp,
    discover_pandacom_sys_temp,
    parse_pandacom_sys_temp,
)


def test_no_data_yields_no_section() -> None:
    assert parse_pandacom_sys_temp([]) is None


def test_system_temperature_is_discovered() -> None:
    section = parse_pandacom_sys_temp([["30"]])
    assert section is not None

    services = list(discover_pandacom_sys_temp(section))

    assert services == [Service(item="System")]


def test_system_temperature_reading_is_reported() -> None:
    section = parse_pandacom_sys_temp([["30"]])
    assert section is not None

    results = list(check_pandacom_sys_temp("System", TempParamDict(), section))

    assert Metric("temp", 30.0) in results
