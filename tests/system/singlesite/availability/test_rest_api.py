#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Availability REST API against the state history of a running core (CMK-32343)

The unit tests feed the endpoints hand-written state history. These tests check that the
history the core records for real state changes and downtimes reaches the API.
"""

import datetime as dt
import secrets
import time
from collections.abc import Iterator, Mapping
from contextlib import suppress
from http import HTTPStatus

import pytest

from tests.testlib.common.utils import wait_until
from tests.testlib.system.openapi_session import UnexpectedResponse
from tests.testlib.system.site import Site

_HOST = "av-api-host"
# TEST-NET-1 (RFC 5737) is never routed, so the host stays DOWN by its own checks
_DOWN_HOST = "av-api-unreachable-host"
_UNROUTED_ADDRESS = "192.0.2.1"
_SERVICE = "PING"
_ROLE = "av_api_no_availability"
_USER = "av-api-no-availability"
_PASSWORD = secrets.token_urlsafe(16)


@pytest.fixture(name="monitored_hosts", scope="module")
def fixture_monitored_hosts(site: Site) -> Iterator[Mapping[str, str]]:
    """Ping-only hosts: without an agent they get the fallback PING service"""
    try:
        for host, address in ((_HOST, "127.0.0.1"), (_DOWN_HOST, _UNROUTED_ADDRESS)):
            site.openapi.hosts.create(
                hostname=host,
                attributes={
                    "tag_address_family": "ip-v4-only",
                    "ipaddress": address,
                    "tag_agent": "no-agent",
                },
            )
        site.activate_changes_and_wait_for_core_reload(allow_foreign_changes=True)
        site.wait_until_service_has_been_checked(_HOST, _SERVICE)
        yield {"up": _HOST, "down": _DOWN_HOST}
    finally:
        with suppress(UnexpectedResponse):
            site.openapi.downtimes.delete_by_params(_HOST)
        with suppress(UnexpectedResponse):
            site.openapi.hosts.bulk_delete([_HOST, _DOWN_HOST])
        site.openapi.changes.activate_and_wait_for_completion(force_foreign_changes=True)


@pytest.fixture(name="monitored_host")
def fixture_monitored_host(monitored_hosts: Mapping[str, str]) -> str:
    return monitored_hosts["up"]


@pytest.fixture(name="unreachable_host")
def fixture_unreachable_host(monitored_hosts: Mapping[str, str]) -> str:
    return monitored_hosts["down"]


@pytest.fixture(name="user_without_availability", scope="module")
def fixture_user_without_availability(site: Site) -> Iterator[tuple[str, str]]:
    try:
        site.openapi.user_role.create(base_role_id="user", new_role_id=_ROLE, new_alias=_ROLE)
        site.openapi.user_role.edit_permissions(_ROLE, {"general.see_availability": "no"})
        site.openapi.users.create(
            username=_USER,
            fullname=_USER,
            password=_PASSWORD,
            email="av-api@localhost",
            contactgroups=["all"],
            roles=[_ROLE],
            is_automation_user=True,
        )
        site.openapi.changes.activate_and_wait_for_completion(force_foreign_changes=True)
        yield _USER, _PASSWORD
    finally:
        with suppress(UnexpectedResponse):
            site.openapi.users.delete(_USER)
        with suppress(UnexpectedResponse):
            site.openapi.user_role.delete(_ROLE)
        site.openapi.changes.activate_and_wait_for_completion(force_foreign_changes=True)


def _since(start: dt.datetime) -> Mapping[str, str]:
    """A time range from start until a minute from now, which the history has not reached"""
    return {
        "time_range_from": start.isoformat(),
        "time_range_until": (dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)).isoformat(),
    }


def _host_states(site: Site, host: str, start: dt.datetime) -> Mapping[str, int]:
    states: Mapping[str, int] = site.openapi.availability.show_host(host, **_since(start))[
        "extensions"
    ]["states"]
    return states


def _service_states(site: Site, host: str, start: dt.datetime) -> Mapping[str, int]:
    states: Mapping[str, int] = site.openapi.availability.show_service(
        host, _SERVICE, **_since(start)
    )["extensions"]["states"]
    return states


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


def _has_down_time(site: Site, host: str, start: dt.datetime) -> bool:
    try:
        return _host_states(site, host, start)["down"] > 0
    except UnexpectedResponse:
        # 404 until the core has recorded any history of the new host
        return False


def test_host_outage_shows_up_as_down_time(site: Site, unreachable_host: str) -> None:
    start = _now() - dt.timedelta(hours=1)

    # The core books the time in DOWN only as it passes
    wait_until(
        lambda: _has_down_time(site, unreachable_host, start),
        timeout=180,
        interval=5,
        condition_name="host DOWN time reported by the availability API",
    )


@pytest.fixture(name="passive_service")
def fixture_passive_service(site: Site, monitored_host: str) -> Iterator[str]:
    """PING without its active checks, which would overwrite a submitted result within a minute"""
    site.live.command(f"[{int(time.time())}] DISABLE_SVC_CHECK;{monitored_host};{_SERVICE}")
    try:
        yield _SERVICE
    finally:
        site.live.command(f"[{int(time.time())}] ENABLE_SVC_CHECK;{monitored_host};{_SERVICE}")


def test_service_problem_shows_up_as_crit_time(
    site: Site, monitored_host: str, passive_service: str
) -> None:
    start = _now()

    site.send_service_check_result(
        monitored_host, passive_service, 2, "problem for availability test"
    )

    wait_until(
        lambda: _service_states(site, monitored_host, start)["crit"] > 0,
        timeout=60,
        interval=2,
        condition_name="service CRIT time reported by the availability API",
    )


def test_host_downtime_shows_up_as_time_in_downtime(site: Site, monitored_host: str) -> None:
    start = _now()

    site.openapi.downtimes.create_for_host(
        monitored_host,
        start_time=start,
        end_time=start + dt.timedelta(hours=1),
        comment="availability test",
    )

    wait_until(
        lambda: _host_states(site, monitored_host, start)["in_downtime"] > 0,
        timeout=60,
        interval=2,
        condition_name="host downtime reported by the availability API",
    )


def test_host_list_contains_the_monitored_host(site: Site, monitored_host: str) -> None:
    hosts = site.openapi.availability.list_hosts(site_id=site.id, **_since(_now()))

    assert monitored_host in {host["extensions"]["host"] for host in hosts["value"]}


def test_service_list_contains_the_services_of_the_host(site: Site, monitored_host: str) -> None:
    services = site.openapi.availability.list_services(
        site_id=site.id, host_name=monitored_host, **_since(_now())
    )

    assert _SERVICE in {service["extensions"]["service"] for service in services["value"]}


def test_availability_needs_the_permission_to_see_it(
    site: Site, monitored_host: str, user_without_availability: tuple[str, str]
) -> None:
    with site.openapi.acting_as(*user_without_availability):
        response = site.openapi.availability.show_host_response(monitored_host, **_since(_now()))

    assert response.status_code == HTTPStatus.FORBIDDEN, response.text
