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
def test_show_service_availability_reports_the_seconds_spent_in_each_state(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(
        mock_livestatus,
        [
            span("my-host", START, START + 3600, 2, service_description="CPU load"),
            span("my-host", START + 3600, END, 0, service_description="CPU load"),
        ],
    )

    with mock_livestatus:
        resp = clients.ServiceAvailability.get(
            host_name="my-host",
            service_name="CPU load",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
        )

    extensions = resp.json["extensions"]
    assert (extensions["service"], extensions["states"]["ok"], extensions["states"]["crit"]) == (
        "CPU load",
        82800,
        3600,
    )


@pytest.mark.usefixtures("request_context")
def test_show_service_availability_returns_404_for_a_service_without_history(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(
        mock_livestatus, [span("my-host", START, END, 0, service_description="Memory")]
    )

    with mock_livestatus:
        resp = clients.ServiceAvailability.get(
            host_name="my-host",
            service_name="CPU load",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
            expect_ok=False,
        )

    resp.assert_status_code(HTTPStatus.NOT_FOUND)


@pytest.mark.usefixtures("request_context")
def test_show_service_availability_finds_a_service_with_a_slash_in_its_name(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(
        mock_livestatus, [span("my-host", START, END, 0, service_description="Filesystem /")]
    )

    with mock_livestatus:
        resp = clients.ServiceAvailability.get(
            host_name="my-host",
            service_name="Filesystem /",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
        )

    assert resp.json["extensions"]["service"] == "Filesystem /"


@pytest.mark.usefixtures("request_context")
def test_show_service_availability_links_to_itself(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(
        mock_livestatus, [span("my-host", START, END, 0, service_description="Filesystem /")]
    )

    with mock_livestatus:
        resp = clients.ServiceAvailability.get(
            host_name="my-host",
            service_name="Filesystem /",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
        )

    assert resp.json["links"][0]["href"].endswith(
        "/objects/host/my-host/service_availability?service_name=Filesystem+%2F&site_id=NO_SITE"
    )


@pytest.mark.usefixtures("request_context")
def test_show_service_availability_asks_for_the_site_of_a_host_on_several_sites(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.add_table(
        "statehist",
        [span("my-host", START, END, 0, service_description="CPU load")],
        site="NO_SITE",
    )
    expect_statehist(
        mock_livestatus,
        [span("my-host", START, END, 2, service_description="CPU load")],
        site="remote",
    )

    with mock_livestatus:
        resp = clients.ServiceAvailability.get(
            host_name="my-host",
            service_name="CPU load",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
            expect_ok=False,
        )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("request_context")
def test_show_service_availability_asks_for_the_site_when_a_site_does_not_answer(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.make_site_unreachable("remote")
    expect_statehist(
        mock_livestatus, [span("my-host", START, END, 0, service_description="CPU load")]
    )

    with mock_livestatus:
        resp = clients.ServiceAvailability.get(
            host_name="my-host",
            service_name="CPU load",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
            expect_ok=False,
        )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("request_context")
def test_show_service_availability_identifies_the_service_by_its_site(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(
        mock_livestatus, [span("my-host", START, END, 0, service_description="CPU load")]
    )

    with mock_livestatus:
        resp = clients.ServiceAvailability.get(
            host_name="my-host",
            service_name="CPU load",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
        )

    assert (resp.json["domainType"], resp.json["id"], resp.json["extensions"]["site"]) == (
        "service_availability",
        "NO_SITE~my-host~CPU load",
        "NO_SITE",
    )


@pytest.mark.usefixtures("request_context")
def test_show_service_availability_reports_a_given_site_that_does_not_answer(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.make_site_unreachable("remote")

    with mock_livestatus:
        resp = clients.ServiceAvailability.get(
            host_name="my-host",
            service_name="CPU load",
            site_id="remote",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
            expect_ok=False,
        )

    resp.assert_status_code(HTTPStatus.SERVICE_UNAVAILABLE)
