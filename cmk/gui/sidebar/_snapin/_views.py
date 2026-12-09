#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pprint
from collections.abc import Callable
from typing import override

from cmk.ccc.user import UserId
from cmk.gui import pagetypes
from cmk.gui.config import active_config, Config
from cmk.gui.dashboard import get_permitted_dashboards
from cmk.gui.http import response
from cmk.gui.i18n import _, _l
from cmk.gui.logged_in import user
from cmk.gui.main_menu import MainMenuRegistry
from cmk.gui.main_menu_pages import main_menu_page_registry
from cmk.gui.main_menu_types import MainMenuItem
from cmk.gui.monitor.hosts._pages._monitor_all_hosts import monitor_all_hosts_visual_spec
from cmk.gui.monitor.services._pages._monitor_all_services import (
    monitor_all_services_visual_spec,
)
from cmk.gui.nodevis.topology import ParentChildTopologyPage
from cmk.gui.pages import PageContext, PageEndpoint, PageRegistry
from cmk.gui.permissions import all_permissions
from cmk.gui.type_defs import Visual
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.views.store import get_permitted_views
from cmk.shared_typing.main_menu import NavItemHeader, NavItemIdEnum, NavItemShortcut, NavItemTopic

from ._base import SidebarSnapin
from ._helpers import (
    footnotelinks,
    is_menu_item_supported_visual,
    make_main_menu,
    merge_registered_monitor_topics,
    show_main_menu,
    VisualItem,
    VisualMenuItem,
)
from ._registry import SnapinRegistry


def register(
    page_registry: PageRegistry,
    snapin_registry: SnapinRegistry,
    main_menu_registry: MainMenuRegistry,
    view_menu_topics: Callable[[UserPermissions], list[NavItemTopic]],
) -> None:
    snapin_registry.register(Views)
    page_registry.register(PageEndpoint("export_views", ajax_export_views))

    main_menu_registry.register(
        MainMenuItem(
            id=NavItemIdEnum.monitoring,
            title=_l("Monitor"),
            sort_index=5,
            get_topics=view_menu_topics,
            shortcut=NavItemShortcut(key="m", alt=True),
            header=NavItemHeader(show_more=True),
            set_focus_on_element_by_id="unified-search-input-monitoring",
            hint=_l("Monitor hosts and services"),
        )
    )


class Views(SidebarSnapin):
    @staticmethod
    @override
    def type_name() -> str:
        return "views"

    @classmethod
    @override
    def title(cls) -> str:
        return _("Views")

    @classmethod
    @override
    def description(cls) -> str:
        return _("Links to global views")

    @override
    def show(self, config: Config) -> None:
        show_main_menu(
            treename="views",
            menu=self._get_view_menu_topics(UserPermissions.from_config(config, all_permissions())),
        )

        links = []
        if user.may("general.edit_views"):
            if config.debug:
                links.append((_("Export"), "export_views.py"))
            links.append((_("Edit"), "edit_views.py"))
            footnotelinks(links)

    def _get_view_menu_topics(self, user_permissions: UserPermissions) -> list[NavItemTopic]:
        return merge_registered_monitor_topics(
            make_main_menu(
                [item for item in view_menu_items(user_permissions) if item.type != "dashboards"],
                user_permissions,
            ),
            user_permissions,
        )


def ajax_export_views(ctx: PageContext) -> None:  # noqa: ARG001
    for view in get_permitted_views().values():
        view["owner"] = UserId.builtin()
        view["public"] = True
    response.set_data(pprint.pformat(get_permitted_views()))


def default_view_menu_topics(user_permissions: UserPermissions) -> list[NavItemTopic]:
    # Feature modules (e.g. Checkmk Maps) contribute their own Monitor topics
    # through the registry, so this core builder needs no feature-specific imports.
    return merge_registered_monitor_topics(
        make_main_menu(view_menu_items(user_permissions), user_permissions), user_permissions
    )


def view_menu_items(user_permissions: UserPermissions) -> list[VisualMenuItem]:
    page_type_items = _page_type_items(user_permissions)

    pages_to_show: list[tuple[str, Visual]] = []
    if user.may("general.parent_child_topology"):
        network_topology_visual_spec = ParentChildTopologyPage.visual_spec()
        pages_to_show.append((network_topology_visual_spec["name"], network_topology_visual_spec))

    # TODO: The sidebar should not know the All hosts and All services pages, their
    # permissions or the default monitoring views setting. Goal: the pages replace the
    # allhosts and allservices views through the main menu page registry, which cannot
    # replace views yet.
    views = get_permitted_views()
    if active_config.default_monitoring_views == "new":
        if user.may("view.allhosts"):
            all_hosts_visual_spec = monitor_all_hosts_visual_spec()
            pages_to_show.append((all_hosts_visual_spec["name"], all_hosts_visual_spec))
            views = {name: view for name, view in views.items() if name != "allhosts"}
        if user.may("view.allservices"):
            all_services_visual_spec = monitor_all_services_visual_spec()
            pages_to_show.append((all_services_visual_spec["name"], all_services_visual_spec))
            views = {name: view for name, view in views.items() if name != "allservices"}

    # Pages a feature plugin registered, rather than hardcoded above: this module is
    # edition-independent and must not import the non-free plugins themselves.
    for main_menu_page in main_menu_page_registry.values():
        if main_menu_page.is_permitted(user.may):
            pages_to_show.append((main_menu_page.ident, main_menu_page.visual_spec()))

    visuals_to_show: list[VisualMenuItem] = [
        VisualMenuItem("views", VisualItem(k, v)) for k, v in views.items()
    ]
    visuals_to_show += [
        VisualMenuItem("dashboards", VisualItem(k, v))
        for k, v in get_permitted_dashboards().items()
    ]
    visuals_to_show += [VisualMenuItem("pages", VisualItem(*e)) for e in pages_to_show]
    visuals_to_show += page_type_items

    return visuals_to_show


def _page_type_items(user_permissions: UserPermissions) -> list[VisualMenuItem]:
    # The page types that are implementing the PageRenderer API should also be
    # part of the menu. Bring them into a visual like structure to make it easy to
    # integrate them.
    page_type_items: list[VisualMenuItem] = []
    for page_type in pagetypes.all_page_types().values():
        if not issubclass(page_type, pagetypes.PageRenderer):
            continue

        for page in page_type.load().pages(user_permissions):
            if page._show_in_sidebar():  # noqa: SLF001
                visual = page.to_visual()
                visual["hidden"] = False  # Is currently not configurable for pagetypes
                visual["icon"] = None  # Is currently not configurable for pagetypes
                visual["main_menu_search_terms"] = []  # Is currently not configurable for pagetypes

                visual_menu_type_name = page_type.type_name()
                if is_menu_item_supported_visual(visual_menu_type_name):
                    page_type_items.append(
                        VisualMenuItem(visual_menu_type_name, VisualItem(page.name(), visual))
                    )
                else:
                    raise TypeError(f"Unsupported visual menu type name: {visual_menu_type_name}")

    return page_type_items
