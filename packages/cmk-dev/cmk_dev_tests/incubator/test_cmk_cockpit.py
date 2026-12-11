#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-any"

"""cmk-cockpit's Gerrit changes view: tags, news and notifications against a fake Gerrit"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, UTC
from pathlib import Path
from types import SimpleNamespace
from typing import cast, TYPE_CHECKING

import pytest
from aiohttp import ClientConnectorError, ServerDisconnectedError
from cmk_up.frame import FEEDBACK_GERRIT
from incubator import cmk_cockpit as cockpit
from rich.color import Color
from rich.style import Style
from rich.text import Text
from textual.coordinate import Coordinate
from textual.css.scalar import Scalar
from textual.pilot import Pilot
from textual.widgets import Collapsible, Header, Label, RichLog, Tooltip
from textual.widgets.data_table import ColumnKey
from trickkiste import tui_widgets as trickkiste_widgets
from trickkiste.tui_widgets import FeedbackScreen, Splitter, with_alerts

if TYPE_CHECKING:
    from cmk_dev_lib.gerrit.client import GerritChange

ME = 1000


def _theirs(count: int) -> list[SimpleNamespace]:
    """@count messages with comments someone else wrote on a change"""
    return [
        SimpleNamespace(author=SimpleNamespace(account_id=ME + 1), message="(1 comment)")
    ] * count


def _change(**changes: object) -> SimpleNamespace:
    """A Gerrit change as `fetch_changes` yields it, as far as the view reads it"""
    record = SimpleNamespace(
        labels=[
            SimpleNamespace(label="Code-Review", status=changes.pop("review", "NEED")),
            SimpleNamespace(label="Verified", status=changes.pop("ci", "NEED")),
        ],
    )
    return SimpleNamespace(
        **{
            "number": 161212,
            "change_id": "I0123456789abcdef",
            "project": "cmk-werk-zeug",
            "branch": "main",
            "subject": "cmk-up: a [bracket] in the subject",
            "owner": SimpleNamespace(account_id=ME),
            "status": "NEW",
            "current_revision_number": 1,
            "total_comment_count": 0,
            "unresolved_comment_count": 0,
            "attention_set": {},
            "work_in_progress": False,
            "is_private": None,
            "submit_records": [record],
            "current_revision": (revision := changes.pop("revision", "abc")),
            "revisions": {
                revision: SimpleNamespace(
                    commit=SimpleNamespace(
                        message=changes.pop("message", ""),
                        parents=[{"commit": changes.pop("parent", "0")}],
                    )
                )
            },
            "updated": datetime.now(UTC),
            "submittable": False,
            "labels": None,
            "submit_requirements": None,
            "messages": None,
            **changes,
        }
    )


class FakeGerrit:
    url = "https://review.example.com"

    def __init__(self) -> None:
        """No changes until a test sets them, none of them in conflict"""
        self.changes: list[SimpleNamespace] = []
        self.conflicts: set[int] = set()

    async def current_account(self) -> SimpleNamespace:
        return SimpleNamespace(account_id=ME)

    async def fetch_changes(
        self, query: str, options: tuple[str, ...] = ()
    ) -> AsyncIterator[SimpleNamespace]:
        assert (query, options) == (cockpit.REVIEW_QUERY, cockpit.REVIEW_OPTIONS)
        for change in self.changes:
            yield change

    async def get_account(self, _user: object) -> SimpleNamespace:
        return SimpleNamespace(name="Owner")

    async def change_reviewers(self, _change: object) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="Reviewer"), SimpleNamespace(name="Jenkins")]

    async def mergeable(self, number: int) -> bool:
        return number not in self.conflicts


async def _settled(pilot: Pilot[None], app: cockpit.Cockpit, *, blinks: bool = True) -> None:
    """Waits (2 s at most) until the changes are marked for the ticket under the cursor and,
    with @blinks, no table blinks or scrolls back any more: load stretches all of it"""
    tables = (app.tickets_table, app.changes_table)

    def calm() -> bool:
        cursor = app.tickets_table.cursor_coordinate
        return (
            not app.tickets_table.row_count
            or app.tickets_table.coordinate_to_cell_key(cursor).row_key.value
            == app.ticket_under_cursor
        ) and (not blinks or all(not t._flashes and t._scroll_wanted is None for t in tables))

    for _ in range(40):
        await pilot.pause(0.05)
        if calm():
            return


def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> cockpit.Cockpit:
    """A cockpit on a config file of its own, without its workers"""
    monkeypatch.setattr(cockpit.Cockpit, "initialize", lambda _self: asyncio.sleep(0))
    config = tmp_path / "cmk-cockpit.yaml"
    return cockpit.Cockpit(
        cockpit.parse_arguments(["--filter-file", str(config)]), cockpit.load_filter(config)
    )


def _cells(table: cockpit.SortableTable, row: int) -> dict[str, str]:
    """The texts of @row, without the padding a background adds"""
    return {
        column.key: str(cell).rstrip()
        for column, cell in zip(table.spec, table.get_row_at(row), strict=True)
    }


def test_news_are_notified_marked_and_dismissed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first look is the baseline; later news are notified once after a quiet moment,
    stay on the row until it is selected, and the other columns always say what the change is"""
    notified: list[tuple[str, str, str]] = []
    early: list[tuple[str, str, str]] = []
    monkeypatch.setattr(cockpit, "show_notification", lambda *args: notified.append(args))
    monkeypatch.setattr(cockpit, "NEWS_QUIET", 0.2)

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
                _change(
                    total_comment_count=2,
                    messages=_theirs(1),
                    ci="REJECT",
                    attention_set={str(ME): {}},
                )
            ]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            early.extend(notified)
            for _ in range(40):  # load stretches the quiet moment: wait for it, 4 s at most
                await pilot.pause(0.1)
                if notified:
                    break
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
        assert len(notified) == 1  # once
        return rows

    first, after, dismissed = asyncio.run(scenario())
    assert (first["news"], first["ci"]) == ("", "")
    assert after["news"] == "needs you, CI failed, 2 new comments"  # the subject has room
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


def test_jira_on_top_submittable_green_and_tickets_linked_to_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tickets above changes; a submittable change is green; the ticket cursor marks the
    changes naming it, a change brings its ticket under the cursor or says it is not shown"""
    notes: list[str] = []

    async def scenario() -> dict[str, object]:
        app = _app(tmp_path, monkeypatch)
        monkeypatch.setattr(app, "notify", lambda text, **_kw: notes.append(text))
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40), tooltips=True) as pilot:
            gerrit.changes = [
                _change(number=1, submittable=True, message="cmk-up: x\n\nJIRA-Ref: CMK-1"),
                _change(number=2, message="CMK-2: y"),
                _change(number=3, status="MERGED", submittable=True, message="SUP-9 z"),
                _change(number=4),
            ]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            # set at once, not when idle: rows drawn before kept their header's width
            width = {
                key: app.changes_table.columns[ColumnKey(key)].width
                for key in ("repo", "reviewers", "news", "subject", "updated", "urgency")
            }
            reviewers = str(app.review_rows["1"]["reviewers"][1])
            app.tickets_table.set_rows(
                {key: {"key": cockpit.cell(key, key)} for key in ("CMK-1", "CMK-2")}
            )
            await pilot.pause()
            seen: dict[str, object] = {
                "widths": width,
                "reviewers": reviewers,
                "urgency": {key: row["urgency"][0] for key, row in app.review_rows.items()},
                "updated aligned": cast("Text", app.review_rows["1"]["updated"][1]).justify,
                "order": [table.id for table in app.query(cockpit.SortableTable)],
                "tints": dict(app.changes_table.tints),
                "styles": {
                    key: (
                        str(row["change"][1].style).split(" link")[0],
                        str(row["subject"][1].style).split(" link")[0],
                    )
                    for key, row in app.review_rows.items()
                    if isinstance(row["change"][1], Text) and isinstance(row["subject"][1], Text)
                },
            }
            seen["tickets"] = {key: str(row["ticket"][1]) for key, row in app.review_rows.items()}
            ticket = app.review_rows["1"]["ticket"][1]
            assert isinstance(ticket, Text)
            seen["link"] = {
                (style.link, style.bold, style.color and style.color.name)
                for style in (Style.parse(str(span.style)) for span in ticket.spans)
            }
            table = app.changes_table
            index = [column.key for column in table.spec].index
            state_x = sum(
                table.columns[key].get_render_width(table)
                for key in list(table.columns)[: index("state")]
            )
            await pilot.hover(table, offset=(state_x + 2, 1))  # the header row, below the border
            await pilot.pause()
            header_tip = table.tooltip
            await pilot.hover(table, offset=(state_x + 3, 1))  # the same cell
            subject = table.tip_at(table.get_row_index("1"), index("subject"))
            assert isinstance(subject, Text)
            seen["tips"] = (
                str(table.tooltip),
                table.tooltip is header_tip,  # not set again: that moved it to the pointer
                table.tip_at(-1, index("change")),
                str(subject),
                [(span.start, span.end, str(span.style)) for span in subject.spans],
                app.screen.query_one(Tooltip).styles.max_width,
            )
            app.tickets_table.move_cursor(row=app.tickets_table.get_row_index("CMK-2"))
            await pilot.pause()
            seen["cmk-2 marks"] = app.changes_table.marked
            app.show_tickets_of("1")
            await pilot.pause()
            row = app.tickets_table.coordinate_to_cell_key(app.tickets_table.cursor_coordinate)
            seen["change 1"] = (
                row.row_key.value,
                app.tickets_table.marked,
                app.changes_table.marked,
            )
            app.show_tickets_of("3")
            app.show_tickets_of("4")
        return seen

    seen = asyncio.run(scenario())
    assert seen["order"] == ["tickets", "changes"]
    # fixed (a sort mark cuts the label: "upd▼3"); news at least 11; the subject the rest
    assert seen["widths"] == {
        "repo": 20,
        "reviewers": len("reviewers"),
        "news": 11,
        "subject": 64,
        "updated": 5,
        "urgency": cockpit.URGENCY_WIDTH,
    }
    assert seen["reviewers"] == "Reviewer"  # no Jenkins
    assert seen["urgency"] == {"1": 20, "2": 20, "3": 0, "4": 20}
    assert seen["updated aligned"] == "right"

    assert (seen["tints"], seen["styles"]) == (
        {"1": cockpit.READY_BACKGROUND},
        {
            "1": ("bold deep_sky_blue3", "italic"),  # ok to submit: its background says so
            "2": ("bold deep_sky_blue3", "italic"),
            "3": ("bold deep_sky_blue3", "italic"),
            "4": ("bold deep_sky_blue3", "italic"),
        },
    )
    assert seen["tickets"] == {"1": "CMK-1", "2": "CMK-2", "3": "SUP-9", "4": ""}
    assert seen["tips"] == (
        next(c.tip for c in cockpit.GERRIT_COLUMNS if c.key == "state"),
        True,
        next(c.tip for c in cockpit.GERRIT_COLUMNS if c.key == "change"),  # the backgrounds
        "cmk-up: x\n\nJIRA-Ref: CMK-1",
        [(0, 9, "bold")],  # the title
        Scalar.parse("84"),
    )
    assert seen["cmk-2 marks"] == {"2"}
    assert seen["link"] == {  # the Jira table's colour, not bold: bold looks brighter
        ("https://jira.lan.tribe29.com/browse/CMK-1", None, "deep_sky_blue1")
    }
    assert seen["change 1"] == ("CMK-1", {"CMK-1"}, set())  # selected by hand: no marks
    assert notes == ["SUP-9: not among the tickets shown"]


def test_a_change_that_cannot_be_submitted_shows_what_is_missing_in_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CR, CV, CO, MC, 💬 and the state from Gerrit's submit requirements and votes; a
    missing Medium-Chain-Verified is as good as submittable, since a submit starts it; a -1
    and unresolved comments raise the urgency; the row's background says ok to submit,
    something failed or someone waits for me"""

    def requirements(**status: str) -> list[dict[str, str]]:
        names = {"cr": "Code-Review", "cv": "Verified", "co": "Code-Owners"}
        return [
            {"name": names.get(key, "Medium-Chain-Verified"), "status": value}
            for key, value in status.items()
        ]

    async def scenario() -> dict[str, dict[str, tuple[str, str]]]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40)):
            gerrit.changes = [
                _change(  # nothing but the medium chain missing
                    number=1,
                    review="OK",
                    ci="OK",
                    labels={"Code-Review": {"approved": {}}},
                    submit_requirements=requirements(
                        cr="SATISFIED", cv="SATISFIED", co="SATISFIED", mcv="UNSATISFIED"
                    ),
                ),
                _change(  # a -1, CV and code owners missing, comments open
                    number=2,
                    unresolved_comment_count=2,
                    labels={"Code-Review": {"disliked": {}}},
                    submit_requirements=requirements(
                        cr="UNSATISFIED", cv="UNSATISFIED", co="UNSATISFIED"
                    ),
                ),
                _change(number=3, submittable=True, review="OK", ci="OK"),
                _change(number=4),  # not submittable, Gerrit says nothing
                _change(  # a merge conflict, else only the medium chain missing (164682)
                    number=6,
                    review="OK",
                    ci="OK",
                    labels={"Code-Review": {"approved": {}}},
                    submit_requirements=requirements(
                        cr="SATISFIED", cv="SATISFIED", co="SATISFIED", mcv="UNSATISFIED"
                    ),
                ),
                _change(  # someone else's, waiting for me, a bot's comment open: yellow wins
                    number=5,
                    owner=SimpleNamespace(account_id=ME + 1),
                    attention_set={str(ME): {}},
                    unresolved_comment_count=1,
                ),
            ]
            gerrit.conflicts = {6}
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            tints.update(app.changes_table.tints)
            return {
                key: {
                    column: (str(row[column][1]), str(cast("Text", row[column][1]).style))
                    for column in (
                        "change",
                        "review",
                        "ci",
                        "owners",
                        "conflict",
                        "unresolved",
                        "state",
                        "urgency",
                    )
                }
                for key, row in app.review_rows.items()
            }

    tints: dict[str, str] = {}
    rows = asyncio.run(scenario())
    assert tints == {
        "1": cockpit.READY_BACKGROUND,  # only the medium chain missing: a submit starts it
        "2": cockpit.FAILED_BACKGROUND,  # the -1
        "3": cockpit.READY_BACKGROUND,
        "5": cockpit.WAITING_BACKGROUND,  # despite its unresolved comment
        "6": cockpit.FAILED_BACKGROUND,  # the merge conflict
    }
    assert rows["5"]["urgency"][0] == "90"

    def shown(key: str) -> dict[str, str]:
        return {column: text for column, (text, _) in rows[key].items()}

    assert shown("1") == {
        "review": "+2",
        "ci": "✓",
        "owners": "✓",
        "conflict": "",
        "unresolved": "",
        "state": "new",
        "urgency": "20",
        "change": "1",
    }
    assert shown("2") == {
        "review": "-1",
        "ci": "--",
        "owners": "--",
        "conflict": "",
        "unresolved": "2",
        "state": "new",
        "urgency": "70",
        "change": "2",
    }
    assert (shown("6")["conflict"], rows["6"]["conflict"][1], shown("6")["urgency"]) == (
        "!",
        "bold red",
        "40",  # yours: open 20, the conflict 20
    )
    assert not rows["6"]["state"][1].startswith("red")  # MC shows it
    assert all(style == "red" for _, style in (rows["2"][c] for c in ("ci", "owners")))  # no link
    assert rows["2"]["review"][1].startswith("bold red link")  # the -1 has something to see
    assert [rows[key]["state"][1].startswith("red") for key in "1234"] == [
        False,
        False,
        False,
        True,  # Gerrit says nothing: a parent change?
    ]


def test_a_change_is_green_only_with_its_parents_ready_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A submit takes the parents along: a submittable change on top of one that is not
    stays without a background, its state red; one on a parent out of sight (merged) gets the
    green-ish one; red-ish is for a change's own failure only, not for a parent's"""

    async def scenario() -> tuple[dict[str, tuple[str, ...]], dict[str, str]]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40)):
            gerrit.changes = [
                _change(number=1, revision="a1", parent="merged", submittable=True),
                _change(number=2, revision="a2", parent="a1", submittable=True),
                _change(number=3, revision="a3", parent="a2"),
                _change(number=4, revision="a4", parent="a3", submittable=True),
                _change(number=5, revision="b1", parent="merged", ci="REJECT"),
                _change(number=6, revision="b2", parent="b1", submittable=True),
            ]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            return {
                key: tuple(str(cast("Text", row[c][1]).style) for c in ("change", "state"))
                for key, row in app.review_rows.items()
            }, dict(app.changes_table.tints)

    styles, tints = asyncio.run(scenario())
    assert tints == {
        "1": cockpit.READY_BACKGROUND,
        "2": cockpit.READY_BACKGROUND,  # 4 is submittable itself, but 3 is not
        "5": cockpit.FAILED_BACKGROUND,  # 6 on top of it: not ready, but nothing of its own
    }
    assert styles["4"][1] == "red"


def test_a_relation_chain_shares_one_colour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The change numbers of a chain share a hue, a lone change stays blue"""

    async def scenario() -> dict[str, str]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40)):
            gerrit.changes = [
                _change(number=1, revision="a1", parent="merged"),
                _change(number=2, revision="a2", parent="a1"),
                _change(number=3, revision="a3", parent="a1"),
                _change(number=4, revision="b1", parent="merged"),
            ]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            return {
                key: str(cast("Text", row["change"][1]).style).split(" link")[0]
                for key, row in app.review_rows.items()
            }

    styles = asyncio.run(scenario())
    assert styles["1"] == styles["2"] == styles["3"] == f"bold {cockpit.hue('1')}"
    assert styles["4"] == "bold deep_sky_blue3"


def test_a_tint_covers_the_whole_row_and_keeps_the_zebra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row's background runs through the cell padding between the columns; on odd rows
    it is a bit lighter, like the zebra stripes"""

    async def scenario() -> tuple[set[object], set[object]]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(160, 40)) as pilot:
            gerrit.changes = [_change(number=n, revision=f"r{n}", ci="REJECT") for n in (1, 2, 3)]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            await pilot.pause()
            table = app.changes_table
            return tuple(  # type: ignore[return-value]
                {s.style.bgcolor for s in table.render_line(table.header_height + row) if s.style}
                for row in (2, 1)  # row 0 has the cursor
            )

    even, odd = asyncio.run(scenario())
    red = Color.parse(cockpit.FAILED_BACKGROUND)
    assert even == {red}  # one colour from the left to the right end: padding included
    assert len(odd) == 1 and odd != {red}  # lighter: the zebra stays


def test_a_spinner_until_the_first_data_and_why_it_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At startup both tables spin; a failure meanwhile is notified (the spinner stays while
    tries go on, a final one ends it); the first rows end it, later failures are quiet"""

    async def scenario() -> tuple[list[tuple[str, str]], list[bool]]:
        app = _app(tmp_path, monkeypatch)
        notes: list[tuple[str, str]] = []
        monkeypatch.setattr(
            app, "notify", lambda message, **kw: notes.append((kw["title"], message))
        )
        async with app.run_test(size=(120, 40)) as pilot:
            tickets, changes = app.tickets_table, app.changes_table
            tickets.loading = changes.loading = True  # what initialize does
            app.no_data_yet(changes, "Gerrit", "timeout", final=False)
            spinning = [changes.loading]
            changes.set_rows({})
            app.no_data_yet(changes, "Gerrit", "timeout", final=False)  # quiet now
            app.no_data_yet(tickets, "Jira", "no token", final=True)
            await pilot.pause()
            return notes, [*spinning, changes.loading, tickets.loading]

    notes, spinning = asyncio.run(scenario())
    assert notes == [
        ("Gerrit: no data yet", "timeout - trying again"),
        ("Jira: no data yet", "no token"),
    ]
    assert spinning == [True, False, False]


def test_a_row_that_wants_you_is_bold_yellow_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The waiting tint comes with a bold yellow font across the row; the others stay plain"""

    async def scenario() -> list[set[tuple[bool | None, str | None]]]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            table = app.changes_table
            table.tints = {"2": cockpit.WAITING_BACKGROUND, "3": cockpit.FAILED_BACKGROUND}
            table.set_rows({key: {"change": cockpit.cell(int(key), key)} for key in "123"})
            await pilot.pause()
            return [
                {
                    (s.style.bold, s.style.color and s.style.color.name)
                    for s in table.render_line(table.header_height + row)
                    if s.style
                }
                for row in (1, 2)  # row 0 has the cursor
            ]

    waiting, failed = asyncio.run(scenario())
    assert waiting == {(True, "yellow")}
    assert all(bold is None and colour != "yellow" for bold, colour in failed)


def test_a_click_on_a_summary_asks_to_export_the_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The summary column is the export button: a left click does nothing, a right click
    asks, a 'no' exports nothing"""
    exported: list[str] = []
    monkeypatch.setattr(cockpit.Cockpit, "export_ticket", lambda _self, key: exported.append(key))

    async def scenario() -> tuple[str, str, str]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(160, 40)) as pilot:
            table = app.tickets_table
            table.set_rows(
                {
                    "CMK-1": {
                        "key": cockpit.cell(1, "CMK-1"),
                        "summary": cockpit.cell("x", "Fix it"),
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
            left = type(app.screen).__name__
            await pilot.click(table, offset=(summary_x + 2, 2), button=3)
            await pilot.pause()
            asked = type(app.screen).__name__
            await pilot.press("n")
            await pilot.pause()
            header = str(table.columns[ColumnKey("summary")].label)
        return left, asked, header

    assert asyncio.run(scenario()) == ("Screen", "ConfirmScreen", "summary (right click to export)")
    assert exported == []


def test_the_commit_column_shows_the_short_sha_and_a_right_click_copies_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The latest patch set's sha, 4 characters and "..."; a click on the header sorts nothing;
    a right click copies the whole sha into both clipboards and leaves the change's news alone"""
    sha = "0ead504ef97c04e7ce06c0a2c97e8d0cf6ec93610"
    copied: list[str] = []

    def desktop(text: str) -> bool:
        copied.append(text)
        return True

    monkeypatch.setattr(trickkiste_widgets, "desktop_clipboard", desktop)
    seen: list[str] = []
    monkeypatch.setattr(cockpit.Cockpit, "change_seen", lambda _self, key: seen.append(key))

    async def scenario() -> tuple[str, list[tuple[str, bool]]]:
        app = _app(tmp_path, monkeypatch)
        monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
        async with app.run_test(size=(200, 40)) as pilot:
            gerrit = FakeGerrit()
            gerrit.changes = [_change(revision=sha)]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            table = app.changes_table
            await pilot.pause()
            commit_x = sum(
                table.columns[key].get_render_width(table)
                for key in list(table.columns)[: [c.key for c in table.spec].index("commit")]
            )
            await pilot.click(table, offset=(commit_x + 2, 2), button=3)
            await pilot.click(table, offset=(commit_x + 2, 1))
            await pilot.pause()
            return _cells(table, 0)["commit"], table.chain

    assert asyncio.run(scenario()) == (
        "0ead...",
        [("urgency", True), ("news", True), ("updated", True)],
    )
    assert copied == [sha, sha]  # the terminal's clipboard and the desktop's
    assert seen == []


def test_a_click_sorts_a_ctrl_click_chains_and_the_chain_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A click on a header sorts by that column alone, Ctrl+click adds a tie-breaker; the
    chain lands in the config file and the next cockpit starts with it"""
    rows = {
        key: {
            "status": cockpit.cell(status, status),
            "urgency": cockpit.cell(urgency, str(urgency)),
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
        return order, headers, (tmp_path / "cmk-cockpit.yaml").read_text()

    order, headers, config = asyncio.run(scenario())
    assert order == ["CMK-2", "CMK-4", "CMK-3", "CMK-1"]
    assert headers == ["status ▲1", "ur▼2"]  # a fixed width cuts the label, never the mark
    assert "- status:asc\n" in config
    assert "- urgency:desc\n" in config
    assert _app(tmp_path, monkeypatch).tickets_table.chain == [("status", False), ("urgency", True)]


def test_the_log_panel_keeps_its_height_and_fold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A drag of the splitter and a fold of the Log land in the config file; the next cockpit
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
        return (tmp_path / "cmk-cockpit.yaml").read_text(), dragged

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


def test_capped_columns_get_what_the_subject_does_not_need(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviewers and news stop at their max only while the subject would be cut"""
    names = [SimpleNamespace(name=f"Reviewer Number{n}") for n in range(4)]
    monkeypatch.setattr(FakeGerrit, "change_reviewers", lambda *_a: asyncio.sleep(0, names))

    async def widths(width: int) -> dict[str, int]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        gerrit.changes = [_change(subject="short", attention_set={str(ME): {}}, ci="REJECT")]
        async with app.run_test(size=(width, 40)) as pilot:
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            await pilot.pause()
            table = app.changes_table
            return {
                key: table.columns[ColumnKey(key)].width for key in ("reviewers", "news", "subject")
            }

    wide, narrow = asyncio.run(widths(220)), asyncio.run(widths(130))
    reviewers = len(", ".join(["Reviewer N."] * 4))
    cap = next(c.max_width or 0 for c in cockpit.GERRIT_COLUMNS if c.key == "reviewers")
    assert wide["reviewers"] == reviewers > cap == narrow["reviewers"]
    assert narrow["subject"] == cockpit.FLEX_MIN


def test_marking_rows_out_of_view_scrolls_to_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first marked row comes into view; one in view moves nothing; an update (a
    redraw, which clears the table) keeps the position"""

    async def scroll() -> list[bool | float]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            table = app.changes_table
            table.set_rows({f"{n:02}": {"change": cockpit.cell(n, str(n))} for n in range(60)})
            await pilot.pause()
            seen: list[bool | float] = []
            for marked in (["01"], ["50", "55"], ["52"]):
                table.mark(marked)
                await _settled(pilot, app)  # the blink redraws too, each scrolls back
                seen.append(table.scroll_y)
            visible = table.scrollable_content_region.height - table.header_height
            seen.append(table.scroll_y <= table.get_row_index("50") < table.scroll_y + visible)
            table.set_rows(dict(table.rows_data))
            await pilot.pause()
            seen.append(table.scroll_y)
        return seen

    in_view, jumped, still, fifty_shown, updated = asyncio.run(scroll())
    assert in_view == 0
    assert jumped > 0
    assert fifty_shown
    assert still == jumped == updated


def test_the_last_comment_takes_what_the_summary_leaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The summary gets what it needs first, the comment the rest, at least 20"""
    summary = "A summary of forty characters, exactly."

    async def widths(width: int) -> tuple[int, int]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(width, 40)) as pilot:
            app.tickets_table.set_rows(
                {
                    "CMK-1": {
                        "summary": cockpit.cell(summary, summary),
                        "comment": cockpit.comment_cell(
                            "CMK-1",
                            {
                                "author": "Some One",
                                "body": "x " * 200,
                                "created": "2026",
                                "id": "1",
                            },
                        ),
                    }
                }
            )
            await pilot.pause()
            columns = app.tickets_table.columns
            return columns[ColumnKey("summary")].width, columns[ColumnKey("comment")].width

    (summary_wide, comment_wide), narrow = asyncio.run(widths(250)), asyncio.run(widths(120))
    assert summary_wide == len(summary)
    assert comment_wide > summary_wide
    assert cockpit.FLEX_MIN <= narrow[0] < len(summary)
    assert narrow[1] == 20


def test_marked_rows_blink_then_keep_the_cursors_background(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both tables mark alike: the focused cursor's background across the whole row (the
    padding between the columns too), after half a second of blinking"""

    async def backgrounds() -> list[object]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(160, 40)) as pilot:
            seen: list[object] = []
            tables = (app.tickets_table, app.changes_table)
            for table in tables:
                table.set_rows({row: {table.spec[0].key: cockpit.cell(1, "1")} for row in "ab"})
            # the tickets' cursor lands on a row and marks its changes (none): before ours
            await _settled(pilot, app)
            for table in tables:
                table.mark(["b"])

                def background(table: cockpit.SortableTable = table) -> object:
                    """The colours across row b, cell padding included"""
                    line = table.render_line(table.header_height + table.get_row_index("b"))
                    return {s.style.bgcolor for s in line if s.style}

                seen.append(background())  # off at first
                await _settled(pilot, app)
                seen.append(background())
                seen.append(Color.parse(app.get_css_variables()["block-cursor-background"]))
        return seen

    jira_off, jira_on, jira_cursor, gerrit_off, gerrit_on, gerrit_cursor = asyncio.run(
        backgrounds()
    )
    assert jira_cursor not in cast("set[object]", jira_off)  # the zebra's colour
    assert gerrit_cursor not in cast("set[object]", gerrit_off)
    assert jira_on == gerrit_on == {jira_cursor} == {gerrit_cursor}  # one colour: not chopped


def test_a_change_selected_by_hand_ends_the_marks_and_blinks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A click on a change moves the ticket cursor to its ticket, the changes' marks go and
    none come; a change without a ticket and a redraw of the tickets mark nothing; moving the
    ticket cursor marks and blinks its changes; a cursor key in the changes ends that"""

    async def scenario() -> list[tuple[bool, frozenset[str]]]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40)) as pilot:
            gerrit.changes = [
                _change(number=1, message="CMK-1: x"),
                _change(number=2, message="CMK-2: y"),
                _change(number=3, message="no ticket"),
            ]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            tickets = {key: {"key": cockpit.cell(key, key)} for key in ("CMK-1", "CMK-2")}
            app.tickets_table.set_rows(tickets)
            await _settled(pilot, app)  # the first cursor's blink is through
            seen: list[tuple[bool, frozenset[str]]] = []

            async def after(event: cockpit.SortableTable.CellClicked | None) -> None:
                if event:
                    app.changes_table.post_message(event)
                await _settled(pilot, app, blinks=False)
                blinking = bool(app.changes_table._flashes)
                seen.append((blinking, app.changes_table.marked))

            table = app.changes_table
            await after(table.CellClicked(table, "2", "subject", 1, ctrl=False))
            await after(table.CellClicked(table, "3", "subject", 1, ctrl=False))
            app.tickets_table.set_rows(dict(tickets))
            await after(None)
            app.tickets_table.move_cursor(row=0)
            await after(None)
            table.focus()
            await pilot.press("down")
            await after(None)
        return seen

    assert asyncio.run(scenario()) == [
        (False, frozenset()),
        (False, frozenset()),
        (False, frozenset()),
        (True, frozenset({"1"})),
        (False, frozenset()),
    ]


def test_repos_states_and_reviewers_get_a_colour_of_their_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each repo, state and reviewer is coloured by its value, one of the muted `HUES`"""

    async def scenario() -> dict[str, object]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40)):
            gerrit.changes = [_change(submittable=True)]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            row = app.review_rows["161212"]
            return {
                "repo": str(cast("Text", row["repo"][1]).style),
                "state": str(cast("Text", row["state"][1]).style),
                "reviewers": [str(span.style) for span in cast("Text", row["reviewers"][1]).spans],
            }

    assert asyncio.run(scenario()) == {
        "repo": cockpit.hue("cmk-werk-zeug/main"),
        "state": cockpit.hue("new"),
        "reviewers": [cockpit.hue("Reviewer")],  # Jenkins is hidden
    }


def test_cells_link_into_gerrit_and_a_ctrl_click_keeps_the_news(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """News on comments, 💬 and CI open their tab; Ctrl+click opens the link, so the news stay"""

    async def scenario() -> tuple[dict[str, str | None], list[object]]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40)) as pilot:
            gerrit.changes = [_change()]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            gerrit.changes = [
                _change(
                    total_comment_count=2,
                    unresolved_comment_count=1,
                    messages=_theirs(1),
                    ci="REJECT",
                )
            ]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            row = app.review_rows["161212"]
            links = {
                key: Style.parse(str(cast("Text", row[key][1]).style)).link
                for key in ("news", "unresolved", "ci", "repo", "owner")
            }
            table, news = app.changes_table, []
            for ctrl in (True, False):
                table.post_message(table.CellClicked(table, "161212", "subject", 1, ctrl=ctrl))
                await pilot.pause()
                news.append(app.review_rows["161212"]["news"][0])
        return links, news

    links, news = asyncio.run(scenario())
    change = "https://review.example.com/c/cmk-werk-zeug/+/161212"
    assert links == {
        "news": f"{change}?tab=comments",
        "unresolved": f"{change}?tab=comments",
        "ci": f"{change}?tab=checks",
        "repo": None,  # nothing there worth a click
        "owner": None,
    }
    assert news == [2, 0]  # Ctrl+click: still there (comments, CI); a plain click: dismissed


def test_a_click_on_the_title_does_not_expand_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Textual's Header grows to three lines on a click; HEADER_CSS keeps it at one"""

    async def height() -> int:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.click(Header, offset=(20, 0))  # not on the icon: the palette
            await pilot.pause()
            return app.query_one(Header).size.height

    assert asyncio.run(height()) == 1


def test_the_feedback_button_sits_top_right_and_offers_gerrit_and_frans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Like cmk-up's, without the Slack channel; the clock sits left of it, as in cmk-up"""

    async def scenario() -> tuple[int, int, list[str]]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            button = app.query_one("#feedback")
            clock = app.query_one("HeaderClock")
            assert clock.region.y == 0 and clock.region.right <= button.region.x
            await pilot.click("#feedback")
            await pilot.pause()
            assert isinstance(app.screen, FeedbackScreen)
            links = [
                str(way.render()).splitlines()[-1] for way in list(app.screen.query(Label))[1:]
            ]
            return button.region.y, button.region.right, links

    y, right, links = asyncio.run(scenario())
    assert (y, right) == (0, 119)  # its margin-right: 1
    assert links == [FEEDBACK_GERRIT, "@Frans"]


def test_slash_searches_both_tables_and_esc_ends_it_keeping_the_focus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """'/' brings the field, focused; typing filters tickets and changes (by linked ticket
    ids too); a click keeps the search; Esc shows everything again, focus stays put"""

    async def scenario() -> dict[str, object]:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40)) as pilot:
            gerrit.changes = [
                _change(number=1, message="CMK-1: x", subject="the first"),
                _change(number=2, message="CMK-2: y", subject="the second"),
            ]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            app.tickets_table.set_rows(
                {
                    key: {"key": cockpit.cell(key, key), "summary": cockpit.cell(s, s)}
                    for key, s in (("CMK-1", "Fix one"), ("CMK-2", "Fix two"))
                }
            )
            app.ticket_count = 2
            app.changes_table.focus()
            await pilot.pause()
            await pilot.press("slash")
            seen: dict[str, object] = {"focused": app.focused and app.focused.id}
            await pilot.press(*"cmk-2")
            await pilot.pause()
            seen["filtered"] = (app.tickets_table.shown_keys, app.changes_table.shown_keys)
            seen["title"] = "1 of 2" in str(app.changes_table.border_title)
            app.tickets_table.focus()
            await pilot.click(app.tickets_table, offset=(5, 2))
            await pilot.pause()
            seen["still"] = app.query_one("#search").display
            await pilot.press("escape")
            await pilot.pause()
            seen["after"] = (
                app.query_one("#search").display,
                app.tickets_table.shown_keys,
                len(app.changes_table.shown_keys),
                app.focused and app.focused.id,
            )
            await pilot.press("slash", "escape")  # from the field: back where it was
            await pilot.pause()
            seen["back"] = app.focused and app.focused.id
        return seen

    seen = asyncio.run(scenario())
    assert seen["focused"] == "search"
    assert seen["filtered"] == (["CMK-2"], ["2"])
    assert seen["title"]
    assert seen["still"]
    assert seen["after"] == (False, ["CMK-1", "CMK-2"], 2, "tickets")
    assert seen["back"] == "tickets"


def test_up_and_down_step_through_the_findings_of_both_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While searching, Down goes from the tickets' last finding on to the changes' first,
    Up back; from the field the focus stays there, in a table it goes along; without a
    search, and in the filter tree, the arrows stay the widget's own"""

    async def scenario() -> list[tuple[str, int, str]]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(200, 40)) as pilot:
            app.tickets_table.set_rows(
                {key: {"key": cockpit.cell(key, key)} for key in ("CMK-1", "CMK-2", "SUP-3")}
            )
            app.changes_table.set_rows(
                {key: {"change": cockpit.cell(int(key), key)} for key in ("1", "2", "3")}
            )
            app.changes_table.focus()
            await pilot.pause()
            seen: list[tuple[str, int, str]] = []

            def where() -> None:
                table = app.finding_table or app.changes_table
                seen.append((str(table.id), table.cursor_row, str(app.focused and app.focused.id)))

            await pilot.press("down")  # no search: the table's own cursor
            where()
            await pilot.press("slash", *"2")
            for key in ("down", "down", "down", "up"):
                await pilot.press(key)
                await pilot.pause()
                where()
            app.tickets_table.focus()
            await pilot.press("down")
            await pilot.pause()
            where()
            app.filter_tree_widget.focus()  # the tree keeps its arrows
            await pilot.press("down")
            await pilot.pause()
            where()
        return seen

    assert asyncio.run(scenario()) == [
        ("changes", 1, "changes"),
        ("tickets", 0, "search"),  # CMK-2, the only ticket found
        ("changes", 0, "search"),  # change 2
        ("tickets", 0, "search"),  # round again
        ("changes", 0, "search"),
        ("changes", 0, "changes"),  # from the tickets' table on, focus along
        ("changes", 0, "filter-tree"),
    ]


def test_splitters_are_drawn_as_a_double_frame_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bar between the tables is ═ along its width, dark grey on the common background;
    a vertical one (cmk-up's) is ║ along its height"""

    async def scenario() -> tuple[str, str, str, str]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            bar = app.query_one("#tables-split", Splitter)
            column = Splitter(bar, vertical=True)
            await app.screen.mount(column)
            await pilot.pause()
            return (
                str(bar.render()),
                str(column.render()),
                str(bar.styles.color),
                str(bar.styles.background == app.screen.styles.background),
            )

    bar, column, colour, background = asyncio.run(scenario())
    assert bar == "═" * 120  # the full width
    assert set(column) == {"║", "\n"}
    assert (colour, background) == ("Color(90, 90, 90)", "True")  # on the common background


def test_the_splitter_between_tickets_and_changes_sizes_them_and_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dragging the bar up shrinks the tickets, the changes take the rest; a restart keeps it"""

    async def heights(*, drag: bool) -> tuple[int, int]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            split = app.query_one("#tables-split")
            if drag:
                await pilot.mouse_down(split)
                await pilot.hover(split, offset=(0, -4))
                await pilot.mouse_up(split, offset=(0, -4))
                await pilot.pause()
            return app.tickets_table.size.height, app.changes_table.size.height

    before = asyncio.run(heights(drag=True))
    after = asyncio.run(heights(drag=False))
    assert before == after
    assert before[0] < before[1]


def test_your_own_comments_are_no_news(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Comments you wrote yourself neither notify nor show in the news column, not even
    with a CI message beside them"""
    notified: list[object] = []
    monkeypatch.setattr(cockpit, "show_notification", lambda *args: notified.append(args))
    monkeypatch.setattr(cockpit, "NEWS_QUIET", 0.1)
    mine = [
        SimpleNamespace(author=SimpleNamespace(account_id=ME), message="(2 comments)"),
        SimpleNamespace(author=SimpleNamespace(account_id=ME + 1), message="Build Started"),
    ]

    async def scenario() -> str:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(200, 40)) as pilot:
            gerrit.changes = [_change()]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            gerrit.changes = [_change(total_comment_count=2, messages=mine)]
            await app.update_review_tree(gerrit)  # type: ignore[arg-type]
            await pilot.pause(0.5)
            return _cells(app.changes_table, 0)["news"]

    assert asyncio.run(scenario()) == ""
    assert notified == []


def test_news_say_what_is_new_since_the_last_click_and_are_notified_bundled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CI that failed and passed again is just 'CI passed', comments add up, the newest
    patch set counts; news on several changes within the quiet time are one notification"""
    notified: list[tuple[str, str, str]] = []
    monkeypatch.setattr(cockpit, "show_notification", lambda *args: notified.append(args))
    monkeypatch.setattr(cockpit, "NEWS_QUIET", 1.0)  # room for a loaded machine

    async def scenario() -> str:
        app = _app(tmp_path, monkeypatch)
        gerrit = FakeGerrit()
        async with app.run_test(size=(130, 40)) as pilot:
            looks = [
                [_change(), _change(number=2)],
                [
                    _change(ci="REJECT", total_comment_count=1, messages=_theirs(1)),
                    _change(number=2),
                ],
                [
                    _change(
                        ci="OK",
                        total_comment_count=3,
                        current_revision_number=3,
                        messages=_theirs(2),
                    ),
                    _change(number=2, status="MERGED"),
                ],
            ]
            for changes in looks:
                gerrit.changes = changes
                await app.update_review_tree(gerrit)  # type: ignore[arg-type]
                await pilot.pause(0.1)  # shorter than the quiet time: no notification yet
            assert notified == []
            for _ in range(40):  # the quiet time is over some time after the last news
                await pilot.pause(0.1)
                if notified:
                    break
            table = app.changes_table
            news = [column.key for column in table.spec].index("news")
            return str(table.tip_at(table.get_row_index("161212"), news))

    tip = asyncio.run(scenario())
    assert tip == "CI passed, PS3, 3 new comments"  # cut on a narrow screen: on hover
    assert notified == [
        (
            "Gerrit: news on 2 changes",
            (
                "161212: CI passed, PS3, 3 new comments - cmk-up: a [bracket] in the subject\n"
                "2: merged - cmk-up: a [bracket] in the subject"
            ),
            "https://review.example.com/dashboard/self",
        )
    ]


def test_a_warning_unfolds_the_log_and_stands_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Info lines stay plain and the Log folded; a warning gets a red-ish background and
    unfolds the Log"""

    def backgrounds(app: cockpit.Cockpit, text: str) -> set[str]:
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
            cockpit.log().info("just saying")
            await pilot.pause()
            folded_after_info = box.collapsed
            cockpit.log().warning("watch out")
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


def test_a_log_unfolded_while_offline_folds_once_everything_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A warning about Gerrit and Jira being unreachable unfolds the Log; it folds again once
    both answer, not before; another warning meanwhile keeps it open"""

    async def scenario() -> list[bool]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            with_alerts()
            box = app.query_one("#log-box", Collapsible)
            states = []

            async def look() -> None:
                await pilot.pause()
                states.append(box.collapsed)

            async def unreachable(*services: str) -> None:
                monkeypatch.setattr(cockpit, "RETRY_SECONDS", 0)
                for what in services:
                    await app.retry_later(app.changes_table, what, OSError("no route"))

            box.collapsed = True
            await unreachable("Gerrit", "Jira")
            await look()  # unfolded
            app.reached("Gerrit")
            await look()  # Jira still offline
            app.reached("Jira")
            await look()  # folded again
            await unreachable("Jira")
            cockpit.log().warning("something else")
            await look()
            app.reached("Jira")
            await look()  # stays open for the other warning
            return states

    assert asyncio.run(scenario()) == [False, False, True, False, False]


def test_the_config_file_of_cmk_devboard_moves_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """cmk-devboard's config file becomes cmk-cockpit's, unless that one exists already"""
    old, new = tmp_path / "cmk-devboard.yaml", tmp_path / "cmk-cockpit.yaml"
    monkeypatch.setattr(cockpit, "OLD_CONFIG_FILE", old)
    monkeypatch.setattr(cockpit, "CONFIG_FILE", new)
    old.write_text("filters")
    cockpit.move_old_config()
    old.write_text("again")
    cockpit.move_old_config()
    assert (old.read_text(), new.read_text()) == ("again", "filters")


class _Session:
    """A client session that connects to nothing"""

    def __init__(self, *_args: object) -> None:
        pass

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *_args: object) -> None:
        pass


def test_no_connection_is_a_warning_line_and_another_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Jira refusing the connection and Gerrit breaking an answer off: each a warning line
    without a traceback, then the next try - neither worker ends"""
    looks = {"Jira": 0, "Gerrit": 0}

    def failing_once(what: str, error: Exception) -> Callable[..., Awaitable[None]]:
        async def update(*_args: object) -> None:
            looks[what] += 1
            if looks[what] == 1:
                raise error

        return update

    async def scenario() -> None:
        app = _app(tmp_path, monkeypatch)
        monkeypatch.setattr(cockpit, "RETRY_SECONDS", 0)
        monkeypatch.setattr(cockpit, "JiraClient", _Session)
        monkeypatch.setattr(cockpit, "GerritClient", _Session)
        monkeypatch.setattr(cockpit, "aselect_token", lambda *_a: asyncio.sleep(0, "token"))
        monkeypatch.setattr(
            cockpit, "aselect_credentials", lambda *_a: asyncio.sleep(0, ("url", "me", "pw"))
        )
        monkeypatch.setattr(
            app,
            "update_ticket_tree",
            failing_once(
                "Jira",
                ClientConnectorError(
                    SimpleNamespace(host="jira", port=443, ssl="default"),  # type: ignore[arg-type]
                    OSError(111, "Connect call failed"),
                ),
            ),
        )
        monkeypatch.setattr(
            app, "update_review_tree", failing_once("Gerrit", ServerDisconnectedError())
        )
        monkeypatch.setattr(app, "ensure_component_lists", lambda *_a: asyncio.sleep(0))
        monkeypatch.setattr(app, "wait_for_next_update", lambda *_a: asyncio.sleep(10))
        async with app.run_test(size=(120, 40)) as pilot:
            app.maintain_ticket_tree()
            app.maintain_review_tree()
            for _ in range(20):
                await pilot.pause(0.05)
                if all(looks.values()) and min(looks.values()) > 1:
                    break

    records: list[logging.LogRecord] = []
    handler = logging.Handler(logging.WARNING)
    handler.emit = records.append  # type: ignore[assignment,method-assign]
    logging.getLogger("trickkiste.cockpit").addHandler(handler)
    try:
        asyncio.run(scenario())
    finally:
        logging.getLogger("trickkiste.cockpit").removeHandler(handler)
    assert looks == {"Jira": 2, "Gerrit": 2}  # tried again
    assert sorted((r.getMessage().split(":")[0], bool(r.exc_info)) for r in records) == [
        ("Gerrit", False),  # no traceback
        ("Jira", False),
    ]
    assert all(r.getMessage().endswith("- trying again in 0 s") for r in records)


def test_a_private_change_is_low_priority() -> None:
    """Private beats even a review someone waits for, wants nothing from you, is never red"""
    state = cockpit.change_state(
        cast(
            "GerritChange",
            _change(is_private=True, attention_set={str(ME + 1): {}}, ci="REJECT"),
        ),
        ME + 1,
    )
    assert cockpit.change_urgency(state) == (5, "private")
    assert not state.attention
    assert not cockpit.waits_for_me(state)
    assert cockpit.change_news(None, state) == []
    assert not cockpit.failed(state)


def test_a_search_finds_tickets_by_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """'in progress' finds the ticket in progress, not the one in the inbox"""

    async def scenario() -> list[str]:
        app = _app(tmp_path, monkeypatch)
        async with app.run_test(size=(200, 40)) as pilot:
            app.tickets_table.set_rows(
                {
                    key: {"key": cockpit.cell(key, key), "status": cockpit.cell(st, st)}
                    for key, st in (("CMK-1", "In Progress"), ("CMK-2", "Inbox"))
                }
            )
            app.ticket_count = 2
            app.tickets_table.focus()
            await pilot.pause()
            await pilot.press("slash", *"in progress")
            await pilot.pause()
            return list(app.tickets_table.shown_keys)

    assert asyncio.run(scenario()) == ["CMK-1"]
