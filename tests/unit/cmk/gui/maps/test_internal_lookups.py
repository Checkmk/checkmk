#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The lookups the Maps SPA's pickers, drawer and state layer read.

Called through the WSGI app, like the SPA does, because the framework's
permission tracker raises in tests for any permission an endpoint checks without
declaring it: each test also pins its endpoint's declaration.
"""

from http import HTTPStatus

import pytest

from cmk.livestatus_client.testing import MockLiveStatusConnection
from cmk.maps.rest_api.internal.metrics import resolve_each
from cmk.maps.rest_api.internal.models.request_models import (
    MAX_METRIC_INFO_ENTRIES,
    SEARCH_TERMS_MAX,
)
from cmk.maps.rest_api.internal.models.response_models import MapsMetricInfoResponse
from cmk.maps.shared.map_payload import MAP_OBJECTS_MAX
from cmk.maps.shared.perfdata import MAX_PERF_DATA_LENGTH
from tests.testlib.unit.rest_api_client import ClientRegistry


def _expect_bi_compile(live: MockLiveStatusConnection) -> None:
    # The BI compiler reads each core's start time, to know whether to recompile,
    # and then the host structure it compiles against.
    live.expect_query("GET status\nColumns: program_start")
    live.expect_query("GET status\nColumns: program_start")
    live.expect_query(
        "GET hosts\nColumns: host_name host_tags host_labels host_childs host_parents host_alias "
        "host_filename",
        sites=["NO_SITE"],
    )


_MEMBER_COLUMNS = (
    "name state plugin_output acknowledged scheduled_downtime_depth notifications_enabled "
    "last_state_change has_been_checked"
)


def _member_hosts(live: MockLiveStatusConnection, states: dict[str, int]) -> None:
    live.add_table(
        "hosts",
        [
            {
                "name": name,
                "state": state,
                "plugin_output": "",
                "acknowledged": 0,
                "scheduled_downtime_depth": 0,
                "notifications_enabled": 1,
                "last_state_change": 0,
                "has_been_checked": 1,
                "groups": ["linux"],
                "host_groups": ["berlin"],
            }
            for name, state in states.items()
        ],
    )


@pytest.mark.usefixtures("request_context")
def test_host_geo(clients: ClientRegistry, mock_livestatus: MockLiveStatusConnection) -> None:
    mock_livestatus.expect_query(
        "GET hosts\nColumns: labels custom_variable_names custom_variable_values\n"
        "Filter: name = heute"
    )
    with mock_livestatus:
        assert clients.Maps.get_host_geo("heute").json["geo"] is None


@pytest.mark.usefixtures("request_context")
def test_perf_metrics(clients: ClientRegistry, mock_livestatus: MockLiveStatusConnection) -> None:
    mock_livestatus.expect_query("GET hosts\nColumns: perf_data\nFilter: name = heute")
    with mock_livestatus:
        assert "perf_data" in clients.Maps.get_perf_metrics("heute").json


@pytest.mark.usefixtures("request_context")
def test_group_members(clients: ClientRegistry, mock_livestatus: MockLiveStatusConnection) -> None:
    _member_hosts(mock_livestatus, {"web01": 0, "db01": 1})
    for state, limit in (("state > 0", 1001), ("state = 0", 1000)):
        mock_livestatus.expect_query(
            f"GET hosts\nColumns: {_MEMBER_COLUMNS}\nFilter: groups >= linux\n"
            f"Filter: {state}\nAnd: 2\nLimit: {limit}"
        )
    with mock_livestatus:
        response = clients.Maps.get_group_members("hostgroup", "linux").json
    assert [member["host"] for member in response["members"]] == ["db01", "web01"]
    assert response["truncated"] is False


@pytest.mark.usefixtures("request_context")
def test_dyngroup_members(
    clients: ClientRegistry, mock_livestatus: MockLiveStatusConnection
) -> None:
    _member_hosts(mock_livestatus, {"heute": 0})
    for state in ("state > 0", "state = 0"):
        mock_livestatus.expect_query(
            f"GET hosts\nColumns: {_MEMBER_COLUMNS}\nFilter: {state}\n"
            "Filter: name = heute\nLimit: 1001"
        )
    with mock_livestatus:
        members = clients.Maps.get_dyngroup_members("Filter: name = heute\n").json["members"]
    assert [member["host"] for member in members] == ["heute"]


@pytest.mark.usefixtures("request_context")
def test_host_members(clients: ClientRegistry, mock_livestatus: MockLiveStatusConnection) -> None:
    mock_livestatus.expect_query(f"GET hosts\nColumns: {_MEMBER_COLUMNS}\nFilter: name = heute")
    with mock_livestatus:
        assert clients.Maps.show_host_members(["heute"]).json["members"] == []


def test_host_members_refuse_what_is_no_host_name(clients: ClientRegistry) -> None:
    clients.Maps.show_host_members(["web 01"], expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


@pytest.mark.usefixtures("request_context")
def test_search_members(clients: ClientRegistry, mock_livestatus: MockLiveStatusConnection) -> None:
    mock_livestatus.expect_query(
        "GET hosts\nColumns: name\nFilter: labels = 'os' 'linux'\nFilter: name = heute"
    )
    with mock_livestatus:
        response = clients.Maps.search_members(
            [{"kind": "hostlabel", "value": "os:linux"}], ["heute"]
        )
    assert len(response.json["matches"]) == 1


def test_search_members_refuses_more_terms_than_a_search_holds(clients: ClientRegistry) -> None:
    clients.Maps.search_members(
        [{"kind": "hostlabel", "value": "os:linux"}] * (SEARCH_TERMS_MAX + 1),
        ["heute"],
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_folders(clients: ClientRegistry) -> None:
    assert "" in [folder["path"] for folder in clients.Maps.get_folders().json["folders"]]


def test_sites(clients: ClientRegistry) -> None:
    assert "NO_SITE" in [site["id"] for site in clients.Maps.get_sites().json["sites"]]


def test_metric_info(clients: ClientRegistry) -> None:
    resp = clients.Maps.resolve_metric_info(
        {"perf_data": "load1=0.5;;;0;", "check_command": "check_mk-cpu_loads"}
    )
    assert "metrics" in resp.json


def test_bulk_metric_info_answers_each_entry_like_a_single_lookup(
    clients: ClientRegistry,
) -> None:
    load = {"perf_data": "load1=0.5;;;0;", "check_command": "check_mk-cpu_loads"}
    ping = {"perf_data": "rta=0.5ms;200;500;0; pl=0%;80;100;;", "check_command": "check_mk-ping"}

    results = clients.Maps.bulk_resolve_metric_info([load, ping, load]).json["results"]

    assert results == [
        clients.Maps.resolve_metric_info(load).json,
        clients.Maps.resolve_metric_info(ping).json,
        clients.Maps.resolve_metric_info(load).json,
    ]


def test_bulk_metric_info_refuses_more_entries_than_a_map_holds(
    clients: ClientRegistry,
) -> None:
    entry = {"perf_data": "load1=0.5;;;0;", "check_command": "check_mk-cpu_loads"}
    clients.Maps.bulk_resolve_metric_info(
        [entry] * (MAX_METRIC_INFO_ENTRIES + 1), expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_bulk_metric_info_resolves_oversized_perf_data_to_nothing(
    clients: ClientRegistry,
) -> None:
    load = {"perf_data": "load1=0.5;;;0;", "check_command": "check_mk-cpu_loads"}
    oversized = {"perf_data": "x" * (MAX_PERF_DATA_LENGTH + 1), "check_command": ""}

    results = clients.Maps.bulk_resolve_metric_info([oversized, load]).json["results"]

    assert results == [
        {"perfometer": None, "metrics": {}},
        clients.Maps.resolve_metric_info(load).json,
    ]


def test_oversized_perf_data_resolves_to_nothing(clients: ClientRegistry) -> None:
    load = "load1=0.5;;;0; "
    oversized = load * (MAX_PERF_DATA_LENGTH // len(load) + 1)

    resp = clients.Maps.resolve_metric_info(
        {"perf_data": oversized, "check_command": "check_mk-cpu_loads"}
    )

    assert resp.json == {"perfometer": None, "metrics": {}}


def test_aggregation_states_refuse_more_aggregations_than_a_map_holds(
    clients: ClientRegistry,
) -> None:
    clients.Maps.get_aggregation_states(
        [f"a{i}" for i in range(MAP_OBJECTS_MAX + 1)], expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_bulk_metric_info_isolates_an_entry_that_fails() -> None:
    resolved = MapsMetricInfoResponse(perfometer=None, metrics={}, graphs=[])

    def resolve(perf_data: str, _check_command: str) -> MapsMetricInfoResponse:
        if perf_data == "broken=1":
            raise ValueError("broken plug-in")
        return resolved

    results = resolve_each([("broken=1", ""), ("load1=0.5", "")], resolve, debug=False)

    assert results == [MapsMetricInfoResponse(perfometer=None, metrics={}), resolved]


def test_bulk_metric_info_raises_a_failing_entry_in_debug_mode() -> None:
    def resolve(_perf_data: str, _check_command: str) -> MapsMetricInfoResponse:
        raise ValueError("broken plug-in")

    with pytest.raises(ValueError):
        resolve_each([("broken=1", "")], resolve, debug=True)


@pytest.mark.usefixtures("allow_redis")
def test_aggregations(clients: ClientRegistry, mock_livestatus: MockLiveStatusConnection) -> None:
    _expect_bi_compile(mock_livestatus)
    with mock_livestatus:
        assert clients.Maps.get_aggregations().json["aggregations"] == []


@pytest.mark.usefixtures("allow_redis")
def test_aggregation_tree_of_an_unknown_aggregation(
    clients: ClientRegistry, mock_livestatus: MockLiveStatusConnection
) -> None:
    _expect_bi_compile(mock_livestatus)
    with mock_livestatus:
        assert clients.Maps.get_aggregation_tree("unknown").json["tree"] is None


@pytest.mark.usefixtures("allow_redis")
def test_aggregation_states_of_an_unknown_aggregation(
    clients: ClientRegistry, mock_livestatus: MockLiveStatusConnection
) -> None:
    _expect_bi_compile(mock_livestatus)
    with mock_livestatus:
        assert clients.Maps.get_aggregation_states(["unknown"]).json["states"] == {}


def test_images(clients: ClientRegistry) -> None:
    assert "bell.svg" in [image["name"] for image in clients.Maps.get_images().json["images"]]


def test_image_usage(clients: ClientRegistry) -> None:
    assert clients.Maps.get_image_usage("bell.svg").json["usage"] == []


def test_authoring_settings(clients: ClientRegistry) -> None:
    assert clients.Maps.get_authoring_settings().json
