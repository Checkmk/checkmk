#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Callable

from cmk.gui import hooks
from cmk.gui.main_menu import MainMenuRegistry
from cmk.gui.pages import PageRegistry
from cmk.gui.utils.roles import UserPermissions
from cmk.shared_typing.main_menu import NavItemTopic

from . import _views
from ._base import CustomizableSidebarSnapin as CustomizableSidebarSnapin
from ._base import PageHandlers as PageHandlers
from ._base import SidebarSnapin as SidebarSnapin
from ._base import VueSidebarSnapin as VueSidebarSnapin
from ._bookmarks import Bookmarks
from ._cache import RenderedSnapin as RenderedSnapin
from ._cache import SnapinCache as SnapinCache
from ._dashboards import Dashboards
from ._groups import HostGroups, ServiceGroups
from ._helpers import begin_footnote_links as begin_footnote_links
from ._helpers import bulletlink as bulletlink
from ._helpers import end_footnote_links as end_footnote_links
from ._helpers import footnotelinks as footnotelinks
from ._helpers import heading as heading
from ._helpers import iconlink as iconlink
from ._helpers import link as link
from ._helpers import make_main_menu as make_main_menu
from ._helpers import merge_registered_monitor_topics as merge_registered_monitor_topics
from ._helpers import monitor_menu_topic_registry as monitor_menu_topic_registry
from ._helpers import MonitorMenuTopicContributor as MonitorMenuTopicContributor
from ._helpers import MonitorMenuTopicRegistry as MonitorMenuTopicRegistry
from ._helpers import registered_monitor_menu_topics as registered_monitor_menu_topics
from ._helpers import render_link as render_link
from ._helpers import show_main_menu as show_main_menu
from ._helpers import snapin_site_choice as snapin_site_choice
from ._helpers import snapin_site_choice_variant as snapin_site_choice_variant
from ._helpers import snapin_width as snapin_width
from ._helpers import VisualItem as VisualItem
from ._helpers import VisualMenuItem as VisualMenuItem
from ._helpers import write_snapin_exception as write_snapin_exception
from ._master_control import MasterControlSnapin
from ._performance import Performance
from ._permission_section import (
    PERMISSION_SECTION_SIDEBAR_SNAPINS as PERMISSION_SECTION_SIDEBAR_SNAPINS,
)
from ._registry import all_snapins as all_snapins
from ._registry import CustomSnapins as CustomSnapins
from ._registry import snapin_registry as snapin_registry
from ._registry import SnapinRegistry as SnapinRegistry
from ._search import QuicksearchSnapin
from ._server_time import CurrentTime
from ._site_status import SiteStatus
from ._speedometer import Speedometer
from ._tactical_overview import TacticalOverviewSnapin
from ._views import default_view_menu_topics as default_view_menu_topics
from ._views import view_menu_items as view_menu_items


def register(
    snapin_registry_: SnapinRegistry,
    page_registry: PageRegistry,
    main_menu_registry: MainMenuRegistry,
    view_menu_topics: Callable[[UserPermissions], list[NavItemTopic]],
) -> None:
    hooks.register_builtin("commands-executed", SnapinCache.invalidate_logged_in_user)
    hooks.register_builtin(
        "failed-notifications-acknowledged", SnapinCache.invalidate_logged_in_user
    )
    snapin_registry_.register(Bookmarks)
    snapin_registry_.register(Dashboards)
    snapin_registry_.register(HostGroups)
    snapin_registry_.register(ServiceGroups)
    snapin_registry_.register(MasterControlSnapin)
    snapin_registry_.register(Performance)
    snapin_registry_.register(QuicksearchSnapin)
    snapin_registry_.register(CurrentTime)
    snapin_registry_.register(SiteStatus)
    snapin_registry_.register(Speedometer)
    snapin_registry_.register(TacticalOverviewSnapin)
    _views.register(page_registry, snapin_registry_, main_menu_registry, view_menu_topics)
