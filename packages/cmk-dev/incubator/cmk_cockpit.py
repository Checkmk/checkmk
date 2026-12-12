#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="explicit-override"
# mypy: disable-error-code="misc"
# mypy: disable-error-code="mutable-override"
# mypy: disable-error-code="unused-awaitable"

"""Dev dashboard TUI showing open Gerrit reviews and Jira tickets

Tickets are selected by a checkable filter tree kept in `~/.config/cmk-cockpit.yaml`
(see `DEFAULT_FILTER` and `node_jql`)
"""

# Ideas:
# - Gerrit: show test runs
# - connect Jira / Gerrit, warn about missing commit id
# - add not-picked
# - check for installed tools:
#     - docker
#     - podman
#     - pnpm
#     - npm
#     - uv
#     - gcc
#     - bazelisk
# - howtos
#     - install site
#     - setup dev system
# - important links
#     - wiki
#     - jira own components

import argparse
import asyncio
import logging
import re
import shutil
import subprocess
import sys
import zlib
from argparse import Namespace as Args
from collections import Counter
from collections.abc import (
    Iterable,
    Mapping,
    MutableMapping,
    Sequence,
)
from contextlib import suppress
from copy import deepcopy
from datetime import datetime, UTC
from math import log2
from pathlib import Path
from string import Formatter
from typing import Any, cast, ClassVar, NamedTuple, TYPE_CHECKING
from urllib.parse import quote

import argcomplete
import yaml
from aiohttp import ClientError, ClientResponseError
from cmk_components.code_ownership import CodeOwnership, Component
from cmk_dev_lib.credentials.credentials import (
    aresolve_credentials,
    CredentialPrompt,
    CredentialsError,
)
from cmk_dev_lib.credentials.dialog import CredentialsDialog
from cmk_dev_lib.gerrit.client import (
    apply_common_gerrit_cli_args,
    gerrit_env_vars,
    GerritChange,
    GerritClient,
    RemoteGerritRepo,
    select_credentials,
)
from cmk_dev_lib.jira.client import aselect_token, JiraClient, select_token
from cmk_up.frame import feedback_ways, tool_version
from rich.console import Console, RenderableType
from rich.markup import escape
from rich.style import Style
from rich.text import Text
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.color import Color as TextualColor
from textual.coordinate import Coordinate
from textual.message import Message
from textual.widgets import Collapsible, DataTable, Input, Tree
from textual.widgets.tree import TreeNode
from trickkiste.base_tui_app import TuiBaseApp
from trickkiste.logging_helper import apply_common_logging_cli_args
from trickkiste.tui_widgets import (
    collapsible_log,
    ConfirmScreen,
    copy_text,
    FEEDBACK_CSS,
    FramedApp,
    HEADER_CSS,
    LogAlert,
    RIGHT_BUTTON,
    Splitter,
    tool_frame,
    with_alerts,
)

if TYPE_CHECKING:
    from textual.timer import Timer
    from textual.widget import Widget

JIRA_URL = "https://jira.lan.tribe29.com"
LOG_MAX_LINES = 2_000  # the log panel's lines; every line is a rendered Rich object
CONFIG_FILE = Path("~/.config/cmk-cockpit.yaml").expanduser()
OLD_CONFIG_FILE = Path("~/.config/cmk-devboard.yaml").expanduser()  # until it was renamed
NODE_KEYS = ("jql", "enabled", "common-queries", "children")
NO_FILTER = -1  # ticket count meaning: no filter enabled, nothing asked (0 is a real result)
TEXT_FIELD_TYPE = "com.atlassian.jira.plugin.system.customfieldtypes:textarea"

# A node's query is its own `jql` AND all enabled `common-queries` AND (any enabled child).
# Placeholders are filled with the Jira component names from Gerrit's code-owners data.
DEFAULT_FILTER: Mapping[str, Any] = {
    "common-queries": {
        "not-done": {"jql": "resolution is EMPTY and status not in (Done, Rejected, Closed)"},
        "cmk": {"jql": "project = CMK"},
    },
    "children": {
        "owner-of": {"jql": "component in ({owned})"},
        "member-of": {"jql": "component in ({member_of})"},
        "assigned-to": {"jql": "assignee = currentUser()"},
    },
}

FilterNode = MutableMapping[str, Any]

SUMMARY_WIDTH = 60
# urgency points per priority and issue type, on top of a band by assignee (`urgency`) (Jira's old and new priority names)
PRIORITY_WEIGHT: Mapping[str, int] = {
    "Blocker": 35,
    "Highest": 35,
    "Critical": 26,
    "High": 26,
    "Major": 17,
    "Medium": 17,
    "Minor": 7,
    "Low": 7,
    "Trivial": 0,
    "Lowest": 0,
}
TYPE_WEIGHT: Mapping[str, int] = {
    "Bug": 18,
    "Support": 18,
    "Story": 10,
    "Task": 7,
    "Sub-task": 7,
    "Epic": 0,
}
PRIORITY_STYLE: Mapping[str, str] = {
    "Blocker": "bold red",
    "Highest": "bold red",
    "Critical": "red",
    "High": "red",
    "Major": "yellow",
    "Medium": "yellow",
    "Minor": "green",
    "Low": "green",
    "Trivial": "grey50",
    "Lowest": "grey50",
}
# ticket keys coloured by their Jira project (CMK-…, SUP-…)
# not bold: many terminals brighten bold colours, and both tables must show the same
PROJECT_STYLE: Mapping[str, str] = {"CMK": "deep_sky_blue1", "SUP": "orange1"}
# statuses in which the ticket waits for someone outside: a third of the urgency points
WAITING_STATUSES = frozenset({"waiting for customer"})
TYPE_STYLE: Mapping[str, str] = {
    "Bug": "red",
    "Support": "orange1",
    "Story": "green",
    "Task": "deep_sky_blue1",
    "Sub-task": "deep_sky_blue3",
    "Epic": "medium_purple",
}


class FilterError(ValueError):
    """Raised for a filter file which can't be used"""


def log() -> logging.Logger:
    """Returns the logger instance to use here"""
    return logging.getLogger("trickkiste.cockpit")


def show_notification(summary: str, message: str, url: str) -> None:
    """A desktop notification (notify-send, if installed) showing @url, a click on it opens
    @url; fire and forget"""
    if shutil.which("notify-send"):
        subprocess.Popen(
            [
                "sh",
                "-c",
                # --wait prints the action clicked; GNOME has no hyperlinks in the body
                '[ "$(notify-send "$@")" = default ] && xdg-open "$0"',
                url,
                "--app-name=cmk-cockpit",
                "--action=default=open",
                "--wait",
                summary,
                f"{message}\n{url}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


# the changes the Reviews tree watches: yours and those waiting for you, open or touched today
REVIEW_QUERY = "(owner:self OR attention:self) (status:open OR -age:1d)"
REVIEW_OPTIONS = (  # the commit message names tickets; votes and requirements say what's missing
    "CURRENT_REVISION",
    "CURRENT_COMMIT",
    "SUBMITTABLE",
    "LABELS",
    "SUBMIT_REQUIREMENTS",
    "MESSAGES",  # who wrote: your own comments are no news
)
# a Code-Review label's votes as o=LABELS names them, the weightiest first
VOTES = (("rejected", "-2"), ("disliked", "-1"), ("approved", "+2"), ("recommended", "+1"))
SHOWN = {"Code-Review", "Verified", "Code-Owners"}  # submit requirements with a column
SUBMIT_TRIGGERS = {"Medium-Chain-Verified"}  # a submit starts it: as good as satisfied
# only the projects we use: UTF-8, SHA-256 or CVE-2024-1 are no tickets
TICKET_KEY = re.compile(rf"\b(?:{'|'.join(PROJECT_STYLE)})-\d+\b")
# what Gerrit writes into a message that posts comments: "(1 comment)", "(3 comments)"
COMMENTED = re.compile(r"\(\d+ comments?\)")
FLASH_TICK, FLASHES = 0.1, 5  # marked rows blink 0.5 s: off, on, off, on, off, then on
CI_NEWS = {"OK": "CI passed", "REJECT": "CI failed"}  # Verified submit record status
REVIEW_NEWS = {"OK": "+2", "REJECT": "-2"}  # Code-Review submit record status
NEWS_QUIET = 30.0  # seconds without news before the collected ones are notified, bundled
URGENCY_WIDTH = 4  # the same in both tables; sorted, the header reads "ur▼1"
TICKET_WIDTH = 9  # CMK-12345, "ticket id"
COMMENT_COLOUR = "#f5f5dc"  # beige
FLEX_MIN = 20  # the flexible column never gets less
HIDDEN_REVIEWERS = {"Jenkins"}  # bots everybody has
SHORT_SHA = 4  # shown, then "..."; a right click copies all of it
NETWORK_ERRORS = (ClientError, TimeoutError, OSError)  # no connection, no answer, a broken one
RETRY_SECONDS = 20  # after a failed look
SELECTING_KEYS = frozenset({"up", "down", "pageup", "pagedown", "home", "end", "enter"})
# row backgrounds of changes, the first that applies: someone waits for you, something of its
# own keeps it out (CV, a vote against, a merge conflict, unresolved comments; not a
# parent's), ok to submit (with every parent)
FAILED_BACKGROUND, WAITING_BACKGROUND, READY_BACKGROUND = "#432a2c", "#584a14", "#1f4a2a"
# rows that want you: a bold yellow font too (breathing cost ~20 % of a core: DataTable then
# re-renders every visible line on every step)
TINT_FONTS = {WAITING_BACKGROUND: Style(bold=True, color="yellow")}
ZEBRA_LIGHTEN = 0.04  # a tinted odd row is that much lighter: the stripes stay


class ChangeState(NamedTuple):
    """What of a Gerrit change is worth news when it changes"""

    status: str
    patchset: int
    comments: int
    unresolved: int
    review: str  # Code-Review submit record status: OK, REJECT, NEED, ...
    ci: str  # Verified submit record status
    attention: bool  # you are in its attention set, and it is not private
    wip: bool
    mine: bool = True  # you own it
    submittable: bool = False  # Gerrit would submit it now, or only `SUBMIT_TRIGGERS` lack
    vote: str = ""  # the weightiest Code-Review vote: -2, -1, +2, +1
    requirements: tuple[tuple[str, str], ...] = ()  # (name, SATISFIED|UNSATISFIED|...)
    conflict: bool = False  # it does not merge into its branch
    others: int = 0  # someone else's messages with comments: comments are news only then
    private: bool = False


def change_state(change: GerritChange, me: int) -> ChangeState:
    """The @change's `ChangeState` for account @me"""
    labels = {
        label.label: label.status
        for record in change.submit_records
        for label in record.labels or []
    }
    requirements = tuple(
        (str(r.get("name")), str(r.get("status"))) for r in change.submit_requirements or []
    )
    unsatisfied = {name for name, status in requirements if status == "UNSATISFIED"}
    return ChangeState(
        change.status,
        change.current_revision_number,
        change.total_comment_count,
        change.unresolved_comment_count,
        labels.get("Code-Review", ""),
        labels.get("Verified", ""),
        str(me) in (change.attention_set or {}) and not change.is_private,
        bool(change.work_in_progress),
        change.owner.account_id == me,
        change.status == "NEW"
        and not change.work_in_progress
        and (bool(change.submittable) or (bool(unsatisfied) and unsatisfied <= SUBMIT_TRIGGERS)),
        next(
            (
                vote
                for key, vote in VOTES
                if key in ((change.labels or {}).get("Code-Review") or {})
            ),
            REVIEW_NEWS.get(labels.get("Code-Review", ""), ""),
        ),
        requirements,
        others=sum(
            1
            for m in change.messages or ()
            if m.author and m.author.account_id != me and COMMENTED.search(m.message)
        ),
        private=bool(change.is_private),
    )


def unresolved(count: int) -> str:
    """@count unresolved comments, in words

    >>> unresolved(1), unresolved(2)
    ('1 unresolved comment', '2 unresolved comments')
    """
    return f"{count} unresolved comment{'s' * (count > 1)}"


def missing(state: ChangeState) -> list[str]:
    """What keeps an open change from being submitted, as far as Gerrit says: unsatisfied
    requirements (with a vote against) but `SUBMIT_TRIGGERS`, a merge conflict, unresolved
    comments, WIP

    >>> base = ChangeState("NEW", 1, 2, 0, "NEED", "NEED", False, False)
    >>> missing(base._replace(unresolved=2, vote="-1", requirements=(("Code-Review",
    ...     "UNSATISFIED"), ("Verified", "SATISFIED"), ("Medium-Chain-Verified", "UNSATISFIED"))))
    ['Code-Review (-1)', '2 unresolved comments']
    >>> missing(base._replace(conflict=True))
    ['a merge conflict']
    >>> missing(base), missing(base._replace(status="MERGED", wip=True))
    (['something Gerrit does not say (a parent change?)'], [])
    """
    if state.status != "NEW" or state.submittable:
        return []
    found = [
        *(["work in progress"] if state.wip else []),
        *(
            f"{name} ({state.vote})" if name == "Code-Review" and state.vote else name
            for name, status in state.requirements
            if status == "UNSATISFIED" and name not in SUBMIT_TRIGGERS
        ),
        *(["a merge conflict"] if state.conflict else []),
        *([unresolved(state.unresolved)] if state.unresolved else []),
    ]
    return found or ["something Gerrit does not say (a parent change?)"]


def waits_for_me(state: ChangeState) -> bool:
    """@state is someone else's open change with you in its attention set"""
    return state.status == "NEW" and not state.mine and state.attention


def change_urgency(state: ChangeState) -> tuple[int, str]:
    """How urgently @state wants you, 0..100 like a ticket's `urgency`, and why: someone
    waits for your review 90; yours: open 20, plus what you have to react on (a vote against
    +30, CI failed +20, unresolved comments +20), at most 89; private 5; closed 0

    >>> base = ChangeState("NEW", 1, 2, 0, "NEED", "NEED", False, False)
    >>> change_urgency(base._replace(mine=False, attention=True))
    (90, 'waits for your review')
    >>> change_urgency(base._replace(unresolved=2, ci="REJECT")), change_urgency(base)
    ((60, 'CI failed, 2 unresolved comments'), (20, 'open'))
    >>> change_urgency(base._replace(vote="-2", ci="REJECT", unresolved=1))
    (89, 'Code-Review -2, CI failed, 1 unresolved comment')
    >>> change_urgency(base._replace(status="MERGED"))
    (0, 'merged')
    >>> change_urgency(base._replace(private=True, mine=False, attention=True, ci="REJECT"))
    (5, 'private')
    """
    if state.status != "NEW":
        return 0, state.status.lower()
    if state.private:
        return 5, "private"
    if waits_for_me(state):
        return 90, "waits for your review"
    reacts = [
        (points, why)
        for happened, points, why in (
            (state.vote in {"-1", "-2"}, 30, f"Code-Review {state.vote}"),
            (state.ci == "REJECT", 20, "CI failed"),
            (state.mine and state.unresolved > 0, 20, unresolved(state.unresolved)),
            (state.mine and state.conflict, 20, "a merge conflict"),
        )
        if happened
    ]
    return min(89, 20 + sum(points for points, _ in reacts)), ", ".join(
        why for _, why in reacts
    ) or "open"


def ticket_keys(text: str) -> frozenset[str]:
    r"""The Jira keys a commit message names

    >>> sorted(ticket_keys("CMK-12: fix\n\nJIRA-Ref: SUP-4, see werk 1-2, cmk-3, UTF-8, CVE-2024-1"))
    ['CMK-12', 'SUP-4']
    """
    return frozenset(TICKET_KEY.findall(text))


def commit_message(change: GerritChange) -> str:
    """@change's current commit message (its subject when Gerrit sent none)"""
    revision = (change.revisions or {}).get(change.current_revision or "")
    return revision.commit.message if revision and revision.commit else change.subject


def parent_commit(change: GerritChange) -> str:
    """The sha of @change's current revision's (first) parent, "" when Gerrit sent none"""
    revision = (change.revisions or {}).get(change.current_revision or "")
    parents = revision.commit.parents if revision and revision.commit else ()
    return str(parents[0].get("commit", "")) if parents else ""


def lineage(key: str, parents: Mapping[str, str]) -> list[str]:
    """@key and its parents among @parents (key: its parent's key, "" for none), nearest
    first: a parent not among them is merged or out of sight

    >>> lineage("3", {"1": "", "2": "1", "3": "2"}), lineage("4", {"4": "9"})
    (['3', '2', '1'], ['4'])
    """
    rest = {k: v for k, v in parents.items() if k != key}  # no cycle runs forever
    return [key, *(lineage(parents[key], rest) if parents.get(key) in rest else [])]


def trouble(exc: BaseException) -> str:
    r"""@exc in one line; its type when it says nothing (a TimeoutError does)

    >>> trouble(TimeoutError()), trouble(OSError("Connect call failed\n('10.200.0.7', 443)"))
    ('TimeoutError', "Connect call failed ('10.200.0.7', 443)")
    """
    return " ".join(str(exc).split()) or type(exc).__name__


def failed(state: ChangeState) -> bool:
    """@state is open, not private, and something of its own keeps it out: a failed CV, a vote
    against it, a merge conflict, unresolved comments

    >>> base = ChangeState("NEW", 1, 2, 0, "NEED", "NEED", False, False)
    >>> [failed(base._replace(**f)) for f in ({}, {"conflict": True}, {"unresolved": 1})]
    [False, True, True]
    >>> failed(base._replace(conflict=True, private=True))
    False
    """
    return (
        state.status == "NEW"
        and not state.private
        and (
            state.ci == "REJECT"
            or state.vote in {"-1", "-2"}
            or state.conflict
            or state.unresolved > 0
        )
    )


def titled(message: str) -> Text:
    """A commit @message with its first line bold"""
    title, _, body = message.strip().partition("\n")
    return Text.assemble((title, "bold"), "\n" + body if body else "")


def change_tickets(change: GerritChange) -> frozenset[str]:
    """The Jira keys of @change's current commit message"""
    return ticket_keys(commit_message(change))


def change_news(old: ChangeState | None, new: ChangeState) -> list[str]:
    """What happened between two looks at a change, the weightiest first (the column cuts
    the rest); a change seen the first time is news only when it wants you

    >>> base = ChangeState("NEW", 1, 2, 0, "NEED", "NEED", False, False)
    >>> change_news(None, base), change_news(None, base._replace(attention=True))
    ([], ['needs you'])
    >>> change_news(base, base._replace(patchset=2, comments=5, others=1, ci="REJECT",
    ...                                     attention=True))
    ['needs you', 'CI failed', 'PS2', '3 new comments']
    >>> change_news(base, base._replace(status="MERGED", review="OK", ci="OK"))
    ['merged', 'CI passed', '+2']
    >>> change_news(base, base._replace(review="OK", submittable=True))
    ['submittable', '+2']
    >>> change_news(base, base._replace(comments=3, others=0))  # only yours
    []
    """
    if old is None:
        return ["needs you"] if new.attention else []
    added = new.comments - old.comments
    return [
        text
        for happened, text in (
            (new.attention and not old.attention, "needs you"),
            (new.status != old.status, new.status.lower()),
            (new.submittable and not old.submittable, "submittable"),
            (new.ci != old.ci and new.ci in CI_NEWS, CI_NEWS.get(new.ci, "")),
            (
                new.review != old.review and new.review in REVIEW_NEWS,
                REVIEW_NEWS.get(new.review, ""),
            ),
            (new.patchset > old.patchset, f"PS{new.patchset}"),
            (
                added > 0 and new.others > old.others,
                f"{added} new comment{'s' if added > 1 else ''}",
            ),
        )
        if happened
    ]


def news_digest(
    items: Sequence[tuple[str, Sequence[str], str, str]], gerrit_url: str
) -> tuple[str, str, str]:
    r"""One notification (summary, message, URL a click opens) for the news on @items, each
    (change, what happened, subject, URL)

    >>> news_digest([("1", ["PS2"], "fix", "u/c/1")], "u")
    ('Gerrit 1: PS2', 'fix', 'u/c/1')
    >>> news_digest([("1", ["PS2"], "fix", "u/c/1"), ("2", ["+2", "merged"], "feat", "u/c/2")], "u")
    ('Gerrit: news on 2 changes', '1: PS2 - fix\n2: +2, merged - feat', 'u/dashboard/self')
    """
    (key, happened, subject, url), *more = items
    return (
        (f"Gerrit {key}: {', '.join(happened)}", subject, url)
        if not more
        else (
            f"Gerrit: news on {len(items)} changes",
            "\n".join(f"{k}: {', '.join(h)} - {s}" for k, h, s, _ in items),
            f"{gerrit_url}/dashboard/self",
        )
    )


def days_since(timestamp: object, now: datetime) -> float:
    """Days between Jira @timestamp and @now
    >>> days_since("2026-10-01T12:00:00.000+0200", datetime(2026, 10, 3, 10, tzinfo=UTC))
    2.0
    """
    return (now - datetime.fromisoformat(str(timestamp))).total_seconds() / 86400


def age(days: float) -> str:
    """Compact age for @days
    >>> [age(d) for d in (0.1, 3, 20, 400)]
    ['2h', '3d', '3w', '1y']
    """
    return (
        f"{days * 24:.0f}h"
        if days < 1
        else f"{days:.0f}d"
        if days < 14
        else f"{days / 7:.0f}w"
        if days < 365
        else f"{days / 365:.0f}y"
    )


def urgency_parts(
    issue: Mapping[str, object], me: str, now: datetime
) -> tuple[tuple[int, str], list[tuple[float, str]], int]:
    """What `urgency` adds up: the band by assignee, the points and what they are for, and
    what they are divided by (a ninth while the ticket waits for the customer)"""
    assignee = issue.get("assignee_name")
    commenter = issue.get("last_commenter_name")
    created, updated = days_since(issue["created"], now), days_since(issue["updated"], now)
    priority, issuetype = str(issue.get("priority")), str(issue.get("issuetype"))
    band = (
        (66, "yours")
        if assignee == me
        else (33, "unassigned")
        if assignee is None
        else (0, "someone else's")
    )
    points = [
        (float(PRIORITY_WEIGHT.get(priority, 12)), priority),
        (float(TYPE_WEIGHT.get(issuetype, 6)), issuetype),
        (min(18, 3.5 * log2(1 + max(0, created))), f"age {age(created)}"),
        (min(12, 2.5 * log2(1 + max(0, updated))), f"untouched {age(updated)}"),
        (16.0 if commenter not in {None, me} else 0.0, "someone else commented last"),
    ]
    waiting = str(issue.get("status", "")).lower() in WAITING_STATUSES
    return band, points, 9 if waiting else 3


def urgency(issue: Mapping[str, object], me: str, now: datetime) -> int:
    """Urgency index 0..99 of @issue for user @me (bigger is more urgent): priority, type,
    age, staleness and whether someone else commented last (0..99, a third of it, at most
    32; a ninth while it waits for the customer), on top of a band by assignee: mine
    66..98, unassigned 33..65, someone else's 0..32
    >>> issue = {"priority": "Critical", "issuetype": "Bug", "assignee_name": "me",
    ...     "created": "2026-09-01T00:00:00.000+0000", "updated": "2026-10-01T00:00:00.000+0000",
    ...     "last_commenter_name": "you"}
    >>> [urgency({**issue, "assignee_name": assignee}, "me", datetime(2026, 10, 3, tzinfo=UTC))
    ...  for assignee in ("me", None, "you")]
    [93, 60, 27]
    >>> [urgency({**issue, "priority": "Trivial", "issuetype": "Epic", "assignee_name": assignee,
    ...     "last_commenter_name": "me"}, "me", datetime(2026, 9, 1, tzinfo=UTC))
    ...  for assignee in ("me", None, "you")]
    [66, 33, 0]
    >>> urgency({**issue, "status": "Waiting for Customer"}, "me", datetime(2026, 10, 3, tzinfo=UTC))
    75
    """
    (band, _), points, divisor = urgency_parts(issue, me, now)
    return band + min(32, round(sum(value for value, _ in points) / divisor))


def urgency_explained(issue: Mapping[str, object], me: str, now: datetime) -> str:
    """How `urgency` came about, for its tooltip

    >>> print(urgency_explained({"priority": "Critical", "issuetype": "Bug",
    ...     "assignee_name": None, "created": "2026-09-01T00:00:00.000+0000",
    ...     "updated": "2026-10-01T00:00:00.000+0000", "last_commenter_name": "you"},
    ...     "me", datetime(2026, 10, 3, tzinfo=UTC)))
    60 = 33 unassigned + 27, a third (at most 32) of
      26.0 Critical
      18.0 Bug
      17.7 age 5w
       4.0 untouched 2d
      16.0 someone else commented last
    """
    (band, why), points, divisor = urgency_parts(issue, me, now)
    share = {3: "a third", 9: "a ninth, waiting for the customer,"}[divisor]
    return "\n".join(
        [
            (
                f"{urgency(issue, me, now)} = {band} {why} + {urgency(issue, me, now) - band},"
                f" {share} (at most 32) of"
            ),
            *(f"  {value:4.1f} {label}" for value, label in points if value),
        ]
    )


def ticket_label(issue: Mapping[str, object], me: str, now: datetime, reasons: str = "") -> str:
    """Tree label markup for one Jira @issue as returned by `JiraClient.fetch_issues`"""
    index = urgency(issue, me, now)
    summary = str(issue["summary"])
    components = ", ".join(cast("Sequence[str]", issue.get("components") or [])) or "-"
    short = summary if len(summary) <= SUMMARY_WIDTH else summary[: SUMMARY_WIDTH - 1] + "…"
    assignee = "unassigned" if issue.get("assignee_name") is None else str(issue["assignee"])
    assignee_style = (
        "bold"
        if issue.get("assignee_name") == me
        else "dim"
        if issue.get("assignee_name") is None
        else ""
    )
    return (
        f"{reason_markup(reasons)}{' ' if reasons else ''}"
        f"[{'bold red' if index >= 66 else 'yellow' if index >= 33 else 'green'}]{index:2}[/]"
        f" [{PROJECT_STYLE.get(str(issue['key']).split('-')[0], 'bold')}"
        f" link={JIRA_URL}/browse/{issue['key']}]{issue['key']:10}[/]"
        f" [{TYPE_STYLE.get(str(issue['issuetype']), 'white')}]{issue['issuetype']!s:8.8}[/]"
        f" [{PRIORITY_STYLE.get(str(issue.get('priority')), 'white')}]{issue.get('priority')!s:8.8}[/]"
        f" {escape(f'{short:{SUMMARY_WIDTH}}')}"
        f" [steel_blue1]{escape(f'{components:16.16}')}[/]"
        f" [{assignee_style or 'cyan'}]{escape(f'{assignee:20.20}')}[/]"
        f" [grey62]{age(days_since(issue['created'], now)):>4}/{age(days_since(issue['updated'], now)):<4}[/]"
        f" [magenta]{issue['status']!s:16.16}[/]"
        f" [@click=app.export_ticket('{issue['key']}')][bold white on dark_green] export [/][/]"
    )


def attachment_names(attachments: Sequence[Mapping[str, Any]]) -> Mapping[str, str]:
    """Local file name per attachment id: the base name only (anyone who may attach chooses
    the name), the id prepended where it is ambiguous or taken by the export itself

    >>> attachment_names([
    ...     {"id": "1", "filename": "a.log"}, {"id": "2", "filename": "b.png"},
    ...     {"id": "3", "filename": "a.log"}, {"id": "4", "filename": "../../.bashrc"},
    ...     {"id": "5", "filename": "content.md"}, {"id": "6", "filename": ".."}])
    {'1': '1-a.log', '2': 'b.png', '3': '3-a.log', '4': '.bashrc', '5': '5-content.md', '6': '6-..'}
    """
    names = [Path(a["filename"]).name for a in attachments]
    return {
        a["id"]: f"{a['id']}-{name}"
        if names.count(name) > 1 or name in {"", ".", "..", "content.md"}
        else name
        for a, name in zip(attachments, names, strict=True)
    }


def ticket_markdown(issue: Mapping[str, Any], files: Mapping[str, str]) -> str:
    """`content.md` for @issue as returned by `JiraClient.issue`, with attachments linked as
    @files (see `attachment_names`). Texts stay Jira wiki markup.

    >>> print(ticket_markdown({
    ...     "key": "CMK-1",
    ...     "names": {"customfield_1": "Root cause", "customfield_2": "Workaround"},
    ...     "schema": {
    ...         "customfield_1": {"custom": TEXT_FIELD_TYPE},
    ...         "customfield_2": {"custom": TEXT_FIELD_TYPE}},
    ...     "fields": {
    ...         "summary": "It broke", "description": "*badly*",
    ...         "customfield_1": "nobody knows", "customfield_2": None,
    ...         "comment": {"comments": [
    ...             {"author": {"displayName": "Me"}, "created": "2026-10-02", "body": "hm"}]},
    ...         "attachment": [
    ...             {"id": "1", "mimeType": "image/png"}, {"id": "2", "mimeType": "text/plain"}]},
    ... }, {"1": "x.png", "2": "y.log"}))
    # CMK-1: It broke
    <BLANKLINE>
    ## Description
    <BLANKLINE>
    *badly*
    <BLANKLINE>
    ## Root cause
    <BLANKLINE>
    nobody knows
    <BLANKLINE>
    ## Comments
    <BLANKLINE>
    ### Me - 2026-10-02
    <BLANKLINE>
    hm
    <BLANKLINE>
    ## Attachments
    <BLANKLINE>
    - ![x.png](x.png)
    - [y.log](y.log)
    <BLANKLINE>
    """
    fields = issue["fields"]
    texts = [
        (issue["names"][field], fields[field])
        for field, schema in issue["schema"].items()
        if schema.get("custom") == TEXT_FIELD_TYPE and fields.get(field)
    ]
    comments = [
        (f"{c['author']['displayName']} - {c['created']}", c["body"])
        for c in (fields.get("comment") or {}).get("comments", [])
    ]
    links = [
        f"- {'!' if a['mimeType'].startswith('image/') else ''}"
        f"[{files[a['id']]}]({quote(files[a['id']])})"
        for a in fields.get("attachment") or []
    ]
    return (
        "\n\n".join(
            [
                f"# {issue['key']}: {fields['summary']}",
                *(
                    f"## {title}\n\n{text}"
                    for title, text in [("Description", fields.get("description") or ""), *texts]
                ),
                *(
                    ["## Comments", *(f"### {title}\n\n{body}" for title, body in comments)]
                    if comments
                    else []
                ),
                *(["## Attachments", "\n".join(links)] if links else []),
            ]
        )
        + "\n"
    )


async def export_ticket(jira: JiraClient, key: str, root: Path) -> Path:
    """Writes ticket @key's `content.md` and attachments into @root/@key, returns that path"""
    issue = await jira.issue(key)
    attachments = issue["fields"].get("attachment") or []
    files = attachment_names(attachments)
    target = root / key
    target.mkdir(parents=True, exist_ok=True)
    for attachment in attachments:
        (target / files[attachment["id"]]).write_bytes(await jira.download(attachment["content"]))
    (target / "content.md").write_text(ticket_markdown(issue, files))
    return target


def filter_errors(node: object, path: str) -> Sequence[str]:
    r"""Everything wrong with filter @node (and its descendants) at @path

    >>> filter_errors(DEFAULT_FILTER, "filter")
    []
    >>> print(*filter_errors(
    ...     {"jql": 1, "children": {"x": {"enabeld": False}, "y": []}}, "filter"), sep="\n")
    filter/jql: expected a string
    filter/children/x: unknown keys enabeld (known: jql, enabled, common-queries, children)
    filter/children/y: expected a mapping
    """
    return (
        [
            *(
                [f"{path}: unknown keys {', '.join(unknown)} (known: {', '.join(NODE_KEYS)})"]
                if (unknown := sorted(set(node) - set(NODE_KEYS)))
                else []
            ),
            *(
                [f"{path}/jql: expected a string"]
                if not isinstance(node.get("jql", ""), str)
                else []
            ),
            *(
                [f"{path}/enabled: expected true or false"]
                if not isinstance(node.get("enabled", True), bool)
                else []
            ),
            *(
                error
                for key in ("common-queries", "children")
                for children in (node.get(key) or {},)
                for error in (
                    (
                        error
                        for name, child in children.items()
                        for error in filter_errors(child, f"{path}/{key}/{name}")
                    )
                    if isinstance(children, Mapping)
                    else [f"{path}/{key}: expected a mapping"]
                )
            ),
        ]
        if isinstance(node, Mapping)
        else [f"{path}: expected a mapping"]
    )


# A sort chain (multi-column sort): (column key, descending) pairs, the first the primary
# key, each next one breaking the ties of those before it
SortChain = list[tuple[str, bool]]
Cell = tuple[Any, RenderableType, str | Text]  # (what it sorts by, what it shows, its tooltip)


def cell(value: Any, shown: RenderableType, tip: str | Text = "") -> Cell:
    """One table cell: sorted by @value, showing @shown, @tip on hover ("": none)"""
    return value, shown, tip


def urgency_cell(score: int, tip: str) -> Cell:
    """An urgency, red from 66, yellow from 33, green below"""
    return cell(
        score,
        Text(
            str(score),
            style="bold red" if score >= 66 else "yellow" if score >= 33 else "green",
        ),
        tip,
    )


def chained(chain: SortChain, column: str, *, add: bool, descending_first: bool) -> SortChain:
    """@chain after a click on @column's header: a plain click sorts by it alone (again:
    reversed), a Ctrl+click appends it to the chain (again: reverses it where it is)

    >>> chained([("urgency", True)], "status", add=False, descending_first=False)
    [('status', False)]
    >>> chained([("status", False), ("key", False)], "status", add=False, descending_first=False)
    [('status', True)]
    >>> chained([("urgency", True)], "status", add=True, descending_first=False)
    [('urgency', True), ('status', False)]
    >>> chained([("urgency", True), ("status", False)], "urgency", add=True, descending_first=False)
    [('urgency', False), ('status', False)]
    """
    current = dict(chain)
    return (
        [(key, not descending if key == column else descending) for key, descending in chain]
        if add and column in current
        else [*chain, (column, descending_first)]
        if add
        else [(column, not current[column])]
        if chain[:1] and chain[0][0] == column
        else [(column, descending_first)]
    )


def sorted_keys(rows: Mapping[str, Mapping[str, Cell]], chain: SortChain) -> list[str]:
    """The keys of @rows in the order of @chain; rows without a value for a column go last,
    whichever the direction

    >>> rows = {"a": {"s": cell("x", ""), "n": cell(1, "")}, "b": {"s": cell("y", ""), "n": cell(1, "")},
    ...         "c": {"s": cell("x", ""), "n": cell(2, "")}, "d": {"s": cell(None, ""), "n": cell(3, "")}}
    >>> sorted_keys(rows, [("n", True)]), sorted_keys(rows, [("s", False), ("n", True)])
    (['d', 'c', 'a', 'b'], ['c', 'a', 'b', 'd'])
    >>> sorted_keys(rows, [("s", True), ("n", False)])
    ['b', 'a', 'c', 'd']
    """
    keys = list(rows)
    for column, descending in reversed(chain):  # stable sorts, the least significant first

        def by(
            key: str, column: str = column, *, descending: bool = descending
        ) -> tuple[bool, Any]:
            return _sortable(rows[key].get(column, EMPTY_CELL)[0], descending=descending)

        keys.sort(key=by, reverse=descending)
    return keys


def _sortable(value: Any, *, descending: bool) -> tuple[bool, Any]:
    """A sort key that puts a missing value last in either direction"""
    return ((value is None) != descending, 0 if value is None else value)


def sort_chain_from(raw: object, columns: Sequence[str], default: SortChain) -> SortChain:
    """The sort chain stored as `["urgency:desc", "key:asc"]`, unknown columns dropped

    >>> sort_chain_from(["urgency:desc", "gone:asc", "key"], ["urgency", "key"], [])
    [('urgency', True), ('key', False)]
    >>> sort_chain_from(None, ["key"], [("key", True)])
    [('key', True)]
    """
    chain = [
        (column, direction == "desc")
        for entry in (raw if isinstance(raw, list) else [])
        for column, _, direction in (str(entry).partition(":"),)
        if column in columns
    ]
    return chain or default


def sort_chain_to(chain: SortChain) -> list[str]:
    """@chain as stored in the config file"""
    return [f"{column}:{'desc' if descending else 'asc'}" for column, descending in chain]


def load_section(path: Path, section: str) -> Mapping[str, Any]:
    """@section of the config file at @path ({} if there is none)"""
    with suppress(OSError, yaml.YAMLError, AttributeError, TypeError, ValueError):
        return dict((yaml.safe_load(path.read_text()) or {}).get(section) or {})
    return {}


def save_section(path: Path, section: str, value: object) -> None:
    """Writes @section of the config file at @path, keeping the others (comments get lost)"""
    current: object = {}
    with suppress(OSError, yaml.YAMLError):
        current = yaml.safe_load(path.read_text()) if path.exists() else {}
    data = {**(current if isinstance(current, dict) else {}), section: value}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


EMPTY_CELL: Cell = (None, "", "")


class Column(NamedTuple):
    """One column of a `SortableTable`"""

    key: str
    label: str
    descending_first: bool = False  # what a first click sorts by: the biggest (newest) first
    flex: bool = False  # gets the width the others leave, cut to it (the full text on hover)
    width: int | None = None  # fixed, cut to it (the full text on hover)
    max_width: int | None = None  # as wide as its widest cell up to this, cut to it - unless
    # the flexible column has room to spare
    min_width: int = 0
    takes_rest: bool = False  # flexible, but only gets what all others leave
    right: bool = False  # the header right-aligned
    tip: str = ""  # the header's tooltip
    sortable: bool = True  # a click on the header sorts by it


class SortableTable(DataTable[RenderableType]):
    """A table sorted by a chain of columns: a click on a header sorts by that column (again:
    reversed), Ctrl+click adds it as the next sort key (again: reverses it); the headers show
    each key's direction and rank. Rows come as {row key: {column key: (sort value, cell)}}."""

    class SortChanged(Message):
        """The sort chain of @table changed (to persist it)"""

        def __init__(self, table: SortableTable) -> None:
            """@table is the one whose chain changed"""
            super().__init__()
            self.table = table

    class CellClicked(Message):
        """A click on a cell (DataTable itself only reports a click on the cursor's cell)"""

        def __init__(
            self, table: SortableTable, row: str, column: str, button: int, *, ctrl: bool
        ) -> None:
            """@row and @column are the clicked cell's keys, @button 1 left, 3 right; @ctrl:
            held, the terminal opens a link under the pointer"""
            super().__init__()
            self.table, self.row, self.column, self.button = table, row, column, button
            self.ctrl = ctrl

        @property
        def control(self) -> SortableTable:
            """For @on(..., selector)"""
            return self.table

    def __init__(
        self,
        columns: Sequence[Column],
        chain: SortChain,
        *,
        table_id: str,
        search_columns: Sequence[str] = (),
    ) -> None:
        """@columns in order, sorted by @chain; a search looks into @search_columns"""
        super().__init__(id=table_id, cursor_type="row", zebra_stripes=True)
        self.spec = list(columns)
        self.chain = chain
        self.search_columns = search_columns
        self.search_text = ""  # only rows matching it are shown
        self.rows_data: dict[str, Mapping[str, Cell]] = {}
        self.marked: frozenset[str] = frozenset()  # rows linked to the other table's cursor
        self.tints: Mapping[str, str] = {}  # row key -> background colour
        self._ctrl = False
        self._tip_cell: tuple[int, int] | None = None  # the cell the tooltip is for
        self._flashes = 0  # flash ticks left; odd: the marks are off
        self._flash_timer: Timer | None = None
        self._scroll_wanted: float | None = None  # where the next scroll back goes

    def on_mount(self) -> None:
        self._redraw()

    def set_rows(self, rows: Mapping[str, Mapping[str, Cell]]) -> None:
        """Shows @rows, sorted, the cursor kept on its row (and ends the startup spinner)"""
        self.rows_data = dict(rows)
        self.loading = False
        self._redraw()

    @property
    def shown_keys(self) -> list[str]:
        """The keys of the rows shown: the ones matching the query, sorted"""
        return [
            key
            for key in sorted_keys(self.rows_data, self.chain)
            if matches(self.rows_data[key], self.search_text, self.search_columns)
        ]

    def search(self, query: str) -> None:
        """Shows only the rows matching @query (all for an empty one)"""
        self.search_text = query
        self._redraw()

    def mark(self, keys: Iterable[str]) -> None:
        """Rows @keys get the cursor's background (the others lose it), blinking for a moment;
        the first of them is scrolled into view if it is not"""
        self.marked = frozenset(keys)
        self._flashes = FLASHES if self.marked else 0
        if self._flash_timer:
            self._flash_timer.stop()
        self._flash_timer = (
            # no repeat=: a late timer skips ticks and counts them, ending on an "off" one
            self.set_interval(FLASH_TICK, self._flash) if self._flashes else None
        )
        visible = self.scrollable_content_region.height - self.header_height
        if (rows := sorted(i for i, key in enumerate(self.shown_keys) if key in self.marked)) and (
            not self.scroll_y <= rows[0] < self.scroll_y + visible
        ):
            self._scroll_wanted = rows[0]  # to the top, by the redraw (which would undo it)
        self._redraw()

    def _scroll_back(self, y: float) -> None:
        if self._require_update_dimensions:  # the height comes on idle; before, y is clamped
            self.set_timer(0.01, lambda: self._scroll_back(y))
            return
        self.scroll_to(y=y, animate=False, immediate=True)
        self._scroll_wanted = None

    def _flash(self) -> None:
        self._flashes = max(0, self._flashes - 1)
        if not self._flashes and self._flash_timer:
            self._flash_timer.stop()
        self._redraw()

    def _mark_style(self) -> Style:
        """The focused cursor's background, whichever table has the focus - off on every other
        flash tick"""
        return (
            Style()
            if self._flashes % 2
            else Style(bgcolor=self.app.get_css_variables()["block-cursor-background"])
        )

    def _header(self, column: Column) -> Text:
        """@column's label and sort mark; a fixed width cuts the label, never the mark"""
        rank = next((i for i, (key, _) in enumerate(self.chain) if key == column.key), None)
        mark = (
            ""
            if rank is None
            else f"{'▼' if self.chain[rank][1] else '▲'}{rank + 1 if len(self.chain) > 1 else ''}"
        )
        full = f"{column.label} {mark}" if mark else column.label
        return Text(
            column.label[: max(0, column.width - len(mark))] + mark
            if column.width and len(full) > column.width
            else full,
            style="bold" if mark else "",
            justify="right" if column.right else "default",
        )

    def _natural(self, column: Column) -> int:
        """The width @column needs: its widest cell or header, at least its min_width"""
        return max(
            [
                column.min_width,
                self._header(column).cell_len,
                *(
                    self._width_of(cells.get(column.key, EMPTY_CELL)[1])
                    for cells in self.rows_data.values()
                ),
            ]
        )

    def _widths(self) -> dict[str, int]:
        """Each column's width: fixed ones as given, capped ones up to their max_width, the
        flexible one the rest (at least FLEX_MIN); what the flexible one does not need goes to
        the capped ones that were cut, in their order, then to a `takes_rest` one"""
        natural = {column.key: self._natural(column) for column in self.spec}
        # never narrower than the header, sort mark included (a fixed one is cut to fit)
        capped = {
            c.key: max(
                self._header(c).cell_len,
                c.width or min(c.max_width or sys.maxsize, natural[c.key]),
            )
            for c in self.spec
            if not c.flex
        }
        # the vertical scrollbar comes with more rows than fit (below the header); while the
        # table is being refilled it is not there yet, so it is predicted, not looked up
        scrollbar = (
            self.styles.scrollbar_size_vertical
            if len(self.shown_keys) > self.size.height - 1
            else 0
        )
        room = self.size.width - scrollbar - 2 * len(self.spec)  # each cell is padded by 2
        main = [c for c in self.spec if c.flex and not c.takes_rest]
        rest = [c for c in self.spec if c.flex and c.takes_rest]
        rest_min = sum(c.min_width for c in rest)
        flex_need = sum(natural[c.key] for c in main) + rest_min
        spare = max(0, room - sum(capped.values()) - flex_need)
        grown = dict(capped)
        for column in self.spec:
            if column.max_width and not column.width and not column.flex:
                more = min(spare, natural[column.key] - capped[column.key])
                grown[column.key], spare = capped[column.key] + more, spare - more
        left = room - sum(grown.values())
        flex = max(
            FLEX_MIN, min(sum(natural[c.key] for c in main), left - rest_min) if rest else left
        )
        widths = {**grown, **{c.key: flex for c in main}}
        return {**widths, **{c.key: max(c.min_width, left - flex) for c in rest}}

    @staticmethod
    def _width_of(shown: RenderableType) -> int:
        return shown.cell_len if isinstance(shown, Text) else len(str(shown))

    def _shown(self, shown: RenderableType, width: int) -> RenderableType:
        if self._width_of(shown) <= width:
            return shown
        text = shown.copy() if isinstance(shown, Text) else Text(str(shown))
        text.truncate(width, overflow="ellipsis")
        return text

    def _redraw(self) -> None:
        current = (
            self.coordinate_to_cell_key(self.cursor_coordinate).row_key.value
            if self.row_count
            else None
        )
        widths = self._widths()
        # clear() scrolls to the top: back to where it was, to a row a mark wants on top, or
        # where an earlier redraw not scrolled back yet wanted to go
        scrolled = self.scroll_y if self._scroll_wanted is None else self._scroll_wanted
        self._scroll_wanted = scrolled
        self.clear(columns=True)
        # every width explicit: DataTable measures auto widths only when idle, and rows
        # drawn before that stayed cached at their header's width
        for column in self.spec:
            self.add_column(
                self._header(column),
                key=column.key,
                width=widths[column.key],
            )
        for key in self.shown_keys:
            cells = self.rows_data[key]
            self.add_row(
                *(self._shown(cells.get(c.key, EMPTY_CELL)[1], widths[c.key]) for c in self.spec),
                key=key,
            )
        if current in (shown := self.shown_keys):
            self.move_cursor(row=shown.index(current), scroll=False)
        self.call_after_refresh(self._scroll_back, scrolled)

    def on_resize(self, _event: events.Resize) -> None:
        self._redraw()  # the flexible column follows the width

    def _get_row_style(self, row_index: int, base_style: Style) -> Style:
        """The zebra stripes, a mark (blinking) or the row's tint - across the whole row, cell
        padding too; a tint is lighter on odd rows, like the stripes, with `TINT_FONTS`"""
        style = super()._get_row_style(row_index, base_style)
        rows = self.ordered_rows
        key = str(rows[row_index].key.value) if 0 <= row_index < len(rows) else ""
        if key in self.marked and (mark := self._mark_style()).bgcolor:
            return style + mark
        if not (tint := self.tints.get(key)):
            return style
        colour = TextualColor.parse(tint)
        return (
            style
            + Style(
                bgcolor=(colour.lighten(ZEBRA_LIGHTEN) if row_index % 2 else colour).rich_color,
            )
            + TINT_FONTS.get(tint, Style())
        )

    def tip_at(self, row: int, column: int) -> str | Text:
        """The tooltip of the cell at @row / @column: its own, else the full text of one cut"""
        if row == -1 and 0 <= column < len(self.spec):  # the header
            return self.spec[column].tip
        if not 0 <= row < self.row_count or not 0 <= column < len(self.spec):
            return ""
        spec = self.spec[column]
        _, shown, tip = self.rows_data[
            str(self.coordinate_to_cell_key(Coordinate(row, 0)).row_key.value)
        ].get(spec.key, EMPTY_CELL)
        full = shown.plain if isinstance(shown, Text) else str(shown)
        cut = self._width_of(shown) > self._widths()[spec.key]
        return tip or (full if cut else "")

    def on_mouse_move(self, event: events.MouseMove) -> None:
        meta = event.style.meta
        row, column = meta.get("row"), meta.get("column")
        if not (isinstance(row, int) and isinstance(column, int)):
            self._tip_cell, self.tooltip = None, None
        elif self._tip_cell != (row, column):  # setting it again moves it to the pointer
            self._tip_cell, tip = (row, column), self.tip_at(row, column)
            # no markup: commit messages have brackets
            self.tooltip = (tip if isinstance(tip, Text) else Text(tip)) if tip else None

    def unmark(self) -> None:
        """The marks go: a row selected by hand"""
        if self.marked:
            self.mark(())

    def on_click(self, event: events.Click) -> None:
        row, column = event.style.meta.get("row"), event.style.meta.get("column")
        if isinstance(row, int) and isinstance(column, int) and 0 <= row < self.row_count:
            self.unmark()
            key = self.coordinate_to_cell_key(Coordinate(row, 0)).row_key.value
            self.post_message(
                self.CellClicked(
                    self, str(key), self.spec[column].key, event.button, ctrl=event.ctrl
                )
            )

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._ctrl = event.ctrl  # the header click that follows chains or not

    def on_key(self, event: events.Key) -> None:
        self._ctrl = False  # Enter selects without a click
        if event.key in SELECTING_KEYS:
            self.unmark()

    @property
    def ctrl_clicked(self) -> bool:
        """The last selection came from a Ctrl+click (which opens a link)"""
        return self._ctrl

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        event.stop()
        column = next(c for c in self.spec if c.key == event.column_key.value)
        if not column.sortable:
            return
        self.chain = chained(
            self.chain, column.key, add=self._ctrl, descending_first=column.descending_first
        )
        self._redraw()
        self.post_message(self.SortChanged(self))


GERRIT_COLUMNS = (
    Column(
        "urgency",
        "urg",
        descending_first=True,
        width=URGENCY_WIDTH,
        tip="Urgency: someone waits for your review 90; yours open 20, plus a vote against 30,"
        " CI failed, unresolved comments or a merge conflict 20 each, at most 89; private 5,"
        " closed 0",
    ),
    Column(
        "change",
        "change",
        width=6,
        tip="The row's background: yellow-ish, in bold yellow, when someone waits for you"
        " (whatever else is wrong with it); else red-ish when its CV failed, a vote is against"
        " it, it has a merge conflict or unresolved comments; green-ish when it is ok to submit"
        " (its parents too). The number shares a colour with the rest of its relation chain,"
        " blue when it stands alone",
    ),
    Column(
        "commit",
        "commit",
        width=SHORT_SHA + 3,
        sortable=False,
        tip="The latest patch set's commit; a right click copies all of it",
    ),
    Column(
        "ticket", "ticket id", width=TICKET_WIDTH, tip="The Jira tickets the commit message names"
    ),
    Column("subject", "subject", flex=True),
    Column("repo", "repo", width=20, tip="Project and target branch"),
    Column("attention", "⚑", descending_first=True, width=2, tip="You are in its attention set"),
    Column(
        "state",
        "state",
        width=7,
        tip="new, WIP, merged or abandoned; red when something no other column shows keeps"
        " it from being submitted (WIP, AI-Review, a parent change?), hover for what",
    ),
    Column(
        "review",
        "CR",
        descending_first=True,
        width=2,
        tip="Code-Review: the weightiest vote (+2, +1, -1, -2), a red -- when none is enough",
    ),
    Column(
        "ci",
        "CV",
        descending_first=True,
        width=2,
        tip="Change validation (Verified): ✓ passed, ✗ failed (it blocks), a red -- when missing",
    ),
    Column(
        "owners",
        "CO",
        descending_first=True,
        width=2,
        tip="Code owners: ✓ approved, a red -- when an approval is missing; empty where no code"
        " owners apply",
    ),
    Column(
        "conflict",
        "MC",
        descending_first=True,
        width=2,
        tip="Merge conflict: a bold red ! when the change does not merge into its branch",
    ),
    Column("unresolved", "💬", descending_first=True, width=2, tip="Unresolved comments"),
    Column("owner", "owner", width=10, tip="Who owns the change"),
    Column("reviewers", "reviewers", max_width=25),
    Column(
        "updated",
        "upd",
        descending_first=True,
        width=5,
        right=True,
        tip="Time since its last update",
    ),
    Column(
        "news",
        "news",
        descending_first=True,
        max_width=20,
        min_width=11,
        tip="What happened since you last selected or clicked it",
    ),
)
GERRIT_SORT: SortChain = [("urgency", True), ("news", True), ("updated", True)]
JIRA_COLUMNS = (
    Column(
        "urgency",
        "urg",
        descending_first=True,
        width=URGENCY_WIDTH,
        tip="Urgency 0..98: a band by assignee (yours 66, unassigned 33, someone else's 0)"
        " plus up to 32 for priority, type, age, time untouched and someone else commenting"
        " last; a third of that while it waits for the customer. A value's tooltip has its"
        " sum.",
    ),
    Column("key", "ticket id", width=TICKET_WIDTH),
    Column("type", "type", width=8),
    Column("priority", "prio", descending_first=True, width=8),
    Column("status", "status", max_width=12),
    Column(
        "why",
        "why",
        tip="The enabled ticket filters that list it, one letter each (the filter's first),"
        " · where one does not. A value's tooltip names them.",
    ),
    Column(
        "summary",
        "summary (right click to export)",
        flex=True,
        tip="Export (right click, or 'x' for the ticket under the cursor, after a yes): the"
        " ticket's text as content.md plus its attachments into ./<ticket id>/ in the current"
        " directory",
    ),
    Column(
        "components",
        "component",
        max_width=16,
        tip="The ticket's Jira components (field Component/s), not the code-ownership"
        " components the filters match against",
    ),
    Column("assignee", "assignee", max_width=14),
    Column("created", "created", descending_first=True),
    Column("updated", "upd", descending_first=True),
    Column("comment", "last comment", flex=True, min_width=20, takes_rest=True),
)
JIRA_SORT: SortChain = [("urgency", True)]
REVIEW_RANK = {"OK": 2, "REJECT": -2}  # Code-Review submit record status -> sort value
CI_RANK = {"OK": 1, "REJECT": -1}  # Verified submit record status -> sort value


def plain(shown: RenderableType | str) -> str:
    """@shown without styles"""
    return shown.plain if isinstance(shown, Text) else str(shown)


def matches(cells: Mapping[str, Cell], query: str, columns: Sequence[str]) -> bool:
    """Whether every word of @query is in @columns of a row (sort value, text or tooltip),
    ignoring case

    >>> cells = {"key": cell(("CMK", 1), "CMK-1"), "summary": cell("s", Text("Fix it"), "more")}
    >>> [matches(cells, query, ["key", "summary"]) for query in ("", "cmk-1 FIX", "more", "no")]
    [True, True, True, False]
    >>> matches(cells, "fix", ["key"])
    False
    """
    haystack = " ".join(
        f"{value} {plain(shown)} {plain(tip)}"
        for column in columns
        for value, shown, tip in (cells.get(column, EMPTY_CELL),)
    ).lower()
    return all(word in haystack for word in query.lower().split())


def ticket_links(keys: Sequence[str]) -> Text:
    """@keys, each a link to its Jira ticket, coloured by project like the tickets table's
    (but not bold)"""
    return Text(" ").join(
        Text(
            key,
            style=f"{PROJECT_STYLE.get(key.split('-')[0], '')} link {JIRA_URL}/browse/{key}",
        )
        for key in keys
    )


def short_name(name: str) -> str:
    """A person's name as short as it stays recognisable
    >>> short_name("Frans Fürst"), short_name("Jenkins"), short_name("Anna Maria von Bergen")
    ('Frans F.', 'Jenkins', 'Anna M.')
    """
    first, *rest = name.split()
    return f"{first} {rest[0][0]}." if rest else first


def cut_tip(text: str, short: str) -> str:
    """@text as the tooltip of @short where that cuts it, not where it only lower-cases it
    >>> cut_tip("Critical", "crit"), cut_tip("Bug", "bug")
    ('Critical', '')
    """
    return "" if short.casefold() == text.casefold() else text


# muted colours telling values apart (repos, states, people), never shouting
HUES = ("#9fb4cc", "#a9c4a0", "#cbb58e", "#b9a5cc", "#90c2c0", "#cca3ac", "#b3bdcc", "#c2c99c")


def hue(value: str) -> str:
    """One of `HUES` for @value, the same in every run

    >>> hue("cmk-werk-zeug/main") == hue("cmk-werk-zeug/main") in HUES
    True
    """
    return HUES[zlib.crc32(value.encode()) % len(HUES)]


def shortened(text: str, short: str, style: str = "") -> Cell:
    """A cell showing @short, the full @text on hover where @short cuts it"""
    return cell(text, Text(short, style=style), cut_tip(text, short))


def change_row(
    change: GerritChange,
    state: ChangeState,
    news: Sequence[str],
    names: tuple[str, str],
    url: str,
    *,
    now: datetime,
    colour: str = "",
) -> dict[str, Cell]:
    """The cells of one Gerrit change: @names are its owner's and its reviewers', @colour
    its relation chain's"""
    updated_days = (now - change.updated.astimezone(UTC)).total_seconds() / 86400
    status = "WIP" if state.wip and state.status == "NEW" else state.status.lower()
    owner, reviewers = names
    needs = dict(state.requirements)
    blocking = missing(state)
    unshown = [  # what no other column shows in red: WIP, AI-Review, a parent change?
        why
        for why in blocking
        if why.partition(" (")[0] not in SHOWN
        and "unresolved comment" not in why
        and why != "a merge conflict"
    ]
    comments, checks = f"link {url}?tab=comments", f"link {url}?tab=checks"
    return {
        "urgency": urgency_cell(*change_urgency(state)),
        "news": cell(
            len(news),
            Text(
                ", ".join(news),
                style=f"bold black on yellow {comments if 'comment' in str(news) else f'link {url}'}"
                if news
                else "",
            ),
        ),
        "change": cell(
            change.number,
            Text(
                str(change.number),
                style=f"bold {colour or 'deep_sky_blue3'} link {url}",
            ),
        ),
        "commit": cell(
            sha := change.current_revision or "",
            Text(f"{sha[:SHORT_SHA]}..." if sha else "", style="dim"),
            sha,
        ),
        "ticket": cell(" ".join(keys := sorted(change_tickets(change))), ticket_links(keys)),
        "repo": cell(
            repo := f"{change.project}/{change.branch}",
            Text(repo, style=hue(repo)),
        ),
        "attention": cell(
            state.attention,
            Text("⚑" if state.attention else "", style="bold yellow"),
        ),
        "state": cell(
            status,
            Text(
                status,
                style="red"
                if unshown
                else {"merged": "bold magenta", "abandoned": "grey50"}.get(status, hue(status)),
            ),
            "missing: " + ", ".join(blocking) if blocking else "",
        ),
        "review": cell(
            REVIEW_RANK.get(state.review, 0),
            Text(
                state.vote or ("--" if needs.get("Code-Review") == "UNSATISFIED" else ""),
                style={"+2": "green", "-2": "bold red", "-1": "bold red"}.get(state.vote, "red")
                + (f" link {url}" if state.vote else ""),  # a missing vote: nothing to see
            ),
        ),
        "ci": cell(
            CI_RANK.get(state.ci, 0),
            Text(
                {"OK": "✓", "REJECT": "✗"}.get(
                    state.ci, "--" if needs.get("Verified") == "UNSATISFIED" else ""
                ),
                style={"OK": f"green {checks}", "REJECT": f"bold red {checks}"}.get(
                    state.ci, "red"
                ),
            ),
        ),
        "owners": cell(
            needs.get("Code-Owners", ""),
            Text(
                {"SATISFIED": "✓", "UNSATISFIED": "--"}.get(needs.get("Code-Owners", ""), ""),
                style=f"green link {url}" if needs.get("Code-Owners") == "SATISFIED" else "red",
            ),
        ),
        "conflict": cell(state.conflict, Text("!" if state.conflict else "", style="bold red")),
        "unresolved": cell(
            state.unresolved,
            Text(str(state.unresolved) if state.unresolved else "", style=f"bold red {comments}"),
        ),
        "owner": cell(
            owner,
            Text(short_name(owner)),
            cut_tip(owner, short_name(owner)),
        ),
        "subject": cell(
            change.subject,
            Text(
                change.subject,
                style=f"italic link {url}",
            ),
            titled(commit_message(change)),
        ),
        "reviewers": cell(
            reviewers,
            shown := Text(", ").join(
                Text(short_name(name), style=hue(name))
                for name in (reviewers.split(", ") if reviewers else ())
            ),
            cut_tip(reviewers, shown.plain),
        ),
        "updated": cell(change.updated, Text(age(updated_days), style="grey62", justify="right")),
    }


def ticket_row(
    issue: Mapping[str, object], me: str, now: datetime, reasons: tuple[str, Sequence[str]]
) -> dict[str, Cell]:
    """The cells of one Jira @issue as returned by `JiraClient.fetch_issues`; @reasons are
    its reason slots and the filters they stand for"""
    index = urgency(issue, me, now)
    key = str(issue["key"])
    project, _, number = key.partition("-")
    priority, issuetype, status = (str(issue.get(k)) for k in ("priority", "issuetype", "status"))
    assignee = "unassigned" if issue.get("assignee_name") is None else str(issue["assignee"])
    components = ", ".join(cast("Sequence[str]", issue.get("components") or []))
    created, updated = days_since(issue["created"], now), days_since(issue["updated"], now)
    return {
        "why": cell(
            reasons[0],
            Text.from_markup(reason_markup(reasons[0])),
            reasons_explained(*reasons),
        ),
        "urgency": urgency_cell(index, urgency_explained(issue, me, now)),
        "key": cell(
            (project, int(number) if number.isdigit() else 0),
            Text(key, style=f"{PROJECT_STYLE.get(project, '')} link {JIRA_URL}/browse/{key}"),
        ),
        "type": cell(issuetype, Text(issuetype, style=TYPE_STYLE.get(issuetype, "white"))),
        "priority": cell(
            PRIORITY_WEIGHT.get(priority, 12),
            Text(priority, style=PRIORITY_STYLE.get(priority, "white")),
        ),
        "summary": cell(str(issue["summary"]), Text(str(issue["summary"]), style="italic")),
        "components": cell(components, Text(components, style="steel_blue1")),
        "assignee": shortened(
            assignee,
            "-" if issue.get("assignee_name") is None else short_name(assignee),
            "bold"
            if issue.get("assignee_name") == me
            else "dim"
            if issue.get("assignee_name") is None
            else "cyan",
        ),
        "created": cell(
            -created,
            Text(age(created), style="grey62", justify="right"),
            str(issue["created"])[:16],
        ),
        "updated": cell(
            -updated,
            Text(age(updated), style="grey62", justify="right"),
            str(issue["updated"])[:16],
        ),
        "status": cell(status, Text(status, style="magenta")),
        "comment": comment_cell(key, cast("Mapping[str, str] | None", issue.get("last_comment"))),
    }


def comment_cell(key: str, comment: Mapping[str, str] | None) -> Cell:
    r"""`Name: text` in one line, a link to that comment of ticket @key, sorted by its time;
    the full text on hover

    >>> sort, shown, tip = comment_cell("CMK-1", {"author": "Frans Fürst", "body": "a\r\nb",
    ...                                           "created": "2026-11-12", "id": "7"})
    >>> sort, str(shown), str(tip), shown.style
    ('2026-11-12', 'Frans F.: a b', 'Frans Fürst\na\nb', '#f5f5dc link https://jira.lan.tribe29.com/browse/CMK-1?focusedCommentId=7#comment-7')
    """
    if comment is None:
        return cell("", "")
    body = comment["body"].replace("\r\n", "\n").strip()
    return cell(
        comment["created"],
        Text.assemble(
            f"{short_name(comment['author'])}: ",
            (" ".join(body.split()), "italic"),
            style=f"{COMMENT_COLOUR} link {JIRA_URL}/browse/{key}?focusedCommentId={comment['id']}"
            f"#comment-{comment['id']}",
        ),
        Text.assemble((comment["author"], "bold"), "\n", body),
    )


def load_filter(path: Path) -> FilterNode:
    """The filter tree from @path, which gets created from `DEFAULT_FILTER` if missing"""
    if not path.exists():
        save_filter(path, deepcopy(dict(DEFAULT_FILTER)))
    try:
        tree = (yaml.safe_load(path.read_text()) or {}).get("filter")
    except (yaml.YAMLError, AttributeError) as exc:
        raise FilterError(f"{path}: {exc}") from exc
    if errors := filter_errors(tree, "filter"):
        raise FilterError(f"{path}:\n  " + "\n  ".join(errors))
    return cast("FilterNode", tree)


def save_filter(path: Path, tree: Mapping[str, Any]) -> None:
    """Writes filter @tree to @path (comments in an existing file get lost)"""
    save_section(path, "filter", tree)


def is_enabled(node: Mapping[str, Any]) -> bool:
    """Whether filter @node is checked - nodes are by default"""
    return bool(node.get("enabled", True))


def filled(jql: str, values: Mapping[str, Sequence[str]]) -> str | None:
    """@jql with its placeholders replaced by quoted @values, None if any of them is unknown
    or empty (`component in ()` is no valid JQL)

    >>> filled("component in ({owned})", {"owned": ["Agent Bakery", "BI"]})
    'component in ("Agent Bakery", "BI")'
    >>> print(filled("component in ({owned})", {"owned": []}))
    None
    >>> filled("assignee = currentUser()", {})
    'assignee = currentUser()'
    """
    names = {name for _, name, _, _ in Formatter().parse(jql) if name}
    return (
        jql.format_map({name: ", ".join(f'"{v}"' for v in values[name]) for name in names})
        if all(values.get(name) for name in names)
        else None
    )


def joined(operator: str, parts: Sequence[str]) -> str:
    """@parts combined with @operator, each in parentheses if there is more than one"""
    return parts[0] if len(parts) == 1 else f" {operator} ".join(f"({p})" for p in parts)


def node_jql(node: Mapping[str, Any], values: Mapping[str, Sequence[str]]) -> str | None:
    """The JQL for filter @node: its own `jql` AND every enabled common query AND (any enabled
    child). None if it can't match anything (disabled, all children disabled, a common query
    without values).

    >>> tree = {
    ...     "common-queries": {"open": {"jql": "resolution is EMPTY"}},
    ...     "children": {
    ...         "owner-of": {"jql": "component in ({owned})"},
    ...         "assigned-to": {"jql": "assignee = currentUser()"},
    ...     },
    ... }
    >>> node_jql(tree, {"owned": ["BI"]})
    '(resolution is EMPTY) AND ((component in ("BI")) OR (assignee = currentUser()))'
    >>> node_jql(tree, {})
    '(resolution is EMPTY) AND (assignee = currentUser())'
    >>> tree["common-queries"]["open"]["enabled"] = False
    >>> node_jql(tree, {})
    'assignee = currentUser()'
    >>> tree["children"]["assigned-to"]["enabled"] = False
    >>> print(node_jql(tree, {}))
    None
    """
    common = [
        filled(child["jql"], values) if "jql" in child else node_jql(child, values)
        for child in (node.get("common-queries") or {}).values()
        if is_enabled(child)
    ]
    children = [
        jql
        for child in (node.get("children") or {}).values()
        if is_enabled(child) and (jql := node_jql(child, values))
    ]
    parts = [
        *([filled(node["jql"], values)] if "jql" in node else []),
        *common,
        *([joined("OR", children)] if children else []),
    ]
    return (
        None
        if not is_enabled(node)
        or not parts
        or None in parts
        or (bool(node.get("children")) and not children)
        else joined("AND", cast("Sequence[str]", parts))
    )


def reason_queries(
    tree: Mapping[str, Any], values: Mapping[str, Sequence[str]]
) -> Mapping[str, str]:
    """The JQL per enabled top-level child of filter @tree (with the root's own query and
    common queries), telling why a ticket is listed; children that can't match are left out

    >>> tree = {
    ...     "common-queries": {"open": {"jql": "resolution is EMPTY"}},
    ...     "children": {
    ...         "owner-of": {"jql": "component in ({owned})"},
    ...         "member-of": {"jql": "component in ({member_of})"},
    ...         "assigned-to": {"jql": "assignee = currentUser()", "enabled": False},
    ...     },
    ... }
    >>> reason_queries(tree, {"owned": ["BI"]})
    {'owner-of': '(resolution is EMPTY) AND (component in ("BI"))'}
    """
    return {
        name: jql
        for name, child in (tree.get("children") or {}).items()
        if is_enabled(child) and (jql := node_jql({**tree, "children": {name: child}}, values))
    }


def reasons_by_key(names: Sequence[str], hits: Sequence[set[str]]) -> Mapping[str, str]:
    """One slot per filter name in @names per ticket key in @hits: the name's first letter
    if the ticket matched that filter, '·' otherwise

    >>> reasons_by_key(["owner-of", "member-of"], [{"A"}, {"A", "B"}])
    {'A': 'om', 'B': '·m'}
    """
    return {
        key: "".join(
            name[0] if key in found else "·" for name, found in zip(names, hits, strict=True)
        )
        for key in sorted(set().union(*hits))
    }


async def fetch_reasons(
    jira_session: JiraClient, tree: Mapping[str, Any], values: Mapping[str, Sequence[str]]
) -> tuple[Sequence[str], Mapping[str, str]]:
    """The filters a reason slot stands for and the reasons per ticket key (see
    `reasons_by_key`)"""
    queries = reason_queries(tree, values)
    hits = await asyncio.gather(*(jira_session.fetch_keys(jql) for jql in queries.values()))
    return list(queries), reasons_by_key(list(queries), hits)


def reasons_explained(reasons: str, names: Sequence[str]) -> str:
    """The filters a ticket matches, for the 'why' tooltip

    >>> print(reasons_explained("o·", ["owner-of", "member-of"]))
    listed by: owner-of
    not by: member-of
    """
    hit = [name for slot, name in zip(reasons, names, strict=False) if slot != "·"]
    miss = [name for slot, name in zip(reasons, names, strict=False) if slot == "·"]
    return "\n".join(
        [
            *([f"listed by: {', '.join(hit)}"] if hit else []),
            *([f"not by: {', '.join(miss)}"] if miss else []),
        ]
    )


def reason_markup(reasons: str) -> str:
    """Markup for the reason slots of one ticket: letters bold, gaps dim"""
    return "".join("[grey42]·[/]" if slot == "·" else f"[bold cyan]{slot}[/]" for slot in reasons)


def component_lists(
    components: Sequence[Component], email: str | None
) -> Mapping[str, Sequence[str]]:
    """Placeholder values: names of the components @email leads or is a code owner of

    >>> def component(name, lead, members):
    ...     return Component.model_validate({
    ...         "component_id": name, "type": "Component", "members_required": 1,
    ...         "code_location": None, "external_code_location": None,
    ...         "component_owner_email": lead, "code_owners_email": members})
    >>> component_lists(
    ...     [component("bi", "me@x", []), component("agent_bakery", "you@x", ["Me@x"])], "me@x")
    {'owned': ['Bi'], 'member_of': ['Agent Bakery']}
    """
    me = (email or "").lower()
    return {
        "owned": sorted(c.name for c in components if c.component_owner_email.lower() == me),
        "member_of": sorted(
            c.name for c in components if me in {e.lower() for e in c.code_owners_email}
        ),
    }


async def fetch_component_lists(
    gerrit_client: GerritClient, project: str, branch: str
) -> Mapping[str, Sequence[str]]:
    """`component_lists` for the current Gerrit user, from (cached) code-owners data"""
    email = (await gerrit_client.current_account()).email
    async with RemoteGerritRepo(gerrit_client, project, branch, cache_mode="auto") as repo:
        components = await CodeOwnership(repo).all_components_info()
    return component_lists(list(components.values()), email)


def filter_label(name: str, node: Mapping[str, Any]) -> str:
    """Tree label markup for filter @node"""
    return f"{'☑' if is_enabled(node) else '☐'} {name}" + (
        f" [dim]{node['jql']}[/]" if "jql" in node else ""
    )


async def aselect_credentials(cli_args: Args, prompt: CredentialPrompt) -> tuple[str, str, str]:
    """Like `select_credentials`, but obtains missing credentials via the async @prompt
    (e.g. a TUI dialog) rather than a terminal prompt - see `cmk_dev_lib.credentials.credentials.aresolve_credentials`.
    """
    username, password = await aresolve_credentials(
        service="Gerrit",
        url=cli_args.gerrit_url,
        prompt=prompt,
        env_vars=gerrit_env_vars(cli_args),
        store=bool(cli_args.store_credentials),
        token_hint=f"{cli_args.gerrit_url}/settings/#HTTPCredentials",
    )
    return cli_args.gerrit_url, username, password


def parse_arguments(args: Sequence[str] | None) -> Args:
    """parse command line arguments and return argument object"""
    parser = argparse.ArgumentParser(description=__doc__)
    apply_common_logging_cli_args(parser)
    parser.set_defaults(log_level="INFO")  # trickkiste's WARNING would hide the app's own news
    apply_common_gerrit_cli_args(parser)
    parser.add_argument("--review-update-interval", type=int, default=120)
    parser.add_argument("--ticket-update-interval", type=int, default=120)
    parser.add_argument("--filter-file", type=Path, default=CONFIG_FILE)
    parser.add_argument("--demo", action="store_true")

    argcomplete.autocomplete(parser)  # must precede parse_args; enables shell completion
    return parser.parse_args(args)


class Cockpit(FramedApp, TuiBaseApp):
    """Dev dashboard TUI"""

    TOOL = "cmk-cockpit"
    FEEDBACK_WAYS = feedback_ways("cmk-cockpit", "packages/cmk-dev/incubator/cmk_cockpit.py")

    CSS = (
        HEADER_CSS
        + FEEDBACK_CSS
        + """
      Tree > .tree--guides {
        color: $success-darken-3;
      }
      Tree > .tree--guides-selected {
        text-style: none;
        color: $success-darken-1;
      }
      SortableTable {
          height: 1fr;
          border: round $accent;
          border-title-color: $text;
      }
      #filter-box, #filter-box > Contents {
          padding: 0;
          border-top: none;
      }
      #filter-tree {
          height: auto;
          max-height: 12;
      }
      /* 80 wide plus frame and padding; at most half the screen high, so it fits above or
         below the pointer: a tooltip under the pointer is taken away at once */
      Tooltip {
          max-width: 84;
          max-height: 45vh;
          border: round $accent;
          padding: 0 1;
      }
      #app_log {
          height: 8;
      }
      #log-box, #log-box > Contents {
          padding: 0;
          border-top: none;
      }
    """
    )

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("r", "update_reviews", "Update Reviews"),
        Binding("t", "update_tickets", "Update Tickets"),
        Binding("x", "export_ticket", "Export Ticket"),
        Binding("slash", "search", "Search"),
        Binding("escape", "end_search", "End search", show=False),
        Binding("down", "finding(1)", "Next finding", show=False, priority=True),
        Binding("up", "finding(-1)", "Previous finding", show=False, priority=True),
    ]
    # CONFIG_FILE = "cmk-cockpit.toml"

    def __init__(self, cli_args: Args, filter_tree: FilterNode) -> None:
        """Takes the parsed command line (see `parse_arguments`) and the ticket filter tree"""
        super().__init__(
            logger_show_funcname=False,
            logger_show_tid=True,
            logger_show_name=True,
            logger_max_lines=LOG_MAX_LINES,
        )
        # our own loggers are all "trickkiste.*": --log-level is theirs, other libraries
        # stay at WARNING unless ALL_DEBUG
        self.set_log_levels(
            ("trickkiste", cli_args.log_level),
            others_level="DEBUG" if cli_args.log_level == "ALL_DEBUG" else "WARNING",
        )

        sorting = load_section(cli_args.filter_file, "sorting")
        self.log_state = load_section(cli_args.filter_file, "log")
        self.changes_table = SortableTable(
            GERRIT_COLUMNS,
            sort_chain_from(
                sorting.get("gerrit"), [c.key for c in GERRIT_COLUMNS if c.sortable], GERRIT_SORT
            ),
            table_id="changes",
            search_columns=("change", "commit", "ticket", "subject", "owner", "reviewers"),
        )
        self.tickets_table = SortableTable(
            JIRA_COLUMNS,
            sort_chain_from(sorting.get("jira"), [c.key for c in JIRA_COLUMNS], JIRA_SORT),
            table_id="tickets",
            search_columns=("key", "summary", "status", "components", "assignee", "comment"),
        )
        self.filter_tree_widget: Tree[str] = Tree("filters", id="filter-tree")
        self.filter_tree_widget.show_root = False
        self.cli_args = cli_args
        self.filter_tree = filter_tree
        self.filter_nodes: dict[str, FilterNode] = {}
        self.component_lists: Mapping[str, Sequence[str]] | None = None
        self.jira_session: JiraClient | None = None
        self.jira_myself: Mapping[str, Any] | None = None
        self.offline: set[str] = set()  # "Gerrit", "Jira": the last look failed
        self.log_unfolded_offline = False  # unfolded by retry_later's warnings only
        self.network_alerts = 0  # retry_later's warnings whose LogAlert is still to come
        self.gerrit_me: int | None = None  # your Gerrit account id
        self.review_states: dict[str, ChangeState] = {}  # last look at each watched change
        # each change as it was when you last clicked it: its news are what changed since
        self.review_baseline: dict[str, ChangeState] = {}
        # news not notified yet: {change: (state before, state now, subject, URL)}
        self.news_spool: dict[str, tuple[ChangeState | None, ChangeState, str, str]] = {}
        self.news_timer: Timer | None = None
        self.gerrit_url = ""
        self.review_rows: dict[str, dict[str, Cell]] = {}  # the changes table's rows
        self.change_tickets: dict[str, frozenset[str]] = {}  # change -> the Jira keys it names
        self.ticket_count = 0  # NO_FILTER when no filter is enabled
        self.before_search: Widget | None = None  # focused when the search came up
        self.finding_table: SortableTable | None = None  # whose cursor Up/Down last moved
        self.ticket_under_cursor = ""  # whose changes are marked
        self.reviews_seen = False  # the first look sets the baseline: no news yet
        # chime.notify_exceptions()
        # chime.theme(cli_args.chime_theme)
        # notify2_init("Test")

        self.force_review_update = asyncio.Event()
        self.force_ticket_update = asyncio.Event()

    async def initialize(self) -> None:
        """UI entry point"""
        with_alerts()
        self.title = f"cmk-cockpit · {self.cli_args.project_name}@{self.cli_args.branch}"
        self.changes_table.border_title = self.changes_title()
        self.tickets_table.border_title = self.tickets_title()
        self.add_filter_nodes(self.filter_tree_widget.root, self.filter_tree, "filter")
        self.filter_tree_widget.root.expand()
        for table in (self.tickets_table, self.changes_table):
            table.loading = True  # a spinner until the first data

        self.maintain_review_tree()
        self.maintain_ticket_tree()

    # def cleanup(self) -> None:
    #    """Executed on shutdown - write config file containing job states"""
    #     with open(self.CONFIG_FILE, "w", encoding="utf-8") as config_file:
    #        json.dump(self.config, config_file, indent=4, sort_keys=True)

    @staticmethod
    def changes_title(count: int | str | None = None) -> str:
        """The changes table's title"""
        return (
            "[bold spring_green1]Gerrit changes[/]"
            + ("" if count is None else f" ({count})")
            + " [white]yours and waiting for you - select a row to dismiss its news,"
            " 'r' updates, Ctrl+click on a header adds a sort key[/]"
        )

    @staticmethod
    def tickets_title(count: int | str | None = None) -> str:
        """The tickets table's title"""
        return (
            "[bold spring_green1]Jira tickets[/]"
            + (
                ""
                if count is None
                else " (no filter enabled)"
                if count == NO_FILTER
                else f" ({count})"
            )
            + " [white]'t' updates, 'x' or a right click on a summary exports the ticket[/]"
        )

    def add_filter_nodes(self, parent: TreeNode[str], node: FilterNode, path: str) -> None:
        """Adds @node's common queries and children below @parent, recursively"""
        for key in ("common-queries", "children"):
            for name, child in (node.get(key) or {}).items():
                child_path = f"{path}/{key}/{name}"
                self.filter_nodes[child_path] = child
                self.add_filter_nodes(
                    parent.add(
                        filter_label(name, child),
                        data=child_path,
                        expand=True,
                        allow_expand=False,
                    ),
                    child,
                    child_path,
                )

    def on_tree_node_selected(self, event: Tree.NodeSelected[str]) -> None:
        """Toggles a selected filter node, persists the filter tree and updates the tickets"""
        if (path := event.node.data) not in self.filter_nodes:
            return
        node = self.filter_nodes[path]
        node["enabled"] = not is_enabled(node)
        event.node.set_label(filter_label(path.rsplit("/", 1)[-1], node))
        save_filter(self.cli_args.filter_file, self.filter_tree)
        self.force_ticket_update.set()

    @on(DataTable.RowSelected, "#changes")
    def change_selected(self, event: DataTable.RowSelected) -> None:
        """Enter on a change: it has been seen (not with Ctrl: that opens a link), its ticket
        comes into view"""
        if not self.changes_table.ctrl_clicked:
            self.change_seen(str(event.row_key.value))
        self.show_tickets_of(str(event.row_key.value))

    @on(SortableTable.CellClicked, "#changes")
    def change_clicked(self, event: SortableTable.CellClicked) -> None:
        """A click on a change: it has been seen (not with Ctrl: that opens a link), its ticket
        comes into view; a right click on its commit copies that"""
        if event.column == "commit" and event.button == RIGHT_BUTTON:
            self.copy_commit(event.row)
            return
        if not event.ctrl:
            self.change_seen(event.row)
        self.show_tickets_of(event.row)

    def copy_commit(self, change: str) -> None:
        """The commit of @change into the terminal's clipboard (OSC 52) and the desktop's"""
        copy_text(self, str(self.review_rows[change]["commit"][0]))

    def show_tickets_of(self, change: str) -> None:
        """Marks the tickets @change names and moves the ticket cursor onto the first shown;
        the changes stay unmarked: one was selected by hand"""
        keys = self.change_tickets.get(change, frozenset())
        self.changes_table.unmark()
        self.tickets_table.mark(keys)
        if shown := sorted(keys & set(self.tickets_table.shown_keys)):
            self.ticket_under_cursor = shown[0]  # the cursor landing there marks nothing
            self.tickets_table.move_cursor(row=self.tickets_table.get_row_index(shown[0]))
        elif keys:
            self.notify(f"{', '.join(sorted(keys))}: not among the tickets shown")

    @on(DataTable.RowHighlighted, "#tickets")
    def ticket_highlighted(self, _event: DataTable.RowHighlighted) -> None:
        """The cursor on a ticket marks the changes naming it - where it ends: a redraw (an
        update, a blink) reports the cursor again, passing the first row on its way"""
        self.call_after_refresh(self.cursor_ticket_marks)

    def cursor_ticket_marks(self) -> None:
        """The changes of the ticket under the cursor get marked, if it is another one"""
        table = self.tickets_table
        if table.row_count:
            self.mark_changes_of(
                str(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value)
            )

    def mark_changes_of(self, ticket: str) -> None:
        """The changes naming @ticket get marked, unless they are already"""
        if ticket != self.ticket_under_cursor:
            self.ticket_under_cursor = ticket
            self.changes_table.mark(
                change for change, keys in self.change_tickets.items() if ticket in keys
            )

    def change_seen(self, key: str) -> None:
        """Change @key has been seen: its news go"""
        if key in self.review_states and key in self.review_rows:
            self.review_baseline[key] = self.review_states[key]
            if self.review_rows[key]["news"][0]:  # the count of news: redraw only for some
                self.review_rows[key]["news"] = cell(0, Text(""))
                self.changes_table.set_rows(self.review_rows)

    @on(SortableTable.CellClicked, "#tickets")
    def ticket_clicked(self, event: SortableTable.CellClicked) -> None:
        """A right click on a ticket's summary exports it"""
        if event.column == "summary" and event.button == RIGHT_BUTTON:
            self.action_export_ticket(event.row)

    @on(SortableTable.SortChanged)
    def persist_sorting(self, _event: SortableTable.SortChanged) -> None:
        """Both tables' sort chains into the config file's `sorting:` section"""
        save_section(
            self.cli_args.filter_file,
            "sorting",
            {
                "gerrit": sort_chain_to(self.changes_table.chain),
                "jira": sort_chain_to(self.tickets_table.chain),
            },
        )

    def action_update_reviews(self) -> None:
        """Makes the review worker skip the rest of its wait, i.e. does a forced update"""
        log().info("force review update")
        self.force_review_update.set()

    def action_update_tickets(self) -> None:
        """Makes the ticket worker skip the rest of its wait, i.e. does a forced update"""
        log().info("force ticket update")
        self.force_ticket_update.set()

    def retitle(self) -> None:
        """Both tables' titles with their counts, "k of n" while a search hides rows"""

        def counted(table: SortableTable, count: int) -> int | str:
            return (
                f"{len(table.shown_keys)} of {count}" if table.search_text and count >= 0 else count
            )

        self.tickets_table.border_title = self.tickets_title(
            counted(self.tickets_table, self.ticket_count)
        )
        self.changes_table.border_title = self.changes_title(
            counted(self.changes_table, len(self.changes_table.rows_data))
        )

    def action_search(self) -> None:
        """'/': the search field shows up, focused; the widget focused before is kept"""
        search = self.query_one("#search", Input)
        if not search.display:
            self.before_search = self.focused
            search.display = True
        search.focus()

    @on(Input.Changed, "#search")
    def searched(self, event: Input.Changed) -> None:
        """Every keystroke filters both tables"""
        for table in (self.tickets_table, self.changes_table):
            table.search(event.value)
        self.retitle()

    def check_action(self, action: str, _parameters: tuple[object, ...]) -> bool | None:
        """Up/Down step through the findings only while searching, and only from the field
        or a table: the filter tree and dialogs keep their arrows"""
        search = self.query_one("#search", Input)
        return action != "finding" or (
            search.display and self.focused in (search, self.tickets_table, self.changes_table)
        )

    def action_finding(self, step: int) -> None:
        """Up/Down while searching: the next or previous row shown, from the tickets' last
        on to the changes' first and back; the focus stays on the field, or goes along from
        table to table"""
        tables = (self.tickets_table, self.changes_table)
        table = self.focused if self.focused in tables else self.finding_table
        found = [(t, row) for t in tables for row in range(len(t.shown_keys))]
        if not found:
            return
        position = (table, table.cursor_row) if isinstance(table, SortableTable) else None
        here = found.index(position) if position in found else (-1 if step > 0 else len(found))
        to, row = found[(here + step) % len(found)]
        to.move_cursor(row=row)
        self.finding_table = to
        if self.focused in tables:
            to.focus()

    def action_end_search(self) -> None:
        """Esc: the search goes, every row is back; the focus stays where it is (back where it
        was before '/' if it was on the field)"""
        search = self.query_one("#search", Input)
        if not search.display:
            return
        on_field = self.focused is search
        search.value = ""  # Input.Changed clears the tables' queries
        search.display = False
        self.finding_table = None
        if on_field and self.before_search is not None and self.before_search.is_attached:
            self.before_search.focus()

    def action_export_ticket(self, key: str | None = None) -> None:
        """Exports ticket @key, or the highlighted one, to the current directory"""
        table = self.tickets_table
        cursor = (
            str(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value)
            if table.row_count
            else None
        )
        if ticket := key or cursor:

            def confirmed(ok: bool | None) -> None:
                if ok:
                    self.export_ticket(ticket)

            self.push_screen(ConfirmScreen(f"Export {ticket} to {Path.cwd() / ticket}?"), confirmed)

    @work()
    async def export_ticket(self, key: str) -> None:
        """Worker running `export_ticket` for @key"""
        if not self.jira_session:
            # astrein: disable=logging-named-placeholder
            log().error("no Jira session yet - can't export %s", key)
            return
        # astrein: disable=logging-named-placeholder
        log().info("export %s", key)
        try:
            # astrein: disable=logging-named-placeholder
            log().info(
                "exported %s to %s", key, await export_ticket(self.jira_session, key, Path())
            )
        except (ClientError, TimeoutError, OSError) as exc:
            # astrein: disable=logging-named-placeholder
            log().error("export of %s failed: %s", key, exc)

    @staticmethod
    async def wait_for_next_update(forced: asyncio.Event, interval: int) -> None:
        """Waits @interval seconds, or returns immediately once @forced has been set"""
        with suppress(TimeoutError):
            async with asyncio.timeout(interval):
                await forced.wait()
        forced.clear()

    def compose(self) -> ComposeResult:
        """Set up the UI"""
        yield from tool_frame("cmk-cockpit", tool_version("cmk-dev-incubator"))
        search = Input(
            placeholder="search ticket ids, summaries, statuses, components, people, comments, changes,"
            " subjects - Esc ends it",
            id="search",
        )
        search.display = False
        yield search
        yield Collapsible(
            self.filter_tree_widget,
            title="Jira ticket filters (Enter or click toggles one)",
            collapsed=True,
            id="filter-box",
        )
        height = load_section(self.cli_args.filter_file, "tickets").get("height")
        if isinstance(height, int) and height >= Splitter.MIN:
            self.tickets_table.styles.height = height  # the changes take the rest
        yield self.tickets_table
        yield Splitter(self.tickets_table, before=True, widget_id="tables-split")
        yield self.changes_table
        collapsed = self.log_state.get("collapsed") is True
        if isinstance(height := self.log_state.get("height"), int) and height >= Splitter.MIN:
            self._richlog.styles.height = height
        yield from collapsible_log(
            self._richlog, title="Log", collapsed=collapsed, box_id="log-box", split_id="log-split"
        )

    @on(Collapsible.Toggled, "#log-box")
    def log_folded(self) -> None:
        """Folded or not, it is kept; folded, it is no longer ours to fold"""
        box = self.query_one("#log-box", Collapsible)
        self.log_unfolded_offline &= not box.collapsed
        self.persist_log_state()

    @on(LogAlert)
    def log_alerted(self, _event: LogAlert) -> None:
        """A warning or an error: the Log unfolds to show it, remembering whether only
        warnings about Gerrit or Jira being unreachable did that; any other keeps it open"""
        box = self.query_one("#log-box", Collapsible)
        network = self.network_alerts > 0
        self.network_alerts -= network
        self.log_unfolded_offline = network and (box.collapsed or self.log_unfolded_offline)
        box.collapsed = False

    def reached(self, what: str) -> None:
        """@what answered: once nothing is offline, a Log unfolded meanwhile folds again"""
        if what in self.offline:
            self.offline.discard(what)
            # astrein: disable=logging-named-placeholder
            log().info("%s: reachable again", what)
        if not self.offline and self.log_unfolded_offline:
            self.query_one("#log-box", Collapsible).collapsed = True

    @on(Splitter.Dragged, "#log-split")
    def persist_log_state(self) -> None:
        """The Log panel's fold and height into the config file's `log:` section"""
        height = self._richlog.styles.height
        save_section(
            self.cli_args.filter_file,
            "log",
            {
                "collapsed": self.query_one("#log-box", Collapsible).collapsed,
                **({"height": int(height.value)} if height and height.is_cells else {}),
            },
        )

    @on(Splitter.Dragged, "#tables-split")
    def persist_tickets_height(self) -> None:
        """The tickets table's dragged height into the config file's `tickets:` section"""
        if (height := self.tickets_table.styles.height) and height.is_cells:
            save_section(self.cli_args.filter_file, "tickets", {"height": int(height.value)})

    async def prompt_credentials(
        self,
        service: str,
        token_hint: str,
        store_default: bool,
    ) -> tuple[tuple[str, str], bool] | None:
        """Credential prompt (a `cmk_dev_lib.credentials.credentials.CredentialPrompt`) backed by a Textual modal,
        so we ask for missing credentials inside the TUI instead of on the terminal."""
        return await self.push_screen_wait(CredentialsDialog(service, token_hint, store_default))

    async def update_ticket_tree(self, jira_session: JiraClient) -> None:
        """One ticket tree update: the tickets matching the enabled filters"""
        jql = node_jql(self.filter_tree, self.component_lists or {})
        # astrein: disable=logging-named-placeholder
        log().info("ticket query: %s", jql)
        issues = await jira_session.fetch_issues(jql) if jql else []
        self.ticket_count = len(issues) if jql else NO_FILTER
        me = str((await self.jira_me(jira_session)).get("name"))
        names, reasons = await fetch_reasons(
            jira_session, self.filter_tree, self.component_lists or {}
        )
        now = datetime.now(UTC)
        self.tickets_table.set_rows(
            {
                str(i["key"]): ticket_row(
                    i, me, now, (reasons.get(str(i["key"]), "·" * len(names)), names)
                )
                for i in issues
            }
        )
        self.retitle()

    def no_data_yet(self, table: SortableTable, what: str, exc: object, *, final: bool) -> None:
        """While @table has had no data yet: a notification why (@what failed with @exc); with
        @final no more tries come, so the spinner goes"""
        if table.loading:
            self.notify(
                f"{exc}" + ("" if final else " - trying again"),
                title=f"{what}: no data yet",
                severity="error" if final else "warning",
            )
            table.loading = not final

    async def retry_later(self, table: SortableTable, what: str, exc: BaseException) -> None:
        """A look at @what failed with @exc: one warning line (no traceback: no connection is
        no bug), the startup notification, then a pause before the next try"""
        self.offline.add(what)
        self.network_alerts += 1
        # astrein: disable=logging-named-placeholder
        log().warning("%s: %s - trying again in %d s", what, trouble(exc), RETRY_SECONDS)
        self.no_data_yet(table, what, trouble(exc), final=False)
        await asyncio.sleep(RETRY_SECONDS)

    async def jira_me(self, jira_session: JiraClient) -> Mapping[str, Any]:
        """The Jira user of @jira_session, fetched once per session"""
        if self.jira_myself is None:
            self.jira_myself = await jira_session.myself()
        return self.jira_myself

    async def ensure_component_lists(self, gerrit_client: GerritClient) -> None:
        """Fetches the placeholder values once and triggers a ticket update with them"""
        if self.component_lists is not None:
            return
        try:
            self.component_lists = await fetch_component_lists(
                gerrit_client, self.cli_args.project_name, self.cli_args.branch
            )
        except ClientError as exc:
            # astrein: disable=logging-named-placeholder
            log().error("could not fetch code-owners data: %s", exc)
            return
        # astrein: disable=logging-named-placeholder
        log().info("component placeholders: %s", str(self.component_lists))
        self.force_ticket_update.set()

    @staticmethod
    async def conflicts(gerrit_session: GerritClient, change: GerritChange) -> bool:
        """Open @change does not merge into its branch (a request of its own: Gerrit's query
        answers leave `mergeable` out); False when Gerrit can't say"""
        if change.status != "NEW":
            return False
        try:
            return not await gerrit_session.mergeable(change.number)
        except ClientResponseError as exc:
            # astrein: disable=logging-named-placeholder
            log().warning("mergeable %s: %s", change.number, exc)
            return False

    async def update_review_tree(self, gerrit_session: GerritClient) -> None:
        """One review tree update: your changes and those waiting for you (`REVIEW_QUERY`),
        tagged with what they are, marked and notified with what happened since the last look

        People (each takes a user, an email, or self):
        - owner:, author:, committer:
        - reviewer: — explicit reviewer (the one that bit you: needs a real vote/assignment)
        - attention: — in the change's attention set ("waiting on this person")
        - cc:, assignee: (assignee deprecated in newer versions in favor of attention set)
        - reviewedby:, commentby:, from: (owner OR commenter)

        State / lifecycle:
        - status:open|merged|abandoned|new|reviewed, plus shortcuts is:open, is:merged, is:wip, is:private, is:submittable, is:reviewer, is:owner, is:attention, is:starred, is:watched

        Location / content:
        - project:, repo:, branch:, ref:, topic:, intopic:
        - file:, path:, extension:, directory:
        - message: (commit message), comment:, hashtag:, change: (Change-Id or number), commit:, tr:/bug: (tracker id)

        Votes / labels:
        - label:Code-Review=+2, label:Verified=-1, label:Code-Review=+2,user=self, label:Code-Review<=-1

        Time / size:
        - age:7d, before:, after:, mergedbefore:, mergedafter:
        - added:, deleted:, delta:/size:
        """
        log().debug("update_review_tree")
        # query = {
        #     # "reviewer": "self",
        #     # "-owner": "self",
        #     "owner": "self",
        #     # "status": "open",
        #     # "status": "closed",
        # }

        if self.gerrit_me is None:
            self.gerrit_me = (await gerrit_session.current_account()).account_id
        first_look = not self.reviews_seen
        self.gerrit_url = gerrit_session.url
        rows: dict[str, dict[str, Cell]] = {}
        now = datetime.now(UTC)
        tickets: dict[str, frozenset[str]] = {}
        # change, owner, reviewers, merge conflict
        fetched: list[tuple[GerritChange, str, str, bool]] = []
        async for change in gerrit_session.fetch_changes(REVIEW_QUERY, REVIEW_OPTIONS):
            # astrein: disable=logging-named-placeholder
            log().debug("%s", change)
            try:
                # TODO(frans): we might get this
                # ClientResponseError: 401, message='Unauthorized',
                # url='https://review.lan.tribe29.com/a/changes/?q=reviewer:self+-owner:self+status:open&start=0'
                owner = await gerrit_session.get_account(change.owner)
                reviewers = await gerrit_session.change_reviewers(change)
                fetched.append(
                    (
                        change,
                        owner.name,
                        ", ".join(r.name for r in reviewers if r.name not in HIDDEN_REVIEWERS),
                        await self.conflicts(gerrit_session, change),
                    )
                )
            except ClientResponseError as exc:
                # astrein: disable=logging-named-placeholder
                log().error("%s", exc)
        me = self.gerrit_me
        states = {
            # a conflict outranks "only Medium-Chain-Verified missing": no submit then
            str(change.number): (state := change_state(change, me))._replace(
                conflict=conflict, submittable=state.submittable and not conflict
            )
            for change, _, _, conflict in fetched
        }
        change_of = {change.current_revision: str(change.number) for change, *_ in fetched}
        chains = {
            key: lineage(key, parents)
            for parents in [
                {str(c.number): change_of.get(parent_commit(c), "") for c, *_ in fetched}
            ]
            for key in states
        }
        # ok to submit only with every parent too: a submit takes them along
        ready = {key for key, chain in chains.items() if all(states[k].submittable for k in chain)}
        bottoms = Counter(chain[-1] for chain in chains.values())
        colours = {key: hue(chain[-1]) for key, chain in chains.items() if bottoms[chain[-1]] > 1}
        for change, owner_name, reviewer_names, _ in fetched:
            key = str(change.number)
            url = f"{gerrit_session.url}/c/{change.project}/+/{change.number}"
            state = states[key]._replace(submittable=key in ready)
            before = self.review_states.get(key)
            # a change new since the first look: all it does is news, wanting you too
            self.review_baseline.setdefault(
                key, state if first_look else state._replace(attention=False)
            )
            if not first_look and change_news(before, state):
                self.spool_news(key, before, state, change.subject, url)
            self.review_states[key] = state
            tickets[key] = change_tickets(change)
            rows[key] = change_row(
                change,
                state,
                change_news(self.review_baseline[key], state),
                (owner_name, reviewer_names),
                url,
                now=now,
                colour=colours.get(key, ""),
            )
        self.reviews_seen = True  # only after a complete look: a failed one sets no baseline

        self.review_rows = rows
        self.change_tickets = tickets
        self.changes_table.tints = {
            key: tint
            for key, chain in chains.items()
            if (
                tint := next(
                    (
                        colour
                        for applies, colour in (
                            (waits_for_me(states[key]), WAITING_BACKGROUND),
                            (failed(states[key]), FAILED_BACKGROUND),
                            (key in ready, READY_BACKGROUND),
                        )
                        if applies
                    ),
                    "",
                )
            )
        }
        self.changes_table.set_rows(rows)
        self.retitle()

    def spool_news(
        self, key: str, before: ChangeState | None, state: ChangeState, subject: str, url: str
    ) -> None:
        """Collects news on change @key; each one restarts the wait for a quiet moment"""
        since = self.news_spool[key][0] if key in self.news_spool else before
        self.news_spool[key] = since, state, subject, url
        if self.news_timer is not None:
            self.news_timer.stop()
        self.news_timer = self.set_timer(NEWS_QUIET, self.flush_news)

    def flush_news(self) -> None:
        """What the spool collected as one notification - only what is still news"""
        items = [
            (key, happened, subject, url)
            for key, (since, state, subject, url) in self.news_spool.items()
            if (happened := change_news(since, state))
        ]
        self.news_spool.clear()
        if items:
            show_notification(*news_digest(items, self.gerrit_url))

    @work(exit_on_error=True)
    async def maintain_review_tree(self) -> None:
        """Busy worker task continuously updating the review tree"""
        try:
            gerrit_url, username, password = await aselect_credentials(
                self.cli_args, self.prompt_credentials
            )
        except CredentialsError as exc:
            # astrein: disable=logging-named-placeholder
            log().error("%s", exc)
            self.no_data_yet(self.changes_table, "Gerrit", exc, final=True)
            return

        # astrein: disable=logging-named-placeholder
        log().info("authenticate on %s using username=%s", gerrit_url, username)
        while True:
            try:
                async with GerritClient(gerrit_url, username, password) as gerrit_client:
                    while True:
                        await self.ensure_component_lists(gerrit_client)
                        try:
                            await self.update_review_tree(gerrit_client)
                        except NETWORK_ERRORS as exc:
                            await self.retry_later(self.changes_table, "Gerrit", exc)
                            continue
                        self.reached("Gerrit")

                        await self.wait_for_next_update(
                            self.force_review_update, self.cli_args.review_update_interval
                        )

            except NETWORK_ERRORS as exc:
                await self.retry_later(self.changes_table, "Gerrit", exc)

    @work()  # exit_on_error=True)
    async def maintain_ticket_tree(self) -> None:
        """Busy worker task continuously updating the ticket tree"""
        while True:
            try:
                token = await aselect_token(JIRA_URL, self.prompt_credentials)
                async with JiraClient(JIRA_URL, token) as jira_session:
                    self.jira_session = jira_session
                    self.jira_myself = None
                    while True:
                        try:
                            await self.update_ticket_tree(jira_session)
                        except NETWORK_ERRORS as exc:
                            await self.retry_later(self.tickets_table, "Jira", exc)
                            continue
                        self.reached("Jira")

                        await self.wait_for_next_update(
                            self.force_ticket_update, self.cli_args.ticket_update_interval
                        )

            except CredentialsError as exc:
                self.offline.discard("Jira")  # no more tries: not offline, just gone
                # astrein: disable=logging-named-placeholder
                log().error("%s", exc)
                self.no_data_yet(self.tickets_table, "Jira", exc, final=True)
                return
            except NETWORK_ERRORS as exc:
                await self.retry_later(self.tickets_table, "Jira", exc)


async def demo(cli_args: Args, filter_tree: FilterNode) -> None:
    """Prints the tickets matching the enabled filters, without the TUI"""
    console = Console()
    gerrit_url, username, password = select_credentials(cli_args)
    async with GerritClient(gerrit_url, username, password) as gerrit_client:
        values = await fetch_component_lists(gerrit_client, cli_args.project_name, cli_args.branch)
    console.print(values)
    if not (jql := node_jql(filter_tree, values)):
        console.print("no filter enabled")
        return
    console.print(jql)
    async with JiraClient(JIRA_URL, select_token(JIRA_URL)) as jira_session:
        me = str((await jira_session.myself()).get("name"))
        names, reasons = await fetch_reasons(jira_session, filter_tree, values)
        now = datetime.now(UTC)
        for issue in sorted(
            await jira_session.fetch_issues(jql), key=lambda i: -urgency(i, me, now)
        ):
            console.print(
                ticket_label(issue, me, now, reasons.get(str(issue["key"]), "·" * len(names)))
            )


def move_old_config() -> None:
    """Moves the config file cmk-devboard kept to where cmk-cockpit keeps it, if only the
    old one is there"""
    if OLD_CONFIG_FILE.exists() and not CONFIG_FILE.exists():
        OLD_CONFIG_FILE.rename(CONFIG_FILE)


def main(args: Sequence[str] | None = None) -> int:
    """Entry point - runs the TUI, or the non-interactive ticket dump with `--demo`"""
    move_old_config()
    cli_args = parse_arguments(args)
    try:
        filter_tree = load_filter(cli_args.filter_file)
    except FilterError as exc:
        print(f"cmk-cockpit: {exc}", file=sys.stderr)
        return 1
    if cli_args.demo:
        asyncio.run(demo(cli_args, filter_tree))
    else:
        Cockpit(cli_args, filter_tree).execute()

    return 0


if __name__ == "__main__":
    main()
