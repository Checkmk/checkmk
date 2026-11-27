#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Shared helpers for dashboard API tests across editions."""

import copy
import datetime as dt
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus

import pytest

from cmk.ccc.user import UserId
from cmk.gui.config import Config
from cmk.gui.dashboard.store import DashboardStore, get_all_dashboards, save_all_dashboards
from cmk.gui.role_types import BuiltInUserRole, CustomUserRole
from tests.testlib.unit.rest_api_client import ClientRegistry

_SINGLE_TIMESERIES: dict[str, object] = {
    "type": "single_timeseries",
    "contextual_link": {"type": "none"},
    "timerange": {"type": "predefined", "value": "last_25_hours"},
    "graph_render_options": {},
    "metric": "availability",
    "color": "#ABCDEF",
}


def create_dashboard_payload(
    dashboard_id: str,
    widgets: Mapping[str, Mapping[str, object]],
    icon_config: Mapping[str, object] | None = None,
) -> dict[str, object]:
    menu: dict[str, object] = {
        "topic": "overview",
        "sort_index": 99,
        "search_terms": [],
        "is_show_more": False,
    }
    if icon_config is not None:
        menu["icon"] = icon_config
    return {
        "id": dashboard_id,
        "general_settings": {
            "title": {"text": "Test Dashboard", "render": True, "include_context": False},
            "description": "This is a test dashboard",
            "menu": menu,
            "visibility": {
                "hide_in_monitor_menu": False,
                "hide_in_drop_down_menus": False,
                "share": "no",
            },
        },
        "filter_context": {
            "restricted_to_single": [],
            "filters": {},
            "mandatory_context_filters": [],
        },
        "widgets": widgets,
        "layout": {"type": "relative_grid"},
    }


def admin_roles_without(
    config: Config, *permissions: str
) -> dict[str, BuiltInUserRole | CustomUserRole]:
    """The configured roles, with the given permissions revoked from the admin role."""
    roles = copy.deepcopy(config.roles)
    admin_permissions = dict(roles["admin"].get("permissions", {}))
    for permission in permissions:
        admin_permissions[permission] = False
    roles["admin"]["permissions"] = admin_permissions
    return roles


def create_widget(content: dict[str, object]) -> dict[str, object]:
    return {
        "layout": {
            "type": "relative_grid",
            "position": {"x": 1, "y": 1},
            "size": {"width": 10, "height": 10},
        },
        "general_settings": {
            "title": {"text": "Test Widget", "render_mode": "with_background"},
            "render_background": True,
        },
        "content": content,
        "filters": {},
    }


def explicit_source(
    content: dict[str, object], context: dict[str, object] | None = None
) -> dict[str, object]:
    """The source of a widget data request that names the widget content itself."""
    return {"type": "explicit", "content": content, "context": context or {}}


@dataclass(frozen=True)
class SavedWidget:
    source: dict[str, object]
    headers: dict[str, str]


@contextmanager
def dashboard_widget_token(
    clients: ClientRegistry, owner: UserId, content: dict[str, object]
) -> Iterator[SavedWidget]:
    """A dashboard with one widget and a token for it, as a saved-arm request needs them."""
    dashboard_id = "token_dashboard"
    created = clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload(dashboard_id, {"widget": create_widget(content)})
    )
    token = clients.DashboardClient.create_dashboard_token(
        {
            "dashboard_owner": owner,
            "dashboard_id": dashboard_id,
            "comment": "Widget token",
            "expires_at": (dt.datetime.now(dt.UTC) + dt.timedelta(days=1)).isoformat(),
        }
    )
    try:
        yield SavedWidget(
            source={
                "type": "saved",
                "widget_id": next(iter(created.json["extensions"]["widgets"])),
            },
            headers={"Authorization": f"CMK-TOKEN 0:{token.json['id']}"},
        )
    finally:
        clients.DashboardClient.delete(dashboard_id)


def check_widget_create(
    clients: ClientRegistry,
    content: dict[str, object],
) -> None:
    expected_type = content["type"]
    resp = clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload(
            "test_dashboard",
            {"test_widget": create_widget(content)},
        )
    )
    assert resp.status_code == HTTPStatus.CREATED, (
        f"Expected 201, got {resp.status_code} {resp.body!r}"
    )
    widgets = resp.json["extensions"]["widgets"]
    widget = next(iter(widgets.values()))  # IDs are not consistent
    assert widget["content"]["type"] == expected_type


# ---------------------------------------------------------------------------
# Edition-sensitive test classes (used by per-edition test files)
# ---------------------------------------------------------------------------


class TestProblemGraphContent:
    @pytest.mark.usefixtures("mock_livestatus")
    def test_create(self, clients: ClientRegistry) -> None:
        # NOTE: `mock_livestatus` is used, because graph widgets want the connected site PIDs.
        # No queries are actually executed.
        check_widget_create(
            clients,
            {
                "type": "problem_graph",
                "timerange": {"type": "predefined", "value": "last_25_hours"},
                "graph_render_options": {"legend": "none"},
            },
        )


class TestCombinedGraphContent:
    @pytest.mark.usefixtures("mock_livestatus")
    def test_create(self, clients: ClientRegistry) -> None:
        # NOTE: `mock_livestatus` is used, because graph widgets want the connected site PIDs.
        # No queries are actually executed.
        check_widget_create(
            clients,
            {
                "type": "combined_graph",
                "contextual_link": {"type": "none"},
                "timerange": {"type": "predefined", "value": "last_25_hours"},
                "graph_render_options": {},
                "graph_template": "disk_utilization",
                "presentation": "lines",
            },
        )


class TestSingleTimeseriesContent:
    @pytest.mark.usefixtures("mock_livestatus")
    def test_create(self, clients: ClientRegistry) -> None:
        # NOTE: `mock_livestatus` is used, because graph widgets want the connected site PIDs.
        # No queries are actually executed.
        check_widget_create(
            clients,
            {
                "type": "single_timeseries",
                "contextual_link": {"type": "none"},
                "timerange": {"type": "predefined", "value": "last_25_hours"},
                "graph_render_options": {},
                "metric": "availability",
                "color": "#ABCDEF",
            },
        )

    @pytest.mark.usefixtures("mock_livestatus")
    @pytest.mark.parametrize(
        "timerange",
        ["dashboard", {"type": "predefined", "value": "last_25_hours"}],
    )
    def test_reads_back_the_timerange(
        self, clients: ClientRegistry, timerange: str | dict[str, str]
    ) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "single_timeseries",
                            "contextual_link": {"type": "none"},
                            "timerange": timerange,
                            "graph_render_options": {},
                            "metric": "availability",
                            "color": "#ABCDEF",
                        }
                    )
                },
            )
        )
        widget = next(iter(resp.json["extensions"]["widgets"].values()))
        assert widget["content"]["timerange"] == timerange

    @pytest.mark.usefixtures("mock_livestatus")
    def test_a_none_link_round_trips(self, clients: ClientRegistry) -> None:
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {"test_widget": create_widget(_SINGLE_TIMESERIES)},
            )
        )

        widgets = clients.DashboardClient.get_relative_grid_dashboard("test_dashboard").json[
            "extensions"
        ]["widgets"]
        assert next(iter(widgets.values()))["content"]["contextual_link"] == {"type": "none"}

    @pytest.mark.usefixtures("mock_livestatus")
    def test_an_inherited_link_round_trips(self, clients: ClientRegistry) -> None:
        link = {
            "type": "inherited",
            "location": {"type": "dashboards", "name": "main"},
            "include_context": True,
            "include_time_range": True,
            "show_filter_form": False,
            "show_filters_and_time_range": True,
        }
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {"test_widget": create_widget({**_SINGLE_TIMESERIES, "contextual_link": link})},
            )
        )

        widgets = clients.DashboardClient.get_relative_grid_dashboard("test_dashboard").json[
            "extensions"
        ]["widgets"]
        assert next(iter(widgets.values()))["content"]["contextual_link"] == link


class TestCustomGraphContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "custom_graph",
                "timerange": {"type": "predefined", "value": "last_25_hours"},
                "graph_render_options": {},
                "custom_graph": "???",
            },
        )


class TestEmbeddedCustomGraphContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "embedded_custom_graph",
                "timerange": {"type": "predefined", "value": "last_25_hours"},
                "graph_render_options": {},
                "definition": {
                    "graph_options": {
                        "unit": {"type": "first_entry_with_unit"},
                        "explicit_vertical_range": {"type": "auto"},
                        "omit_zero_metrics": False,
                    },
                    "data_sources": [
                        {
                            "type": "rrd_metric",
                            "id": "A",
                            "title": "$DEFAULT_TITLE$",
                            "line_type": "line",
                            "mirrored": False,
                            "visible": True,
                            "color": "#111111",
                            "host_name": "heute",
                            "service_name": "CPU load",
                            "metric_name": "load1",
                            "consolidation": "avg",
                        }
                    ],
                },
            },
        )


class TestBarplotContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "barplot",
                "metric": "availability",
                "display_range": "automatic",
                "contextual_link": {"type": "default"},
            },
        )


class TestGaugeContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "gauge",
                "metric": "availability",
                "display_range": {
                    "type": "fixed",
                    "unit": "%",
                    "minimum": 0,
                    "maximum": 100,
                },
                "time_range": "current",
                "status_display": {"type": "text", "for_states": "not_ok"},
            },
        )


class TestSingleMetricContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "single_metric",
                "metric": "availability",
                "time_range": {
                    "type": "window",
                    "window": {"type": "predefined", "value": "last_25_hours"},
                    "consolidation": "maximum",
                },
                "status_display": {"type": "text", "for_states": "not_ok"},
                "display_range": "automatic",
                "show_display_range_limits": False,
                "spark_height_mode": "full",
                "show_delta": True,
            },
        )


class TestAverageScatterplotContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "average_scatterplot",
                "contextual_link": {"type": "none"},
                "time_range": {"type": "predefined", "value": "last_25_hours"},
                "metric": "availability",
                "metric_color": "#ABCDEF",
                "average_color": "default",
                "median_color": "default",
            },
        )

    @pytest.mark.parametrize(
        "time_range",
        ["dashboard", {"type": "predefined", "value": "last_25_hours"}],
    )
    def test_reads_back_the_time_range(
        self, clients: ClientRegistry, time_range: str | dict[str, str]
    ) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "average_scatterplot",
                            "contextual_link": {"type": "none"},
                            "time_range": time_range,
                            "metric": "availability",
                            "metric_color": "default",
                            "average_color": "default",
                            "median_color": "default",
                        }
                    )
                },
            )
        )
        widget = next(iter(resp.json["extensions"]["widgets"].values()))
        assert widget["content"]["time_range"] == time_range

    def test_keeps_the_legend(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "average_scatterplot",
                            "contextual_link": {"type": "none"},
                            "time_range": {"type": "predefined", "value": "last_25_hours"},
                            "metric": "availability",
                            "metric_color": "default",
                            "average_color": "default",
                            "median_color": "default",
                            "legend": "extended",
                        }
                    )
                },
            )
        )
        widget = next(iter(resp.json["extensions"]["widgets"].values()))
        assert widget["content"]["legend"] == "extended"

    def test_shows_no_legend_if_omitted(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "average_scatterplot",
                            "contextual_link": {"type": "none"},
                            "time_range": {"type": "predefined", "value": "last_25_hours"},
                            "metric": "availability",
                            "metric_color": "default",
                            "average_color": "default",
                            "median_color": "default",
                        }
                    )
                },
            )
        )
        widget = next(iter(resp.json["extensions"]["widgets"].values()))
        assert widget["content"]["legend"] == "none"

    def test_rejects_an_unknown_legend(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "average_scatterplot",
                            "contextual_link": {"type": "none"},
                            "time_range": {"type": "predefined", "value": "last_25_hours"},
                            "metric": "availability",
                            "metric_color": "default",
                            "average_color": "default",
                            "median_color": "default",
                            "legend": "huge",
                        }
                    )
                },
            ),
            expect_ok=False,
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )


class TestTopListContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "top_list",
                "metric": "availability",
                "display_range": "automatic",
                "columns": {
                    "show_service_description": True,
                    "show_bar_visualization": True,
                },
                "ranking_order": "high",
                "limit_to": 10,
                "contextual_link": {"type": "none"},
            },
        )

    def test_a_none_link_round_trips(self, clients: ClientRegistry) -> None:
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "top_list_dashboard",
                {
                    "top_list": create_widget(
                        {
                            "type": "top_list",
                            "metric": "availability",
                            "display_range": "automatic",
                            "columns": {
                                "show_service_description": True,
                                "show_bar_visualization": True,
                            },
                            "ranking_order": "high",
                            "limit_to": 10,
                            "contextual_link": {"type": "none"},
                        }
                    )
                },
            )
        )

        widgets = clients.DashboardClient.get_relative_grid_dashboard("top_list_dashboard").json[
            "extensions"
        ]["widgets"]
        assert next(iter(widgets.values()))["content"]["contextual_link"] == {"type": "none"}

    def test_an_inherited_link_round_trips(self, clients: ClientRegistry) -> None:
        link = {
            "type": "inherited",
            "location": {"type": "dashboards", "name": "main"},
            "include_context": True,
            "include_time_range": True,
            "show_filter_form": False,
            "show_filters_and_time_range": True,
        }
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "top_list_dashboard",
                {
                    "top_list": create_widget(
                        {
                            "type": "top_list",
                            "metric": "availability",
                            "display_range": "automatic",
                            "columns": {
                                "show_service_description": True,
                                "show_bar_visualization": True,
                            },
                            "ranking_order": "high",
                            "limit_to": 10,
                            "contextual_link": link,
                        }
                    )
                },
            )
        )

        widgets = clients.DashboardClient.get_relative_grid_dashboard("top_list_dashboard").json[
            "extensions"
        ]["widgets"]
        assert next(iter(widgets.values()))["content"]["contextual_link"] == link

    @staticmethod
    def _stored_columns(clients: ClientRegistry, columns: dict[str, bool]) -> object:
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "top_list_dashboard",
                {
                    "top_list": create_widget(
                        {
                            "type": "top_list",
                            "metric": "availability",
                            "display_range": "automatic",
                            "columns": columns,
                            "ranking_order": "high",
                            "limit_to": 10,
                            "contextual_link": {"type": "none"},
                        }
                    )
                },
            )
        )
        widgets = clients.DashboardClient.get_relative_grid_dashboard("top_list_dashboard").json[
            "extensions"
        ]["widgets"]
        return next(iter(widgets.values()))["content"]["columns"]

    def test_rank_numbers_are_shown_by_default(self, clients: ClientRegistry) -> None:
        columns = {"show_service_description": False, "show_bar_visualization": False}

        assert self._stored_columns(clients, columns) == {**columns, "show_rank_numbers": True}

    def test_hidden_rank_numbers_round_trip(self, clients: ClientRegistry) -> None:
        columns = {
            "show_service_description": False,
            "show_bar_visualization": False,
            "show_rank_numbers": False,
        }

        assert self._stored_columns(clients, columns) == columns


@pytest.mark.parametrize("widget_type", ["host_state", "service_state"])
class TestStateContent:
    def test_create(self, clients: ClientRegistry, widget_type: str) -> None:
        check_widget_create(
            clients,
            {
                "type": widget_type,
                "status_display": {"type": "background", "for_states": "not_ok"},
                "show_summary": "not_ok",
                "contextual_link": {"type": "default"},
            },
        )


class TestHostStateSummaryContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "host_state_summary",
                "state": "UP",
            },
        )


class TestServiceStateSummaryContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "service_state_summary",
                "state": "OK",
            },
        )


class TestInventoryContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "inventory",
                "path": "hardware.cpu.cores",
                "contextual_link": {"type": "default"},
            },
        )

    def test_compute_widget_attributes(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.compute_widget_attributes(
            {
                "type": "inventory",
                "path": "hardware.cpu.cores",
                "contextual_link": {"type": "default"},
            }
        )
        assert resp.status_code == HTTPStatus.OK, (
            f"Expected 200, got {resp.status_code} {resp.body!r}"
        )
        assert resp.json["value"]["filter_context"]["uses_infos"] == ["host"]

    def test_an_inherited_link_round_trips(self, clients: ClientRegistry) -> None:
        link = {
            "type": "inherited",
            "location": {"type": "dashboards", "name": "main"},
            "include_context": False,
            "include_time_range": False,
            "show_filter_form": False,
            "show_filters_and_time_range": True,
        }
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "inventory_dashboard",
                {
                    "inventory": create_widget(
                        {"type": "inventory", "path": "hardware.cpu.cores", "contextual_link": link}
                    )
                },
            )
        )

        widgets = clients.DashboardClient.get_relative_grid_dashboard("inventory_dashboard").json[
            "extensions"
        ]["widgets"]
        assert next(iter(widgets.values()))["content"]["contextual_link"] == link

    def test_an_explicit_default_reads_back_as_default(self, clients: ClientRegistry) -> None:
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "inventory_dashboard",
                {
                    "inventory": create_widget(
                        {
                            "type": "inventory",
                            "path": "hardware.cpu.cores",
                            "contextual_link": {"type": "default"},
                        }
                    )
                },
            )
        )

        widgets = clients.DashboardClient.get_relative_grid_dashboard("inventory_dashboard").json[
            "extensions"
        ]["widgets"]
        assert next(iter(widgets.values()))["content"]["contextual_link"] == {"type": "default"}


class TestAlertOverviewContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "alert_overview",
                "time_range": {"type": "predefined", "value": "last_25_hours"},
                "limit_objects": 10,
            },
        )


class TestSiteOverviewContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "site_overview",
                "dataset": "sites",
                "hexagon_size": "default",
                "contextual_link": {"type": "default"},
            },
        )

    def test_an_inherited_link_round_trips(self, clients: ClientRegistry) -> None:
        link = {
            "type": "inherited",
            "location": {"type": "dashboards", "name": "main"},
            "include_context": True,
            "include_time_range": False,
            "show_filter_form": False,
            "show_filters_and_time_range": True,
        }
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "site_overview_dashboard",
                {
                    "site_overview": create_widget(
                        {
                            "type": "site_overview",
                            "dataset": "sites",
                            "hexagon_size": "default",
                            "contextual_link": link,
                        }
                    )
                },
            )
        )

        widgets = clients.DashboardClient.get_relative_grid_dashboard(
            "site_overview_dashboard"
        ).json["extensions"]["widgets"]
        assert next(iter(widgets.values()))["content"]["contextual_link"] == link

    def test_an_explicit_default_reads_back_as_default(self, clients: ClientRegistry) -> None:
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "site_overview_dashboard",
                {
                    "site_overview": create_widget(
                        {
                            "type": "site_overview",
                            "dataset": "sites",
                            "hexagon_size": "default",
                            "contextual_link": {"type": "default"},
                        }
                    )
                },
            )
        )

        widgets = clients.DashboardClient.get_relative_grid_dashboard(
            "site_overview_dashboard"
        ).json["extensions"]["widgets"]
        assert next(iter(widgets.values()))["content"]["contextual_link"] == {"type": "default"}


@pytest.mark.parametrize("widget_type", ["alert_timeline", "notification_timeline"])
class TestTimelineContent:
    def test_create(self, clients: ClientRegistry, widget_type: str) -> None:
        check_widget_create(
            clients,
            {
                "type": widget_type,
                "render_mode": {
                    "type": "bar_chart",
                    "time_range": {"type": "predefined", "value": "last_25_hours"},
                    "time_resolution": "hour",
                },
                "log_target": "both",
            },
        )

    @pytest.mark.parametrize(
        "render_mode",
        [
            {"type": "bar_chart", "time_range": "dashboard", "time_resolution": "day"},
            {"type": "simple_number", "time_range": "dashboard"},
        ],
    )
    def test_a_window_that_follows_the_dashboard_round_trips(
        self, clients: ClientRegistry, widget_type: str, render_mode: dict[str, str]
    ) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "timeline_dashboard",
                {
                    "timeline": create_widget(
                        {"type": widget_type, "render_mode": render_mode, "log_target": "host"}
                    )
                },
            )
        )

        widgets = resp.json["extensions"]["widgets"]
        assert next(iter(widgets.values()))["content"]["render_mode"] == render_mode

    @pytest.mark.parametrize(
        "render_mode",
        [
            {
                "type": "bar_chart",
                "time_range": {"type": "age", "days": 800},
                "time_resolution": "day",
            },
            {"type": "simple_number", "time_range": {"type": "age", "days": 800}},
        ],
    )
    def test_create_rejects_a_window_over_two_years(
        self, clients: ClientRegistry, widget_type: str, render_mode: dict[str, object]
    ) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "timeline_dashboard",
                {
                    "timeline": create_widget(
                        {"type": widget_type, "render_mode": render_mode, "log_target": "host"}
                    )
                },
            ),
            expect_ok=False,
        )

        assert resp.status_code == HTTPStatus.BAD_REQUEST, resp.body
        field = f"body.widgets.timeline.content.{widget_type}.render_mode.time_range"
        assert resp.json["fields"][field]["msg"] == (
            "The time range must not span more than two years."
        )

    def test_create_accepts_a_window_of_two_years(
        self, clients: ClientRegistry, widget_type: str
    ) -> None:
        check_widget_create(
            clients,
            {
                "type": widget_type,
                "render_mode": {
                    "type": "simple_number",
                    "time_range": {"type": "age", "days": 730},
                },
                "log_target": "both",
            },
        )

    def test_edit_rejects_a_window_over_two_years(
        self, clients: ClientRegistry, widget_type: str
    ) -> None:
        def payload(days: int) -> dict[str, object]:
            return create_dashboard_payload(
                "timeline_dashboard",
                {
                    "timeline": create_widget(
                        {
                            "type": widget_type,
                            "render_mode": {
                                "type": "simple_number",
                                "time_range": {"type": "age", "days": days},
                            },
                            "log_target": "both",
                        }
                    )
                },
            )

        clients.DashboardClient.create_relative_grid_dashboard(payload(30))

        resp = clients.DashboardClient.edit_relative_grid_dashboard(
            "timeline_dashboard", payload(800), expect_ok=False
        )

        assert resp.status_code == HTTPStatus.BAD_REQUEST, resp.body

    def test_a_stored_window_over_two_years_reads_back_cut_and_saves_again(
        self, clients: ClientRegistry, widget_type: str
    ) -> None:
        def payload(content: dict[str, object]) -> dict[str, object]:
            return create_dashboard_payload(
                "timeline_dashboard", {"timeline": create_widget(content)}
            )

        clients.DashboardClient.create_relative_grid_dashboard(
            payload(
                {
                    "type": widget_type,
                    "render_mode": {
                        "type": "simple_number",
                        "time_range": {"type": "age", "days": 30},
                    },
                    "log_target": "both",
                }
            )
        )
        (owner, name), stored = next(
            (key, dashboard)
            for key, dashboard in get_all_dashboards().items()
            if key[1] == "timeline_dashboard"
        )
        for widget in stored["widgets"].values():
            widget["render_mode"] = (  # type: ignore[typeddict-unknown-key]
                "simple_number",
                {"time_range": {"type": "range", "window": ("age", 800 * 24 * 3600)}},
            )
        save_all_dashboards(owner)
        DashboardStore.get_instance.cache_clear()  # type: ignore[attr-defined]

        widgets = clients.DashboardClient.get_relative_grid_dashboard(name).json["extensions"][
            "widgets"
        ]
        content = next(iter(widgets.values()))["content"]
        resp = clients.DashboardClient.edit_relative_grid_dashboard(name, payload(content))

        assert content["render_mode"]["time_range"] == {
            "type": "age",
            "days": 730,
            "hours": 0,
            "minutes": 0,
            "seconds": 0,
        }
        assert resp.status_code == HTTPStatus.OK, resp.body


@pytest.mark.parametrize("widget_type", ["ntop_alerts", "ntop_flows", "ntop_top_talkers"])
class TestNtopContent:
    def test_create(self, clients: ClientRegistry, widget_type: str) -> None:
        check_widget_create(
            clients,
            {"type": widget_type},
        )
