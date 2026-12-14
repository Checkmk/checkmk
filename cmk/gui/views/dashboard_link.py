#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""A dashboard's link to a classic view may open a new monitoring page instead."""

from typing import Final

from cmk.ccc.user import UserId
from cmk.gui.general_config import MonitoringViews
from cmk.gui.http import Request
from cmk.gui.type_defs import ViewSpec

# The leading underscore keeps it out of the view's own links.
DASHBOARD_LINK_VAR: Final = "_dashboard_link"


def opens_monitoring_page(
    request: Request, view_spec: ViewSpec, *, default_views: MonitoringViews, output_format: str
) -> bool:
    """Whether a dashboard's link may open a new monitoring page instead of this built-in view,
    shown on screen. A user's copy of the view may show other objects."""
    return (
        request.has_var(DASHBOARD_LINK_VAR)
        and default_views == "new"
        and view_spec["owner"] == UserId.builtin()
        and request.var("mode") != "availability"
        and output_format == "html"
    )
