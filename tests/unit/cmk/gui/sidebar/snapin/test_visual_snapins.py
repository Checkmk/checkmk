#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Tests for the snap-ins that list visuals: views and dashboards."""

# mypy: disable-error-code="explicit-any"

import dataclasses
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

import pytest

from cmk.ccc.user import UserId
from cmk.gui.config import Config
from cmk.gui.general_config import MonitoringViews
from cmk.gui.http import request, response
from cmk.gui.logged_in import user
from cmk.gui.main_menu_pages import MainMenuPage
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.sidebar._snapin._dashboards import Dashboards
from cmk.gui.sidebar._snapin._helpers import make_main_menu, VisualItem, VisualMenuItem
from cmk.gui.sidebar._snapin._views import (
    ajax_export_views,
    assemble_view_menu_items,
    default_view_menu_topics,
    Views,
)
from cmk.gui.type_defs import Visual
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.view_replacements import view_replacement_registry, ViewReplacement
from cmk.gui.views.builtin_views import builtin_views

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


def _page(
    ident: str, *, is_permitted: Callable[[Callable[[str], bool]], bool] = lambda _may: True
) -> MainMenuPage:
    return MainMenuPage(ident, lambda: _visual(ident, ident.title()), is_permitted=is_permitted)


def _replacement(view_name: str, page: MainMenuPage) -> ViewReplacement:
    return ViewReplacement(view_name, page, lambda _config: True)


def _may_anything(_permission: str) -> bool:
    return True


def _menu_items(
    *,
    views: Mapping[str, Visual] | None = None,
    dashboards: Mapping[str, Visual] | None = None,
    pages: Sequence[MainMenuPage] = (),
    replacements: Sequence[ViewReplacement] = (),
    page_type_items: Sequence[VisualMenuItem] = (),
    may: Callable[[str], bool] = _may_anything,
) -> set[tuple[str, str]]:
    return {
        (item.type, item.item.name)
        for item in assemble_view_menu_items(
            views=views or {},
            dashboards=dashboards or {},
            pages=pages,
            replacements=replacements,
            page_type_items=page_type_items,
            may=may,
        )
    }


def test_view_menu_items_collects_views_dashboards_pages_and_page_types() -> None:
    page_type_item = VisualMenuItem("reports", VisualItem("myreport", _visual("myreport", "R")))

    assert _menu_items(
        views={"hostproblems": _visual("hostproblems", "Host problems")},
        dashboards={"main": _visual("main", "Main dashboard")},
        pages=[_page("mypage")],
        page_type_items=[page_type_item],
    ) == {
        ("views", "hostproblems"),
        ("dashboards", "main"),
        ("pages", "mypage"),
        ("reports", "myreport"),
    }


def test_view_menu_items_skip_a_page_without_its_permission() -> None:
    assert not _menu_items(
        pages=[_page("mypage", is_permitted=lambda may: may("general.mypage"))],
        may=lambda permission: permission != "general.mypage",
    )


def test_view_menu_items_offer_a_replacement_page_instead_of_its_view() -> None:
    assert _menu_items(
        views={"oldview": _visual("oldview", "Old view")},
        replacements=[_replacement("oldview", _page("newpage"))],
    ) == {("pages", "newpage")}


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


def _monitor_menu_entry_ids(
    views: Mapping[str, Visual], replacements: Sequence[ViewReplacement]
) -> list[str]:
    items = assemble_view_menu_items(
        views=views,
        dashboards={},
        pages=[],
        replacements=replacements,
        page_type_items=[],
        may=_may_anything,
    )
    return [
        entry.id for topic in make_main_menu(items, USER_PERMISSIONS) for entry in topic.entries
    ]


def test_view_menu_lists_all_services_right_below_all_hosts_with_new_views() -> None:
    entry_ids = _monitor_menu_entry_ids(
        {"searchhost": builtin_views["searchhost"]},
        view_replacement_registry.in_effect(Config(default_monitoring_views="new"), _may_anything),
    )

    assert entry_ids.index("monitor_all_services") == entry_ids.index("monitor_all_hosts") + 1


def test_view_menu_keeps_the_hidden_all_services_view_hidden_with_classic_views() -> None:
    entry_ids = _monitor_menu_entry_ids(
        {"allservices": builtin_views["allservices"]},
        view_replacement_registry.in_effect(
            Config(default_monitoring_views="classic"), _may_anything
        ),
    )

    assert not {"allservices", "monitor_all_services"} & set(entry_ids)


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
