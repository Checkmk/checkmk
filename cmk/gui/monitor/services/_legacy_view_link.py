#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from collections.abc import Sequence
from dataclasses import asdict

from cmk.gui.exceptions import HTTPRedirect
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.i18n import _
from cmk.gui.logged_in import user
from cmk.gui.monitor.legacy_context import build_link_url
from cmk.gui.top_heading import requested_drill_up
from cmk.gui.type_defs import FilterName, VisualContext
from cmk.shared_typing.drill_up_button import DrillUpButton
from cmk.shared_typing.monitoring.page_link_button import MonitoringPageLinkButton

from ._access import (
    ALL_SERVICES_PERMISSION,
    LEGACY_ALL_SERVICES_VIEW_NAME,
    LEGACY_HOST_VIEW_NAME,
)
from .context_filters import (
    remove_host_picking_filters,
    translate_filters_for_all_services_link,
    translate_filters_for_host_services_link,
)
from .page_url import all_services_url, host_services_url

# The classic views that list services as All services does.
_ALL_SERVICES_VIEW_NAMES = frozenset({LEGACY_ALL_SERVICES_VIEW_NAME, "searchsvc"})
ALL_SERVICES_SURVEY_URL = "https://survey.checkmk.com/index.php/527348?lang=en"


class HostServicesLinkButton:
    def __init__(self, teleport_target: str | None = None) -> None:
        self._teleport_target = teleport_target

    def __call__(self, view_name: str, context: VisualContext) -> None:
        """``context`` is the view's: its filters are taken over where the page can apply and show
        them."""
        if view_name != LEGACY_HOST_VIEW_NAME:
            return
        if not (host_name := request.var("host")) or not (site_id := request.var("site")):
            return
        html.vue_component(
            "cmk-monitoring-page-link-button",
            data=asdict(
                MonitoringPageLinkButton(
                    url=_host_services_link_url(context, host_name, site_id),
                    title=_('Try the new "Services of host" view'),
                    teleport_target=self._teleport_target,
                )
            ),
        )


class AllServicesLinkButton:
    def __init__(self, teleport_target: str | None = None) -> None:
        self._teleport_target = teleport_target

    def __call__(self, view_name: str, context: VisualContext) -> None:
        """``context`` is the view's: its filters are taken over where the page can apply and show
        them."""
        if view_name != LEGACY_ALL_SERVICES_VIEW_NAME:
            return
        html.vue_component(
            "cmk-monitoring-page-link-button",
            data=asdict(
                MonitoringPageLinkButton(
                    url=_all_services_link_url(context),
                    title=_('Try the new "All services" view'),
                    teleport_target=self._teleport_target,
                    survey_url=ALL_SERVICES_SURVEY_URL,
                )
            ),
        )


def redirect_to_new_services_view(
    view_name: str, context: VisualContext, dropped: Sequence[FilterName]
) -> None:
    """Open All services or Services of host in place of the classic view that lists the same.
    ``dropped`` are the filters the dashboard's link left out. Services of host needs the host and
    its site, and no permission beyond the classic view's."""
    drill_up = requested_drill_up(request)
    if view_name in _ALL_SERVICES_VIEW_NAMES and user.may(ALL_SERVICES_PERMISSION):
        raise HTTPRedirect(_all_services_link_url(context, dropped=dropped, drill_up=drill_up))
    if (
        view_name == LEGACY_HOST_VIEW_NAME
        and (host_name := request.var("host"))
        and (site_id := request.var("site"))
    ):
        raise HTTPRedirect(
            _host_services_link_url(context, host_name, site_id, dropped=dropped, drill_up=drill_up)
        )


def _all_services_link_url(
    context: VisualContext,
    *,
    dropped: Sequence[FilterName] = (),
    drill_up: DrillUpButton | None = None,
) -> str:
    return build_link_url(
        context,
        translate_filters_for_all_services_link,
        lambda filter_node, unapplied: all_services_url(
            request,
            filter_node=filter_node,
            unapplied=unapplied,
            dropped=dropped,
            drill_up=drill_up,
        ),
    )


def _host_services_link_url(
    context: VisualContext,
    host_name: str,
    site_id: str,
    *,
    dropped: Sequence[FilterName] = (),
    drill_up: DrillUpButton | None = None,
) -> str:
    return build_link_url(
        # Also keeps the host filters out of what a failed translation reports.
        remove_host_picking_filters(context),
        translate_filters_for_host_services_link,
        lambda filter_node, unapplied: host_services_url(
            request,
            host_name=host_name,
            site_id=site_id,
            filter_node=filter_node,
            unapplied=unapplied,
            dropped=dropped,
            drill_up=drill_up,
        ),
    )
