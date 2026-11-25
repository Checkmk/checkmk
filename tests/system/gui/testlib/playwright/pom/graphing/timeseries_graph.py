#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Page objects for the graph engine's rendered graphs and their canvas gestures."""

import logging
from collections.abc import Iterator
from datetime import datetime
from enum import StrEnum

from playwright.sync_api import expect, FloatRect, Locator, Page, Response

from tests.system.gui.testlib.playwright.pom.graphing.global_time_picker import GlobalTimePicker
from tests.system.gui.testlib.playwright.pom.graphing.graph_accessor import (
    ACTION_MENU_BUTTON_NAME,
    ACTION_MENU_DROPDOWN_SELECTOR,
    ENGINE_GRAPH_PANEL_SELECTOR,
    GraphAccessor,
    SURFACE_NOTICE_ERROR_SELECTOR,
)
from tests.system.gui.testlib.playwright.pom.graphing.graph_surfaces import GraphContainment
from tests.system.gui.testlib.playwright.pom.monitor.service import ServicePage
from tests.system.gui.testlib.playwright.pom.page import MainArea

logger = logging.getLogger(__name__)

# The gestures listen on window mousemove, so a single jump from press to release never
# updates the preview. They address viewport coordinates too, so a target below the fold is
# scrolled in before its box is read.
_DRAG_STEPS = 12

_ADD_PIN_LABEL = "Add pin"
_REMOVE_PIN_LABEL = "Remove pin"

_SKELETON_SELECTOR = ".graphing-graph-skeleton"


class GraphStat(StrEnum):
    """The statistics both the legend and the graph appearance table show per series."""

    MIN = "min"
    AVG = "avg"
    MAX = "max"
    LAST = "last"


def _is_pin_stored(response: Response) -> bool:
    """Whether `response` answers the page's request to store or clear the pin."""
    return response.request.method == "POST" and "/graph/actions/set_pin/invoke" in response.url


def _point_in(box: FloatRect, x_fraction: float, y_fraction: float) -> tuple[float, float]:
    return box["x"] + box["width"] * x_fraction, box["y"] + box["height"] * y_fraction


def _drag(page: Page, start: tuple[float, float], end: tuple[float, float]) -> None:
    page.mouse.move(*start)
    page.mouse.down()
    for step in range(1, _DRAG_STEPS + 1):
        page.mouse.move(
            start[0] + (end[0] - start[0]) * step / _DRAG_STEPS,
            start[1] + (end[1] - start[1]) * step / _DRAG_STEPS,
        )
    page.mouse.up()


def _axis_label_texts(labels: Locator) -> list[str]:
    """Read axis tick labels.

    ``all_inner_texts`` is unusable here: ``innerText`` is an HTMLElement property and the
    labels are SVG ``<text>``, so it yields None per element. Stripped to match the
    whitespace normalisation `expect(...).to_have_text` applies to the same locator.
    """
    return [text.strip() for text in labels.all_text_contents()]


def _instant_stated_by(tooltip_time: str) -> datetime:
    _weekday, _, date_and_time = tooltip_time.partition(", ")
    try:
        return datetime.fromisoformat(date_and_time)
    except ValueError as error:
        raise AssertionError(
            f"The hover tooltip states no single instant: {tooltip_time!r}"
        ) from error


class TimeSeriesGraph:
    """One graph drawn by the engine: its canvas, axes and overlays.

    Args:
        root: the rendered graph component scoping every locator below.
        page: the page hosting it, needed to drive mouse gestures.
        document: the page's main area, for overlays that teleport out of `root`.
    """

    def __init__(self, root: Locator, page: Page, document: MainArea) -> None:
        self.root = root
        self.page = page
        self._document = document

    @property
    def canvas(self) -> Locator:
        """The plot the curves are drawn to.

        Pinned to the canvas rather than the role alone: the reset button's icon is an
        unnamed ``<img>``, so a bare role query matches it too once a zoom has been applied.
        Keeping ``role="img"`` in the selector still fails here if the plot loses it.
        """
        return self.root.locator("canvas[role='img']")

    @property
    def axis_grab_strip(self) -> Locator:
        """The transparent strip over the x-axis labels that arms a pan."""
        return self.root.locator(".graphing-time-series-graph__pan-zone")

    @property
    def horizontal_lines(self) -> Locator:
        """The dashed lines drawn across the plot at a fixed value, e.g. levels.

        Unlike the curves, they are SVG elements, one per line.
        """
        return self.root.locator(".graphing-time-series-graph__horizontal-lines line")

    @property
    def reset_zoom_button(self) -> Locator:
        return self.root.get_by_role("button", name="Reset zoom")

    @property
    def add_pin_handle(self) -> Locator:
        """The handle the hover offers above the plot for pinning the hovered point."""
        return self.root.get_by_role("button", name=_ADD_PIN_LABEL)

    @property
    def pin_handle(self) -> Locator:
        """The handle sitting on the pinned point; it is also the control that removes it."""
        return self.root.get_by_role("button", name=_REMOVE_PIN_LABEL)

    @property
    def tooltip(self) -> Locator:
        """The hover tooltip.

        Teleported to ``<body>`` rather than rendered inside the graph, so it is addressed
        from the document. It is also deliberately ``aria-hidden`` (pointer-only ephemera),
        so no role query reaches it.
        """
        return self._document.locator(".graphing-graph-tooltip")

    def tooltip_rows(self) -> list[tuple[str, str]]:
        """The hovered point's entries as (label, value) pairs."""
        rows = self._document.locator(".graphing-graph-tooltip__row")
        return [
            (
                row.locator(".graphing-graph-tooltip__label").inner_text().strip(),
                row.locator(".graphing-graph-tooltip__value").inner_text().strip(),
            )
            for row in rows.all()
        ]

    @property
    def time_axis_labels(self) -> Locator:
        """The x-axis tick labels; they change whenever the visible window moves.

        A locator rather than a list so assertions retry: the axes settle through a D3
        transition shortly after a gesture ends, not at once.
        """
        return self.root.locator(".graphing-time-series-graph__x-labels text")

    @property
    def value_axis_labels(self) -> Locator:
        """The y-axis tick labels."""
        return self.root.locator(".graphing-time-series-graph__y-axis text")

    def value_axis_ticks(self) -> list[list[str]]:
        """Each value tick as [label, offset]: what it reads and where d3 put it.

        Either half alone can stay equal across a narrowing - round labels stay round, and
        the offsets are a grid of n intervals that stays at n. One call, because d3 drops
        the exiting ticks and a per-element read waits out the timeout on a vanished one.
        """
        ticks = self.root.locator(".graphing-time-series-graph__y-axis .tick")
        state: list[list[str]] = ticks.evaluate_all(
            "ticks => ticks.map((tick) => "
            "[tick.textContent ?? '', tick.getAttribute('transform') ?? ''])"
        )
        return state

    def time_axis_label_texts(self) -> list[str]:
        return _axis_label_texts(self.time_axis_labels)

    def _canvas_box(self) -> FloatRect:
        self.canvas.scroll_into_view_if_needed()
        box = self.canvas.bounding_box()
        assert box is not None, "The graph canvas has no layout box; is the graph rendered?"
        return box

    def drag_across_canvas(self, from_fraction: float, to_fraction: float) -> None:
        """Drag horizontally across the plot; in time-zoom mode this narrows the window."""
        box = self._canvas_box()
        logger.info("Dragging the canvas from %s to %s of its width", from_fraction, to_fraction)
        _drag(self.page, _point_in(box, from_fraction, 0.5), _point_in(box, to_fraction, 0.5))

    def drag_down_canvas(self, from_fraction: float, to_fraction: float) -> None:
        """Drag vertically down the plot; in peak-zoom mode this narrows the value domain."""
        box = self._canvas_box()
        logger.info("Dragging the canvas from %s to %s of its height", from_fraction, to_fraction)
        _drag(self.page, _point_in(box, 0.5, from_fraction), _point_in(box, 0.5, to_fraction))

    def drag_axis_strip(self, from_fraction: float, to_fraction: float) -> None:
        """Grab the x-axis strip and pull it sideways, panning the window."""
        self.axis_grab_strip.scroll_into_view_if_needed()
        box = self.axis_grab_strip.bounding_box()
        assert box is not None, "The x-axis grab strip has no layout box; is panning enabled?"
        logger.info("Panning the axis strip from %s to %s", from_fraction, to_fraction)
        _drag(self.page, _point_in(box, from_fraction, 0.5), _point_in(box, to_fraction, 0.5))

    def hover_canvas(self, x_fraction: float = 0.5, y_fraction: float = 0.5) -> None:
        box = self._canvas_box()
        self.page.mouse.move(*_point_in(box, x_fraction, y_fraction))

    def add_pin(self, x_fraction: float = 0.5) -> datetime:
        """Hover the plot and pin the point the hover resolved, waiting for the site to store it.

        Returns the time the hover states for the pinned point.

        The page posts the pin without waiting for the answer, so a navigation right after
        the click can cut the request off before the site has the pin.
        """
        logger.info("Pinning the point at %s of the plot width", x_fraction)
        self.hover_canvas(x_fraction)
        pinned_time = self._hovered_time()
        with self.page.expect_response(_is_pin_stored):
            self.add_pin_handle.click()
        return pinned_time

    def time_at_pin(self) -> datetime:
        """Hover the plot below the pin and return the time the hover states there.

        Over a gap the hover states the time under the pointer, so this matches the pinned time
        only to the nearest pixel.

        The pointer leaves the plot first, so the tooltip read is the one this hover opens,
        not one still open on another graph.
        """
        self.root.hover(position={"x": 0, "y": 0})
        self.tooltip.wait_for(state="detached")
        canvas = self._canvas_box()
        handle = self.pin_handle.bounding_box()
        if handle is None:
            raise AssertionError("The pin handle has no layout box; is a point pinned?")
        self.page.mouse.move(handle["x"] + handle["width"] / 2, canvas["y"] + canvas["height"] / 2)
        return self._hovered_time()

    def _hovered_time(self) -> datetime:
        time = self.tooltip.locator(".graphing-graph-tooltip__time")
        time.wait_for()
        return _instant_stated_by(time.inner_text().strip())

    def remove_pin(self) -> None:
        """Click the handle on the pinned point, waiting for the site to drop the pin.

        Pinning the hovered point leaves the hover's own handle stacked on the pin's, so the
        pointer has to leave the plot and the hover lapse before the pin's handle is the one
        a click reaches.
        """
        self.root.hover(position={"x": 0, "y": 0})
        self.add_pin_handle.wait_for(state="detached")
        with self.page.expect_response(_is_pin_stored):
            self.pin_handle.click()


class GraphPanel:
    """A graph plus the controls the panel wraps it in: header, context view, legend.

    Args:
        root: the panel scoping the graph and its controls.
        page: the page hosting it, needed to drive mouse gestures.
        document: the page's main area, forwarded to the graph.
    """

    def __init__(self, root: Locator, page: Page, document: MainArea) -> None:
        self.root = root
        self.page = page
        self._document = document
        self.graph = TimeSeriesGraph(root.locator(".graphing-time-series-graph"), page, document)

    @property
    def header(self) -> Locator:
        return self.root.locator(".graphing-graph-header")

    @property
    def title(self) -> Locator:
        """Settles only once the graph has its data: the title comes from the fetch."""
        return self.header.locator(".graphing-graph-title")

    @property
    def _values_and_time_group(self) -> Locator:
        """The header's first group containing the consolidation function selector (the "Data
        aggregation" dropdown) and the time information (date/time and resolution).
        """
        return self.header.get_by_role(
            role="group", name="Data aggregation and time information", exact=True
        )

    @property
    def consolidation_control(self) -> Locator:
        """The header's consolidation function selector (the "Data aggregation" dropdown).

        Present only when the panel was told to show it; its shown text is the currently
        selected function.
        """
        return self._values_and_time_group.get_by_role(
            "combobox", name="Data aggregation", exact=True
        )

    def select_consolidation(self, option_label: str) -> None:
        """Open the consolidation dropdown and pick the option shown as `option_label`."""
        logger.info("Selecting the consolidation function '%s'", option_label)
        self.consolidation_control.click()
        options = self._document.locator(".cmk-suggestions")
        expect(
            options, f"The consolidation dropdown did not open to offer {option_label!r}"
        ).to_be_visible()
        option = options.get_by_role("option", name=option_label, exact=True)
        expect(
            option, f"The consolidation dropdown offered no {option_label!r} option"
        ).to_be_visible()
        option.click()

    @property
    def resolution_note(self) -> Locator:
        return self.root.locator(".graphing-graph-header__resolution")

    @property
    def timestamp(self) -> Locator:
        """The drawn window, e.g. ``Resolution 5 min 2026-08-06 — 2026-08-07``.

        Collapses to a single date whenever the window stays within one day. Not the
        ``.graphing-graph-timestamp`` of `GraphTimestamp.vue`: that one belongs to the
        figure the dashboard widgets render, not to the panel's header.
        """
        return self.root.locator(".graphing-graph-header__timestamp")

    @property
    def peak_zoom_switch(self) -> Locator:
        """The X-zoom / Y-zoom switch that selects which axis a drag zooms."""
        return self.header.get_by_role("switch")

    @property
    def legend(self) -> Locator:
        return self.root.locator(".graphing-graph-legend")

    @property
    def legend_rows(self) -> Locator:
        """One row per series the graph draws; a row's text holds the series title.

        The horizontal lines are listed in the table footer, so they are left out.
        """
        return self.legend.locator("tbody .graphing-graph-legend__row")

    @property
    def legend_stat_headers(self) -> Locator:
        """The headers of the stat columns, in the order the legend renders them."""
        return self.legend.locator("thead .graphing-graph-legend__header--stat")

    def legend_values(self) -> dict[str, list[str]]:
        """The stats of every series row as shown, in `GraphStat` order, by series title.

        Read in one call, so a refetch settling in between cannot mix two fetches' rows.
        """
        rows: list[tuple[str, list[str]]] = self.legend_rows.evaluate_all(
            "rows => rows.map(row => ["
            "  row.querySelector('.graphing-graph-legend__title').textContent.trim(),"
            "  [...row.querySelectorAll('.graphing-graph-legend__stat')]"
            "    .map(cell => cell.textContent.trim()),"
            "])"
        )
        return dict(rows)

    def legend_stat(self, title: str, stat: GraphStat) -> Locator:
        """The `stat` cell of the legend row whose title contains `title`.

        The legend does not name its columns, so a stat is found by its position - keep
        `GraphStat` in the order the legend renders.
        """
        row = self.legend_rows.filter(has_text=title)
        return row.locator(".graphing-graph-legend__stat").nth(list(GraphStat).index(stat))

    @property
    def legend_line_rows(self) -> Locator:
        """One row per horizontal line or shaded region, listed in the table footer."""
        return self.legend.locator("tfoot .graphing-graph-legend__line-row")

    def legend_line_value(self, title: str) -> Locator:
        """The value cell of the horizontal line titled exactly `title`, e.g. "Warning"."""
        row = self.legend_line_rows.filter(has=self.page.get_by_text(title, exact=True))
        return row.locator(".graphing-graph-legend__stat")

    def notice(self, message: str) -> Locator:
        """The message shown instead of data, e.g. "No metric selected"."""
        return self.root.get_by_role("status").filter(has_text=message)

    @property
    def action_menu_button(self) -> Locator:
        """The panel's action-menu (burger menu) trigger button, if any."""
        return self.header.get_by_role("button", name=ACTION_MENU_BUTTON_NAME, exact=True)

    def open_action_menu(self) -> Locator:
        """Open the action menu and return the locator of its dropdown."""
        self.action_menu_button.click()
        return self.root.locator(ACTION_MENU_DROPDOWN_SELECTOR)

    @property
    def context_view(self) -> Locator:
        """The brush strip below the plot (the context view)."""
        return self.root.locator(".graphing-graph-brush")

    @property
    def context_view_window(self) -> Locator:
        return self.context_view.locator(".graphing-graph-brush__window")

    @property
    def context_view_bar(self) -> Locator:
        """The drag bar under the context view's selection window."""
        return self.context_view.locator(".graphing-graph-brush__bar")

    def drag_context_view(self, offset_fraction: float) -> None:
        """Drag the context view's bar sideways by a fraction of the strip's width."""
        self.context_view_bar.scroll_into_view_if_needed()
        bar_box = self.context_view_bar.bounding_box()
        strip_box = self.context_view.bounding_box()
        assert bar_box is not None and strip_box is not None, (
            "The context view has no layout box; is it rendered?"
        )
        start = (bar_box["x"] + bar_box["width"] / 2, bar_box["y"] + bar_box["height"] / 2)
        end = (start[0] + strip_box["width"] * offset_fraction, start[1])
        logger.info("Dragging the context view by %s of the strip width", offset_fraction)
        _drag(self.page, start, end)

    def select_peak_zoom(self) -> None:
        if self.peak_zoom_switch.get_attribute("aria-checked") != "true":
            self.peak_zoom_switch.click()


class ServiceGraphs:
    """The engine's graph panels on the service detail page, plus the global time picker.

    Args:
        service_page: the service detail page-object hosting the graphs. It stays
            reachable as `owner` so tests can use its chrome (the user menu, for
            instance) without building a second page-object for the same tab.
    """

    def __init__(self, service_page: ServicePage) -> None:
        self.owner = service_page
        self.page = service_page.page
        self._main_area = service_page.main_area
        self._accessor = GraphAccessor(service_page)

    @property
    def panels(self) -> Locator:
        """Every graph the engine rendered, matched through the shared accessor."""
        return self._accessor.graph_root(GraphContainment.PAGE_DIRECT)

    @property
    def group(self) -> Locator:
        return self._accessor.engine_graph_group(GraphContainment.PAGE_DIRECT)

    def wait_until_settled(self) -> None:
        """Wait for the panels to be back on the range they were asked for.

        A refetching panel is drawn against the range its data covers, a step wider, so
        geometry read across the switch is not comparable.
        """
        expect(self.group, "The graphs never stopped fetching").to_have_attribute(
            "aria-busy", "false"
        )

    def panel(self, index: int = 0) -> GraphPanel:
        """The panel in the slot of graph `index`; the slot holds it once the graph has loaded."""
        return GraphPanel(
            self.panel_slots.nth(index).locator(ENGINE_GRAPH_PANEL_SELECTOR),
            self.page,
            self._main_area,
        )

    def scroll_to(self, index: int) -> GraphPanel:
        """Scroll the slot of graph `index` into view and return its panel.

        A graph loads and draws only near the view. Further down the page, a slot holds a
        skeleton, or a panel that still shows its last window, until a scroll brings it near.
        """
        self.panel_slots.nth(index).scroll_into_view_if_needed()
        return self.panel(index)

    def scroll_through_panels(self) -> Iterator[GraphPanel]:
        """Scroll to every graph in turn and yield its panel."""
        for index in range(self.panel_count()):
            yield self.scroll_to(index)

    def time_windows(self) -> list[list[str]]:
        """Scroll to every graph in turn and read the time axis labels that it draws."""
        windows = []
        for index, panel in enumerate(self.scroll_through_panels()):
            expect(
                panel.graph.time_axis_labels, f"Graph {index} drew no time axis labels"
            ).not_to_have_count(0)
            windows.append(panel.graph.time_axis_label_texts())
        return windows

    @property
    def skeletons(self) -> Locator:
        """The placeholders standing in for the panels until their graphs load.

        A graph loads only near the view, so further down the page a skeleton stays until a
        scroll brings it near. Decorative and ``aria-hidden``, so no role query reaches them.
        """
        return self._main_area.locator(_SKELETON_SELECTOR)

    def skeleton(self, index: int) -> Locator:
        """The placeholder in the slot of graph `index`."""
        return self.panel_slots.nth(index).locator(_SKELETON_SELECTOR)

    @property
    def panel_slots(self) -> Locator:
        """The group's per-graph slots: the wrapper around a rendered panel, and the skeleton
        replacing it. One locator, so the same box is measured on both sides of the swap.
        """
        return self._main_area.locator(".graphing-graph-group__panel")

    @property
    def broken_graphs(self) -> Locator:
        """The notices the engine shows in place of the graphs it could not load.

        Scoped to the group, not to a panel: a first load that produced no panel at all
        puts its notice outside every panel.
        """
        return self._main_area.locator(SURFACE_NOTICE_ERROR_SELECTOR)

    def panel_count(self) -> int:
        # ``.count()`` does not auto-wait, so this is only correct once
        # ``wait_until_rendered`` has run. The group mounts a slot for every graph at once,
        # skeletons included, so the count does not depend on how many graphs have loaded.
        return self.panel_slots.count()

    @property
    def pin_handles(self) -> Locator:
        """The pin's handle on every panel drawing one; one locator, so a count spans the page."""
        return self.panels.get_by_role("button", name=_REMOVE_PIN_LABEL)

    @property
    def time_picker(self) -> GlobalTimePicker:
        """The one picker driving every panel on this page."""
        return GlobalTimePicker(self._main_area)

    @property
    def global_time_picker(self) -> Locator:
        return self.time_picker.root

    @property
    def active_preset_chip(self) -> Locator:
        """The highlighted time-range preset; empty once the window is a custom one."""
        return self.time_picker.active_preset_chip

    @property
    def refresh_indicator(self) -> Locator:
        """The live/paused refresh pill beside the time picker."""
        return self.time_picker.refresh_indicator

    @property
    def resume_refresh_button(self) -> Locator:
        return self.time_picker.resume_refresh_button

    def reload(self) -> None:
        """Reload the page and wait for the graphs to come back."""
        logger.info("Reloading the page holding the graphs")
        self.page.reload()
        self.wait_until_rendered()

    def wait_until_rendered(self) -> None:
        """Wait for the first panel and for every graph near the view to load.

        The graphs load one by one, so the first panel can be on screen while its neighbours
        still load; a test reading the slots at that point would catch them mid-swap.
        """
        self.panel(0).graph.canvas.wait_for(state="visible")
        self.wait_until_settled()
