#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence
from urllib.parse import urlencode

from cmk.gui.http import Request
from cmk.gui.monitor.legacy_context import encode_dropped_filters, encode_unapplied_filters
from cmk.gui.monitor.shared import encode_filter_node
from cmk.gui.top_heading import DRILLED_FROM_VAR
from cmk.gui.type_defs import FilterName
from cmk.shared_typing.drill_up_button import DrillUpButton
from cmk.web.utils.urls import makeuri_contextless

from ._api._filters import SERVICE_FILTER_NODE, ServiceFilterNode


def all_services_url(
    request: Request,
    *,
    filter_node: ServiceFilterNode | None = None,
    unapplied: Sequence[FilterName] = (),
    dropped: Sequence[FilterName] = (),
    drill_up: DrillUpButton | None = None,
) -> str:
    """Builds All services with the filter tree applied. The page names the ``unapplied`` legacy
    filters it can't apply and the ``dropped`` ones a dashboard's link left out. ``drill_up`` adds
    the way back.

    Raises:
        pydantic.ValidationError: if the filter tree does not validate against the page's filter
            model. Site conditions are checked by the page against its sites, not here.
    """
    return makeuri_contextless(
        request,
        [
            *encode_filter_node(SERVICE_FILTER_NODE, filter_node),
            *encode_unapplied_filters(unapplied),
            *encode_dropped_filters(dropped),
            *_drill_up_vars(drill_up),
        ],
        filename="monitor_all_services.py",
    )


def host_services_url(
    request: Request,
    *,
    host_name: str,
    site_id: str,
    open_host_panel: bool = False,
    filter_node: ServiceFilterNode | None = None,
    unapplied: Sequence[FilterName] = (),
    dropped: Sequence[FilterName] = (),
    drill_up: DrillUpButton | None = None,
) -> str:
    """Builds Services of host for one host, optionally with its host panel opened and the filter
    tree applied. The page names the ``unapplied`` legacy filters it can't apply and the
    ``dropped`` ones a dashboard's link left out. ``drill_up`` adds the way back.

    The panel is named in the fragment by the keys HOST_SLIDE_IN in HostServicesApp.vue reads.

    Raises:
        pydantic.ValidationError: if the filter tree does not validate against the page's filter
            model.
    """
    url = makeuri_contextless(
        request,
        [
            ("host", host_name),
            ("site", site_id),
            *encode_filter_node(SERVICE_FILTER_NODE, filter_node),
            *encode_unapplied_filters(unapplied),
            *encode_dropped_filters(dropped),
            *_drill_up_vars(drill_up),
        ],
        filename="monitor_host_services.py",
    )
    if not open_host_panel:
        return url
    return _with_panel(url, {"host": host_name, "site": site_id})


def host_service_panel_url(request: Request, *, host_name: str, site_id: str, service: str) -> str:
    """Builds Services of host for one host with the panel of one of its services opened.

    The panel is named in the fragment by the keys SERVICE_SLIDE_IN in HostServicesApp.vue reads.
    """
    return _with_panel(
        host_services_url(request, host_name=host_name, site_id=site_id), {"service": service}
    )


def _with_panel(url: str, panel: dict[str, str]) -> str:
    return f"{url}#{urlencode(panel)}"


def _drill_up_vars(drill_up: DrillUpButton | None) -> list[tuple[str, str]]:
    return [] if drill_up is None else [(DRILLED_FROM_VAR, drill_up.title)]
