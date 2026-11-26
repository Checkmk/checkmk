#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest
from playwright.sync_api import Page

from tests.testlib.playwright.helpers import CmkCredentials
from tests.testlib.playwright.navigation import navigate_to_page
from tests.testlib.playwright.pom.setup.licensing import Licensing
from tests.testlib.system.site import Site


@pytest.fixture(name="licensing_page")
def _licensing_page(cmk_page: Page, site: Site, credentials: CmkCredentials) -> Licensing:
    """Entrypoint to test browser GUI. Navigates to 'Licensing page'."""
    return navigate_to_page(cmk_page, site.internal_url, credentials, Licensing)
