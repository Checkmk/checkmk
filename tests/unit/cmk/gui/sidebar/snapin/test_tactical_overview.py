#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import html
import json
import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlparse

import pytest

import cmk.livestatus_client as livestatus
from cmk.ccc.site import SiteId
from cmk.gui import notifications, sites
from cmk.gui.general_config import MonitoringViews
from cmk.gui.logged_in import user
from cmk.gui.sidebar._snapin._tactical_overview import (
    Cell,
    cell_url,
    get_context_url_variables,
    group_by_state,
    TacticalOverviewSnapin,
)
from cmk.gui.type_defs import VisualContext
from cmk.gui.utils.output_funnel import output_funnel


@pytest.fixture(name="permissive_user", autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def fixture_permissive_user(
    request_context: None,  # noqa: ARG001  # Unused fixtures are needed for setup side effects
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    with monkeypatch.context() as m:
        m.setattr(user, "confdir", Path(""))
        m.setattr(user, "may", lambda x: True)  # noqa: ARG005
        yield


class FakeLive:
    """Records the livestatus interaction of the snap-in without talking to a core."""

    def __init__(self, summed_stats: Sequence[int] | Exception) -> None:
        self._summed_stats = summed_stats
        self.auth_domains: list[str] = []
        self.only_sites: list[list[SiteId] | None] = []
        self.queries: list[str | livestatus.Query] = []

    def set_auth_domain(self, domain: str) -> None:
        self.auth_domains.append(domain)

    def set_only_sites(self, only_sites: list[SiteId] | None = None) -> None:
        self.only_sites.append(only_sites)

    def query_summed_stats(self, query: str | livestatus.Query) -> Sequence[int]:
        self.queries.append(query)
        if isinstance(self._summed_stats, Exception):
            raise self._summed_stats
        return self._summed_stats


def test_get_context_url_variables_flattens_all_filters() -> None:
    assert sorted(
        get_context_url_variables({"host": {"host": "heute"}, "service": {"service": "CPU"}})
    ) == [("host", "heute"), ("service", "CPU")]


def test_get_context_url_variables_of_an_empty_context() -> None:
    assert get_context_url_variables({}) == []


def test_get_context_url_variables_lets_later_filters_win() -> None:
    """The variables of all filters are merged into one flat namespace, so a filter
    repeating a variable name overwrites the earlier value."""
    assert get_context_url_variables({"a": {"host": "first"}, "b": {"host": "second"}}) == [
        ("host", "second")
    ]


def test_group_by_state_appends_to_the_matching_bucket() -> None:
    assert group_by_state({"up": [], "down": []}, ("heute", "down")) == {
        "up": [],
        "down": ["heute"],
    }


def test_group_by_state_requires_a_prepared_bucket() -> None:
    with pytest.raises(KeyError):
        group_by_state({"up": []}, ("heute", "down"))


def test_default_parameters_cover_hosts_services_and_events() -> None:
    parameters = TacticalOverviewSnapin.parameters()

    assert [row.query[0] for row in parameters.rows] == ["hosts", "services", "events"]
    assert parameters.show_stale is True
    assert parameters.show_failed_notifications is True
    assert parameters.show_sites_not_connected is True


@pytest.mark.parametrize(
    "what,expected_total_view,expected_stale",
    [
        pytest.param("hosts", "allhosts", "stale_hosts", id="hosts"),
        pytest.param("services", "allservices", "uncheckedsvc", id="services"),
        pytest.param("events", "ec_events", None, id="events_have_no_stale_view"),
    ],
)
def test_row_views_per_table(
    what: Literal["hosts", "services", "events"],
    expected_total_view: str,
    expected_stale: str | None,
) -> None:
    views = TacticalOverviewSnapin()._row_views(what)  # noqa: SLF001

    assert dict(views.total)["view_name"] == expected_total_view
    if expected_stale is None:
        assert views.stale is None
    else:
        assert views.stale is not None
        assert dict(views.stale)["view_name"] == expected_stale


@pytest.mark.parametrize(
    "what",
    [
        pytest.param("hosts", id="hosts"),
        pytest.param("services", id="services"),
        pytest.param("events", id="events"),
    ],
)
def test_row_views_unhandled_is_narrower_than_handled(
    what: Literal["hosts", "services", "events"],
) -> None:
    """ "Unhandled" must always add at least one filter on top of "Problems", otherwise the
    two columns of the overview would show the same number."""
    views = TacticalOverviewSnapin()._row_views(what)  # noqa: SLF001

    assert len(views.unhandled) > len(views.handled)


def test_row_views_rejects_an_unknown_table() -> None:
    with pytest.raises(NotImplementedError):
        TacticalOverviewSnapin()._row_views("junk")  # type: ignore[arg-type]  # noqa: SLF001


def test_host_stats_query_counts_four_columns() -> None:
    query = TacticalOverviewSnapin()._get_host_stats_query(1.5, "Filter: host_name = heute\n")  # noqa: SLF001

    assert query.startswith("GET hosts\n")
    assert "Stats: host_staleness >= 1.5\n" in query
    assert query.endswith("Filter: host_name = heute\n")
    assert query.count("Stats: ") == 8


def test_service_stats_query_counts_four_columns() -> None:
    query = TacticalOverviewSnapin()._get_service_stats_query(2.0, "")  # noqa: SLF001

    assert query.startswith("GET services\n")
    assert "Stats: service_staleness >= 2.0\n" in query


def test_event_stats_query_suppresses_a_missing_event_console() -> None:
    """A site without the Event Console must not be marked dead just because the overview
    asked for event statistics."""
    query = TacticalOverviewSnapin()._get_event_stats_query("")  # noqa: SLF001

    assert isinstance(query, livestatus.Query)
    assert livestatus.MKLivestatusTableNotFoundError in query.suppress_exceptions
    assert livestatus.MKLivestatusBadGatewayError in query.suppress_exceptions


def test_event_stats_query_without_the_permission_to_see_all_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda x: False)  # noqa: ARG005
        query = TacticalOverviewSnapin()._get_event_stats_query("")  # noqa: SLF001

    assert "Filter: event_contact_groups != \n" in str(query)


def test_event_stats_query_with_the_permission_to_see_all_events() -> None:
    query = TacticalOverviewSnapin()._get_event_stats_query("")  # noqa: SLF001

    assert "event_contact_groups" not in str(query)


def test_execute_stats_query_returns_the_summed_stats(monkeypatch: pytest.MonkeyPatch) -> None:
    live = FakeLive([5, 2, 1, 0])
    monkeypatch.setattr(sites, "live", lambda: live)

    assert TacticalOverviewSnapin()._execute_stats_query("GET hosts\n") == [5, 2, 1, 0]  # noqa: SLF001
    assert live.auth_domains == ["read", "read"]


def test_execute_stats_query_restores_the_auth_domain(monkeypatch: pytest.MonkeyPatch) -> None:
    """The event statistics need the ``ec`` auth domain, but the connection is shared - it
    has to be handed back in its default state."""
    live = FakeLive([1, 2, 3])
    monkeypatch.setattr(sites, "live", lambda: live)

    TacticalOverviewSnapin()._execute_stats_query("GET eventconsoleevents\n", auth_domain="ec")  # noqa: SLF001

    assert live.auth_domains == ["ec", "read"]
    assert live.only_sites == [None]


def test_execute_stats_query_limits_to_the_given_sites(monkeypatch: pytest.MonkeyPatch) -> None:
    live = FakeLive([1])
    monkeypatch.setattr(sites, "live", lambda: live)

    TacticalOverviewSnapin()._execute_stats_query("GET hosts\n", only_sites=[SiteId("heute")])  # noqa: SLF001

    assert live.only_sites == [[SiteId("heute")], None]


def test_execute_stats_query_falls_back_when_the_table_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = FakeLive(livestatus.MKLivestatusNotFoundError("no such table"))
    monkeypatch.setattr(sites, "live", lambda: live)

    assert TacticalOverviewSnapin()._execute_stats_query("GET x\n", deflt=[0, 0, 0]) == [0, 0, 0]  # noqa: SLF001


def test_execute_stats_query_without_a_fallback_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = FakeLive(livestatus.MKLivestatusNotFoundError("no such table"))
    monkeypatch.setattr(sites, "live", lambda: live)

    assert TacticalOverviewSnapin()._execute_stats_query("GET x\n") is None  # noqa: SLF001


def _show_rows(
    monkeypatch: pytest.MonkeyPatch,
    stats: dict[str, Sequence[int] | None],
    *,
    mkeventd_enabled: bool = True,
    default_views: MonitoringViews = "new",
) -> str:
    with monkeypatch.context() as m:
        m.setattr(
            TacticalOverviewSnapin,
            "_get_stats",
            lambda self, what, context, threshold: stats[what],  # noqa: ARG005
        )
        with output_funnel.plugged():
            TacticalOverviewSnapin()._show_rows(  # noqa: SLF001
                1.5, mkeventd_enabled, default_views, tag_groups=frozenset()
            )
            return output_funnel.drain()


def test_show_rows_reports_when_a_site_answered_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A single row without stats means the query failed everywhere - showing a partial
    table would silently understate the number of problems."""
    rendered = _show_rows(
        monkeypatch, {"hosts": [1, 0, 0, 0], "services": None, "events": [0, 0, 0]}
    )

    assert "No data from any site" in rendered
    assert "tacticaloverview" not in rendered


def test_show_rows_renders_a_column_per_table(monkeypatch: pytest.MonkeyPatch) -> None:
    rendered = _show_rows(
        monkeypatch,
        {"hosts": [10, 3, 2, 0], "services": [100, 5, 4, 0], "events": [7, 2, 1]},
    )

    assert 'class="tacticaloverview"' in rendered
    assert "Hosts" in rendered
    assert "Services" in rendered
    assert "Events" in rendered
    assert "monitor_all_hosts.py" in rendered
    assert "view.py?view_name=allhosts" not in rendered
    assert "monitor_all_services.py" in rendered
    assert "view.py?view_name=allservices" not in rendered


@pytest.mark.parametrize(
    ("what", "page"),
    [
        pytest.param("hosts", "monitor_all_hosts.py", id="hosts"),
        pytest.param("services", "monitor_all_services.py", id="services"),
    ],
)
def test_show_rows_hands_each_count_its_own_cell(
    monkeypatch: pytest.MonkeyPatch, what: str, page: str
) -> None:
    """Checks the wiring of the cells only: which link each count gets is up to ``cell_url``."""
    rendered = _show_rows(
        monkeypatch,
        {"hosts": [10, 3, 2, 1], "services": [100, 5, 4, 1], "events": [0, 0, 0]},
    )

    # The sidebar prefixes most links with the URL of the site.
    links = re.findall(rf'href="(?:[^"]*/)?({re.escape(page)}[^"]*)"', rendered)

    assert [html.unescape(href) for href in links] == [
        _new_cell_url(what, cell) for cell in ("total", "problems", "unhandled", "stale")
    ]


type _JSON = dict[str, object]


def _new_cell_url(what: str, cell: Cell, context: VisualContext | None = None) -> str:
    return cell_url(
        what,
        cell,
        context or {},
        [("view_name", "classic")],
        default_views="new",
        tag_groups=frozenset(),
    )


def _page(url: str) -> str:
    return urlparse(url).path


def _conditions(url: str) -> list[_JSON]:
    """The conditions of the filter of a link to a new monitoring page, in a fixed order."""
    filter_vars = parse_qs(urlparse(url).query).get("filter")
    if not filter_vars:
        return []
    node = json.loads(filter_vars[0])
    children = node["children"] if node["type"] == "and" else [node]
    return sorted(children, key=lambda child: json.dumps(child, sort_keys=True))


def _unapplied(url: str) -> list[str]:
    return [
        name
        for value in parse_qs(urlparse(url).query).get("unapplied", [])
        for name in value.split(",")
    ]


def _condition(field: str, op: str, value: object) -> _JSON:
    return {"type": "condition", "field": field, "op": op, "value": value}


def _sorted(*conditions: _JSON) -> list[_JSON]:
    return sorted(conditions, key=lambda child: json.dumps(child, sort_keys=True))


@pytest.mark.parametrize(
    ("what", "page"),
    [
        pytest.param("hosts", "monitor_all_hosts.py", id="hosts"),
        pytest.param("services", "monitor_all_services.py", id="services"),
    ],
)
def test_the_total_of_an_unfiltered_row_links_to_the_new_page_without_a_filter(
    what: str, page: str
) -> None:
    assert _new_cell_url(what, "total") == page


def test_a_filter_left_blank_does_not_filter_the_new_page() -> None:
    assert _new_cell_url("hosts", "total", {"host": {"host": ""}}) == "monitor_all_hosts.py"


def test_the_total_of_a_filtered_hosts_row_links_to_all_hosts_with_the_filter() -> None:
    context = {"host_notifications_enabled": {"is_host_notifications_enabled": "1"}}

    url = _new_cell_url("hosts", "total", context)

    assert (_page(url), _conditions(url), _unapplied(url)) == (
        "monitor_all_hosts.py",
        [_condition("notifications_enabled", "eq", True)],
        [],
    )


def test_the_host_problems_link_to_all_hosts_down_or_unreachable_outside_downtime() -> None:
    url = _new_cell_url("hosts", "problems")

    assert (_page(url), _conditions(url), _unapplied(url)) == (
        "monitor_all_hosts.py",
        _sorted(
            _condition("state", "one_of", ["DOWN", "UNREACHABLE"]),
            _condition("in_downtime", "eq", False),
        ),
        [],
    )


def test_the_unhandled_host_problems_of_a_filtered_row_keep_the_row_filter() -> None:
    context = {"host_notifications_enabled": {"is_host_notifications_enabled": "1"}}

    url = _new_cell_url("hosts", "unhandled", context)

    assert (_page(url), _conditions(url), _unapplied(url)) == (
        "monitor_all_hosts.py",
        _sorted(
            _condition("state", "one_of", ["DOWN", "UNREACHABLE"]),
            _condition("in_downtime", "eq", False),
            _condition("acknowledged", "eq", False),
            _condition("notifications_enabled", "eq", True),
        ),
        [],
    )


def test_the_stale_hosts_link_to_all_hosts_stale_outside_downtime() -> None:
    url = _new_cell_url("hosts", "stale")

    assert (_page(url), _conditions(url), _unapplied(url)) == (
        "monitor_all_hosts.py",
        _sorted(_condition("stale", "eq", True), _condition("in_downtime", "eq", False)),
        [],
    )


def test_the_service_problems_link_to_all_services_outside_any_downtime() -> None:
    url = _new_cell_url("services", "problems")

    assert (_page(url), _conditions(url), _unapplied(url)) == (
        "monitor_all_services.py",
        _sorted(
            _condition("state", "one_of", ["WARN", "CRIT", "UNKNOWN"]),
            _condition("host_state", "one_of", ["UP", "PENDING"]),
            _condition("in_downtime", "eq", False),
            _condition("host_in_downtime", "eq", False),
        ),
        [],
    )


def test_the_unhandled_service_problems_of_a_filtered_row_keep_the_row_filter() -> None:
    context = {"service_notifications_enabled": {"is_service_notifications_enabled": "1"}}

    url = _new_cell_url("services", "unhandled", context)

    assert (_page(url), _conditions(url), _unapplied(url)) == (
        "monitor_all_services.py",
        _sorted(
            _condition("state", "one_of", ["WARN", "CRIT", "UNKNOWN"]),
            _condition("host_state", "one_of", ["UP", "PENDING"]),
            _condition("in_downtime", "eq", False),
            _condition("host_in_downtime", "eq", False),
            _condition("acknowledged", "eq", False),
            _condition("notifications_enabled", "eq", True),
        ),
        [],
    )


def test_the_stale_services_link_to_all_services_stale_outside_any_downtime() -> None:
    url = _new_cell_url("services", "stale")

    assert (_page(url), _conditions(url), _unapplied(url)) == (
        "monitor_all_services.py",
        _sorted(
            _condition("stale", "eq", True),
            _condition("host_state", "one_of", ["UP", "PENDING"]),
            _condition("in_downtime", "eq", False),
            _condition("host_in_downtime", "eq", False),
        ),
        [],
    )


@pytest.mark.parametrize("cell", ["total", "problems"])
def test_a_row_filter_the_new_page_cannot_apply_is_named_on_it(cell: Cell) -> None:
    url = _new_cell_url("services", cell, {"hostalias": {"hostalias": "web"}})

    assert (_page(url), _unapplied(url)) == ("monitor_all_services.py", ["hostalias"])


def test_a_tag_filter_of_a_hosts_row_is_applied_with_the_configured_tag_groups() -> None:
    context = {
        "host_tags": {
            "host_tag_0_grp": "criticality",
            "host_tag_0_op": "is",
            "host_tag_0_val": "prod",
        }
    }

    url = cell_url(
        "hosts",
        "total",
        context,
        [("view_name", "classic")],
        default_views="new",
        tag_groups=frozenset({"criticality"}),
    )

    assert (_conditions(url), _unapplied(url)) == (
        [_condition("tags", "all_of", ["criticality:prod"])],
        [],
    )


def test_the_states_a_row_and_its_count_both_pick_are_applied() -> None:
    context = {"hoststate": {"hst0": "on", "hst1": "on", "hst2": "", "hstp": ""}}

    url = _new_cell_url("hosts", "problems", context)

    assert (_conditions(url), _unapplied(url)) == (
        _sorted(
            _condition("state", "one_of", ["DOWN"]),
            _condition("in_downtime", "eq", False),
        ),
        [],
    )


@pytest.mark.parametrize(
    ("what", "context"),
    [
        pytest.param(
            "hosts",
            {"hoststate": {"hst0": "on", "hst1": "", "hst2": "", "hstp": ""}},
            id="hosts-up",
        ),
        pytest.param(
            "services",
            {"hoststate": {"hst0": "", "hst1": "on", "hst2": "", "hstp": ""}},
            id="services-of-hosts-down",
        ),
        pytest.param(
            "services",
            {"service_scheduled_downtime_depth": {"is_service_scheduled_downtime_depth": "1"}},
            id="services-in-downtime",
        ),
        pytest.param(
            "services",
            {"in_downtime": {"is_in_downtime": "1"}},
            id="services-or-their-hosts-in-downtime",
        ),
    ],
)
def test_a_count_a_row_filter_contradicts_links_to_its_classic_view(
    what: str, context: VisualContext
) -> None:
    """The count is 0. The new page could show either the row's filter or the count's own
    condition on the field, so it would show objects the count does not count."""
    url = _new_cell_url(what, "problems", context)

    assert (_page(url), parse_qs(urlparse(url).query)["view_name"]) == ("view.py", ["classic"])


@pytest.mark.parametrize(
    "context",
    [
        pytest.param(
            {"hoststate": {"hst0": "on", "hst1": "on", "hst2": "on", "hstp": "on"}},
            id="every-state",
        ),
        pytest.param(
            {"host_scheduled_downtime_depth": {"is_host_scheduled_downtime_depth": "0"}},
            id="same-as-the-count",
        ),
    ],
)
def test_a_row_filter_the_count_already_covers_is_not_named(context: VisualContext) -> None:
    url = _new_cell_url("hosts", "problems", context)

    assert (_conditions(url), _unapplied(url)) == (
        _sorted(
            _condition("state", "one_of", ["DOWN", "UNREACHABLE"]),
            _condition("in_downtime", "eq", False),
        ),
        [],
    )


@pytest.mark.parametrize(
    "context",
    [
        pytest.param(
            {"service_scheduled_downtime_depth": {"is_service_scheduled_downtime_depth": "0"}},
            id="service-not-in-downtime",
        ),
        pytest.param(
            {"host_scheduled_downtime_depth": {"is_host_scheduled_downtime_depth": "0"}},
            id="host-not-in-downtime",
        ),
        pytest.param({"in_downtime": {"is_in_downtime": "0"}}, id="neither-in-downtime"),
    ],
)
def test_a_services_row_outside_downtime_keeps_the_problems_outside_any_downtime(
    context: VisualContext,
) -> None:
    url = _new_cell_url("services", "problems", context)

    assert (_conditions(url), _unapplied(url)) == (
        _sorted(
            _condition("state", "one_of", ["WARN", "CRIT", "UNKNOWN"]),
            _condition("host_state", "one_of", ["UP", "PENDING"]),
            _condition("in_downtime", "eq", False),
            _condition("host_in_downtime", "eq", False),
        ),
        [],
    )


def test_the_host_states_of_a_services_row_and_its_count_both_pick_are_applied() -> None:
    context = {"hoststate": {"hst0": "on", "hst1": "on", "hst2": "", "hstp": ""}}

    url = _new_cell_url("services", "stale", context)

    assert (_conditions(url), _unapplied(url)) == (
        _sorted(
            _condition("stale", "eq", True),
            _condition("host_state", "one_of", ["UP"]),
            _condition("in_downtime", "eq", False),
            _condition("host_in_downtime", "eq", False),
        ),
        [],
    )


def test_with_classic_views_a_count_links_to_its_classic_view_with_the_row_filter() -> None:
    url = cell_url(
        "hosts",
        "unhandled",
        {"host": {"host": "heute"}},
        [("view_name", "hostproblems"), ("is_host_acknowledged", 0)],
        default_views="classic",
        tag_groups=frozenset(),
    )

    assert url == "view.py?host=heute&is_host_acknowledged=0&view_name=hostproblems"


def test_the_counts_of_events_keep_linking_to_the_classic_view() -> None:
    url = cell_url(
        "events",
        "problems",
        {},
        [("view_name", "ec_events")],
        default_views="new",
        tag_groups=frozenset(),
    )

    assert url == "view.py?view_name=ec_events"


def test_show_rows_hides_events_when_none_exist_and_the_ec_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendered = _show_rows(
        monkeypatch,
        {"hosts": [10, 0, 0, 0], "services": [100, 0, 0, 0], "events": [0, 0, 0]},
        mkeventd_enabled=False,
    )

    assert "Events" not in rendered


def test_show_rows_keeps_events_when_the_ec_is_off_but_events_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendered = _show_rows(
        monkeypatch,
        {"hosts": [10, 0, 0, 0], "services": [100, 0, 0, 0], "events": [3, 1, 1]},
        mkeventd_enabled=False,
    )

    assert "Events" in rendered


def test_show_rows_shows_the_stale_column_only_when_something_is_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    without_stale = _show_rows(
        monkeypatch,
        {"hosts": [10, 0, 0, 0], "services": [100, 0, 0, 0], "events": [0, 0, 0]},
    )
    with_stale = _show_rows(
        monkeypatch,
        {"hosts": [10, 0, 0, 4], "services": [100, 0, 0, 0], "events": [0, 0, 0]},
    )

    assert "Stale" not in without_stale
    assert "Stale" in with_stale


def test_show_rows_with_classic_views_links_the_stale_hosts_to_their_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rendered = _show_rows(
        monkeypatch,
        {"hosts": [10, 0, 0, 4], "services": [100, 0, 0, 0], "events": [0, 0, 0]},
        default_views="classic",
    )

    assert "view.py?view_name=stale_hosts" in rendered


def test_show_rows_marks_non_zero_problem_cells(monkeypatch: pytest.MonkeyPatch) -> None:
    rendered = _show_rows(
        monkeypatch,
        {"hosts": [10, 3, 2, 0], "services": [100, 0, 0, 0], "events": [0, 0, 0]},
    )

    assert "states prob" in rendered


def test_show_rows_skips_events_without_the_permission(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda x: x != "mkeventd.see_in_tactical_overview")
        rendered = _show_rows(
            monkeypatch,
            {"hosts": [10, 0, 0, 0], "services": [100, 0, 0, 0], "events": [9, 9, 9]},
        )

    assert "Events" not in rendered


def test_show_failed_notifications_is_silent_without_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(notifications, "acknowledged_time", lambda: 0)
        m.setattr(notifications, "number_of_failed_notifications", lambda **k: 0)  # noqa: ARG005
        with output_funnel.plugged():
            TacticalOverviewSnapin()._show_failed_notifications()  # noqa: SLF001
            assert output_funnel.drain() == ""


@pytest.mark.usefixtures("patch_theme")
def test_show_failed_notifications_links_to_the_view_and_the_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(notifications, "acknowledged_time", lambda: 0)
        m.setattr(notifications, "number_of_failed_notifications", lambda **k: 3)  # noqa: ARG005
        with output_funnel.plugged():
            TacticalOverviewSnapin()._show_failed_notifications()  # noqa: SLF001
            rendered = output_funnel.drain()

    assert "3 failed notifications" in rendered
    assert "clear_failed_notifications.py" in rendered
    assert "view.py?view_name=failed_notifications" in rendered
    assert 'class="tacticalalert"' in rendered


def _grouped_states(
    disabled: list[SiteId], error: list[SiteId]
) -> dict[str, sites.GroupedSiteState]:
    return {
        "disabled": sites.GroupedSiteState(readable="disabled", site_ids=list(disabled)),
        "error": sites.GroupedSiteState(readable="down", site_ids=list(error)),
    }


def test_show_site_status_is_silent_when_all_sites_are_up(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(sites, "get_grouped_site_states", lambda: _grouped_states([], []))
        with output_funnel.plugged():
            TacticalOverviewSnapin()._show_site_status()  # noqa: SLF001
            assert output_funnel.drain() == ""


@pytest.mark.usefixtures("patch_theme")
def test_show_site_status_distinguishes_disabled_from_broken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            sites,
            "get_grouped_site_states",
            lambda: _grouped_states([SiteId("beta")], [SiteId("heute"), SiteId("old")]),
        )
        with output_funnel.plugged():
            TacticalOverviewSnapin()._show_site_status()  # noqa: SLF001
            rendered = output_funnel.drain()

    assert "1 site is disabled." in rendered
    assert "2 sites are down." in rendered
    assert 'class="tacticalinfo"' in rendered
    assert 'class="tacticalalert"' in rendered


@pytest.mark.usefixtures("patch_theme")
def test_status_box_links_to_the_site_setup_for_administrators() -> None:
    with output_funnel.plugged():
        TacticalOverviewSnapin()._create_status_box([SiteId("heute")], "tacticalalert", "down")  # noqa: SLF001
        rendered = output_funnel.drain()

    assert "wato.py?mode=sites" in rendered


@pytest.mark.usefixtures("patch_theme")
def test_status_box_is_plain_text_without_the_setup_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda x: x != "wato.sites")
        with output_funnel.plugged():
            TacticalOverviewSnapin()._create_status_box([SiteId("heute")], "tacticalalert", "down")  # noqa: SLF001
            rendered = output_funnel.drain()

    assert "wato.py" not in rendered
    assert "1 site is down." in rendered
