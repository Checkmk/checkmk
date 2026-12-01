#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

import pytest

from cmk.livestatus_client.testing import MockLiveStatusConnection
from tests.testlib.unit.rest_api_client import ClientRegistry
from tests.unit.cmk.gui.availability.openapi.testlib import (
    END,
    expect_statehist,
    span,
    START,
    TIME_FROM,
    TIME_UNTIL,
)


@pytest.mark.usefixtures("request_context")
def test_list_service_availability_reports_every_service_of_the_host(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(
        mock_livestatus,
        [
            span("my-host", START, END, 0, service_description="CPU load"),
            span("my-host", START, END, 1, service_description="Memory"),
            span("other-host", START, END, 2, service_description="CPU load"),
        ],
        queried_sites=["NO_SITE"],
    )

    with mock_livestatus:
        resp = clients.ServiceAvailability.list_all(
            site_id="NO_SITE",
            host_name="my-host",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
        )

    assert {
        obj["extensions"]["service"]: obj["extensions"]["states"]["ok"]
        for obj in resp.json["value"]
    } == {"CPU load": 86400, "Memory": 0}


@pytest.mark.usefixtures("request_context")
def test_list_service_availability_returns_empty_collection(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(mock_livestatus, [], queried_sites=["NO_SITE"])

    with mock_livestatus:
        resp = clients.ServiceAvailability.list_all(
            site_id="NO_SITE",
            host_name="my-host",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
        )

    assert resp.json["value"] == []


@pytest.mark.usefixtures("request_context")
def test_list_service_availability_names_a_site_that_does_not_answer(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.make_site_unreachable("remote")

    with mock_livestatus:
        resp = clients.ServiceAvailability.list_all(
            site_id="remote",
            host_name="my-host",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
        )

    assert resp.json["extensions"] == {"unreachable_sites": ["remote"], "incomplete": True}


@pytest.mark.parametrize(
    "site_id, host_name",
    [pytest.param(None, "my-host", id="site_id"), pytest.param("NO_SITE", None, id="host_name")],
)
@pytest.mark.usefixtures("request_context")
def test_list_service_availability_requires_site_and_host(
    clients: ClientRegistry,
    site_id: str | None,
    host_name: str | None,
) -> None:
    resp = clients.ServiceAvailability.list_all(
        site_id=site_id,
        host_name=host_name,
        time_range_from=TIME_FROM,
        time_range_until=TIME_UNTIL,
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
