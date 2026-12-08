#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Unit tests for the GUI-owned on-demand object queries (``_object_queries``)."""

from collections.abc import Sequence

import pytest

from cmk.gui import sites
from cmk.gui.exceptions import MKUserError
from cmk.livestatus_client.queries import Query
from cmk.maps.gui import _object_queries
from cmk.maps.gui._object_queries import (
    GeoCoordinates,
    Member,
    Members,
    PerfMetricsSource,
    search_filter,
    SearchMatch,
    SearchTerm,
)


class _FakeLive:
    """Enough of MultiSiteConnection for ``Query`` to run against canned rows.

    ``Query.iterate`` reads ``prepend_site`` and zips the positional rows from
    ``query()`` with the queried column names, so the fixtures below stay
    positional while the code under test reads the rows by name. Each query
    answers the next of *answers*, the rows of none once they are used up, and
    at most as many rows as the limit set.
    """

    prepend_site = False

    def __init__(self, *answers: Sequence[object]) -> None:
        self._answers = list(answers)
        self.queries: list[str] = []
        self.limit: int | None = None
        self.limits: list[int | None] = []

    def query(self, query: Query) -> Sequence[object]:
        self.queries.append(query.compile())
        self.limits.append(self.limit)
        rows = self._answers.pop(0) if self._answers else []
        return rows if self.limit is None else rows[: self.limit]

    def set_only_sites(self, _sites: object = None) -> None:
        pass

    def set_limit(self, limit: int | None = None) -> None:
        self.limit = limit


def _patch_live(monkeypatch: pytest.MonkeyPatch, *answers: Sequence[object]) -> _FakeLive:
    live = _FakeLive(*answers)
    monkeypatch.setattr(_object_queries, "live", lambda: live)
    # ``cmk.gui.sites.set_limit`` sets the limit on the connection of its own module.
    monkeypatch.setattr(sites, "live", lambda: live)
    return live


def test_host_geo_from_maps_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [[{"maps_lat": "51.0", "maps_lng": "10.0"}, [], []]])
    assert _object_queries.host_geo("h") == GeoCoordinates(lat=51.0, lng=10.0)


def test_host_geo_falls_back_to_legacy_custom_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [[{}, ["LAT", "LONG"], ["48.1", "11.5"]]])
    assert _object_queries.host_geo("h") == GeoCoordinates(lat=48.1, lng=11.5)


def test_host_geo_none_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [[{}, [], []]])
    assert _object_queries.host_geo("h") is None


def test_host_geo_none_when_no_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [])
    assert _object_queries.host_geo("h") is None


def test_host_geo_none_on_unparseable_coords(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [[{"maps_lat": "x", "maps_lng": "y"}, [], []]])
    assert _object_queries.host_geo("h") is None


def test_host_geo_filters_by_host_name(monkeypatch: pytest.MonkeyPatch) -> None:
    live = _patch_live(monkeypatch, [[{}, [], []]])
    _object_queries.host_geo("h1")
    assert live.queries == [
        "GET hosts\nColumns: labels custom_variable_names custom_variable_values\nFilter: name = h1"
    ]


def test_perf_metrics_service_returns_perfdata_and_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_live(monkeypatch, [["rta=0.5;;", "check_icmp"]])
    assert _object_queries.perf_metrics("h", "PING") == PerfMetricsSource(
        perf_data="rta=0.5;;", check_command="check_icmp", metrics=["rta"]
    )


def test_perf_metrics_keeps_quoted_labels_with_spaces(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [["rta=0.5ms;; 'pl rate'=0%;;", "check_icmp"]])
    assert _object_queries.perf_metrics("h", "PING").metrics == ["rta", "pl rate"]


def test_perf_metrics_host_has_no_check_command(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [["rta=0.5;;"]])
    result = _object_queries.perf_metrics("h", None)
    assert result.check_command == ""
    assert result.metrics == ["rta"]


def test_group_members_maps_host_state_and_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [["h1", 1, "DOWN - unreachable\nline2", 1, 0, 1, 123.0, 1]])
    assert _object_queries.group_members("hostgroup", "linux", exclude=None, limit=10).members == [
        Member(
            host="h1",
            service="",
            state="DOWN",
            output="DOWN - unreachable",
            acknowledged=True,
            in_downtime=False,
            notifications_enabled=True,
            last_state_change=123.0,
        )
    ]


def test_group_members_shows_a_host_never_checked_as_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_live(monkeypatch, [["h1", 0, "", 0, 0, 1, 0, 0]])
    assert [
        m.state
        for m in _object_queries.group_members("hostgroup", "linux", exclude=None, limit=10).members
    ] == ["PENDING"]


def test_group_members_shows_a_service_never_checked_as_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_live(monkeypatch, [["h1", "CPU load", 0, "", 0, 0, 1, 0, 0]])
    assert [
        m.state
        for m in _object_queries.group_members(
            "servicegroup", "cpu", exclude=None, limit=10
        ).members
    ] == ["PENDING"]


def test_group_members_filters_by_group_membership(monkeypatch: pytest.MonkeyPatch) -> None:
    # ``groups >= <name>`` is the list-membership filter, not a string compare.
    live = _patch_live(monkeypatch, [])
    _object_queries.group_members("hostgroup", "linux", exclude=None, limit=10)
    assert "Filter: groups >= linux" in live.queries[0]


def test_group_members_unknown_type_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [["h1", 0, "", 0, 0, 1, 0, 1]])
    assert _object_queries.group_members("nope", "linux", exclude=None, limit=10) == Members(
        members=[], truncated=False
    )


def test_dyngroup_members_splices_the_checked_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    live = _patch_live(monkeypatch, [])
    _object_queries.dyngroup_members("host", "Filter: state = 1", limit=10)
    assert live.queries[0].endswith("Filter: state = 1")


_DOWN = ["db01", 1, "", 0, 0, 1, 0, 1]
_UP = ["web01", 0, "", 0, 0, 1, 0, 1]


def _names(found: Members) -> list[str]:
    return [member.host for member in found.members]


def test_members_in_a_problem_state_come_before_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = _patch_live(monkeypatch, [_DOWN], [_UP])

    found = _object_queries.group_members("hostgroup", "all", exclude=None, limit=5)

    assert (_names(found), found.truncated) == (["db01", "web01"], False)
    assert "Filter: state > 0" in live.queries[0]
    assert "Filter: state = 0" in live.queries[1]


def test_members_are_asked_for_up_to_one_more_than_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = _patch_live(monkeypatch, [_DOWN], [_UP])

    _object_queries.group_members("hostgroup", "all", exclude=None, limit=5)

    assert live.limits == [6, 5]


def test_more_problems_than_the_limit_leave_out_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = _patch_live(monkeypatch, [_DOWN, _DOWN])

    found = _object_queries.dyngroup_members("host", "Filter: state >= 0", limit=1)

    assert (_names(found), found.truncated) == (["db01"], True)
    assert len(live.queries) == 1


def test_more_members_than_the_limit_are_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_live(monkeypatch, [_DOWN], [_UP, _UP])

    found = _object_queries.dyngroup_members("host", "Filter: state >= 0", limit=2)

    assert (_names(found), found.truncated) == (["db01", "web01"], True)


def test_host_members_asks_for_the_hosts_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    live = _patch_live(monkeypatch, [])
    _object_queries.host_members(["web01", "web02"])
    assert live.queries[0].endswith("Filter: name ~ ^(?:web01|web02)$")


def test_host_members_of_no_host_asks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    live = _patch_live(monkeypatch, [])
    assert _object_queries.host_members([]) == []
    assert live.queries == []


def test_group_members_leave_out_the_members_the_pattern_excludes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = _patch_live(monkeypatch, [])
    _object_queries.group_members("hostgroup", "linux", exclude="^test-", limit=10)
    assert "Filter: name !~~ ^test-" in live.queries[0]


def test_dyngroup_members_rejects_unsafe_filter() -> None:
    with pytest.raises(MKUserError):
        _object_queries._checked_object_filter("GET hosts\nColumns: name")  # noqa: SLF001


def test_dyngroup_members_normalizes_safe_filter() -> None:
    assert _object_queries._checked_object_filter("Filter: state = 1") == "Filter: state = 1\n"  # noqa: SLF001


@pytest.mark.parametrize(
    ("term", "line"),
    [
        (SearchTerm(kind="hostlabel", value="os:linux"), "Filter: labels = 'os' 'linux'"),
        (SearchTerm(kind="servicelabel", value="team:db"), "Filter: labels = 'team' 'db'"),
        (
            SearchTerm(kind="hosttag", value="criticality:prod"),
            "Filter: tags = 'criticality' 'prod'",
        ),
        (SearchTerm(kind="hosttag", value="prod"), "Filter: tag_values >= prod"),
        (SearchTerm(kind="hostgroup", value="lin*x"), "Filter: groups ~~ lin.*x"),
        (SearchTerm(kind="servicegroup", value="db.prod"), "Filter: groups ~~ db\\.prod"),
    ],
)
def test_search_filter(term: SearchTerm, line: str) -> None:
    assert search_filter(term) == line


@pytest.mark.parametrize(
    "term",
    [
        SearchTerm(kind="hostlabel", value="os"),
        SearchTerm(kind="hostlabel", value=":linux"),
        SearchTerm(kind="hosttag", value="criticality:"),
    ],
)
def test_search_filter_of_an_incomplete_term_matches_nothing(term: SearchTerm) -> None:
    assert search_filter(term) is None


def test_search_filter_keeps_a_term_on_one_line() -> None:
    line = search_filter(SearchTerm(kind="hostlabel", value="os:linux\nColumns: alias"))
    assert line is not None and "\n" not in line


def test_search_matches_services_by_their_host_and_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = _patch_live(monkeypatch, [["web01", "CPU load"]])
    matches = _object_queries.search_matches(
        [SearchTerm(kind="servicelabel", value="team:db")], ["web01"]
    )
    assert matches == [SearchMatch(hosts=[], services=[("web01", "CPU load")])]
    assert live.queries[0].startswith("GET services\nColumns: host_name description\n")


def test_search_matches_asks_nothing_without_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    live = _patch_live(monkeypatch, [])
    assert _object_queries.search_matches([SearchTerm(kind="hostlabel", value="os:linux")], []) == [
        SearchMatch(hosts=[], services=[])
    ]
    assert live.queries == []
