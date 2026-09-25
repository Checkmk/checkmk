#!/usr/bin/env python3

"""Dev dashboard TUI showing open Gerrit reviews and assigned Jira tickets"""

# Todo:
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

# ruff: noqa: RUF012 Mutable class attributes should be annotated with `typing.ClassVar`
# ruff: noqa: TCH003 Move standard library import

import argparse
import asyncio
import logging
import sys
from argparse import Namespace as Args
from collections.abc import (
    Mapping,
    Sequence,
)
from contextlib import suppress

import argcomplete
from aiohttp import ClientConnectorError, ClientResponseError
from rich.console import Console
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, Tree
from textual.widgets.tree import TreeNode
from trickkiste.base_tui_app import TuiBaseApp
from trickkiste.logging_helper import apply_common_logging_cli_args

from . import __version__
from .credentials import CredentialsError
from .gerrit_utils.client import (
    GerritClient,
    aselect_credentials,
    apply_common_gerrit_cli_args,
    # with_gerrit_client,
)
from .jira_utils.client import JiraClient, aselect_token, select_token

JIRA_URL = "https://jira.lan.tribe29.com"


def log() -> logging.Logger:
    """Returns the logger instance to use here"""
    return logging.getLogger("trickkiste.devboard")


def show_notification(summary: str, message: str, icon: str) -> None:
    """Convenience wrapper for showing notifications"""
    # try:
    #    Notification(summary, message, f"/usr/share/icons/gnome/32x32/emotes/{icon}").show()
    # except DBusException as exc:
    #    log().error("Could not show notification: %s", exc)


def parse_arguments(args: Sequence[str]) -> Args:
    """parse command line arguments and return argument object"""
    parser = argparse.ArgumentParser(description=__doc__)
    apply_common_logging_cli_args(parser)
    apply_common_gerrit_cli_args(parser)
    # self.add_default_arguments(parser)
    parser.add_argument("--review-update-interval", type=int, default=120)
    parser.add_argument("--ticket-update-interval", type=int, default=120)
    parser.add_argument("--demo", action="store_true")

    argcomplete.autocomplete(parser)  # must precede parse_args; enables shell completion
    return parser.parse_args(args)


class CredentialsDialog(ModalScreen):
    """Modal dialog prompting for a service's username and API token.

    Dismisses with `((username, token), store_in_keyring)` on confirmation or `None` when
    cancelled, so it can be used as a `cwz.credentials.CredentialPrompt` via `push_screen_wait`.
    """

    DEFAULT_CSS = """
    CredentialsDialog {
        align: center middle;
    }
    #cred-dialog {
        width: 74;
        height: auto;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    #cred-title {
        text-style: bold;
        width: 100%;
    }
    #cred-hint {
        text-style: italic;
        width: 100%;
        margin-bottom: 1;
    }
    #cred-dialog Input {
        margin-bottom: 1;
    }
    #cred-store {
        margin-bottom: 1;
    }
    #cred-buttons {
        height: auto;
        align-horizontal: right;
    }
    #cred-buttons Button {
        margin-left: 2;
    }
    """

    def __init__(self, service: str, token_hint: str, store_default: bool = False) -> None:
        super().__init__()
        self._service = service
        self._token_hint = token_hint
        self._store_default = store_default

    def compose(self) -> ComposeResult:
        with Vertical(id="cred-dialog"):
            yield Label(f"Credentials required for {self._service}", id="cred-title")
            yield Label(f"Get a token at {self._token_hint}", id="cred-hint")
            yield Input(placeholder="username", id="cred-username")
            yield Input(placeholder="API token", password=True, id="cred-token")
            yield Checkbox("Store in keyring", value=self._store_default, id="cred-store")
            with Horizontal(id="cred-buttons"):
                yield Button("Cancel", id="cred-cancel")
                yield Button("Connect", variant="primary", id="cred-connect")

    def on_mount(self) -> None:
        self.query_one("#cred-username", Input).focus()

    def _submit(self) -> None:
        username = self.query_one("#cred-username", Input).value.strip()
        token = self.query_one("#cred-token", Input).value.strip()
        if username and token:
            store = self.query_one("#cred-store", Checkbox).value
            self.dismiss(((username, token), store))

    @on(Button.Pressed, "#cred-connect")
    def _on_connect(self, _event: Button.Pressed) -> None:
        self._submit()

    @on(Button.Pressed, "#cred-cancel")
    def _on_cancel(self, _event: Button.Pressed) -> None:
        self.dismiss(None)

    @on(Input.Submitted)
    def _on_input_submitted(self, _event: Input.Submitted) -> None:
        self._submit()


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

    BINDINGS = [
        Binding("r", "update_reviews", "Update Reviews"),
        Binding("t", "update_tickets", "Update Tickets"),
    ]
    # CONFIG_FILE = "sheriff-state.json"

    def __init__(self, cli_args: Args) -> None:
        super().__init__(logger_show_funcname=False, logger_show_tid=True, logger_show_name=True)
        self.set_log_levels(cli_args.log_level, ("trickkiste", "DEBUG"))

        self.main_tree_widget: Tree[str] = Tree("Devboard")
        self.main_tree_widget.show_root = False
        self.cli_args = cli_args
        # chime.notify_exceptions()
        # chime.theme(cli_args.chime_theme)

        # notify2_init("Test")

        self.force_review_update = asyncio.Event()
        self.force_ticket_update = asyncio.Event()

    async def initialize(self) -> None:
        """UI entry point"""
        # with suppress(FileNotFoundError):
        #    with open(self.CONFIG_FILE, encoding="utf-8") as config_file:
        #        self.config = json.load(config_file)

        self.review_tree_node = self.main_tree_widget.root.add(
            "[bold spring_green1]Reviews[/] [white](press 'r' to force update)[/]",
            expand=True,
            allow_expand=False,
        )
        self.ticket_tree_node = self.main_tree_widget.root.add(
            "[bold spring_green1]Tickets[/] [white](press 't' to force update)[/]",
            expand=True,
            allow_expand=False,
        )

        self.maintain_review_tree()
        self.maintain_ticket_tree()
        self.maintain_statusbar()

    def cleanup(self) -> None:
        """Executed on shutdown - write config file containing job states"""
        # with open(self.CONFIG_FILE, "w", encoding="utf-8") as config_file:
        #    json.dump(self.config, config_file, indent=4, sort_keys=True)

    def action_update_reviews(self) -> None:
        """Makes the review worker skip the rest of its wait, i.e. does a forced update"""
        log().info("force review update")
        self.force_review_update.set()

    def action_update_tickets(self) -> None:
        """Makes the ticket worker skip the rest of its wait, i.e. does a forced update"""
        log().info("force ticket update")
        self.force_ticket_update.set()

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
        self, service: str, token_hint: str, store_default: bool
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
            if node := known.get(key):
                node.set_label(label)
            else:
                parent.add_leaf(label, data=key)

    async def update_ticket_tree(self, jira_session: JiraClient) -> None:
        log().debug("update_ticket_tree")
        rows = {
            str(i["key"]): (
                # f"{i['key']:10} "
                f"[link={JIRA_URL}/browse/{i['key']}]"
                f"{i['key']:10}"
                f" {i['summary']:100}"
                "[/link] ("
                f"{str(i['reporter']):22}, "
                f"{i['status']:24}, "
                f"{[s['name'] for s in i['sprints']]}, "
                ")"
                # f"a={str(i['assignee']):22}"
                # f"f={str(i['fixVersions'] and i['fixVersions'][0]):10}"
            )
            for i in await jira_session.fetch_issues("status!=closed and assignee=currentUser()")
        }
        self.sync_tree_leaves(self.ticket_tree_node, rows)

    async def update_review_tree(self, gerrit_session: GerritClient) -> None:
        """One tree building interation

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
                # ClientResponseError: 401, message='Unauthorized',
                # url='https://review.lan.tribe29.com/a/changes/?q=reviewer:self+-owner:self+status:open&start=0'

                owner = await gerrit_session.get_account(change.owner)
                reviewers = await gerrit_session.change_reviewers(change)
                short_change = (
                    f"{change.project}/{change.branch} {change.change_id[:10]}/{change.number}"
                )
                rows[str(change.number)] = (
                    f"[deep_sky_blue3 link ={gerrit_session.url}/c/{change.project}/+/{change.number}]{short_change:40}[/]"
                    f" - O: {owner.name}"
                    f" - [bold red]{change.subject}[/]"
                    f" - R: {', '.join(f'{r.name}' for r in reviewers)}"
                )
            except ClientResponseError as exc:
                log().error("%s", exc)
                continue

        self.sync_tree_leaves(self.review_tree_node, rows)
        r"""
            job_node.set_label(
                Text.from_markup(
                    rf"[bold {'blink' if job.is_building else ''}]{status_icon}[/]"
                    rf" [bold deep_sky_blue1 link={job.url}]{job.name}[/]"
                    rf"{indentation * ' '}"
                    rf" [blue][link={job.url}/build]\[build][/link]"
                    f"{fail_str}"
                    # f"[rebuild]({url}{last_build}/rebuild)"
                )
            )
            job_node.add_leaf(rich_text_from(change))
                job_node.expand()
            else:
                job_node.collapse()
        """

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

        # status.start()
        # status.update(f"authenticate at {gerrit_url}..")
        log().info("authenticate on %s using username=%s", gerrit_url, username)
        while True:
            try:
                async with GerritClient(gerrit_url, username, password) as gerrit_client:
                    while True:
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

    @work()
    # @work(exit_on_error=True)
    async def maintain_ticket_tree(self) -> None:
        """Busy worker task continuously updating the ticket tree"""
        while True:
            try:
                token = await aselect_token(JIRA_URL, self.prompt_credentials)
                async with JiraClient(JIRA_URL, token) as jira_session:
                    while True:
                        try:
                            await self.update_ticket_tree(jira_session)

                        # ConnectionRefusedError: [Errno 111] Connection refused
                        # ClientResponseError: 503, message='Service Unavailable', url='https://review.lan.tribe29.com/a/changes/?q=reviewer:self+-owner:self+status:open&start=0'
                        # ConnectTimeout: HTTPSConnectionPool(host='jira.lan.tribe29.com', port=443): Max retries exceeded with url:
                        # NewConnectionError: <urllib3.connection.HTTPSConnection object at 0x735de5d95bd0>: Failed to establish a new connection: [Errno 111] Connection refused
                        # ConnectionError: HTTPSConnectionPool(host='jira.lan.tribe29.com', port=443): Max retries exceeded with url:
                        # MaxRetryError: HTTPSConnectionPool(host='jira.lan.tribe29.com', port=443): Max retries exceeded with url:
                        # TimeoutError: [Errno 110] Connection timed out
                        # except ConnectionError as exc:
                        except Exception:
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


async def demo() -> None:
    console = Console()
    log().debug("update_ticket_tree")
    async with JiraClient(JIRA_URL, select_token(JIRA_URL)) as jira_session:
        for i in await jira_session.fetch_issues("status!=closed and assignee=currentUser()"):
            console.print(i)
            console.print(
                # f"{i['key']:10} "
                f"[link={JIRA_URL}/browse/{i['key']}]"
                f"{i['key']:10}"
                f" {i['summary']:100}"
                "[/link] ("
                f"{str(i['reporter']):22}, "
                f"{i['status']:24}, "
                f"{[s['name'] for s in i['sprints']]}, "
                ")"
                # f"a={str(i['assignee']):22}"
                # f"f={str(i['fixVersions'] and i['fixVersions'][0]):10}"
            )
            # print(max(len(str(i['status'])) for i in issues))


def main(args: None | Sequence[str] = None) -> int:
    """Entry point - runs the TUI, or the non-interactive ticket dump with `--demo`"""
    cli_args = parse_arguments(args or sys.argv[1:])
    if cli_args.demo:
        asyncio.run(demo())
    else:
        DevBoard(cli_args).execute()

    return 0


if __name__ == "__main__":
    main()
