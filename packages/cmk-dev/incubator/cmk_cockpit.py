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
import sys
from argparse import Namespace as Args
from collections.abc import (
    Mapping,
    MutableMapping,
    Sequence,
)
from contextlib import suppress
from copy import deepcopy
from pathlib import Path
from string import Formatter
from typing import Any, ClassVar, cast
from urllib.parse import quote

import argcomplete
import yaml
from aiohttp import ClientConnectorError, ClientError, ClientResponseError
from rich.console import Console
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.widgets import Tree
from textual.widgets.tree import TreeNode
from trickkiste.base_tui_app import TuiBaseApp
from trickkiste.logging_helper import apply_common_logging_cli_args

from . import __version__
from .code_ownership import CodeOwnership, Component
from .credentials import CredentialPrompt, CredentialsError, aresolve_credentials
from .credentials_dialog import CredentialsDialog
from .gerrit_utils.client import (
    GerritClient,
    RemoteGerritRepo,
    apply_common_gerrit_cli_args,
    gerrit_env_vars,
    select_credentials,
)
from .jira_utils.client import JiraClient, aselect_token, select_token

JIRA_URL = "https://jira.lan.tribe29.com"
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


class FilterError(ValueError):
    """Raised for a filter file which can't be used"""


def log() -> logging.Logger:
    """Returns the logger instance to use here"""
    return logging.getLogger("trickkiste.devboard")


def show_notification(summary: str, message: str, icon: str) -> None:
    """Convenience wrapper for showing notifications"""
    # try:
    #    Notification(summary, message, f"/usr/share/icons/gnome/32x32/emotes/{icon}").show()
    # except DBusException as exc:
    #    log().error("Could not show notification: %s", exc)


def ticket_label(issue: Mapping[str, object]) -> str:
    """Tree label markup for one Jira @issue as returned by `JiraClient.fetch_issues`"""
    sprints = cast("Sequence[Mapping[str, None | str]]", issue["sprints"])
    return (
        f"[link={JIRA_URL}/browse/{issue['key']}]{issue['key']:10} {issue['summary']:100}[/link]"
        f" ({issue['reporter']!s:22}, {issue['status']:24}, {[s['name'] for s in sprints]})"
        f" [@click=app.export_ticket('{issue['key']}')]export[/]"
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
    apply_common_gerrit_cli_args(parser)
    parser.add_argument("--review-update-interval", type=int, default=120)
    parser.add_argument("--ticket-update-interval", type=int, default=120)
    parser.add_argument("--filter-file", type=Path, default=CONFIG_FILE)
    parser.add_argument("--demo", action="store_true")

    argcomplete.autocomplete(parser)  # must precede parse_args; enables shell completion
    return parser.parse_args(args)


class DevBoard(TuiBaseApp):
    """Dev dashboard TUI"""

    CSS = """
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
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("r", "update_reviews", "Update Reviews"),
        Binding("t", "update_tickets", "Update Tickets"),
        Binding("x", "export_ticket", "Export Ticket"),
    ]
    # CONFIG_FILE = "cmk-devboard.toml"

    def __init__(self, cli_args: Args, filter_tree: FilterNode) -> None:
        """Takes the parsed command line (see `parse_arguments`) and the ticket filter tree"""
        super().__init__(logger_show_funcname=False, logger_show_tid=True, logger_show_name=True)
        self.set_log_levels(cli_args.log_level, ("trickkiste", "DEBUG"))

        self.main_tree_widget: Tree[str] = Tree("Devboard")
        self.main_tree_widget.show_root = False
        self.cli_args = cli_args
        self.filter_tree = filter_tree
        self.filter_nodes: dict[str, FilterNode] = {}
        self.component_lists: None | Mapping[str, Sequence[str]] = None
        self.jira_session: None | JiraClient = None
        # chime.notify_exceptions()
        # chime.theme(cli_args.chime_theme)
        # notify2_init("Test")

        self.force_review_update = asyncio.Event()
        self.force_ticket_update = asyncio.Event()

    async def initialize(self) -> None:
        """UI entry point"""
        self.review_tree_node = self.main_tree_widget.root.add(
            "[bold spring_green1]Reviews[/] [white](press 'r' to force update)[/]",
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
        self.maintain_statusbar()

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
        """Toggles a selected filter node, persists the filter tree and updates the tickets"""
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
            self.export_ticket(ticket)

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
        yield self.main_tree_widget
        yield from super().compose()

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

        In contrast to `remove_children()` + rebuild this keeps selection, scroll position
        and expansion state intact, so the tree doesn't jump around on every update.
        New keys are appended - existing leaves are never reordered.
        """
        known = {node.data: node for node in parent.children}
        for key, node in known.items():
            if key not in rows:
                node.remove()
        for key, label in rows.items():
            if leaf := known.get(key):
                leaf.set_label(label)
            else:
                parent.add_leaf(label, data=key)

    async def update_ticket_tree(self, jira_session: JiraClient) -> None:
        """One ticket tree update: the tickets matching the enabled filters"""
        jql = node_jql(self.filter_tree, self.component_lists or {})
        log().info("ticket query: %s", jql)
        issues = await jira_session.fetch_issues(jql) if jql else []
        self.ticket_tree_node.set_label(self.ticket_label(len(issues) if jql else NO_FILTER))
        self.sync_tree_leaves(
            self.ticket_tree_node, {str(i["key"]): ticket_label(i) for i in issues}
        )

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
        """One review tree update: open changes with self in the attention set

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

        # query for open reviews
        query = {
            # "reviewer": "self",
            # "-owner": "self",
            "status": "open",
            "attention": "self",
        }
        # accounts = {}

        rows: dict[str, str] = {}
        async for change in gerrit_session.fetch_changes(query):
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
                rows[str(change.number)] = (
                    f"[deep_sky_blue3 link={gerrit_session.url}/c/{change.project}/+/{change.number}]{short_change:40}[/]"
                    f" - O: {owner.name}"
                    f" - [bold red]{change.subject}[/]"
                    f" - R: {', '.join(f'{r.name}' for r in reviewers)}"
                )
            except ClientResponseError as exc:
                log().error("%s", exc)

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

    @work(exit_on_error=True)
    async def maintain_statusbar(self) -> None:
        """Status bar stub (to avoid 'nonsense' status)"""
        while True:
            self.update_status_bar(
                f"{len(asyncio.all_tasks())} async tasks │ Devboard v{__version__}"
            )
            await asyncio.sleep(3)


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
        for issue in await jira_session.fetch_issues(jql):
            console.print(ticket_label(issue))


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
