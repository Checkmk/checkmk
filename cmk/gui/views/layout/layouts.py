#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="comparison-overlap"
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="type-arg"

import abc
import re
import time
from collections.abc import Callable, Hashable, Iterator, Sequence
from typing import Any, override

from cmk.ccc.exceptions import MKGeneralException
from cmk.gui.config import active_config
from cmk.gui.data_source import row_id
from cmk.gui.htmllib.generator import ClickAction
from cmk.gui.htmllib.html import html
from cmk.gui.http import ContentDispositionType, Request, request, response
from cmk.gui.i18n import _
from cmk.gui.logged_in import user
from cmk.gui.painter import Cell, EmptyCell
from cmk.gui.painter.helpers import is_stale
from cmk.gui.painter_options import PainterOptions
from cmk.gui.table import init_rowselect, table_element
from cmk.gui.theme.current_theme import theme
from cmk.gui.type_defs import GroupSpec, Row, Rows, ViewSpec, VisualLinkSpec
from cmk.gui.utils.misc import saveint
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.visual_link import render_link_to_view
from cmk.web.utils.html import HTML

from .base import Layout
from .helpers import group_value
from .registry import LayoutRegistry


def register_layouts(registry: LayoutRegistry) -> None:
    registry.register(LayoutSingleDataset)
    registry.register(LayoutBalancedBoxes)
    registry.register(LayoutBalancedGraphBoxes)
    registry.register(LayoutTiled)
    registry.register(LayoutTable)
    registry.register(LayoutMatrix)


def render_checkbox(view: ViewSpec, row: Row, num_tds: int) -> None:
    # value contains the number of columns of this datarow. This is
    # needed for hiliting the correct number of TDs
    html.input(type_="checkbox", name=row_id(view["datasource"], row), value=str(num_tds + 1))
    html.label("", row_id(view["datasource"], row))


def render_checkbox_td(view: ViewSpec, row: Row, num_tds: int) -> None:
    html.open_td(class_="checkbox")
    render_checkbox(view, row, num_tds)
    html.close_td()


def render_group_checkbox_th() -> None:
    html.open_th()
    html.input(
        type_="button",
        class_="checkgroup",
        name="_toggle_group",
        **ClickAction(action="selection_toggle_group_rows").data_attributes(),
        value="X",
    )
    html.close_th()


class LayoutSingleDataset(Layout):
    """Layout designed for showing one single dataset with the column
    headers left and the values on the right. It is able to handle
    more than on dataset however."""

    @property
    @override
    def ident(self) -> str:
        return "dataset"

    @property
    @override
    def title(self) -> str:
        return _("Single dataset")

    @property
    @override
    def can_display_checkboxes(self) -> bool:
        return False

    @override
    def render(
        self,
        rows: Rows,
        view: ViewSpec,
        group_cells: Sequence[Cell],
        cells: Sequence[Cell],
        num_columns: int,
        show_checkboxes: bool,
        user_permissions: UserPermissions,
    ) -> None:
        link_renderer = make_link_renderer(request, user_permissions)

        html.open_table(class_="data single")
        rownum = 0
        odd = "odd"
        while rownum < len(rows):
            if rownum > 0:
                html.open_tr(class_="gap")
                html.td("", class_="gap", colspan=num_columns + 1)
                html.close_tr()
            thispart = rows[rownum : rownum + num_columns]
            for cell in cells:
                odd = "even" if odd == "odd" else "odd"
                html.open_tr(class_="data %s0" % odd)
                if view.get("column_headers") != "off":
                    html.td(cell.title(use_short=False), class_="left")

                for row in thispart:
                    cell.paint(row, link_renderer, user=user, writer=html)

                if len(thispart) < num_columns:
                    html.td(
                        "",
                        class_="gap",
                        style="border-style: none;",
                        colspan=(1 + num_columns - len(thispart)),
                    )
                html.close_tr()
            rownum += num_columns
        html.close_table()


class GroupedBoxesLayout(Layout):
    @abc.abstractmethod
    def _css_class(self) -> str | None:
        raise NotImplementedError

    @override
    def render(
        self,
        rows: Rows,
        view: ViewSpec,
        group_cells: Sequence[Cell],
        cells: Sequence[Cell],
        num_columns: int,
        show_checkboxes: bool,
        user_permissions: UserPermissions,
    ) -> None:
        # N columns. Each should contain approx the same number of entries
        groups: list[tuple[Hashable, list[tuple[str, Row]]]] = []
        last_group = None
        for row in rows:
            this_group = group_value(row, group_cells)
            if this_group != last_group:
                last_group = this_group
                current_group: list[tuple[str, Row]] = []
                groups.append((this_group, current_group))
            current_group.append((row_id(view["datasource"], row), row))  # type: ignore[possibly-undefined]

        columns: list[list[tuple[Hashable, list[tuple[str, Row]]]]] = []

        groups_per_column, first_non_full_column_index = divmod(len(groups), num_columns)
        start = 0

        for i in range(num_columns):
            size = groups_per_column + (1 if i < first_non_full_column_index else 0)
            columns.append(groups[start : start + size])
            start += size

        classes = ["boxlayout"]
        if box_class := self._css_class():
            classes.append(box_class)

        # render table
        if group_cells:
            # The group headers may take several lines (e.g. host labels), so the column headers
            # below each of them need to know its actual height to stick right below it.
            html.open_ts_container(
                container="table",
                function_name="sync_box_column_header_offsets",
                class_=classes,
            )
        else:
            html.open_table(class_=classes)
        html.open_tr()
        for column in columns:
            html.open_td(class_="boxcolumn")
            for _header, rows_with_ids in column:
                self._render_group(
                    rows_with_ids, view, group_cells, cells, show_checkboxes, user_permissions
                )
            html.close_td()
        html.close_tr()
        html.close_table()

    def _render_group(
        self,
        rows_with_ids: list[tuple[str, Row]],
        view: ViewSpec,
        group_cells: Sequence[Cell],
        cells: Sequence[Cell],
        show_checkboxes: bool,
        user_permissions: UserPermissions,
    ) -> None:
        # A sticky element is released at the end of its parent, so the box releases the group
        # header at the end of its group.
        html.open_div(class_="boxgroup")

        if group_cells:
            self._show_group_header_table(group_cells, rows_with_ids[0][1], user_permissions)

        html.open_table(class_="data table")
        odd = "odd"

        column_headers = view.get("column_headers")
        if column_headers != "off":
            self._show_header_line(cells, show_checkboxes)

        groups, rows_with_ids = calculate_view_grouping_of_services(
            rows_with_ids, row_group_cells=None
        )

        link_renderer = make_link_renderer(request, user_permissions)
        group_hidden, num_grouped_rows = None, 0
        for index, row in rows_with_ids:
            odd = "even" if odd == "odd" else "odd"

            # state = row.get("service_state", row.get("aggr_state"))
            state = saveint(row.get("service_state"))
            if state is None:
                state = saveint(row.get("host_state", 0))  # type: ignore[unreachable]
                if state > 0:
                    state += 1  # 1 is critical for hosts

            num_cells = len(cells)

            if index in groups:
                group_spec, num_grouped_rows = groups[index]
                group_hidden = grouped_row_title(
                    index, group_spec, num_grouped_rows, odd, num_cells
                )
                odd = "even" if odd == "odd" else "odd"

            css_classes = []

            if is_stale(row, active_config.staleness_threshold):
                css_classes.append("stale")

            hide = ""
            if num_grouped_rows > 0:
                num_grouped_rows -= 1
                if group_hidden:
                    hide = "display:none"

            if group_hidden is not None and num_grouped_rows == 0:
                # last row in group
                css_classes.append("group_end")
                group_hidden = None

            css_classes.append("%s%d" % (odd, state))

            html.open_tr(class_=["data"] + css_classes, style=hide)

            if show_checkboxes:
                render_checkbox_td(view, row, num_cells)

            for cell in cells:
                cell.paint(row, link_renderer, user=user, writer=html)

            html.close_tr()

        html.close_table()
        html.close_div()
        # Don't make rows selectable when no commands can be fired
        # Ignore "C" display option here. Otherwise the rows will not be selectable
        # after view reload.
        if not user.may("general.act"):
            return

        init_rowselect(_get_view_name(view))

    def _show_group_header_table(
        self, group_cells: Sequence[Cell], first_row: Row, user_permissions: UserPermissions
    ) -> None:
        html.open_table(class_="groupheader", cellspacing="0", cellpadding="0", border="0")
        html.open_thead()
        html.open_tr(class_="groupheader")
        painted = False

        link_renderer = make_link_renderer(request, user_permissions)

        for cell in group_cells:
            if painted:
                html.td(",&nbsp;")
            painted = cell.paint(first_row, link_renderer, user=user, writer=html)
        html.close_tr()
        html.close_thead()
        html.close_table()

    def _show_header_line(self, cells: Sequence[Cell], show_checkboxes: bool) -> None:
        html.open_tr()
        if show_checkboxes:
            render_group_checkbox_th()
        for cell in cells:
            cell.paint_as_header(html)
            html.write_text_permissive("\n")
        html.close_tr()


def grouped_row_title(
    index: str, group_spec: GroupSpec, num_rows: int, trclass: str, num_cells: int
) -> bool:
    is_open = user.get_tree_state("grouped_rows", index, False)
    html.open_tr(
        class_=["data", "grouped_row_header", "closed" if not is_open else "", "%s0" % trclass]
    )
    html.open_td(
        colspan=num_cells,
        **ClickAction(
            action="views_toggle_grouped_rows",
            arguments={"tree": "grouped_rows", "id": index, "num_rows": str(num_rows)},
        ).data_attributes(),
    )

    html.img(
        theme.detect_icon_path("tree_closed", "icon_"),
        align="absbottom",
        class_=["treeangle", "nform", "open" if is_open else "closed"],
    )
    html.write_text_permissive("%s (%d)" % (group_spec["title"], num_rows))

    html.close_td()
    html.close_tr()

    return not is_open


# Produces a dictionary where the row index of the first row is used as key
# and a tuple of the group_spec and the number of rows in this group is the value
#
# TODO: Be aware: We have a naming issue here. There are two things named "grouping"
#
# a) There is the view grouping (service grouping based on regex matching with folding of rows)
# b) Row grouping (Displaying header painters for each row)
#
# This is confusing and needs to be cleaned up!
def calculate_view_grouping_of_services(
    rows_with_ids: list[tuple[str, Row]], row_group_cells: Sequence[Cell] | None
) -> tuple[dict, list[tuple[str, Row]]]:
    if not active_config.service_view_grouping:
        return {}, rows_with_ids

    # First create dictionaries for each found group containing the
    # group spec and the row indizes of the grouped rows
    groups: dict[Hashable, tuple[GroupSpec, list[str]]] = {}
    current_group = None
    group_id: str | None = None
    last_row_group = None
    for index, (rid, row) in enumerate(rows_with_ids[:]):
        group_spec = try_to_match_group(row)
        if not group_spec:
            current_group = None
            continue

        # New row groups need to separate the view groups. There is no folding allowed
        # between row groups (e.g. services of different hosts when the host is a group cell)
        if row_group_cells:
            this_row_group = group_value(row, row_group_cells)
            if this_row_group != last_row_group:
                group_id = rid
                last_row_group = this_row_group

        if current_group is None or current_group != group_spec:
            group_id = rid

        groups.setdefault(group_id, (group_spec, []))

        # When the service is not OK and should not be grouped, move it's row
        # in front of the group.
        if row.get("service_state", -1) != 0 or is_stale(row, active_config.staleness_threshold):
            if current_group is None or current_group != group_spec:
                continue  # skip grouping first row

            if current_group == group_spec:
                r = rows_with_ids.pop(index)
                rows_with_ids.insert(index - len(groups[group_id][1]), r)
                continue

        current_group = group_spec
        groups[group_id][1].append(rid)

    # Now create the final structure as described above
    groupings = {}
    for _group_id, (group_spec, row_indizes) in groups.items():
        if len(row_indizes) >= group_spec.get("min_items", 2):
            groupings[row_indizes[0]] = group_spec, len(row_indizes)

    return groupings, rows_with_ids


def get_group_spec(group_spec: GroupSpec, service_name: str) -> GroupSpec:
    if re.findall(r"\\\d", group_spec["title"]):
        return GroupSpec(
            title=re.sub(
                pattern=group_spec["pattern"],
                repl=group_spec["title"],
                string=service_name,
            ),
            pattern=group_spec["pattern"],
            min_items=group_spec["min_items"],
        )
    return group_spec


def try_to_match_group(row: Row) -> GroupSpec | None:
    for group_spec in active_config.service_view_grouping:
        if row.get("service_description") and re.match(
            group_spec["pattern"], row["service_description"]
        ):
            return get_group_spec(group_spec, row["service_description"])

    return None


class LayoutBalancedBoxes(GroupedBoxesLayout):
    """The boxed layout is useful in views with a width > 1, boxes are
    stacked in columns and can have different sizes."""

    @property
    @override
    def ident(self) -> str:
        return "boxed"

    @property
    @override
    def title(self) -> str:
        return _("Balanced boxes")

    @property
    @override
    def can_display_checkboxes(self) -> bool:
        return True

    @override
    def _css_class(self) -> str | None:
        return None

    @property
    @override
    def hide_entries_per_row(self) -> bool:
        return True


class LayoutBalancedGraphBoxes(GroupedBoxesLayout):
    """Same as balanced boxes layout but adds a CSS class graph to the box"""

    @property
    @override
    def ident(self) -> str:
        return "boxed_graph"

    @property
    @override
    def title(self) -> str:
        return _("Balanced graph boxes")

    @property
    @override
    def can_display_checkboxes(self) -> bool:
        return True

    @override
    def _css_class(self) -> str | None:
        return "graph"


class LayoutTiled(Layout):
    """The tiled layout puts each dataset into one box with a fixed size"""

    @property
    @override
    def ident(self) -> str:
        return "tiled"

    @property
    @override
    def title(self) -> str:
        return _("Tiles")

    @property
    @override
    def can_display_checkboxes(self) -> bool:
        return True

    @override
    def render(
        self,
        rows: Rows,
        view: ViewSpec,
        group_cells: Sequence[Cell],
        cells: Sequence[Cell],
        num_columns: int,
        show_checkboxes: bool,
        user_permissions: UserPermissions,
    ) -> None:
        html.open_table(class_="data tiled")

        link_renderer = make_link_renderer(request, user_permissions)

        last_group = None
        group_open = False
        for row in rows:
            # Show group header
            if group_cells:
                this_group = group_value(row, group_cells)
                if this_group != last_group:
                    # paint group header
                    if group_open:
                        html.close_td()
                        html.close_tr()
                    html.open_tr()
                    html.open_td()
                    html.open_table(class_="groupheader")
                    html.open_tr(class_="groupheader")

                    painted = False
                    for cell in group_cells:
                        if painted:
                            html.td(",&nbsp;")
                        painted = cell.paint(row, link_renderer, user=user, writer=html)

                    html.close_tr()
                    html.close_table()

                    html.close_td()
                    html.close_tr()

                    html.open_tr()
                    html.open_td(class_="tiles")

                    group_open = True
                    last_group = this_group

            # background color of tile according to item state
            state = row.get("service_state", -1)
            if state == -1:
                hbc = row.get("host_has_been_checked", 1)
                if hbc:
                    state = row.get("host_state", 0)
                    sclass = "hhstate%d" % state
                else:
                    sclass = "hhstatep"
            else:
                hbc = row.get("service_has_been_checked", 1)
                sclass = "sstate%d" % state if hbc else "sstatep"

            if not group_open:
                html.open_tr()
                html.open_td(class_="tiles")
                group_open = True

            html.open_div(class_=["tile", sclass])
            html.open_table()

            # We need at least five cells
            render_cells = list(cells)
            if len(render_cells) < 5:
                render_cells += [EmptyCell()] * (5 - len(render_cells))

            rendered = [cell.render(row, link_renderer, user) for cell in render_cells]

            html.open_tr()
            html.open_td(class_=["tl", rendered[1][0]])
            if show_checkboxes:
                render_checkbox(view, row, len(render_cells) - 1)
            html.write_text_permissive(rendered[1][1])
            html.close_td()
            html.open_td(class_=["tr", rendered[2][0]])
            html.write_text_permissive(rendered[2][1])
            html.close_td()
            html.close_tr()

            html.open_tr()
            html.open_td(colspan=2, class_=["center", rendered[0][0]])
            html.write_text_permissive(rendered[0][1])
            html.close_td()
            html.close_tr()

            for css, cont in rendered[5:]:
                html.open_tr()
                html.open_td(colspan=2, class_=["cont", css])
                html.write_text_permissive(cont)
                html.close_td()
                html.close_tr()

            html.open_tr()
            html.open_td(class_=["bl", rendered[3][0]])
            html.write_text_permissive(rendered[3][1])
            html.close_td()
            html.open_td(class_=["br", rendered[4][0]])
            html.write_text_permissive(rendered[4][1])
            html.close_td()
            html.close_tr()

            html.close_table()
            html.close_div()

        if group_open:
            html.close_td()
            html.close_tr()

        html.close_table()
        if not user.may("general.act"):
            return

        init_rowselect(_get_view_name(view))


class LayoutTable(Layout):
    """Most common layout: render all datasets in one big table. Groups
    are shown in what seems to be separate tables but they share the
    width of the columns."""

    @property
    @override
    def ident(self) -> str:
        return "table"

    @property
    @override
    def title(self) -> str:
        return _("Table")

    @property
    @override
    def can_display_checkboxes(self) -> bool:
        return True

    @override
    def render(
        self,
        rows: Rows,
        view: ViewSpec,
        group_cells: Sequence[Cell],
        cells: Sequence[Cell],
        num_columns: int,
        show_checkboxes: bool,
        user_permissions: UserPermissions,
    ) -> None:
        if group_cells:
            # The group headers may take several lines (e.g. host labels), so the column headers
            # following each of them need to know its actual height to stick right below it.
            html.open_ts_container(
                container="table",
                function_name="sync_column_header_offsets",
                class_="data table",
            )
        else:
            html.open_table(class_="data table")
        last_group = None
        odd = "odd"
        column = 1
        group_open = False
        num_cells = len(cells)
        if show_checkboxes:
            num_cells += 1

        if not group_cells and view.get("column_headers") != "off":
            self._show_header_line(cells, num_columns, show_checkboxes)

        rows_with_ids = [(row_id(view["datasource"], row), row) for row in rows]
        groups, rows_with_ids = calculate_view_grouping_of_services(
            rows_with_ids, row_group_cells=group_cells
        )

        link_renderer = make_link_renderer(request, user_permissions)
        visible_row_number = 0
        group_hidden, num_grouped_rows = None, 0
        for index, row in rows_with_ids:
            # Show group header, if a new group begins. But only if grouping
            # is activated
            if group_cells:
                this_group = group_value(row, group_cells)
                if this_group != last_group:
                    if column != 1:  # not a the beginning of a new line
                        for _i in range(column - 1, num_columns):
                            html.td("", class_="gap")
                            html.td("", class_="fillup", colspan=num_cells)
                        html.close_tr()
                        column = 1

                    group_open = True
                    visible_row_number = 0

                    # paint group header, but only if it is non-empty
                    header_is_empty = True
                    for cell in group_cells:
                        _tdclass, content = cell.render(row, link_renderer, user)
                        if content:
                            header_is_empty = False
                            break

                    if not header_is_empty:
                        html.open_tr(class_="groupheader")
                        html.open_td(
                            class_="groupheader",
                            colspan=(num_cells * (num_columns + 2) + (num_columns - 1)),
                        )
                        html.open_table(
                            class_="groupheader", cellspacing="0", cellpadding="0", border="0"
                        )
                        html.open_tr()
                        painted = False
                        for cell in group_cells:
                            if painted:
                                html.td(",&nbsp;")
                            painted = cell.paint(row, link_renderer, user=user, writer=html)

                        html.close_tr()
                        html.close_table()
                        html.close_td()
                        html.close_tr()
                        odd = "odd"

                    # Table headers
                    if view.get("column_headers") != "off":
                        self._show_header_line(cells, num_columns, show_checkboxes)
                    last_group = this_group

            # Should we wrap over to a new line?
            if column >= num_columns + 1:
                html.close_tr()
                column = 1

            # At the beginning of the line? Beginn new line
            if column == 1:
                visible_row_number += 1

                # In one-column layout we use the state of the service
                # or host - if available - to color the complete line
                if num_columns == 1:
                    # render state, if available through whole tr
                    if not row.get("service_description"):
                        state = row.get("host_state", 0)
                        if state > 0:
                            state += 1  # 1 is critical for hosts
                    else:
                        state = row.get("service_state", 0)
                else:
                    state = 0

                if index in groups:
                    group_spec, num_grouped_rows = groups[index]
                    group_hidden = grouped_row_title(
                        index, group_spec, num_grouped_rows, odd, num_cells
                    )
                    odd = "even" if odd == "odd" else "odd"

                css_classes = []

                hide = ""
                if num_grouped_rows > 0:
                    num_grouped_rows -= 1
                    if group_hidden:
                        hide = "display:none"

                if group_hidden is not None and num_grouped_rows == 0:
                    # last row in group
                    css_classes.append("group_end")
                    group_hidden = None

                odd = "even" if odd == "odd" else "odd"

                if num_columns > 1:
                    css_classes.append("multicolumn")
                css_classes += ["%s%d" % (odd, state)]

                html.open_tr(class_=["data"] + css_classes, style=hide)

            # Not first columns: Create one empty column as separator
            else:
                html.open_td(class_="gap")
                html.close_td()

            if show_checkboxes:
                render_checkbox_td(view, row, num_cells)

            for cell in cells:
                cell.paint(row, link_renderer, user=user, writer=html)

            column += 1

        if column > 1:
            if group_open:
                for _i in range(column - 1, num_columns):
                    html.td("", class_="gap")
                    html.td("", class_="fillup", colspan=num_cells)
            html.close_tr()
        html.close_table()
        if not user.may("general.act"):
            return

        init_rowselect(_get_view_name(view))

    def _show_header_line(
        self, cells: Sequence[Cell], num_columns: int, show_checkboxes: bool
    ) -> None:
        html.open_tr()
        for n in range(1, num_columns + 1):
            if show_checkboxes:
                if n == 1:
                    render_group_checkbox_th()
                else:
                    html.th("")

            for cell in cells:
                cell.paint_as_header(html)

            if n < num_columns:
                html.td("", class_="gap")

        html.close_tr()


def _get_view_name(view: ViewSpec) -> str:
    return "view-%s" % view["name"]


class LayoutMatrix(Layout):
    """The Matrix is similar to what is called "Mine Map" in other GUIs.
    It create a matrix whose columns are single datasets and whole rows
    are entities with the same value in all those datasets. Typicall
    The columns are hosts and the rows are services."""

    @property
    @override
    def ident(self) -> str:
        return "matrix"

    @property
    @override
    def title(self) -> str:
        return _("Matrix")

    @property
    @override
    def can_display_checkboxes(self) -> bool:
        return False

    @property
    @override
    def has_individual_csv_export(self) -> bool:
        return True

    @override
    def csv_export(
        self,
        rows: Rows,
        view: ViewSpec,
        group_cells: Sequence[Cell],
        cells: Sequence[Cell],
        user_permissions: UserPermissions,
        *,
        table_row_limit: int,
    ) -> None:
        filename = "{}-{}.csv".format(
            view["name"],
            time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(time.time())),
        )
        response.set_content_type("text/csv")
        response.set_content_disposition(ContentDispositionType.ATTACHMENT, filename)

        groups, unique_row_ids, matrix_cells = list(
            create_matrices(rows, group_cells, cells, num_columns=None)
        )[0]
        value_counts, _row_majorities = self._matrix_find_majorities(rows, cells)

        painter_options = PainterOptions.get_instance()
        link_renderer = make_link_renderer(request, user_permissions)
        with table_element(output_format="csv", limit=table_row_limit) as table:
            for cell_nr, cell in enumerate(group_cells):
                table.row()
                table.cell("", cell.title(use_short=False))
                for _group, group_row in groups:
                    _tdclass, content = cell.render(group_row, link_renderer, user)
                    table.cell("", content)

            for rid in unique_row_ids:
                # Omit rows where all cells have the same values
                if painter_options.get("matrix_omit_uniform"):
                    at_least_one_different = False
                    for counts in value_counts[rid].values():
                        if len(counts) > 1:
                            at_least_one_different = True
                            break
                    if not at_least_one_different:
                        continue

                table.row()
                _tdclass, content = cells[0].render(
                    list(matrix_cells[rid].values())[0], link_renderer, user=user
                )
                table.cell("", content)

                for group_id, group_row in groups:
                    table.cell("")
                    cell_row = matrix_cells[rid].get(group_id)
                    if cell_row is not None:
                        for cell_nr, cell in enumerate(cells[1:]):
                            _tdclass, content = cell.render(cell_row, link_renderer, user)
                            if cell_nr:
                                html.write_text_permissive(",")
                            html.write_text_permissive(content)

    @override
    def render(
        self,
        rows: Rows,
        view: ViewSpec,
        group_cells: Sequence[Cell],
        cells: Sequence[Cell],
        num_columns: int,
        show_checkboxes: bool,
        user_permissions: UserPermissions,
    ) -> None:
        header_majorities = self._matrix_find_majorities_for_header(rows, group_cells)
        value_counts, row_majorities = self._matrix_find_majorities(rows, cells)

        painter_options = PainterOptions.get_instance()
        link_renderer = make_link_renderer(request, user_permissions)
        for groups, unique_row_ids, matrix_cells in create_matrices(
            rows, group_cells, cells, num_columns
        ):
            # Paint the matrix. Begin with the group headers
            html.open_table(class_="data matrix")
            odd = "odd"
            for cell_nr, cell in enumerate(group_cells):
                odd = "even" if odd == "odd" else "odd"
                html.open_tr(class_="data %s0" % odd)
                html.open_td(class_="matrixhead")
                html.write_text_permissive(cell.title(use_short=False))
                html.close_td()
                for _group, group_row in groups:
                    tdclass, content = cell.render(group_row, link_renderer, user=user)
                    if cell_nr > 0:
                        gv = group_value(group_row, [cell])
                        majority_value = header_majorities.get(cell_nr - 1, None)
                        if majority_value is not None and majority_value != gv:
                            tdclass += " minority"
                    html.open_td(class_=["left", tdclass])
                    html.write_text_permissive(content)
                    html.close_td()
                html.close_tr()

            # Now for each unique service^H^H^H^H^H^H ID column paint one row
            for rid in unique_row_ids:
                # Omit rows where all cells have the same values
                if painter_options.get("matrix_omit_uniform"):
                    at_least_one_different = False
                    for counts in value_counts[rid].values():
                        if len(counts) > 1:
                            at_least_one_different = True
                            break
                    if not at_least_one_different:
                        continue

                odd = "even" if odd == "odd" else "odd"
                html.open_tr(class_="data %s0" % odd)
                tdclass, content = cells[0].render(
                    list(matrix_cells[rid].values())[0], link_renderer, user=user
                )
                html.open_td(class_=["left", tdclass])
                html.write_text_permissive(content)
                html.close_td()

                # Now go through the groups and paint the rest of the
                # columns
                for group_id, group_row in groups:
                    cell_row = matrix_cells[rid].get(group_id)
                    if cell_row is None:
                        html.td("")
                    else:
                        if len(cells) > 2:
                            html.open_td(class_="cell")
                            html.open_table()

                        for cell_nr, cell in enumerate(cells[1:]):
                            tdclass, content = cell.render(cell_row, link_renderer, user)

                            gv = group_value(cell_row, [cell])
                            majority_value = row_majorities[rid].get(cell_nr, None)
                            if majority_value is not None and majority_value != gv:
                                tdclass += " minority"

                            if len(cells) > 2:
                                html.open_tr()
                            html.td(content, class_=tdclass)
                            if len(cells) > 2:
                                html.close_tr()

                        if len(cells) > 2:
                            html.close_table()
                            html.close_td()
                html.close_tr()

            html.close_table()

    def _matrix_find_majorities_for_header(
        self, rows: Rows, group_cells: Sequence[Cell]
    ) -> dict[int, Hashable | None]:
        _counts, majorities = self._matrix_find_majorities(rows, group_cells, for_header=True)
        return majorities.get(None, {})

    def _matrix_find_majorities(
        self, rows: Rows, cells: Sequence[Cell], for_header: bool = False
    ) -> tuple[
        dict[Hashable | None, dict[int, dict[Hashable, int]]],
        dict[Hashable | None, dict[int, Hashable | None]],
    ]:
        # dict row_id -> cell_nr -> value -> count
        counts: dict[Hashable | None, dict[int, dict[Hashable, int]]] = {}

        for row in rows:
            if for_header:
                rid: Hashable | None = None
            else:
                rid = group_value(row, [cells[0]])

            for cell_nr, cell in enumerate(cells[1:]):
                value = group_value(row, [cell])
                row_entry = counts.setdefault(rid, {})
                cell_entry = row_entry.setdefault(cell_nr, {})
                cell_entry.setdefault(value, 0)
                cell_entry[value] += 1

        # Now find majorities for each row
        # row_id -> cell_nr -> majority value
        majorities: dict[Hashable, dict[int, Hashable | None]] = {}
        for rid, row_entry in counts.items():
            maj_entry = majorities.setdefault(rid, {})
            for cell_nr, cell_entry in row_entry.items():
                maj_value = None
                max_non_unique = 0  # maximum count, but maybe non unique
                for value, count in cell_entry.items():
                    if count > max_non_unique and count >= 2:
                        maj_value = value
                        max_non_unique = count
                    elif count == max_non_unique:
                        maj_value = None
                maj_entry[cell_nr] = maj_value

        return counts, majorities

    @property
    @override
    def painter_options(self) -> list[str]:
        return ["matrix_omit_uniform"]


def create_matrices(
    rows: Rows, group_cells: Sequence[Cell], cells: Sequence[Cell], num_columns: int | None
) -> Iterator[tuple[list[tuple[Any, Any]], list[Any], dict[Any, dict[Any, Any]]]]:
    """Create list of matrices to render for the view layout and for reports"""
    if len(cells) < 2:
        raise MKGeneralException(
            _("Cannot display this view in matrix layout. You need at least two columns!")
        )

    if not group_cells:
        raise MKGeneralException(
            _("Cannot display this view in matrix layout. You need at least one group column!")
        )

    # First find the groups - all rows that have the same values for
    # all group columns. Usually these should correspond with the hosts
    # in the matrix
    groups: list[tuple[Hashable, Any]] = []
    last_group_id: Hashable | None = None
    # not a set, but a list. Need to keep sort order!
    unique_row_ids: list[Hashable] = []
    # Dict from row_id -> group_id -> row
    matrix_cells: dict[Hashable, dict[Any, Any]] = {}
    col_num = 0

    for row in rows:
        group_id = group_value(row, group_cells)
        if group_id != last_group_id:
            col_num += 1
            if num_columns is not None and col_num > num_columns:
                yield (groups, unique_row_ids, matrix_cells)
                groups = []
                unique_row_ids = []  # not a set, but a list. Need to keep sort order!
                matrix_cells = {}  # Dict from row_id -> group_id -> row
                col_num = 1

            last_group_id = group_id
            groups.append((group_id, row))

        # Now the rule is that the *first* cell (usually the service
        # description) will define the left legend of the matrix. It defines
        # the set of possible rows.
        rid = group_value(row, [cells[0]])
        if rid not in matrix_cells:
            unique_row_ids.append(rid)
            matrix_cells[rid] = {}
        matrix_cells[rid][group_id] = row

    if col_num:
        yield (groups, unique_row_ids, matrix_cells)


def make_link_renderer(
    request: Request, user_permissions: UserPermissions
) -> Callable[[str | HTML, Row, VisualLinkSpec], str | HTML]:
    def link_renderer(content: str | HTML, row: Row, link_spec: VisualLinkSpec) -> str | HTML:
        return render_link_to_view(
            content, row, link_spec, request=request, user_permissions=user_permissions
        )

    return link_renderer
