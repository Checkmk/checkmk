#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence

from cmk.gui.http import Request
from cmk.gui.monitor.legacy_context import encode_dropped_filters, encode_unapplied_filters
from cmk.gui.monitor.shared import encode_filter_node, FILTER_NODE, FilterNode
from cmk.gui.top_heading import DRILLED_FROM_VAR
from cmk.gui.type_defs import FilterName
from cmk.shared_typing.drill_up_button import DrillUpButton
from cmk.web.utils.urls import makeuri_contextless


def all_hosts_url(
    request: Request,
    *,
    filter_node: FilterNode | None = None,
    search: str = "",
    unapplied: Sequence[FilterName] = (),
    dropped: Sequence[FilterName] = (),
    drill_up: DrillUpButton | None = None,
) -> str:
    """Builds all hosts with the filter tree applied and the text in its search box. The page
    names the ``unapplied`` legacy filters it can't apply and the ``dropped`` ones a dashboard's
    link left out. ``drill_up`` adds the way back.

    Raises:
        pydantic.ValidationError: if the filter tree does not validate against the page's filter
            model. Site conditions are checked by the page against its sites, not here.
    """
    vars_ = encode_filter_node(FILTER_NODE, filter_node)
    if search:
        vars_.append(("q", search))
    vars_.extend(encode_unapplied_filters(unapplied))
    vars_.extend(encode_dropped_filters(dropped))
    if drill_up is not None:
        vars_.append((DRILLED_FROM_VAR, drill_up.title))
    return makeuri_contextless(request, vars_, filename="monitor_all_hosts.py")
