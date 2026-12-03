#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.ccc.user import UserId
from cmk.gui.htmllib.generator import ClickAction
from cmk.gui.logged_in import LoggedInUser, UserDefaultConfig
from cmk.gui.page_menu import PageMenu, PageMenuLink
from cmk.gui.role_types import BuiltInUserRole
from cmk.gui.utils.roles import UserPermissions
from cmk.maps.gui._page_menu import (
    images_breadcrumb,
    images_page_menu,
    map_list_page_menu,
    maps_breadcrumb,
    PAGE_MENU_EVENT,
)
from cmk.maps.gui._settings import MapListView

# Checkmk's page menu adds its display options from the request.
pytestmark = pytest.mark.usefixtures("request_context")

_MAP_ADMIN = ("general.edit_map", "maps.configure")


def _user(*permissions: str) -> LoggedInUser:
    """A user whose one role grants exactly ``permissions``."""
    user_id = UserId("someone")
    role = BuiltInUserRole(alias="User", permissions=dict.fromkeys(permissions, True), builtin=True)
    return LoggedInUser(
        user_id,
        UserPermissions({"user": role}, {}, {user_id: ["user"]}, []),
        defaults=UserDefaultConfig(
            users={}, default_language="en", default_show_mode="default_show_less"
        ),
    )


def _menu(acting_user: LoggedInUser, layout: MapListView = "cards") -> PageMenu:
    return map_list_page_menu(
        acting_user, maps_breadcrumb(), settings_url="maps_settings.py", layout=layout
    )


def _entry_names(menu: PageMenu, dropdown: str) -> list[str | None]:
    return [entry.name for topic in menu[dropdown].topics for entry in topic.entries]


def test_a_map_admin_gets_all_list_actions() -> None:
    assert _entry_names(_menu(_user(*_MAP_ADMIN)), "maps") == [
        "maps_create",
        "maps_import",
        "maps_images",
        "maps_settings",
    ]


def test_a_user_who_may_only_configure_maps_gets_the_settings_but_no_image_library() -> None:
    assert _entry_names(_menu(_user("maps.configure")), "maps") == ["maps_settings"]


def test_add_map_is_the_quick_button() -> None:
    assert "maps_create" in [entry.name for entry in _menu(_user(*_MAP_ADMIN)).shortcuts]


def test_actions_dispatch_the_event_the_app_listens_for() -> None:
    create = next(
        entry for entry in _menu(_user(*_MAP_ADMIN)).shortcuts if entry.name == "maps_create"
    )
    assert isinstance(create.item, PageMenuLink)
    assert create.item.link.click_action == ClickAction(
        action="page_menu_dispatch_custom_event",
        arguments={"name": PAGE_MENU_EVENT, "detail": "create"},
    )


@pytest.mark.parametrize(
    "shown, offered",
    [
        pytest.param("cards", "maps_show_table", id="cards"),
        pytest.param("table", "maps_show_cards", id="table"),
    ],
)
def test_display_offers_the_layout_not_shown(shown: MapListView, offered: str) -> None:
    assert _entry_names(_menu(_user(), shown), "display")[-1:] == [offered]


def test_layout_switch_is_suggested() -> None:
    assert "maps_show_table" in {entry.name for entry in _menu(_user()).suggestions}


def test_layout_switch_keeps_what_the_list_put_in_the_url() -> None:
    switch = next(entry for entry in _menu(_user()).suggestions if entry.name == "maps_show_table")
    assert isinstance(switch.item, PageMenuLink)
    assert switch.item.link.click_action == ClickAction(
        action="page_menu_reload_with_vars", arguments={"vars": {"layout": "table"}}
    )


def test_user_without_permissions_gets_no_list_actions() -> None:
    assert _entry_names(_menu(_user()), "maps") == []


def test_upload_is_the_quick_button_of_the_image_library() -> None:
    menu = images_page_menu(images_breadcrumb())
    assert "maps_upload_image" in [entry.name for entry in menu.shortcuts]
