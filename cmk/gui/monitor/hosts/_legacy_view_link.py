#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from collections.abc import Sequence
from dataclasses import asdict

from cmk.gui.config import active_config
from cmk.gui.exceptions import HTTPRedirect
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.i18n import _
from cmk.gui.logged_in import user
from cmk.gui.monitor.legacy_context import build_link_url, ContextFilterTranslation
from cmk.gui.monitor.shared import FilterNode
from cmk.gui.top_heading import requested_drill_up
from cmk.gui.type_defs import FilterName, VisualContext
from cmk.shared_typing.drill_up_button import DrillUpButton
from cmk.shared_typing.monitoring.page_link_button import MonitoringPageLinkButton

from ._access import ALL_HOSTS_PERMISSION, LEGACY_ALL_HOSTS_VIEW_NAME
from .context_filters import translate_filters_for_link
from .page_url import all_hosts_url

# The classic views that list hosts as All hosts does.
_ALL_HOSTS_VIEW_NAMES = frozenset({LEGACY_ALL_HOSTS_VIEW_NAME, "searchhost"})


class AllHostsLinkButton:
    def __init__(self, teleport_target: str | None = None) -> None:
        self._teleport_target = teleport_target

    def __call__(self, view_name: str, context: VisualContext) -> None:
        """``context`` is the view's: its filters are taken over where the page can apply and show
        them."""
        if view_name != LEGACY_ALL_HOSTS_VIEW_NAME:
            return
        html.vue_component(
            "cmk-monitoring-page-link-button",
            data=asdict(
                MonitoringPageLinkButton(
                    url=_all_hosts_link_url(context),
                    title=_('Try the new "All hosts" view'),
                    teleport_target=self._teleport_target,
                )
            ),
        )


def redirect_to_all_hosts(
    view_name: str, context: VisualContext, dropped: Sequence[FilterName]
) -> None:
    """Open All hosts in place of a classic view of all hosts, for a user who may see it.
    ``dropped`` are the filters the dashboard's link left out."""
    if view_name in _ALL_HOSTS_VIEW_NAMES and user.may(ALL_HOSTS_PERMISSION):
        raise HTTPRedirect(
            _all_hosts_link_url(context, dropped=dropped, drill_up=requested_drill_up(request))
        )


def _all_hosts_link_url(
    context: VisualContext,
    *,
    dropped: Sequence[FilterName] = (),
    drill_up: DrillUpButton | None = None,
) -> str:
    return build_link_url(
        context,
        _translate_view_filters,
        lambda filter_node, unapplied: all_hosts_url(
            request,
            filter_node=filter_node,
            unapplied=unapplied,
            dropped=dropped,
            drill_up=drill_up,
        ),
    )


def _translate_view_filters(context: VisualContext) -> ContextFilterTranslation[FilterNode]:
    tag_groups = frozenset(group.id for group in active_config.tags.tag_groups)
    return translate_filters_for_link(context, tag_groups=tag_groups)
