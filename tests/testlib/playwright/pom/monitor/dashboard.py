#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import logging
import re
from re import Pattern
from typing import override

from playwright.sync_api import expect, Locator

from tests.testlib.playwright.helpers import DropdownListNameToID
from tests.testlib.playwright.pom.graphing.global_time_picker import (
    GLOBAL_TIME_PICKER_SELECTOR,
)
from tests.testlib.playwright.pom.page import CmkPage
from tests.testlib.playwright.pom.sidebar.create_dashboard_sidebar import (
    CloneDashboardSidebar,
)
from tests.testlib.playwright.pom.sidebar.runtime_filters_sidebar import (
    RuntimeFiltersSidebar,
)

logger = logging.getLogger(__name__)


class BaseDashboard(CmkPage):
    """Base class for all dashboard pages.

    This class is not intended to be used directly, but rather as a base class for specific
    dashboard pages. It provides common functionality and properties that are shared across
    different dashboard pages.
    """

    page_title: str

    @override
    def navigate(self) -> None:
        raise NotImplementedError("Subclasses must implement the navigate method.")

    @override
    def validate_page(self) -> None:
        raise NotImplementedError("Subclasses must implement the validate_page method.")

    @override
    def _dropdown_list_name_to_id(self) -> DropdownListNameToID:
        return DropdownListNameToID()

    def check_selected_dashboard_name(self, timeout: float | None = None) -> None:
        """Check that the dashboard selector has the expected placeholder text."""
        expect(
            self.dashboard_selector,
            message="The dashboard selector does not contain the expected dashboard name.",
        ).to_have_attribute("placeholder", self.page_title, timeout=timeout)

    @property
    def dashboard_container(self) -> Locator:
        """Locator property for the dashboard container"""
        return self.main_area.locator("cmk-dashboard")

    @property
    def _menu_header(self) -> Locator:
        """Locator property for top menu of the dashboard"""
        return self.main_area.locator().get_by_role("toolbar", name="Dashboard menu")

    @property
    def dashboard_selector(self) -> Locator:
        """Locator property for the dropdown to select the dashboard

        This is the place where dashboard title is checked.
        """
        return self._menu_header.get_by_role("textbox")

    @property
    def header_time_picker(self) -> Locator:
        """The global time picker in the top menu of the dashboard."""
        return self._menu_header.locator(GLOBAL_TIME_PICKER_SELECTOR)

    @property
    def refresh_control(self) -> Locator:
        """The live/paused refresh control in the page header, above the dashboard menu."""
        return self.main_area.locator(".graphing-global-refresh-control")

    @property
    def drill_up_button(self) -> Locator:
        """The button back to the page a drill-down came from, shown only on a dashboard a
        drill-down opened. Its name is 'Back to <title of that page>'."""
        return self._menu_header.get_by_role("button", name=re.compile(r"^Back to "))

    def get_menu_button(self, button_name: str) -> Locator:
        """Get button of the top menu by its name.

        Args:
            button_name: name of the button to get.

        Returns:
            The locator of the button with the given name.
        """
        return self._menu_header.get_by_role("button", name=button_name)

    def open_runtime_filters(self) -> RuntimeFiltersSidebar:
        """Open the Runtime Filters Sidebar.

        Returns:
            An instance of the class that represents the Runtime Filters Sidebar.
        """
        self.get_menu_button("Filter").click()
        return RuntimeFiltersSidebar(self.page)

    def check_menu_button_is_present(self, button_name: str) -> None:
        """Check that a specific button of the top menu is present.

        Args:
            button_name: name of the button to check.
        """
        expect(
            self.get_menu_button(button_name),
            message=f"'{button_name}' button of the dashboard top menu is not present",
        ).to_be_visible()

    def clone_dashboard(self, title: str, unique_id: str) -> None:
        """Clone a dashboard into a customized copy named `title` with ID `unique_id`.

        The ID is set explicitly because a generated one gets a numeric suffix once the
        ID is taken, leaving the caller unable to tell which dashboard it got.

        Args:
            title: the title of the clone.
            unique_id: the ID of the clone. Must be snake case.
        """
        self.get_menu_button("Clone").click()
        self._clone_in_sidebar(title, unique_id)

    def clone_as_responsive_dashboard(self, title: str, unique_id: str) -> None:
        """Clone the open anchored dashboard into a responsive copy through the Settings menu.

        Args:
            title: the title of the clone.
            unique_id: the ID of the clone. Must be snake case.
        """
        self._menu_header.get_by_role("button", name="Settings", exact=True).click()
        self._menu_header.get_by_text("Clone as responsive dashboard", exact=True).click()
        self._clone_in_sidebar(title, unique_id)

    def _clone_in_sidebar(self, title: str, unique_id: str) -> None:
        clone_dashboard_sidebar = CloneDashboardSidebar(self.page)
        clone_dashboard_sidebar.name_input.fill(title)
        clone_dashboard_sidebar.fill_unique_id(unique_id)

        self.click_and_wait_for_navigation(
            clone_dashboard_sidebar.clone_button,
            re.compile(rf"dashboard\.py\?name={re.escape(unique_id)}(?:&|$)"),
        )

    @property
    def clone_success_alert(self) -> Locator:
        """Locator property for the message shown on a dashboard that was just cloned."""
        return self.main_area.locator().get_by_role("status", name=re.compile(r"^Dashboard cloned"))

    @property
    def widgets(self) -> Locator:
        """Locator property for every widget on the dashboard."""
        return self.main_area.locator().locator('[aria-roledescription="Widget"]')

    def get_widget(self, widget_title: str | Pattern[str]) -> Locator:
        """Get the Locator of the widget with the given title.

        Args:
            widget_title: the title of the widget, or a pattern for a title that names data.

        Returns:
            The locator of the widget with the given title.
        """
        return self.main_area.locator().get_by_role("group", name=widget_title, exact=True)

    def get_widget_table(self, widget_title: str | Pattern[str], iframed: bool = False) -> Locator:
        """Get the table inside a widget.

        Args:
            widget_title: the title of the widget.
            iframed: whether the table is inside an iframe within the widget.

        Returns:
            The locator of the table inside the widget.
        """
        widget = self.get_widget(widget_title)
        base_locator = widget.frame_locator("iframe") if iframed else widget
        return base_locator.locator("table")

    def get_widget_table_rows(
        self, widget_title: str | Pattern[str], iframed: bool = False
    ) -> Locator:
        """Get the rows of the table inside a widget excluding the table heading.

        Args:
            widget_title: the title of the widget.
            iframed: whether the table is inside an iframe within the widget.

        Returns:
            The locator of the rows of the table inside the widget.
        """
        return self.get_widget_table(widget_title, iframed).first.locator(
            "> tbody > tr:not(:has(th))"
        )

    def get_widget_table_column_cells(
        self, widget_title: str | Pattern[str], *, column_index: int, iframed: bool = False
    ) -> Locator:
        """Get the cells that belong to one specific column of the table inside a widget.

        Args:
            widget_title: the title of the widget.
            column_index: the index of the column to get the cells.
            iframed: whether the table is inside an iframe within the widget.

        Returns:
            The locator of the cells that belong to the given column of the table
            inside the widget.
        """
        return self.get_widget_table_rows(widget_title, iframed).locator(
            f"> td:nth-child({column_index})"
        )

    def get_widget_link(self, widget_title: str, name: str, iframed: bool = False) -> Locator:
        """Get the link a widget draws on one of its elements, e.g. a host in a top list.

        Args:
            widget_title: the title of the widget.
            name: the text of the linked element.
            iframed: whether the link is inside an iframe within the widget.

        Returns:
            The locator of the link.
        """
        widget = self.get_widget(widget_title)
        base_locator = widget.frame_locator("iframe") if iframed else widget
        return base_locator.get_by_role("link", name=name, exact=True)

    def check_widget_is_present(self, widget_title: str | Pattern[str]) -> None:
        """Check that a specific widget is present on the page.

        Args:
            widget_title: the title of the widget to check.
        """
        expect(
            self.get_widget(widget_title), f"Widget '{widget_title}' is not presented on the page"
        ).to_be_visible()

    def check_widget_icon_is_present(self, widget_title: str) -> None:
        """Check that the icon of a specific widget is present on the page.

        Args:
            widget_title: the title of the widget to check.
        """
        expect(
            self.get_widget(widget_title).locator("svg"),
            message=f"Icon is not present in widget '{widget_title}'",
        ).to_be_visible()

    def edit_widget_properties_button(self, widget_title: str | Pattern[str]) -> Locator:
        return self.get_widget(widget_title).get_by_role("button", name="Edit widget")

    def delete_widget_button(self, widget_title: str | Pattern[str]) -> Locator:
        return self.get_widget(widget_title).get_by_role("button", name="Delete widget")

    def get_chart_widget_hexagon(self, widget_title: str) -> Locator:
        return self.get_widget(widget_title).get_by_role("img", name=re.compile(r"^(Up|OK): \d+$"))

    def get_chart_widget_total_value(self, widget_title: str) -> int:
        total_link = self.get_widget(widget_title).get_by_role(
            "link", name=re.compile(r"^\d+ Total$")
        )
        expect(
            total_link, message=f"Total count of chart widget '{widget_title}' is not shown"
        ).to_be_visible()
        match = re.search(r"\d+", total_link.text_content() or "")
        assert match, f"Total count of chart widget '{widget_title}' is not a number"
        return int(match.group())


class MainDashboard(BaseDashboard):
    """Represent the page `Main dashboard`."""

    page_title: str = "Main dashboard"

    default_widget_list = (
        "Host statistics",
        "Service statistics",
        "Problem notifications",
        "Host overview",
        "Total host problems",
        "Total service problems",
        "Percentage of total service problems",
        "Top alerters (last 7 days)",
    )

    header_buttons = (
        "Filter",
        "Share",
        "Settings",
        "Clone",
    )

    @override
    def navigate(self) -> None:
        logger.info("Navigate to 'Main dashboard' page")
        self.main_menu.monitor_menu("Main dashboard").click()
        self.page.wait_for_url(
            url=re.compile(re.escape("dashboard.py?name=main")), wait_until="load"
        )
        self.validate_page()

    @override
    def validate_page(self) -> None:
        logger.info("Validate that current page is 'Main dashboard' page")
        self.check_selected_dashboard_name()
        expect(self.get_widget("Host statistics")).to_be_visible()
        expect(self.get_menu_button("Filter")).to_be_visible()


class DashboardMobile(BaseDashboard):
    page_title: str = r"Checkmk mobile"

    links: list[str] = [
        r"Host Search",
        r"Service Search",
        r"Host problems (all)",
        r"Host problems (unhandled)",
        r"Service problems (all)",
        r"Service problems (unhandled)",
        # "Events" - TODO: confirm why there are two Events.
        r"Classical web GUI",
        "History",
        "Logout",
    ]

    @override
    def navigate(self) -> None:
        """TODO: add navigation"""

    @override
    def validate_page(self) -> None:
        expect(self.page.get_by_role(role="heading", name=self.page_title)).to_have_count(1)
        expect(self.classical_web_gui).to_be_visible()
        expect(self.logout).to_be_visible()

    @override
    def get_link(self, name: str | Pattern[str], exact: bool = True) -> Locator:
        return self.page.get_by_role(role="link", name=name, exact=exact)

    @property
    def classical_web_gui(self) -> Locator:
        return self.get_link(r"Classical web GUI")

    @property
    def logout(self) -> Locator:
        return self.get_link("Logout")


class ProblemDashboard(BaseDashboard):
    """Represent the page `Problem dashboard`.

    `Problem dashboard` is a default dashboard page for cmk monitoring user.
    """

    page_title: str = "Problem dashboard"

    @override
    def navigate(self) -> None:
        logger.info("Navigate to '%s' page", self.page_title)
        self.main_menu.monitor_menu(self.page_title).click()
        url = re.escape("dashboard.py?name=problems")
        self.page.wait_for_url(url=re.compile(url), wait_until="load")
        self.validate_page()

    @override
    def validate_page(self) -> None:
        logger.info("Validate that current page is '%s' page", self.page_title)
        self.check_selected_dashboard_name()
        expect(self.get_widget("Host statistics")).to_be_visible()
        # Translatable source string; keep in sync with the "recent-events" widget in
        # cmk/gui/dashboard/community_dashboards.py.
        expect(self.get_widget("Events of past 4 hours")).to_be_visible()


# TODO: create Default dashboard POM for admin and non-admin users, see CMK-19521.
