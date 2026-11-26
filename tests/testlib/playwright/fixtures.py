#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Browser fixtures on the shared `site`: logged in pages to start a GUI test from.

Register from a conftest's `pytest_addoption` via
`tests.testlib.pytest_helpers.registration.register_pytest_plugins`, together with
`tests.testlib.playwright.plugin`.
"""

from collections.abc import Iterator

import pytest
from playwright.sync_api import BrowserContext, Page

from tests.testlib.common.utils2 import is_cleanup_enabled
from tests.testlib.playwright.helpers import CmkCredentials
from tests.testlib.playwright.navigation import navigate_to_page
from tests.testlib.playwright.plugin import PageGetter
from tests.testlib.playwright.pom.customize.edit_dashboard import EditDashboards
from tests.testlib.playwright.pom.graphing.fixtures import (
    fixture_admin_graph_pin,
    fixture_combined_graphs_page,
    fixture_combined_graphs_page_all_services,
    fixture_custom_graph_for_editing,
    fixture_custom_graph_to_delete,
    fixture_dashboard_action_menu_surfaces,
    fixture_dashboard_with_action_menu_widgets,
    fixture_graph_collection,
    fixture_graph_data_requests,
    fixture_graph_hosts_with_varying_data,
    fixture_javascript_errors,
    fixture_preferred_default_range,
    fixture_requested_urls,
    fixture_rrd_metric_source,
    fixture_saved_custom_graph,
    fixture_scatterplot_widget,
    fixture_service_graphs,
    fixture_service_graphs_hover_popup,
    fixture_stored_graph_pin,
)
from tests.testlib.playwright.pom.monitor.custom_dashboard import CustomDashboard
from tests.testlib.playwright.pom.monitor.dashboard import MainDashboard
from tests.testlib.playwright.pom.monitor.hosts_dashboard import LinuxHostsDashboard
from tests.testlib.playwright.pom.setup.fixtures import notification_user
from tests.testlib.playwright.pom.setup.hosts import AddHost, SetupHost
from tests.testlib.system.host_details import HostDetails
from tests.testlib.system.pytest_helpers.shared_fixtures import unique_faker
from tests.testlib.system.site import ADMIN_USER, Site

# Importing the fixtures into this plugin is what registers them with pytest;
# these lists only keep the imports from being flagged as unused.
setup_fixtures = [notification_user]
graphing_fixtures = [
    fixture_admin_graph_pin,
    fixture_combined_graphs_page,
    fixture_combined_graphs_page_all_services,
    fixture_custom_graph_for_editing,
    fixture_custom_graph_to_delete,
    fixture_dashboard_action_menu_surfaces,
    fixture_dashboard_with_action_menu_widgets,
    fixture_graph_collection,
    fixture_graph_data_requests,
    fixture_graph_hosts_with_varying_data,
    fixture_javascript_errors,
    fixture_preferred_default_range,
    fixture_requested_urls,
    fixture_rrd_metric_source,
    fixture_saved_custom_graph,
    fixture_scatterplot_widget,
    fixture_service_graphs,
    fixture_service_graphs_hover_popup,
    fixture_stored_graph_pin,
]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-rules",
        action="store_true",
        default=False,
        help="Store updated rule output as static references: rules already stored as reference"
        "are updated and new ones are added.",
    )


def pytest_collection_modifyitems(items: list[pytest.Function]) -> None:
    """Work around playwright-pytest#195: group tests by function, not by browser session.

    Link: https://github.com/microsoft/playwright-pytest/issues/195

    playwright-pytest parametrizes 'browser_name' at session scope, which causes pytest
    to interleave parametrized test cases across functions. This stable sort restores the
    expected behavior of running all cases for one function before moving to the next.

    Only the browser tests are sorted, within the slots they already take: the order
    of all other tests stays as it is.
    """
    slots = [i for i, item in enumerate(items) if "browser_name" in item.fixturenames]
    browser_items = sorted(
        (items[i] for i in slots),
        key=lambda item: (
            str(item.path),
            getattr(item, "originalname", item.name.split("[")[0]),
        ),
    )
    for i, item in zip(slots, browser_items, strict=True):
        items[i] = item


@pytest.fixture(name="credentials", scope="session")
def fixture_credentials(site: Site) -> CmkCredentials:
    """Return admin user credentials of the Checkmk site."""
    return CmkCredentials(username=ADMIN_USER, password=site.admin_password)


@pytest.fixture(name="dashboard_page")
def fixture_dashboard_page(
    cmk_page: Page, site: Site, credentials: CmkCredentials
) -> MainDashboard:
    """Entrypoint to test browser GUI. Navigates to 'Main Dashboard'."""
    return navigate_to_page(cmk_page, site.internal_url, credentials, MainDashboard)


@pytest.fixture(name="cloned_linux_hosts_dashboard")
def fixture_cloned_linux_hosts_dashboard(
    dashboard_page: MainDashboard,
) -> Iterator[CustomDashboard]:
    """A customized copy of the built-in 'Linux hosts' dashboard, open and ready for edits.

    A built-in dashboard takes no widgets of its own, so any test adding one works on a clone.
    """
    linux_hosts_dashboard = LinuxHostsDashboard(dashboard_page.page)
    # Clones sharing the source's title compete for one ID and shadow the built-in.
    clone_title = f"{linux_hosts_dashboard.page_title} {unique_faker.first_name()}"
    linux_hosts_dashboard.clone_dashboard(clone_title, clone_title.lower().replace(" ", "_"))

    try:
        yield CustomDashboard(linux_hosts_dashboard.page, clone_title, navigate_to_page=False)
    finally:
        if is_cleanup_enabled():
            dashboard_page.go("edit_dashboards.py", wait_until="load")
            edit_dashboards = EditDashboards(dashboard_page.page, navigate_to_page=False)
            edit_dashboards.delete_dashboard(clone_title)


@pytest.fixture(name="new_browser_context_and_page")
def fixture_new_browser_context_and_page(
    context: BrowserContext, get_new_page: PageGetter
) -> tuple[BrowserContext, Page]:
    """Create a new browser context from the existing browser session and return a new page.

    In the case a fresh browser context is required, use this fixture.

    NOTE: fresh context requires a login to the Checkmk site. Refer to `LoginPage` for details.
    """
    return context, get_new_page(context)


@pytest.fixture(name="created_host")
def fixture_created_host(
    dashboard_page: MainDashboard, request: pytest.FixtureRequest, site: Site
) -> Iterator[HostDetails]:
    """Create a host and delete it after the test.

    This fixture uses indirect pytest parametrization to define host details.
    """
    host_details = request.param
    add_host_page = AddHost(dashboard_page.page)
    add_host_page.create_host(host_details, site)
    yield host_details
    setup_host_page = SetupHost(dashboard_page.page)
    setup_host_page.select_hosts([host_details.name])
    setup_host_page.delete_selected_hosts()
    setup_host_page.activate_changes(site)
