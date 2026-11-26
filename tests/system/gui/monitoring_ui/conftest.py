#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest
from playwright.sync_api import Page

from tests.testlib.playwright.helpers import CmkCredentials
from tests.testlib.playwright.navigation import navigate_to_page
from tests.testlib.playwright.pom.monitor.dashboard import DashboardMobile
from tests.testlib.system.site import Site


@pytest.fixture(name="dashboard_page_mobile")
def fixture_dashboard_page_mobile(
    cmk_page: Page, site: Site, credentials: CmkCredentials
) -> DashboardMobile:
    """Entrypoint to test browser GUI in mobile view. Navigates to 'Main Dashboard'."""
    return navigate_to_page(cmk_page, site.internal_url_mobile, credentials, DashboardMobile)
