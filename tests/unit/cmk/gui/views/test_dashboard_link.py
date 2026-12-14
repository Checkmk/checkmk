#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from werkzeug.test import create_environ

from cmk.ccc.user import UserId
from cmk.gui.general_config import MonitoringViews
from cmk.gui.http import Request
from cmk.gui.type_defs import ViewSpec
from cmk.gui.views.dashboard_link import opens_monitoring_page
from cmk.gui.views.store import multisite_builtin_views

_DASHBOARD_LINK = "view_name=allhosts&_dashboard_link=1"


def _opens_monitoring_page(
    query: str,
    *,
    owner: UserId = UserId.builtin(),
    default_views: MonitoringViews = "new",
    output_format: str = "html",
) -> bool:
    view_spec: ViewSpec = {**multisite_builtin_views["allhosts"], "owner": owner}
    return opens_monitoring_page(
        Request(create_environ(query_string=query)),
        view_spec,
        default_views=default_views,
        output_format=output_format,
    )


def test_opens_monitoring_page_for_a_dashboard_link_to_a_built_in_view() -> None:
    assert _opens_monitoring_page(_DASHBOARD_LINK)


def test_opens_monitoring_page_not_for_a_link_from_elsewhere() -> None:
    assert not _opens_monitoring_page("view_name=allhosts")


def test_opens_monitoring_page_not_with_classic_default_views() -> None:
    assert not _opens_monitoring_page(_DASHBOARD_LINK, default_views="classic")


def test_opens_monitoring_page_not_for_a_user_copy_of_the_view() -> None:
    assert not _opens_monitoring_page(_DASHBOARD_LINK, owner=UserId("harry"))


def test_opens_monitoring_page_not_for_availability() -> None:
    assert not _opens_monitoring_page(f"{_DASHBOARD_LINK}&mode=availability")


def test_opens_monitoring_page_not_for_an_export() -> None:
    assert not _opens_monitoring_page(_DASHBOARD_LINK, output_format="csv")
