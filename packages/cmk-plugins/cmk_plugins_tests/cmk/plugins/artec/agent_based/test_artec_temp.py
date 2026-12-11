#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import pytest

from cmk.agent_based.v2 import Metric, Service
from cmk.plugins.artec.agent_based import artec_temp
from cmk.plugins.artec.agent_based.artec_temp import (
    check_artec_temp,
    discover_artec_temp,
    parse_artec_temp,
)
from cmk.plugins.lib.temperature import TempParamDict


@pytest.fixture(name="value_store")
def fixture_value_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    value_store: dict[str, object] = {}
    monkeypatch.setattr(artec_temp, "get_value_store", lambda: value_store)
    return value_store


def test_disk_temperature_service_is_discovered() -> None:
    section = parse_artec_temp([["33"]])

    services = list(discover_artec_temp(section))

    assert services == [Service(item="Disk")]


@pytest.mark.usefixtures("value_store")
def test_disk_temperature_is_reported() -> None:
    section = parse_artec_temp([["33"]])

    results = list(check_artec_temp("Disk", TempParamDict(), section))

    assert Metric("temp", 33.0) in results
