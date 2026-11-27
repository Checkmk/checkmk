#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus
from typing import get_args, get_type_hints

import pytest

from cmk.ccc.user import UserId
from cmk.gui.config import Config
from cmk.gui.dashboard import DashletConfig, get_all_dashboards
from cmk.gui.dashboard.api._utils import INTERNAL_TO_API_TYPE_NAME
from cmk.gui.dashboard.api.model.constants import RESPONSIVE_GRID_BREAKPOINTS
from cmk.gui.dashboard.api.model.widget import RelativeGridWidgetResponse, WidgetTitle
from cmk.gui.dashboard.api.model.widget_content import (
    _CONTENT_TYPES,
    content_from_internal,
    NotSupportedContent,
)
from cmk.gui.dashboard.api.model.widget_content._base import BaseWidgetContent
from cmk.gui.dashboard.api.model.widget_content.graph import EmbeddedCustomGraphContent
from cmk.gui.dashboard.api.model.widget_content.url import URLContent
from cmk.gui.dashboard.dashlet.dashlets.custom_url import URLDashletConfig
from cmk.gui.dashboard.type_defs import EmbeddedCustomGraphDashletConfig, GraphLegend
from cmk.gui.openapi.framework.model import ApiOmitted
from cmk.gui.type_defs import ColumnSpec, DashboardEmbeddedViewSpec, SorterSpec, VisualLinkSpec
from cmk.gui.views.icon.registry import all_icons
from tests.testlib.unit.gui.web_test_app import SetConfig
from tests.testlib.unit.rest_api_client import ClientRegistry, Response
from tests.unit.cmk.gui.helpers.dashboard_api_test_helper import (
    admin_roles_without,
    check_widget_create,
    create_dashboard_payload,
    create_widget,
)

_INHERITED = {
    "type": "inherited",
    "location": {"type": "views", "name": "searchhost"},
    "include_context": True,
    "include_time_range": True,
    "show_filter_form": False,
    "show_filters_and_time_range": True,
}


@pytest.mark.parametrize(
    "title_url,expected_url",
    [
        pytest.param("javascript:alert(1)", None, id="javascript scheme blocked"),
        pytest.param("data:text/html,<script>alert(1)</script>", None, id="data scheme blocked"),
        pytest.param("vbscript:msgbox(1)", None, id="vbscript scheme blocked"),
        pytest.param("http://example.com", "http://example.com", id="http allowed"),
        pytest.param("https://example.com", "https://example.com", id="https allowed"),
        pytest.param(
            "view.py?view_name=allhosts", "view.py?view_name=allhosts", id="relative URL allowed"
        ),
        pytest.param(
            "view.py?label=cmk/os:linux",
            "view.py?label=cmk/os:linux",
            id="colon in query params allowed",
        ),
        pytest.param(None, None, id="None omitted"),
    ],
)
def test_widget_title_from_internal_sanitizes_title_url(
    title_url: str | None, expected_url: str | None
) -> None:
    config: DashletConfig = {"show_title": True, "type": "test"}
    if title_url is not None:
        config["title_url"] = title_url
    result = WidgetTitle.from_internal(config)
    if expected_url is None:
        assert isinstance(result.url, ApiOmitted)
    else:
        assert result.url == expected_url


def test_stored_widget_of_an_unknown_type_is_not_supported() -> None:
    config: DashletConfig = {"type": "notification_analysis", "position": (1, 1), "size": (10, 10)}

    widget = RelativeGridWidgetResponse.from_internal(config)

    assert (widget.content, widget.filter_context.uses_infos) == (
        NotSupportedContent(type="not_supported", original_type="notification_analysis"),
        [],
    )


def test_url_content_defaults_of_a_stored_widget() -> None:
    """A URL widget stored before the query parameter options existed includes nothing."""
    config: URLDashletConfig = {"type": "url", "url": "https://example.com"}
    content = URLContent.from_internal(config)
    assert content.include_context is False
    assert content.include_time_range is False


@pytest.mark.parametrize(
    "title_url,should_fail",
    [
        pytest.param("javascript:alert(1)", True, id="javascript scheme blocked"),
        pytest.param("data:text/html,<script>alert(1)</script>", True, id="data scheme blocked"),
        pytest.param("vbscript:msgbox(1)", True, id="vbscript scheme blocked"),
        pytest.param("file:///etc/passwd", True, id="file scheme blocked"),
        pytest.param("http://example.com", False, id="http allowed"),
        pytest.param("https://example.com", False, id="https allowed"),
        pytest.param("view.py?view_name=allhosts", False, id="relative URL allowed (no scheme)"),
    ],
)
def test_widget_title_url_scheme_validation(
    clients: ClientRegistry, title_url: str, should_fail: bool
) -> None:
    widget = create_widget({"type": "static_text", "text": "Test"})
    widget["general_settings"]["title"]["url"] = title_url  # type: ignore[index]
    resp = clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload("test_dashboard", {"test_widget": widget}),
        expect_ok=not should_fail,
    )
    if should_fail:
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400 for {title_url}, got {resp.status_code}"
        )
        field_error = resp.json["fields"]["body.widgets.test_widget.general_settings.title.url"]
        assert "invalid url" in field_error["msg"].lower(), (
            f"Expected error message to mention 'Invalid URL' for {title_url}, "
            f"got: {field_error['msg']}"
        )
    else:
        assert resp.status_code == HTTPStatus.CREATED, (
            f"Expected 201 for {title_url}, got {resp.status_code} {resp.body!r}"
        )


def test_create_embedded_custom_graph_widget_is_unsupported(clients: ClientRegistry) -> None:
    widget = create_widget(
        {
            "type": "embedded_custom_graph",
            "timerange": {"type": "predefined", "value": "last_25_hours"},
            "definition": {},
        }
    )

    resp = clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload("test_dashboard", {"test_widget": widget}),
        expect_ok=False,
    )

    assert resp.status_code == HTTPStatus.BAD_REQUEST, resp.body
    assert (
        resp.json["fields"]["body.widgets.test_widget.content.embedded_custom_graph"]["msg"]
        == "Value error, Widget is not supported by this edition"
    )


def test_embedded_custom_graph_content_without_its_edition_has_empty_definition() -> None:
    # e.g. after a downgrade: the stored definition cannot be rendered here, and stays stored
    config = EmbeddedCustomGraphDashletConfig(
        type="embedded_custom_graph",
        timerange={"type": "dashboard"},
        graph_render_options={},
        definition={"version": 2, "graph_options": {}, "data_sources": []},
    )

    content = content_from_internal(config)

    assert isinstance(content, EmbeddedCustomGraphContent)
    assert content.definition == {}


@pytest.mark.parametrize("widget_api_model", _CONTENT_TYPES)
def test_widget_api_model_has_valid_type_mapping(widget_api_model: BaseWidgetContent) -> None:
    literal_values = get_args(get_type_hints(widget_api_model)["type"])

    api_widget_type_name = literal_values[0] if literal_values else None
    internal_widget_type_name = widget_api_model.internal_type()
    mapped_api_type_name = INTERNAL_TO_API_TYPE_NAME.get(internal_widget_type_name)

    assert len(literal_values) == 1, "Widget content model should have exactly one Literal value"

    assert internal_widget_type_name in INTERNAL_TO_API_TYPE_NAME, (
        f"Internal widget type '{internal_widget_type_name}' not found in INTERNAL_TO_API_TYPE_NAME mapping. "
        f"INTERNAL_TO_API_TYPE_NAME must contain all internal widget types."
    )

    assert mapped_api_type_name == api_widget_type_name, (
        f"Mismatch between internal type '{internal_widget_type_name}' and API type '{api_widget_type_name}'. "
        f"INTERNAL_TO_API_TYPE must map '{internal_widget_type_name}' to '{api_widget_type_name}'. "
    )


def test_show_dashboard_constants(clients: ClientRegistry) -> None:
    resp = clients.ConstantClient.get_dashboard()

    assert resp.status_code == HTTPStatus.OK, f"Expected 200, got {resp.status_code} {resp.body!r}"
    assert len(resp.json["extensions"]["widgets"]) > 0, (
        "Expected at least one widget to be returned"
    )
    assert set(list(resp.json["extensions"]["widgets"].values())[0]) == {
        "layout",
        "filter_context",
        "title_macros",
    }
    assert (
        resp.json["extensions"]["responsive_grid_breakpoints"].keys()
        == RESPONSIVE_GRID_BREAKPOINTS.keys()
    ), "Expected all and only the configured breakpoints to be returned"
    for breakpoint_id, config in RESPONSIVE_GRID_BREAKPOINTS.items():
        response_config = resp.json["extensions"]["responsive_grid_breakpoints"][breakpoint_id]
        assert response_config["min_width"] == config["min_width"], (
            "Expected min width response to match the internal one"
        )
        assert response_config["columns"] == config["columns"], (
            "Expected columns response to match the internal one"
        )


def test_dashboard_constants_tell_the_link_options_of_a_widget(clients: ClientRegistry) -> None:
    widgets = clients.ConstantClient.get_dashboard().json["extensions"]["widgets"]

    assert widgets["host_stats"]["contextual_link"] == {
        "modes": ["default", "inherited", "custom"],
        "filters": ["sites", "wato_folders", "hostgroups", "hoststate", "host_labels"],
        "filter_keys": {"host_labels": {"type": "label", "object_type": "host"}},
    }
    assert "contextual_link" not in widgets["event_stats"]


def test_dashboard_metadata_tells_what_a_dashboard_is_restricted_to(
    clients: ClientRegistry,
) -> None:
    payload = create_dashboard_payload("host_dashboard", {})
    payload["filter_context"] = {
        "restricted_to_single": ["host"],
        "filters": {},
        "mandatory_context_filters": [],
    }
    clients.DashboardClient.create_relative_grid_dashboard(payload)

    dashboards = clients.DashboardClient.list_dashboard_metadata().json["value"]

    assert [
        dashboard["extensions"]["restricted_to_single"]
        for dashboard in dashboards
        if dashboard["extensions"]["name"] == "host_dashboard"
    ] == [["host"]]


def test_dashboard_constants_responsive_breakpoints_make_sense(clients: ClientRegistry) -> None:
    """Check that the configured breakpoints and widget constraints make sense."""
    resp = clients.ConstantClient.get_dashboard()
    breakpoints = resp.json["extensions"]["responsive_grid_breakpoints"]
    for widget_type, widget_config in resp.json["extensions"]["widgets"].items():
        responsive_constraints = widget_config["layout"]["responsive"]

        for breakpoint_id, breakpoint_config in breakpoints.items():
            max_columns = breakpoint_config["columns"]
            columns = responsive_constraints[breakpoint_id]["minimum_size"]["columns"]
            assert columns <= max_columns, (
                f"Widget type '{widget_type}' has minimum columns {columns} for breakpoint "
                f"'{breakpoint_id}', which exceeds the maximum columns {max_columns}."
            )


@pytest.mark.parametrize("widget_type", ["embedded_view", "linked_view"])
def test_view_widgets_allow_a_minimum_height_of_two_rows(
    clients: ClientRegistry, widget_type: str
) -> None:
    resp = clients.ConstantClient.get_dashboard()
    responsive_constraints = resp.json["extensions"]["widgets"][widget_type]["layout"]["responsive"]

    assert {
        breakpoint_id: constraints["minimum_size"]["rows"]
        for breakpoint_id, constraints in responsive_constraints.items()
    } == dict.fromkeys(RESPONSIVE_GRID_BREAKPOINTS, 2)


@pytest.mark.usefixtures("mock_livestatus")
def test_show_dashboard(clients: ClientRegistry) -> None:
    # NOTE: `mock_livestatus` is used, because graph widgets want the connected site PIDs.
    # No queries are actually executed.

    # main builtin dashboard should always be present
    resp = clients.DashboardClient.get_relative_grid_dashboard("main")
    assert resp.status_code == HTTPStatus.OK, f"Expected 200, got {resp.status_code} {resp.body!r}"
    # check that we got the correct dashboard
    assert resp.json["id"] == "main", "Expected dashboard ID to be 'main'"


def test_show_non_existent_dashboard(clients: ClientRegistry) -> None:
    resp = clients.DashboardClient.get_relative_grid_dashboard("non_existent" * 4, expect_ok=False)
    assert resp.status_code == HTTPStatus.NOT_FOUND, (
        f"Expected 404, got {resp.status_code} {resp.body!r}"
    )


def test_create_empty_dashboard(clients: ClientRegistry) -> None:
    resp = clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload("test_dashboard", {})
    )
    assert resp.status_code == HTTPStatus.CREATED, (
        f"Expected 201, got {resp.status_code} {resp.body!r}"
    )
    assert resp.json["id"] == "test_dashboard", (
        "Expected created dashboard ID to be 'test_dashboard'"
    )
    assert resp.json["extensions"]["widgets"] == {}, "Expected no widgets"


def test_clone_relative_dashboard(clients: ClientRegistry) -> None:
    _resp = clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload("test_dashboard", {})
    )
    resp = clients.DashboardClient.clone_as_relative_grid_dashboard(
        {"reference_dashboard_id": "test_dashboard", "dashboard_id": "clone_dashboard"}
    )
    assert resp.status_code == HTTPStatus.CREATED, f"Expected 201, got {resp.status_code}"
    assert resp.json["id"] == "clone_dashboard", (
        "Expected cloned dashboard ID to be 'clone_dashboard'"
    )


def test_edit_relative_grid_layout(clients: ClientRegistry) -> None:
    dashboard_id = "test_dashboard"
    new_dashboard_id = "some_other_id"
    clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload(dashboard_id, {})
    )
    resp = clients.DashboardClient.edit_relative_grid_dashboard(
        dashboard_id,
        create_dashboard_payload(new_dashboard_id, {}),
    )
    assert resp.status_code == HTTPStatus.OK, f"Expected 200, got {resp.status_code} {resp.body!r}"
    assert resp.json["id"] == new_dashboard_id


def test_edit_id_in_use(clients: ClientRegistry) -> None:
    dashboard_1 = "test_dashboard_1"
    dashboard_2 = "test_dashboard_2"
    for dashboard_id in (dashboard_1, dashboard_2):
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(dashboard_id, {})
        )
    resp = clients.DashboardClient.edit_relative_grid_dashboard(
        dashboard_1,
        create_dashboard_payload(dashboard_2, {}),
        expect_ok=False,
    )
    assert resp.status_code == HTTPStatus.BAD_REQUEST, (
        f"Expected 400, got {resp.status_code} {resp.body!r}"
    )
    assert resp.json["title"] == "Dashboard ID already in use"


@pytest.mark.parametrize(
    "dashboard_id", [pytest.param("", id="empty"), "with whitespace", "with_special_chars!!!"]
)
def test_create_dashboard_with_invalid_id(clients: ClientRegistry, dashboard_id: str) -> None:
    resp = clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload(dashboard_id, {}), expect_ok=False
    )
    assert resp.status_code == HTTPStatus.BAD_REQUEST, (
        f"Expected 400, got {resp.status_code} {resp.body!r}"
    )
    assert resp.json["fields"]["body.id"]["msg"] == "String should match pattern '^[a-zA-Z0-9_]+$'"


def test_create_dashboard_with_invalid_widget_type(clients: ClientRegistry) -> None:
    payload = create_dashboard_payload(
        "invalid_widget_type",
        {"test_widget": create_widget({"type": "not_a_real_type"})},
    )
    resp = clients.DashboardClient.create_relative_grid_dashboard(payload, expect_ok=False)
    assert resp.status_code == HTTPStatus.BAD_REQUEST, (
        f"Expected 400, got {resp.status_code} {resp.body!r}"
    )


def test_delete_dashboard(clients: ClientRegistry) -> None:
    dashboard_id = "to_delete"
    clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload(dashboard_id, {})
    )

    resp = clients.DashboardClient.delete(dashboard_id)
    assert resp.status_code == HTTPStatus.NO_CONTENT, (
        f"Expected 204, got {resp.status_code} {resp.body!r}"
    )
    resp = clients.DashboardClient.get_relative_grid_dashboard(dashboard_id, expect_ok=False)
    assert resp.status_code == HTTPStatus.NOT_FOUND, (
        f"Expected 404, got {resp.status_code} {resp.body!r}"
    )


def test_compute_widget_titles(clients: ClientRegistry) -> None:
    resp = clients.DashboardClient.compute_widget_titles(
        {
            "widget-1": {
                "general_settings": {
                    "title": {"text": "Widget 1", "render_mode": "with_background"},
                    "render_background": True,
                },
                "content": {
                    "type": "static_text",
                    "text": "This is a static text widget",
                },
                "filters": {},
            },
            "widget-2": {
                "general_settings": {
                    "title": {"text": "$DEFAULT_TITLE$: custom", "render_mode": "with_background"},
                    "render_background": True,
                },
                "content": {
                    "type": "performance_graph",
                    "contextual_link": {"type": "none"},
                    "timerange": {"type": "predefined", "value": "last_25_hours"},
                    "graph_render_options": {},
                    "source": "active_sessions",
                },
                "filters": {},
            },
        }
    )
    assert resp.status_code == HTTPStatus.OK, f"Expected 200, got {resp.status_code} {resp.body!r}"
    titles = resp.json["extensions"]["titles"]
    assert titles["widget-1"] == "Widget 1", "Expected title for widget-1 to be 'Widget 1'"
    assert titles["widget-2"] == "Time series graph: custom"


class TestDashboardMetadata:
    def test_list_dashboard_metadata(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.list_dashboard_metadata()

        assert resp.status_code == HTTPStatus.OK, (
            f"Expected 200, got {resp.status_code} {resp.body!r}"
        )
        assert len(resp.json["value"]) > 0, "Expected at least one dashboard to be returned"

        first_dashboard = resp.json["value"][0]
        assert "hide_in_drop_down_menus" in first_dashboard["extensions"]["display"]

    def test_show_dashboard_metadata(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.show_dashboard_metadata("main", owner="")

        assert resp.status_code == HTTPStatus.OK, (
            f"Expected 200, got {resp.status_code} {resp.body!r}"
        )

    def test_list_dashboard_metadata_lists_the_copy_the_name_opens(
        self, clients: ClientRegistry, with_automation_user: tuple[UserId, str]
    ) -> None:
        _create_dashboard_of_harry(clients, with_automation_user, "target")
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload("target", {})
        )

        def owners_of_target(all_owners: bool) -> list[str]:
            dashboards = clients.DashboardClient.list_dashboard_metadata(
                all_owners=all_owners
            ).json["value"]
            return sorted(d["extensions"]["owner"] for d in dashboards if d["id"] == "target")

        assert owners_of_target(False) == [with_automation_user[0]]
        assert owners_of_target(True) == sorted(["harry", with_automation_user[0]])

    def test_list_dashboard_metadata_omits_a_private_dashboard_of_another_user(
        self, clients: ClientRegistry, with_automation_user: tuple[UserId, str]
    ) -> None:
        _create_dashboard_of_harry(clients, with_automation_user, "harrys")

        def ids(all_owners: bool) -> list[str]:
            dashboards = clients.DashboardClient.list_dashboard_metadata(
                all_owners=all_owners
            ).json["value"]
            return [dashboard["id"] for dashboard in dashboards]

        assert "harrys" not in ids(False)
        assert "harrys" in ids(True)


def _create_dashboard_of_harry(
    clients: ClientRegistry, with_automation_user: tuple[UserId, str], name: str
) -> None:
    clients.User.create(
        username="harry",
        fullname="harry",
        customer=None,
        auth_option={"auth_type": "password", "password": "supersecretish"},
        roles=["user"],
    )
    clients.DashboardClient.set_credentials("harry", "supersecretish")
    clients.DashboardClient.create_relative_grid_dashboard(create_dashboard_payload(name, {}))
    clients.DashboardClient.set_credentials(*with_automation_user)


class TestDashboardIcon:
    def test_create_with_icon(self, clients: ClientRegistry) -> None:
        # use a random icon name, the list of available icons may change depending on editions
        icons = list(all_icons())
        icon_config = {"name": icons[0]}

        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload("test_dashboard_with_icon", {}, icon_config=icon_config)
        )
        assert resp.status_code == HTTPStatus.CREATED, (
            f"Expected 201, got {resp.status_code} {resp.body!r}"
        )
        assert resp.json["extensions"]["general_settings"]["menu"]["icon"] == icon_config, (
            "Expected icon to be set"
        )

    def test_create_with_icon_with_emblem(self, clients: ClientRegistry) -> None:
        # use a random icon name, the list of available icons may change depending on editions
        icons = list(all_icons())
        icon_config = {"name": icons[0], "emblem": icons[-1]}

        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload("test_dashboard_with_icon", {}, icon_config=icon_config)
        )
        assert resp.status_code == HTTPStatus.CREATED, (
            f"Expected 201, got {resp.status_code} {resp.body!r}"
        )
        assert resp.json["extensions"]["general_settings"]["menu"]["icon"] == icon_config, (
            "Expected icon to be set"
        )


class TestPerformanceGraphContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "performance_graph",
                "contextual_link": {"type": "none"},
                "timerange": {"type": "predefined", "value": "last_25_hours"},
                "graph_render_options": {},
                "source": "active_sessions",
            },
        )

    @pytest.mark.parametrize(
        ("render_options", "expected"),
        [
            pytest.param({}, "none", id="omitted"),
            pytest.param({"legend": "none"}, "none", id="none"),
            pytest.param({"legend": "compact"}, "compact", id="compact"),
            pytest.param({"legend": "extended"}, "extended", id="extended"),
        ],
    )
    def test_stores_the_legend_with_none_as_the_default(
        self, clients: ClientRegistry, render_options: dict[str, object], expected: GraphLegend
    ) -> None:
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "performance_graph",
                            "contextual_link": {"type": "none"},
                            "timerange": {"type": "predefined", "value": "last_25_hours"},
                            "graph_render_options": render_options,
                            "source": "active_sessions",
                        }
                    )
                },
            )
        )

        resp = clients.DashboardClient.get_relative_grid_dashboard("test_dashboard")

        widget = next(iter(resp.json["extensions"]["widgets"].values()))
        assert widget["content"]["graph_render_options"]["legend"] == expected

    def test_rejects_an_unknown_legend(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "performance_graph",
                            "contextual_link": {"type": "none"},
                            "timerange": {"type": "predefined", "value": "last_25_hours"},
                            "graph_render_options": {"legend": "huge"},
                            "source": "active_sessions",
                        }
                    )
                },
            ),
            expect_ok=False,
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )


@pytest.mark.parametrize(
    "content",
    [
        {"type": "host_stats", "contextual_link": {"type": "default"}},
        {"type": "service_stats", "contextual_link": {"type": "default"}},
        {"type": "event_stats"},
    ],
    ids=["host_stats", "service_stats", "event_stats"],
)
class TestStatsContent:
    def test_create(self, clients: ClientRegistry, content: dict[str, object]) -> None:
        check_widget_create(clients, content)


class TestUserMessagesContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(clients, {"type": "user_messages"})


class TestSidebarElementContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "sidebar_element",
                "name": "sitestatus",
            },
        )

    def test_invalid_element_name(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "sidebar_element",
                            "name": "non_existent_element",
                        }
                    )
                },
            ),
            expect_ok=False,
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert resp.json["fields"]["body.widgets.test_widget.content.sidebar_element.name"][
            "msg"
        ].startswith("Value error, Value 'non_existent_element' is not allowed, valid options are:")


class TestURLContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "url",
                "url": "https://example.com",
                "include_context": False,
                "include_time_range": False,
            },
        )

    def test_keeps_the_query_parameter_options(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "url",
                            "url": "https://example.com",
                            "include_context": True,
                            "include_time_range": True,
                        }
                    )
                },
            )
        )
        widget = next(iter(resp.json["extensions"]["widgets"].values()))
        assert widget["content"]["include_context"] is True
        assert widget["content"]["include_time_range"] is True

    @pytest.mark.parametrize("omitted", ["include_context", "include_time_range"])
    def test_requires_each_query_parameter_option(
        self, clients: ClientRegistry, omitted: str
    ) -> None:
        content: dict[str, object] = {
            "type": "url",
            "url": "https://example.com",
            "include_context": False,
            "include_time_range": False,
        }
        del content[omitted]

        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload("test_dashboard", {"test_widget": create_widget(content)}),
            expect_ok=False,
        )

        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert (
            resp.json["fields"][f"body.widgets.test_widget.content.url.{omitted}"]["msg"]
            == "Field required"
        )

    @pytest.mark.parametrize(
        "url,should_fail",
        [
            pytest.param("javascript:alert(1)", True, id="javascript scheme blocked"),
            pytest.param(
                "data:text/html,<script>alert(1)</script>", True, id="data scheme blocked"
            ),
            pytest.param("vbscript:msgbox(1)", True, id="vbscript scheme blocked"),
            pytest.param("file:///etc/passwd", True, id="file scheme blocked"),
            pytest.param("http://example.com", False, id="http allowed"),
            pytest.param("https://example.com", False, id="https allowed"),
            pytest.param(
                "view.py?view_name=allhosts", False, id="relative URL allowed (no scheme)"
            ),
        ],
    )
    def test_url_scheme_validation(
        self, clients: ClientRegistry, url: str, should_fail: bool
    ) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "url",
                            "url": url,
                            "include_context": False,
                            "include_time_range": False,
                        }
                    )
                },
            ),
            expect_ok=not should_fail,
        )
        if should_fail:
            assert resp.status_code == HTTPStatus.BAD_REQUEST, (
                f"Expected 400 for {url}, got {resp.status_code}"
            )
            field_error = resp.json["fields"]["body.widgets.test_widget.content.url.url"]
            assert "invalid url" in field_error["msg"].lower(), (
                f"Expected error message to mention 'Invalid URL' for {url}, got: {field_error['msg']}"
            )
        else:
            assert resp.status_code == HTTPStatus.CREATED, (
                f"Expected 201 for {url}, got {resp.status_code} {resp.body!r}"
            )


class TestStaticTextContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "static_text",
                "text": "This is a static text widget",
            },
        )

    def test_compute_widget_attributes(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.compute_widget_attributes(
            {
                "type": "static_text",
                "text": "This is a static text widget",
            }
        )
        assert resp.status_code == HTTPStatus.OK, (
            f"Expected 200, got {resp.status_code} {resp.body!r}"
        )
        assert set(resp.json["value"]) == {"filter_context"}
        assert resp.json["value"]["filter_context"]["uses_infos"] == []


class TestLinkedViewContent:
    def test_create(self, clients: ClientRegistry) -> None:
        check_widget_create(
            clients,
            {
                "type": "linked_view",
                "view_name": "allhosts",
            },
        )

    def test_invalid_view_name(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {
                            "type": "linked_view",
                            "view_name": "non_existent_view",  # This view does not exist
                        }
                    )
                },
            ),
            expect_ok=False,
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert (
            resp.json["fields"]["body.widgets.test_widget.content.linked_view.view_name"]["msg"]
            == "Value error, View does not exist or you don't have permission to see it."
        )


class TestEmbeddedViewContent:
    @pytest.fixture(name="setup_embedded_view")
    def fixture_setup_embedded_view(
        self, clients: ClientRegistry, with_automation_user: tuple[UserId, str]
    ) -> tuple[str, str, str]:
        user_id = with_automation_user[0]
        dashboard_id = "test_dashboard"
        clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(dashboard_id, {})
        )

        embedded_id = "some-random-id"
        embedded_view_datasource = "alert_stats"
        dashboards = get_all_dashboards()
        dashboards[(user_id, dashboard_id)]["embedded_views"] = {
            embedded_id: DashboardEmbeddedViewSpec(
                single_infos=[],
                datasource=embedded_view_datasource,
                layout="table",
                painters=[
                    ColumnSpec(name="alert_stats_problem"),
                    ColumnSpec(
                        name="host",
                        parameters={"color_choices": []},
                        link_spec=VisualLinkSpec(type_name="views", name="hostsvcevents"),
                    ),
                    ColumnSpec(
                        name="service_description",
                        link_spec=VisualLinkSpec(type_name="views", name="svcevents"),
                    ),
                ],
                group_painters=[],
                sorters=[
                    SorterSpec(sorter="alerts_crit", negate=False),
                    SorterSpec(sorter="alerts_unknown", negate=False),
                    SorterSpec(sorter="alerts_warn", negate=False),
                    SorterSpec(sorter="site_host", negate=True),
                    SorterSpec(sorter="svcdescr", negate=True),
                ],
                browser_reload=0,
                num_columns=1,
                column_headers="pergroup",
            )
        }
        return dashboard_id, embedded_id, embedded_view_datasource

    def test_edit(self, clients: ClientRegistry, setup_embedded_view: tuple[str, str, str]) -> None:
        # with the way embedded views work right now, there is no way to used them on create
        # so we have to use edit, and modify the underlying config first to set it up
        dashboard_id, embedded_id, embedded_view_datasource = setup_embedded_view

        payload = create_dashboard_payload(
            dashboard_id,  # keep the same ID
            {
                "test_widget": create_widget(
                    {
                        "type": "embedded_view",
                        "embedded_id": embedded_id,
                        "datasource": embedded_view_datasource,
                        "restricted_to_single": ["host"],
                    }
                ),
            },
        )
        resp = clients.DashboardClient.edit_relative_grid_dashboard(dashboard_id, payload)
        widgets = resp.json["extensions"]["widgets"]
        assert len(widgets) == 1, f"Expected 1 widget, got {len(widgets)}"
        widget = next(iter(widgets.values()))  # IDs are not consistent
        assert widget["content"]["type"] == "embedded_view"

    def test_mismatching_datasource(
        self, clients: ClientRegistry, setup_embedded_view: tuple[str, str, str]
    ) -> None:
        # with the way embedded views work right now, there is no way to used them on create
        # so we have to use edit, and modify the underlying config first to set it up
        dashboard_id, embedded_id, embedded_view_datasource = setup_embedded_view

        payload = create_dashboard_payload(
            dashboard_id,
            {
                "test_widget": create_widget(
                    {
                        "type": "embedded_view",
                        "embedded_id": embedded_id,
                        "datasource": "hosts",  # does not match the embedded view's datasource
                        "restricted_to_single": [],
                    }
                ),
            },
        )
        resp = clients.DashboardClient.edit_relative_grid_dashboard(
            dashboard_id, payload, expect_ok=False
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert (
            resp.json["fields"]["body.widgets.test_widget.content.embedded_view.datasource"]["msg"]
            == "Datasource does not match the embedded view definition."
        )

    def test_invalid_datasource(self, clients: ClientRegistry) -> None:
        payload = create_dashboard_payload(
            "test_dashboard",
            {
                "test_widget": create_widget(
                    {
                        "type": "embedded_view",
                        "embedded_id": "some-random-id",
                        "datasource": "non_existent_datasource",  # expected to not exist
                        "restricted_to_single": [],
                    }
                ),
            },
        )
        resp = clients.DashboardClient.create_relative_grid_dashboard(payload, expect_ok=False)
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert resp.json["fields"]["body.widgets.test_widget.content.embedded_view.datasource"][
            "msg"
        ].startswith(
            "Value error, Value 'non_existent_datasource' is not allowed, valid options are:"
        )

    def test_invalid_info_names(self, clients: ClientRegistry) -> None:
        payload = create_dashboard_payload(
            "test_dashboard",
            {
                "test_widget": create_widget(
                    {
                        "type": "embedded_view",
                        "embedded_id": "some-random-id",
                        "datasource": "hosts",
                        "restricted_to_single": ["non_existent_info"],  # expected to not exist
                    }
                ),
            },
        )
        resp = clients.DashboardClient.create_relative_grid_dashboard(payload, expect_ok=False)
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert resp.json["fields"][
            "body.widgets.test_widget.content.embedded_view.restricted_to_single.0"
        ]["msg"].startswith(
            "Value error, Value 'non_existent_info' is not allowed, valid options are:"
        )


class TestNotSupportedContent:
    def test_create(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            create_dashboard_payload(
                "test_dashboard",
                {
                    "test_widget": create_widget(
                        {"type": "not_supported", "original_type": "nodata"}
                    ),
                },
            ),
            expect_ok=False,
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert (
            resp.json["fields"]["body.widgets.test_widget.content.not_supported"]["msg"]
            == "Value error, Cannot use unsupported content type."
        )

    def test_compute_widget_attributes(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.compute_widget_attributes(
            {"type": "not_supported", "original_type": "notification_analysis"},
            expect_ok=False,
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert (
            resp.json["fields"]["body.content.not_supported"]["msg"]
            == "Value error, Cannot use unsupported content type."
        )


def _payload_with_share(dashboard_id: str, share: object) -> dict[str, object]:
    payload = create_dashboard_payload(dashboard_id, {})
    visibility = payload["general_settings"]["visibility"]  # type: ignore[index]
    visibility["share"] = share
    return payload


@pytest.fixture(name="contact_groups")
def _contact_groups(monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """Make two contact groups exist, with the current user a member of only the first.

    Returns the (own, foreign) group names.
    """
    own, foreign = "own_cg", "foreign_cg"
    monkeypatch.setattr(
        "cmk.gui.watolib.groups_io.load_group_information",
        lambda: {"host": {}, "service": {}, "contact": {own: {}, foreign: {}}},
    )
    monkeypatch.setattr("cmk.gui.userdb.contactgroups_of_user", lambda _user_id: [own])
    return own, foreign


class TestSharePermissionEnforcement:
    def test_share_with_all_users_allowed_with_permission(self, clients: ClientRegistry) -> None:
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            _payload_with_share("shared_with_all", {"type": "with_all_users"})
        )
        assert resp.status_code == HTTPStatus.CREATED, (
            f"Expected 201, got {resp.status_code} {resp.body!r}"
        )

    def test_share_with_all_users_denied_without_permission(
        self, clients: ClientRegistry, set_config: SetConfig, load_config: Config
    ) -> None:
        with set_config(roles=admin_roles_without(load_config, "general.publish_dashboards")):
            resp = clients.DashboardClient.create_relative_grid_dashboard(
                _payload_with_share("shared_with_all_denied", {"type": "with_all_users"}),
                expect_ok=False,
            )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert (
            "You are not allowed to share dashboards with all users."
            in resp.json["fields"]["body.general_settings.visibility.share"]["msg"]
        )

    def test_share_with_own_contact_group_allowed(
        self,
        clients: ClientRegistry,
        set_config: SetConfig,
        load_config: Config,
        contact_groups: tuple[str, str],
    ) -> None:
        own, _foreign = contact_groups
        # Only the own-groups permission is needed, not "User management" or the others.
        with set_config(
            roles=admin_roles_without(
                load_config,
                "general.publish_dashboards",
                "general.publish_dashboards_to_foreign_groups",
                "wato.users",
            )
        ):
            resp = clients.DashboardClient.create_relative_grid_dashboard(
                _payload_with_share(
                    "share_own_cg",
                    {"type": "with_contact_groups", "contact_groups": [own]},
                )
            )
        assert resp.status_code == HTTPStatus.CREATED, (
            f"Expected 201, got {resp.status_code} {resp.body!r}"
        )

    def test_share_with_foreign_contact_group_denied_without_foreign_permission(
        self,
        clients: ClientRegistry,
        set_config: SetConfig,
        load_config: Config,
        contact_groups: tuple[str, str],
    ) -> None:
        _own, foreign = contact_groups
        with set_config(
            roles=admin_roles_without(load_config, "general.publish_dashboards_to_foreign_groups")
        ):
            resp = clients.DashboardClient.create_relative_grid_dashboard(
                _payload_with_share(
                    "share_foreign_cg_denied",
                    {"type": "with_contact_groups", "contact_groups": [foreign]},
                ),
                expect_ok=False,
            )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert (
            "not a member of"
            in resp.json["fields"]["body.general_settings.visibility.share"]["msg"]
        )

    def test_share_with_foreign_contact_group_allowed_with_foreign_permission(
        self, clients: ClientRegistry, contact_groups: tuple[str, str]
    ) -> None:
        _own, foreign = contact_groups
        # The default admin role holds general.publish_dashboards_to_foreign_groups.
        resp = clients.DashboardClient.create_relative_grid_dashboard(
            _payload_with_share(
                "share_foreign_cg_ok",
                {"type": "with_contact_groups", "contact_groups": [foreign]},
            )
        )
        assert resp.status_code == HTTPStatus.CREATED, (
            f"Expected 201, got {resp.status_code} {resp.body!r}"
        )

    def test_share_with_contact_groups_denied_without_any_group_permission(
        self,
        clients: ClientRegistry,
        set_config: SetConfig,
        load_config: Config,
        contact_groups: tuple[str, str],
    ) -> None:
        own, _foreign = contact_groups
        with set_config(
            roles=admin_roles_without(
                load_config,
                "general.publish_dashboards_to_groups",
                "general.publish_dashboards_to_foreign_groups",
            )
        ):
            resp = clients.DashboardClient.create_relative_grid_dashboard(
                _payload_with_share(
                    "share_cg_no_perm",
                    {"type": "with_contact_groups", "contact_groups": [own]},
                ),
                expect_ok=False,
            )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert (
            "You are not allowed to share dashboards with contact groups."
            in resp.json["fields"]["body.general_settings.visibility.share"]["msg"]
        )

    def test_share_with_sites_denied_without_permission(
        self, clients: ClientRegistry, set_config: SetConfig, load_config: Config
    ) -> None:
        with set_config(
            roles=admin_roles_without(load_config, "general.publish_dashboards_to_sites")
        ):
            resp = clients.DashboardClient.create_relative_grid_dashboard(
                _payload_with_share(
                    "share_sites_denied",
                    {"type": "with_sites", "sites": ["NO_SITE"]},
                ),
                expect_ok=False,
            )
        assert resp.status_code == HTTPStatus.BAD_REQUEST, (
            f"Expected 400, got {resp.status_code} {resp.body!r}"
        )
        assert (
            "You are not allowed to share dashboards with users of sites."
            in resp.json["fields"]["body.general_settings.visibility.share"]["msg"]
        )


def _write_stats_widget(
    clients: ClientRegistry, widget_type: str, contextual_link: dict[str, object]
) -> Response:
    return clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload(
            "test_dashboard",
            {
                "test_widget": create_widget(
                    {"type": widget_type, "contextual_link": contextual_link}
                )
            },
        ),
        expect_ok=False,
    )


def _written_link(clients: ClientRegistry) -> dict[str, object]:
    widgets = clients.DashboardClient.get_relative_grid_dashboard("test_dashboard").json[
        "extensions"
    ]["widgets"]
    contextual_link: dict[str, object] = next(iter(widgets.values()))["content"]["contextual_link"]
    return contextual_link


@pytest.mark.parametrize("widget_type", ["host_stats", "service_stats"])
def test_an_inherited_link_round_trips(clients: ClientRegistry, widget_type: str) -> None:
    _write_stats_widget(clients, widget_type, _INHERITED)

    assert _written_link(clients) == _INHERITED


def test_a_link_to_a_forbidden_target_is_rejected_on_write(clients: ClientRegistry) -> None:
    response = _write_stats_widget(
        clients,
        "host_stats",
        {**_INHERITED, "location": {"type": "views", "name": "no_such_view"}},
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST, (
        f"Expected 400, got {response.status_code} {response.body!r}"
    )
    assert (
        response.json["fields"][
            "body.widgets.test_widget.content.host_stats.contextual_link.inherited.location"
        ]["msg"]
        == "View 'no_such_view' does not exist or you don't have permission to see it."
    )


def test_a_widget_without_its_link_is_rejected_on_write(clients: ClientRegistry) -> None:
    response = clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload(
            "test_dashboard", {"test_widget": create_widget({"type": "host_stats"})}
        ),
        expect_ok=False,
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST, (
        f"Expected 400, got {response.status_code} {response.body!r}"
    )
    assert "body.widgets.test_widget.content.host_stats.contextual_link" in response.json["fields"]


def test_a_link_to_the_writers_own_private_dashboard_round_trips(
    clients: ClientRegistry,
) -> None:
    clients.DashboardClient.create_relative_grid_dashboard(create_dashboard_payload("target", {}))
    link = {**_INHERITED, "location": {"type": "dashboards", "name": "target"}}

    _write_stats_widget(clients, "host_stats", link)

    assert _written_link(clients) == link


def test_a_link_to_a_private_dashboard_of_another_user_is_rejected_on_write(
    clients: ClientRegistry, with_automation_user: tuple[UserId, str]
) -> None:
    _create_dashboard_of_harry(clients, with_automation_user, "target")
    link = {**_INHERITED, "location": {"type": "dashboards", "name": "target"}}

    response = _write_stats_widget(clients, "host_stats", link)

    assert response.status_code == HTTPStatus.BAD_REQUEST, response.body


def test_an_unchanged_link_to_a_target_gone_since_does_not_block_a_save(
    clients: ClientRegistry,
) -> None:
    clients.DashboardClient.create_relative_grid_dashboard(create_dashboard_payload("target", {}))
    link = {**_INHERITED, "location": {"type": "dashboards", "name": "target"}}
    linked_widget = create_widget({"type": "host_stats", "contextual_link": link})
    clients.DashboardClient.create_relative_grid_dashboard(
        create_dashboard_payload("test_dashboard", {"test_widget": linked_widget})
    )
    clients.DashboardClient.delete("target")

    response = clients.DashboardClient.edit_relative_grid_dashboard(
        "test_dashboard",
        create_dashboard_payload(
            "test_dashboard",
            {"test_widget": linked_widget, "other_widget": create_widget({"type": "event_stats"})},
        ),
        expect_ok=False,
    )

    assert response.status_code == HTTPStatus.OK, response.body


def test_a_link_changed_to_a_forbidden_target_is_rejected_on_edit(clients: ClientRegistry) -> None:
    _write_stats_widget(clients, "host_stats", _INHERITED)
    forbidden = {**_INHERITED, "location": {"type": "views", "name": "no_such_view"}}

    response = clients.DashboardClient.edit_relative_grid_dashboard(
        "test_dashboard",
        create_dashboard_payload(
            "test_dashboard",
            {"test_widget": create_widget({"type": "host_stats", "contextual_link": forbidden})},
        ),
        expect_ok=False,
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST, (
        f"Expected 400, got {response.status_code} {response.body!r}"
    )
    assert (
        response.json["fields"][
            "body.widgets.test_widget.content.host_stats.contextual_link.inherited.location"
        ]["msg"]
        == "View 'no_such_view' does not exist or you don't have permission to see it."
    )


def _custom(
    *filter_ids: str, location: dict[str, object] | None = None, description: str = "Problems"
) -> dict[str, object]:
    return {
        "type": "custom",
        "links": [
            {
                **({"description": description} if description else {}),
                "location": location or {"type": "views", "name": "searchhost"},
                "filters": [{"filter_id": filter_id} for filter_id in filter_ids],
                "include_context": True,
                "include_time_range": False,
                "show_filter_form": False,
            }
        ],
        "show_filters_and_time_range": True,
    }


@pytest.mark.parametrize(
    "widget_type,link",
    [
        pytest.param("host_stats", _custom("sites", "hoststate"), id="host"),
        pytest.param("service_stats", _custom("hoststate", "svcstate"), id="service"),
        pytest.param("host_stats", _custom(description=""), id="without a description"),
    ],
)
def test_a_custom_link_round_trips(
    clients: ClientRegistry, widget_type: str, link: dict[str, object]
) -> None:
    _write_stats_widget(clients, widget_type, link)

    assert _written_link(clients) == link


@pytest.mark.parametrize(
    "link",
    [
        pytest.param(
            {"type": "custom", "links": [], "show_filters_and_time_range": True}, id="no links"
        ),
        pytest.param(_custom("svcstate"), id="a service filter on a host widget"),
        pytest.param(_custom("host"), id="a host name on an aggregate widget"),
    ],
)
def test_an_invalid_custom_link_is_rejected_on_write(
    clients: ClientRegistry, link: dict[str, object]
) -> None:
    response = _write_stats_widget(clients, "host_stats", link)

    assert response.status_code == HTTPStatus.BAD_REQUEST, (
        f"Expected 400, got {response.status_code} {response.body!r}"
    )


@pytest.mark.parametrize(
    "link,field,msg",
    [
        pytest.param(
            _custom("hoststate", "hoststate"),
            "custom.links.0.filters.1",
            "The filter 'hoststate' is listed more than once.",
            id="a filter carried twice",
        ),
        pytest.param(
            _custom(location={"type": "views", "name": "no_such_view"}),
            "custom.links.0.location",
            "View 'no_such_view' does not exist or you don't have permission to see it.",
            id="a forbidden target",
        ),
    ],
)
def test_an_invalid_custom_link_names_the_offending_field(
    clients: ClientRegistry, link: dict[str, object], field: str, msg: str
) -> None:
    response = _write_stats_widget(clients, "host_stats", link)

    assert response.status_code == HTTPStatus.BAD_REQUEST, (
        f"Expected 400, got {response.status_code} {response.body!r}"
    )
    assert (
        response.json["fields"][
            f"body.widgets.test_widget.content.host_stats.contextual_link.{field}"
        ]["msg"]
        == msg
    )


def test_an_explicit_default_reads_back_as_default(clients: ClientRegistry) -> None:
    _write_stats_widget(clients, "host_stats", {"type": "default"})

    assert _written_link(clients) == {"type": "default"}
