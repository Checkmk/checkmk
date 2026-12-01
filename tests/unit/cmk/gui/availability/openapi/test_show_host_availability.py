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
def test_show_host_availability_reports_the_seconds_spent_in_each_state(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(
        mock_livestatus,
        [span("my-host", START, START + 3600, 0), span("my-host", START + 3600, END, 1)],
    )

    with mock_livestatus:
        resp = clients.HostAvailability.get(
            host_name="my-host", time_range_from=TIME_FROM, time_range_until=TIME_UNTIL
        )

    extensions = resp.json["extensions"]
    assert extensions["states"] == {
        "up": 3600,
        "down": 82800,
        "unreach": 0,
        "flapping": 0,
        "in_downtime": 0,
        "outof_notification_period": 0,
        "outof_service_period": 0,
        "unmonitored": 0,
    }
    assert extensions["considered_duration"] == 86400
    assert [row["state_name"] for row in extensions["timeline"]] == ["up", "down"]


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_reports_time_in_downtime_apart_from_the_state(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(
        mock_livestatus,
        [
            span("my-host", START, START + 3600, 1, in_downtime=1),
            span("my-host", START + 3600, END, 0),
        ],
    )

    with mock_livestatus:
        resp = clients.HostAvailability.get(
            host_name="my-host", time_range_from=TIME_FROM, time_range_until=TIME_UNTIL
        )

    states = resp.json["extensions"]["states"]
    assert (states["in_downtime"], states["down"]) == (3600, 0)


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_returns_404_for_a_host_without_history(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(mock_livestatus, [span("other-host", START, END, 0)])

    with mock_livestatus:
        resp = clients.HostAvailability.get(
            host_name="my-host",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
            expect_ok=False,
        )

    resp.assert_status_code(HTTPStatus.NOT_FOUND)


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_rejects_a_time_without_timezone(
    clients: ClientRegistry,
) -> None:
    resp = clients.HostAvailability.get(
        host_name="my-host",
        time_range_from="2023-11-14T22:13:20",
        time_range_until=TIME_UNTIL,
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_asks_for_the_site_of_a_host_on_several_sites(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.add_table("statehist", [span("my-host", START, END, 0)], site="NO_SITE")
    expect_statehist(mock_livestatus, [span("my-host", START, END, 1)], site="remote")

    with mock_livestatus:
        resp = clients.HostAvailability.get(
            host_name="my-host",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
            expect_ok=False,
        )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_reports_the_host_on_the_given_site(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.add_table("statehist", [span("my-host", START, END, 0)], site="NO_SITE")
    expect_statehist(
        mock_livestatus, [span("my-host", START, END, 1)], site="remote", queried_sites=["remote"]
    )

    with mock_livestatus:
        resp = clients.HostAvailability.get(
            host_name="my-host",
            site_id="remote",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
        )

    assert (resp.json["extensions"]["site"], resp.json["extensions"]["states"]["down"]) == (
        "remote",
        86400,
    )


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_asks_for_the_site_when_a_site_does_not_answer(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.make_site_unreachable("remote")
    expect_statehist(mock_livestatus, [span("my-host", START, END, 0)])

    with mock_livestatus:
        resp = clients.HostAvailability.get(
            host_name="my-host",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
            expect_ok=False,
        )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_needs_the_permission_to_see_it(
    clients: ClientRegistry,
) -> None:
    clients.UserRole.clone(body={"role_id": "user", "new_role_id": "no_availability"})
    clients.UserRole.edit(
        role_id="no_availability",
        body={"new_permissions": {"general.see_availability": "no"}},
    )
    clients.User.create(
        username="no_availability_user",
        fullname="no_availability_user",
        customer=None,
        auth_option={"auth_type": "password", "password": "supersecretish"},
        roles=["no_availability"],
    )
    clients.HostAvailability.set_credentials("no_availability_user", "supersecretish")

    resp = clients.HostAvailability.get(
        host_name="my-host",
        time_range_from=TIME_FROM,
        time_range_until=TIME_UNTIL,
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.FORBIDDEN)


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_identifies_the_host_by_its_site(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(mock_livestatus, [span("my-host", START, END, 0)])

    with mock_livestatus:
        resp = clients.HostAvailability.get(
            host_name="my-host", time_range_from=TIME_FROM, time_range_until=TIME_UNTIL
        )

    assert (resp.json["domainType"], resp.json["id"], resp.json["extensions"]["site"]) == (
        "host_availability",
        "NO_SITE~my-host",
        "NO_SITE",
    )


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_links_to_itself(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(mock_livestatus, [span("my-host", START, END, 0)])

    with mock_livestatus:
        resp = clients.HostAvailability.get(
            host_name="my-host", time_range_from=TIME_FROM, time_range_until=TIME_UNTIL
        )

    assert resp.json["links"][0]["href"].endswith(
        "/objects/host_availability/my-host?site_id=NO_SITE"
    )


@pytest.mark.usefixtures("request_context")
def test_show_host_availability_reports_a_given_site_that_does_not_answer(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.make_site_unreachable("remote")

    with mock_livestatus:
        resp = clients.HostAvailability.get(
            host_name="my-host",
            site_id="remote",
            time_range_from=TIME_FROM,
            time_range_until=TIME_UNTIL,
            expect_ok=False,
        )

    resp.assert_status_code(HTTPStatus.SERVICE_UNAVAILABLE)
