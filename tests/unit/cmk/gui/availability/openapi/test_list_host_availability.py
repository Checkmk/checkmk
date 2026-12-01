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
def test_list_host_availability_reports_every_host(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(
        mock_livestatus, [span("up-host", START, END, 0), span("down-host", START, END, 1)]
    )

    with mock_livestatus:
        resp = clients.HostAvailability.list_all(
            time_range_from=TIME_FROM, time_range_until=TIME_UNTIL
        )

    assert {
        obj["extensions"]["host"]: (
            obj["extensions"]["states"]["up"],
            obj["extensions"]["states"]["down"],
        )
        for obj in resp.json["value"]
    } == {"up-host": (86400, 0), "down-host": (0, 86400)}


@pytest.mark.usefixtures("request_context")
def test_list_host_availability_queries_only_the_given_site(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.add_table("statehist", [span("local-host", START, END, 0)], site="NO_SITE")
    expect_statehist(
        mock_livestatus,
        [span("remote-host", START, END, 0)],
        site="remote",
        queried_sites=["remote"],
    )

    with mock_livestatus:
        resp = clients.HostAvailability.list_all(
            site_id="remote", time_range_from=TIME_FROM, time_range_until=TIME_UNTIL
        )

    assert [obj["extensions"]["host"] for obj in resp.json["value"]] == ["remote-host"]


@pytest.mark.usefixtures("request_context")
def test_list_host_availability_returns_empty_collection(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(mock_livestatus, [])

    with mock_livestatus:
        resp = clients.HostAvailability.list_all(
            time_range_from=TIME_FROM, time_range_until=TIME_UNTIL
        )

    assert resp.json["value"] == []


@pytest.mark.usefixtures("request_context")
def test_list_host_availability_names_a_site_that_does_not_answer(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.make_site_unreachable("remote")
    expect_statehist(mock_livestatus, [])

    with mock_livestatus:
        resp = clients.HostAvailability.list_all(
            time_range_from=TIME_FROM, time_range_until=TIME_UNTIL
        )

    assert resp.json["extensions"] == {"unreachable_sites": ["remote"], "incomplete": True}


@pytest.mark.usefixtures("request_context")
def test_list_host_availability_rejects_inverted_time_range(
    clients: ClientRegistry,
) -> None:
    resp = clients.HostAvailability.list_all(
        time_range_from=TIME_UNTIL,
        time_range_until=TIME_FROM,
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


def _flapping_history(spans: int) -> list[dict[str, object]]:
    return [span("my-host", START + i * 10, START + (i + 1) * 10, i % 2) for i in range(spans)]


@pytest.mark.usefixtures("request_context")
def test_list_host_availability_refuses_a_history_beyond_the_log_row_limit(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(mock_livestatus, _flapping_history(5001))

    with mock_livestatus:
        resp = clients.HostAvailability.list_all(
            time_range_from=TIME_FROM, time_range_until=TIME_UNTIL, expect_ok=False
        )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("request_context")
def test_list_host_availability_computes_the_whole_history_without_log_row_limit(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(mock_livestatus, _flapping_history(5001))

    with mock_livestatus:
        resp = clients.HostAvailability.list_all(
            time_range_from=TIME_FROM, time_range_until=TIME_UNTIL, log_row_limit=0
        )

    assert resp.json["value"][0]["extensions"]["considered_duration"] == 50010


@pytest.mark.usefixtures("request_context")
def test_list_host_availability_computes_the_whole_history_within_a_raised_log_row_limit(
    clients: ClientRegistry,
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    expect_statehist(mock_livestatus, _flapping_history(5001))

    with mock_livestatus:
        resp = clients.HostAvailability.list_all(
            time_range_from=TIME_FROM, time_range_until=TIME_UNTIL, log_row_limit=6000
        )

    assert resp.json["value"][0]["extensions"]["considered_duration"] == 50010


@pytest.mark.usefixtures("request_context")
def test_list_host_availability_rejects_a_negative_log_row_limit(
    clients: ClientRegistry,
) -> None:
    resp = clients.HostAvailability.list_all(
        time_range_from=TIME_FROM, time_range_until=TIME_UNTIL, log_row_limit=-1, expect_ok=False
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
