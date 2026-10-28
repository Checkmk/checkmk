#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""cmk-devboard's Gerrit changes view: tags, news and notifications against a fake Gerrit"""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.coordinate import Coordinate
from textual.widgets import Collapsible, RichLog
from textual.widgets.data_table import ColumnKey

from cwz import cmk_devboard as devboard
from cwz.tui_widgets import with_alerts

ME = 1000


def _change(**changes: object) -> SimpleNamespace:
    """A Gerrit change as `fetch_changes` yields it, as far as the view reads it"""
    record = SimpleNamespace(
        labels=[
            SimpleNamespace(label="Code-Review", status=changes.pop("review", "NEED")),
            SimpleNamespace(label="Verified", status=changes.pop("ci", "NEED")),
        ]
    )
    return SimpleNamespace(
        **{
            "number": 161212,
            "change_id": "I0123456789abcdef",
            "project": "cmk-werk-zeug",
            "branch": "main",
            "subject": "cmk-up: a [bracket] in the subject",
            "owner": SimpleNamespace(),
            "status": "NEW",
            "current_revision_number": 1,
            "total_comment_count": 0,
            "unresolved_comment_count": 0,
            "attention_set": {},
            "work_in_progress": False,
            "submit_records": [record],
            "updated": datetime.now(UTC),
            **changes,
        }
    )


class FakeGerrit:
    url = "https://review.example.com"

    def __init__(self) -> None:
        """No changes until a test sets them"""
        self.changes: list[SimpleNamespace] = []

    async def current_account(self) -> SimpleNamespace:
        return SimpleNamespace(account_id=ME)

    async def fetch_changes(self, query: str) -> AsyncIterator[SimpleNamespace]:
        assert query == devboard.REVIEW_QUERY
        for change in self.changes:
            yield change

    async def get_account(self, _user: object) -> SimpleNamespace:
        return SimpleNamespace(name="Owner")

    async def change_reviewers(self, _change: object) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="Reviewer")]


def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> devboard.DevBoard:
    """A devboard on a config file of its own, without its workers"""
    monkeypatch.setattr(devboard.DevBoard, "initialize", lambda _self: asyncio.sleep(0))
    config = tmp_path / "cmk-devboard.yaml"
    return devboard.DevBoard(
        devboard.parse_arguments(["--filter-file", str(config)]), devboard.load_filter(config)
    )


def _cells(table: devboard.SortableTable, row: int) -> dict[str, str]:
    return {
        column.key: str(cell)
        for column, cell in zip(table.spec, table.get_row_at(row), strict=True)
    }


def test_news_are_notified_marked_and_dismissed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first look is the baseline; later news are notified once after a quiet moment,
    stay on the row until it is selected, and the other columns always say what the change is"""
    notified: list[tuple[str, str, str]] = []
    early: list[tuple[str, str, str]] = []
    monkeypatch.setattr(devboard, "show_notification", lambda *args: notified.append(args))
    monkeypatch.setattr(devboard, "NEWS_QUIET", 0.2)

    async def scenario() -> list[dict[str, str]]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        rows = []
        tips: list[str] = []
        async with app.run_test(size=(200, 40)) as pilot:
            gerrit.changes = [_change()]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            rows.append(_cells(app.changes_table, 0))
            gerrit.changes = [
                _change(total_comment_count=2, ci="REJECT", attention_set={str(ME): {}})
            ]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            early.extend(notified)
            await pilot.pause(0.4)
            rows.append(_cells(app.changes_table, 0))
            table = app.changes_table
            await pilot.pause()  # the column widths are known once it is drawn
            ci_x = sum(
                table.columns[key].get_render_width(table)
                for key in list(table.columns)[: [c.key for c in table.spec].index("ci")]
            )
            await pilot.hover(table, offset=(ci_x + 2, 2))
            await pilot.pause()
            tips.append(str(table.tooltip))
            app.changes_table.focus()
            await pilot.press("enter")
            await pilot.pause()
            rows.append(_cells(app.changes_table, 0))
        assert tips == ["None"]  # a symbol is no cut value: no tooltip
        assert early == []
        return rows

    first, after, dismissed = asyncio.run(scenario())
    assert (first["news"], first["ci"]) == ("", "")
    assert after["news"] == "needs you, CI failed, 2…"  # cut to the column
    assert (after["ci"], after["attention"], after["subject"]) == (
        "✗",
        "⚑",
        "cmk-up: a [bracket] in the subject",
    )
    assert (dismissed["news"], dismissed["ci"]) == ("", "✗")
    assert notified == [
        (
            "Gerrit 161212: needs you, CI failed, 2 new comments",
            "cmk-up: a [bracket] in the subject",
            "https://review.example.com/c/cmk-werk-zeug/+/161212",
        )
    ]


def test_a_click_on_a_summary_asks_to_export_the_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The summary column is the export button: a click asks, a 'no' exports nothing"""
    exported: list[str] = []
    monkeypatch.setattr(devboard.DevBoard, "export_ticket", lambda _self, key: exported.append(key))

    async def scenario() -> tuple[str, str]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(160, 40)) as pilot:
            table = app.tickets_table
            table.set_rows(
                {
                    "CMK-1": {
                        "key": devboard.cell(1, "CMK-1"),
                        "summary": devboard.cell("x", "Fix it"),
                    }
                }
            )
            await pilot.pause()
            summary_x = sum(
                table.columns[key].get_render_width(table)
                for key in list(table.columns)[: [c.key for c in table.spec].index("summary")]
            )
            await pilot.click(table, offset=(summary_x + 2, 2))
            await pilot.pause()
            asked = type(app.screen).__name__
            await pilot.press("n")
            await pilot.pause()
            header = str(table.columns[ColumnKey("summary")].label)
        return asked, header

    assert asyncio.run(scenario()) == ("ConfirmDialog", "summary (click to export)")
    assert exported == []


def test_a_click_sorts_a_ctrl_click_chains_and_the_chain_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A click on a header sorts by that column alone, Ctrl+click adds a tie-breaker; the
    chain lands in the config file and the next devboard starts with it"""
    rows = {
        key: {
            "status": devboard.cell(status, status),
            "urgency": devboard.cell(urgency, str(urgency)),
        }
        for key, status, urgency in (
            ("CMK-1", "Open", 10),
            ("CMK-2", "Done", 50),
            ("CMK-3", "Open", 90),
            ("CMK-4", "Done", 20),
        )
    }

    async def scenario() -> tuple[list[str], list[str], str]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(200, 40)) as pilot:
            table = app.tickets_table
            table.set_rows(rows)
            await pilot.pause()
            column = [c.key for c in table.spec].index
            header_x = (
                sum(
                    table.columns[key].get_render_width(table)
                    for key in list(table.columns)[: column("status")]
                )
                + 2
            )
            await pilot.click(table, offset=(header_x + 1, 1))
            urgency_x = (
                sum(
                    table.columns[key].get_render_width(table)
                    for key in list(table.columns)[: column("urgency")]
                )
                + 2
            )
            await pilot.click(table, offset=(urgency_x + 1, 1), control=True)
            await pilot.pause()
            order = [
                str(table.coordinate_to_cell_key(Coordinate(i, 0)).row_key.value) for i in range(4)
            ]
            headers = [str(table.columns[ColumnKey(key)].label) for key in ("status", "urgency")]
        return order, headers, (tmp_path / "cmk-devboard.yaml").read_text()

    order, headers, config = asyncio.run(scenario())
    assert order == ["CMK-2", "CMK-4", "CMK-3", "CMK-1"]
    assert headers == ["status ▲1", "urg ▼2"]
    assert "- status:asc\n" in config
    assert "- urgency:desc\n" in config
    assert _app(tmp_path, monkeypatch).tickets_table.chain == [("status", False), ("urgency", True)]


def test_the_log_panel_keeps_its_height_and_fold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A drag of the splitter and a fold of the Log land in the config file; the next devboard
    starts with both"""

    async def drag_and_fold() -> tuple[str, object]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            split = app.query_one("#log-split")
            await pilot.mouse_down(split)
            await pilot.hover(split, offset=(0, -5))
            await pilot.mouse_up(split, offset=(0, -5))
            await pilot.pause()
            dragged = app.query_one("#app_log").styles.height
            app.query_one("#log-box", Collapsible).collapsed = True
            await pilot.pause()
        return (tmp_path / "cmk-devboard.yaml").read_text(), dragged

    async def restarted() -> tuple[bool, object, bool]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            return (
                app.query_one("#log-box", Collapsible).collapsed,
                app.query_one("#app_log").styles.height,
                app.query_one("#log-split").display,
            )

    config, dragged = asyncio.run(drag_and_fold())
    assert "collapsed: true" in config
    collapsed, height, split_shown = asyncio.run(restarted())
    assert (collapsed, split_shown) == (True, False)
    assert dragged is not None
    assert height == dragged


def test_news_say_what_is_new_since_the_last_click_and_are_notified_bundled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CI that failed and passed again is just 'CI passed', comments add up, the newest
    patch set counts; news on several changes within the quiet time are one notification"""
    notified: list[tuple[str, str, str]] = []
    monkeypatch.setattr(devboard, "show_notification", lambda *args: notified.append(args))
    monkeypatch.setattr(devboard, "NEWS_QUIET", 0.3)

    async def scenario() -> str:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40)) as pilot:
            looks = [
                [_change(), _change(number=2)],
                [_change(ci="REJECT", total_comment_count=1), _change(number=2)],
                [
                    _change(ci="OK", total_comment_count=3, current_revision_number=3),
                    _change(number=2, status="MERGED"),
                ],
            ]
            for changes in looks:
                gerrit.changes = changes
                await app.update_review_tree(gerrit)  # type: ignore[arg-type]
                await pilot.pause(0.1)  # shorter than the quiet time: no notification yet
            assert notified == []
            await pilot.pause(0.5)
            return app.changes_table.tip_at(app.changes_table.get_row_index("161212"), 0)

    tip = asyncio.run(scenario())
    assert tip == "CI passed, PS3, 3 new comments"  # longer than the column: on hover
    assert notified == [
        (
            "Gerrit: news on 2 changes",
            "161212: CI passed, PS3, 3 new comments - cmk-up: a [bracket] in the subject\n"
            "2: merged - cmk-up: a [bracket] in the subject",
            "https://review.example.com/dashboard/self",
        )
    ]


def test_a_warning_unfolds_the_log_and_stands_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Info lines stay plain and the Log folded; a warning gets a red-ish background and
    unfolds the Log"""

    def backgrounds(app: devboard.DevBoard, text: str) -> set[str]:
        log_widget = app.query_one("#app_log", RichLog)
        strip = next(line for line in log_widget.lines if text in line.text)
        return {seg.style.bgcolor.name for seg in strip if seg.style and seg.style.bgcolor}

    async def scenario() -> tuple[bool, bool, set[str], set[str]]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            with_alerts()
            # cmk-dev-site (imported by cmk_up's tests) names its level 25 "INFO" too, which
            # then is what --log-level INFO means
            logging.getLogger().handlers[0].setLevel(logging.INFO)
            logging.getLogger("trickkiste").setLevel(logging.INFO)
            box = app.query_one("#log-box", Collapsible)
            box.collapsed = True
            devboard.log().info("just saying")
            await pilot.pause()
            folded_after_info = box.collapsed
            devboard.log().warning("watch out")
            await pilot.pause()
            return (
                folded_after_info,
                box.collapsed,
                backgrounds(app, "just saying"),
                backgrounds(app, "watch out"),
            )

    folded_after_info, folded_after_warning, info_bg, warning_bg = asyncio.run(scenario())
    assert (folded_after_info, folded_after_warning) == (True, False)
    assert info_bg == set()
    assert warning_bg == {"#3a1f1f"}
