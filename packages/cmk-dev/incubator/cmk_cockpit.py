#!/usr/bin/env python3

"""Dev dashboard TUI showing open Gerrit reviews and Jira tickets

Tickets are selected by a checkable filter tree kept in `~/.config/cmk-devboard.yaml`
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
import shutil
import subprocess
import sys
from argparse import Namespace as Args
from collections.abc import (
    Mapping,
    MutableMapping,
    Sequence,
)
from contextlib import suppress
from copy import deepcopy
from datetime import UTC, datetime
from math import log2
from pathlib import Path
from string import Formatter
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple, cast
from urllib.parse import quote

import argcomplete
import yaml
from aiohttp import ClientConnectorError, ClientError, ClientResponseError
from rich.console import Console, RenderableType
from rich.markup import escape
from rich.text import Text
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.coordinate import Coordinate
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Collapsible, DataTable, Header, Label, Tree
from textual.widgets.tree import TreeNode
from trickkiste.base_tui_app import TuiBaseApp
from trickkiste.logging_helper import apply_common_logging_cli_args

from .code_ownership import CodeOwnership, Component
from .credentials import CredentialPrompt, CredentialsError, aresolve_credentials
from .credentials_dialog import CredentialsDialog
from .gerrit_utils.client import (
    GerritChange,
    GerritClient,
    RemoteGerritRepo,
    apply_common_gerrit_cli_args,
    gerrit_env_vars,
    select_credentials,
)
from .jira_utils.client import JiraClient, aselect_token, select_token
from .tui_widgets import HEADER_CSS, LogAlert, Splitter, StatusBar, with_alerts

if TYPE_CHECKING:
    from textual.timer import Timer

JIRA_URL = "https://jira.lan.tribe29.com"
LOG_MAX_LINES = 2_000  # the log panel's lines; every line is a rendered Rich object
CONFIG_FILE = Path("~/.config/cmk-devboard.yaml").expanduser()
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
PROJECT_STYLE: Mapping[str, str] = {"CMK": "bold deep_sky_blue1", "SUP": "bold orange1"}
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
    return logging.getLogger("trickkiste.devboard")


def show_notification(summary: str, message: str, url: str) -> None:
    """A desktop notification (notify-send, if installed) showing @url, a click on it opens
    @url; fire and forget"""
    if shutil.which("notify-send"):
        subprocess.Popen(  # noqa: S603 - fixed program, our own text
            [  # noqa: S607
                "sh",
                "-c",
                # --wait prints the action clicked; GNOME has no hyperlinks in the body
                '[ "$(notify-send "$@")" = default ] && xdg-open "$0"',
                url,
                "--app-name=cmk-devboard",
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
CI_NEWS = {"OK": "CI passed", "REJECT": "CI failed"}  # Verified submit record status
REVIEW_NEWS = {"OK": "+2", "REJECT": "-2"}  # Code-Review submit record status
NEWS_QUIET = 30.0  # seconds without news before the collected ones are notified, bundled
NEWS_WIDTH = 24


class ChangeState(NamedTuple):
    """What of a Gerrit change is worth news when it changes"""

    status: str
    patchset: int
    comments: int
    unresolved: int
    review: str  # Code-Review submit record status: OK, REJECT, NEED, ...
    ci: str  # Verified submit record status
    attention: bool  # you are in its attention set
    wip: bool


def change_state(change: GerritChange, me: int) -> ChangeState:
    """The @change's `ChangeState` for account @me"""
    labels = {
        label.label: label.status
        for record in change.submit_records
        for label in record.labels or []
    }
    return ChangeState(
        change.status,
        change.current_revision_number,
        change.total_comment_count,
        change.unresolved_comment_count,
        labels.get("Code-Review", ""),
        labels.get("Verified", ""),
        str(me) in (change.attention_set or {}),
        bool(change.work_in_progress),
    )


def change_news(old: None | ChangeState, new: ChangeState) -> list[str]:
    """What happened between two looks at a change, the weightiest first (the column cuts
    the rest); a change seen the first time is news only when it wants you

    >>> base = ChangeState("NEW", 1, 2, 0, "NEED", "NEED", False, False)
    >>> change_news(None, base), change_news(None, base._replace(attention=True))
    ([], ['needs you'])
    >>> change_news(base, base._replace(patchset=2, comments=5, ci="REJECT", attention=True))
    ['needs you', 'CI failed', 'PS2', '3 new comments']
    >>> change_news(base, base._replace(status="MERGED", review="OK", ci="OK"))
    ['merged', 'CI passed', '+2']
    """
    if old is None:
        return ["needs you"] if new.attention else []
    added = new.comments - old.comments
    return [
        text
        for happened, text in (
            (new.attention and not old.attention, "needs you"),
            (new.status != old.status, new.status.lower()),
            (new.ci != old.ci and new.ci in CI_NEWS, CI_NEWS.get(new.ci, "")),
            (
                new.review != old.review and new.review in REVIEW_NEWS,
                REVIEW_NEWS.get(new.review, ""),
            ),
            (new.patchset > old.patchset, f"PS{new.patchset}"),
            (added > 0, f"{added} new comment{'s' if added > 1 else ''}"),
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
        if days < 14  # noqa: PLR2004
        else f"{days / 7:.0f}w"
        if days < 365  # noqa: PLR2004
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
            f"{urgency(issue, me, now)} = {band} {why} + {urgency(issue, me, now) - band},"
            f" {share} (at most 32) of",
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
        f"[{'bold red' if index >= 66 else 'yellow' if index >= 33 else 'green'}]{index:2}[/]"  # noqa: PLR2004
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
Cell = tuple[Any, RenderableType, str]  # (what it sorts by, what it shows, its tooltip)


def cell(value: Any, shown: RenderableType, tip: str = "") -> Cell:  # noqa: ANN401 - any value
    """One table cell: sorted by @value, showing @shown, @tip on hover ("": none)"""
    return value, shown, tip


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


def _sortable(value: Any, *, descending: bool) -> tuple[bool, Any]:  # noqa: ANN401 - any cell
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
    width: None | int = None  # fixed, cut to it (the full text on hover)


class SortableTable(DataTable[RenderableType]):
    """A table sorted by a chain of columns: a click on a header sorts by that column (again:
    reversed), Ctrl+click adds it as the next sort key (again: reverses it); the headers show
    each key's direction and rank. Rows come as {row key: {column key: (sort value, cell)}}."""

    class SortChanged(Message):
        """The sort chain of @table changed (to persist it)"""

        def __init__(self, table: "SortableTable") -> None:
            """@table is the one whose chain changed"""
            super().__init__()
            self.table = table

    class CellClicked(Message):
        """A click on a cell (DataTable itself only reports a click on the cursor's cell)"""

        def __init__(self, table: "SortableTable", row: str, column: str) -> None:
            """@row and @column are the clicked cell's keys"""
            super().__init__()
            self.table, self.row, self.column = table, row, column

        @property
        def control(self) -> "SortableTable":
            """For @on(..., selector)"""
            return self.table

    def __init__(self, columns: Sequence[Column], chain: SortChain, *, table_id: str) -> None:
        """@columns in order, sorted by @chain"""
        super().__init__(id=table_id, cursor_type="row", zebra_stripes=True)
        self.spec = list(columns)
        self.chain = chain
        self.rows_data: dict[str, Mapping[str, Cell]] = {}
        self._ctrl = False

    def on_mount(self) -> None:
        self._redraw()

    def set_rows(self, rows: Mapping[str, Mapping[str, Cell]]) -> None:
        """Shows @rows, sorted, the cursor kept on its row"""
        self.rows_data = dict(rows)
        self._redraw()

    def _header(self, column: Column) -> Text:
        rank = next((i for i, (key, _) in enumerate(self.chain) if key == column.key), None)
        mark = (
            ""
            if rank is None
            else f" {'▼' if self.chain[rank][1] else '▲'}{rank + 1 if len(self.chain) > 1 else ''}"
        )
        return Text(column.label + mark, style="bold" if mark else "")

    def _flex_width(self) -> int:
        """What the other columns leave for the flexible one (each cell is padded by 2)"""
        fixed = sum(
            (
                column.width
                or max(
                    [
                        self._header(column).cell_len,
                        *(
                            self._width_of(cells.get(column.key, EMPTY_CELL)[1])
                            for cells in self.rows_data.values()
                        ),
                    ]
                )
            )
            + 2
            for column in self.spec
            if not column.flex
        )
        # the vertical scrollbar comes with more rows than fit (below the header); while the
        # table is being refilled it is not there yet, so it is predicted, not looked up
        scrollbar = (
            self.styles.scrollbar_size_vertical if len(self.rows_data) > self.size.height - 1 else 0
        )
        return max(12, self.size.width - scrollbar - fixed - 2)  # - its own padding

    @staticmethod
    def _width_of(shown: RenderableType) -> int:
        return shown.cell_len if isinstance(shown, Text) else len(str(shown))

    def _shown(self, column: Column, shown: RenderableType, width: int) -> RenderableType:
        if not column.flex and not column.width:
            return shown
        text = shown.copy() if isinstance(shown, Text) else Text(str(shown))
        text.truncate(column.width or width, overflow="ellipsis")
        return text

    def _redraw(self) -> None:
        current = (
            self.coordinate_to_cell_key(self.cursor_coordinate).row_key.value
            if self.row_count
            else None
        )
        width = self._flex_width()
        self.clear(columns=True)
        for column in self.spec:
            self.add_column(self._header(column), key=column.key, width=column.width)
        for key in sorted_keys(self.rows_data, self.chain):
            cells = self.rows_data[key]
            self.add_row(
                *(self._shown(c, cells.get(c.key, EMPTY_CELL)[1], width) for c in self.spec),
                key=key,
            )
        if current in self.rows_data:
            self.move_cursor(row=self.get_row_index(current))

    def on_resize(self, _event: events.Resize) -> None:
        self._redraw()  # the flexible column follows the width

    def tip_at(self, row: int, column: int) -> str:
        """The tooltip of the cell at @row / @column: its own, else the full text of one cut"""
        if not 0 <= row < self.row_count or not 0 <= column < len(self.spec):
            return ""
        spec = self.spec[column]
        _, shown, tip = self.rows_data[
            str(self.coordinate_to_cell_key(Coordinate(row, 0)).row_key.value)
        ].get(spec.key, EMPTY_CELL)
        full = shown.plain if isinstance(shown, Text) else str(shown)
        cut = (spec.flex or spec.width) and self._width_of(shown) > (
            spec.width or self._flex_width()
        )
        return tip or (full if cut else "")

    def on_mouse_move(self, event: events.MouseMove) -> None:
        meta = event.style.meta
        row, column = meta.get("row"), meta.get("column")
        tip = self.tip_at(row, column) if isinstance(row, int) and isinstance(column, int) else ""
        self.tooltip = tip or None

    def on_click(self, event: events.Click) -> None:
        row, column = event.style.meta.get("row"), event.style.meta.get("column")
        if isinstance(row, int) and isinstance(column, int) and 0 <= row < self.row_count:
            key = self.coordinate_to_cell_key(Coordinate(row, 0)).row_key.value
            self.post_message(self.CellClicked(self, str(key), self.spec[column].key))

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._ctrl = event.ctrl  # the header click that follows chains or not

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        event.stop()
        column = next(c for c in self.spec if c.key == event.column_key.value)
        self.chain = chained(
            self.chain, column.key, add=self._ctrl, descending_first=column.descending_first
        )
        self._redraw()
        self.post_message(self.SortChanged(self))


GERRIT_COLUMNS = (
    Column("news", "news", descending_first=True, width=NEWS_WIDTH),
    Column("change", "change"),
    Column("repo", "repo"),
    Column("attention", "⚑", descending_first=True),
    Column("state", "state"),
    Column("review", "CR", descending_first=True),
    Column("ci", "CI", descending_first=True),
    Column("unresolved", "💬", descending_first=True),
    Column("owner", "owner"),
    Column("subject", "subject", flex=True),
    Column("reviewers", "reviewers"),
    Column("updated", "upd", descending_first=True),
)
GERRIT_SORT: SortChain = [("news", True), ("updated", True)]
JIRA_COLUMNS = (
    Column("why", "why"),
    Column("urgency", "urg", descending_first=True),
    Column("key", "key"),
    Column("type", "type"),
    Column("priority", "prio", descending_first=True),
    Column("summary", "summary (click to export)", flex=True),
    Column("components", "component"),
    Column("assignee", "who"),
    Column("created", "new", descending_first=True),
    Column("updated", "upd", descending_first=True),
    Column("status", "status"),
)
JIRA_SORT: SortChain = [("urgency", True)]
REVIEW_RANK = {"OK": 2, "REJECT": -2}  # Code-Review submit record status -> sort value
CI_RANK = {"OK": 1, "REJECT": -1}  # Verified submit record status -> sort value
TYPE_SHORT = {"Bug": "bug", "Task": "task", "Story": "story", "Sub-task": "sub", "Epic": "epic"}
PRIORITY_SHORT = {
    "Blocker": "block",
    "Highest": "high!",
    "Critical": "crit",
    "High": "high",
    "Major": "major",
    "Medium": "med",
    "Minor": "minor",
    "Low": "low",
    "Trivial": "triv",
    "Lowest": "low-",
}
STATUS_WIDTH = 12
NAME_WIDTH = 14


def clipped(text: str, width: int) -> str:
    """@text cut to @width characters, the cut marked
    >>> clipped("a long summary", 6), clipped("short", 6)
    ('a lon…', 'short')
    """
    return text if len(text) <= width else text[: width - 1] + "…"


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


def shortened(text: str, short: str, style: str = "") -> Cell:
    """A cell showing @short, the full @text on hover where @short cuts it"""
    return cell(text, Text(short, style=style), cut_tip(text, short))


def change_row(  # noqa: PLR0913 - one row needs them all
    change: GerritChange,
    state: ChangeState,
    news: Sequence[str],
    names: tuple[str, str],
    url: str,
    now: datetime,
) -> dict[str, Cell]:
    """The cells of one Gerrit change: @names are its owner's and its reviewers'"""
    updated_days = (now - change.updated.astimezone(UTC)).total_seconds() / 86400
    status = "WIP" if state.wip and state.status == "NEW" else state.status.lower()
    owner, reviewers = names
    return {
        "news": cell(
            len(news), Text(", ".join(news), style="bold black on yellow" if news else "")
        ),
        "change": cell(change.number, Text(str(change.number), style=f"deep_sky_blue3 link {url}")),
        "repo": cell(f"{change.project}/{change.branch}", f"{change.project}/{change.branch}"),
        "attention": cell(
            state.attention,
            Text("⚑" if state.attention else "", style="bold yellow"),
        ),
        "state": cell(
            status,
            Text(status, style={"merged": "bold magenta", "abandoned": "grey50"}.get(status, "")),
        ),
        "review": cell(
            REVIEW_RANK.get(state.review, 0),
            Text(
                {"OK": "+2", "REJECT": "-2"}.get(state.review, ""),
                style="green" if state.review == "OK" else "bold red",
            ),
        ),
        "ci": cell(
            CI_RANK.get(state.ci, 0),
            Text(
                {"OK": "✓", "REJECT": "✗"}.get(state.ci, ""),
                style="green" if state.ci == "OK" else "bold red",
            ),
        ),
        "unresolved": cell(
            state.unresolved,
            Text(str(state.unresolved) if state.unresolved else "", style="yellow"),
        ),
        "owner": shortened(owner, short_name(owner)),
        "subject": cell(change.subject, Text(change.subject, style="bold")),
        "reviewers": shortened(
            reviewers,
            clipped(", ".join(map(short_name, reviewers.split(", "))) if reviewers else "", 24),
        ),
        "updated": cell(change.updated, Text(age(updated_days), style="grey62")),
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
    short_priority = PRIORITY_SHORT.get(priority, clipped(priority, 5))
    return {
        "why": cell(
            reasons[0],
            Text.from_markup(reason_markup(reasons[0])),
            reasons_explained(*reasons),
        ),
        "urgency": cell(
            index,
            Text(
                str(index),
                style="bold red" if index >= 66 else "yellow" if index >= 33 else "green",  # noqa: PLR2004
            ),
            urgency_explained(issue, me, now),
        ),
        "key": cell(
            (project, int(number) if number.isdigit() else 0),
            Text(key, style=f"{PROJECT_STYLE.get(project, 'bold')} link {JIRA_URL}/browse/{key}"),
        ),
        "type": shortened(
            issuetype,
            TYPE_SHORT.get(issuetype, clipped(issuetype, 5).lower()),
            TYPE_STYLE.get(issuetype, "white"),
        ),
        "priority": cell(
            PRIORITY_WEIGHT.get(priority, 12),
            Text(short_priority, style=PRIORITY_STYLE.get(priority, "white")),
            cut_tip(priority, short_priority),
        ),
        "summary": cell(str(issue["summary"]), str(issue["summary"])),
        "components": shortened(components, clipped(components, 16), "steel_blue1"),
        "assignee": shortened(
            assignee,
            "-"
            if issue.get("assignee_name") is None
            else clipped(short_name(assignee), NAME_WIDTH),
            "bold"
            if issue.get("assignee_name") == me
            else "dim"
            if issue.get("assignee_name") is None
            else "cyan",
        ),
        "created": cell(-created, Text(age(created), style="grey62"), str(issue["created"])[:16]),
        "updated": cell(-updated, Text(age(updated), style="grey62"), str(issue["updated"])[:16]),
        "status": shortened(status, clipped(status, STATUS_WIDTH), "magenta"),
    }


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


def filled(jql: str, values: Mapping[str, Sequence[str]]) -> None | str:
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


def node_jql(node: Mapping[str, Any], values: Mapping[str, Sequence[str]]) -> None | str:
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
    components: Sequence[Component], email: None | str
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
    (e.g. a TUI dialog) rather than a terminal prompt - see `cwz.credentials.aresolve_credentials`.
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


def parse_arguments(args: None | Sequence[str]) -> Args:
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


class ConfirmDialog(ModalScreen[bool]):
    """A yes/no question: `y` / Enter on yes confirms, `n` / Esc cancels"""

    DEFAULT_CSS = """
    ConfirmDialog { align: center middle; }
    #confirm { width: auto; max-width: 90%; height: auto; padding: 1 2;
               border: thick $primary; background: $surface; }
    #confirm-buttons { height: auto; align-horizontal: right; margin-top: 1; }
    #confirm-buttons Button { margin-left: 2; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "answer(True)", "Yes"),
        Binding("n,escape", "answer(False)", "No"),
    ]

    def __init__(self, question: str) -> None:
        """Asks @question"""
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm"):
            yield Label(self.question)
            with Horizontal(id="confirm-buttons"):
                yield Button("yes", variant="primary", id="yes")
                yield Button("no", id="no")

    def on_mount(self) -> None:
        self.query_one("#yes", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, yes: bool) -> None:  # noqa: FBT001 - an action argument
        self.dismiss(yes)


class DevBoard(TuiBaseApp):
    """Dev dashboard TUI"""

    CSS = (
        HEADER_CSS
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
    ]
    # CONFIG_FILE = "cmk-devboard.toml"

    def __init__(self, cli_args: Args, filter_tree: FilterNode) -> None:
        """Takes the parsed command line (see `parse_arguments`) and the ticket filter tree"""
        super().__init__(
            logger_show_funcname=False,
            logger_show_tid=True,
            logger_show_name=True,
            logger_max_lines=LOG_MAX_LINES,
        )
        # cwz's own loggers are all "trickkiste.*": --log-level is theirs, other libraries
        # stay at WARNING unless ALL_DEBUG
        self.set_log_levels(
            ("trickkiste", cli_args.log_level),
            others_level="DEBUG" if cli_args.log_level == "ALL_DEBUG" else "WARNING",
        )

        sorting = load_section(cli_args.filter_file, "sorting")
        self.log_state = load_section(cli_args.filter_file, "log")
        self.changes_table = SortableTable(
            GERRIT_COLUMNS,
            sort_chain_from(sorting.get("gerrit"), [c.key for c in GERRIT_COLUMNS], GERRIT_SORT),
            table_id="changes",
        )
        self.tickets_table = SortableTable(
            JIRA_COLUMNS,
            sort_chain_from(sorting.get("jira"), [c.key for c in JIRA_COLUMNS], JIRA_SORT),
            table_id="tickets",
        )
        self.filter_tree_widget: Tree[str] = Tree("filters", id="filter-tree")
        self.filter_tree_widget.show_root = False
        self.cli_args = cli_args
        self.filter_tree = filter_tree
        self.filter_nodes: dict[str, FilterNode] = {}
        self.component_lists: None | Mapping[str, Sequence[str]] = None
        self.jira_session: None | JiraClient = None
        self.jira_myself: None | Mapping[str, Any] = None
        self.gerrit_me: None | int = None  # your Gerrit account id
        self.review_states: dict[str, ChangeState] = {}  # last look at each watched change
        # each change as it was when you last clicked it: its news are what changed since
        self.review_baseline: dict[str, ChangeState] = {}
        # news not notified yet: {change: (state before, state now, subject, URL)}
        self.news_spool: dict[str, tuple[None | ChangeState, ChangeState, str, str]] = {}
        self.news_timer: None | Timer = None
        self.gerrit_url = ""
        self.review_rows: dict[str, dict[str, Cell]] = {}  # the changes table's rows
        self.reviews_seen = False  # the first look sets the baseline: no news yet
        # chime.notify_exceptions()
        # chime.theme(cli_args.chime_theme)
        # notify2_init("Test")

        self.force_review_update = asyncio.Event()
        self.force_ticket_update = asyncio.Event()

    async def initialize(self) -> None:
        """UI entry point"""
        with_alerts()
        self.title = "cmk-devboard"
        self.sub_title = f"{self.cli_args.project_name} @ {self.cli_args.branch}"
        self.changes_table.border_title = self.changes_title()
        self.tickets_table.border_title = self.tickets_title()
        self.add_filter_nodes(self.filter_tree_widget.root, self.filter_tree, "filter")
        self.filter_tree_widget.root.expand()

        self.maintain_review_tree()
        self.maintain_ticket_tree()

    # def cleanup(self) -> None:
    #    """Executed on shutdown - write config file containing job states"""
    #     with open(self.CONFIG_FILE, "w", encoding="utf-8") as config_file:
    #        json.dump(self.config, config_file, indent=4, sort_keys=True)

    @staticmethod
    def changes_title(count: None | int = None) -> str:
        """The changes table's title"""
        return (
            "[bold spring_green1]Gerrit changes[/]"
            + ("" if count is None else f" ({count})")
            + " [white]yours and waiting for you - select a row to dismiss its news,"
            " 'r' updates, Ctrl+click on a header adds a sort key[/]"
        )

    @staticmethod
    def tickets_title(count: None | int = None) -> str:
        """The tickets table's title"""
        return (
            "[bold spring_green1]Jira tickets[/]"
            + {None: "", NO_FILTER: " (no filter enabled)"}.get(count, f" ({count})")
            + " [white]'t' updates, 'x' or a click on a summary exports the ticket[/]"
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
        """Enter on a change: it has been seen"""
        self.change_seen(str(event.row_key.value))

    @on(SortableTable.CellClicked, "#changes")
    def change_clicked(self, event: SortableTable.CellClicked) -> None:
        """A click on a change: it has been seen"""
        self.change_seen(event.row)

    def change_seen(self, key: str) -> None:
        """Change @key has been seen: its news go"""
        if key in self.review_states and key in self.review_rows:
            self.review_baseline[key] = self.review_states[key]
            if self.review_rows[key]["news"][0]:  # the count of news: redraw only for some
                self.review_rows[key]["news"] = cell(0, Text(""))
                self.changes_table.set_rows(self.review_rows)

    @on(SortableTable.CellClicked, "#tickets")
    def ticket_clicked(self, event: SortableTable.CellClicked) -> None:
        """A click on a ticket's summary exports it"""
        if event.column == "summary":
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

    def action_export_ticket(self, key: None | str = None) -> None:
        """Exports ticket @key, or the highlighted one, to the current directory"""
        table = self.tickets_table
        cursor = (
            str(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value)
            if table.row_count
            else None
        )
        if ticket := key or cursor:

            def confirmed(ok: bool | None) -> None:  # noqa: FBT001 - push_screen's callback
                if ok:
                    self.export_ticket(ticket)

            self.push_screen(ConfirmDialog(f"Export {ticket} to {Path.cwd() / ticket}?"), confirmed)

    @work()
    async def export_ticket(self, key: str) -> None:
        """Worker running `export_ticket` for @key"""
        if not self.jira_session:
            log().error("no Jira session yet - can't export %s", key)
            return
        log().info("export %s", key)
        try:
            log().info(
                "exported %s to %s", key, await export_ticket(self.jira_session, key, Path())
            )
        except (ClientError, TimeoutError, OSError) as exc:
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
        yield Header()
        yield self.changes_table
        yield Collapsible(
            self.filter_tree_widget,
            title="Jira ticket filters (Enter or click toggles one)",
            collapsed=True,
            id="filter-box",
        )
        yield self.tickets_table
        collapsed = self.log_state.get("collapsed") is True
        if isinstance(height := self.log_state.get("height"), int) and height >= Splitter.MIN:
            self._richlog.styles.height = height
        splitter = Splitter(self._richlog, widget_id="log-split")
        splitter.display = not collapsed
        yield splitter
        yield Collapsible(self._richlog, title="Log", collapsed=collapsed, id="log-box")
        yield StatusBar("cmk-devboard")

    @on(Collapsible.Toggled, "#log-box")
    def log_folded(self, event: Collapsible.Toggled) -> None:
        """Folded: no splitter, the tree gets the room"""
        self.query_one("#log-split", Splitter).display = not event.collapsible.collapsed
        self.persist_log_state()

    @on(LogAlert)
    def log_alerted(self, _event: LogAlert) -> None:
        """A warning or an error: the Log unfolds to show it"""
        self.query_one("#log-box", Collapsible).collapsed = False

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

    async def prompt_credentials(
        self,
        service: str,
        token_hint: str,
        store_default: bool,  # noqa: FBT001 - positional by `CredentialPrompt`
    ) -> None | tuple[tuple[str, str], bool]:
        """Credential prompt (a `cwz.credentials.CredentialPrompt`) backed by a Textual modal,
        so we ask for missing credentials inside the TUI instead of on the terminal."""
        return await self.push_screen_wait(CredentialsDialog(service, token_hint, store_default))

    async def update_ticket_tree(self, jira_session: JiraClient) -> None:
        """One ticket tree update: the tickets matching the enabled filters"""
        jql = node_jql(self.filter_tree, self.component_lists or {})
        log().info("ticket query: %s", jql)
        issues = await jira_session.fetch_issues(jql) if jql else []
        self.tickets_table.border_title = self.tickets_title(len(issues) if jql else NO_FILTER)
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
            log().error("could not fetch code-owners data: %s", exc)
            return
        log().info("component placeholders: %s", str(self.component_lists))
        self.force_ticket_update.set()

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
        async for change in gerrit_session.fetch_changes(REVIEW_QUERY):
            log().debug("%s", change)
            try:
                # TODO(frans): we might get this
                # ClientResponseError: 401, message='Unauthorized',
                # url='https://review.lan.tribe29.com/a/changes/?q=reviewer:self+-owner:self+status:open&start=0'

                owner = await gerrit_session.get_account(change.owner)
                reviewers = await gerrit_session.change_reviewers(change)
                key = str(change.number)
                url = f"{gerrit_session.url}/c/{change.project}/+/{change.number}"
                state = change_state(change, self.gerrit_me)
                before = self.review_states.get(key)
                # a change new since the first look: all it does is news, wanting you too
                self.review_baseline.setdefault(
                    key, state if first_look else state._replace(attention=False)
                )
                if not first_look and change_news(before, state):
                    self.spool_news(key, before, state, change.subject, url)
                self.review_states[key] = state
                rows[key] = change_row(
                    change,
                    state,
                    change_news(self.review_baseline[key], state),
                    (owner.name, ", ".join(r.name for r in reviewers)),
                    url,
                    now,
                )
            except ClientResponseError as exc:
                log().error("%s", exc)
        self.reviews_seen = True  # only after a complete look: a failed one sets no baseline

        self.review_rows = rows
        self.changes_table.border_title = self.changes_title(len(rows))
        self.changes_table.set_rows(rows)

    def spool_news(
        self, key: str, before: None | ChangeState, state: ChangeState, subject: str, url: str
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
            log().error("%s", exc)
            return

        log().info("authenticate on %s using username=%s", gerrit_url, username)
        while True:
            try:
                async with GerritClient(gerrit_url, username, password) as gerrit_client:
                    while True:
                        await self.ensure_component_lists(gerrit_client)
                        try:
                            await self.update_review_tree(gerrit_client)
                        except ClientResponseError:
                            log().exception("gerrit update failed")
                            await asyncio.sleep(5)
                            continue

                        await self.wait_for_next_update(
                            self.force_review_update, self.cli_args.review_update_interval
                        )

            except (TimeoutError, ClientConnectorError) as exc:
                log().error("%s - retry in a couple of seconds..", exc)
                await asyncio.sleep(20)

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
                        except (ClientError, TimeoutError):
                            log().exception("jira update failed")
                            await asyncio.sleep(5)
                            continue

                        await self.wait_for_next_update(
                            self.force_ticket_update, self.cli_args.ticket_update_interval
                        )

            except CredentialsError as exc:
                log().error("%s", exc)
                return
            except TimeoutError as exc:
                log().error("%s - retry in a couple of seconds..", exc)
                await asyncio.sleep(20)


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


def main(args: None | Sequence[str] = None) -> int:
    """Entry point - runs the TUI, or the non-interactive ticket dump with `--demo`"""
    cli_args = parse_arguments(args)
    try:
        filter_tree = load_filter(cli_args.filter_file)
    except FilterError as exc:
        print(f"cmk-devboard: {exc}", file=sys.stderr)
        return 1
    if cli_args.demo:
        asyncio.run(demo(cli_args, filter_tree))
    else:
        DevBoard(cli_args, filter_tree).execute()

    return 0


if __name__ == "__main__":
    main()
