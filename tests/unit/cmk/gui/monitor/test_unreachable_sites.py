#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import datetime as dt
import json
from http import HTTPStatus

import pytest

from cmk.gui.monitor.command import CommandOutcome, SitesUnreachableError
from cmk.gui.monitor.services._impl import LiveStatusServiceActions
from cmk.gui.monitor.services._models import ServiceTarget
from cmk.livestatus_client import MultiSiteConnection
from cmk.livestatus_client.testing import mock_site_configurations, MockLiveStatusConnection
from tests.testlib.unit.gui.web_test_app import WebTestAppForCMK

_API = "/NO_SITE/check_mk/api/internal/monitor"
_HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}


def _service_actions(mock_livestatus: MockLiveStatusConnection) -> LiveStatusServiceActions:
    return LiveStatusServiceActions(
        connection=MultiSiteConnection(sites=mock_site_configurations(mock_livestatus.sites))
    )


def test_a_command_for_services_of_a_site_that_does_not_answer_names_the_site(
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.make_site_unreachable("remote")

    with (
        mock_livestatus(expect_status_query=False),
        pytest.raises(SitesUnreachableError) as error,
    ):
        _service_actions(mock_livestatus).reschedule(
            [ServiceTarget("remote", "web-01", "CPU load")],
            start=dt.datetime.fromtimestamp(1767225600),
            spread=dt.timedelta(0),
        )

    assert list(error.value.errors) == ["remote"]


def test_a_command_reaches_the_sites_that_answer_and_names_the_others(
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.make_site_unreachable("remote")
    mock_livestatus.add_table(
        "services", [{"host_name": "web-01", "description": "CPU load", "state": 0}], site="local"
    )
    mock_livestatus.expect_query(
        "GET services\nColumns: host_name description state\n"
        "Filter: host_name = web-01\nFilter: description = CPU load\nAnd: 2",
        sites=["local"],
    )
    mock_livestatus.expect_query(
        "COMMAND [...] SCHEDULE_FORCED_SVC_CHECK;web-01;CPU load;1767225600",
        match_type="ellipsis",
        sites=["local"],
    )
    with mock_livestatus(expect_status_query=False):
        rescheduled = _service_actions(mock_livestatus).reschedule(
            [
                ServiceTarget("local", "web-01", "CPU load"),
                ServiceTarget("remote", "web-01", "CPU load"),
            ],
            start=dt.datetime.fromtimestamp(1767225600),
            spread=dt.timedelta(0),
        )

    assert rescheduled == CommandOutcome(1, ("remote",))


@pytest.mark.usefixtures("with_admin_login")
@pytest.mark.parametrize(
    "path, body",
    [
        pytest.param(
            "/services/actions/reschedule",
            {"services": [{"site_id": "remote", "host_name": "heute", "name": "CPU load"}]},
            id="services",
        ),
        pytest.param(
            "/hosts/actions/reschedule",
            {"hosts": [{"site_id": "remote", "name": "heute"}]},
            id="hosts",
        ),
        pytest.param(
            "/services/actions/remove_downtimes",
            {"services": [{"site_id": "remote", "host_name": "heute", "name": "CPU load"}]},
            id="service downtimes",
        ),
        pytest.param(
            "/hosts/actions/remove_acknowledgements",
            {"hosts": [{"site_id": "remote", "name": "heute"}]},
            id="host acknowledgements",
        ),
    ],
)
def test_a_command_for_a_site_that_does_not_answer_fails_with_a_bad_gateway(
    aut_user_auth_wsgi_app: WebTestAppForCMK,
    mock_livestatus: MockLiveStatusConnection,
    path: str,
    body: dict[str, object],
) -> None:
    mock_livestatus.make_site_unreachable("remote")

    with mock_livestatus:
        resp = aut_user_auth_wsgi_app.post(
            _API + path,
            params=json.dumps(body),
            headers=_HEADERS,
            status=HTTPStatus.BAD_GATEWAY,
        )

    assert resp.json["title"] == "Site not reachable"
    assert resp.json["detail"].startswith("Site remote: ")


@pytest.mark.usefixtures("with_admin_login")
@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/hosts/heute?site_id=NO_SITE", id="host"),
        pytest.param("/hosts/heute/service?site_id=NO_SITE&service_name=CPU", id="service"),
    ],
)
def test_the_overview_of_a_site_that_does_not_answer_fails_with_a_bad_gateway(
    aut_user_auth_wsgi_app: WebTestAppForCMK,
    mock_livestatus: MockLiveStatusConnection,
    path: str,
) -> None:
    # A client waiting for a rescheduled check keeps asking on a server error, not on "not found".
    mock_livestatus.make_site_unreachable("NO_SITE")

    with mock_livestatus:
        resp = aut_user_auth_wsgi_app.get(
            _API + path, headers=_HEADERS, status=HTTPStatus.BAD_GATEWAY
        )

    assert resp.json["title"] == "Site not reachable"
