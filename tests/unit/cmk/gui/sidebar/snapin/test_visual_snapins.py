#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Tests for the snap-ins that list visuals: views and dashboards."""

# mypy: disable-error-code="explicit-any"

import dataclasses
from collections.abc import Iterator
from typing import Any

import pytest

from cmk.ccc.user import UserId
from cmk.gui.config import Config
from cmk.gui.general_config import MonitoringViews
from cmk.gui.http import request, response
from cmk.gui.logged_in import user
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.sidebar._snapin._dashboards import Dashboards
from cmk.gui.sidebar._snapin._views import (
    ajax_export_views,
    default_view_menu_topics,
    view_menu_items,
    Views,
)
from cmk.gui.type_defs import Visual
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.views.builtin_views import builtin_views
from tests.testlib.unit.gui.web_test_app import SetConfig

USER_PERMISSIONS = UserPermissions({}, {}, {}, [])


@pytest.fixture(name="permissive_user", autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def fixture_permissive_user(
    request_context: None,  # noqa: ARG001  # Unused fixtures are needed for setup side effects
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda x: True)  # noqa: ARG005
        yield


def _visual(name: str, title: str, *, topic: str = "overview") -> Visual:
    spec: dict[str, Any] = {
        "owner": UserId.builtin(),
        "name": name,
        "context": {},
        "single_infos": [],
        "add_context_to_title": False,
        "title": title,
        "description": "",
        "topic": topic,
        "sort_index": 10,
        "is_show_more": False,
        "icon": None,
        "hidden": False,
        "hidebutton": False,
        "public": True,
        "packaged": False,
        "link_from": {},
        "main_menu_search_terms": [],
    }
    return spec  # type: ignore[return-value]


def _page_context(config: Config) -> PageContext:
    return PageContext(
        config=config,
        request=request,
        transactions=transactions,
        session=session,
        user_permissions=UserPermissions.from_config(config, all_permissions()),
    )


def test_views_metadata() -> None:
    assert Views.type_name() == "views"
    assert Views.title() == "Views"
    assert Views.description() == "Links to global views"


def test_dashboards_metadata() -> None:
    assert Dashboards.type_name() == "dashboards"
    assert Dashboards.title() == "Dashboards"
    assert Dashboards.description() == "Links to all dashboards"


def test_view_menu_items_collects_views_and_dashboards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_views",
            lambda: {"hostproblems": _visual("hostproblems", "Host problems")},
        )
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_dashboards",
            lambda: {"main": _visual("main", "Main dashboard")},
        )
        items = view_menu_items(USER_PERMISSIONS, Config())

    by_type = {item.type: item for item in items if item.item.name in ("hostproblems", "main")}
    assert by_type["views"].item.name == "hostproblems"
    assert by_type["dashboards"].item.name == "main"


def test_view_menu_items_includes_the_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Registered pages and the All hosts and All services pages are not visuals but must
    still show up in the Monitor menu, so they are wrapped into a visual-like structure."""
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_views", dict)
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        items = view_menu_items(USER_PERMISSIONS, Config())

    assert "pages" in {item.type for item in items}


def test_view_menu_items_skips_the_pages_without_the_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda x: False)  # noqa: ARG005
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_views", dict)
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        items = view_menu_items(USER_PERMISSIONS, Config())

    assert "pages" not in {item.type for item in items}


def test_default_view_menu_topics_are_built_from_the_menu_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_views",
            lambda: {"hostproblems": _visual("hostproblems", "Host problems")},
        )
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        topics = default_view_menu_topics(USER_PERMISSIONS)

    assert "hostproblems" in {entry.id for topic in topics for entry in topic.entries}


@pytest.mark.parametrize(
    ("default_views", "shown", "not_shown"),
    [
        pytest.param("new", "monitor_all_hosts", "allhosts", id="new"),
        pytest.param("classic", "allhosts", "monitor_all_hosts", id="classic"),
    ],
)
def test_view_menu_offers_all_hosts_of_the_default_monitoring_views(
    monkeypatch: pytest.MonkeyPatch,
    set_config: SetConfig,
    default_views: MonitoringViews,
    shown: str,
    not_shown: str,
) -> None:
    with monkeypatch.context() as m, set_config(default_monitoring_views=default_views):
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_views",
            lambda: {"allhosts": builtin_views["allhosts"]},
        )
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        topics = default_view_menu_topics(USER_PERMISSIONS)

    entry_ids = {entry.id for topic in topics for entry in topic.entries}
    assert shown in entry_ids
    assert not_shown not in entry_ids


@pytest.mark.parametrize(
    ("default_views", "shown", "not_shown"),
    [
        pytest.param("new", "monitor_all_services", "allservices", id="new"),
        pytest.param("classic", "allservices", "monitor_all_services", id="classic"),
    ],
)
def test_view_menu_offers_all_services_of_the_default_monitoring_views(
    monkeypatch: pytest.MonkeyPatch,
    set_config: SetConfig,
    default_views: MonitoringViews,
    shown: str,
    not_shown: str,
) -> None:
    """The classic view is hidden by default, so an unhidden copy shows that the new page
    takes its place rather than adding a second "All services" entry."""
    with monkeypatch.context() as m, set_config(default_monitoring_views=default_views):
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_views",
            lambda: {"allservices": _visual("allservices", "All services")},
        )
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        topics = default_view_menu_topics(USER_PERMISSIONS)

    entry_ids = {entry.id for topic in topics for entry in topic.entries}
    assert shown in entry_ids
    assert not_shown not in entry_ids


def test_view_menu_keeps_the_hidden_all_services_view_hidden_with_classic_views(
    monkeypatch: pytest.MonkeyPatch, set_config: SetConfig
) -> None:
    with monkeypatch.context() as m, set_config(default_monitoring_views="classic"):
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_views",
            lambda: {"allservices": builtin_views["allservices"]},
        )
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        topics = default_view_menu_topics(USER_PERMISSIONS)

    entry_ids = {entry.id for topic in topics for entry in topic.entries}
    assert not {"allservices", "monitor_all_services"} & entry_ids


def test_view_menu_skips_all_services_without_the_permission(
    monkeypatch: pytest.MonkeyPatch, set_config: SetConfig
) -> None:
    with monkeypatch.context() as m, set_config(default_monitoring_views="new"):
        m.setattr(user, "may", lambda x: x != "view.allservices")
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_views", dict)
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        topics = default_view_menu_topics(USER_PERMISSIONS)

    assert "monitor_all_services" not in {entry.id for topic in topics for entry in topic.entries}


def test_view_menu_lists_all_services_right_below_all_hosts(
    monkeypatch: pytest.MonkeyPatch, set_config: SetConfig
) -> None:
    with monkeypatch.context() as m, set_config(default_monitoring_views="new"):
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_views",
            lambda: {"searchhost": builtin_views["searchhost"]},
        )
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        topics = default_view_menu_topics(USER_PERMISSIONS)

    overview = next(topic for topic in topics if topic.id == "overview")
    entry_ids = [entry.id for entry in overview.entries]
    assert entry_ids.index("monitor_all_services") == entry_ids.index("monitor_all_hosts") + 1


@pytest.mark.usefixtures("patch_theme")
@pytest.mark.parametrize(
    ("default_views", "shown", "not_shown"),
    [
        pytest.param("new", "monitor_all_hosts.py", "view_name=allhosts", id="new"),
        pytest.param("classic", "view_name=allhosts", "monitor_all_hosts.py", id="classic"),
    ],
)
def test_views_snapin_offers_all_hosts_of_the_default_monitoring_views_it_is_shown_with(
    monkeypatch: pytest.MonkeyPatch,
    load_config: Config,
    default_views: MonitoringViews,
    shown: str,
    not_shown: str,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_views",
            lambda: {"allhosts": builtin_views["allhosts"]},
        )
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        with output_funnel.plugged():
            Views().show(dataclasses.replace(load_config, default_monitoring_views=default_views))
            rendered = output_funnel.drain()

    assert shown in rendered
    assert not_shown not in rendered


@pytest.mark.usefixtures("patch_theme")
def test_views_snapin_offers_the_edit_link(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_views",
            lambda: {"allhosts": _visual("allhosts", "All hosts")},
        )
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        with output_funnel.plugged():
            Views().show(load_config)
            rendered = output_funnel.drain()

    assert "All hosts" in rendered
    assert "edit_views.py" in rendered
    assert "export_views.py" not in rendered


@pytest.mark.usefixtures("patch_theme")
def test_views_snapin_leaves_dashboards_to_the_dashboards_snapin(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_views",
            lambda: {"allhosts": _visual("allhosts", "All hosts")},
        )
        m.setattr(
            "cmk.gui.sidebar._snapin._views.get_permitted_dashboards",
            lambda: {"main": _visual("main", "Main dashboard")},
        )
        with output_funnel.plugged():
            Views().show(load_config)
            rendered = output_funnel.drain()

    assert "All hosts" in rendered
    assert "Main dashboard" not in rendered


@pytest.mark.usefixtures("patch_theme")
def test_views_snapin_offers_the_export_link_only_in_debug_mode(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_views", dict)
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        with output_funnel.plugged():
            Views().show(dataclasses.replace(load_config, debug=True))
            rendered = output_funnel.drain()

    assert "export_views.py" in rendered


@pytest.mark.usefixtures("patch_theme")
def test_views_snapin_hides_the_footnote_links_without_the_permission(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda x: x != "general.edit_views")
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_views", dict)
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_dashboards", dict)
        with output_funnel.plugged():
            Views().show(load_config)
            rendered = output_funnel.drain()

    assert "edit_views.py" not in rendered


def test_export_views_publishes_every_permitted_view(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    """The export is a debugging aid meant to be pasted into a site config, so the owner is
    stripped and everything is made public."""
    views = {"allhosts": _visual("allhosts", "All hosts")}
    views["allhosts"]["owner"] = UserId("harry")
    views["allhosts"]["public"] = False
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar._snapin._views.get_permitted_views", lambda: views)
        ajax_export_views(_page_context(load_config))

    assert views["allhosts"]["owner"] == UserId.builtin()
    assert views["allhosts"]["public"] is True
    assert b"allhosts" in response.get_data()


def test_dashboard_menu_items_are_grouped_into_topics(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            "cmk.gui.sidebar._snapin._dashboards.get_permitted_dashboards",
            lambda: {"main": _visual("main", "Main dashboard")},
        )
        topics = Dashboards()._get_dashboard_menu_items(USER_PERMISSIONS)  # noqa: SLF001

    assert "main" in {entry.id for topic in topics for entry in topic.entries}


@pytest.mark.usefixtures("patch_theme")
def test_dashboards_snapin_offers_the_edit_link(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            "cmk.gui.sidebar._snapin._dashboards.get_permitted_dashboards",
            lambda: {"main": _visual("main", "Main dashboard")},
        )
        with output_funnel.plugged():
            Dashboards().show(load_config)
            rendered = output_funnel.drain()

    assert "Main dashboard" in rendered
    assert "edit_dashboards.py" in rendered
    assert "export_dashboards.py" not in rendered


@pytest.mark.usefixtures("patch_theme")
def test_dashboards_snapin_offers_the_export_link_only_in_debug_mode(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar._snapin._dashboards.get_permitted_dashboards", dict)
        with output_funnel.plugged():
            Dashboards().show(dataclasses.replace(load_config, debug=True))
            rendered = output_funnel.drain()

    assert "export_dashboards.py" in rendered


@pytest.mark.usefixtures("patch_theme")
def test_dashboards_snapin_hides_the_footnote_links_without_the_permission(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda x: x != "general.edit_dashboards")
        m.setattr("cmk.gui.sidebar._snapin._dashboards.get_permitted_dashboards", dict)
        with output_funnel.plugged():
            Dashboards().show(load_config)
            rendered = output_funnel.drain()

    assert "edit_dashboards.py" not in rendered
