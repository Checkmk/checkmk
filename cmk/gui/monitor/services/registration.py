#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from cmk.gui.hooks import register_builtin
from cmk.gui.main_menu_pages import MainMenuPage
from cmk.gui.monitor.command import DowntimeRecurrences, MonitorCommands
from cmk.gui.monitor.legacy_context import FilterTitleLookup
from cmk.gui.monitor.setup_folders import SetupFolderSource
from cmk.gui.openapi.framework.registry import VersionedEndpointRegistry
from cmk.gui.openapi.restful_objects.endpoint_family import EndpointFamilyRegistry
from cmk.gui.pages import PageRegistry
from cmk.gui.view_replacements import ViewReplacement, ViewReplacementRegistry

from ._access import ALL_SERVICES_PERMISSION, LEGACY_ALL_SERVICES_VIEW_NAME
from ._api._registration import register_endpoints
from ._legacy_view_link import (
    AllServicesLinkButton,
    HostServicesLinkButton,
    redirect_to_new_services_view,
)
from ._page_menu import HostMenus
from ._pages._monitor_all_services import monitor_all_services_visual_spec
from ._pages._registration import register_pages


def register(
    endpoint_family_registry: EndpointFamilyRegistry,
    versioned_endpoint_registry: VersionedEndpointRegistry,
    page_registry: PageRegistry,
    command_registry: MonitorCommands,
    downtime_recurrences: DowntimeRecurrences,
    host_menus: HostMenus,
    teleport_target: str | None,
    setup_folders: SetupFolderSource,
    look_up_filter_title: FilterTitleLookup,
    view_replacement_registry: ViewReplacementRegistry,
) -> None:
    register_endpoints(endpoint_family_registry, versioned_endpoint_registry, setup_folders)
    register_pages(
        page_registry,
        command_registry,
        downtime_recurrences,
        host_menus,
        teleport_target,
        setup_folders,
        look_up_filter_title,
    )
    register_builtin("experimental_view_button", HostServicesLinkButton(teleport_target))
    register_builtin("experimental_view_button", AllServicesLinkButton(teleport_target))
    register_builtin("view_redirect", redirect_to_new_services_view)
    view_replacement_registry.register(
        ViewReplacement(
            LEGACY_ALL_SERVICES_VIEW_NAME,
            MainMenuPage(
                "monitor_all_services",
                monitor_all_services_visual_spec,
                is_permitted=lambda may: may(ALL_SERVICES_PERMISSION),
            ),
            lambda config: config.default_monitoring_views == "new",
        )
    )
