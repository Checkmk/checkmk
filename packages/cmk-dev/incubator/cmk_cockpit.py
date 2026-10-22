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
from typing import Any, ClassVar, NamedTuple, cast
from urllib.parse import quote

import argcomplete
import yaml
from aiohttp import ClientConnectorError, ClientError, ClientResponseError
from rich.console import Console
from rich.markup import escape
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Collapsible, Header, Label, Tree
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
from .tui_widgets import HEADER_CSS, Splitter, StatusBar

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


def show_notification(summary: str, message: str) -> None:
    """A desktop notification (notify-send, if installed), fire and forget"""
    if shutil.which("notify-send"):
        subprocess.Popen(  # noqa: S603 - fixed program, our own text
            ["notify-send", "--app-name=cmk-devboard", summary, message],  # noqa: S607
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


# the changes the Reviews tree watches: yours and those waiting for you, open or touched today
REVIEW_QUERY = "(owner:self OR attention:self) (status:open OR -age:1d)"
CI_NEWS = {"OK": "CI passed", "REJECT": "CI failed"}  # Verified submit record status
REVIEW_NEWS = {"OK": "+2", "REJECT": "-2"}  # Code-Review submit record status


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
    """What happened between two looks at a change; a change seen the first time is news
    only when it wants you

    >>> base = ChangeState("NEW", 1, 2, 0, "NEED", "NEED", False, False)
    >>> change_news(None, base), change_news(None, base._replace(attention=True))
    ([], ['needs you'])
    >>> change_news(base, base._replace(patchset=2, comments=5, ci="REJECT", attention=True))
    ['PS2', '3 new comments', 'CI failed', 'needs you']
    >>> change_news(base, base._replace(status="MERGED", review="OK", ci="OK"))
    ['merged', 'CI passed', '+2']
    """
    if old is None:
        return ["needs you"] if new.attention else []
    added = new.comments - old.comments
    return [
        text
        for happened, text in (
            (new.status != old.status, new.status.lower()),
            (new.patchset > old.patchset, f"PS{new.patchset}"),
            (added > 0, f"{added} new comment{'s' if added > 1 else ''}"),
            (new.ci != old.ci and new.ci in CI_NEWS, CI_NEWS.get(new.ci, "")),
            (
                new.review != old.review and new.review in REVIEW_NEWS,
                REVIEW_NEWS.get(new.review, ""),
            ),
            (new.attention and not old.attention, "needs you"),
        )
        if happened
    ]


def change_tags(state: ChangeState) -> str:
    """Markup tags for what a change is right now

    >>> change_tags(ChangeState("MERGED", 3, 4, 1, "OK", "OK", True, False))
    '[bold yellow]⚑[/] [bold magenta]merged[/] [green]+2[/] [green]CI ✓[/] [yellow]💬1[/]'
    """
    tags = [
        ("⚑", "bold yellow", state.attention),
        (state.status.lower(), "bold magenta", state.status == "MERGED"),
        (state.status.lower(), "grey50", state.status == "ABANDONED"),
        ("WIP", "yellow", state.wip),
        ("+2", "green", state.review == "OK"),
        ("-2", "bold red", state.review == "REJECT"),
        ("CI ✓", "green", state.ci == "OK"),
        ("CI ✗", "bold red", state.ci == "REJECT"),
        (f"💬{state.unresolved}", "yellow", state.unresolved > 0),
    ]
    return " ".join(f"[{style}]{text}[/]" for text, style, shown in tags if shown)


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
    assignee = issue.get("assignee_name")
    commenter = issue.get("last_commenter_name")
    waiting = str(issue.get("status", "")).lower() in WAITING_STATUSES
    return (66 if assignee == me else 33 if assignee is None else 0) + min(
        32,
        round(
            (
                PRIORITY_WEIGHT.get(str(issue.get("priority")), 12)
                + TYPE_WEIGHT.get(str(issue.get("issuetype")), 6)
                + min(18, 3.5 * log2(1 + max(0, days_since(issue["created"], now))))
                + min(12, 2.5 * log2(1 + max(0, days_since(issue["updated"], now))))
                + (16 if commenter not in {None, me} else 0)
            )
            / (9 if waiting else 3)
        ),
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
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"filter": tree}, sort_keys=False))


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
) -> tuple[int, Mapping[str, str]]:
    """The number of reason slots and the reasons per ticket key (see `reasons_by_key`)"""
    queries = reason_queries(tree, values)
    hits = await asyncio.gather(*(jira_session.fetch_keys(jql) for jql in queries.values()))
    return len(queries), reasons_by_key(list(queries), hits)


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

        self.main_tree_widget: Tree[str] = Tree("Devboard")
        self.main_tree_widget.show_root = False
        self.cli_args = cli_args
        self.filter_tree = filter_tree
        self.filter_nodes: dict[str, FilterNode] = {}
        self.component_lists: None | Mapping[str, Sequence[str]] = None
        self.jira_session: None | JiraClient = None
        self.jira_myself: None | Mapping[str, Any] = None
        self.gerrit_me: None | int = None  # your Gerrit account id
        self.review_states: dict[str, ChangeState] = {}  # last look at each watched change
        self.review_news: dict[str, list[str]] = {}  # what happened since you clicked the row
        self.review_labels: dict[str, str] = {}  # each row's label without its news
        self.reviews_seen = False  # the first look sets the baseline: no news yet
        # chime.notify_exceptions()
        # chime.theme(cli_args.chime_theme)
        # notify2_init("Test")

        self.force_review_update = asyncio.Event()
        self.force_ticket_update = asyncio.Event()

    async def initialize(self) -> None:
        """UI entry point"""
        self.title = "cmk-devboard"
        self.sub_title = f"{self.cli_args.project_name} @ {self.cli_args.branch}"
        self.review_tree_node = self.main_tree_widget.root.add(
            "[bold spring_green1]Gerrit changes[/] [white](yours and waiting for you; click a row"
            " to dismiss its news; 'r' updates)[/]",
            expand=True,
            allow_expand=False,
        )
        self.add_filter_nodes(
            self.main_tree_widget.root.add(
                "[bold spring_green1]Filters[/] [white](Enter or click toggles)[/]",
                expand=True,
                allow_expand=False,
            ),
            self.filter_tree,
            "filter",
        )
        self.ticket_tree_node = self.main_tree_widget.root.add(
            self.ticket_label(), expand=True, allow_expand=False
        )

        self.maintain_review_tree()
        self.maintain_ticket_tree()

    # def cleanup(self) -> None:
    #    """Executed on shutdown - write config file containing job states"""
    #     with open(self.CONFIG_FILE, "w", encoding="utf-8") as config_file:
    #        json.dump(self.config, config_file, indent=4, sort_keys=True)

    @staticmethod
    def ticket_label(count: None | int = None) -> str:
        """Markup for the Tickets branch"""
        return (
            "[bold spring_green1]Tickets[/]"
            + {None: "", NO_FILTER: " (no filter enabled)"}.get(count, f" ({count})")
            + " [white](press 't' to force update)[/]"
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
        """Toggles a selected filter node, persists the filter tree and updates the tickets;
        a selected change has been seen: its news go"""
        if event.node.parent is self.review_tree_node and event.node.data:
            if self.review_news.pop(event.node.data, None) is not None:
                event.node.set_label(self.review_labels.get(event.node.data, event.node.label))
            return
        if (path := event.node.data) not in self.filter_nodes:
            return
        node = self.filter_nodes[path]
        node["enabled"] = not is_enabled(node)
        event.node.set_label(filter_label(path.rsplit("/", 1)[-1], node))
        save_filter(self.cli_args.filter_file, self.filter_tree)
        self.force_ticket_update.set()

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
        node = self.main_tree_widget.cursor_node
        if ticket := key or (node.data if node and node.parent is self.ticket_tree_node else None):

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
        yield self.main_tree_widget
        yield Splitter(self._richlog, widget_id="log-split")
        yield Collapsible(self._richlog, title="Log", collapsed=False, id="log-box")
        yield StatusBar("cmk-devboard")

    @on(Collapsible.Toggled)
    def log_folded(self, event: Collapsible.Toggled) -> None:
        """Folded: no splitter, the tree gets the room"""
        self.query_one("#log-split", Splitter).display = not event.collapsible.collapsed

    async def prompt_credentials(
        self,
        service: str,
        token_hint: str,
        store_default: bool,  # noqa: FBT001 - positional by `CredentialPrompt`
    ) -> None | tuple[tuple[str, str], bool]:
        """Credential prompt (a `cwz.credentials.CredentialPrompt`) backed by a Textual modal,
        so we ask for missing credentials inside the TUI instead of on the terminal."""
        return await self.push_screen_wait(CredentialsDialog(service, token_hint, store_default))

    @staticmethod
    def sync_tree_leaves(parent: TreeNode[str], rows: Mapping[str, str]) -> None:
        """Reconciles @parent's leaves with @rows (key -> label markup) in place

        Labels are updated in place while the order of the keys stays the same, which keeps
        the tree from jumping around on every update. A new order rebuilds the leaves and
        puts the cursor back on the key it was on.
        """
        known = {node.data: node for node in parent.children}
        if list(known) == list(rows):
            for key, label in rows.items():
                known[key].set_label(label)
            return
        tree = parent.tree
        selected = next((key for key, node in known.items() if node is tree.cursor_node), None)
        parent.remove_children()
        leaves = {key: parent.add_leaf(label, data=key) for key, label in rows.items()}
        if selected in leaves:
            tree.move_cursor(leaves[selected])

    async def update_ticket_tree(self, jira_session: JiraClient) -> None:
        """One ticket tree update: the tickets matching the enabled filters"""
        jql = node_jql(self.filter_tree, self.component_lists or {})
        log().info("ticket query: %s", jql)
        issues = await jira_session.fetch_issues(jql) if jql else []
        self.ticket_tree_node.set_label(self.ticket_label(len(issues) if jql else NO_FILTER))
        me = str((await self.jira_me(jira_session)).get("name"))
        slots, reasons = await fetch_reasons(
            jira_session, self.filter_tree, self.component_lists or {}
        )
        now = datetime.now(UTC)
        self.sync_tree_leaves(
            self.ticket_tree_node,
            {
                str(i["key"]): ticket_label(i, me, now, reasons.get(str(i["key"]), "·" * slots))
                for i in sorted(issues, key=lambda i: -urgency(i, me, now))
            },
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
        news: dict[str, tuple[list[str], str]] = {}  # what happened, the change's subject
        rows: dict[str, str] = {}
        async for change in gerrit_session.fetch_changes(REVIEW_QUERY):
            log().debug("%s", change)
            try:
                # TODO(frans): we might get this
                # ClientResponseError: 401, message='Unauthorized',
                # url='https://review.lan.tribe29.com/a/changes/?q=reviewer:self+-owner:self+status:open&start=0'

                owner = await gerrit_session.get_account(change.owner)
                reviewers = await gerrit_session.change_reviewers(change)
                short_change = (
                    f"{change.project}/{change.branch} {change.change_id[:10]}/{change.number}"
                )
                key = str(change.number)
                state = change_state(change, self.gerrit_me)
                if not first_look and (happened := change_news(self.review_states.get(key), state)):
                    news[key] = happened, change.subject
                    self.review_news[key] = [*self.review_news.get(key, []), *happened]
                self.review_states[key] = state
                self.review_labels[key] = (
                    f"[deep_sky_blue3 link={gerrit_session.url}/c/{change.project}/+/{change.number}]{short_change:40}[/]"
                    f" {change_tags(state)}"
                    f" - O: {owner.name}"
                    f" - [bold red]{escape(change.subject)}[/]"
                    f" - R: {', '.join(f'{r.name}' for r in reviewers)}"
                )
                rows[key] = self.review_labels[key] + (
                    f" [bold black on yellow] {escape(', '.join(self.review_news[key]))} [/]"
                    if self.review_news.get(key)
                    else ""
                )
            except ClientResponseError as exc:
                log().error("%s", exc)
        self.reviews_seen = True  # only after a complete look: a failed one sets no baseline

        for key, (happened, subject) in news.items():
            show_notification(f"Gerrit {key}: {', '.join(happened)}", subject)
        self.sync_tree_leaves(self.review_tree_node, rows)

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
        slots, reasons = await fetch_reasons(jira_session, filter_tree, values)
        now = datetime.now(UTC)
        for issue in sorted(
            await jira_session.fetch_issues(jql), key=lambda i: -urgency(i, me, now)
        ):
            console.print(ticket_label(issue, me, now, reasons.get(str(issue["key"]), "·" * slots)))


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
