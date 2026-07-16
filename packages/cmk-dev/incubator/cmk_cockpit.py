#!/usr/bin/env python3

"""
Todo:
- Gerrit: show test runs
- connect Jira / Gerrit, warn about missing commit id
- add not-picked
- check for installed tools:
    - docker
    - podman
    - pnpm
    - npm
    - uv
    - gcc
    - bazelisk
- howtos
    - install site
    - setup dev system
- important links
    - wiki
    -
"""

# ruff: noqa: RUF012 Mutable class attributes should be annotated with `typing.ClassVar`
# ruff: noqa: F401   imported but unused
# ruff: noqa: TCH003 Move standard library import

import argparse
import asyncio
import datetime
import json
import logging
import os
import signal
import sys
import time
import xml.etree.ElementTree as ET
from argparse import ArgumentParser
from argparse import Namespace as Args
from collections.abc import (
    AsyncIterator,
    Callable,
    Iterable,
    MutableMapping,
    MutableSequence,
    Sequence,
)
from contextlib import ExitStack, asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from itertools import count
from pathlib import Path
from typing import ClassVar, ParamSpec, cast

import argcomplete
import vcr  # type: ignore[import-untyped]
import yaml
from aiohttp import ClientConnectorError, ClientResponseError
from cwz.jira_utils.client import JiraClient
from requests import ReadTimeout
from rich import traceback
from rich.console import Console
from rich.status import Status as RichStatus
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid
from textual.events import Click, Key
from textual.suggester import SuggestFromList
from textual.widgets import Header, Input, Label, RichLog, Static, Tree
from textual.widgets.tree import TreeNode
from trickkiste.base_tui_app import TuiBaseApp
from trickkiste.logging_helper import apply_common_logging_cli_args, setup_logging
from trickkiste.misc import awatch_duration

from cwz import __version__
from cwz.gerrit_utils.client import GerritClient

from . import __version__
from .gerrit_utils.client import (
    CodeOwnersClient,
    Component,
    GerritClient,
    select_credentials,
    apply_common_gerrit_cli_args,
    apply_code_owner_cli_args,
    # with_gerrit_client,
)

GERRIT_URL = "https://review.lan.tribe29.com"


def log() -> logging.Logger:
    """Returns the logger instance to use here"""
    return logging.getLogger("trickkiste.devboard")


def show_notification(summary: str, message: str, icon: str) -> None:
    """Convenience wrapper for showing notifications"""
    # try:
    #    Notification(summary, message, f"/usr/share/icons/gnome/32x32/emotes/{icon}").show()
    # except DBusException as exc:
    #    log().error("Could not show notification: %s", exc)


def parse_arguments(args: Sequence[str]) -> Args:  # noqa: PLR0915 - too many statements
    """parse command line arguments and return argument object"""
    parser = argparse.ArgumentParser(description=__doc__)
    apply_common_logging_cli_args(parser)
    apply_common_gerrit_cli_args(parser)
    # self.add_default_arguments(parser)
    parser.add_argument(
        "--chime-theme",
        type=str.lower,
        # choices=chime.themes(),
        default="big-sur",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "job_pattern", nargs="*", type=str, default=["checkmk", "maintenance", "werks"]
    )
    parser.add_argument("--no-monitoring", action="store_true")
    parser.add_argument("--no-build-node-visualization", action="store_true")

    argcomplete.autocomplete(parser)  # must precede parse_args; enables shell completion
    return parser.parse_args()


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
        Binding("j", "update_tickets", "Update Tickets"),
    ]
    # CONFIG_FILE = "sheriff-state.json"

    def __init__(self, cli_args: Args) -> None:
        super().__init__(logger_show_funcname=False, logger_show_tid=True, logger_show_name=True)
        self.set_log_levels(cli_args.log_level, ("trickkiste", "DEBUG"))

        self.main_tree_widget: Tree[None] = Tree("Devboard")
        self.main_tree_widget.show_root = False
        self.cli_args = cli_args
        # chime.notify_exceptions()
        # chime.theme(cli_args.chime_theme)

        self.config: MutableMapping[
            str, Sequence[str] | MutableMapping[str, MutableMapping[str, int]]
        ] = {"bad-jobs": {}}

        # notify2_init("Test")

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

    async def action_review_tree(self) -> None:
        """Resets the update jobs 'fuse', i.e. does a forced update"""
        await self.log_event("update reviews")
        self.update_review_tree_fuse = 0

    async def action_ticket_tree(self) -> None:
        """Resets the update jobs 'fuse', i.e. does a forced update"""
        await self.log_event("update tickets")
        self.update_ticket_tree_fuse = 0

    def compose(self) -> ComposeResult:
        """Set up the UI"""
        yield self.main_tree_widget
        yield from super().compose()

    async def update_ticket_tree(self, jira_session: JiraClient) -> None:
        log().debug("update_ticket_tree")
        self.ticket_tree_node.remove_children()
        for i in await jira_session.fetch_issues("status!=closed and assignee=currentUser()"):
            self.ticket_tree_node.add_leaf(
                # f"{i['key']:10} "
                f"[link=https://jira.lan.tribe29.com/browse/{i['key']:10}]"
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
        self.review_tree_node.remove_children()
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

        async for change in gerrit_session.fetch_changes(query):
            log().debug(f"{change}")
            try:
                # ClientResponseError: 401, message='Unauthorized',
                # url='https://review.lan.tribe29.com/a/changes/?q=reviewer:self+-owner:self+status:open&start=0'

                owner = await gerrit_session.get_account(change.owner)
                reviewers = await gerrit_session.change_reviewers(change)
                short_change = (
                    f"{change.project}/{change.branch} {change.change_id[:10]}/{change.number}"
                )
                self.review_tree_node.add_leaf(
                    f"[deep_sky_blue3 link ={gerrit_session.url}/c/{change.project}/+/{change.number}]{short_change:40}[/]"
                    f" - O: {owner.name}"
                    f" - [bold red]{change.subject}[/]"
                    f" - R: {', '.join(f'{r.name}' for r in reviewers)}"
                )
            except ClientResponseError as exc:
                log().error("%s", exc)
                continue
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
        gerrit_url, username, password = select_credentials(self.cli_args)

        # status.start()
        # status.update(f"authenticate at {gerrit_url}..")
        log().info("authenticate on %s using username=%s", gerrit_url, username)
        while True:
            try:
                async with GerritClient(gerrit_url, username, password) as gerrit_client:
                    # async with GerritClient(GERRIT_URL, username, password) as session:
                    while True:
                        await self.update_review_tree(gerrit_client)

                        self.update_review_tree_fuse = cast(
                            int, self.config.get("review-update-interval") or 120
                        )
                        while self.update_review_tree_fuse > 0:
                            self.update_review_tree_fuse -= 1
                            await asyncio.sleep(1)

            except (TimeoutError, ClientConnectorError) as exc:
                log().error("%s - retry in a couple of seconds..", exc)
                await asyncio.sleep(20)

    @work()
    # @work(exit_on_error=True)
    async def maintain_ticket_tree(self) -> None:
        """Busy worker task continuously updating the review tree"""
        while True:
            try:
                async with JiraClient("https://jira.lan.tribe29.com") as jira_session:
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
                        except Exception as exc:
                            log().error("jira: %s", exc)
                            await asyncio.sleep(5)

                        self.update_ticket_tree_fuse = cast(
                            int, self.config.get("ticket-update-interval") or 120
                        )
                        while self.update_ticket_tree_fuse > 0:
                            self.update_ticket_tree_fuse -= 1
                            await asyncio.sleep(1)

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


console = Console()


async def demo():
    log().debug("update_ticket_tree")
    async with JiraClient("https://jira.lan.tribe29.com") as jira_session:
        for i in await jira_session.fetch_issues("status!=closed and assignee=currentUser()"):
            # console.print(i)
            console.print(
                # f"{i['key']:10} "
                f"[link=https://jira.lan.tribe29.com/browse/{i['key']:10}]"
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
    """See main docstring"""
    # asyncio.run(demo())
    # return
    cli_args = parse_arguments(args or sys.argv[1:])
    DevBoard(cli_args).execute()

    return 0


if __name__ == "__main__":
    main()
