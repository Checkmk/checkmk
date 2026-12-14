#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="attr-defined"
# mypy: disable-error-code="exhaustive-match"
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="explicit-override"
# mypy: disable-error-code="mutable-override"
# mypy: disable-error-code="unreachable"
# mypy: disable-error-code="unused-awaitable"

"""cmk-up - setup a Checkmk environment from a playbook"""

from __future__ import annotations

import argparse
import ast
import asyncio
import builtins
import codecs
import difflib
import functools
import grp
import importlib.metadata
import importlib.util
import io
import ipaddress
import itertools
import json
import math
import os
import platform
import pprint
import pwd
import queue
import random
import re
import shlex
import shutil
import signal
import socket
import string
import subprocess
import sys
import tarfile
import tempfile
import termios
import textwrap
import threading
import time
import tomllib
import traceback
import urllib.parse
from base64 import b64decode, b64encode
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
from http import HTTPStatus
from pathlib import Path
from types import ModuleType
from typing import (
    Any,
    cast,
    ClassVar,
    Final,
    IO,
    Literal,
    NamedTuple,
    NoReturn,
    overload,
    override,
    Protocol,
    TYPE_CHECKING,
    TypedDict,
    Unpack,
)

# a private API of a tool we do not own, and it ships no type information
import cmk_dev_site.cmk_dev_install as dev_install
import requests
import yaml
from cmk_dev_site.saas.constants import OIDC_PORT
from cmk_dev_site.utils import is_port_in_use
from cmk_up.frame import feedback_ways, tool_version
from rich.console import Console, RenderableType
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import (
    Button,
    Checkbox,
    Collapsible,
    DirectoryTree,
    HelpPanel,
    Input,
    Label,
    RadioButton,
    RadioSet,
    RichLog,
    SelectionList,
    Static,
    TabbedContent,
    TabPane,
    Tree,
)
from trickkiste.base_tui_app import LockingRichLog
from trickkiste.tui_widgets import (
    clean_line,
    collapsible_log,
    ConfirmScreen,
    FEEDBACK_CSS,
    FeedbackWay,
    FramedApp,
    HEADER_CSS,
    scanner,
    SPINNER,
    Splitter,
    tool_frame,
)

if TYPE_CHECKING:
    from types import TracebackType

    from playwright.sync_api import Browser, BrowserContext, Locator, Page, Playwright  # type: ignore[import-not-found, unused-ignore]
    from textual.widgets.tree import TreeNode

EXIT_OK = 0
EXIT_PLAYBOOK = 1
EXIT_SITE = 2
EXIT_APPLY = 3
EXIT_VERIFY = 4

CONFLICT_MODES = ("fail", "overwrite", "skip")
AGENT_DISCOVERY = ("rest", "cmk-dev-site")
# development: what cmk-dev-site sets up; vanilla: a site as `omd create` leaves it
PRESETS: Final = ("development", "vanilla")
# --deploy / `deploy:`: once a site stands, cmk-dev-deploy runs once (yes), the site window's
# watcher starts (watch), or nothing happens (no, off)
DEPLOY_CHOICES: Final = ("yes", "watch", "no", "off")
PLAYBOOK_POLL: Final = 2.0  # seconds between looks at the session's playbook files
DEPLOY_FLASH: Final = 2.0  # seconds a finished deploy lights up its row and blinks its tab
TRANSPORTS = ("inline", "dump", "custom_check")
ACTIONS = ("bi_state",)
# when cmk-dev-site's OIDC mock (cmk-dev-site-mock-auth) runs along: a cloud site logs in
# through it; "created-cloud-sites" only for the cloud sites this run creates
MOCK_AUTH_MODES = ("cloud-sites", "created-cloud-sites", "always", "never")
MOCK_AUTH_DEFAULT = "cloud-sites"
CLOUD_EDITIONS = frozenset({"cloud", "cse"})  # the ones cmk-dev-site wants the mock for
DEMO_MODES = ("hybrid", "showcase", "full")  # --demo; a bare --demo is the first
DEMO_CHOICES = (*DEMO_MODES, "off")  # what --demo and the playbook's `demo:` take
DEMO_KEY_DELAY = 0.04  # seconds per typed character at --demo-speed 1
DEMO_LINE_MAX = 4.0  # seconds one line takes to type at most: a long payload types faster
DEMO_PAYLOAD_MAX = 240  # characters of a REST payload shown in its curl line
DEMO_GUI_MAX = 3  # objects per site and kind the GUI makes (or shows); the rest is REST only
DEMO_STYLES = {
    "cmd": "cyan",  # what a human types: omd, cmk, su - <site>
    "auto": "dark_cyan",  # what tools do for them: cmk-dev-install, cmk-dev-site, apt-get
    "rest": "yellow",
    "gui": "italic grey70",
    "next": "bold magenta",
}
# how much faster than a human each kind of line is typed: nobody types a curl or a
# cmk-dev-site step by hand, so watching it typed slowly is no use
DEMO_TYPING = {"cmd": 1.0, "gui": 1.0, "auto": 6.0, "rest": 6.0, "next": 3.0}
DEMO_AUTO = re.compile(r"<program>|\b(cmk-dev-install|cmk-dev-site|apt-get|dpkg)\b")
PLAYWRIGHT_HINT = (
    "--demo drives a browser through Playwright, which is not installed here - "
    "a check_mk checkout has it in its `.venv`; with uvx: `uvx --with playwright "
    '--from "cmk-up@latest" cmk-up ...`. It uses the desktop\'s Chrome; '
    "without one, run `playwright install chromium` once"
)
EDITIONS = tuple(edition.value for edition in dev_install.Edition)
# omd's own rule for a site name (omdlib sitename_must_be_valid)
SITE_NAME = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{0,15}")

DEFAULTS: dict[str, Any] = {
    "url": "http://localhost/{site}/check_mk/api/1.0",
    "user": "cmkadmin",
    "secret": "cmk",
    "on_conflict": "skip",  # what exists is left alone; fail and overwrite on request
    "folder": "/cmk-up",
    "transport": "inline",
    "verify_timeout": 180,
    "seed": 0,
    # a registered agent's host: discovered over REST like any other, or by cmk-dev-site's
    # `cmk -n <site>; cmk -vI; cmk -O` (every host of the site, ~25 s)
    "agent_discovery": "rest",
    "preset": "development",  # PRESETS
    "checkout": None,  # the Checkmk checkout to deploy from; None: the current directory
    # profile settings for every human user of a site; "show more" unfolds every menu
    "user_profile": {"interface_options": {"show_mode": "default_show_more"}},
}

CONFIG_PATH = Path.home() / ".config" / "cmk-up.toml"

# Every flag that turns behaviour on or off, as --name/--no-name with the same
# default in the config file. Mode switches (--dry-run, --verify-only, --all,
# --list-phases) are not in here: their off state is "do the normal thing".
BOOL_FLAGS: dict[str, tuple[bool, str]] = {
    "tui": (
        True,
        (
            "show the run in a full-screen UI (log, a checkbox view of what it does, "
            "site windows) instead of printing it; needs a terminal"
        ),
    ),
    "keep": (
        False,
        (
            "leave installed versions, created sites and created objects in place "
            "instead of removing them at the end (objects that only got changed are "
            "never restored either way)"
        ),
    ),
    "pause": (True, "wait for a key between explicit phases and once the setup stands"),
    "verify": (
        False,
        (
            "after applying, read every declared aspect back from the site and "
            "compare (--verify-only does the comparison without applying)"
        ),
    ),
    "activate": (True, "activate changes; without it discovery and verification are skipped too"),
    "discovery": (True, "discover services on the hosts that carry agent data"),
    "purge": (False, "delete the folders this playbook's hosts live in before applying"),
    "privileged": (
        True,
        (
            "do what needs root (installs, site creation, remotes, dumps, walks, shadow hosts, "
            "global settings, agents); --no-privileged skips all of it and reports it as skipped"
        ),
    ),
    "foreign_changes": (
        True,
        (
            "activate other users' pending changes along with this run's own; without it an "
            "activation that would include them is refused"
        ),
    ),
    "restore_moves": (
        False,
        "move hosts that existed before and that overwrite put into another folder back at the end",
    ),
    "logs": (
        False,
        (
            "plain mode: tail every site's web, apache and core logs into the output "
            "once it is up (the UI always does)"
        ),
    ),
    "alert": (
        True,
        (
            "ring the terminal bell and send a desktop notification (notify-send) whenever "
            "the run waits for you: a pause, the sudo password, the end"
        ),
    ),
    "verbose": (False, "log every request"),
    "complain": (
        True,
        (
            "name what Checkmk could offer to make a step easier, safer or faster to automate "
            "(an extra tab, and italic orange in the log)"
        ),
    ),
}
# what a config file may set besides those
CONFIG_STRINGS: dict[str, tuple[str, ...]] = {
    "user": (),
    "secret": (),
    "on_conflict": CONFLICT_MODES,
    "dump_root": (),
    "editor": (),  # config file only: what the playbook link in the Status box starts
    "mock_auth": MOCK_AUTH_MODES,
    "deploy": DEPLOY_CHOICES,
}
NO_BUILTIN = {
    "on_conflict",
    "dump_root",
    "editor",
    "mock_auth",
    "deploy",
}  # None here means "work it out later"
# what the config file contributes to a playbook's `defaults:` - a layer below
# the playbook, not a command-line override (prompt 41)
CONFIG_DEFAULTS: dict[str, Any] = {}


# the zeug_cmk checkout a bare `agent_dump:`/`snmp_walk:` name is looked up in;
# None: found from use-dump or from the directory tree (see zeug_root)
@dataclass
class _Settings:
    """What the command line and the config file decide for the whole process."""

    dump_root: Path | None = None  # --dump-root / dump_root, see zeug_root()
    alerts: bool = True  # --alert: bell and desktop notification when the run waits
    privileged: bool = True  # --no-privileged: nothing that needs root
    log_file: Path | None = None  # --log-file: every line, debug included, with the time
    protected: frozenset[str] = frozenset()  # --protect: sites never stopped or removed
    stdin_playbook: str | None = None  # `cmk-up -`: the playbook as it came in on stdin
    demo: str | None = None  # --demo: one of DEMO_MODES
    demo_speed: float = 1.0  # --demo-speed: typing and pointer delays are divided by it
    demo_wait: float = 10.0  # --demo-wait: for an activation or discovery the GUI started
    demo_browser: bool = False  # --demo without --dry-run: the GUI takes part
    complain: bool = True  # --complain: see COMPLAINTS
    deploy: str = "off"  # --deploy: one of DEPLOY_CHOICES


SETTINGS = _Settings()
STDIN: Final = Path("-")  # the playbook argument that means "read it from stdin"


def read_stdin_playbook() -> str:
    """The playbook from stdin; then stdin is the terminal again, if there is one.

    Pauses, the sudo question and the full screen read the keyboard - a heredoc or a
    pipe used stdin up.
    """
    if sys.stdin.isatty():  # `cmk-up -` typed without a heredoc or a pipe
        Log().info("reading the playbook from stdin - end it with Ctrl-D")
    try:
        text = sys.stdin.read()
    except UnicodeDecodeError as exc:
        raise PlaybookError(f"cannot read the playbook from stdin: {exc}") from exc
    with suppress(OSError):
        tty = os.open("/dev/tty", os.O_RDWR)
        os.dup2(tty, 0)
        os.close(tty)
        sys.stdin = open(0, encoding="utf-8", closefd=False)
    return text


def alert(what: str, *, bell: bool = True) -> None:
    """The run waits for a human: say so audibly and on the desktop, unless --no-alert."""
    if not SETTINGS.alerts:
        return
    if bell:
        print("\a", end="", file=sys.stderr, flush=True)
    if shutil.which("notify-send"):
        with suppress(OSError):
            subprocess.Popen(  # fire and forget; a stuck notification daemon must not stall us
                ["notify-send", "--app-name=cmk-up", "cmk-up", what],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


def mmss(seconds: float) -> str:
    """Seconds as mm:ss."""
    return f"{int(seconds) // 60:02d}:{int(seconds) % 60:02d}"


def tree_indent(depth: int, *, expandable: bool, guide_depth: int) -> int:
    """Columns before a Tree node's label: one guide per level above it, and the expand
    toggle only on nodes that have one - a leaf starts where its parent's label starts."""
    return guide_depth * (depth - 1) + (guide_depth if expandable else 0)


def aligned_label(label: Text, seconds: float, width: int) -> Text:
    """The label with its mm:ss pushed to the right edge of `width` columns."""
    clock = mmss(seconds)
    out = label.copy()
    out.append(" " * max(width - len(label.plain) - len(clock), 1) + clock, style="dim")
    return out


# how long a status may stand still before it starts counting the seconds
STATUS_TICK_AFTER: Final = 3

# above this many hosts the per-object REST loops are replaced by bulk calls
BULK_THRESHOLD: Final = 10
BULK_CHUNK: Final = 500
INLINE_WARN_THRESHOLD: Final = 50
VERIFY_SAMPLE: Final = 5
# how long verify waits for a service the core does not have at all
VERIFY_MISSING_GRACE: Final = 20
# how long verify waits for host relations to reach the core
VERIFY_RELATIONS_WAIT: Final = 30
# editions on Nagios: no ";TRY" after a forced check, cached_at always 0
NAGIOS_EDITIONS: Final = ("cre", "community")
# seconds between verify polls: below Apache's KeepAliveTimeout (5), or a poll meets a
# connection Apache has just closed
VERIFY_POLL: Final = 4
# the core's custom variable with a host's relations, newest name first
CORE_RELATIONS: Final = ("CMK_RELATIONS", "RELATIONS")

SITE_KEYS = set(DEFAULTS) | {
    "roles",
    "contact_groups",
    "host_groups",
    "host_tag_groups",
    "service_groups",
    "time_periods",
    "users",
    "hosts",
    "bi_config",
    "rules",
    "global_settings",
    "version",
    "omd_config",
    "remotes",
    "disabled",
}
# runtime state of a host or service, set once the core knows it (SiteRunner.apply_marks)
MARK_KEYS: Final = ("acked", "downtime", "comments")
HOST_KEYS = {
    "attributes",
    "folder",
    "services",
    "agent_dump",
    "snmp_walk",
    "transport",
    "register_agent",
    "shadow",
    "nodes",
    "relations",
    "disabled",
    *MARK_KEYS,
}
RELATION_KEYS = {"host", "direction", "kind", "expect"}
RELATION_DIRECTIONS = ("parent", "child")  # parent: this host is the management board
RELATION_EXPECT = ("stored", "refused")
SERVICE_KEYS = {
    "name",
    "state",
    "summary",
    "details",
    "perfdata",
    "flap",
    "passive",
    "freshness",
    "cached",
    *MARK_KEYS,
}
FLAP_KEYS = {"interval", "policy", "states"}
FLAP_POLICIES = ("random", "cycle")
FLAP_DEFAULT_STATES = ["OK", "WARN", "CRIT"]
PHASE_KEYS = {"name", "description", "sites", "actions", "tour"}
# a user's profile settings, as the REST API names them (user_config)
PROFILE_OPTIONS: Final = {
    "interface_theme": ("default", "dark", "light"),
    "sidebar_position": ("left", "right"),
    "navigation_bar_icons": ("hide", "show"),
    "mega_menu_icons": ("topic", "entry"),  # 3.0 also takes main_menu_icons
    "main_menu_icons": ("topic", "entry"),
    "show_mode": ("default", "default_show_less", "default_show_more", "enforce_show_more"),
    "contextual_help_icon": ("show_icon", "hide_icon"),
    "navbar_changes_action": ("slideout_ask", "slideout", "full_page"),
}
TEMPERATURE_UNITS: Final = ("default", "celsius", "fahrenheit")
# what a fresh site answers for a user's interface options (--enroll leaves these out)
PROFILE_STOCK: Final = {
    "interface_theme": "default",
    "sidebar_position": "right",
    "navigation_bar_icons": "hide",
    "mega_menu_icons": "topic",
    "main_menu_icons": "topic",
    "show_mode": "default",
    "contextual_help_icon": "show_icon",
    "navbar_changes_action": "slideout_ask",
}
PROFILE_KEYS: Final = frozenset({"interface_options", "language", "temperature_unit", "start_url"})
USER_KEYS: Final = frozenset(
    {"fullname", "password", "roles", "contactgroups", "contact_groups", "email", "disable_login"}
    | PROFILE_KEYS
)
VERSION_KEYS = {
    "spec",
    "edition",
    "local_path",
    "keep_updated",
    "alias",
    "disabled",
    "force_install",
}
NIGHTLY_MASTER = "nightly-master"
OMD_VERSIONS = Path("/omd/versions")
OMD_SITES = Path("/omd/sites")

STATES = {
    "OK": "0",
    "WARN": "1",
    "WARNING": "1",
    "CRIT": "2",
    "CRITICAL": "2",
    "UNKNOWN": "3",
    "UNKN": "3",
    "P": "P",
    "0": "0",
    "1": "1",
    "2": "2",
    "3": "3",
}
STATE_NAME = {0: "OK", 1: "WARN", 2: "CRIT", 3: "UNKNOWN"}
CHECK_TYPE_PASSIVE = 1  # livestatus check_type: 0 active, 1 passive, 2 shadow
CHECK_TYPE_SHADOW = 2

GLOBAL_MK = "etc/check_mk/conf.d/wato/global.mk"
SHADOW_MK = "etc/check_mk/conf.d/cmk-up-shadow.mk"  # shadow_hosts.update(...), cmcdump's format
DUMP_DIR = "var/check_mk/dumps"
WALK_DIR = "var/check_mk/snmpwalks"


# --------------------------------------------------------------------------- errors


class CmkUpError(Exception):
    exit_code = EXIT_APPLY


class PlaybookError(CmkUpError):
    exit_code = EXIT_PLAYBOOK


class SiteError(CmkUpError):
    exit_code = EXIT_SITE


class ConflictError(CmkUpError):
    exit_code = EXIT_APPLY


class VerifyError(CmkUpError):
    exit_code = EXIT_VERIFY


# --------------------------------------------------------------------------- logging


def flush_input() -> None:
    """Drop whatever was typed while we were busy.

    A Return pressed out of impatience must not answer the next question -
    least of all the one before the undo.
    """
    if not sys.stdin.isatty():
        return
    with suppress(OSError, termios.error):
        termios.tcflush(sys.stdin, termios.TCIFLUSH)


def package_version() -> str:
    """cmk-up's version: as installed, or the one of the checkout it runs from, else '?'."""
    with suppress(importlib.metadata.PackageNotFoundError):
        return importlib.metadata.version("cmk-up")
    with suppress(OSError, KeyError, tomllib.TOMLDecodeError):
        return str(
            tomllib.loads(Path(__file__).with_name("pyproject.toml").read_text())["project"][
                "version"
            ]
        )
    return "?"


def cmk_up_version() -> str:
    """What --version says: the version, and whether it runs from a checkout."""
    return package_version() + (
        "" if tool_version("cmk-up").startswith("v") else " (local checkout)"
    )


def version_info(here: Path) -> list[tuple[str, str, str]]:
    """What --version-info lists: name, version and location of cmk-up and of the
    Checkmk code it runs, as a run started in `here` would find it.

    cmk-dev-site runs in this interpreter and its children, cmk-dev-deploy from the
    checkout `here` is in, the dumps come from zeug_cmk.
    """
    checkout = git_toplevel(here)
    launcher = checkout / "scripts" / "cmk-dev-deploy.py" if checkout else None
    branch = _branch_version_in(checkout / "defines.make") if checkout else None
    dumps = zeug_root(here)
    return [
        ("cmk-up", cmk_up_version(), str(Path(__file__).parent)),
        (
            "cmk-dev-site",
            tool_version("cmk-dev-site", dev_install.__file__).removeprefix("v"),
            str(Path(dev_install.__file__).parent),
        ),
        (
            "cmk-dev-deploy",
            f"branch {branch}" if branch else "-",
            str(launcher) if launcher and launcher.is_file() else f"none in {here}",
        ),
        ("zeug_cmk", "-", str(dumps) if dumps else "not found"),
        ("python", platform.python_version(), sys.executable),
    ]


def version_table(rows: Sequence[tuple[str, str, str]]) -> str:
    """The rows of version_info as aligned columns."""
    name_width, version_width = (max(len(row[col]) for row in rows) for col in (0, 1))
    return "\n".join(
        f"{name:<{name_width}}  {version:<{version_width}}  {where}"
        for name, version, where in rows
    )


def version_tip(rows: Sequence[tuple[str, str, str]]) -> Text:
    """The rows of version_info for a tooltip, which is 40 columns wide: name and
    version in bold, the location with $HOME as ~ below it."""
    home = str(Path.home()) + "/"
    return Text("\n").join(
        Text.assemble((f"{name} {version}", "bold"), "\n", where.replace(home, "~/"))
        for name, version, where in rows
    )


CONFLICT_PREVIEW = 5  # existing objects named in a conflict error


def conflict_hint(spec: SiteSpec, what: str) -> str:
    """Why this run refuses, and which of the four layers decided it."""
    return (
        f"{what} already exists on site '{spec.name}' - on_conflict is "
        f"'{spec.on_conflict}' ({spec.on_conflict_from}); set 'defaults: on_conflict: "
        f"overwrite' in the playbook or pass --on-conflict overwrite"
    )


def site_url(spec: SiteSpec) -> str:
    """Where to look at a site: http://localhost/v300/ - it redirects to the GUI."""
    return spec.url.split("/check_mk/", 1)[0] + "/"


Login = tuple[str, str]  # user, secret


def site_logins(spec: SiteSpec) -> tuple[Login, ...]:
    """Who can log into the site's GUI: the REST user, then every user the playbook
    gives a password and does not lock out (`disable_login`)."""
    return (
        (spec.user, spec.secret),
        *(
            (name, str(raw["password"]))
            for name, raw in spec.users.items()
            if "password" in raw and not raw.get("disable_login")
        ),
    )


def login_url(url: str, login: Login) -> str:
    """The login page logging `login` in at once: a development site has the global
    setting `enable_login_via_get` (werk 14261, see enable_login_via_get); any other site
    shows its login form with "Method not allowed".

    >>> login_url("http://localhost/v300/", ("red", "a&b"))
    'http://localhost/v300/check_mk/login.py?_login=1&_username=red&_password=a%26b'
    """
    query = urllib.parse.urlencode({"_login": "1", "_username": login[0], "_password": login[1]})
    return f"{url}check_mk/login.py?{query}"


def site_banner(
    name: str, url: str, logins: Sequence[Login], width: int = 0, *, hint: bool = False
) -> Text:
    """Where a site's GUI is and how to log in - the same in the outcome and its tab;
    the URL and each login link to a login (the URL for the first one); `width` lines
    up several sites; `hint`: the UI, where a right click copies.

    >>> site_banner("v300", "http://localhost/v300/", [("cmkadmin", "cmk")], 6).plain
    'open v300 in browser:   http://localhost/v300/ (creds: cmkadmin / cmk)'
    """
    creds = [
        part
        for idx, login in enumerate(logins)
        for link in [f"link {login_url(url, login)}"]
        for part in (
            (", " if idx else " (creds: ", "dim"),
            (login[0], f"dim italic {link}"),
            (" / ", f"dim {link}"),
            (login[1], f"dim italic {link}"),
        )
    ]
    return Text.assemble(
        "open ",
        (name, "bold"),
        " in browser: " + " " * (width - len(name)),
        (url, f"blue underline link {login_url(url, logins[0]) if logins else url}"),
        *([*creds, (")", "dim")] if creds else []),
        (" (right-click to copy)" if hint else "", "dim"),
    )


class UI(Protocol):
    """Where a run shows itself: the console (PlainUI) or the Textual app (TextualUI)."""

    keeps_debug: ClassVar[bool]  # debug lines are kept for a later toggle, not dropped
    tail_logs: bool = False  # --logs: site logs into the output (the console only)
    has_site_windows: ClassVar[bool] = False  # a tab per site: --deploy=watch, unmanaged sites
    # what a pause does with an ApplyRequest the app sent (run_stages sets it)
    on_request: Callable[[ApplyRequest], None] | None = None

    def write(self, text: RenderableType, *, debug: bool = False) -> None: ...
    def status(self, msg: str, *, live: bool = True) -> None: ...
    def stop_status(self) -> None: ...
    def row(self, row: Row) -> None: ...
    def planned(self, items: list[tuple[tuple[str, ...], int]]) -> None: ...
    def pause(self, stage: str, then: str, *, final: bool = False, keep: bool = False) -> bool: ...
    def sudo_password(self, attempt: int) -> str | None: ...
    def abort_requested(self) -> bool: ...
    def site_up(
        self,
        site: str,
        version: str,
        url: str,
        checkout: Path | None,
        log: Log,
        logins: tuple[Login, ...] = (),
    ) -> None: ...
    def site_down(self, site: str) -> None: ...
    def site_ready(self, site: str) -> None: ...
    def stop_tails(self) -> None: ...
    def problem(
        self, title: str, lines: list[str], implications: str, *, ok: bool = False
    ) -> None: ...
    def ask(self, title: str, question: str, yes: str = "yes", no: str = "no") -> bool: ...
    def can_ask(self) -> bool:
        return True

    def demo(self, text: str, kind: str) -> None: ...
    def complaint(self, text: str, kind: str) -> None: ...


class PlainUI(UI):
    """The console: rich text on stderr, a spinner on a terminal, input() for pauses."""

    keeps_debug: ClassVar[bool] = False

    def __init__(self, *, color: bool | None = None) -> None:
        """`color` forces colour on or off; None lets rich decide from the terminal."""
        self.console = Console(
            stderr=True,
            force_terminal=color,
            soft_wrap=True,
            markup=False,
            highlight=False,
            emoji=False,
        )
        self._status: Any = None
        self._tails: dict[str, Tail] = {}

    @override
    def write(self, text: RenderableType, *, debug: bool = False) -> None:
        self.console.print(text)

    @override
    def status(self, msg: str, *, live: bool = True) -> None:
        # a spinner is a live display: it repaints over whatever a child of
        # ours writes to the terminal, a sudo password prompt included
        if not live or not self.console.is_terminal:
            self.stop_status()
            return
        if self._status is None:
            self._status = self.console.status(Text(msg))
            self._status.start()
        else:
            self._status.update(Text(msg))

    @override
    def stop_status(self) -> None:
        if self._status is not None:
            self._status.stop()
            self._status = None

    @override
    def row(self, row: Row) -> None:
        pass

    @override
    def planned(self, items: list[tuple[tuple[str, ...], int]]) -> None:
        pass  # the console reports what happened, not what is about to

    @override
    def pause(self, stage: str, then: str, *, final: bool = False, keep: bool = False) -> bool:
        """True when the answer asks to keep everything standing (k at the final pause)."""
        if not sys.stdin.isatty():
            return False  # nobody there to press Enter
        self.stop_status()
        flush_input()
        alert(f"{stage} done - Enter to {then}")
        # Ctrl-C ends the run the way Enter at the final pause does, so it is only
        # worth a mention between phases; k is the one way out that keeps it all
        choice = (
            ("" if keep else ", k + Enter to keep everything standing")
            if final
            else ", Ctrl-C to abort" + ("" if keep else " (reverts too)")
        )
        answer = input(f"   {stage} done - Enter to {then}{choice} ")
        return final and not keep and answer.strip().lower() == "k"

    @override
    def sudo_password(self, attempt: int) -> str | None:
        return None  # sudo asks on the terminal itself

    @override
    def abort_requested(self) -> bool:
        return False

    tail_logs = False  # --logs; the console has no window, so the lines join the output

    @override
    def site_up(
        self,
        site: str,
        version: str,
        url: str,
        checkout: Path | None,
        log: Log,
        logins: tuple[Login, ...] = (),
    ) -> None:
        if not self.tail_logs or site in self._tails:
            return
        log.sudo.prime(log)  # the logs belong to the site user
        self._tails[site] = Tail(
            site, log.sudo.prefix(), lambda source, line: log.proc(f"{site} {source}", line)
        )

    @override
    def site_down(self, site: str) -> None:
        if tail := self._tails.pop(site, None):
            tail.stop()

    @override
    def site_ready(self, site: str) -> None:
        pass  # the outcome box says where to go

    @override
    def stop_tails(self) -> None:
        for site in list(self._tails):
            self.site_down(site)

    @override
    def problem(self, title: str, lines: list[str], implications: str, *, ok: bool = False) -> None:
        self.stop_status()
        body = Text("\n".join([*lines, "", implications]))
        panel = Panel(body, title=title, border_style="green" if ok else "red", title_align="left")
        self.console.print(panel, soft_wrap=False)  # soft wrap would crop the box

    @override
    def ask(self, title: str, question: str, yes: str = "yes", no: str = "no") -> bool:
        if not self.can_ask():
            return False  # nobody there to answer: the cautious way
        self.stop_status()
        flush_input()
        alert(title)
        keys = "[y/N]" if (yes, no) == ("yes", "no") else f"[y: {yes} / N: {no}]"
        return input(f"   {title}: {question} {keys} ").strip().lower() in {"y", "yes"}

    @override
    def can_ask(self) -> bool:
        return sys.stdin.isatty()

    @override
    def demo(self, text: str, kind: str) -> None:
        self.stop_status()
        delay = typing_seconds(text, SETTINGS.demo_speed, kind) / max(len(text), 1)
        for char in text:
            self.console.print(Text(char, style=DEMO_STYLES[kind]), end="")
            time.sleep(delay)
        self.console.print()

    @override
    def complaint(self, text: str, kind: str) -> None:
        """The log line is all the console has."""


class Sudo:
    """Root for one run.

    With a password (the TUI asks once) it is used solely to validate -
    `sudo -S -p '' -v` - and a keep-alive repeats that every few minutes, so
    every real command can run `sudo -n` and children like cmk-dev-install
    find a fresh timestamp. Without one (plain console) sudo prompts itself.
    """

    KEEPALIVE = 240

    def __init__(self) -> None:
        """Nothing primed yet: the first privileged step asks."""
        self.password: str | None = None
        self.primed = False
        self.askpass = False  # primed through SUDO_ASKPASS: every call may ask the helper
        self.silent = False  # primed from a live timestamp or NOPASSWD: nothing was asked
        self.waited = 0.0  # seconds in prime(), the prompt included: Log.timed leaves it out
        self._stop = threading.Event()
        self._keeper: threading.Thread | None = None

    def prime(self, log: Log) -> None:
        """Root for what comes next, asked for here rather than inside a child.

        Called before every privileged step: a child that prompts does it over
        whatever is on screen, and the run just looks stuck.
        """
        started = time.monotonic()
        try:
            self._prime(log)
        finally:
            self.waited += time.monotonic() - started

    def _prime(self, log: Log) -> None:
        if not SETTINGS.privileged:
            raise CmkUpError("--no-privileged: this step needs root - it should have been skipped")
        if self.primed:
            self._refresh(log)
            if self._keeper is not None:  # stopped by an earlier run or --rm: back on
                self._keep_alive()
            return
        if self._prime_detached(log):
            return
        for attempt in range(3):
            password = log.ui.sudo_password(attempt)
            if password is None:
                log.stop_status()  # the password prompt needs the terminal
                log.debug("root access needed - sudo may ask for your password")
                alert("sudo needs your password")
                flush_input()
                if subprocess.run(["sudo", "-v"], check=False).returncode != 0:
                    raise CmkUpError("sudo: no valid password")
                self.primed = True
                # asked once, at the start: without this the timestamp expires
                # mid-run and a child asks again behind whatever is on screen
                self._keep_alive()
                return
            if self._validate(password):
                self.password = password
                self.primed = True
                self._keep_alive()
                return
            log.warning("sudo did not accept the password")
        raise CmkUpError("sudo: no valid password after 3 attempts")

    def _prime_detached(self, log: Log) -> bool:
        """Root without asking: SUDO_ASKPASS, or a live timestamp/NOPASSWD rule; else a clear no.

        True when primed this way; False when there is a terminal and the usual
        asking applies - only then does anything alert or ask.
        """
        if os.environ.get("SUDO_ASKPASS"):
            if subprocess.run(["sudo", "-A", "-v"], check=False).returncode != 0:
                raise CmkUpError("sudo: the SUDO_ASKPASS helper did not produce a valid password")
            self.askpass = self.primed = True
            log.debug("sudo primed through SUDO_ASKPASS")
            self._keep_alive()
            return True
        if subprocess.run(["sudo", "-n", "-v"], capture_output=True, check=False).returncode == 0:
            self.primed = self.silent = True
            log.debug("sudo primed from a live timestamp or a NOPASSWD rule - nothing to ask")
            self._keep_alive()
            return True
        if sys.stdin.isatty() or not isinstance(log.ui, PlainUI):
            return False
        raise CmkUpError(
            "root is needed and there is no terminal to ask for the password - set "
            "SUDO_ASKPASS to a helper that prints it, or run with --no-privileged"
        )

    def _refresh(self, log: Log) -> None:
        """Make the timestamp fresh again, asking on a clear screen if need be."""
        if self.password:
            self._validate(self.password)
            return
        stale = subprocess.run(["sudo", "-n", "-v"], capture_output=True, check=False).returncode
        if not stale:
            return
        if self.silent:  # nothing was asked at the start: ask the usual way (the TUI dialog)
            self.primed = self.silent = False
            self._prime(log)  # inside prime() already: its clock counts the prompt once
            return
        log.stop_status()
        log.warning("sudo wants your password again")
        alert("sudo wants your password again")
        flush_input()
        subprocess.run(["sudo", "-v"], check=False)

    @staticmethod
    def _validate(password: str) -> bool:
        proc = subprocess.run(
            ["sudo", "-S", "-p", "", "-v"],
            input=password + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0

    def _keep_alive(self) -> None:
        """Start the keep-alive unless it runs; each start gets its own stop event,
        so one that is still winding down from stop() cannot be revived by it."""
        if self._keeper is not None and self._keeper.is_alive() and not self._stop.is_set():
            return
        self._stop = threading.Event()
        self._keeper = threading.Thread(target=self._keepalive, args=(self._stop,), daemon=True)
        self._keeper.start()

    def _keepalive(self, stop: threading.Event) -> None:
        while not stop.wait(self.KEEPALIVE):
            if self.password:
                self._validate(self.password)
            else:  # primed on the terminal: refresh it, never prompt
                subprocess.run(["sudo", "-n", "-v"], capture_output=True, check=False)

    def stop(self) -> None:
        self._stop.set()

    def prefix(self) -> list[str]:
        if self.askpass:
            return ["sudo", "-A"]
        # -n whenever nothing has to be typed: a child must never prompt behind the screen
        return ["sudo", "-n"] if self.password or self.silent else ["sudo"]


# --complain: what Checkmk could offer so that a step needs no workaround, said once per
# run where cmk-up does that step; checked against Checkmk master (2026-11)
COMPLAINT_STYLE: Final = "italic orange1"  # in the log; the tab colours them by kind
COMPLAINT_KINDS: Final = {  # kind -> (legend word, colour in the findings tab)
    "security": ("security", "red"),
    "robustness": ("robustness", "orange1"),
    "performance": ("performance", "green"),
    "api": ("API", "dodger_blue1"),
    "ui": ("UI", "cyan"),
    "dev": ("dev-only", "grey62"),  # tools around Checkmk, not the product
}
COMPLAINTS: Final[dict[str, tuple[str, str]]] = {
    "rule_position": (
        "api",
        (
            "Creating a rule takes no position and puts it at the bottom of its "
            "folder, so a host's datasource program needs a second request to move it above "
            "folder-wide ones. A `position` on rule creation would make it one atomic step."
        ),
    ),
    "site_login": (
        "robustness",
        (
            "The site connection login answers 204 but keeps a secret it already "
            "holds, so a recreated remote stays unreachable until an explicit logout. Replacing the "
            "secret, or saying that it was kept, would spare the guesswork."
        ),
    ),
    "relations": (
        "api",
        (
            "Host relations are neither readable nor writable over the public REST API: "
            "cmk-up drives the internal relation detection with helper labels and reads the result "
            "from the core's custom variable. A public host attribute would make it one request."
        ),
    ),
    "global_settings": (
        "security",
        (
            "Global settings have no public REST endpoint, so cmk-up merges the config "
            "domain's global.mk as the site user. Master's internal one takes a value only in the "
            "GUI form's JSON, where a legacy ValueSpec (the icon of a custom icon) is a set of HTML "
            "form variables. A public endpoint taking the stored value would need no root and "
            "would validate it."
        ),
    ),
    "shadow": (
        "security",
        (
            "Shadow objects can only be loaded from a .mk file plus `cmk -O`, and their "
            "states only set through livestatus as the site user. A REST endpoint would make "
            "one-way distributed setups scriptable without root."
        ),
    ),
    "dumps": (
        "security",
        (
            "Agent output or an SNMP walk for a test host can only come from a file inside "
            "the site, written as the site user. Uploading it over REST would let a test feed a "
            "host without root."
        ),
    ),
    "reschedule": (
        "security",
        (
            "No REST endpoint checks a service now, so cmk-up sends livestatus commands "
            "as the site user - one per service, because the CMC has no "
            "SCHEDULE_FORCED_HOST_SVC_CHECKS and only notes 'Ignoring non-implemented command' in "
            "cmc.log. A REST action 'check these now' would make verifying fast without root."
        ),
    ),
    "activation_result": (
        "robustness",
        (
            "Waiting for an activation ends with 204 'completed' also when a site's sync failed; "
            "the failure is only in the activation run's status_per_site, one more request away. "
            "Ending the wait with the outcome would make a failed activation unmissable."
        ),
    ),
    "bulk_partial": (
        "robustness",
        (
            "A bulk host creation in which some hosts fail answers 400 Bad Request although the "
            "others were created (ext.succeeded_hosts), which reads like a rollback. A "
            "multi-status answer would tell callers what really happened."
        ),
    ),
    "rule_markers": (
        "api",
        (
            "Rules carry no labels or other machine-readable metadata, so cmk-up finds its own "
            "rules by a marker in their description, which anyone can edit away. Labels or an "
            "owner field on rules would make tool-made rules safe to find and remove."
        ),
    ),
    "role_permissions": (
        "api",
        (
            "A role is written as {permission: yes|no|default} but read back as the list of "
            "its effective permissions, so an explicit 'no' cannot be told from 'not granted by "
            "the base role'. Answering with what was written would let roles round-trip."
        ),
    ),
    "bi_compile": (
        "api",
        (
            "aggregation_state answers 503 until the 60 s compile job has run, so the "
            "only way to wait for fresh BI results is polling. A compile action or a "
            "wait-for-completion, like activation has, would replace the guessing."
        ),
    ),
    "bi_probe": (
        "api",
        (
            "A BI object that exists answers a POST with 404, and one that is missing answers a "
            "PUT with 404 too, so every BI write needs a GET first. 409 for the one and 404 "
            "for the other, as elsewhere, would make create-or-update one request."
        ),
    ),
    "bi_shapes": (
        "api",
        (
            "A BI pack answers as a domain object (fields in `extensions`, `id` beside them), "
            "BI rules and aggregations answer flat, and the pack's PUT refuses the `id` its "
            "GET returns. One shape whose GET can be PUT back would make updates safe."
        ),
    ),
    "gui_discovery": (
        "ui",
        (
            "The service discovery page renders 'Accept all' disabled and enables it only once "
            "its background scan has answered and something is left to accept, while the menu "
            "bar is swapped in by AJAX. No stable marker says 'scanning', 'nothing to accept' or "
            "'scan failed', so a script can only wait and time out. Such a marker would let GUI "
            "automation wait for the right thing."
        ),
    ),
    "gui_selectors": (
        "ui",
        (
            "GUI form fields can only be addressed by internal names "
            "(bi_pack_p_id, rule_p_nodes_1_sel), which follow the code's structure. Stable "
            "automation ids would keep scripted GUI runs alive across refactorings."
        ),
    ),
    "trial_gate": (
        "ui",
        (
            "A new site sends every admin to the trial mode selection before any other page, "
            "and nothing decides it ahead (no REST endpoint, no site setting). A documented way "
            "to decide it at site creation would let scripted GUI runs and tests start at once."
        ),
    ),
    "enroll_shipped": (
        "api",
        (
            "Rules carry no 'shipped with Checkmk' flag, so an export recognises "
            "the defaults by comment, description or a list of known ids. A flag would separate a "
            "user's configuration from the defaults reliably."
        ),
    ),
    "stale_tmp": (
        "robustness",
        (
            "`omd start` keeps a tmpfs a crash left mounted, and stunnel's init script removes "
            "its stale pid file but not its socket `tmp/run/live-tls`, so the start fails with "
            "'Address already in use'. Removing the socket with the pid file would spare the "
            "stop, umount and second start."
        ),
    ),
    "omd_rm": (
        "robustness",
        (
            "`omd rm` stops the site and only then gives up on a leftover site process "
            "(without --kill), leaving a stopped site with its user and mounts behind. Checking "
            "before stopping would leave it as it was."
        ),
    ),
    "cmk_n_exit": (
        "robustness",
        (
            "`cmk -n` exits with the state of the host's Check_MK service (1 WARN, 2 CRIT, "
            "3 UNKNOWN), and a crash exits 3 as well, so a caller cannot tell 'the host has a "
            "problem' from 'the command failed'. A distinct exit code for failures would make "
            "it scriptable."
        ),
    ),
    "dev_install": (
        "dev",
        (
            "cmk-dev-install captures each command's output and logs it at DEBUG once the "
            "command has ended, on a logger without a handler: cmk-up adds one and still sees "
            "nothing while apt-get runs for minutes. Streaming the output would show progress."
        ),
    ),
    "devsite_exit": (
        "dev",
        (
            "cmk-dev-site reported a failure and still exited 0, so cmk-up has to look for "
            "'Failed to' in its output. A non-zero exit code would make failures unmissable."
        ),
    ),
}

# --complain: how long a step may take, as seconds for the step plus seconds per item,
# before it is named as slow (a site step only when the whole site setup is) - what Checkmk could manage, not what it does today; the time
# spent at the sudo prompt does not count, and nothing is timed with --demo (it types)
DURATIONS: Final[dict[str, tuple[float, float]]] = {
    "site setup": (15, 0),  # everything before the verification; under it, all is fine
    "creating roles": (0.5, 0.5),
    "creating contact groups": (0.5, 0.5),
    "creating host groups": (0.5, 0.5),
    "creating host tag groups": (0.5, 0.5),
    "creating service groups": (0.5, 0.5),
    "creating time periods": (0.5, 0.5),
    "creating users": (0.5, 0.5),
    "setting user profiles": (0.5, 0.5),
    "creating hosts": (5, 0.1),  # a big thing internally, and rare
    "storing host relations": (5, 1),
    "writing agent data rules": (0.5, 0.5),
    "creating rules": (0.5, 0.5),
    "writing global settings": (2, 0),
    "enabling login via GET": (2, 0),
    "staging dump and walk files": (2, 0.2),
    "activating changes": (10, 0),
    "discovering services": (5, 1),
    "applying BI": (5, 0),
    "verifying": (15, 0),
    "omd create": (15, 0),
    "omd start": (15, 0),
    "omd stop": (10, 0),
    "omd rm": (15, 0),
    "installing": (120, 0),  # download and apt-get install
    "removing": (60, 0),
}


def roughly(seconds: float) -> str:
    """A time budget the way one would say it.

    >>> roughly(0.5), roughly(2.3), roughly(15), roughly(120)
    ('under a second', 'a few seconds', 'under 15 seconds', 'a few minutes')
    """
    return next(
        words
        for limit, words in (
            (1, "under a second"),
            (5, "a few seconds"),
            (15, "under 15 seconds"),
            (60, "under a minute"),
            (math.inf, "a few minutes"),
        )
        if seconds <= limit
    )


class Log:
    """Everything a human sees goes through `ui`: the console or the Textual app.

    Colours: green ok, yellow warning, red error, dim for dry-run and debug.
    Output of invoked processes is cyan (their stdout, marked '>') and
    magenta (their stderr, marked '!').
    """

    STYLES: ClassVar[dict[str, str]] = {
        "err": "red",
        "warn": "yellow",
        "ok": "green",
        "dim": "dim",
        "hdr": "bold",
        "out": "cyan",
        "errout": "magenta",
        "complain": COMPLAINT_STYLE,
    }

    def __init__(
        self, *, verbose: bool = False, color: bool | None = None, ui: UI | None = None
    ) -> None:
        """`verbose` shows the debug lines; `ui` is where it all goes, the console by default."""
        self.verbose = verbose
        self.ui: UI = ui if ui is not None else PlainUI(color=color)
        self.sudo = Sudo()
        self.started = time.time()
        # site -> sudoers drop-in this run installed for cmk-dev-deploy (see deploy_setup)
        self.sudoers_installed: dict[str, str] = {}
        # the ticker: what the status says, since when, and the thread that
        # counts the seconds into it
        self._status_msg = ""
        self._status_since = time.time()
        self._tick_stop = threading.Event()
        self._ticker: threading.Thread | None = None
        self._file = SETTINGS.log_file.open("a", encoding="utf-8") if SETTINGS.log_file else None
        self.browser = Demo(self)  # --demo's GUI side; does nothing without it
        self.complained: set[str] = set()
        self._held: list[tuple[str, str]] | None = None  # slow steps, see timed()

    def to_file(self, text: str) -> None:
        """One line into --log-file, with the wall-clock time; a no-op without one."""
        if self._file is not None:
            now = time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
            self._file.write(f"{now} {text}\n")
            self._file.flush()

    def stamp(self) -> Text:
        """How long the run has been going, in front of every line it writes."""
        elapsed = int(time.time() - self.started)
        return Text(f"{elapsed // 60:02d}:{elapsed % 60:02d} ", style="dim")

    def _emit(self, style: str, prefix: str, msg: str, *, debug: bool = False) -> None:
        self.to_file(prefix + msg)
        self.ui.write(
            self.stamp() + Text(prefix + msg, style=self.STYLES.get(style, "")), debug=debug
        )

    def head(self, msg: str) -> None:
        self.ui.write(Text(""))  # the blank line goes before the stamp, not after it
        self._emit("hdr", "", f"== {msg}")
        self.demo(f"── {msg}", "next")

    def info(self, msg: str) -> None:
        self._emit("", "   ", msg)

    def good(self, msg: str) -> None:
        self._emit("ok", "   ", msg)

    def warning(self, msg: str) -> None:
        self._emit("warn", " ! ", msg)

    def error(self, msg: str) -> None:
        self._emit("err", " E ", msg)

    def debug(self, msg: str) -> None:
        # the TUI keeps debug lines and shows them once 'd' is pressed
        if not (self.verbose or self.ui.keeps_debug):
            self.to_file("   . " + msg)  # the file always has them
        else:
            self._emit("dim", "   . ", msg, debug=True)

    def dry(self, msg: str, *, shown: bool = False) -> None:
        """What a dry run would do; into --demo's transcript too, unless `shown` there."""
        self._emit("dim", "  ~ ", msg)
        if not shown:
            self.demo(f"$ {msg}", command_kind(msg))

    def demo(self, text: str, kind: str) -> None:
        """One line of --demo's transcript (`kind` a key of DEMO_STYLES), typed out; returns
        once it is, so the browser waits for the terminal. A no-op without --demo."""
        if SETTINGS.demo is not None:
            self.browser.hold()
            self.to_file(f"demo {text}")
            self.ui.demo(text, kind)

    def complain(self, key: str, kind: str = "", text: str = "") -> None:
        """--complain: COMPLAINTS[key] (or `kind` and `text`), once per run, into the log
        and the findings tab."""
        if SETTINGS.complain and key not in self.complained:
            self.complained.add(key)
            kind, text = (kind, text) if text else COMPLAINTS[key]
            self._emit("complain", " ✎ ", text)
            self.ui.complaint(text, kind)

    @contextmanager
    def timed(self, step: str, label: str, count: int = 1, *, gate: bool = False) -> Iterator[None]:
        """--complain: says so when what runs inside takes longer than DURATIONS[step]
        allows for `count` items. A `gate` holds back the findings of the steps inside it and
        says them only when it is slow itself: a fast site setup has no slow steps."""
        started, waited = time.monotonic(), self.sudo.waited
        outer, self._held = self._held, ([] if gate else self._held)
        try:
            yield
        finally:
            inner, self._held = (self._held or []) if gate else [], outer
        took = time.monotonic() - started - (self.sudo.waited - waited)
        base, each = DURATIONS[step]
        limit = base + each * count
        if took <= limit or SETTINGS.demo:
            return
        note = (f"slow {label}", f"{label} should take {roughly(limit)} but took {took:.1f} s.")
        if self._held is not None:
            self._held.append(note)
            return
        for key, text in [note, *inner]:
            self.complain(key, "performance", text)

    def proc(self, name: str, line: str, *, stderr: bool = False) -> None:
        """One line of an invoked process' output, stripped of its control codes."""
        style = self.STYLES["errout" if stderr else "out"]
        prefix = f"   {name}{'!' if stderr else '>'} "
        self.to_file(prefix + clean_line(line).plain)
        self.ui.write(self.stamp() + Text(prefix, style=style) + clean_line(line))

    def status(self, msg: str, *, live: bool = True) -> None:
        """What is being done right now; also the checkpoint where an abort lands.

        `live` is false while a child process runs: the console must not hold
        a spinner over a terminal the child may want to ask something on.
        """
        if self.ui.abort_requested():
            raise KeyboardInterrupt
        self._status_msg = msg if live else ""
        self._status_since = time.time()
        if live:
            self._start_ticker()
        self.ui.status(msg, live=live)

    def progress(self, msg: str) -> None:
        """A child's transient line, from its pump thread: the status, no abort check."""
        self._status_msg = msg
        self._status_since = time.time()
        self.ui.status(msg, live=True)

    def _start_ticker(self) -> None:
        if self._ticker is None or not self._ticker.is_alive():
            self._tick_stop = threading.Event()
            self._ticker = threading.Thread(target=self._tick, daemon=True)
            self._ticker.start()

    def _tick(self) -> None:
        """Count the seconds into the current status.

        A wait that has nothing else to report at least reports that it is
        still waiting, and for how long - a spinner alone only says the
        process is alive, not that this step is.
        """
        stop = self._tick_stop
        while not stop.wait(1.0):
            waited = int(time.time() - self._status_since)
            if (msg := self._status_msg) and waited >= STATUS_TICK_AFTER:
                with suppress(Exception):  # a repaint must never break a run
                    self.ui.status(f"{msg} ({waited}s)", live=True)

    def stop_status(self) -> None:
        """Before reading from the terminal or writing to stdout."""
        self._status_msg = ""  # before the ticker can paint over what follows
        self._tick_stop.set()
        self.ui.stop_status()

    def row(self, row: Row) -> None:
        self.ui.row(row)

    def planned(self, items: list[tuple[tuple[str, ...], int]]) -> None:
        """What the run is about to do, for a UI that can show it up front."""
        self.ui.planned(items)

    def run(
        self,
        cmd: list[str],
        name: str,
        what: str,
        *,
        feed: str | None = None,
        sink: Callable[[str, bool], None] | None = None,
    ) -> str:
        r"""Run cmd and stream its stdout (cyan) and stderr (magenta) into the log.

        Nothing a child says is swallowed. The spinner stays up: callers prime
        sudo first, so a child no longer asks anything of its own accord - and
        `live=False` is there for the moments we do the asking ourselves.

        A fragment around a carriage return is a progress update repainting one
        line, not a line of its own: it moves the status and stays out of the
        log. It is shown the moment it is written - cmk-dev-install puts the \r
        in front of its step name and only ends the line when the step is over.

        Returns the stdout; raises CmkUpError when the command fails.
        """
        shown = " ".join(shlex.quote(a) if len(a) <= SHOWN_ARG_MAX else "<program>" for a in cmd)
        self.debug(f"$ {shown}")
        self.demo(
            f"$ {shown}" + (f"  # {what}" if "<program>" in shown else ""), command_kind(shown)
        )
        self.status(what)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if feed is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        child = _Child(self, name, what, sink)
        pumps = [
            threading.Thread(target=_Pipe(child, stderr=False).drain, args=(proc.stdout,)),
            threading.Thread(target=_Pipe(child, stderr=True).drain, args=(proc.stderr,)),
        ]
        for pump in pumps:
            pump.start()
        if feed is not None and proc.stdin is not None:
            proc.stdin.write(feed.encode("utf-8"))
            proc.stdin.close()
        rc = proc.wait()
        for pump in pumps:
            pump.join()
        if rc != 0:
            raise CmkUpError(f"{what} failed (rc={rc})")
        return "\n".join(child.captured)

    def box(self, renderable: RenderableType) -> None:
        """A rich renderable rather than a line - the outcome panel."""
        self.ui.write(renderable)

    def pause(self, stage: str, then: str, *, final: bool = False, keep: bool = False) -> bool:
        """True when the answer asks to keep everything standing."""
        self._status_msg = ""  # or the ticker paints the last status over the prompt
        return self.ui.pause(stage, then, final=final, keep=keep)

    def site_up(
        self,
        site: str,
        version: str,
        url: str,
        checkout: Path | None = None,
        logins: tuple[Login, ...] = (),
    ) -> None:
        """A site answers: whoever shows the run may now show the site (`login`: user / secret)."""
        self.ui.site_up(site, version, url, checkout, self, logins)

    def site_ready(self, site: str) -> None:
        """A site's setup stands: whoever shows the run may bring it to the front."""
        self.ui.site_ready(site)

    def site_down(self, site: str) -> None:
        self.ui.site_down(site)

    def problem(self, title: str, lines: list[str], implications: str, *, ok: bool = False) -> None:
        """Something went wrong that a log line would hide (or, `ok`, the run is through):
        whoever shows the run says so."""
        self.ui.problem(title, lines, implications, ok=ok)

    def ask(self, title: str, question: str, yes: str = "yes", no: str = "no") -> bool:
        """A yes/no decision only a human can take, `yes` and `no` its answers' labels; no
        without one."""
        self._status_msg = ""
        return self.ui.ask(title, question, yes, no)


_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")


# what cmk-dev-install's step names hide, keyed by how the step's line starts;
# a wording change costs the note, not the run
PROGRESS_NOTES: Final = {
    "Install package": "apt-get install: dpkg unpacks the package, postinst compiles it - minutes",
    "Remove package": "an older build of that version: rm -rf, then apt-get purge, if any",
    "Verify hash": "sha256 over the downloaded package",
}
# a line a child marks this way is a debug line, not output (see _INSTALL_CHILD)
CHILD_DEBUG: Final = "~debug~ "
_BREAK = re.compile(r"\r\n|\r|\n")


def progress_status(fragment: str) -> str:
    """A child's transient line as a status line: a bar when it carries a percentage.

    cmk-dev-install writes `INFO: Downloading... 42.17% (11.83 MB/s)` per
    chunk, repainting one line. Matched by shape, not by wording: a
    percentage anywhere draws the bar, a known step name gets what it hides,
    anything else is shown as it is.
    """
    text = re.sub(r"^[A-Z]+: ", "", clean_line(fragment).plain.strip())
    if not (match := _PERCENT.search(text)):
        note = next((n for start, n in PROGRESS_NOTES.items() if text.startswith(start)), "")
        return f"{text} - {note}" if note and not text.endswith("OK") else text
    pct = min(100.0, float(match.group(1)))
    filled = round(pct / 5)
    head = text[: match.start()].rstrip(" .")
    rest = text[match.end() :].strip(" ()")
    return f"{head}  [{'█' * filled}{'░' * (20 - filled)}]  {pct:3.0f}%  {rest}".rstrip()


SHOWN_ARG_MAX = 80  # longer arguments are programs fed to -c: shown as <program>


class _Child:
    """Where one child's lines go: the log (or a site window), and its captured stdout."""

    def __init__(
        self, log: Log, name: str, what: str, sink: Callable[[str, bool], None] | None
    ) -> None:
        """`name` marks its lines, `what` is the status; `sink` replaces the log if given."""
        self.log, self.name, self.what, self.sink = log, name, what, sink
        self.captured: list[str] = []

    def line(self, text: str, *, stderr: bool) -> None:
        if not stderr and text.startswith(CHILD_DEBUG):
            self.log.debug(f"{self.name}: {clean_line(text[len(CHILD_DEBUG) :]).plain}")
            return
        if not stderr:
            self.captured.append(text)
        if self.sink is not None:  # a site window's command, not the run's log
            self.sink(text, stderr)
        else:
            self.log.proc(self.name, text, stderr=stderr)


class _Pipe:
    """One of a child's two pipes: raw chunks in, lines and progress repaints out."""

    def __init__(self, child: _Child, *, stderr: bool) -> None:
        """Nothing read yet; `stderr` says which of the two pipes this is."""
        self.child, self.stderr = child, stderr
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.buf, self.repainting, self.shown = "", False, ""

    def drain(self, stream: IO[bytes]) -> None:
        # raw chunks, not lines: a line reader would hold back the one fragment
        # that matters until the child is already done with it
        while chunk := os.read(stream.fileno(), 4096):  # what is there, up to 4 KiB
            self._feed(self.decoder.decode(chunk))
        self.buf += self.decoder.decode(b"", final=True)
        if self.buf.endswith("\r"):
            self._progress(self.buf[:-1])
        elif self.buf:
            self._line(self.buf)  # a last line without its newline

    def _feed(self, text: str) -> None:
        self.buf += text
        while (brk := _BREAK.search(self.buf)) is not None:
            if brk.group() == "\r" and brk.end() == len(self.buf):
                break  # maybe the first half of a \r\n
            segment, self.buf = self.buf[: brk.start()], self.buf[brk.end() :]
            if brk.group() == "\r":
                self._progress(segment)
                self.repainting = True
            else:
                self._line(segment)
                self.repainting = False
        if self.repainting and self.buf.rstrip("\r"):
            self._progress(self.buf.rstrip("\r"))

    def _progress(self, fragment: str) -> None:
        if (text := progress_status(fragment)) and text != self.shown:
            self.shown = text
            self.child.log.progress(f"{self.child.what}: {text}")

    def _line(self, text: str) -> None:
        if self.shown:  # the repainted line got its newline: the status is ours again
            self.shown = ""
            self.child.log.progress(self.child.what)
        self.child.line(text, stderr=self.stderr)


# --------------------------------------------------------------------------- site windows
#
# Once a site answers, its logs are worth watching and its `omd` worth
# reaching. Both need root or the site user, so everything here goes through
# the primed sudo; nothing writes into the site. A tail and a deploy watcher
# are the two long-lived children this tool ever starts, each in its own
# process group so it can be stopped as a whole.

LOG_CLUTTER = re.compile(r"sidebar_|ajax_sidebar_")  # the badge every 3 s, the snapins
SITE_LOGS = {  # short name -> path inside the site; tail -F waits for the missing ones
    "web": "var/log/web.log",
    "access": "var/log/apache/access_log",
    "error": "var/log/apache/error_log",
    "cmc": "var/log/cmc.log",
    "nagios": "var/log/nagios.log",
}
# a site log line's level, per log in its own format: (errors, warnings)
LOG_LEVELS: Final = {
    "web": (re.compile(r"\[(?:40|50)\]"), re.compile(r"\[30\]")),  # Python's numeric levels
    "access": (re.compile(r'" 5\d\d '), re.compile(r"(?!)")),  # 5xx answers only, 404s abound
    "error": (
        re.compile(r"\[[\w]*:?(?:error|crit|alert|emerg)\]", re.IGNORECASE),
        re.compile(r"\[[\w]*:?warn\]", re.IGNORECASE),
    ),
    "cmc": (re.compile(r"^\S+ \S+ \[[0-3]\]"), re.compile(r"^\S+ \S+ \[4\]")),  # syslog levels
    "nagios": (re.compile(r"\] Error:"), re.compile(r"\] Warning:")),  # not the alerts
}


def log_level(source: str, line: str) -> str | None:
    """Errors ("e") and warnings ("w") in a line of one of the SITE_LOGS, else None.

    >>> [log_level(s, line) for s, line in (
    ...     ("web", "2026-11-03 14:00:00,123 [40] [cmk.web 42] boom"),
    ...     ("web", "2026-11-03 14:00:00,123 [30] [cmk.web 42] hm"),
    ...     ("web", "2026-11-03 14:00:00,123 [20] [cmk.web 42] an error, told as info"),
    ...     ("access", '::1 - - [03/Nov/2026] "GET /v300/check_mk/x.py HTTP/1.1" 500 12'),
    ...     ("access", '::1 - - [03/Nov/2026] "GET /v300/check_mk/error.py HTTP/1.1" 404 9'),
    ...     ("error", "[Tue Nov 03 14:00:00 2026] [php:error] [pid 1] oops"),
    ...     ("error", "[Tue Nov 03 14:00:00 2026] [core:warn] [pid 1] hm"),
    ...     ("cmc", "2026-11-03 14:00:00 [3] [core 1] failed"),
    ...     ("cmc", "2026-11-03 14:00:00 [4] [core 1] slow"),
    ...     ("cmc", "2026-11-03 14:00:00 [5] [core 1] error in a notice"),
    ...     ("nagios", "[1762178400] Error: no such host"),
    ...     ("nagios", "[1762178400] SERVICE ALERT: h;s;CRITICAL;HARD;1;down"),
    ...     ("cmd", "error everywhere"))]
    ['e', 'w', None, 'e', None, 'e', 'w', 'e', 'w', None, 'e', None, None]
    """
    errors, warnings = LOG_LEVELS.get(source, (None, None))
    return (
        None
        if errors is None or warnings is None or line.startswith("! ")  # cmk-up's own
        else "e"
        if errors.search(line)
        else "w"
        if warnings.search(line)
        else None
    )


TAB_COLOURS: Final = {"up": "bright_blue", "down": "#f5f5dc", "failed": "red"}  # beige


def tab_label(site: str, *, state: str, counts: Counter[str]) -> Text:
    """A site tab's title in its state's colour (`TAB_COLOURS`: up, down, failed to start),
    bold with its log's warnings and errors.

    >>> [(t.plain, str(t.style)) for t in (
    ...     tab_label("v300", state="up", counts=Counter()),
    ...     tab_label("v300", state="up", counts=Counter(w=24, e=3)),
    ...     tab_label("v300", state="down", counts=Counter(e=1)),
    ...     tab_label("v300", state="failed", counts=Counter()))]
    ... # doctest: +NORMALIZE_WHITESPACE
    [('v300', 'bright_blue'), ('v300 (24w/3e)', 'bright_blue bold'),
     ('v300 (down, 0w/1e)', '#f5f5dc bold'), ('v300 (start failed)', 'red')]
    """
    counted = f"{counts['w']}w/{counts['e']}e" if counts["w"] or counts["e"] else ""
    said = {"up": "", "down": "down", "failed": "start failed"}[state]
    notes = ", ".join(note for note in (said, counted) if note)
    style = f"{TAB_COLOURS[state]}{' bold' if counted else ''}"
    return Text(f"{site} ({notes})" if notes else site, style=style)


SITE_ACTIONS = (  # button id suffix -> label, command as the site user or root
    ("restart", "omd restart"),
    ("apache", "restart apache"),
    ("cmk_r", "cmk -R"),
    ("stop", "omd stop"),
)
Sink = Callable[[str, str], None]  # (source short name, line)


class Tail:
    """`sudo tail -F` on one site's logs, the clutter dropped, a line at a time into a sink.

    Its own process group, so `stop()` ends it as a whole, but cmk-up's session:
    sudo's timestamp is per terminal, and a new session has none, so `sudo -n`
    would only say that a password is required.
    """

    def __init__(self, site: str, prefix: list[str], sink: Sink) -> None:
        """Start tailing `site`'s logs with the primed sudo `prefix`; lines go to `sink`."""
        self.site = site
        self.proc = subprocess.Popen(
            tail_argv(prefix, site),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            process_group=0,
        )
        self._sink = sink
        threading.Thread(target=self._pump, daemon=True, name=f"tail {site}").start()

    def _pump(self) -> None:
        source = "log"
        assert self.proc.stdout is not None
        for raw in io.TextIOWrapper(self.proc.stdout, encoding="utf-8", errors="replace"):
            line = raw.rstrip("\n")
            if line.startswith("==> ") and line.endswith(" <=="):  # tail names the file
                source = next(
                    (short for short, rel in SITE_LOGS.items() if line.endswith(f"/{rel} <==")),
                    source,
                )
                continue
            if not line or line.startswith("tail: ") or LOG_CLUTTER.search(line):
                continue
            self._sink(source, line)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def stop(self) -> None:
        with suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(self.proc.pid, signal.SIGTERM)
        with suppress(Exception):
            self.proc.wait(timeout=3)


# cmk-dev-site-mock-auth, its own code in a child of this interpreter (as _INSTALL_CHILD)
_MOCK_AUTH_CHILD = (
    "import sys; sys.argv[1:] = []; from cmk_dev_site.saas.oidc_service import run; run()"
)
MOCK_AUTH_LOG: Final = Path(tempfile.gettempdir()) / f"cmk-up-mock-auth-{os.getuid()}.log"


class MockAuth:
    """cmk-dev-site's OIDC mock: a server every cloud site logs in through, so it runs for
    as long as the sites do (`Setup` stops it on revert, --keep leaves it running).

    At its start it writes /etc/cse/*.json through sudo, so it keeps cmk-up's session
    (sudo's timestamp is per terminal, see `Tail`). Its output goes to MOCK_AUTH_LOG,
    not to a pipe: one left running with --keep would write into a dead one.
    """

    START_TIMEOUT = 20.0

    def __init__(self) -> None:
        """Start it and wait until it listens; SiteError if it ends before."""
        with MOCK_AUTH_LOG.open("ab") as out:
            self.proc = subprocess.Popen(
                [sys.executable, "-u", "-c", _MOCK_AUTH_CHILD],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                process_group=0,
            )
        deadline = time.monotonic() + self.START_TIMEOUT
        while not is_port_in_use(OIDC_PORT):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                self.stop()
                tail = MOCK_AUTH_LOG.read_text(errors="replace").splitlines()[-5:]
                raise SiteError(
                    f"cmk-dev-site-mock-auth did not come up on port {OIDC_PORT}: "
                    + (" / ".join(tail) or "no output")
                )
            time.sleep(0.2)

    def stop(self) -> None:
        """SIGINT, which uvicorn ends on cleanly; SIGTERM if it does not."""
        for sig, wait in ((signal.SIGINT, 8), (signal.SIGTERM, 3)):
            if self.proc.poll() is not None:
                return
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(self.proc.pid, sig)
            with suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=wait)


def running_activations(answer: Mapping[str, Any]) -> list[str]:
    """The ids of the activations still running in a `collections/running` answer: it lists
    finished ones too (`is_running` false), waiting for an empty list waited forever

    >>> running_activations({"value": [{"id": "a", "extensions": {"is_running": False}},
    ...                                {"id": "b", "extensions": {"is_running": True}}]})
    ['b']
    """
    return [
        str(entry.get("id"))
        for entry in answer.get("value", [])
        if entry.get("extensions", {}).get("is_running", True)
    ]


def typing_seconds(text: str, speed: float, kind: str = "cmd") -> float:
    """How long typing `text` (of `kind`, see DEMO_TYPING) takes at --demo-speed `speed`; a
    long line types faster

    >>> typing_seconds("ls -l", 1.0), typing_seconds("x" * 1000, 2.0)
    (0.2, 2.0)
    >>> typing_seconds("x" * 1000, 1.0, "rest")
    0.667
    """
    return round(min(len(text) * DEMO_KEY_DELAY, DEMO_LINE_MAX) / speed / DEMO_TYPING[kind], 3)


def command_kind(shown: str) -> str:
    """'cmd' for a command line a human types (slowly), 'auto' for one a tool runs

    >>> command_kind("sudo -n omd start v250"), command_kind("sudo su - v250 -c 'cmk -R'")
    ('cmd', 'cmd')
    >>> command_kind("python3 -u -c <program> v250"), command_kind("cmk-dev-install 2.5 -e pro")
    ('auto', 'auto')
    """
    return "auto" if DEMO_AUTO.search(shown) else "cmd"


def curl_line(method: str, url: str, payload: object, user: str) -> str:
    """The curl a REST write amounts to, the secret left out and a long payload cut

    >>> print(curl_line("POST", "http://localhost/v300/check_mk/api/1.0/x", {"a": 1}, "cmkadmin"))
    curl -X POST -H 'Authorization: Bearer cmkadmin $SECRET' http://localhost/v300/check_mk/api/1.0/x -d '{"a": 1}'
    >>> curl_line("DELETE", "u", None, "me").endswith(" u")
    True
    """
    body = json.dumps(payload) if payload is not None else ""
    body = body if len(body) <= DEMO_PAYLOAD_MAX else body[: DEMO_PAYLOAD_MAX - 1] + "…"
    return shlex.join(
        ["curl", "-X", method, "-H", f"Authorization: Bearer {user} $SECRET", url]
        + (["-d", body] if body else [])
    )


def iso_utc(seconds: float) -> str:
    """A point in time as the REST API takes it.

    >>> iso_utc(0)
    '1970-01-01T00:00:00Z'
    """
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def answer_text(resp: requests.Response) -> str:
    """What a refusing REST answer says, in a line."""
    with suppress(ValueError, AttributeError):
        body = resp.json()
        return str(body.get("detail") or body.get("title") or "")
    return resp.text[:200]


def first_line(exc: BaseException) -> str:
    r"""What an exception says, in one short line

    >>> first_line(ValueError("bad\nand more")), first_line(KeyError())
    ('bad', 'KeyError')
    """
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0][:160]


def gui_fields(ident: str) -> dict[str, str]:
    """What GUI_PAGES fill in for an object's `ident`, URL-quoted

    >>> gui_fields("/cmk-up/web")["parent"], gui_fields("checkgroup_parameters:fs:h1")["ruleset"]
    ('cmk-up', 'checkgroup_parameters%3Afs')
    """
    quote = urllib.parse.quote
    return {
        "ident": quote(ident),
        "ruleset": quote(ident.rsplit(":", 1)[0]),
        "parent": quote(ident.rstrip("/").rsplit("/", 1)[0].strip("/")),
    }


class DemoError(CmkUpError):
    """The GUI cannot take part: REST does the job, the transcript goes on."""


_CURSOR_JS = """([x0, y0, x, y, ms]) => {
  let c = document.getElementById('cmk-up-cursor');
  if (!c) {
    c = document.createElement('div');
    c.id = 'cmk-up-cursor';
    c.innerHTML = '<svg width="26" height="26" viewBox="0 0 24 24"><path d="M2 2 L2 20 L7 15 '
      + 'L11 23 L14 22 L10 14 L17 14 Z" fill="white" stroke="black" stroke-width="1.5"/></svg>';
    c.style.cssText = 'all:initial;position:fixed;left:0;top:0;z-index:2147483647;pointer-events:none';
    c.style.transform = `translate(${x0}px, ${y0}px)`;
    document.documentElement.appendChild(c);
    c.getBoundingClientRect();
  }
  c.style.transition = `transform ${ms}ms ease-in-out`;
  c.style.transform = `translate(${x}px, ${y}px)`;
}"""
_RIPPLE_JS = """([x, y]) => {
  const r = document.createElement('div');
  r.style.cssText = `all:initial;position:fixed;left:${x - 15}px;top:${y - 15}px;width:30px;height:30px;`
    + 'border-radius:50%;background:rgba(255,200,0,.7);z-index:2147483646;'
    + 'pointer-events:none;transition:all 500ms ease-out';
  document.documentElement.appendChild(r);
  r.getBoundingClientRect();
  r.style.transform = 'scale(2.5)';
  r.style.opacity = '0';
  setTimeout(() => r.remove(), 600);
}"""
_CAPTION_JS = """text => {
  let c = document.getElementById('cmk-up-caption');
  if (!c) {
    c = document.createElement('div');
    c.id = 'cmk-up-caption';
    c.style.cssText = 'all:initial;position:fixed;top:12px;left:50%;transform:translateX(-50%);'
      + 'z-index:2147483645;pointer-events:none;padding:8px 22px;border-radius:8px;'
      + 'background:rgba(20,20,40,.85);color:#ffd84d;font:600 20px sans-serif;'
      + 'box-shadow:0 4px 18px rgba(0,0,0,.4)';
    document.documentElement.appendChild(c);
  }
  c.textContent = text;
}"""
_CARD_JS = """([title, lines]) => {
  const card = document.createElement('div');
  card.style.cssText = 'all:initial;position:fixed;inset:0;z-index:2147483647;display:flex;'
    + 'align-items:center;justify-content:center;background:rgba(0,0,0,.45);cursor:pointer';
  const box = document.createElement('div');
  box.style.cssText = 'all:initial;display:block;background:#fff;color:#222;padding:28px 40px;border-radius:12px;'
    + 'border-top:8px solid #15d1a0;font:18px sans-serif;max-width:70%;'
    + 'box-shadow:0 8px 40px rgba(0,0,0,.5)';
  const head = document.createElement('div');
  head.style.cssText = 'display:block;font-size:26px;font-weight:700;margin-bottom:14px';
  head.textContent = '✓ ' + title;
  box.appendChild(head);
  for (const line of lines) {
    const row = document.createElement('div');
    row.style.display = 'block';
    row.textContent = line;
    box.appendChild(row);
  }
  const hint = document.createElement('div');
  hint.style.cssText = 'display:block;margin-top:16px;font-size:13px;color:#888';
  hint.textContent = 'click to close';
  box.appendChild(hint);
  card.appendChild(box);
  card.onclick = () => card.remove();
  document.documentElement.appendChild(card);
}"""
# the page's pause button: shows `paused`, returns how often it was clicked since the last look
_PAUSE_JS = """paused => {
  let b = document.getElementById('cmk-up-pause');
  if (!b) {
    b = document.createElement('button');
    b.id = 'cmk-up-pause';
    b.style.cssText = 'all:initial;position:fixed;bottom:16px;right:16px;z-index:2147483646;'
      + 'padding:6px 16px;border:none;border-radius:6px;cursor:pointer;'
      + 'font:600 15px sans-serif;box-shadow:0 2px 10px rgba(0,0,0,.4)';
    b.onclick = e => { e.stopPropagation(); window.cmkUpClicks = (window.cmkUpClicks || 0) + 1 };
    document.documentElement.appendChild(b);
  }
  b.textContent = paused ? '▶ continue' : '⏸ pause';
  b.style.background = paused ? '#15d1a0' : '#ffd84d';
  const clicks = window.cmkUpClicks || 0;
  window.cmkUpClicks = 0;
  return clicks;
}"""
# a notice under the caption that goes away by itself
_TOAST_JS = """text => {
  const t = document.createElement('div');
  t.style.cssText = 'all:initial;position:fixed;top:64px;left:50%;transform:translateX(-50%);'
    + 'z-index:2147483645;pointer-events:none;padding:8px 22px;border-radius:8px;'
    + 'background:rgba(160,40,40,.92);color:#fff;font:600 17px sans-serif;'
    + 'box-shadow:0 4px 18px rgba(0,0,0,.4);transition:opacity 600ms';
  t.textContent = text;
  document.documentElement.appendChild(t);
  setTimeout(() => { t.style.opacity = '0' }, 3500);
  setTimeout(() => t.remove(), 4200);
}"""
# the trial mode selection (2.5 and 3.0 since 2026-11), decided as a trial (unverified, as
# Checkmk's test sites do), which it never asks again; "offline" came back after 7 days
_TRIAL_JS = """async (decision) => {
  const token = document.head.querySelector('meta[name="cmk-csrf-token"]')?.content
    ?? globalThis.global_csrf_token;
  const request = {...decision, _csrf_token: token};
  const answer = await fetch('ajax_save_trial_mode_selection.py', {
    method: 'POST',
    headers: {'Content-type': 'application/x-www-form-urlencoded'},
    body: 'request=' + encodeURIComponent(JSON.stringify(request)),
  });
  return answer.ok ? (await answer.json()).result_code : answer.status;
}"""
TRIAL_GATE: Final = "trial_mode_selection.py"
TRIAL_DECISION: Final = {"selection": "trial"}
# 3.0: a meta tag; 2.5: a script variable
CSRF_TOKEN = re.compile(r'name="cmk-csrf-token" content="([^"]+)"|global_csrf_token = "([^"]+)"')
_HIGHLIGHT_JS = "e => { e.style.outline = '3px solid #ffc800'; e.style.outlineOffset = '2px' }"
DEMO_BROWSER_ARGS = ["--start-maximized"]
DEMO_TIMEOUT = 5  # seconds the GUI may take to show what a step looks for; then REST does it
SAVE = 'text="Save"'
CREATE = 'text="Create"'  # a new BI pack's or rule's save button


class DemoTab:
    """One site's page in the --demo browser, logged in, with a pointer to follow."""

    def __init__(self, page: Page, base: str, log: Log) -> None:
        """`page` is Playwright's, `base` the site's check_mk/ URL."""
        self.page, self.base, self.log = page, base, log
        self.x, self.y = 720.0, 450.0  # the pointer, kept here: a new page starts without it
        self.caption_text = ""  # what comes next, put back on every new page
        self.user = ""  # who is logged in

    def caption(self, text: str) -> None:
        self.caption_text = text
        self.page.evaluate(_CAPTION_JS, text)

    def pause(self, seconds: float) -> None:
        time.sleep(seconds / SETTINGS.demo_speed)

    def goto(self, path: str, narration: str) -> None:
        self.log.demo(f"▸ {narration}", "gui")
        self.page.goto(self.base + path)
        if TRIAL_GATE in self.page.url:  # it asks again after a while
            self.pass_trial_gate()
            self.page.goto(self.base + path)
        if self.caption_text:
            self.caption(self.caption_text)
        self.log.browser.hold()  # puts the pause button on the new page

    def pause_clicks(self, *, paused: bool) -> int:
        """Show the page's pause button as `paused`; how often it was clicked meanwhile."""
        return int(self.page.evaluate(_PAUSE_JS, paused))

    def point(self, selector: str | Locator) -> Locator:
        """Glide the pointer onto the first visible `selector`; that element."""
        self.log.browser.hold()
        target = (
            self.page.locator(f"{selector} >> visible=true")
            if isinstance(selector, str)
            else selector.filter(visible=True)
        ).first
        target.scroll_into_view_if_needed()
        if (box := target.bounding_box()) is None:
            raise DemoError(f"{selector} is not on the page")
        x, y = box["x"] + min(box["width"] / 2, 40), box["y"] + box["height"] / 2
        ms = min(900.0, 200 + math.dist((self.x, self.y), (x, y))) / SETTINGS.demo_speed
        self.page.evaluate(_CURSOR_JS, [self.x, self.y, x, y, ms])
        time.sleep(ms / 1000)
        self.x, self.y = x, y
        return target

    def click(self, selector: str | Locator) -> None:
        target = self.point(selector)
        self.page.evaluate(_RIPPLE_JS, [self.x, self.y])
        target.click()
        self.pause(0.4)

    def type(self, selector: str | Locator, text: str) -> None:
        target = self.point(selector)
        target.click()
        target.fill("")
        target.press_sequentially(text, delay=DEMO_KEY_DELAY * 1000 / SETTINGS.demo_speed)

    def choose(self, selector: str, label_end: str) -> str:
        """Pick the option of the select `selector` whose label ends in `label_end`
        (Checkmk's "Title (id)"); its value."""
        target = self.point(selector)
        value = target.evaluate(
            "(e, end) => ([...e.options].find(o => o.text.trim().endsWith(end)) || {}).value",
            label_end,
        )
        if value is None:
            raise DemoError(f"no '{label_end}' to choose in {selector}")
        target.select_option(value)
        self.pause(0.4)
        return str(value)

    def login(self, user: str, password: str) -> None:
        self.goto("login.py", f"log in as {user}")
        self.type("input[name='_username']", user)
        self.type("input[name='_password']", password)
        self.click("input[name='_login']")
        if "login.py" in self.page.url:
            raise DemoError(f"the GUI refused {user}'s login (an automation user?)")
        self.user = user
        if TRIAL_GATE in self.page.url:
            self.pass_trial_gate()
            self.page.goto(self.base + "index.py")  # the gate stays on screen otherwise

    def pass_trial_gate(self) -> None:
        """A new site shows its admins the trial mode selection before any other page:
        decided once per site, as a trial, which it never asks again."""
        self.log.complain("trial_gate")
        self.log.demo("▸ the trial mode selection: go on with the trial", "gui")
        if (code := self.page.evaluate(_TRIAL_JS, TRIAL_DECISION)) != 0:
            raise DemoError(f"the trial mode selection did not take the decision ({code})")
        self.log.info("--demo: decided the site's trial mode selection (trial, never asked again)")

    def login_as(self, user: str, password: str) -> None:
        """Log in as `user`, unless that is who is logged in already."""
        if user != self.user:
            self.goto("logout.py", f"log out {self.user}")
            self.login(user, password)

    def show(self, path: str, what: str, ident: str) -> None:
        """Open `path` and point at `ident` on it, if it is there."""
        self.goto(path, f"look: {what} '{ident}'")
        with suppress(Exception):  # not every page names the object: the page is enough
            self.page.set_default_timeout(2000)
            self.point(f"text={json.dumps(ident)}").evaluate(_HIGHLIGHT_JS)
        self.page.set_default_timeout(DEMO_TIMEOUT * 1000)
        self.pause(1.5)


def wato(mode: str, **params: object) -> str:
    """A Setup page, relative to the site's check_mk/; a `folder` without its slashes

    >>> wato("newhost", folder="/cmk-up/web/")
    'wato.py?mode=newhost&folder=cmk-up%2Fweb'
    """
    fields = {k: str(v).strip("/") if k == "folder" else v for k, v in params.items()}
    return "wato.py?" + urllib.parse.urlencode({"mode": mode, **fields})


def _gui_group(tab: DemoTab, mode: str, title: str, ident: str, body: Mapping[str, Any]) -> None:
    tab.goto(wato(f"edit_{mode}"), f"Setup ▸ {title} ▸ Add group '{ident}'")
    tab.type("input[name='name']", ident)
    tab.type("input[name='alias']", str(body.get("alias", ident)))
    tab.click(SAVE)


def _gui_time_period(tab: DemoTab, ident: str, body: Mapping[str, Any]) -> None:
    """Name and alias; REST then sets the ranges."""
    tab.goto(wato("edit_timeperiod"), f"Setup ▸ Time periods ▸ Add time period '{ident}'")
    tab.type("input[name='timeperiod_p_name']", ident)
    tab.type("input[name='timeperiod_p_alias']", str(body.get("alias", ident)))
    tab.click(SAVE)


def _gui_user(tab: DemoTab, ident: str, body: Mapping[str, Any]) -> None:
    tab.goto(wato("edit_user"), f"Setup ▸ Users ▸ Add user '{ident}'")
    tab.type("input[name='user_id']", ident)
    tab.type("input[name='alias']", str(body.get("fullname", ident)))
    tab.click(SAVE)


def _gui_host(tab: DemoTab, ident: str, body: Mapping[str, Any]) -> None:
    tab.goto(wato("newhost", folder=body.get("folder", "/")), f"Setup ▸ Hosts ▸ Add host '{ident}'")
    tab.type("input[name='host']", ident)
    tab.click('text="Save & view folder"')


def _gui_discovery(tab: DemoTab, ident: str, body: Mapping[str, Any]) -> None:
    tab.goto(
        wato("inventory", host=ident, folder=body.get("folder", "/")),
        f"Setup ▸ Hosts ▸ {ident} ▸ Run service discovery",
    )
    tab.click('text="Accept all"')
    tab.pause(1.0)


def _gui_activation(tab: DemoTab, ident: str, _body: Mapping[str, Any]) -> None:
    tab.goto(wato("changelog"), f"Activate pending changes on '{ident}'")
    tab.click('text="Activate on selected sites"')
    tab.pause(1.0)


def _gui_rule(tab: DemoTab, ident: str, body: Mapping[str, Any]) -> None:
    """Description only: the value and the conditions follow through REST (no generic way
    to fill a ruleset's own form)."""
    ruleset = str(body["ruleset"])
    tab.goto(
        wato("new_rule", varname=ruleset, folder=body.get("folder", "/")),
        f"Setup ▸ Rules ▸ {ruleset} ▸ Add rule",
    )
    tab.type("tr:has(td.legend:has-text('Description')) input[type=text]", ident)
    tab.click(SAVE)


BI_TITLE = "Setup ▸ Business Intelligence"
# a BI node's action type -> the label of its choice in the forms (cmk/gui/bi/_valuespecs.py)
BI_NODE_LABELS: Final = {
    "call_a_rule": "Call a rule",
    "state_of_host": "State of a host",
    "state_of_service": "State of a service",
}


def _gui_bi_pack(tab: DemoTab, ident: str, body: Mapping[str, Any]) -> None:
    tab.goto(wato("bi_edit_pack"), f"{BI_TITLE} ▸ Add BI pack '{ident}'")
    tab.type("input[name='bi_pack_p_id']", ident)
    tab.type("input[name='bi_pack_p_title']", str(body.get("title", ident)))
    tab.click(CREATE)


def _gui_call_a_rule(tab: DemoTab, prefix: str, pack: str, action: Mapping[str, Any]) -> None:
    """A "Call a rule" node below the form field `prefix`: pack, rule, arguments."""
    chosen = tab.choose(f"select[name='{prefix}_0_sel']", f"({pack})")
    tab.choose(f"select[name='{prefix}_0_{chosen}']", f"({action['rule_id']})")
    for idx, argument in enumerate(action.get("params", {}).get("arguments", [])):
        tab.type(f"input[name='{prefix}_1_{idx}']", str(argument))


def _gui_bi_node(tab: DemoTab, pack: str, node: Mapping[str, Any]) -> None:
    """A BI rule's first node, as the playbook has it; a search node gets its action only
    (REST puts the search on it)."""
    action, field = node.get("action", {}), "rule_p_nodes_1"
    kind = action.get("type")
    if kind not in BI_NODE_LABELS:
        raise DemoError(f"no GUI recipe for a '{kind}' node")
    chosen = tab.choose(f"select[name='{field}_sel']", BI_NODE_LABELS[kind])
    if kind == "call_a_rule":
        _gui_call_a_rule(tab, f"{field}_{chosen}", pack, action)
    for key in ("host_regex", "service_regex"):
        if key in action:
            tab.type(f"input[name='{field}_{chosen}_p_{key}']", str(action[key]))


def _gui_bi_rule(tab: DemoTab, ident: str, body: Mapping[str, Any]) -> None:
    """ID, title, parameters and the first node; REST then sets every node and the rest.
    Checkmk takes no rule without a node, and its default one calls a rule of the default
    pack that wants an argument."""
    pack = str(body.get("pack_id", ""))
    tab.goto(wato("bi_edit_rule", pack=pack), f"{BI_TITLE} ▸ {pack} ▸ Add rule '{ident}'")
    tab.type("input[name='rule_p_id']", ident)
    tab.type("input[name='rule_p_title']", str(body.get("properties", {}).get("title", ident)))
    for idx, param in enumerate(body.get("params", {}).get("arguments", [])):
        tab.type(f"input[name='rule_p_params_{idx}']", str(param))
    tab.click('text="Add child node generator"')
    _gui_bi_node(tab, pack, ([*body.get("nodes", [])] or [{}])[0])
    tab.click(CREATE)


def _gui_bi_aggregation(tab: DemoTab, ident: str, body: Mapping[str, Any]) -> None:
    """ID, the first group (the form wants one) and the rule the node calls; REST sets the
    search and the rest."""
    pack = str(body.get("pack_id", ""))
    action = body.get("node", {}).get("action", {})
    if action.get("type") != "call_a_rule":
        raise DemoError(f"no GUI recipe for an aggregation node '{action.get('type')}'")
    groups = "tr:has(td.legend:has-text('Aggregation groups'))"
    tab.goto(
        wato("bi_edit_aggregation", pack=pack), f"{BI_TITLE} ▸ {pack} ▸ Add aggregation '{ident}'"
    )
    tab.type("input[name='aggr_p_id']", ident)
    tab.click(f'{groups} >> text="Add new element"')
    tab.type(
        f"{groups} input[type=text]", ([*body.get("groups", {}).get("names", [])] or [ident])[0]
    )
    _gui_call_a_rule(tab, "aggr_p_node_0", pack, action)
    tab.click(SAVE)  # unlike pack and rule, it says Save for a new one too


# kind -> what the GUI does for it (with the playbook's REST body for its fields)
GUI_RECIPES: Final[dict[str, Callable[[DemoTab, str, Mapping[str, Any]], None]]] = {
    "contact group": lambda t, i, b: _gui_group(t, "contact_group", "Contact groups", i, b),
    "host group": lambda t, i, b: _gui_group(t, "host_group", "Host groups", i, b),
    "service group": lambda t, i, b: _gui_group(t, "service_group", "Service groups", i, b),
    "time period": _gui_time_period,
    "user": _gui_user,
    "host": _gui_host,
    "discovery": _gui_discovery,
    "activation": _gui_activation,
    "rule": _gui_rule,
    "bi_pack": _gui_bi_pack,
    "bi_rule": _gui_bi_rule,
    "bi_aggregation": _gui_bi_aggregation,
}
_HYBRID = frozenset(GUI_RECIPES) - {"rule", "bi_rule", "bi_aggregation"}
DEMO_GUI_KINDS: Final = {"showcase": frozenset(), "hybrid": _HYBRID, "full": frozenset(GUI_RECIPES)}
# kind -> the page that shows a created object, filled from gui_fields
GUI_PAGES: Final = {
    "role": "wato.py?mode=roles",
    "contact group": "wato.py?mode=contact_groups",
    "host group": "wato.py?mode=host_groups",
    "service group": "wato.py?mode=service_groups",
    "time period": "wato.py?mode=timeperiods",
    "user": "wato.py?mode=users",
    "folder": "wato.py?mode=folder&folder={parent}",
    "host": "wato.py?mode=edit_host&host={ident}",
    "cluster": "wato.py?mode=edit_host&host={ident}",
    "rule": "wato.py?mode=edit_ruleset&varname={ruleset}",
    "global setting": "wato.py?mode=edit_configvar&varname={ident}",
    "bi_pack": "wato.py?mode=bi_packs",
    "bi_rule": "wato.py?mode=bi_rules&pack={pack}",
    "bi_aggregation": "wato.py?mode=bi_aggregations&pack={pack}",
}
GUI_DONE: Final = "via GUI"  # the row note of an object the GUI made


class Demo:
    """--demo's GUI side of a run: one visible browser, started when a site first needs it,
    a logged-in tab per site, at most DEMO_GUI_MAX objects per site and kind.

    Worker thread only: Playwright's objects stay on the thread that made them. Playwright
    is imported here and nowhere else - a dev dependency, --demo its only user.
    """

    def __init__(self, log: Log) -> None:
        """Nothing starts before a site asks for it."""
        self.log = log
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self.tabs: dict[str, DemoTab] = {}
        self.off: set[str] = set()  # sites whose GUI is out of the game (said once)
        self.turns: Counter[tuple[str, str]] = Counter()
        self.paused = threading.Event()  # the pause buttons (demo tab, page) toggle it
        self.over = False  # finished(): nothing left to pause, the page buttons are gone
        self._thread: int | None = None  # the one Playwright may be called from

    def toggle(self) -> None:
        """Pause, or go on; from any thread."""
        (self.paused.clear if self.paused.is_set() else self.paused.set)()

    def hold(self) -> None:
        """A checkpoint between two visible steps: waits while the demo is paused."""
        self._sync()
        if self.paused.is_set():
            self.log.status("--demo paused: 'continue' in the demo tab or on the page")
        while self.paused.is_set():
            if self.log.ui.abort_requested():  # Ctrl-Q while paused
                raise KeyboardInterrupt
            time.sleep(0.2)
            self._sync()

    def _sync(self) -> None:
        """Clicks on the pages' pause buttons toggle; every button shows the state."""
        if threading.get_ident() != self._thread or self.over:
            return  # a site window's worker, say: Playwright is not theirs
        for tab in list(self.tabs.values()):
            with suppress(Exception):
                if tab.pause_clicks(paused=self.paused.is_set()) % 2:
                    self.toggle()
                    tab.pause_clicks(paused=self.paused.is_set())

    def _turn(self, site: str, kind: str) -> bool:
        """One more of `kind` on `site`, unless DEMO_GUI_MAX had theirs."""
        self.turns[(site, kind)] += 1
        return SETTINGS.demo_browser and self.turns[(site, kind)] <= DEMO_GUI_MAX

    def wants(self, site: str, kind: str) -> bool:
        """Whether the GUI would do the next `kind` on `site`."""
        return (
            SETTINGS.demo_browser
            and kind in DEMO_GUI_KINDS[SETTINGS.demo or "showcase"]
            and self.turns[(site, kind)] < DEMO_GUI_MAX
            and site not in self.off
        )

    def gui(
        self, spec: SiteSpec, edition: str, kind: str, ident: str, body: Mapping[str, Any]
    ) -> str | None:
        """Do it in the GUI: GUI_DONE, the row note why REST does it after all, or None when
        the GUI is not to do it (then REST does, as without --demo)."""
        if not self.wants(spec.name, kind) or (tab := self.tab(spec, edition)) is None:
            return None
        self._turn(spec.name, kind)
        self.log.complain("gui_selectors")
        try:
            GUI_RECIPES[kind](tab, ident, body)
        except Exception as exc:
            self.log.warning(f"--demo: the GUI did not do {kind} '{ident}' ({first_line(exc)})")
            if kind == "discovery":
                self.log.complain("gui_discovery")
            with suppress(Exception):
                tab.page.evaluate(
                    _TOAST_JS, f"The GUI got stuck - REST takes over: {kind} '{ident}'"
                )
                tab.pause(1.5)
            return f"GUI failed: {first_line(exc)}, done via REST"
        return GUI_DONE

    def show(
        self, spec: SiteSpec, edition: str, kind: str, ident: str, page: Mapping[str, str]
    ) -> None:
        """Open the page of what REST just made and point at it; `page` adds to gui_fields
        (a BI object's pack)."""
        if (
            kind not in GUI_PAGES
            or spec.name in self.off
            or not self._turn(spec.name, f"show {kind}")
            or (tab := self.tab(spec, edition)) is None
        ):
            return
        with suppress(Exception):  # a look that does not work is no reason to stop
            fields = gui_fields(ident) | {k: urllib.parse.quote(v) for k, v in page.items()}
            tab.show(GUI_PAGES[kind].format(**fields), kind, ident)

    def caption(self, spec: SiteSpec, edition: str, text: str) -> None:
        """What comes next, on top of the site's page (and every page it opens later)."""
        if (tab := self.tab(spec, edition)) is not None:
            with suppress(Exception):
                tab.caption(text)
                tab.pause(1.2)

    def finished(self, title: str, lines: list[str]) -> None:
        """A card over every site's page; a click takes it away. Nothing is left to pause."""
        self.over = True
        self.paused.clear()
        for tab in self.tabs.values():
            with suppress(Exception):
                tab.page.evaluate(_CAPTION_JS, "")
                tab.page.evaluate("() => document.getElementById('cmk-up-pause')?.remove()")
                tab.page.evaluate(_CARD_JS, [title, lines])

    def tab(self, spec: SiteSpec, edition: str) -> DemoTab | None:
        """The site's logged-in tab; None (said once) when it cannot have one."""
        if spec.name in self.off or not SETTINGS.demo_browser:
            return None
        if spec.name not in self.tabs:
            try:
                if edition in CLOUD_EDITIONS:
                    raise DemoError("a cloud site logs in through its OIDC mock")
                tab = DemoTab(self._start().new_page(), site_url(spec) + "check_mk/", self.log)
                self.tabs[spec.name] = tab  # its pause button works during the login already
                tab.login(spec.user, spec.secret)
            except Exception as exc:
                self.tabs.pop(spec.name, None)
                self.off.add(spec.name)
                self.log.warning(
                    f"--demo: no browser for site '{spec.name}' ({first_line(exc)}) - "
                    "REST does everything, the demo tab still shows it"
                )
                return None
            self.tabs[spec.name] = tab
        return self.tabs[spec.name]

    def _start(self) -> BrowserContext:
        """The browser context, started on first use: the desktop's Chrome if there is one
        (nothing to download), else Playwright's own Chromium."""
        if self._context is None:
            try:
                from playwright.sync_api import sync_playwright
            except ImportError as exc:
                raise DemoError(PLAYWRIGHT_HINT) from exc
            self._playwright = sync_playwright().start()
            self._thread = threading.get_ident()
            try:
                # the page follows the window: a fixed viewport wider than the window cut
                # the page and the overlays off at its right edge
                self._context = self._launch(self._playwright).new_context(no_viewport=True)
            except Exception:
                self.close()  # a later site starts from scratch
                raise
            self._context.set_default_timeout(DEMO_TIMEOUT * 1000)
        return self._context

    def _launch(self, playwright: Playwright) -> Browser:
        chromium = playwright.chromium
        with suppress(Exception):  # no Chrome on this desktop
            return chromium.launch(channel="chrome", headless=False, args=DEMO_BROWSER_ARGS)
        try:
            return chromium.launch(headless=False, args=DEMO_BROWSER_ARGS)
        except Exception as exc:
            raise DemoError(PLAYWRIGHT_HINT) from exc

    def close(self) -> None:
        """The browser goes with Playwright's driver."""
        if self._playwright is not None:
            with suppress(Exception):
                self._playwright.stop()
        self._playwright = self._context = None
        self.tabs.clear()


# scrolls the nearest scrollable box around `el` to top, bottom, a page further down or by
# a number of pixels, at `pxs` pixels a second; its scroll position and height after it
_SCROLL_JS = """(el, [to, pxs]) => new Promise(done => {
  let box = el;
  while (box && box !== document.body && box.scrollHeight <= box.clientHeight + 1) {
    box = box.parentElement;
  }
  if (!box || box === document.body) box = document.scrollingElement;
  const max = box.scrollHeight - box.clientHeight, start = box.scrollTop;
  const end = to === 'top' ? 0 : to === 'bottom' ? max
    : Math.min(max, start + (to === 'page' ? box.clientHeight * 0.8 : to));
  const ms = Math.max(150, Math.abs(end - start) / pxs * 1000), t0 = performance.now();
  const step = now => {
    const k = Math.min(1, (now - t0) / ms);
    box.scrollTop = start + (end - start) * (k < .5 ? 2 * k * k : 1 - (2 - 2 * k) ** 2 / 2);
    if (k < 1) requestAnimationFrame(step); else done([box.scrollTop, box.clientHeight]);
  };
  requestAnimationFrame(step);
})"""
TOUR_SCROLL_SPEED: Final = 600  # pixels a second at `speed: 1` and --demo-speed 1
TOUR_ROW_PAGES: Final = 80  # pages `scroll ... to: <row>` goes down at most
TOUR_HOLD: Final = 1.0  # seconds a hover or click shows its effect without `hold:`


def tour_locator(page: Page, target: object) -> Locator:
    """What a step's target means on `page`: a TOUR_SHORTHANDS name or a CSS selector, a
    text, a role (Playwright's locators), or the row of a table whose cell says `row`
    exactly, and its cell of the column `data-column-id`."""
    if isinstance(target, str):
        return page.locator(TOUR_SHORTHANDS.get(target, target))
    given = cast("dict[str, str]", target)
    if "text" in given:
        return page.get_by_text(given["text"])
    if "role" in given:
        return page.get_by_role(cast("Any", given["role"]), name=given.get("name"))
    row = page.locator("tr").filter(has=page.get_by_text(given["row"], exact=True))
    return row.locator(f"td[data-column-id='{given['column']}']") if "column" in given else row


def tour_sites(phase: Phase) -> list[str]:
    """The site each tour step runs on: the phase's first, until a step names another.

    >>> spec = lambda name: SiteSpec(name, "", "", "", "skip", "/", "inline", 1)
    >>> phase = Phase("p", "", [spec("a"), spec("b")], tour=[
    ...     TourStep("caption", "x", {}), TourStep("open", "v", {"site": "b"}),
    ...     TourStep("caption", "y", {})])
    >>> tour_sites(phase)
    ['a', 'b', 'b']
    """
    first = phase.specs[0].name if phase.specs else "-"
    names = (str(step.options.get("site", "")) for step in phase.tour)
    return list(itertools.accumulate(names, lambda site, new: new or site, initial=first))[1:]


def tour_ident(idx: int, step: TourStep) -> str:
    """A step's report row ident."""
    return f"{idx}. {tour_line(step)}"


class Tour:
    """A phase's `tour:` in the --demo browser, after the phase stands: a report row per
    step; a step that fails is a row with a screenshot, and the next one runs anyway."""

    def __init__(self, phase: Phase, setup: Setup, rows: list[Row]) -> None:
        """The steps of `phase`, their rows into `rows`, screenshots beside the playbook."""
        self.phase, self.setup, self.rows, self.log = phase, setup, rows, setup.log
        self.specs = {spec.name: spec for spec in phase.specs}
        playbook = getattr(setup.opts, "playbook", None) or STDIN
        self.shots = Path.cwd() if mirror_url(playbook) else _playbook_base(playbook)

    def run(self) -> None:
        for idx, (step, site) in enumerate(
            zip(self.phase.tour, tour_sites(self.phase), strict=True), 1
        ):
            self.step(idx, step, site)
        for spec in self.specs.values():  # `open ... as:` must not outlive the tour
            if (tab := self.log.browser.tabs.get(spec.name)) is not None:
                with suppress(Exception):
                    tab.login_as(spec.user, spec.secret)

    def step(self, idx: int, step: TourStep, site: str) -> None:
        ident = tour_ident(idx, step)
        runner = self.setup.runners.get(site)
        if runner is None:
            self.record(site, ident, "skipped", "the site is not part of this run")
            return
        self.log.head(f"tour {ident}")
        tab: DemoTab | None = None
        try:
            if (tab := self.log.browser.tab(self.specs[site], runner.edition)) is None:
                raise DemoError("no browser for this site")
            note = getattr(self, f"_{step.kind}")(tab, step, self.specs[site])
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            shot = self._failure_shot(tab, idx)
            self.record(site, ident, "failed", first_line(exc) + (f" - see {shot}" * bool(shot)))
            return
        self.record(site, ident, "done", note or "")

    def record(self, site: str, ident: str, action: str, note: str) -> None:
        row = Row(self.phase.name, site, "tour", ident, action, note)
        self.rows.append(row)
        self.log.row(row)
        text = f"tour {ident}: {action}" + (f" ({note})" if note else "")
        (self.log.error if action == "failed" else self.log.good)(text)

    def _failure_shot(self, tab: DemoTab | None, idx: int) -> str:
        path = self.shots / f"tour-{self.phase.name}-{idx}-failed.png"
        with suppress(Exception):
            if tab is not None:
                tab.page.screenshot(path=str(path))
                return str(path)
        return ""

    def _open(self, tab: DemoTab, step: TourStep, spec: SiteSpec) -> None:
        if (user := step.options.get("as")) is not None:
            tab.login_as(str(user), tour_password(spec, str(user)) or "")
        tab.goto(str(step.value).lstrip("/"), f"open {step.value}")

    def _caption(self, tab: DemoTab, step: TourStep, _spec: SiteSpec) -> None:
        tab.caption(str(step.value))
        tab.pause(1.5)

    def _hover(self, tab: DemoTab, step: TourStep, _spec: SiteSpec) -> None:
        tab.point(self._revealed(tab, step.value)).hover()
        tab.pause(step.options.get("hold", TOUR_HOLD))

    def _click(self, tab: DemoTab, step: TourStep, _spec: SiteSpec) -> None:
        target = tab.point(self._revealed(tab, step.value))
        tab.page.evaluate(_RIPPLE_JS, [tab.x, tab.y])
        target.click()
        tab.pause(step.options.get("hold", TOUR_HOLD))

    def _type(self, tab: DemoTab, step: TourStep, _spec: SiteSpec) -> None:
        tab.type(tour_locator(tab.page, step.options["into"]), str(step.value))
        tab.pause(0.5)

    def _key(self, tab: DemoTab, step: TourStep, _spec: SiteSpec) -> None:
        keys = [step.value] if isinstance(step.value, str) else [str(key) for key in step.value]
        self.log.demo(f"▸ press {'+'.join(keys)}", "gui")
        for key in keys:
            tab.page.keyboard.down(key)
        tab.pause(step.options.get("hold", 0.3))
        for key in reversed(keys):
            tab.page.keyboard.up(key)

    def _scroll(self, tab: DemoTab, step: TourStep, _spec: SiteSpec) -> None:
        box = tour_locator(tab.page, step.value).first
        speed = TOUR_SCROLL_SPEED * step.options.get("speed", 1) * SETTINGS.demo_speed
        to = step.options.get("to", "bottom")
        if to in ("top", "bottom"):
            box.evaluate(_SCROLL_JS, [to, speed])
            return
        tab.point(self._revealed(tab, {"row": to} if isinstance(to, str) else to, box, speed))

    def _revealed(
        self, tab: DemoTab, target: object, box: Locator | None = None, speed: float = 0
    ) -> Locator:
        """The target; a table row (`{row}`) first paged down to: the new tables render only
        the rows near the view."""
        found = tour_locator(tab.page, target)
        if not (isinstance(target, dict) and "row" in target):
            return found
        box = box or tour_locator(tab.page, "table").first
        speed = speed or TOUR_SCROLL_SPEED * 4 * SETTINGS.demo_speed
        last = -1.0
        for _ in range(TOUR_ROW_PAGES):
            if found.filter(visible=True).count():
                return found
            if (top := float(box.evaluate(_SCROLL_JS, ["page", speed])[0])) == last:
                break
            last = top
        raise DemoError(f"no {target_text(target)} down to the end of the table")

    def _wait(self, tab: DemoTab, step: TourStep, _spec: SiteSpec) -> None:
        target = tour_locator(tab.page, step.value).first
        target.wait_for(state="visible", timeout=SETTINGS.demo_wait * 1000)

    def _shot(self, tab: DemoTab, step: TourStep, _spec: SiteSpec) -> str:
        path = str(self.shots / str(step.value))
        if "of" in step.options:
            tour_locator(tab.page, step.options["of"]).first.screenshot(path=path)
        else:
            tab.page.screenshot(path=path)
        return path

    def _pause(self, _tab: DemoTab, step: TourStep, _spec: SiteSpec) -> None:
        pause(f"tour: {step.value or 'look around'}", "go on", self.setup.opts, self.log)


def run_tour(phase: Phase, setup: Setup, rows: list[Row]) -> None:
    """The phase's tour, once it stands; with --demo=off only a line that says so."""
    if not phase.tour:
        return
    opts, log = setup.opts, setup.log
    if not SETTINGS.demo:
        log.warning(f"phase '{phase.name}': {len(phase.tour)} tour step(s) skipped (--demo=off)")
        return
    log.head(f"tour of phase '{phase.name}'" if phase.name != "main" else "tour")
    if opts.dry_run:
        for idx, step in enumerate(phase.tour, 1):
            log.dry(f"tour {tour_ident(idx, step)}")
        return
    Tour(phase, setup, rows).run()


WATCHER_ENDED: Final = "cmk-dev-deploy ended"  # the watcher's last line; resets the buttons


def deploy_argvs(checkout: Path, site: str, *, full: bool, watch: bool) -> list[list[str]]:
    """The cmk-dev-deploy command lines behind the deploy button and its two checkboxes.

    A deploy first, `--full` recreating the clone and redeploying everything since the
    site build; with `--watch` then the watcher, which only polls and never deploys at
    its start - after a `--full` alone the site would lack every local change.

    Started with the checkout's own interpreter: the script's shebang would take whatever
    python3 is first on cmk-up's PATH, and the deploy button only exists when that venv is there.
    """
    python = str(checkout / ".venv" / "bin" / "python3")
    launcher = str(checkout / "scripts" / "cmk-dev-deploy.py")
    once = [python, launcher, *(["--full"] if full else []), "--site", site, "-v"]
    return [once, *([[python, launcher, "--watch", "--site", site, "-v"]] if watch else [])]


def site_command(site: str, action: str) -> list[str]:
    """What a site button runs, before the sudo prefix: omd as root, cmk as the site user."""
    return {
        "restart": ["omd", "restart", site],
        "apache": ["omd", "restart", site, "apache"],
        "cmk_r": ["su", "-", site, "-c", "cmk -R"],
        "stop": ["omd", "stop", site],
        "start": ["omd", "start", site],
    }[action]


def tail_argv(prefix: list[str], site: str) -> list[str]:
    """The site log pane's command: every SITE_LOGS file, followed across rotation."""
    files = [str(OMD_SITES / site / rel) for rel in SITE_LOGS.values()]
    return [*prefix, "tail", "-n", "20", "-F", *files]


DOWNLOAD_HOST: Final = "download.checkmk.com"  # where cmk-dev-install gets its packages


def reachable(host: str, port: int = 443, timeout: float = 5) -> bool:
    """Whether a TCP connection to @host:@port opens (name resolution included)."""
    try:
        socket.create_connection((host, port), timeout=timeout).close()
    except OSError:
        return False
    return True


def help_command(argv: Iterable[str]) -> str:
    """A command line the way help shows it: shell-quoted, $HOME as ~."""
    return "$ " + shlex.join(argv).replace(str(Path.home()) + "/", "~/")


NOT_DEPLOYING: Final = "not deploying"  # the deploy row while cmk-dev-deploy does not run
DEPLOY_CYCLE = re.compile(r"Deploy cycle #(\d+)")  # cmk-dev-deploy --watch starts deploying


def deploy_phase(line: str) -> str | None:
    r"""What a deploy pane line says cmk-dev-deploy does now: deploying, watching (idle),
    stopped, or None (no news). Only the watcher's own lines and cmk-dev-deploy's two
    watch markers count - a change in their wording costs the spinner, nothing else.

    >>> [deploy_phase(line) for line in (
    ...     "$ ~/co/.venv/bin/python3 scripts/cmk-dev-deploy.py --site v300 -v --full",
    ...     "$ ~/co/.venv/bin/python3 scripts/cmk-dev-deploy.py --site v300 -v --watch",
    ...     "\x1b[1mWatching for changes...\x1b[0m (site: v300, Ctrl-C to stop)",
    ...     "[deploy] [10:12:03] Deploy cycle #3",
    ...     "  deployed: python",
    ...     "cmk-dev-deploy ended (rc=0)")]
    ['deploying', 'watching', 'watching', 'deploying cycle #3', None, 'stopped']
    """
    plain = clean_line(line).plain
    return (
        ("watching" if "--watch" in plain.split() else "deploying")
        if plain.startswith("$ ")
        else f"deploying cycle #{match.group(1)}"
        if (match := DEPLOY_CYCLE.search(plain))
        else "watching"
        if "Watching for changes" in plain
        else "stopped"
        if plain.startswith(WATCHER_ENDED)
        else None
    )


def site_action_help(site: str, action: str, prefix: list[str], checkout: Path | None) -> str:
    """What a site window control does and the command behind it (tooltip, palette, help).

    Built from the same argv builders that run it, so the help cannot drift.
    """
    run = {
        act: help_command([*prefix, *site_command(site, act)])
        for act in (*(act for act, _ in SITE_ACTIONS), "start")
    }
    deploy = (
        f"$ cd {tilde(checkout)} && "
        + " && ".join(
            help_command(argv)[2:] for argv in deploy_argvs(checkout, site, full=True, watch=True)
        )
        if checkout
        else ""
    )
    redeploy = (
        f"$ cd {tilde(checkout)} && "
        + " && ".join(
            help_command(argv)[2:]
            for argv in [
                forget_argv(checkout, site),
                *deploy_argvs(checkout, site, full=False, watch=True),
            ]
        )
        if checkout
        else ""
    )
    as_root = "runs as root through the sudo cmk-up primed; its output lands in this window"
    rebase = rebase_argvs("$BASE", "$(git merge-base HEAD @{upstream})")
    export = (
        f"into {tilde(Path.cwd())}/cmk-up-{site}-{{pane}}-<YYYYmmdd-HHMMSS>.log "
        f"(up to {LOG_LINES} lines)"
    )
    return {
        "restart": f"Restart every process of {site} (core, Apache, livestatus, ...).\n"
        f"{run['restart']}\n{as_root}.",
        "apache": f"Restart only {site}'s own Apache - the GUI and the REST API.\n"
        f"{run['apache']}\n{as_root}.",
        "cmk_r": f"Write the monitoring configuration and restart the core of {site}.\n"
        f"{run['cmk_r']}\ncmk runs as the site user {site} (su from root); "
        "its output lands in this window.",
        "stop": f"Stop {site}: every process ends, the tab turns '(down)'.\n"
        f"{run['stop']}\n{as_root}; the button then says omd start.",
        "start": f"Start {site} again: its tab and log tail come back.\n{run['start']}\n{as_root}.",
        "export_log": "Write the site log pane's lines to a file,\n"
        + export.format(pane="site-logs"),
        "clear_log": "Empty the site log pane and its export buffer; the tail keeps running.",
        "deploy": f"Deploy this checkout's changes into {site} with cmk-dev-deploy, "
        "again to stop.\n"
        f"{deploy}\n"
        "(--full and the watcher as ticked) - as you, cmk-dev-deploy refuses root; own process "
        "group, PYTHONUNBUFFERED=1, stdin closed, -v for bazel's output; stop sends SIGINT, "
        "SIGTERM after 8 s. First press: if its sudoers rule or /omd/dev-versions is "
        "missing, its own admin_setup_commands script runs through sudo, shown in the pane.",
        "watch": "--watch: keep cmk-dev-deploy running and redeploy on every change; "
        "unticked it deploys once and ends. Frozen while it runs.",
        "full": "--full (on by default): recreate the clone under /omd/dev-versions and redeploy "
        "everything since the site build, incremental state cleared. Frozen while it runs.",
        "export_deploy": "Write the cmk-dev-deploy pane's lines to a file,\n"
        + export.format(pane="cmk-dev-deploy"),
        "clear_deploy": "Empty the cmk-dev-deploy pane and its export buffer; "
        "cmk-dev-deploy keeps running.",
        "redeploy": "Deploy and build again everything this checkout changes since "
        f"{site}'s build, without recreating the clone: cmk-dev-deploy goes by content and "
        "its own record of what it deployed, never by mtime, so touching files does "
        "nothing - this drops the record (stops a running deploy first).\n"
        f"{redeploy}\n(the watcher as ticked).",
        "rebase": f"Rebase this checkout onto the commit {site}'s build was made from, in a "
        "dialog that shows git's output and asks before it changes anything:\n"
        f"$ cd {tilde(checkout or '.')} && BASE=$(cat {OMD_VERSIONS}/<version>/{REBASE_COMMIT})\n"
        + "\n".join(help_command(rebase[step]) for step in ("fetch", "show", "rebase"))
        + "\nRefused while cmk-dev-deploy runs. Checked first: no rebase or merge going on, "
        "not there already, a dry run for conflicts (git merge-tree). As you.",
    }[action]


class Watcher:
    """cmk-dev-deploy for one site: its command lines one after another, then WATCHER_ENDED.

    Runs as the developer - the tool refuses root and brings its own sudoers
    rule. SIGINT is the one signal it handles; SIGTERM would leave its
    frontend override behind, so that is the fallback, not the first choice.
    `-v`, because on a pipe the tool hides bazel's output and its skip reasons.
    A step ending in anything but 0 or 2 (deployed, a service failed to restart)
    ends the sequence; `stop()` ends the running step and starts no other.
    """

    def __init__(self, checkout: Path, site: str, sink: Sink, steps: list[list[str]]) -> None:
        """Run `steps` (argvs, see `deploy_argvs`) in `checkout`, their output into `sink`."""
        self.site = site
        self._checkout, self._sink, self._steps = checkout, sink, steps
        self._lock = threading.Lock()  # no step may start once stop() has looked
        self._stopped = False
        self.ended = False  # set before WATCHER_ENDED goes out (see _cu_tail_line)
        self.failed = False  # ended non-zero on its own, not by stop()
        self.proc: subprocess.Popen[bytes] | None = None
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"deploy {site}")
        self._thread.start()

    def _run(self) -> None:
        rc = 0
        for argv in self._steps:
            with self._lock:
                if self._stopped:
                    break
                self._sink("deploy", help_command(argv))
                try:
                    self.proc = proc = subprocess.Popen(
                        argv,
                        cwd=self._checkout,
                        env={**os.environ, "PYTHONUNBUFFERED": "1"},
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        process_group=0,
                    )
                except OSError as exc:  # no launcher, not executable, checkout gone
                    self._sink("deploy", f"cannot start: {exc}")
                    rc = -1
                    break
            assert proc.stdout is not None
            for raw in io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace"):
                if line := raw.rstrip("\n"):
                    self._sink("deploy", line)
            if (rc := proc.wait()) not in (0, 2):
                break
        self.failed = rc != 0 and not self._stopped
        self.ended = True
        self._sink("deploy", f"{WATCHER_ENDED} (rc={rc})")

    def alive(self) -> bool:
        return self._thread.is_alive()

    @property
    def stopped(self) -> bool:
        """stop() was called: whatever it ended with, nobody's deploy went through."""
        return self._stopped

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        with suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGINT)
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(proc.pid, signal.SIGTERM)
            with suppress(Exception):
                proc.wait(timeout=3)


DEV_VERSIONS: Final = Path("/omd/dev-versions")  # cmk-dev-deploy's clones, owned by the developer
# cmk-dev-deploy's own answer to "what does an administrator have to run?"
_DEPLOY_SETUP_PROGRAM = (
    "import sys; sys.path.insert(0, 'packages/cmk-dev-deploy'); "
    "from cmk.dev_deploy.site.sudoers import admin_setup_commands; "
    "print(admin_setup_commands(sys.argv[1]))"
)


# cmk-dev-deploy's own way to forget what it deployed (what --full does, minus the new clone)
_DEPLOY_FORGET_PROGRAM = (
    "import sys; from pathlib import Path; sys.path.insert(0, 'packages/cmk-dev-deploy'); "
    "from cmk.dev_deploy.state.deploy_state import delete_state, state_file_path; "
    "site = Path('/omd/sites', sys.argv[1]); print('forgetting', state_file_path(site)); "
    "delete_state(site)"
)


def forget_argv(checkout: Path, site: str) -> list[str]:
    """Drop cmk-dev-deploy's deploy state of `site`: its next deploy starts at the site build."""
    return [str(checkout / ".venv" / "bin" / "python3"), "-c", _DEPLOY_FORGET_PROGRAM, site]


REBASE_COMMIT: Final = "share/doc/COMMIT"  # in a version's dir: the commit it was built from
REBASE_SHOW: Final = (
    "Rebasing onto: %C(yellow)%h%C(reset) %C(cyan)%cd%C(reset) %C(green)%an%C(reset) — %s"
)
# what git leaves while a rebase, merge or cherry-pick waits for someone
REBASE_STOPPED: Final = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD")


def rebase_argvs(base: str, merge_base: str) -> dict[str, list[str]]:
    """The git commands that rebase a checkout onto `base`, the commit a site was built from;
    `merge_base` is where the checkout's own commits start.

    >>> rebase_argvs("B", "M")["rebase"], rebase_argvs("B", "M")["stopped"][:4]
    (['git', 'rebase', '--onto', 'B', 'M'], ['git', 'rev-parse', '--git-path', 'rebase-merge'])
    """
    return {
        "fetch": ["git", "fetch", "origin", base],
        "show": [
            "git",
            "show",
            "-s",
            "--color=always",
            "--date=format:%Y-%m-%d %H:%M:%S",
            base,
            f"--format={REBASE_SHOW}",
        ],
        "stopped": [
            "git",
            "rev-parse",
            *itertools.chain.from_iterable(("--git-path", name) for name in REBASE_STOPPED),
        ],
        "merge_base": ["git", "merge-base", "HEAD", "@{upstream}"],
        # past `merge_base` after an earlier rebase: the build rebased onto then
        "on_base": ["git", "merge-base", "HEAD", base],
        # both true: the checkout's own commits sit on base already
        "contains": ["git", "merge-base", "--is-ancestor", base, "HEAD"],
        "behind": ["git", "merge-base", "--is-ancestor", merge_base, base],
        "dry_run": [
            "git",
            "merge-tree",
            "--write-tree",
            "--name-only",
            f"--merge-base={merge_base}",
            base,
            "HEAD",
        ],
        "rebase": ["git", "rebase", "--onto", base, merge_base],
        "abort": ["git", "rebase", "--abort"],
    }


def deploy_ready(site: str) -> bool:
    """What cmk-dev-deploy checks before it wants a terminal: its sudoers rule and its dir."""
    try:
        probe = subprocess.run(
            ["sudo", "-n", "-u", site, "--", "true"], capture_output=True, check=False, timeout=10
        )
        owned = DEV_VERSIONS.is_dir() and DEV_VERSIONS.stat().st_uid == os.getuid()
    except OSError, subprocess.TimeoutExpired:
        return False
    return probe.returncode == 0 and owned


def deploy_setup(log: Log, checkout: Path, site: str, sink: Sink) -> bool:
    """Be the administrator cmk-dev-deploy asks for: it has no terminal, we have root.

    Its sudo cannot borrow our timestamp, so without its sudoers rule and
    its directory it gives up. Pressing deploy (or --deploy) is the consent its own
    [y/N] would have asked for; the script is its own, shown before it runs.
    """
    script = deploy_setup_script(checkout, site)
    sink("deploy", "cmk-dev-deploy needs this once, as root - cmk-up runs it:")
    for text in script.splitlines():
        sink("deploy", f"    {text}")
    log.run(
        [*log.sudo.prefix(), "bash", "-s"],
        "deploy",
        f"{site}: setting up cmk-dev-deploy",
        feed=script,
        sink=lambda text, err: sink("error" if err else "deploy", text),
    )
    if match := re.search(r"/etc/sudoers\.d/\S+", script):
        log.sudoers_installed[site] = match.group()
        log.row(
            Row(
                "main",
                site,
                "sudoers rule",
                match.group(),
                "installed",
                "for cmk-dev-deploy; removed with the site",
            )
        )
    if not deploy_ready(site):
        sink("error", "! still not enough for cmk-dev-deploy - see above")
        return False
    return True


def deploy_setup_script(checkout: Path, site: str) -> str:
    """The shell script cmk-dev-deploy tells an administrator to run - taken, not rewritten."""
    try:
        proc = subprocess.run(
            [str(checkout / ".venv" / "bin" / "python3"), "-c", _DEPLOY_SETUP_PROGRAM, site],
            cwd=checkout,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CmkUpError(f"cmk-dev-deploy did not say what it needs: {exc}") from exc
    if proc.returncode != 0 or not proc.stdout.strip():
        tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
        raise CmkUpError(f"cmk-dev-deploy did not say what it needs: {tail}")
    return proc.stdout


HINT_TOOL = "bold cyan"  # tool names in a markup hint
HINT_PATH = "yellow"  # paths in a markup hint
# what help texts highlight, on top of `backticked` commands (see marked)
MARKS: Final = (
    (re.compile(r"(?m)^\$ .*$"), HINT_TOOL),  # a command line, as help_command writes it
    (re.compile(r"(?<![\w/.-])--?[A-Za-z][\w-]*"), HINT_TOOL),  # options
    (re.compile(r"\b[A-Z][A-Z0-9_]+=[^\s,;)]+"), HINT_TOOL),  # NAME=value
    (  # the tools cmk-up drives, named in prose
        re.compile(
            r"(?<![\w/.-])(?:cmk-up|cmk-dev-deploy|cmk-dev-install|cmk-dev-site|use-dump|omd|sudo"
            r"|apt-get|dpkg)(?![\w/-]|\.\w)"
        ),
        HINT_TOOL,
    ),
    (re.compile(r"(?<![\w.$/])(?:~|\.)?/[\w.~][^\s,;:)'\"]*(?<![.])"), HINT_PATH),
    (re.compile(r"\b(?:Ctrl|Shift|Alt)-\w\b|\b(?:Enter|Space|Esc|Escape|F1)\b"), "bold"),
    (re.compile(r"\b\d[\d,.]*\s?(?:s|ms|lines|MiB|KiB|%)(?!\w)"), "bold"),
)


def marked(text: str) -> Text:
    """A help text with commands, options, paths, keys and values highlighted - one rule for all.

    `backticks` mark a command or value explicitly; they are dropped.
    """
    parts = re.split(r"`([^`]+)`", text)
    out = Text.assemble(*((part, HINT_TOOL) if idx % 2 else part for idx, part in enumerate(parts)))
    for pattern, style in MARKS:
        out.highlight_regex(pattern, style)
    return out


def tilde(path: Path | str) -> str:
    """A path with $HOME as ~."""
    home, text = str(Path.home()), str(path)
    return "~" + text[len(home) :] if text == home or text.startswith(home + "/") else text


def hint_path(path: Path | str) -> str:
    """A path for a markup hint: coloured, escaped, $HOME as ~."""
    return f"[{HINT_PATH}]{escape(tilde(path))}[/]"


def git_toplevel(here: Path) -> Path | None:
    """The toplevel of the git checkout `here` is in, None if it is in none or gone."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
            cwd=here,
        )
    except OSError:  # `here` was removed since the playbook was loaded
        return None
    return Path(proc.stdout.strip()) if proc.returncode == 0 else None


def deploy_checkout(site_version: str, where: Path | None = None) -> tuple[Path | None, str]:
    """The checkout cmk-dev-deploy would run from, or None and why not (Rich markup).

    `where` is the site's `checkout:`, else the current directory: it has to be (in) a
    Checkmk checkout with the launcher and its venv, and its BRANCH_VERSION has to be
    the site's.
    """
    here = where or Path.cwd()
    root = git_toplevel(here)
    branch = _branch_version_in(root / "defines.make") if root else None
    missing = [
        rel
        for rel in ("scripts/cmk-dev-deploy.py", ".venv/bin/python3")
        if root and not (root / rel).is_file()
    ]
    cmk_up, dev_deploy = f"[{HINT_TOOL}]cmk-up[/]", f"[{HINT_TOOL}]cmk-dev-deploy[/]"
    why = (
        f"{hint_path(here)} is no Checkmk checkout - fix the site's checkout: to deploy "
        f"with {dev_deploy}"
        if (root is None or branch is None) and where is not None
        else f"{hint_path(here)} is no Checkmk checkout - start {cmk_up} from one or give "
        f"the site a checkout: to deploy with {dev_deploy}"
        if root is None or branch is None
        else f"the checkout {hint_path(root)} is {branch}, the site runs {escape(site_version)}"
        if not site_version.startswith(branch + ".")
        else f"the checkout {hint_path(root)} has no "
        + " and no ".join(hint_path(rel) for rel in missing)
        + (f" - run [{HINT_TOOL}]make .venv[/] in it" if ".venv/bin/python3" in missing else "")
        if missing
        else ""
    )
    return (None, why) if why else (root, "")


# --------------------------------------------------------------------------- playbook


@dataclass
class Flap:
    """A service state that moves: one state per window of `interval` seconds."""

    interval: int  # window = unix_time // interval
    policy: str  # "random": drawn per window from seed+name+window; "cycle": round robin
    states: list[str]  # normalised "0".."3", never "P"; repeating a state weights it


@dataclass(frozen=True)
class Marks:
    """Runtime state of a host or service (MARK_KEYS): what an operator would have done."""

    acked: str = ""  # the acknowledgement's comment; "": none
    downtime: tuple[int, str] | None = None  # minutes from now on, comment
    comments: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        """Whether there is anything to set."""
        return bool(self.acked or self.downtime or self.comments)


@dataclass
class Service:
    name: str
    state: str  # "0".."3"/"P"; "" for a flapping service - every consumer branches on flap
    summary: str = ""
    details: str = ""
    perfdata: str = "-"
    flap: Flap | None = None
    passive: bool = False  # a custom_checks rule with freshness: no active check at all
    freshness: int = 1  # minutes until the core fills in the declared state
    cached: int = 0  # seconds the agent data is cached for; 0: not cached
    # the marker on the local line instead of the section header. That is what a
    # real cached local check emits - and the core never learns of it, so the
    # service has no cached_at. The blind spot, on purpose.
    cached_line: bool = False
    marks: Marks = field(default_factory=Marks)


class Relation(NamedTuple):
    """One `relations:` entry: `host` is the other end, `direction` where this host sits."""

    host: str
    direction: str  # parent: this host is `host`'s management board; child: the reverse
    expect: str  # stored, or refused: Checkmk is expected not to store it


class Claim(NamedTuple):
    """A declared relation as Checkmk's discovery stores it: board -> OS host."""

    board: str
    os: str
    expect: str

    @property
    def key(self) -> str:
        """The discovery's key for the proposal (`host_relation_detection.py`)."""
        return f"{self.board}|management|{self.os}"

    @property
    def ident(self) -> str:
        return f"{self.board} -> {self.os}"


@dataclass
class Host:
    name: str
    folder: str
    transport: str
    attributes: dict[str, Any] = field(default_factory=dict)
    services: list[Service] = field(default_factory=list)
    agent_dump: Path | bytes | None = None  # bytes: the content, written in the playbook
    snmp_walk: Path | bytes | None = None
    register_agent: bool = False  # the machine's own agent, registered via cmk-agent-ctl
    shadow: bool = False  # a CMC shadow host (shadow_hosts config): no REST host, no checks
    nodes: list[str] = field(default_factory=list)  # a cluster: services come from the nodes
    relations: list[Relation] = field(default_factory=list)
    marks: Marks = field(default_factory=Marks)

    @property
    def is_snmp(self) -> bool:
        return self.snmp_walk is not None

    @property
    def agent_services(self) -> list[Service]:
        """Services the agent data carries; passive ones are custom_checks instead."""
        return [svc for svc in self.services if not svc.passive]

    @property
    def is_custom(self) -> bool:
        """Services declared as custom_checks - no agent, no discovery."""
        return self.transport == "custom_check" and bool(self.services)


@dataclass
class SiteSpec:
    name: str
    url: str
    user: str
    secret: str
    on_conflict: str
    folder: str
    transport: str
    verify_timeout: int
    seed: Any = 0
    on_conflict_from: str = "the built-in default"  # which layer said so, for the message
    version: str | None = None
    omd_config: dict[str, str] = field(default_factory=dict)  # explicit `omd config set` pairs
    remotes: list[str] = field(default_factory=list)  # distributed: sites this one replicates to
    generated: dict[str, int] = field(default_factory=dict)
    roles: dict[str, Any] = field(default_factory=dict)
    contact_groups: dict[str, Any] = field(default_factory=dict)
    host_groups: dict[str, Any] = field(default_factory=dict)
    host_tag_groups: dict[str, Any] = field(default_factory=dict)  # id: _tag_group_body's input
    service_groups: dict[str, Any] = field(default_factory=dict)
    time_periods: dict[str, Any] = field(default_factory=dict)  # name: REST body without name
    users: dict[str, Any] = field(default_factory=dict)
    hosts: list[Host] = field(default_factory=list)
    bi_config: dict[str, Any] = field(default_factory=dict)
    rules: list[Any] = field(default_factory=list)
    global_settings: dict[str, Any] = field(default_factory=dict)
    checkout: Path | None = None  # deploy from here instead of the current directory
    user_profile: dict[str, Any] = field(default_factory=dict)  # for every human user
    agent_discovery: str = "rest"  # AGENT_DISCOVERY
    preset: str = "development"  # PRESETS

    @property
    def needs_sudo(self) -> bool:
        if self.global_settings:
            return True
        return any(
            h.is_snmp or h.agent_dump or h.shadow or (h.services and h.transport == "dump")
            for h in self.hosts
        )

    @property
    def real_hosts(self) -> list[Host]:
        """Hosts that exist in Setup - everything but the shadow ones and the clusters."""
        return [h for h in self.hosts if not h.shadow and not h.nodes]

    @property
    def clusters(self) -> list[Host]:
        return [h for h in self.hosts if h.nodes]

    @property
    def discovered(self) -> list[Host]:
        """The hosts REST service discovery runs on (custom_checks come with the activation)."""
        return [
            h
            for h in self.real_hosts
            if not h.is_custom
            and (
                h.agent_services
                or h.agent_dump
                or h.snmp_walk
                or (h.register_agent and self.agent_discovery == "rest")
            )
        ]

    @property
    def shadow_hosts(self) -> list[Host]:
        return [h for h in self.hosts if h.shadow]


class TourStep(NamedTuple):
    """One `tour:` step: its kind (TOUR_OPTIONS), the value under that key, its options."""

    kind: str
    value: Any
    options: dict[str, Any]


# step kind -> the options it takes besides its own key
TOUR_OPTIONS: Final = {
    "open": {"as", "site"},
    "caption": set(),
    "hover": {"hold"},
    "click": {"hold"},
    "type": {"into"},
    "key": {"hold"},
    "scroll": {"to", "speed"},
    "wait": set(),
    "shot": {"of"},
    "pause": set(),
}
TOUR_TARGETS: Final = ({"text"}, {"role", "name"}, {"role"}, {"row", "column"}, {"row"})
# target names that stand for what the new monitoring tables call them
TOUR_SHORTHANDS: Final = {
    "table": ".monitoring-table, table.data",  # not the sidebar's tables
    "search": "input[type='search'], input[placeholder*='search' i]",
}


def parse_tour(raw: object, where: str) -> list[TourStep]:
    """A `tour:` list, each step a mapping with one step key (TOUR_OPTIONS) and its options.

    >>> parse_tour([{"open": "view.py", "as": "operator"}, {"key": ["Alt", "k"], "hold": 3}],
    ...            "tour")  # doctest: +NORMALIZE_WHITESPACE
    [TourStep(kind='open', value='view.py', options={'as': 'operator'}),
     TourStep(kind='key', value=['Alt', 'k'], options={'hold': 3})]
    >>> parse_tour([{"hover": {"row": "h1", "column": "name"}, "hold": 2}], "tour")[0].value
    {'row': 'h1', 'column': 'name'}
    >>> parse_tour([{"jump": "x"}], "tour")
    Traceback (most recent call last):
    cmk_up.cli.PlaybookError: tour step 1: one of caption, click, hover, key, open, pause, scroll, shot, type, wait - got jump
    >>> parse_tour([{"type": "x"}], "tour")
    Traceback (most recent call last):
    cmk_up.cli.PlaybookError: tour step 1 (type): 'into' says where to type
    """
    if not isinstance(raw, list):
        raise PlaybookError(f"{where} must be a list of steps")
    return [
        _tour_step(_as_dict(step, f"{where} step {idx}"), f"{where} step {idx}")
        for idx, step in enumerate(raw, 1)
    ]


def _tour_step(raw: dict[str, Any], what: str) -> TourStep:
    kinds = [key for key in raw if key in TOUR_OPTIONS]
    if len(kinds) != 1:
        raise PlaybookError(
            f"{what}: one of {', '.join(sorted(TOUR_OPTIONS))} - got {', '.join(raw) or 'nothing'}"
        )
    kind = kinds[0]
    what = f"{what} ({kind})"
    options = {key: value for key, value in raw.items() if key != kind}
    _reject_unknown(options, TOUR_OPTIONS[kind], what)
    value = raw[kind]
    for key in ("hold", "speed"):
        if key in options and not (
            isinstance(options[key], int | float)
            and not isinstance(options[key], bool)
            and options[key] > 0
        ):
            raise PlaybookError(f"{what}: {key} is a number > 0")
    texts = {"open": value, "caption": value, "type": value, "shot": value}
    if kind in texts and not (isinstance(value, str) and value):
        raise PlaybookError(f"{what}: needs a text")
    if kind == "type" and "into" not in options:
        raise PlaybookError(f"{what}: 'into' says where to type")
    keys = [value] if isinstance(value, str) else value
    if kind == "key" and not (
        isinstance(keys, list) and keys and all(isinstance(key, str) and key for key in keys)
    ):
        raise PlaybookError(f"{what}: a key name or a list of them, e.g. [Alt, k]")
    for target in (
        *([value] if kind in ("hover", "click", "scroll", "wait") else []),
        *(options[key] for key in ("into", "of") if key in options),
        *([options["to"]] if kind == "scroll" and "to" in options else []),
    ):
        _tour_target(target, what)
    return TourStep(kind, value, options)


def _tour_target(target: object, what: str) -> None:
    """A CSS selector, `{text}`, `{role, name}` or the table shorthand `{row, column}`."""
    shapes = " or ".join("{" + ", ".join(sorted(shape)) + "}" for shape in TOUR_TARGETS[::2])
    if isinstance(target, str) and target:
        return
    if not isinstance(target, dict) or set(target) not in TOUR_TARGETS:
        raise PlaybookError(f"{what}: a target is a CSS selector, {shapes} - got {target!r}")
    if not all(isinstance(value, str) and value for value in target.values()):
        raise PlaybookError(f"{what}: the parts of a target are texts - got {target!r}")


TOUR_WORDS: Final = {
    "as": "as {}",
    "site": "on {}",
    "into": "into {}",
    "of": "of {}",
    "to": "to {}",
    "hold": "for {} s",
    "speed": "at speed {}",
}


def tour_line(step: TourStep) -> str:
    """A step the way the log, a dry run and --list-phases say it.

    >>> tour_line(TourStep("open", "view.py", {"as": "operator"}))
    'open view.py as operator'
    >>> tour_line(TourStep("hover", {"row": "h1", "column": "name"}, {"hold": 2}))
    'hover row h1, column name for 2 s'
    >>> tour_line(TourStep("type", "edge", {"into": "search"}))
    "type 'edge' into search"
    """
    value, kind = step.value, step.kind
    shown = (
        repr(value)
        if kind in ("type", "caption", "pause") and value
        else "+".join([value] if isinstance(value, str) else value)
        if kind == "key"
        else str(value or "")
        if kind in ("open", "shot", "pause")
        else target_text(value)
    )
    rest = [TOUR_WORDS[key].format(target_text(option)) for key, option in step.options.items()]
    return " ".join(word for word in (kind, shown, *rest) if word)


def target_text(target: object) -> str:
    """A target in words: the selector, or its parts.

    >>> target_text({"role": "button", "name": "Save"}), target_text("table")
    ('role button, name Save', 'table')
    """
    return (
        ", ".join(f"{k} {v}" for k, v in target.items())
        if isinstance(target, dict)
        else str(target)
    )


@dataclass
class Phase:
    """One configuration applied as a unit; phases run in playbook order."""

    name: str
    description: str
    specs: list[SiteSpec] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    tour: list[TourStep] = field(default_factory=list)  # GUI steps once the phase stands


# "3.0>=2026.09.29": a daily build of the branch, from that date on (">": after it)
DATE_BOUND: Final = re.compile(
    r"(?P<base>\d+\.\d+)(?:\.\d+)?(?P<op>>=|>)(?P<date>\d{4}[.-]\d{2}[.-]\d{2})"
)
DAILY_DIR: Final = re.compile(r"\d+\.\d+\.\d+-(?P<date>\d{4}\.\d{2}\.\d{2})\.")


@dataclass
class VersionSpec:
    """One `versions:` entry: what cmk-dev-install is asked for."""

    name: str
    spec: str
    edition: str | None = None
    local_path: Path | None = None
    keep_updated: bool = False
    alias: str | None = None
    force_install: bool = False  # installed even when no site runs on it

    @property
    def bound(self) -> tuple[str, str, str] | None:
        """(branch, ">=" or ">", date as YYYY.MM.DD) of a date-bound spec, else None."""
        found = DATE_BOUND.fullmatch(self.spec)
        return (
            None if found is None else (found["base"], found["op"], found["date"].replace("-", "."))
        )

    def install_spec(self) -> str:
        """What cmk-dev-install gets: a date-bound spec asks for the branch's newest daily."""
        return self.bound[0] if self.bound else self.spec

    def prefix(self) -> str:
        """The start every matching /omd/versions dir name shares."""
        if self.bound:
            return self.bound[0] + "."
        if re.fullmatch(r"\d+\.\d+", self.spec):
            return self.spec + "."
        if self.spec.endswith("-daily"):
            return self.spec[: -len("daily")]
        return self.spec

    def matches(self, version_dir: str) -> bool:
        if not version_dir.startswith(self.prefix()):
            return False
        return (self.edition is None or _edition_of(version_dir) == self.edition) and (
            self.bound is None or _daily_meets(version_dir, *self.bound[1:])
        )


def _daily_meets(version_dir: str, op: str, date: str) -> bool:
    """A daily build's dir against a date bound; a release (no date) never meets one."""
    found = DAILY_DIR.match(version_dir)
    return found is not None and (found["date"] >= date if op == ">=" else found["date"] > date)


@dataclass
class Playbook:
    phases: list[Phase]
    versions: dict[str, VersionSpec] = field(default_factory=dict)
    explicit: bool = True  # False: a 'sites:' playbook, one implicit phase
    mock_auth: str | None = None  # top-level `mock_auth:`, one of MOCK_AUTH_MODES
    demo: str | None = None  # top-level `demo:`, one of DEMO_CHOICES
    deploy: str | None = None  # top-level `deploy:`, one of DEPLOY_CHOICES
    complain: bool | None = None  # top-level `complain:`, None: not said


def _as_dict(value: object, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise PlaybookError(f"{what} must be a mapping, got {type(value).__name__}")
    return value


def _group_alias(name: str, raw: object, what: str) -> str:
    """A contact or host group is `name: alias` or `name: {alias: ...}`."""
    return str(raw if isinstance(raw, str) else _as_dict(raw, what).get("alias", name))


def _enabled(entries: dict[str, Any], what: str) -> dict[str, Any]:
    """`entries` without those marked `disabled: true`, as if they were not there."""
    if bad := [
        name
        for name, entry in entries.items()
        if isinstance(entry, dict) and not isinstance(entry.get("disabled", False), bool)
    ]:
        raise PlaybookError(f"{what} '{bad[0]}': disabled must be true or false")
    return {
        name: entry
        for name, entry in entries.items()
        if not (isinstance(entry, dict) and entry.get("disabled") is True)
    }


def _reject_unknown(got: dict[str, Any], known: set[str], what: str) -> None:
    unknown = sorted(set(got) - known)
    if unknown:
        raise PlaybookError(
            f"{what}: unknown key(s) {', '.join(unknown)} - known keys are "
            f"{', '.join(sorted(known))}"
        )


def _parse_state(raw: object, what: str) -> str:
    key = str(raw).strip().upper()
    if key not in STATES:
        raise PlaybookError(
            f"{what}: invalid state {raw!r} - use one of OK/WARN/CRIT/UNKNOWN/P or 0..3"
        )
    return STATES[key]


def _parse_flap(raw: object, what: str) -> Flap:
    raw = _as_dict(raw, f"{what} flap")
    _reject_unknown(raw, FLAP_KEYS, f"{what} flap")
    try:
        interval = int(raw.get("interval", 0))
    except TypeError, ValueError:
        interval = 0
    if interval < 1:
        raise PlaybookError(f"{what}: flap interval must be a whole number of seconds >= 1")
    policy = str(raw.get("policy", "random"))
    if policy not in FLAP_POLICIES:
        raise PlaybookError(f"{what}: flap policy must be one of {', '.join(FLAP_POLICIES)}")
    states = raw.get("states", FLAP_DEFAULT_STATES)
    if not isinstance(states, list) or not states:
        raise PlaybookError(f"{what}: flap states must be a non-empty list")
    codes = [_parse_state(state, what) for state in states]
    if "P" in codes:
        raise PlaybookError(
            f"{what}: state 'P' derives the state from perfdata levels - a flapping service "
            f"picks its state itself"
        )
    return Flap(interval=interval, policy=policy, states=codes)


def _parse_service(raw: object, what: str) -> Service:
    if not isinstance(raw, dict):
        raise PlaybookError(f"{what} must be a mapping with at least 'name' and 'state'")
    _reject_unknown(raw, SERVICE_KEYS, what)
    name = raw.get("name")
    if not name or not isinstance(name, str):
        raise PlaybookError(f"{what}: 'name' is required and must be a string")
    if '"' in name or "'" in name:
        raise PlaybookError(f"{what}: service name may not contain quotes ({name!r})")
    flap = _parse_flap(raw["flap"], what) if "flap" in raw else None
    if flap is not None and "state" in raw:
        raise PlaybookError(
            f"{what}: a flapping service has no fixed 'state' - list the states in flap.states"
        )
    if flap is None and "state" not in raw:
        raise PlaybookError(f"{what}: 'state' is required")
    summary = str(raw.get("summary", ""))
    if flap is not None and not summary:
        # also what verification looks for in the plugin output
        summary = f"flapping ({flap.policy}, every {flap.interval}s)"
    passive = _flag(raw.get("passive", False), f"{what}: passive")
    freshness = _positive_int(raw.get("freshness", 1), f"{what}: freshness (minutes)")
    cached, cached_line = _parse_cached(raw.get("cached", 0), what)
    if "freshness" in raw and not passive:
        raise PlaybookError(f"{what}: 'freshness' only applies to a passive service")
    if flap is not None and (passive or cached):
        raise PlaybookError(f"{what}: a flapping service can be neither passive nor cached")
    if passive and cached:
        raise PlaybookError(f"{what}: a passive service has no agent data to cache")
    return Service(
        name=name,
        state="" if flap is not None else _parse_state(raw["state"], what),
        summary=summary,
        details=str(raw.get("details", "")),
        perfdata=str(raw.get("perfdata", "-")) or "-",
        flap=flap,
        passive=passive,
        freshness=freshness,
        cached=cached,
        cached_line=cached_line,
        marks=_parse_marks(raw, what),
    )


MARK_COMMENT: Final = "set by cmk-up"  # the comment of an acknowledgement or downtime without one


def _parse_marks(raw: Mapping[str, Any], what: str) -> Marks:
    """MARK_KEYS of a host or service: `acked: true` or its comment, `downtime: <minutes>`
    or `{duration, comment}`, `comments:` one or a list.

    >>> _parse_marks({"acked": True, "downtime": 30, "comments": "look"}, "host 'h'")
    Marks(acked='set by cmk-up', downtime=(30, 'set by cmk-up'), comments=('look',))
    >>> _parse_marks({"downtime": {"duration": 90, "comment": "patching"}}, "h").downtime
    (90, 'patching')
    >>> _parse_marks({"acked": 1}, "host 'h'")
    Traceback (most recent call last):
    cmk_up.cli.PlaybookError: host 'h': acked is true or the acknowledgement's comment
    """
    acked, downtime, comments = (raw.get(key) for key in MARK_KEYS)
    if not isinstance(acked, bool | str | None):
        raise PlaybookError(f"{what}: acked is true or the acknowledgement's comment")
    given = _as_dict(downtime, f"{what} downtime") if isinstance(downtime, dict) else {}
    _reject_unknown(given, {"duration", "comment"}, f"{what} downtime")
    notes = [comments] if isinstance(comments, str) else comments or []
    if not isinstance(notes, list) or not all(isinstance(n, str) and n for n in notes):
        raise PlaybookError(f"{what}: comments is a text or a list of texts")
    return Marks(
        acked=acked if isinstance(acked, str) else MARK_COMMENT if acked else "",
        downtime=None
        if downtime is None
        else (
            _positive_int(given.get("duration", downtime), f"{what}: downtime (minutes)"),
            str(given.get("comment", MARK_COMMENT)),
        ),
        comments=tuple(notes),
    )


def _parse_cached(raw: object, what: str) -> tuple[int, bool]:
    """`cached: 300`, or `cached: {interval: 300, form: line}`.

    The header form (`<<<local:sep(0):cached(...)>>>`) is the one the core
    reads; the line form is what the agent emits for a cached *local* check,
    which only the local plugin ever sees.
    """
    if isinstance(raw, dict):
        _reject_unknown(raw, {"interval", "form"}, f"{what}: cached")
        form = str(raw.get("form", "header"))
        if form not in ("header", "line"):
            raise PlaybookError(f"{what}: cached form is 'header' or 'line', not '{form}'")
        interval = _positive_int(raw.get("interval"), f"{what}: cached interval (seconds)")
        return interval, form == "line"
    return _positive_int(raw, f"{what}: cached (seconds)", zero_ok=True), False


def _check_cache_uniform(host: str, services: list[Service]) -> None:
    """One <<<local>>> section carries one cache state, so a host must too.

    cache_info is per section, not per service (parser/_agent.py:631,
    checkers.py:1122), so a header on a mixed section would report every
    service of the host as cached. The line form touches no header and mixes
    freely.
    """
    intervals = {svc.cached for svc in services if svc.cached and not svc.cached_line}
    if not intervals:
        return
    odd = next((svc for svc in services if svc.cached_line or svc.cached != max(intervals)), None)
    if len(intervals) == 1 and odd is None:
        return
    raise PlaybookError(
        f"host '{host}': cached agent data is a property of the whole <<<local>>> section, "
        f"so every service needs the same 'cached' interval"
        + (f" - '{odd.name}' does not" if odd else f" - got {sorted(intervals)}")
    )


def _flag(raw: object, what: str) -> bool:
    """A yes/no value: YAML's true/false only - bool("no") would be True."""
    if not isinstance(raw, bool):
        raise PlaybookError(f"{what} must be true or false, not {raw!r}")
    return raw


def _site_name(name: object, what: str) -> str:
    if not isinstance(name, str) or SITE_NAME.fullmatch(name) is None:
        raise PlaybookError(
            f"{what} {name!r} is no valid site name: a letter or _, then letters, digits "
            "or _, at most 16 characters (omd's rule; no '-')"
        )
    return name


def _positive_int(raw: object, what: str, *, zero_ok: bool = False) -> int:
    try:
        value = int(raw) if isinstance(raw, int | float | str) else -1
    except ValueError:
        value = -1
    if value < (0 if zero_ok else 1):
        raise PlaybookError(f"{what} must be a whole number >= {0 if zero_ok else 1}")
    return value


def _parse_host(
    name: str, raw: object, site_defaults: dict[str, Any], base: Path, ctx: EvalContext
) -> Host:
    raw = _as_dict(raw, f"host '{name}'")
    _reject_unknown(raw, HOST_KEYS, f"host '{name}'")
    services = _host_services(name, raw, ctx)
    agent_dump = raw.get("agent_dump")
    snmp_walk = raw.get("snmp_walk")
    if sum([bool(services), bool(agent_dump), bool(snmp_walk)]) > 1:
        raise PlaybookError(
            f"host '{name}': 'services', 'agent_dump' and 'snmp_walk' are mutually exclusive"
        )
    nodes = [str(node) for node in raw.get("nodes") or []]
    if "nodes" in raw:
        _check_cluster(name, raw, nodes)
    transport = str(raw.get("transport", site_defaults["transport"]))
    if transport not in TRANSPORTS:
        raise PlaybookError(f"host '{name}': transport must be one of {', '.join(TRANSPORTS)}")
    shadow = _flag(raw.get("shadow", False), f"host '{name}': shadow")
    if shadow:
        _check_shadow(name, raw, services)
    if transport == "custom_check":
        _check_custom_check(name, raw, services)
    _check_cache_uniform(name, [svc for svc in services if not svc.passive])
    return Host(
        name=name,
        folder=str(raw.get("folder", site_defaults["folder"])),
        transport=transport,
        attributes=_host_attributes(name, raw, ctx, transport),
        services=services,
        agent_dump=_resolve(agent_dump, base, f"host '{name}' agent_dump", "agent_output"),
        snmp_walk=_resolve(snmp_walk, base, f"host '{name}' snmp_walk", "walks"),
        register_agent=_flag(raw.get("register_agent", False), f"host '{name}': register_agent"),
        shadow=shadow,
        nodes=nodes,
        relations=_parse_relations(name, raw.get("relations")),
        marks=_parse_marks(raw, f"host '{name}'"),
    )


def _host_services(name: str, raw: dict[str, Any], ctx: EvalContext) -> list[Service]:
    services: list[Service] = []
    for idx, svc in enumerate(
        _container(
            raw.get("services"), f"host '{name}' services", "list", f"hosts/{name}/services", ctx
        )
    ):
        what = f"host '{name}' service #{idx + 1}"
        if isinstance(svc, str):
            # one service as a snippet, e.g. FlappyService(...); the index gives
            # every item its own random stream
            snippet = _eval_snippet(svc, what, f"hosts/{name}/services/{idx}", ctx)
            services.append(_parse_service(_normalise(snippet, what), what))
        else:
            services.append(_parse_service(svc, what))
    names = [svc.name for svc in services]
    if len(set(names)) != len(names):
        dupes = sorted({n for n in names if names.count(n) > 1})
        raise PlaybookError(f"host '{name}': duplicate service name(s): {', '.join(dupes)}")
    return services


def _parse_relations(name: str, raw: object) -> list[Relation]:
    """`relations:` of one host; what the discovery could never store is refused here."""
    where = f"host '{name}' relations"
    if raw is not None and not isinstance(raw, list):
        raise PlaybookError(f"{where}: a list of {{host, direction}} entries is expected")
    entries = [_as_dict(entry, f"{where} #{idx + 1}") for idx, entry in enumerate(raw or [])]
    for idx, entry in enumerate(entries):
        _reject_unknown(entry, RELATION_KEYS, f"{where} #{idx + 1}")
    relations = [
        Relation(
            str(entry.get("host", "")),
            str(entry.get("direction", "")),
            str(entry.get("expect", "stored")),
        )
        for entry in entries
    ]
    problems = [
        *(
            f"#{idx + 1}: kind must be 'management', the one kind Checkmk has"
            for idx, entry in enumerate(entries)
            if entry.get("kind", "management") != "management"
        ),
        *(f"#{idx + 1}: 'host' is required" for idx, rel in enumerate(relations) if not rel.host),
        *(
            f"#{idx + 1}: direction must be one of {', '.join(RELATION_DIRECTIONS)}"
            for idx, rel in enumerate(relations)
            if rel.direction not in RELATION_DIRECTIONS
        ),
        *(
            f"#{idx + 1}: expect must be one of {', '.join(RELATION_EXPECT)}"
            for idx, rel in enumerate(relations)
            if rel.expect not in RELATION_EXPECT
        ),
        *(
            f"#{idx + 1}: a host cannot be related to itself"
            for idx, rel in enumerate(relations)
            if rel.host == name
        ),
        *(
            f"'{other}' is listed as both parent and child - Checkmk refuses that on save, "
            "and the discovery can never propose it"
            for other in sorted(
                {rel.host for rel in relations if rel.direction == "parent"}
                & {rel.host for rel in relations if rel.direction == "child"}
            )
        ),
    ]
    if problems:
        raise PlaybookError(f"{where}: " + "; ".join(problems))
    return relations


def relation_claims(hosts: list[Host]) -> list[Claim]:
    """Every declared relation as board -> OS host, once; a pair declared both ways stays two.

    Both ends may declare the same relation; they must expect the same then.
    """
    expected: dict[tuple[str, str], str] = {}
    for host in hosts:
        for rel in host.relations:
            pair = (host.name, rel.host) if rel.direction == "parent" else (rel.host, host.name)
            if expected.setdefault(pair, rel.expect) != rel.expect:
                raise PlaybookError(
                    f"relation {pair[0]} -> {pair[1]}: declared on both hosts with "
                    f"different 'expect' ({expected[pair]} and {rel.expect})"
                )
    return [Claim(board, os, expect) for (board, os), expect in expected.items()]


RELATION_GROUP_MAX: Final = 20  # the discovery drops a label group outside 2..20 hosts


def relation_rounds(claims: list[Claim]) -> list[dict[str, list[str]]]:
    """Claims spread over discovery findings: per round board -> OS hosts.

    A host carries one value of a label, so it is in one group per round; a group
    is one board and at most RELATION_GROUP_MAX - 1 OS hosts.
    """
    rounds: list[dict[str, list[str]]] = []
    for claim in claims:
        fitting = next((rnd for rnd in rounds if _round_fits(rnd, claim)), None)
        if fitting is None:
            fitting = {}
            rounds.append(fitting)
        fitting.setdefault(claim.board, []).append(claim.os)
    return rounds


def _round_fits(rnd: dict[str, list[str]], claim: Claim) -> bool:
    members = {host for board, oses in rnd.items() for host in (board, *oses)}
    group = rnd.get(claim.board)
    return claim.os not in members and (
        len(group) < RELATION_GROUP_MAX - 1 if group is not None else claim.board not in members
    )


# persisted on the hosts: renaming them strands the labels of every earlier run
RELATION_PAIR_LABEL: Final = "cmk-up/relation-pair-{}"
RELATION_BOARD_LABEL: Final = "cmk-up/relation-board-{}"


def relation_labels(rounds: list[dict[str, list[str]]]) -> dict[str, dict[str, str]]:
    """The labels that make the discovery propose exactly these groups, per host."""
    labels: dict[str, dict[str, str]] = {}
    for idx, rnd in enumerate(rounds):
        for board, oses in rnd.items():
            labels.setdefault(board, {}).update(
                {RELATION_PAIR_LABEL.format(idx): board, RELATION_BOARD_LABEL.format(idx): "yes"}
            )
            for os_host in oses:
                labels.setdefault(os_host, {})[RELATION_PAIR_LABEL.format(idx)] = board
    return labels


def relation_findings(rounds: list[dict[str, list[str]]]) -> list[dict[str, Any]]:
    """The scan request's findings: one per round, marked by the board label."""
    return [
        {
            "id": f"cmk-up-{idx}",
            "kind": "management",
            "marked_by": {
                "source": "label",
                "name": RELATION_BOARD_LABEL.format(idx),
                "value": "yes",
            },
            "paired_by": {"source": "label", "name": RELATION_PAIR_LABEL.format(idx)},
        }
        for idx in range(len(rounds))
    ]


def core_relations(custom_variables: Mapping[str, str]) -> str:
    """The host's relations as JSON from the core's custom variables, "" if none.

    >>> core_relations({"CMK_RELATIONS": "[1]"}), core_relations({"RELATIONS": "[2]"})
    ('[1]', '[2]')
    """
    return next((custom_variables[k] for k in CORE_RELATIONS if custom_variables.get(k)), "")


def relation_outcome(
    claim: Claim, row: dict[str, Any] | None, *, in_conflict: bool, failed: set[str]
) -> tuple[str, str]:
    """(action, note) of one declared relation, from its scan row and the run's failures."""
    outcome = (row or {}).get("outcome", "")
    refusal = (
        "a relation of this pair claims the other direction - the discovery stores neither"
        if in_conflict
        else "not proposed - a host that already existed was skipped "
        "(on_conflict: overwrite writes its labels)"
        if row is None
        else f"{outcome}: {row.get('detail') or 'Checkmk will not store it'}"
        if outcome in ("stored_otherwise", "not_writable")
        else ""
    )
    if claim.expect == "refused":
        return (
            ("refused", refusal)
            if refusal
            else ("failed", "a refusal was expected, but Checkmk would store it")
        )
    return (
        ("kept", "already related")
        if outcome == "already_linked"
        else ("failed", refusal)
        if refusal
        else ("failed", f"unexpected scan outcome '{outcome}' - nothing was stored")
        if outcome != "link"
        else ("failed", "the discovery run could not store it")
        if claim.key in failed
        else ("created", "")
    )


def _relation_held(held: dict[str, list[dict[str, Any]]], claim: Claim) -> bool:
    """Both halves in the core: the board's parent entry and the OS host's child entry."""

    def has(host: str, direction: str, other: str) -> bool:
        return any(
            entry.get("kind") == "management"
            and entry.get("direction") == direction
            and entry.get("host") == other
            for entry in held.get(host, [])
        )

    return has(claim.board, "parent", claim.os) and has(claim.os, "child", claim.board)


def _link_relations(site_name: str, hosts: list[Host]) -> None:
    """Check the relations of one site's hosts and put the discovery's labels on them."""
    names = {host.name for host in hosts if not host.shadow and not host.nodes}
    if missing := sorted(
        f"'{host.name}' -> '{rel.host}'"
        for host in hosts
        for rel in host.relations
        if rel.host not in names
    ):
        raise PlaybookError(
            f"site '{site_name}': relations name hosts that are no plain hosts of this site "
            f"(the discovery only pairs hosts it writes): {', '.join(missing)}"
        )
    labels = relation_labels(relation_rounds(relation_claims(hosts)))
    for host in hosts:
        if host.name in labels:
            own = _as_dict(host.attributes.get("labels"), f"host '{host.name}' labels")
            host.attributes["labels"] = {**own, **labels[host.name]}


def _check_cluster(name: str, raw: dict[str, Any], nodes: list[str]) -> None:
    if not nodes:
        raise PlaybookError(f"host '{name}': 'nodes' must list at least one host")
    if name in nodes:
        raise PlaybookError(f"host '{name}': a cluster cannot be its own node")
    if set(raw) & {
        "services",
        "agent_dump",
        "snmp_walk",
        "transport",
        "register_agent",
        "relations",
    } or raw.get("shadow"):
        raise PlaybookError(
            f"host '{name}': a cluster has no data of its own - its services come "
            f"from its nodes (see the 'clustered_services' ruleset); only "
            f"'attributes' and 'folder' go with 'nodes'"
        )


def _check_shadow(name: str, raw: dict[str, Any], services: list[Service]) -> None:
    # a shadow object is a remote site's mirror image: it has no check of its own
    if (
        raw.get("agent_dump")
        or raw.get("snmp_walk")
        or raw.get("register_agent")
        or raw.get("transport")
        or raw.get("relations")
    ):
        raise PlaybookError(
            f"host '{name}': a shadow host has no agent, no walk, no transport, no relations - only "
            f"'services' with fixed states"
        )
    for svc in services:
        if svc.flap or svc.passive or svc.cached:
            raise PlaybookError(
                f"host '{name}' service '{svc.name}': a shadow service is neither "
                f"flapping, passive nor cached - its state is pushed as declared"
            )


def _check_custom_check(name: str, raw: dict[str, Any], services: list[Service]) -> None:
    if raw.get("agent_dump") or raw.get("snmp_walk"):
        raise PlaybookError(
            f"host '{name}': transport 'custom_check' produces its own services "
            f"and cannot be combined with 'agent_dump' or 'snmp_walk'"
        )
    for svc in services:
        if svc.state == "P":
            raise PlaybookError(
                f"host '{name}' service '{svc.name}': state 'P' derives the state "
                f"from perfdata levels, which only local checks can do - use "
                f"transport 'inline' or 'dump'"
            )
        if svc.cached:
            raise PlaybookError(
                f"host '{name}' service '{svc.name}': a custom check has no agent "
                f"data to cache - use transport 'inline' or 'dump'"
            )


def _host_attributes(
    name: str, raw: dict[str, Any], ctx: EvalContext, transport: str
) -> dict[str, Any]:
    attributes = dict(
        _container(
            raw.get("attributes"),
            f"host '{name}' attributes",
            "mapping",
            f"hosts/{name}/attributes",
            ctx,
        )
    )
    attributes.setdefault("ipaddress", "127.0.0.1")
    if raw.get("snmp_walk"):
        attributes.setdefault("tag_agent", "no-agent")
        attributes.setdefault("tag_snmp_ds", "snmp-v2")
    elif transport == "custom_check":
        # custom checks are active checks run by the core; the host needs no
        # agent at all and its state comes from PING
        attributes.setdefault("tag_agent", "no-agent")
    else:
        # datasource_programs is only consulted for TCP/agent hosts - a host left
        # on 'no-agent' silently never runs the faked program.
        # packages/cmk-check-engine/cmk/checkengine/source_builder.py:196-213
        attributes.setdefault("tag_agent", "cmk-agent")
    return attributes


def _hosts_raw(site_name: str, site_raw: dict[str, Any], preset: str) -> object:
    """A site without 'hosts' gets the one cmk-dev-site adds: itself, on 127.0.0.1.

    With remotes, one such host per remote as well - on the central, assigned
    to the remote through the `site` attribute; replication carries it over.
    A vanilla site gets none.
    """
    if "hosts" in site_raw or preset == "vanilla":
        return site_raw.get("hosts")
    hosts: dict[str, Any] = {
        site_name: {"attributes": {"ipaddress": "127.0.0.1"}, "register_agent": True}
    }
    for remote in site_raw.get("remotes") or []:
        if isinstance(remote, str):
            hosts[remote] = {
                "attributes": {"ipaddress": "127.0.0.1", "site": remote},
                "register_agent": True,
            }
    return hosts


def _readable(path: Path, what: str) -> None:
    """Refuse a path we cannot read with the reason, not with a traceback.

    Anything under /omd/sites/<site>/var belongs to the site user, which is
    the first path anyone points at a crash report or a dump. Python 3.13's
    Path.exists() stopped swallowing EACCES, so without this the run dies in
    pathlib.
    """
    try:
        path.stat()
    except PermissionError as exc:
        raise PlaybookError(
            f"{what}: cannot read {path} - it belongs to the site. Copy it out first: "
            f'sudo cp -a {path} . && sudo chown -R "$USER" {path.name}'
        ) from exc
    except OSError:
        return  # missing, or broken in some other way - the caller reports that


def _resolve(value: object, base: Path, what: str, subdir: str = "") -> Path | bytes | None:
    """A path is a path; a bare name is looked up the way `use-dump` looks one up.

    A multi-line string is the content itself, `!!binary` the same as raw bytes.
    """
    if not value:
        return None
    if isinstance(value, bytes):
        return value
    raw = str(value)
    if "\n" in raw:
        return raw.encode("utf-8")
    if "/" not in raw:
        return _discover(raw, base, what, subdir)
    path = Path(raw).expanduser()  # ~ is how a dump collection is usually named
    if not path.is_absolute():
        path = local_or_fetched(base / path)
    _readable(path, what)
    if not path.is_file():
        raise PlaybookError(f"{what}: file not found: {path}")
    return path


def _discover(pattern: str, base: Path, what: str, subdir: str) -> Path:
    """`agent_dump: linux-ps` - a glob, resolved next to the playbook or in zeug_cmk.

    use-dump's default mode: the pattern names a file in the collection, not a
    path. `./name` or any other path forces the literal reading.
    """
    searched = [base]
    root = zeug_root(base)
    if root is not None and subdir:
        searched.append(root / subdir)
    matches = sorted({found for d in searched for found in d.glob(pattern) if found.is_file()})
    if len(matches) == 1:
        return matches[0]
    where = ", ".join(str(d) for d in searched)
    if matches:
        raise PlaybookError(
            f"{what}: '{pattern}' matches {len(matches)} files in {where}: "
            + ", ".join(found.name for found in matches[:5])
        )
    if root is None:
        where += f" (no zeug_cmk checkout found - set dump_root in {CONFIG_PATH})"
    raise PlaybookError(f"{what}: nothing matching '{pattern}' in {where}")


def zeug_root(start: Path) -> Path | None:
    """The zeug_cmk checkout `use-dump` reads its dumps from.

    Its own anchor first (`Path(use-dump).parent.parent`, symlink resolved),
    then the nearest sibling checkout above the playbook, then above the
    current directory - the usual layout has zeug_cmk next to the Checkmk one.
    """
    if SETTINGS.dump_root is not None:
        return SETTINGS.dump_root
    found = shutil.which("use-dump")
    if found:
        return Path(found).resolve().parent.parent
    for parent in [start, *start.parents, Path.cwd(), *Path.cwd().parents]:
        if (parent / "zeug_cmk" / "agent_output").is_dir():
            return parent / "zeug_cmk"
    return None


def example_playbooks() -> dict[str, Path]:
    """The shipped examples by name, next to this file (in a wheel and in a checkout)."""
    folder = Path(__file__).resolve().parent / "example-playbooks"
    return {found.stem: found for found in sorted(folder.glob("*.yaml"))}


RECENT_PATH: Final = (
    Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    / "cmk-up"
    / "recent.json"
)
RECENT_KEEP: Final = 10


def recent_playbooks() -> list[str]:
    """The playbooks of the last runs, newest first: files still there, URLs as given."""
    try:
        known = json.loads(RECENT_PATH.read_text())
    except OSError, ValueError:
        return []
    return [
        entry
        for entry in (known if isinstance(known, list) else [])
        if isinstance(entry, str) and (is_url(entry) or Path(entry).is_file())
    ]


def remember_playbooks(args: Sequence[str], paths: Sequence[Path]) -> None:
    """Put a run's playbooks on top of `recent_playbooks` - not stdin, not a shipped example."""
    examples = set(example_playbooks().values())
    ran = [
        arg if is_url(arg) else str(path.resolve())
        for arg, path in zip(args, paths, strict=True)
        if path != STDIN and path not in examples
    ]
    if not ran:
        return
    with suppress(OSError):
        RECENT_PATH.parent.mkdir(parents=True, exist_ok=True)
        RECENT_PATH.write_text(
            json.dumps(list(dict.fromkeys([*ran, *recent_playbooks()]))[:RECENT_KEEP], indent=1)
        )


URL_SCHEMES: Final = ("http", "https", "sftp")
REMOTE_ROOT: Final = (
    Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "cmk-up" / "remote"
).resolve()  # resolved like the paths compared against it
FETCHED: dict[str, Path] = {}  # url -> its copy, fetched once per run
FETCH_TIMEOUT: Final = 30


def is_url(text: str) -> bool:
    """A playbook argument or include that names a server, not a file.

    >>> is_url("https://host/x.yaml"), is_url("x.yaml"), is_url("/a/b.yaml")
    (True, False, False)
    >>> is_url("ftp://host/x.yaml")
    Traceback (most recent call last):
    ...
    cmk_up.cli.PlaybookError: ftp://host/x.yaml: only http, https, sftp URLs are supported
    """
    scheme, sep, _rest = text.partition("://")
    if not sep or not scheme.isalpha():
        return False
    if scheme not in URL_SCHEMES:
        raise PlaybookError(f"{text}: only {', '.join(URL_SCHEMES)} URLs are supported")
    return True


def mirror_path(url: str, root: Path | None = None) -> Path:
    """Where a remote file is kept: the URL's layout below REMOTE_ROOT, so the relative paths
    in a playbook point at their neighbours on the server.

    >>> mirror_path("sftp://me@box:2222/~/a/x.yaml", Path("/m"))
    PosixPath('/m/sftp/me@box:2222/~/a/x.yaml')
    >>> mirror_url(mirror_path("https://h/p/x.yaml?raw", Path("/m")), Path("/m"))
    'https://h/p/x.yaml'
    """
    parts = urllib.parse.urlsplit(url)
    path = urllib.parse.unquote(parts.path).lstrip("/")
    return (root or REMOTE_ROOT) / parts.scheme / parts.netloc / path


def mirror_url(path: Path, root: Path | None = None) -> str | None:
    """The URL a mirrored file came from; None for a local file.

    >>> mirror_url(Path("/m/https/h/a/../b.yaml"), Path("/m"))
    'https://h/b.yaml'
    >>> mirror_url(Path("/home/x.yaml"), Path("/m")) is None
    True
    """
    base = root or REMOTE_ROOT
    try:
        scheme, netloc, *rest = Path(os.path.normpath(path)).relative_to(base).parts
    except ValueError:
        return None
    return f"{scheme}://{netloc}/{'/'.join(rest)}"


def fetch(url: str) -> Path:
    """The local copy of `url`, downloaded once per run: http(s) by requests (~/.netrc
    credentials), sftp by OpenSSH's scp (~/.ssh/config, the agent; it may ask)."""
    parts = urllib.parse.urlsplit(url)
    url = parts._replace(path=os.path.normpath(parts.path or "/")).geturl()  # a/../b is b
    if (done := FETCHED.get(url)) is not None:
        return done
    target = mirror_path(url)
    target.parent.mkdir(parents=True, exist_ok=True)
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "sftp":
        remote = urllib.parse.unquote(parts.path)
        remote = remote.removeprefix("/~/")  # home-relative
        host = f"{parts.username}@{parts.hostname}" if parts.username else str(parts.hostname)
        port = ["-P", str(parts.port)] if parts.port else []
        done_scp = subprocess.run(
            ["scp", "-q", *port, f"{host}:{remote}", str(target)],
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        if done_scp.returncode:
            raise PlaybookError(f"cannot fetch {url}: {done_scp.stderr.strip() or 'scp failed'}")
    else:
        try:
            resp = requests.get(url, timeout=FETCH_TIMEOUT)
        except requests.RequestException as exc:
            raise PlaybookError(f"cannot fetch {url}: {exc}") from exc
        if resp.status_code != HTTPStatus.OK:
            raise PlaybookError(f"cannot fetch {url}: HTTP {resp.status_code}")
        target.write_bytes(resp.content)
    FETCHED[url] = target
    return target


def local_or_fetched(path: Path) -> Path:
    """`path` itself, or for one in the mirror (a remote playbook's neighbour) its fresh copy."""
    if path in FETCHED.values():  # maybe under a URL with a query, which the mirror drops
        return path
    url = mirror_url(path)
    return path if url is None else fetch(url)


def resolve_playbook(arg: str) -> Path:
    """`cmk-up 01-minimal` - a bare name is a shipped example, unless a file of that name exists.

    A path (a slash, or a .yaml suffix) is taken as it is, a URL is fetched (`fetch`). A
    unique prefix of an example's name is enough.
    """
    if is_url(arg):
        return fetch(arg)
    path = Path(arg)
    if "/" in arg or path.suffix in (".yaml", ".yml"):
        return path
    _readable(path, "playbook")
    if path.exists():
        return path
    examples = example_playbooks()
    if arg in examples:
        return examples[arg]
    hits = [name for name in examples if name.startswith(arg)]
    if len(hits) == 1:
        return examples[hits[0]]
    if hits:
        raise PlaybookError(f"playbook: '{arg}' matches {len(hits)} examples: {', '.join(hits)}")
    known = ", ".join(examples) or "none shipped"
    raise PlaybookError(f"playbook: no such file or example '{arg}' - the examples are {known}")


# --------------------------------------------------------------------------- snippets
#
# A container-valued playbook key may hold a Python expression instead of a
# literal. It is evaluated exactly once, at load time, at the read sites listed
# in load_playbook/_load_sites/_parse_host - never inside _as_dict, which the
# runner also calls while applying. Leaf values are never evaluated: a contact
# group alias, a rule's value_raw (already a Python expression meant for
# Checkmk) and a service summary all stay literal strings. The one exception
# is a string *item* of a host's services list, which yields one service
# mapping - e.g. FlappyService(name="unstable", interval=10).


_ALLOWED_BUILTINS: Final = {
    name: getattr(builtins, name)
    for name in (
        "abs",
        "all",
        "any",
        "bool",
        "dict",
        "divmod",
        "enumerate",
        "filter",
        "float",
        "format",
        "int",
        "isinstance",
        "len",
        "list",
        "map",
        "max",
        "min",
        "range",
        "repr",
        "reversed",
        "round",
        "sorted",
        "str",
        "sum",
        "tuple",
        "zip",
        "ValueError",
    )
}

# Host/alias/address generators ported from cmk_sort_hosts.py of commit
# d6e0251fbf5 (CMK-35169), reworked to take an explicit Random instance so that
# each snippet gets its own reproducible stream.


def _apply_case(rng: random.Random, text: str) -> str:
    return rng.choice((str.lower, str.upper, str.capitalize, lambda s: s))(text)


def _chance(rng: random.Random, probability: float) -> bool:
    """True with the given probability - one draw, like `rng.random() < probability`."""
    return rng.random() < probability


def _number_token(rng: random.Random) -> str:
    """A number, sometimes zero-padded to a random width (e.g. '7', '07', '00007')."""
    return f"{rng.randint(0, 4096):0{rng.choice((0, 0, 0, 2, 3, 5))}d}"


def _host_name(rng: random.Random) -> str:
    """A valid ([A-Za-z0-9_.-]) but deliberately awkward-to-sort host name."""
    stems = ["host", "srv", "node", "web", "db", "cache", "app", "gw", "vm", "edge", "core", "lb"]
    tokens = [_apply_case(rng, rng.choice(stems)), _number_token(rng)]
    if _chance(rng, 0.4):
        tokens.append(rng.choice(string.ascii_letters))
    if _chance(rng, 0.35):
        tokens.reverse()
    return rng.choice(("-", "_", ".", "")).join(tokens)


def _alias(rng: random.Random) -> str:
    """Aliases may contain spaces and arbitrary case - even more sorting fun."""
    stems = ["Prod", "prod", "DEV", "Staging", "qa", "Backup", "primary", "Replica", "EU", "us"]
    body = rng.choice(("", " ", "-", "_")).join(
        (_apply_case(rng, rng.choice(stems)), _number_token(rng))
    )
    suffix = rng.choice(("", f" ({_apply_case(rng, rng.choice(stems))})", f" v{rng.randint(1, 9)}"))
    return f"{body}{suffix}".strip()


def _ipv4(rng: random.Random) -> str:
    """An IPv4 address biased towards sorting-relevant edge cases."""
    # addresses to sort, not to bind to
    specials = ("0.0.0.0", "255.255.255.255", "127.0.0.1", "169.254.0.1", "224.0.0.1")
    if _chance(rng, 0.25):
        return rng.choice(specials)
    # octets on the single/double/triple digit boundaries are where lexical and
    # numeric ordering disagree ("9" < "10" numerically, "10" < "9" lexically)
    boundary = (0, 1, 8, 9, 10, 11, 99, 100, 101, 127, 128, 192, 254, 255)

    def octet() -> str:
        return str(rng.choice(boundary) if _chance(rng, 0.6) else rng.randint(0, 255))

    return ".".join(octet() for _ in range(4))


def _ipv6(rng: random.Random) -> str:
    """An IPv6 address exercising the trickier textual representations.

    Unlike the original, no interface scope ids ("fe80::1%eth0"): Checkmk
    rejects them as a host address.
    """
    if _chance(rng, 0.2):
        return rng.choice(("::", "::1", "fe80::1", "2001:db8::", "ff02::1"))

    def hextet() -> str:
        value = f"{rng.randint(0, 0xFFFF):x}"
        return _apply_case(rng, value.zfill(4) if _chance(rng, 0.15) else value)

    mapped, compressed = 0.25, 0.75  # one draw decides: 25 % mapped, 50 % compressed, 25 % full
    kind = rng.random()
    if kind < mapped:
        return f"::ffff:{_ipv4(rng)}"
    if kind < compressed:
        head = ":".join(hextet() for _ in range(rng.randint(1, 3)))
        return f"{head}::{':'.join(hextet() for _ in range(rng.randint(1, 2)))}"
    return ":".join(hextet() for _ in range(8))


@dataclass
class EvalContext:
    """Everything a snippet needs to be reproducible, plus the counts it produced."""

    seed: Any = 0
    site: str = "-"
    counts: dict[str, int] = field(default_factory=dict)
    # the playbook's `imports:` aliases and its `script:`'s names
    imports: dict[str, Any] = field(default_factory=dict)


def _unique_host_names(seed: object, count: int) -> list[str]:
    if count < 0:
        raise ValueError("random_host_names: count must not be negative")
    names_rng = random.Random(f"{seed}/host_names")
    names: list[str] = []
    seen: set[str] = set()
    # capped, or an impossible count would spin for hours instead of
    # saying that the name space is exhausted
    budget = min(max(1000, count * 100), 2_000_000)
    for _ in range(budget):
        if len(names) == count:
            return names
        if (name := _host_name(names_rng)) not in seen:
            seen.add(name)
            names.append(name)
    raise ValueError(
        f"random_host_names: only found {len(names)} unique names for count={count} "
        f"within {budget} attempts"
    )


def _random_address(rng: random.Random) -> dict[str, str]:
    while True:
        candidate = _ipv6(rng) if _chance(rng, 0.3) else _ipv4(rng)
        try:
            parsed = ipaddress.ip_address(candidate)
        except ValueError:
            continue
        if isinstance(parsed, ipaddress.IPv6Address):
            return {"ipv6address": candidate, "tag_address_family": "ip-v6-only"}
        return {"ipaddress": candidate}


def _random_state(rng: random.Random, weights: Mapping[str, Any] | None) -> str:
    table = dict(weights or {"OK": 7, "WARN": 2, "CRIT": 1})
    if sum(table.values()) <= 0:
        raise ValueError("random_state: weights must add up to more than zero")
    return rng.choices(list(table), weights=list(table.values()))[0]


def _namespace(ctx: EvalContext, section: str) -> dict[str, Any]:
    """A fresh globals dict per snippet.

    Seeded per section rather than globally so that adding a snippet elsewhere
    does not shift already generated names. The phase is deliberately not part
    of the seed: the same `hosts:` expression in two phases of one playbook has
    to produce the same hosts.
    """
    rng = random.Random(f"{ctx.seed}/{ctx.site}/{section}")

    def random_host_name() -> str:
        return _host_name(rng)

    def random_host_names(count: int) -> list[str]:
        """`count` unique names, a pure function of the seed and the count.

        Independent of the calling section, so the same call in `hosts:`, in a
        `rules:` snippet and in a later phase agrees, and a smaller count is a
        prefix of a larger one.
        """
        return _unique_host_names(ctx.seed, count)

    def random_alias() -> str:
        return _alias(rng)

    def random_address() -> dict[str, str]:
        """Host attributes for a random address, IPv4 or IPv6.

        Returns the attributes rather than a bare string because the address
        family decides the key. These addresses are edge cases for sorting, not
        reachable hosts - verification is opt-in (--verify), leave it off for them.
        """
        return _random_address(rng)

    def random_state(weights: Mapping[str, Any] | None = None) -> str:
        return _random_state(rng, weights)

    def FlappyService(
        name: str,
        interval: int,
        policy: str = "random",
        states: object = None,
        summary: str = "",
        perfdata: str = "-",
        details: str = "",
    ) -> dict[str, Any]:
        """A service whose state moves at runtime; validated like any service mapping."""
        # states passed through untouched, so a set still meets _normalise's refusal
        return {
            "name": name,
            "summary": summary,
            "perfdata": perfdata,
            "details": details,
            "flap": {
                "interval": interval,
                "policy": policy,
                "states": FLAP_DEFAULT_STATES if states is None else states,
            },
        }

    return {
        "__builtins__": dict(_ALLOWED_BUILTINS),
        "random": rng,
        "math": math,
        "itertools": itertools,
        "string": string,
        "random_host_name": random_host_name,
        "random_host_names": random_host_names,
        "random_alias": random_alias,
        "random_address": random_address,
        "random_state": random_state,
        "FlappyService": FlappyService,
        **ctx.imports,
    }


def _snippet_error(what: str, exc: BaseException, source: str, filename: str) -> str:
    lineno = exc.lineno if isinstance(exc, SyntaxError) else None
    frames = traceback.extract_tb(exc.__traceback__)
    if lineno is None:
        for frame in frames:
            if frame.filename == filename:
                lineno = frame.lineno
    imported = next(
        (
            f" (in {frame.filename}:{frame.lineno})"
            for frame in reversed(frames)
            if frame.filename in IMPORTED_FILES
        ),
        "",
    )
    lines = source.splitlines()
    offending = f"\n    {lines[lineno - 1].strip()}" if lineno and 0 < lineno <= len(lines) else ""
    # format_exception_only carries 3.12's "Did you mean: ..." hints, but for a
    # SyntaxError it also repeats the source line and a caret
    detail = (
        f"{type(exc).__name__}: {exc.msg}"
        if isinstance(exc, SyntaxError)
        else "".join(traceback.format_exception_only(type(exc), exc)).strip()
    )
    return (
        f"{what}{f', line {lineno}' if lineno else ''}{imported}: {detail}{offending}\n"
        f"    (a string in this position is evaluated as a Python expression)"
    )


IMPORTED_FILES: set[str] = set()  # every file an `imports:` loaded, for _snippet_error


def load_imports(raw: object, base: Path) -> dict[str, ModuleType]:
    """`imports: {alias: path}` - plain Python files the playbook's snippets may call.

    A relative path starts at the playbook's directory. The module is the
    user's own code with full builtins; it gets the playbook's seed only
    through the `random` a snippet passes in.
    """
    reserved = set(_namespace(EvalContext(), "-")) | set(_ALLOWED_BUILTINS)
    return {
        str(alias): _import_file(str(alias), str(path), base, reserved)
        for alias, path in _as_dict(raw, "imports").items()
    }


SCRIPT_FILE: Final = "<script>"  # the filename `script:` is compiled with


def load_script(raw: object, aliases: set[str]) -> dict[str, Any]:
    """`script:` - Python source in the playbook; its public names join every snippet.

    What `imports:` does for a file, without the file and without an alias: run once per
    load with full builtins. Modules it imports stay its own; a name that would hide a
    snippet name, a builtin or an import alias is refused.
    """
    if raw is None:
        return {}
    if not isinstance(raw, str):
        raise PlaybookError(f"script must be Python source (a string), got {type(raw).__name__}")
    module = ModuleType("cmk_up_imports.__script__")
    sys.modules[module.__name__] = module  # dataclasses in it look themselves up here
    IMPORTED_FILES.add(SCRIPT_FILE)
    try:
        exec(compile(raw, SCRIPT_FILE, "exec"), module.__dict__)  # noqa: S102 - the user's code
    except Exception as exc:
        lineno = next(
            (
                f.lineno
                for f in reversed(traceback.extract_tb(exc.__traceback__))
                if f.filename == SCRIPT_FILE
            ),
            exc.lineno if isinstance(exc, SyntaxError) else None,
        )
        lines = raw.splitlines()
        offending = f"\n    {lines[lineno - 1].strip()}" if lineno and lineno <= len(lines) else ""
        detail = "".join(traceback.format_exception_only(type(exc), exc)).strip().splitlines()[-1]
        where = f", line {lineno}" if lineno else ""
        raise PlaybookError(f"script{where}: {detail}{offending}") from exc
    names = {
        name: value
        for name, value in vars(module).items()
        if not name.startswith("_") and not isinstance(value, ModuleType)
    }
    reserved = set(_namespace(EvalContext(), "-")) | set(_ALLOWED_BUILTINS) | aliases
    if hidden := sorted(set(names) & reserved):
        raise PlaybookError(f"script: {', '.join(hidden)} would hide a snippet name or alias")
    return names


def _import_file(alias: str, given: str, base: Path, reserved: set[str]) -> ModuleType:
    what = f"imports: '{alias}' ({given})"
    if problem := (
        "is not a Python identifier"
        if not alias.isidentifier()
        else "would hide the snippet name of the same name"
        if alias in reserved
        else ""
    ):
        raise PlaybookError(f"{what}: the alias {problem}")
    path = local_or_fetched((base / Path(given).expanduser()).resolve())  # absolute: base goes
    _readable(path, what)
    if not path.is_file() or path.suffix != ".py":
        raise PlaybookError(f"{what}: no such Python file: {path}")
    name = f"cmk_up_imports.{alias}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise PlaybookError(f"{what}: cannot be imported")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses in the file look themselves up here
    IMPORTED_FILES.add(str(path))
    if mirror_url(path) is None:
        PLAYBOOK_FILES.add(path)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        where = next(
            (
                f", line {f.lineno}"
                for f in reversed(traceback.extract_tb(exc.__traceback__))
                if f.filename == str(path)
            ),
            f", line {exc.lineno}" if isinstance(exc, SyntaxError) and exc.lineno else "",
        )
        detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        raise PlaybookError(f"{what}{where}: {detail.splitlines()[-1]}") from exc
    return module


def _eval_snippet(source: str, what: str, section: str, ctx: EvalContext) -> object:
    code_text = textwrap.dedent(source).strip()
    if not code_text:
        raise PlaybookError(
            f"{what}: empty snippet - a string in this position is evaluated as a Python expression"
        )
    filename = f"<playbook:{section}>"
    try:
        code = compile(code_text, filename, "eval")
    except SyntaxError as exc:
        raise PlaybookError(_snippet_error(what, exc, code_text, filename)) from exc
    try:
        return eval(code, _namespace(ctx, section))  # noqa: S307 - the feature
    except Exception as exc:
        raise PlaybookError(_snippet_error(what, exc, code_text, filename)) from exc


type Data = str | int | float | bool | list[Data] | dict[str, Data] | None
"""What a playbook value can be once a snippet's result has been made plain."""


def _normalise(value: object, what: str) -> Data:
    """Turn a snippet result into plain data a REST body can carry.

    Without this a Path or an Ellipsis would only blow up much later, as a bare
    TypeError inside json.dumps in the middle of a run.
    """
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, dict):
        result: dict[str, Data] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise PlaybookError(
                    f"{what}: keys must be strings, got {type(key).__name__} ({key!r})"
                )
            result[key] = _normalise(item, f"{what}[{key!r}]")
        return result
    if isinstance(value, set | frozenset):
        raise PlaybookError(
            f"{what}: a set is not accepted - its order depends on PYTHONHASHSEED, so "
            f"the result would not be reproducible; use a list"
        )
    if isinstance(value, list | tuple | range | Iterator):
        return [_normalise(item, f"{what}[{idx}]") for idx, item in enumerate(value)]
    raise PlaybookError(f"{what}: a playbook cannot carry a {type(value).__name__}")


def _named_mapping(value: object, what: str) -> dict[str, Any]:
    """Accept both `{name: spec}` and `[{"name": name, ...}]`."""
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        result: dict[str, Any] = {}
        seen: dict[str, int] = {}
        for idx, entry in enumerate(value):
            if not isinstance(entry, dict):
                raise PlaybookError(f"{what}[{idx}]: must be a mapping carrying 'name'")
            rest = dict(entry)
            name = rest.pop("name", None)
            if not isinstance(name, str) or not name:
                raise PlaybookError(f"{what}[{idx}]: needs a non-empty string 'name'")
            if name in seen:
                raise PlaybookError(
                    f"{what}: duplicate name '{name}' at #{seen[name] + 1} and #{idx + 1}"
                )
            seen[name] = idx
            result[name] = rest
        return result
    raise PlaybookError(f"{what} must be a mapping, or a list of mappings each carrying 'name'")


def raw_values(value: object, where: str) -> object:
    """`{value_raw: text}` as the Python literal it spells (tuples, True), at any depth.

    >>> raw_values({"a": {"value_raw": "('x', 1)"}, "b": [1]}, "here")
    {'a': ('x', 1), 'b': [1]}
    >>> raw_values({"value_raw": "f()"}, "here")
    Traceback (most recent call last):
    ...
    cmk_up.cli.PlaybookError: here: value_raw is not a Python literal: f()
    """
    match value:
        case {"value_raw": str(text), **rest} if not rest:
            try:
                return ast.literal_eval(text.strip())
            except (ValueError, SyntaxError) as exc:
                raise PlaybookError(f"{where}: value_raw is not a Python literal: {text}") from exc
        case dict():
            return {key: raw_values(item, f"{where}.{key}") for key, item in value.items()}
        case _:
            return value


@overload
def _container(
    raw: object, what: str, kind: Literal["list"], section: str, ctx: EvalContext
) -> list[Any]: ...
@overload
def _container(
    raw: object, what: str, kind: Literal["mapping", "named"], section: str, ctx: EvalContext
) -> dict[str, Any]: ...
def _container(
    raw: object,
    what: str,
    kind: Literal["list", "mapping", "named"],
    section: str,
    ctx: EvalContext,
) -> list[Any] | dict[str, Any]:
    """Read one container-valued key, evaluating it first if it is a snippet."""
    if isinstance(raw, str):
        raw = _normalise(_eval_snippet(raw, what, section, ctx), what)
        ctx.counts[section] = len(raw) if isinstance(raw, dict | list) else 1
    if kind == "named":
        return {} if raw is None else _named_mapping(raw, what)
    if kind == "list":
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise PlaybookError(f"{what} must be a list")
        return raw
    return _as_dict(raw, what)


def _bi_config(raw: object, where: str, site_name: str, ctx: EvalContext) -> dict[str, Any]:
    what = f"{where} site '{site_name}' bi_config"
    config = dict(_container(raw, what, "mapping", "bi_config", ctx))
    for section in ("packs", "rules", "aggregations"):
        if section in config:
            config[section] = _container(
                config[section], f"{what} {section}", "named", f"bi_config/{section}", ctx
            )
    return config


def _load_sites(sites_raw: object, layers: _Layers, where: str) -> list[SiteSpec]:
    defaults, overrides, base = layers.defaults, layers.overrides, layers.base
    sites = _enabled(
        _container(
            sites_raw,
            where,
            "mapping",
            "sites",
            EvalContext(seed={**defaults, **overrides}.get("seed", 0), imports=layers.imports),
        ),
        f"{where}: site",
    )
    if not sites:
        raise PlaybookError(f"{where}: no sites defined")

    specs = []
    for site_name, site_value in sites.items():
        _site_name(site_name, f"{where}: site")
        site_raw = _as_dict(site_value, f"site '{site_name}'")
        _reject_unknown(site_raw, SITE_KEYS, f"site '{site_name}'")

        merged = dict(defaults)
        merged.update({k: v for k, v in site_raw.items() if k in DEFAULTS})
        merged.update(overrides)
        came_from = layers.origin
        if "on_conflict" in site_raw and "on_conflict" not in overrides:
            came_from = f"site '{site_name}'"

        if merged["on_conflict"] not in CONFLICT_MODES:
            raise PlaybookError(
                f"site '{site_name}': on_conflict must be one of {', '.join(CONFLICT_MODES)}"
            )

        if merged["agent_discovery"] not in AGENT_DISCOVERY:
            raise PlaybookError(
                f"site '{site_name}': agent_discovery must be one of {', '.join(AGENT_DISCOVERY)}"
            )
        preset = _preset(merged["preset"], site_name)

        ctx = EvalContext(seed=merged["seed"], site=site_name, imports=layers.imports)
        hosts = [
            _parse_host(host_name, host_raw, merged, base, ctx)
            for host_name, host_raw in _enabled(
                _container(
                    _hosts_raw(site_name, site_raw, preset),
                    f"{where} site '{site_name}' hosts",
                    "named",
                    "hosts",
                    ctx,
                ),
                f"site '{site_name}': host",
            ).items()
        ]
        _link_relations(site_name, hosts)

        specs.append(
            SiteSpec(
                name=site_name,
                url=str(merged["url"]).format(site=site_name),
                user=str(merged["user"]),
                secret=str(merged["secret"]),
                on_conflict=str(merged["on_conflict"]),
                on_conflict_from=came_from,
                folder=str(merged["folder"]),
                transport=str(merged["transport"]),
                checkout=_checkout(merged["checkout"], base, site_name),
                user_profile=_user_profile(defaults, site_raw, site_name, preset),
                verify_timeout=_positive_int(
                    merged["verify_timeout"], f"site '{site_name}': verify_timeout"
                ),
                seed=merged["seed"],
                agent_discovery=str(merged["agent_discovery"]),
                preset=preset,
                version=None if site_raw.get("version") is None else str(site_raw["version"]),
                omd_config={
                    # YAML reads a bare on/off as a bool; omd wants the words back
                    str(k): "on" if v is True else "off" if v is False else str(v)
                    for k, v in _as_dict(
                        site_raw.get("omd_config"), f"site '{site_name}' omd_config"
                    ).items()
                },
                remotes=_remote_names(site_name, site_raw.get("remotes")),
                generated=ctx.counts,
                roles=_container(
                    site_raw.get("roles"),
                    f"{where} site '{site_name}' roles",
                    "named",
                    "roles",
                    ctx,
                ),
                contact_groups=_container(
                    site_raw.get("contact_groups"),
                    f"{where} site '{site_name}' contact_groups",
                    "named",
                    "contact_groups",
                    ctx,
                ),
                host_groups=_container(
                    site_raw.get("host_groups"),
                    f"{where} site '{site_name}' host_groups",
                    "named",
                    "host_groups",
                    ctx,
                ),
                host_tag_groups=_tag_groups(
                    _container(
                        site_raw.get("host_tag_groups"),
                        f"{where} site '{site_name}' host_tag_groups",
                        "named",
                        "host_tag_groups",
                        ctx,
                    )
                ),
                service_groups=_container(
                    site_raw.get("service_groups"),
                    f"{where} site '{site_name}' service_groups",
                    "named",
                    "service_groups",
                    ctx,
                ),
                time_periods=_time_periods(
                    _container(
                        site_raw.get("time_periods"),
                        f"{where} site '{site_name}' time_periods",
                        "named",
                        "time_periods",
                        ctx,
                    )
                ),
                users=_container(
                    site_raw.get("users"),
                    f"{where} site '{site_name}' users",
                    "named",
                    "users",
                    ctx,
                ),
                hosts=hosts,
                bi_config=_bi_config(site_raw.get("bi_config"), where, site_name, ctx),
                rules=_container(
                    site_raw.get("rules"),
                    f"{where} site '{site_name}' rules",
                    "list",
                    "rules",
                    ctx,
                ),
                global_settings=cast(
                    "dict[str, Any]",
                    raw_values(
                        _container(
                            site_raw.get("global_settings"),
                            f"{where} site '{site_name}' global_settings",
                            "mapping",
                            "global_settings",
                            ctx,
                        ),
                        f"{where} site '{site_name}' global_settings",
                    ),
                ),
            )
        )
        _check_users(site_name, specs[-1].users)
    names = {spec.name for spec in specs}
    owners: dict[str, str] = {}
    for spec in specs:
        for remote in spec.remotes:
            if remote in names:
                raise PlaybookError(
                    f"site '{spec.name}': remote '{remote}' is also a site of its own - a "
                    f"remote is configured through its central only"
                )
            if remote in owners:
                raise PlaybookError(
                    f"remote '{remote}' is claimed by both '{owners[remote]}' and '{spec.name}'"
                )
            owners[remote] = spec.name
    return specs


def _tag_groups(raw: dict[str, Any]) -> dict[str, Any]:
    """`host_tag_groups:`, checked: each one turns into a REST body."""
    for ident, entry in raw.items():
        _tag_group_body(str(ident), entry)
    return raw


TIME_PERIOD_KEYS: Final = frozenset({"alias", "active_time_ranges", "exceptions", "exclude"})


def _time_periods(raw: dict[str, Any]) -> dict[str, Any]:
    """`time_periods:`, checked: `name: alias` or `name: {alias, active_time_ranges, ...}`,
    the REST API's body without the name; no ranges: a period that is never active.

    >>> _time_periods({"never": "Never"})
    {'never': {'active_time_ranges': [], 'alias': 'Never'}}
    >>> _time_periods({"office": {"active_time_ranges": [{"day": "monday"}]}})["office"]
    {'active_time_ranges': [{'day': 'monday'}], 'alias': 'office'}
    """
    bodies = {
        name: {"alias": given}
        if isinstance(given, str)
        else _as_dict(given, f"time period '{name}'")
        for name, given in raw.items()
    }
    for name, body in bodies.items():
        _reject_unknown(body, set(TIME_PERIOD_KEYS), f"time period '{name}'")
    return {
        name: {"active_time_ranges": [], **body, "alias": str(body.get("alias", name))}
        for name, body in bodies.items()
    }


def _tag_group_body(ident: str, raw: object) -> dict[str, Any]:
    """A `host_tag_groups:` entry, `{title, topic, tags: {id: title}}`, as REST creates it.

    >>> _tag_group_body("env", {"title": "Environment", "tags": {"prod": "Production"}})
    {'id': 'env', 'title': 'Environment', 'topic': 'Custom', 'tags': [{'id': 'prod', 'title': 'Production'}]}
    """
    what = f"host tag group '{ident}'"
    entry = _as_dict(raw, what)
    _reject_unknown(entry, {"title", "topic", "tags"}, what)
    if not (tags := _as_dict(entry.get("tags"), f"{what} tags")):
        raise PlaybookError(f"{what}: needs tags, as {{tag_id: title}}")
    return {
        "id": ident,
        "title": str(entry.get("title", ident)),
        "topic": str(entry.get("topic", "Custom")),
        "tags": [{"id": str(tag), "title": str(title)} for tag, title in tags.items()],
    }


def _checkout(raw: object, base: Path, site_name: str) -> Path | None:
    """A site's `checkout:`, relative to the playbook; it has to be a directory."""
    if raw is None:
        return None
    path = (base / Path(str(raw)).expanduser()).resolve()
    if not path.is_dir():
        raise PlaybookError(f"site '{site_name}': checkout {path} is no directory")
    return path


def _profile(raw: dict[str, Any], what: str) -> dict[str, Any]:
    """The profile settings in `raw` (a user), checked, as the REST body takes them."""
    options = _as_dict(raw.get("interface_options"), f"{what} interface_options")
    _reject_unknown(options, set(PROFILE_OPTIONS), f"{what} interface_options")
    if bad := [k for k, v in options.items() if v not in PROFILE_OPTIONS[k]]:
        raise PlaybookError(
            f"{what} interface_options: {bad[0]} must be one of "
            f"{', '.join(PROFILE_OPTIONS[bad[0]])}, not {options[bad[0]]!r}"
        )
    if raw.get("temperature_unit", "default") not in TEMPERATURE_UNITS:
        raise PlaybookError(
            f"{what}: temperature_unit must be one of {', '.join(TEMPERATURE_UNITS)}"
        )
    return {
        **({"interface_options": options} if options else {}),
        **{k: str(raw[k]) for k in ("language", "temperature_unit", "start_url") if k in raw},
    }


def _preset(value: object, site_name: str) -> str:
    if value not in PRESETS:
        raise PlaybookError(f"site '{site_name}': preset must be one of {', '.join(PRESETS)}")
    return str(value)


def _user_profile(
    defaults: dict[str, Any], site_raw: dict[str, Any], site_name: str, preset: str
) -> dict[str, Any]:
    """The built-in `user_profile` (not for vanilla), then `defaults:`, then the site's own."""
    what = f"site '{site_name}' user_profile"
    builtin = DEFAULTS["user_profile"]
    stated = defaults.get("user_profile")  # the built-in object itself unless `defaults:` set it
    layers = [
        _as_dict(raw, what)
        for raw in (builtin, stated, site_raw.get("user_profile"))
        if preset == "development" or raw is not builtin
    ]
    for layer in layers:
        _reject_unknown(layer, set(PROFILE_KEYS), what)
    return _profile(functools.reduce(_deep_merge, layers), what)


def _check_users(site_name: str, users: dict[str, Any]) -> None:
    for username, given in users.items():
        what = f"site '{site_name}' user '{username}'"
        raw = _as_dict(given, what)
        _reject_unknown(raw, set(USER_KEYS), what)
        if "disable_login" in raw:
            _flag(raw["disable_login"], f"{what}: disable_login")
        _profile(raw, what)


def _remote_names(site_name: str, raw: object) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(r, str) and r for r in raw):
        raise PlaybookError(f"site '{site_name}': remotes must be a list of site names")
    if len(set(raw)) != len(raw):
        raise PlaybookError(f"site '{site_name}': duplicate remote names")
    return [_site_name(remote, f"site '{site_name}': remote") for remote in raw]


def _base_version(version_dir: str) -> tuple[int, ...]:
    """'2.4.0-2026.09.21.cee' -> (2, 4, 0)."""
    match = re.match(r"(\d+)\.(\d+)\.(\d+)", version_dir)
    return tuple(int(part) for part in match.groups()) if match else ()


def _edition_of(version_dir: str) -> str:
    return version_dir.rsplit(".", 1)[-1]


def _default_edition(spec: str) -> str:
    """The suffix cmk-dev-install and the OMD dir agree on: 'cee' up to 2.4, 'pro' after."""
    base = _base_version(spec) or _base_version(spec + ".0")
    return "cee" if base and base[:2] < (2, 5) else "pro"


def mock_auth_needed(mode: str, created: Iterable[str], existing: Iterable[str]) -> bool:
    """Whether the run starts cmk-dev-site's OIDC mock: `mode` is one of MOCK_AUTH_MODES,
    `created` and `existing` the editions of the sites it creates and of those already there

    >>> [mock_auth_needed(mode, ["pro"], ["cloud"]) for mode in MOCK_AUTH_MODES]
    [True, False, True, False]
    >>> [mock_auth_needed(mode, ["cse"], []) for mode in MOCK_AUTH_MODES]
    [True, True, True, False]
    """
    counted = {*created, *(existing if mode == "cloud-sites" else ())}
    return mode == "always" or (mode != "never" and bool(CLOUD_EDITIONS & counted))


def _branch_version() -> str | None:
    """major.minor of the checkout's master branch, from defines.make if we are in one."""
    here = Path(__file__).resolve().parent
    for candidate in (Path.cwd() / "defines.make", here / "defines.make"):
        if branch := _branch_version_in(candidate):
            return branch
    return None


def _branch_version_in(defines: Path) -> str | None:
    try:
        text = defines.read_text(encoding="utf-8")
    except OSError:
        return None
    if match := re.search(r"^BRANCH_VERSION\s*:=\s*(\d+)\.(\d+)", text, re.MULTILINE):
        return f"{match.group(1)}.{match.group(2)}"
    return None


def _check_bound(key: str, spec: str, local_path: object) -> None:
    """A spec with '>' must be a date bound, and a date bound needs no local deb."""
    if ">" in spec and DATE_BOUND.fullmatch(spec) is None:
        raise PlaybookError(
            f"versions '{key}': spec {spec!r} - a date bound reads <branch>>=<date> or "
            f'<branch>><date>, e.g. "3.0>=2026.09.29"'
        )
    if ">" in spec and local_path is not None:
        raise PlaybookError(f"versions '{key}': a date bound and local_path exclude each other")


def _load_versions(raw: object) -> dict[str, VersionSpec]:
    versions = _enabled(_as_dict(raw, "versions"), "versions")
    result: dict[str, VersionSpec] = {}
    aliases: dict[str, str] = {}
    for key, given in versions.items():
        if not isinstance(key, str):
            # YAML reads a bare 2.4 as a float, and 2.10 as 2.1 - refuse rather than guess
            raise PlaybookError(
                f"versions: key {key!r} is a {type(key).__name__}, not a string - quote "
                f'version keys ("2.4"); an unquoted 2.10 has already become {key!r} here'
            )
        entry = _as_dict(given, f"versions '{key}'")
        _reject_unknown(entry, VERSION_KEYS, f"versions '{key}'")
        spec = str(entry.get("spec", key))
        if key == NIGHTLY_MASTER and "spec" not in entry:
            spec = _branch_version() or ""
            if not spec:
                raise PlaybookError(
                    f"versions '{key}': without a 'spec' it is the BRANCH_VERSION of the "
                    f"Checkmk checkout cmk-up runs from, but neither {Path.cwd()} nor "
                    f"{Path(__file__).resolve().parent} has a defines.make - run from a "
                    f'checkout, or name the branch: {key}: {{spec: "3.0", ...}}'
                )
        local_path = entry.get("local_path")
        _check_bound(key, spec, local_path)
        if entry.get("edition") is not None and str(entry["edition"]) not in EDITIONS:
            raise PlaybookError(
                f"versions '{key}': edition {entry['edition']!r} is none of {', '.join(EDITIONS)}"
            )
        alias = entry.get("alias")
        if alias is not None:
            if str(alias) in result or str(alias) in aliases:
                raise PlaybookError(f"versions '{key}': alias '{alias}' is already taken")
            aliases[str(alias)] = key
        result[key] = VersionSpec(
            name=key,
            spec=spec,
            edition=None if entry.get("edition") is None else str(entry["edition"]),
            local_path=None if local_path is None else Path(str(local_path)).expanduser(),
            keep_updated=_flag(entry.get("keep_updated", False), f"versions '{key}': keep_updated"),
            alias=None if alias is None else str(alias),
            force_install=_flag(
                entry.get("force_install", False), f"versions '{key}': force_install"
            ),
        )
    for alias, key in aliases.items():
        if alias in result:
            raise PlaybookError(f"versions: '{alias}' is both an entry and an alias of '{key}'")
    return result


# top-level playbook keys that take one of a fixed set of values (the command line wins)
PLAYBOOK_CHOICES: Final = {
    "mock_auth": MOCK_AUTH_MODES,
    "demo": DEMO_CHOICES,
    "deploy": DEPLOY_CHOICES,
}


def load_playbook(path: Path, overrides: dict[str, Any], *, also: Sequence[Path] = ()) -> Playbook:
    """Read and check a playbook file; `overrides` is the command line's layer.

    `also`: more playbooks, merged into this one (`merged_playbooks`).
    """
    raw = merged_playbooks([path, *also])
    versions = _load_versions(raw.get("versions"))
    # YAML reads a bare `off`/`no` as false and `yes` as true
    chosen: dict[str, Any] = {
        key: ("yes" if value else "off") if isinstance(value := raw.get(key), bool) else value
        for key in PLAYBOOK_CHOICES
    }
    if wrong := [k for k, v in chosen.items() if v is not None and v not in PLAYBOOK_CHOICES[k]]:
        raise PlaybookError(f"{wrong[0]} must be one of {', '.join(PLAYBOOK_CHOICES[wrong[0]])}")
    complain = None if raw.get("complain") is None else _flag(raw["complain"], "complain")
    layers = _layers(raw, overrides, _playbook_base(path))
    if ("sites" in raw) == ("phases" in raw):
        raise PlaybookError(
            "playbook needs exactly one of 'sites' (a single configuration) or "
            "'phases' (an ordered list of them)"
        )
    if "sites" in raw:
        main = Phase(
            "main",
            "",
            _load_sites(raw["sites"], layers, "sites"),
            tour=parse_tour(raw.get("tour") or [], "tour"),
        )
        _check_tour(main)
        return Playbook(
            [main],
            versions,
            explicit=False,
            complain=complain,
            **chosen,
        )

    phases_raw = raw.get("phases")
    if "tour" in raw:
        raise PlaybookError("a playbook with phases takes a tour: per phase")
    if not isinstance(phases_raw, list) or not phases_raw:
        raise PlaybookError("'phases' must be a non-empty list")
    phases: list[Phase] = []
    for idx, phase_value in enumerate(phases_raw):
        phases.append(_load_phase(idx, phase_value, layers, {phase.name for phase in phases}))
    return Playbook(phases, versions, complain=complain, **chosen)


def _playbook_base(path: Path) -> Path:
    """Where relative dump and import paths start: the playbook's directory; the current
    directory for one read from stdin."""
    return Path.cwd() if path == STDIN else path.parent.resolve()


def merged_playbooks(paths: list[Path]) -> dict[str, Any]:
    """Several playbooks as one: mappings merge, a value given twice must be the same.

    `include:` files count as more playbooks, in front of the one that names them.
    Phases merge by name, in the order they first appear. Lists (services, rules,
    relations, ...) are values: two different ones are a conflict, never glued. Every
    conflict is listed, and nothing runs.
    """
    files = _with_includes(paths, (), set())
    if len(files) == 1:  # a single playbook goes to the loader as it is
        return files[0][1]
    raws = [
        (_playbook_label(path), _named_as_mappings(_own_imports(raw, path))) for path, raw in files
    ]
    # a file of only defaults/imports/versions has neither and goes with either kind
    shapes = {
        name: "phases" if "phases" in raw else "sites"
        for name, raw in raws
        if "phases" in raw or "sites" in raw
    }
    if len(set(shapes.values())) > 1:
        raise PlaybookError(
            "playbooks cannot be merged: "
            + ", ".join(f"{name} has '{shape}'" for name, shape in shapes.items())
            + " - one kind for all of them"
        )
    merged: dict[str, Any] = {}
    merge = _Merge()
    for name, raw in raws:
        merge.into(merged, _phases_by_name(raw, name), (), name)
    conflicts = merge.conflicts
    if conflicts:
        raise PlaybookError(
            f"{len(conflicts)} conflict(s) between the playbooks - nothing was run:\n  "
            + "\n  ".join(conflicts)
        )
    return {**merged, **({"phases": list(merged["phases"].values())} if "phases" in merged else {})}


def _with_includes(
    paths: Sequence[Path], chain: tuple[Path, ...], seen: set[Path]
) -> list[tuple[Path, dict[str, Any]]]:
    """The playbooks with their `include:` files in front, each file once, depth first."""
    files: list[tuple[Path, dict[str, Any]]] = []
    for path in paths:
        key = path if path == STDIN else path.resolve()
        if key in chain:
            raise PlaybookError(
                f"include cycle: {' -> '.join(_playbook_label(p) for p in (*chain, key))}"
            )
        if key in seen:
            continue
        seen.add(key)
        raw = _read_playbook(path)
        included = [
            fetch(name) if is_url(name) else _playbook_base(path) / Path(name).expanduser()
            for name in _includes(raw, path)
        ]
        try:
            nested = _with_includes(included, (*chain, key), seen)
        except PlaybookError as exc:
            raise PlaybookError(f"{_playbook_label(path)}: include: {exc}") from exc
        files += [*nested, (path, {k: v for k, v in raw.items() if k != "include"})]
    return files


def _includes(raw: dict[str, Any], path: Path) -> list[str]:
    given = raw.get("include")
    names = [given] if isinstance(given, str) else [] if given is None else given
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        raise PlaybookError(f"{_playbook_label(path)}: include must be a path or a list of paths")
    return names


NAMED_SITE_SECTIONS: Final = (
    "hosts",
    "roles",
    "contact_groups",
    "host_groups",
    "service_groups",
    "time_periods",
    "users",
)
NAMED_BI_SECTIONS: Final = ("packs", "rules", "aggregations")


def _named_as_mappings(raw: dict[str, Any]) -> dict[str, Any]:
    """`[{name: x, ...}]` sections as `{x: {...}}`, so that both forms merge key by key."""

    def mapping(value: object) -> object:
        entries = value if isinstance(value, list) else []
        names = [e.get("name") for e in entries if isinstance(e, dict)]
        keep = not entries or len(names) != len(entries) or len(set(names)) != len(names)
        return (
            value
            if keep or not all(isinstance(n, str) and n for n in names)
            else {e["name"]: {k: v for k, v in e.items() if k != "name"} for e in entries}
        )

    def site(value: object) -> object:
        if not isinstance(value, dict):
            return value
        bi = value.get("bi_config")
        return {
            **value,
            **{key: mapping(value[key]) for key in NAMED_SITE_SECTIONS if key in value},
            **(
                {"bi_config": {**bi, **{k: mapping(bi[k]) for k in NAMED_BI_SECTIONS if k in bi}}}
                if isinstance(bi, dict)
                else {}
            ),
        }

    def sites(value: object) -> object:
        return {n: site(v) for n, v in value.items()} if isinstance(value, dict) else value

    phases = raw.get("phases")
    return {
        **raw,
        **({"sites": sites(raw["sites"])} if "sites" in raw else {}),
        **(
            {
                "phases": [
                    {**ph, "sites": sites(ph.get("sites"))} if isinstance(ph, dict) else ph
                    for ph in phases
                ]
            }
            if isinstance(phases, list)
            else {}
        ),
    }


def _playbook_label(path: Path) -> str:
    return "stdin" if path == STDIN else mirror_url(path) or tilde(path)


def _own_imports(raw: dict[str, Any], path: Path) -> dict[str, Any]:
    """`imports:` with every relative path made absolute: each starts at its own playbook."""
    imports = raw.get("imports")
    if not isinstance(imports, dict):
        return raw
    base = _playbook_base(path)
    return {
        **raw,
        "imports": {
            alias: str(base / Path(str(given)).expanduser()) for alias, given in imports.items()
        },
    }


def _phases_by_name(raw: dict[str, Any], name: str) -> dict[str, Any]:
    """`phases:` as a mapping by phase name, so that phases of the same name merge."""
    phases = raw.get("phases")
    if not isinstance(phases, list):
        return raw
    keyed = {
        str(phase.get("name", idx + 1)) if isinstance(phase, dict) else str(idx + 1): phase
        for idx, phase in enumerate(phases)
    }
    if len(keyed) != len(phases):
        raise PlaybookError(f"{name}: two phases have the same name")
    return {**raw, "phases": keyed}


@dataclass
class _Merge:
    """merged_playbooks' bookkeeping: which playbook set a place first, what disagrees."""

    origins: dict[tuple[str, ...], str] = field(default_factory=dict)
    conflicts: list[str] = field(default_factory=list)

    def into(
        self, into: dict[str, Any], new: dict[str, Any], where: tuple[str, ...], name: str
    ) -> None:
        """Merge `new` (from playbook `name`) into `into`; a differing value is a conflict."""
        for key, value in new.items():
            path = (*where, str(key))
            if key not in into:
                into[key] = value
                self.origins[path] = name
            elif isinstance(into[key], dict | None) and isinstance(value, dict | None):
                # an empty `v300:` is an empty mapping to the schema, so it merges as one
                if into[key] is None:
                    into[key] = {}
                self.into(into[key], value or {}, path, name)
            elif into[key] != value:
                earlier = next(
                    self.origins[path[:n]]
                    for n in range(len(path), 0, -1)
                    if path[:n] in self.origins
                )
                self.conflicts.append(
                    f"{'.'.join(path)}: {earlier} says {_short(into[key])}, "
                    f"{name} says {_short(value)}"
                )


SHORT_VALUE: Final = 60  # characters of a value a conflict message quotes


def _short(value: object) -> str:
    text = repr(value)
    return text if len(text) <= SHORT_VALUE else text[: SHORT_VALUE - 3] + "..."


# every playbook, include and import file read so far: what the running session watches
PLAYBOOK_FILES: set[Path] = set()


def _read_playbook(path: Path) -> dict[str, Any]:
    if path != STDIN:
        path = local_or_fetched(path)
        if mirror_url(path) is None:  # a remote file is not watched
            PLAYBOOK_FILES.add(path.resolve())
    try:
        raw = yaml.safe_load(
            SETTINGS.stdin_playbook
            if path == STDIN and SETTINGS.stdin_playbook is not None
            else path.read_text(encoding="utf-8")
        )
    except OSError as exc:
        raise PlaybookError(f"cannot read playbook: {exc}") from exc
    except yaml.YAMLError as exc:
        raise PlaybookError(f"invalid YAML: {exc}") from exc
    raw = _as_dict(raw, "playbook")
    _reject_unknown(
        raw,
        {
            "defaults",
            "sites",
            "phases",
            "versions",
            "imports",
            "script",
            "include",
            "complain",
            "tour",
            *PLAYBOOK_CHOICES,
        },
        "playbook",
    )
    return raw


@dataclass(frozen=True)
class _Layers:
    """What every site of one playbook is merged from, and where on_conflict came from."""

    defaults: dict[str, Any]  # built-in, config file and the playbook's `defaults:`
    overrides: dict[str, Any]  # the command line
    base: Path  # the playbook's directory: relative dump paths start here
    origin: str  # which layer set on_conflict, for the error that names it
    imports: dict[str, Any]  # `imports:` and `script:`, loaded once per playbook


def _layers(raw: dict[str, Any], overrides: dict[str, Any], base: Path) -> _Layers:
    defaults = {**DEFAULTS, **CONFIG_DEFAULTS}
    stated = _as_dict(raw.get("defaults"), "defaults")
    defaults.update(stated)
    _reject_unknown(defaults, set(DEFAULTS), "defaults")
    if "on_conflict" in overrides:
        origin = "the command line"
    elif "on_conflict" in stated:
        origin = "the playbook"
    elif "on_conflict" in CONFIG_DEFAULTS:
        origin = str(CONFIG_PATH)
    else:
        origin = "the built-in default"
    imports = load_imports(raw.get("imports"), base)
    script = load_script(raw.get("script"), set(imports))
    return _Layers(defaults, overrides, base, origin, {**imports, **script})


def _load_phase(idx: int, value: object, layers: _Layers, taken: set[str]) -> Phase:
    where = f"phase #{idx + 1}"
    phase_raw = _as_dict(value, where)
    _reject_unknown(phase_raw, PHASE_KEYS, where)
    name = str(phase_raw.get("name", idx + 1))
    if name in taken:
        raise PlaybookError(f"{where}: duplicate phase name '{name}'")
    actions = [str(action) for action in (phase_raw.get("actions") or [])]
    for action in actions:
        if action not in ACTIONS:
            raise PlaybookError(
                f"{where}: unknown action '{action}' - known actions are {', '.join(ACTIONS)}"
            )
    phase = Phase(
        name=name,
        description=" ".join(str(phase_raw.get("description", "")).split()),
        specs=_load_sites(phase_raw.get("sites"), layers, f"{where} ('{name}')"),
        actions=actions,
        tour=parse_tour(phase_raw.get("tour") or [], f"{where} ('{name}') tour"),
    )
    _check_tour(phase)
    return phase


def tour_password(spec: SiteSpec, user: str) -> str | None:
    """The password a tour logs in with as `user`: the REST user's secret, or the one the
    playbook gives the user."""
    given = spec.users.get(user)
    return (
        spec.secret
        if user == spec.user
        else str(given["password"])
        if isinstance(given, dict) and given.get("password")
        else None
    )


def _check_tour(phase: Phase) -> None:
    """Every site a tour opens is in the phase, every user it logs in as has a password."""
    specs = {spec.name: spec for spec in phase.specs}
    site = next(iter(specs), "")
    for idx, step in enumerate(phase.tour, 1):
        what = f"phase '{phase.name}' tour step {idx}"
        site = str(step.options.get("site", site))
        if site not in specs:
            raise PlaybookError(f"{what}: no site '{site}' in the phase")
        user = step.options.get("as")
        if user is not None and tour_password(specs[site], str(user)) is None:
            raise PlaybookError(
                f"{what}: user '{user}' has no password on site '{site}' - give it one under users:"
            )


# --------------------------------------------------------------------------- agent data


def _local_tail(svc: Service) -> str:
    r"""A <<<local>>> line without its state: item, perfdata, summary\ndetails."""
    item = f'"{svc.name}"' if " " in svc.name else svc.name
    # without any text check_local yields no result: "Item not found in monitoring data"
    text = svc.summary or svc.name
    if svc.details:
        # the local check parser turns a literal backslash-n into a newline,
        # everything after the first line becomes the service details
        text = f"{text}\\n{svc.details}" if text else svc.details
    text = text.replace("\n", "\\n")
    return " ".join(x for x in (item, svc.perfdata, text) if x)


def _cache_marker(interval: int, now: int) -> str:
    """cached(<when the data was made>,<how long it is good for>).

    The timestamp is the start of the current interval, so the age sawtooths
    from 0 to the interval the way a real cache file does instead of ageing
    for ever - CMC adds the interval to the staleness window (cmc Object.cc).
    """
    return f"cached({now - now % interval},{interval})"


def _local_header(services: list[Service], now: int) -> str:
    """The section header, with the cache option the core actually reads."""
    interval = next((svc.cached for svc in services if svc.cached and not svc.cached_line), 0)
    return "<<<local:sep(0)" + (f":{_cache_marker(interval, now)}" if interval else "") + ">>>"


def local_section(services: list[Service], now: int | None = None) -> list[str]:
    """Render static services as the lines of a <<<local>>> agent section."""
    now = int(time.time()) if now is None else now
    return [
        _local_header(services, now),
        *(
            (f"{_cache_marker(svc.cached, now)} " if svc.cached_line else "")
            + f"{svc.state} {_local_tail(svc)}"
            for svc in services
        ),
    ]


# what a shadow object needs, in cmcdump's import format (helper_config.ShadowHostCfg)
_SHADOW_GENERIC: dict[str, Any] = {
    "check_command": "cmk-up-shadow",
    "check_command_expanded": "",
    "check_period": "24X7",
    "check_interval": 1.0,
    "contact_groups": [],
    "first_notification_delay": 0,
    "flap_detection_enabled": 0,
    "groups": [],
    "labels": {},
    "max_check_attempts": 1,
    "notification_interval": 0,
    "notification_period": "24X7",
    "notifications_enabled": 1,
    "process_performance_data": 0,
    "retry_interval": 1.0,
    "service_period": "24X7",
    "tags": {},
}


def _shadow_entry(host: Host) -> dict[str, Any]:
    """One shadow_hosts value: the host as a remote site would have described it."""
    address = str(host.attributes.get("ipaddress", "127.0.0.1"))
    return {
        **_SHADOW_GENERIC,
        "alias": str(host.attributes.get("alias", host.name)),
        "address": address,
        "parents": [],
        "custom_variables": {"ADDRESS_4": address, "ADDRESS_6": "", "ADDRESS_FAMILY": "4"},
        "services": [
            {**_SHADOW_GENERIC, "description": svc.name, "custom_variables": {}}
            for svc in host.services
        ],
    }


class ShadowState(NamedTuple):
    """What a shadow object is told it is: state and the texts a check would have written."""

    state: str
    output: str
    long_output: str = ""
    perf: str = ""


def _shadow_command(command: str, spec: str, result: ShadowState, now: int) -> str:
    """cmcdump's state line: the 15 fields Core::commandUpdateShadowState reads in order."""
    escape = str.maketrans({"\n": "$0A", ";": "$3B", "$": "$36"})
    fields = [
        "1",
        result.state,
        "0",
        "0",
        "0",
        str(now),
        str(now),
        "1",
        "1",
        "0",
        "0",
        "0",
        result.output.translate(escape),
        result.long_output.translate(escape),
        result.perf,
    ]
    return f"COMMAND [{now}] {command};{spec};{';'.join(fields)}"


# Flapping services are computed on the site, at fetch time, by the site's own
# python3 ($OMD_ROOT/bin is on its PATH; /bin/sh is dash, which has neither
# $RANDOM nor arrays). The program is a constant, the data travels as one JSON
# argument: static lines as strings, flapping ones as
# [interval, policy, states, key, tail]. window = now // interval; "random"
# seeds Random(key + "/" + window) - the same PRNG the load-time snippets use,
# so the pattern is a pure function of seed, name and time.
LOCAL_PROGRAM = (
    "import json,random,sys,time;t=int(time.time());"
    "h,lines=json.loads(sys.argv[1]);"
    'c=lambda i:"cached(%d,%d)"%(t-t%i,i);'
    'f=lambda i,p,s,k,tail:(random.Random(k+"/"+str(t//i)).choice(s) '
    'if p=="random" else s[t//i%len(s)])+" "+tail+" (window "+str(t//i)+")";'
    'g=lambda l:l if isinstance(l,str) else (c(l[0])+" "+l[1] if len(l)==2 else f(*l));'
    'print("<<<local:sep(0)"+(":"+c(h) if h else "")+">>>",'
    '*[g(l) for l in lines],sep="\\n")'
)
FLAP_EXIT = (
    "import json,random,sys,time;i,p,s,k,text=json.loads(sys.argv[1]);"
    'w=int(time.time())//i;print(text+" (window "+str(w)+")");'
    'sys.exit(int(random.Random(k+"/"+str(w)).choice(s) if p=="random" else s[w%len(s)]))'
)
# a flapping host's dump is an executable script, a static one plain data; one
# rule text serves both (and the agent_dump files sharing a folder rule). A
# stale `cat` rule kept by --on-conflict skip would cat the script instead.
DUMP_COMMAND = f'f="$OMD_ROOT/{DUMP_DIR}/$HOSTNAME$"; if [ -x "$f" ]; then "$f"; else cat "$f"; fi'


def _flap_args(svc: Service, seed: object) -> list[Any]:
    assert svc.flap is not None
    return [svc.flap.interval, svc.flap.policy, svc.flap.states, f"{seed}/{svc.name}"]


def local_program(services: list[Service], seed: object) -> str:
    """The datasource program: every timestamp is computed when the agent runs.

    A line is a plain string, [interval, text] for the line-form cache marker,
    or the five flapping arguments.
    """
    header = next((svc.cached for svc in services if svc.cached and not svc.cached_line), 0)
    lines: list[Any] = [
        [*_flap_args(svc, seed), _local_tail(svc)]
        if svc.flap
        else [svc.cached, f"{svc.state} {_local_tail(svc)}"]
        if svc.cached_line
        else f"{svc.state} {_local_tail(svc)}"
        for svc in services
    ]
    arg = json.dumps([header, lines])
    return f"python3 -c {shlex.quote(LOCAL_PROGRAM)} {shlex.quote(arg)}"


def needs_program(services: list[Service]) -> bool:
    """A frozen printf cannot age a cache or flap - those need a program."""
    return any(svc.flap or svc.cached for svc in services)


def agent_command(services: list[Service], seed: object) -> str:
    """Static-only hosts keep the printf, so existing playbooks produce identical rules."""
    if needs_program(services):
        return local_program(services, seed)
    return inline_command(local_section(services))


def custom_check_value(svc: Service, seed: object) -> dict[str, str]:
    """A custom_checks entry producing the declared (or computed) state and summary.

    custom_checks ("Integrate Nagios plug-ins") needs no agent, no fetcher and
    no discovery - the service exists as soon as the changes are activated.
    cmk/gui/plugins/wato/active_checks/custom_checks.py
    """
    if svc.flap:
        args = json.dumps([*_flap_args(svc, seed), svc.summary])
        command = f"python3 -c {shlex.quote(FLAP_EXIT)} {shlex.quote(args)}"
    else:
        command = f"echo {shlex.quote(svc.summary or svc.name)}; exit {svc.state}"
    value: dict[str, Any] = {"service_description": svc.name}
    if not svc.passive:
        value["command_line"] = command
    else:
        # no command line: that is what makes it passive (the CMC's custom checks,
        # cmk/base/nonfree/cmc/_services.py); the core fills in this result when
        # no update arrives
        value["freshness"] = {
            "interval": svc.freshness,
            "state": int(svc.state),
            "output": svc.summary or svc.name,
        }
    return value


def inline_command(lines: list[str]) -> str:
    r"""A shell command emitting the given agent lines.

    printf does not expand escapes in %s arguments, so a literal '\n' inside a
    service summary survives into the agent output where the local check parser
    turns it into the details section.
    """
    return "printf '%s\\n' " + " ".join(shlex.quote(line) for line in lines)


# --------------------------------------------------------------------------- REST


class RequestOptions(TypedDict, total=False):
    """What a REST call may carry besides method and path."""

    payload: object  # the JSON body
    params: Mapping[str, str]
    headers: Mapping[str, str]
    allow_redirects: bool
    read: bool  # a POST that only queries: retried like a GET


class _DryResponse(requests.Response):
    """What a write answers in a dry run: 200, an id, an empty list."""

    def __init__(self) -> None:
        """A complete Response, so callers need no dry-run branch."""
        super().__init__()
        self.status_code = HTTPStatus.OK
        self.encoding = "utf-8"
        self._content = b'{"id": "dry-run", "value": []}'


_TITLE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _body(resp: requests.Response) -> str:
    """The error worth reading. An error page is a page, not a payload. Checkmk's per-field
    messages go first: its `detail` only lists the fields, at length."""
    try:
        body = resp.json()
        if isinstance(body, dict) and "fields" in body:
            body = {"fields": body["fields"], **body}
        return json.dumps(body, indent=None)[:400]
    except ValueError:  # not JSON: requests raises a ValueError subclass
        text = str(getattr(resp, "text", ""))
        if "<html" in text[:200].lower() or "<!doctype" in text[:200].lower():
            title = _TITLE.search(text)
            return f"[{title.group(1).strip()}]" if title else "[an HTML page, not an answer]"
        return text[:400]


@dataclass(frozen=True)
class ObjectType:
    """A REST object type: what the report calls it and where its objects live."""

    kind: str
    domain: str
    collection: str = "all"

    def path(self, ident: str) -> str:
        return f"/objects/{self.domain}/{ident}"

    @property
    def create_path(self) -> str:
        return f"/domain-types/{self.domain}/collections/{self.collection}"


# the internal REST API of the relation detection; 3.0 dailies before 2026-10-02 named it
# after the "relation discovery"
RELATION_DOMAIN: Final = "host_relation_detection"
RELATION_DOMAIN_BEFORE_RENAME: Final = "host_relation_discovery"

ROLE = ObjectType("role", "user_role")
CONTACT_GROUP = ObjectType("contact group", "contact_group_config")
HOST_GROUP = ObjectType("host group", "host_group_config")
HOST_TAG_GROUP = ObjectType("host tag group", "host_tag_group")
SERVICE_GROUP = ObjectType("service group", "service_group_config")
TIME_PERIOD = ObjectType("time period", "time_period")
USER = ObjectType("user", "user_config")
HOST = ObjectType("host", "host_config")
CLUSTER = ObjectType("cluster", "host_config", "clusters")


class Api:
    def __init__(self, spec: SiteSpec, log: Log, *, dry_run: bool) -> None:
        """A REST session for the site `spec` points at; with `dry_run` writes are only shown."""
        self.spec = spec
        self.log = log
        self.dry_run = dry_run
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {spec.user} {spec.secret}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            }
        )

    def request(
        self, method: str, path: str, **options: Unpack[RequestOptions]
    ) -> requests.Response:
        """`path` below the site's REST API."""
        return self.request_url(method, self.spec.url.rstrip("/") + path, path, **options)

    def request_url(
        self, method: str, url: str, label: str = "", **options: Unpack[RequestOptions]
    ) -> requests.Response:
        """One request, retried once when a read loses its connection; writes only shown in a dry run."""
        label = label or url
        payload = options.get("payload")
        if method != "GET":
            self.log.demo(curl_line(method, url, payload, self.spec.user), "rest")
        if self.dry_run and method != "GET":
            self.log.dry(f"{method} {label} {json.dumps(payload or {})[:200]}", shown=True)
            return _DryResponse()
        kwargs: dict[str, Any] = {
            "json": payload,
            "params": options.get("params"),
            "headers": options.get("headers"),
            "allow_redirects": options.get("allow_redirects", True),
        }
        self.log.debug(f"{method} {label}")
        try:
            resp = self.session.request(method, url, timeout=120, **kwargs)
        except requests.RequestException as exc:
            # activate-changes restarts apache underneath us, so a read can lose
            # its connection through no fault of its own. Reads only: repeating a
            # POST could create the same object twice.
            if method != "GET" and not options.get("read"):
                raise SiteError(f"site '{self.spec.name}': {method} {label} failed: {exc}") from exc
            self.log.debug(f"  retrying after {exc}")
            self.log.status(f"site '{self.spec.name}': retrying {method} {label}")
            time.sleep(2)
            try:
                resp = self.session.request(method, url, timeout=120, **kwargs)
            except requests.RequestException as retry_exc:
                raise SiteError(
                    f"site '{self.spec.name}': {method} {label} failed: {retry_exc}"
                ) from retry_exc
        self.log.debug(f"  -> {resp.status_code} ({resp.elapsed.total_seconds():.2f}s)")
        return resp

    def expect(self, resp: requests.Response, what: str, *ok: int) -> requests.Response:
        if resp.status_code not in ok:
            raise CmkUpError(
                f"{what}: HTTP {resp.status_code} {_body(resp)}{choice_hint(what, resp.text)}"
            )
        return resp


def choice_hint(what: str, body: str) -> str:
    """A refused drop-down value may have to be defined in a global setting first.

    >>> choice_hint("create service_icons_and_actions rule (x)", "does not match any of the "
    ...     "available choice types")
    ' - the value may have to be defined in a global setting first: user_icons_and_actions'
    >>> choice_hint("create rule", "Bad request")
    ''
    """
    if "does not match any of the available choice" not in body:
        return ""
    setting = next((name for ruleset, name in CHOICE_SETTINGS.items() if ruleset in what), "")
    return " - the value may have to be defined in a global setting first" + (
        f": {setting}" if setting else ""
    )


# --------------------------------------------------------------------------- sudo


class SudoWriter:
    """Collects files to be written into a site and flushes them in one sudo call."""

    def __init__(self, site: str, log: Log, *, dry_run: bool) -> None:
        """Nothing queued yet; with `dry_run`, `flush` only says what it would write."""
        self.site = site
        self.log = log
        self.dry_run = dry_run
        self.files: list[tuple[str, bytes, bool]] = []

    def add(self, rel_path: str, content: bytes, *, executable: bool = False) -> None:
        self.files.append((rel_path, content, executable))

    def read(self, rel_path: str) -> str | None:
        """Read a file from inside the site; None when it does not exist."""
        if self.dry_run:
            self.log.dry(f"sudo read /omd/sites/{self.site}/{rel_path}")
            return None
        # A sentinel, not an exit code: `cat` failing and `sudo` failing are
        # indistinguishable by return code, and mistaking the latter for "file
        # does not exist" would truncate every global setting the site has.
        missing = "__cmk_up_missing__"
        quoted = shlex.quote(rel_path)
        self.log.sudo.prime(self.log)
        out = self.log.run(
            [
                *self.log.sudo.prefix(),
                "su",
                "-",
                self.site,
                "-c",
                f"if [ -f {quoted} ]; then cat {quoted}; else echo {missing}; fi",
            ],
            "sudo",
            f"reading {rel_path} from site '{self.site}'",
        )
        return None if out.strip() == missing else out

    def run(self, command: str, feed: str | None = None, what: str | None = None) -> str:
        """Run a shell command as the site user, `feed` on its stdin; returns its stdout."""
        if self.dry_run:
            self.log.dry(f"sudo su - {self.site} -c {shlex.quote(command)}")
            return ""
        self.log.sudo.prime(self.log)
        return self.log.run(
            [*self.log.sudo.prefix(), "su", "-", self.site, "-c", command],
            "sudo",
            what or f"'{command}' on site '{self.site}'",
            feed=feed,
        )

    def flush(self) -> None:
        if not self.files:
            return
        script = ["set -e"]
        for rel_path, content, executable in self.files:
            encoded = b64encode(content).decode("ascii")
            directory = str(Path(rel_path).parent)
            script.append(f"mkdir -p {shlex.quote(directory)}")
            script.append(f"echo {encoded} | base64 -d > {shlex.quote(rel_path)}")
            # always: `>` keeps the mode of a file left behind by an earlier run
            script.append(f"chmod {'+x' if executable else '-x'} {shlex.quote(rel_path)}")
        # via stdin rather than argv: a thousand base64-encoded dumps is well
        # past what is comfortable on a command line
        command = "\n".join(script)

        if self.dry_run:
            for rel_path, content, executable in self.files:
                mode = ", executable" if executable else ""
                self.log.dry(
                    f"sudo write /omd/sites/{self.site}/{rel_path} ({len(content)} bytes{mode})"
                )
            self.files.clear()
            return

        what = f"writing {len(self.files)} file(s) into site '{self.site}'"
        self.log.debug(what)
        self.run("bash -s", feed=command, what=what)
        for rel_path, _content, _executable in self.files:
            self.log.good(f"wrote {rel_path}")
        self.files.clear()


# --------------------------------------------------------------------------- omd


def _folder_path(value: str) -> str:
    """Normalise a folder to '/a/b': the site answers '~a~b', playbooks say '/a/b'."""
    return "/" + "/".join(part for part in value.replace("~", "/").split("/") if part)


def _subset_mismatch(wanted: object, got: object, path: str = "") -> str | None:
    """Describe the first place `wanted` is not contained in `got`, or None.

    A read-back is never equal to what was sent - the site fills in defaults,
    normalises folders and adds meta_data - so only the declared keys count.
    """
    match wanted:
        case dict():
            return _mapping_mismatch(wanted, got, path)
        case list():
            return _list_mismatch(wanted, got, path)
    return None if wanted == got else f"{path or 'value'}: expected {wanted!r}, got {got!r}"


def _mapping_mismatch(wanted: dict[Any, Any], got: object, path: str) -> str | None:
    if not isinstance(got, dict):
        return f"{path or 'value'}: expected a mapping, got {type(got).__name__}"
    for key, value in wanted.items():
        sub_path = f"{path}.{key}".lstrip(".")
        if key not in got:
            return f"{sub_path}: missing"
        if bad := _subset_mismatch(value, got[key], sub_path):
            return bad
    return None


def _list_mismatch(wanted: list[Any], got: object, path: str) -> str | None:
    if not isinstance(got, list) or len(wanted) != len(got):
        return f"{path or 'value'}: expected {wanted!r}, got {got!r}"
    for idx, item in enumerate(wanted):
        if bad := _subset_mismatch(item, got[idx], f"{path}[{idx}]"):
            return bad
    return None


# --------------------------------------------------------------------------- BI state


def _branch_titles(bi_config: dict[str, Any]) -> set[str]:
    """Titles of the rules configured here.

    aggregation_state keys its entries by *branch title* - the title of the
    top-level compiled rule - not by aggregation id, so the configured ids are
    useless for matching.
    """
    rules = _as_dict(bi_config.get("rules"), "bi_config rules")
    titles = set()
    for rule_id, raw in rules.items():
        properties = _as_dict(_as_dict(raw, f"bi rule '{rule_id}'").get("properties"), "properties")
        if title := properties.get("title"):
            titles.add(str(title))
    return titles


_BI_ENVELOPE = frozenset({"links", "domainType", "title", "members", "extensions", "result"})


def _bi_body(payload: dict[str, Any]) -> dict[str, Any]:
    """The PUT-able part of a BI GET response.

    Rules and aggregations answer flat, a pack as a domain object: its fields are in
    `extensions`, and its `id` beside them is refused by the PUT. `customer` comes
    back on every aggregation and only exists in the managed edition, so it is
    dropped when null.

    >>> _bi_body({"id": "p", "domainType": "bi_pack", "extensions": {"title": "P"}})
    {'title': 'P'}
    >>> _bi_body({"id": "r", "pack_id": "p", "links": [], "customer": None})
    {'id': 'r', 'pack_id': 'p'}
    """
    body = (
        dict(payload.get("extensions", {}))
        if payload.get("domainType") == "bi_pack"
        else {key: value for key, value in payload.items() if key not in _BI_ENVELOPE}
    )
    if body.get("customer") is None:
        body.pop("customer", None)
    return body


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Merge `patch` into `base`; dicts recurse, lists and scalars replace.

    A key can be changed but never removed - omitting one keeps whatever the
    site already has. That is what lets a playbook name only the fields the
    reproduction actually changes.
    """
    merged = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _aggr_state(entry: object) -> int | None:
    """Dig the aggregated state out of one aggregation_state entry.

    The endpoint declares `additionalProperties: {}` for this payload, so the
    shape is not pinned by the schema - be forgiving about where `state` sits.
    """
    if not isinstance(entry, dict):
        return None
    for key in ("state", "aggr_state", "effective_state"):
        value = entry.get(key)
        if isinstance(value, dict):
            value = value.get("state")
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
    return None


# --------------------------------------------------------------------------- versions & sites
#
# Everything below works without root except the two things that cannot:
# installing a version (cmk-dev-install, imported lazily) and omd create/rm.


def _omd_bare(*args: str) -> list[str]:
    try:
        # a query, not a child that could ask anything: its stderr travels
        # with the error below, and printing here would be behind the app's back
        proc = subprocess.run(["omd", *args], capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise SiteError(
            "'omd' not found - cmk-up runs on a machine with Checkmk installed"
        ) from exc
    if proc.returncode != 0:
        raise SiteError(f"'omd {' '.join(args)}' failed: {proc.stderr.strip()}")
    return proc.stdout.split()


@dataclass
class Inventory:
    """What is installed right now, read without privileges."""

    versions: list[str]
    sites: dict[str, str]  # site -> version dir name

    @classmethod
    def discover(cls) -> Inventory:
        if shutil.which("omd") is None:
            # no Checkmk at all: the first package cmk-dev-install puts on
            # the box brings omd along, so an empty inventory is the truth
            return cls(versions=[], sites={})
        versions = _omd_bare("versions", "--bare")
        sites: dict[str, str] = {}
        for site in _omd_bare("sites", "--bare"):
            # one of the few site commands that works unprivileged; the dir name
            # is the symlink's basename, which also covers cmk-dev-deploy clones
            # under /omd/dev-versions
            found = _omd_bare("version", "--bare", site)
            sites[site] = found[0] if found else ""
        return cls(versions=versions, sites=sites)

    def default_version(self) -> str:
        link = OMD_VERSIONS / "default"
        try:
            # exists() follows the link: a dangling or missing default is no default
            return link.resolve().name if link.exists() else ""
        except OSError:
            return ""


@dataclass
class SiteStep:
    spec: SiteSpec
    version: VersionSpec | None  # None: taken as it is (exists, nothing to guess)
    exists_on: str | None  # version dir the site runs on, None: has to be created
    central: str | None = None  # a remote of that site: created before it, connected after

    @property
    def name(self) -> str:
        return self.spec.name


def _check_site(spec: SiteSpec, version: VersionSpec | None, exists_on: str | None) -> None:
    """A site is never recreated, and one that is created gets the only user omd knows."""
    if version is not None and exists_on is not None and not version.matches(exists_on):
        raise SiteError(
            f"site '{spec.name}' runs {exists_on}, which is not a '{version.name}' "
            f"({version.spec}) - cmk-up never recreates a site; remove it yourself "
            f"or fix the playbook"
        )
    if exists_on is None and spec.user != "cmkadmin":
        raise PlaybookError(
            f"site '{spec.name}' would be created, so its user must be 'cmkadmin' "
            f"(the only user omd create knows), not '{spec.user}'"
        )


def _remote_steps(
    spec: SiteSpec, version: VersionSpec | None, inventory: Inventory
) -> list[SiteStep]:
    """One step per remote: the central's spec, emptied, on the central's version."""
    steps = []
    for remote in spec.remotes:
        remote_spec = replace(
            spec,
            name=remote,
            url=str(DEFAULTS["url"]).format(site=remote),
            hosts=[],
            roles={},
            contact_groups={},
            host_groups={},
            host_tag_groups={},
            users={},
            bi_config={},
            rules=[],
            global_settings={},
            omd_config={},
            remotes=[],
            generated={},
        )
        remote_on = inventory.sites.get(remote)
        if version is not None and remote_on is not None and not version.matches(remote_on):
            raise SiteError(
                f"remote '{remote}' of '{spec.name}' runs {remote_on}, not a "
                f"'{version.name}' - a remote shares its central's version"
            )
        steps.append(SiteStep(remote_spec, version, remote_on, central=spec.name))
    return steps


def _resolve_versions(
    versions: dict[str, VersionSpec], steps: list[SiteStep], inventory: Inventory
) -> dict[str, str | None]:
    """Each version's installed directory, or None where it has to be installed.

    A site already running a matching dir pins the choice; otherwise the newest
    installed match; keep_updated always installs.
    """
    resolved: dict[str, str | None] = {}
    for name, version in versions.items():
        pinned = [s.exists_on for s in steps if s.version is version and s.exists_on]
        installed = sorted(d for d in inventory.versions if version.matches(d))
        if version.keep_updated:
            resolved[name] = None
        elif pinned:
            resolved[name] = pinned[0]
        elif installed:
            resolved[name] = installed[-1]
        else:
            resolved[name] = None
    return resolved


@dataclass
class SetupPlan:
    versions: dict[str, VersionSpec]
    resolved: dict[str, str | None]  # version name -> dir to reuse, None -> install
    sites: list[SiteStep]
    unused: list[str] = field(default_factory=list)  # versions no site runs on, left out

    @classmethod
    def build(
        cls, versions: dict[str, VersionSpec], specs: list[SiteSpec], inventory: Inventory
    ) -> SetupPlan:
        """Which version each site runs on, what exists already, and what must be installed."""
        versions = dict(versions)
        by_alias = {v.alias: v for v in versions.values() if v.alias}
        steps: list[SiteStep] = []
        for spec in specs:
            exists_on = inventory.sites.get(spec.name)
            version = cls._site_version(spec, versions, by_alias, exists_on)
            _check_site(spec, version, exists_on)
            # remotes first: the central's tracing config reaches into them
            steps.extend(_remote_steps(spec, version, inventory))
            steps.append(SiteStep(spec, version, exists_on))
        used = {step.version.name for step in steps if step.version is not None}
        unused = [n for n, v in versions.items() if n not in used and not v.force_install]
        versions = {n: v for n, v in versions.items() if n not in unused}
        return cls(
            versions=versions,
            resolved=_resolve_versions(versions, steps, inventory),
            sites=steps,
            unused=unused,
        )

    @classmethod
    def _site_version(
        cls,
        spec: SiteSpec,
        versions: dict[str, VersionSpec],
        by_alias: dict[str, VersionSpec],
        exists_on: str | None,
    ) -> VersionSpec | None:
        """The declared version, else the one the name implies (added to `versions`)."""
        if spec.version is not None:
            version = versions.get(spec.version) or by_alias.get(spec.version)
            if version is None:
                raise PlaybookError(
                    f"site '{spec.name}': version '{spec.version}' is neither a "
                    f"versions entry nor an alias"
                )
            return version
        if (version := cls._guess(spec.name, versions)) is not None:
            versions.setdefault(version.name, version)
            return version
        if exists_on is None:
            raise PlaybookError(
                f"site '{spec.name}' does not exist and its name does not tell the "
                f"version (like 'v240' would) - add 'version:'"
            )
        return None

    @staticmethod
    def _guess(site_name: str, versions: dict[str, VersionSpec]) -> VersionSpec | None:
        """'v240' -> 2.4: the versions entry for that line, else a synthesised one."""
        match = re.match(r"v(\d)(\d)\d", site_name)
        if not match:
            return None
        line = f"{match.group(1)}.{match.group(2)}"
        for version in versions.values():
            if version.prefix().startswith(line + "."):
                return version
        return VersionSpec(name=line, spec=line)

    def edition(self, step: SiteStep) -> str:
        """The edition `step` runs on, before anything got installed."""
        version = step.version
        where = step.exists_on or (self.resolved.get(version.name) if version else None)
        return (
            _edition_of(where)
            if where
            else (version.edition or _default_edition(version.install_spec()))
            if version
            else "?"
        )

    def needs_mock_auth(self, mode: str) -> bool:
        return mock_auth_needed(
            mode,
            [self.edition(step) for step in self.to_create()],
            [self.edition(step) for step in self.sites if step.exists_on is not None],
        )

    def to_install(self) -> list[VersionSpec]:
        return [self.versions[n] for n, d in self.resolved.items() if d is None]

    def to_create(self) -> list[SiteStep]:
        return [s for s in self.sites if s.exists_on is None]

    def to_update(self) -> list[SiteStep]:
        """Existing sites on a keep_updated version: they follow its newest build."""
        return [
            s
            for s in self.sites
            if s.exists_on is not None
            and s.version is not None
            and s.version.keep_updated
            and s.version.name in self.versions
        ]


LIFECYCLE_VERBS = frozenset({"stop", "umount", "rm", "mv", "cp", "update", "setversion", "config"})


def _refuse_protected(cmd: tuple[str, ...]) -> None:
    """--protect: no omd verb that could stop, remove or re-version a protected site."""
    if not cmd or Path(cmd[0]).name != "omd" or not SETTINGS.protected:
        return
    verbs = LIFECYCLE_VERBS & set(cmd)
    if verbs and (hit := SETTINGS.protected & set(cmd)):
        raise CmkUpError(
            f"refusing 'omd {' '.join(sorted(verbs))}' on {', '.join(sorted(hit))} - protected "
            "(--protect)"
        )


class Setup:
    """Installs versions and creates sites, and undoes on exit what this run created.

    Objects created on sites that existed before are journaled as well (the
    runner reports them); objects that were merely changed are not restored.
    """

    def __init__(
        self,
        plan: SetupPlan,
        inventory: Inventory,
        log: Log,
        opts: argparse.Namespace,
        rows: list[Row],
    ) -> None:
        """What `plan` needs on the machine `inventory` describes; `rows` collects the report."""
        self.plan = plan
        self.inventory = inventory
        self.log = log
        self.opts = opts
        self.rows = rows
        self.runners: dict[str, SiteRunner] = {}
        self.deployed: set[str] = set()  # --deploy: sites cmk-dev-deploy ran for
        self.installed_versions: list[str] = []
        # the deb's postinst makes every fresh install the default; put it back on undo
        self.default_before = inventory.default_version()
        self.created_sites: list[str] = []
        self.created_objects: list[tuple[str, str, str]] = []  # site, kind, ident
        self.rule_ids: list[tuple[str, str]] = []
        self.installed_agent = False  # check-mk-agent put on the box by this run
        self.created_files: list[tuple[str, str]] = []  # (site, path) on pre-existing sites
        # (site, file, variable) -> the value before cmk-up's first change, or MISSING
        self.settings: dict[tuple[str, str, str], object] = {}
        self.created_connections: list[tuple[SiteSpec, str]] = []  # (central, remote)
        self.started_sites: list[str] = []  # existed, but stopped until this run
        self.moved_hosts: list[tuple[SiteSpec, str, str]] = []  # site, host, folder before
        self.outcome_shown = False  # the box went up while the sites were still there
        self.mock_auth: MockAuth | None = None  # started by this run
        self.unpurged: dict[str, set[str]] = {}  # --purge: site -> folders, see purge_folders
        self.marks: list[tuple[str, str, dict[str, Any]]] = []  # site, kind, the REST body
        self._sudo_primed = False

    def __enter__(self) -> Setup:
        """The setup itself; leaving the block runs the undo."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Undo what this run created, unless --keep; never swallows the exception."""
        if self.opts.keep:
            if self._journaled():
                self.log.info("--keep: leaving everything in place")
            if self.mock_auth is not None:
                self.log.info(
                    f"--keep: cmk-dev-site-mock-auth keeps running (pid {self.mock_auth.proc.pid}, "
                    f"port {OIDC_PORT}, log {MOCK_AUTH_LOG})"
                )
            return
        if exc_type is KeyboardInterrupt:
            self.log.warning("interrupted - reverting")
        try:
            self.undo()
        except CmkUpError as undo_exc:
            self.log.error(f"revert failed: {undo_exc}")

    # -- bookkeeping --------------------------------------------------------

    def record(self, site: str, kind: str, ident: str, action: str, note: str = "") -> None:
        row = Row("setup", site, kind, ident, action, note)
        self.rows.append(row)
        self.log.row(row)
        text = f"{kind} '{ident}': {action}" + (f" ({note})" if note else "")
        (self.log.error if action == "failed" else self.log.good)(text)

    def note_created(self, site: str, kind: str, ident: str) -> None:
        if site not in self.created_sites:
            self.created_objects.append((site, kind, ident))

    def note_rule(self, site: str, rule_id: str) -> None:
        if site not in self.created_sites and rule_id:
            self.rule_ids.append((site, rule_id))

    def note_moved(self, spec: SiteSpec, host: str, folder: str) -> None:
        """A pre-existing host that overwrite moved out of `folder` - for --restore-moves."""
        if spec.name not in self.created_sites:
            self.moved_hosts.append((spec, host, folder))

    def note_setting(self, site: str, path: str, key: str, old: object) -> None:
        """A global setting's value before this run first changed it, for the revert."""
        if site not in self.created_sites:
            self.settings.setdefault((site, path, key), old)

    def note_file(self, site: str, path: str) -> None:
        if site not in self.created_sites and (site, path) not in self.created_files:
            self.created_files.append((site, path))

    def _journaled(self) -> bool:
        return bool(
            self.created_objects
            or self.rule_ids
            or self.created_sites
            or self.installed_versions
            or self.installed_agent
            or self.created_files
            or self.settings
            or self.created_connections
            or self.started_sites
            or self.mock_auth is not None
            or self.marks
            or (self.opts.restore_moves and self.moved_hosts)
        )

    # -- root commands ------------------------------------------------------

    def sudo(self, *cmd: str, what: str) -> str:
        _refuse_protected(cmd)
        if self.opts.dry_run:
            self.log.dry("sudo " + " ".join(shlex.quote(c) for c in cmd))
            return ""
        if Path(cmd[0]).name in ("apt-get", "dpkg"):
            return self.dpkg_retried(lambda: self._sudo(*cmd, what=what))
        return self._sudo(*cmd, what=what)

    def dpkg_retried(self, run: Callable[[], str]) -> str:
        """`run` (an apt-get or dpkg) once no other package manager holds the dpkg lock, and
        once more if one took it meanwhile: unattended-upgrades starts whenever it likes."""
        wait_for_dpkg(self.log)
        try:
            return run()
        except CmkUpError:
            if not wait_for_dpkg(self.log):
                raise
            self.log.info("the package manager is free again - trying once more")
            return run()

    def _sudo(self, *cmd: str, what: str) -> str:
        self.prime_sudo()
        step = " ".join(what.split()[:2])  # omd create, omd start, omd rm, ...
        if step not in DURATIONS:
            return self.log.run([*self.log.sudo.prefix(), *cmd], Path(cmd[0]).name, what)
        with self.log.timed(step, what):
            return self.log.run([*self.log.sudo.prefix(), *cmd], Path(cmd[0]).name, what)

    def prime_sudo(self) -> None:
        self.log.sudo.prime(self.log)

    # -- plan ---------------------------------------------------------------

    def describe(self) -> None:
        self.log.status("planning versions and sites")
        self.log.head("versions and sites")
        for name, version in self.plan.versions.items():
            where = self.plan.resolved[name]
            present = sorted(d for d in self.inventory.versions if version.matches(d))
            if where:
                todo = f"reuse {where}"
            elif self.opts.verify_only:
                todo = f"have {present[-1]}" if present else "not installed"
            else:
                # a date bound the installed builds of the branch do not meet: say which
                older = sorted(d for d in self.inventory.versions if d.startswith(version.prefix()))
                todo = "install via cmk-dev-install" + (
                    f" (have {present[-1]})"
                    if present
                    else f" ({older[-1]} is not {version.spec})"
                    if version.bound and older
                    else ""
                )
            self.log.info(f"version '{name}' ({version.spec}): {todo}")
        for step in self.plan.sites:
            if step.exists_on and step in self.plan.to_update():
                self.log.info(
                    f"site '{step.name}': exists on {step.exists_on}, follows "
                    f"'{step.version.name if step.version else ''}' to its newest build"
                )
            elif step.exists_on:
                self.log.info(f"site '{step.name}': exists on {step.exists_on}")
            elif step.version is not None:
                todo = "missing" if self.opts.verify_only else f"create on '{step.version.name}'"
                self.log.info(f"site '{step.name}': {todo}")

    # -- stage: versions ----------------------------------------------------

    def start_mock_auth(self) -> None:
        """cmk-dev-site's OIDC mock for the cloud sites, one for all of them (see MockAuth)."""
        mode = getattr(self.opts, "mock_auth", None) or MOCK_AUTH_DEFAULT
        if not self.plan.needs_mock_auth(mode):
            return
        ident = f"port {OIDC_PORT}"
        if not SETTINGS.privileged:
            self.record("-", "mock auth", ident, "skipped", "needs root (--no-privileged)")
        elif self.opts.dry_run:
            self.log.dry(f"cmk-dev-site-mock-auth (mock_auth: {mode})")
        elif is_port_in_use(OIDC_PORT):
            self.record("-", "mock auth", ident, "kept", "something answers there already")
        else:
            self.prime_sudo()
            self.log.status("starting cmk-dev-site-mock-auth")
            self.mock_auth = MockAuth()
            self.record("-", "mock auth", ident, "started", f"log {MOCK_AUTH_LOG}")

    def install_versions(self) -> None:
        for name, where in self.plan.resolved.items():
            if where is not None:  # its box is satisfied before we start: say so
                self.record("-", "version", name, "reused", f"{where} is installed")
        pending = self.plan.to_install()
        if not pending:
            return
        if self.opts.dry_run:
            for version in pending:
                self.log.dry(f"cmk-dev-install {' '.join(self._install_argv(version))}")
                self.installed_versions.append(f"<{version.name}>")
            return
        self.prime_sudo()
        before = set(self.inventory.versions)
        for version in pending:
            if (out := self._install(version)) is None:
                continue  # the download server is out of reach: an installed build serves
            # cmk-dev-install's contract: its last stdout line is the installed OMD version
            installed = next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip()), "")
            self.inventory.versions = _omd_bare("versions", "--bare")
            if not installed or installed not in self.inventory.versions:
                raise CmkUpError(
                    f"cmk-dev-install reported '{installed}', but omd does not list it"
                )
            self.plan.resolved[version.name] = installed
            self._check_installed(version, installed, before)
            if installed in before:
                self.record("-", "version", version.name, "reused", f"{installed} was installed")
            else:
                self.installed_versions.append(installed)
                self.record("-", "version", version.name, "installed", installed)

    def _install(self, version: VersionSpec) -> str | None:
        """cmk-dev-install's output, or None where an installed build stands in for it."""
        argv = self._install_argv(version)
        self.log.info(f"cmk-dev-install {' '.join(argv)}")
        self.log.complain("dev_install")
        what = f"installing {version.spec} ({argv[2]})"

        def install() -> str:
            with self.log.timed("installing", what):
                return self.log.run(
                    [sys.executable, "-u", "-c", _INSTALL_CHILD, *argv], "cmk-dev-install", what
                )

        try:
            return self.dpkg_retried(install)
        except CmkUpError:
            if (fallback := self._offline_fallback(version)) is None:
                raise
        self.plan.resolved[version.name] = fallback
        note = f"{fallback} is installed; {DOWNLOAD_HOST} is unreachable"
        self.record("-", "version", version.name, "reused", note)
        return None

    def _offline_fallback(self, version: VersionSpec) -> str | None:
        """After a failed install: the newest installed build that fits `version`, if the
        failure was the download server out of reach and a human agrees to use it."""
        present = sorted(d for d in self.inventory.versions if version.matches(d))
        if not present or version.local_path is not None or reachable(DOWNLOAD_HOST):
            return None
        fallback = present[-1]
        question = (
            f"cmk-dev-install cannot reach {DOWNLOAD_HOST} (no network, VPN or DNS?), so "
            f"'{version.name}' ({version.spec}) cannot be installed or updated. Use the "
            f"installed {fallback} instead?"
        )
        return fallback if self.log.ask(f"{DOWNLOAD_HOST} unreachable", question) else None

    def _check_installed(self, version: VersionSpec, installed: str, before: set[str]) -> None:
        """A date bound the newest daily does not meet: say so, and let the revert remove it."""
        if version.bound is None or version.matches(installed):
            return
        if installed not in before:
            self.installed_versions.append(installed)
        raise SiteError(
            f"version '{version.name}': cmk-dev-install brought {installed}, which is not "
            f"{version.spec} - there is no such daily build yet"
        )

    @staticmethod
    def _install_argv(version: VersionSpec) -> list[str]:
        edition = version.edition or _default_edition(version.install_spec())
        argv = [version.install_spec(), "--edition", edition]
        if version.local_path is not None:
            argv += ["--path", str(version.local_path)]
        return argv

    # -- stage: sites -------------------------------------------------------

    def _version_dir(self, step: SiteStep) -> str:
        assert step.version is not None
        version_dir = self.plan.resolved.get(step.version.name)
        if not version_dir and self.opts.dry_run:
            return f"<{step.version.name}>"
        if not version_dir:
            raise CmkUpError(f"site '{step.name}': version '{step.version.name}' is not installed")
        return version_dir

    def create_sites(self) -> None:
        # in passes: omd config (tracing across a central and its remotes) needs
        # every site of the group created and none of them started yet
        pending = self.plan.to_create()
        for step in pending:
            version_dir = self._version_dir(step)
            self.sudo(
                "omd",
                "-V",
                version_dir,
                "create",
                "--admin-password",
                step.spec.secret,
                "--apache-reload",
                "--no-autostart",
                step.name,
                what=f"omd create {step.name}",
            )
            self.configure_site(step, version_dir)
        for step in pending:
            version_dir = self._version_dir(step)
            self.sudo("omd", "start", step.name, what=f"omd start {step.name}")
            self.created_sites.append(step.name)
            self.record("-", "site", step.name, "created", version_dir)
            if not self.opts.dry_run:
                self.inventory.sites[step.name] = version_dir
                step.exists_on = version_dir
                self._wait_ready(step.spec)
        for step in pending:
            if step.spec.preset == "development":
                self.set_language(step)
        self.connect_remotes()

    def update_sites(self) -> None:
        """keep_updated on an existing site: `omd update` onto the newest build, its data kept.

        There is no way back (omd cannot downgrade), so the revert leaves it there and
        keeps the new version; the old one stays installed as it was.
        """
        for step in self.plan.to_update():
            assert step.version is not None  # to_update's promise
            old, new = step.exists_on, self.plan.resolved.get(step.version.name)
            if new is None and not self.opts.dry_run:
                continue  # not installed (--no-privileged): nothing to update to
            new = new or f"<{step.version.name}>"
            if new == old:
                self.record("-", "site update", step.name, "kept", f"already on {new}")
                continue
            if step.name in SETTINGS.protected:
                self.record("-", "site update", step.name, "skipped", f"protected, stays on {old}")
                continue
            running = self.opts.dry_run or self._answers(step.spec)
            if running:
                self.sudo("omd", "stop", step.name, what=f"omd stop {step.name}")
            try:
                self.sudo(
                    "omd",
                    "-f",
                    "-V",
                    new,
                    "update",
                    "--conflict=install",
                    step.name,
                    what=f"omd update {step.name} to {new}",
                )
            finally:
                if running:  # a failed update (a downgrade) must not leave the site down
                    self.sudo("omd", "start", step.name, what=f"omd start {step.name}")
            note = f"{old} -> {new}; the revert leaves it there"
            self.record("-", "site update", step.name, "updated", note)
            # a dry run too: the revert's version check must see the site on the new one
            self.inventory.sites[step.name] = new
            step.exists_on = new
            if running and not self.opts.dry_run:
                self._wait_ready(step.spec)

    def ensure_running(self) -> None:
        """A site that exists but is stopped is started - a 404 is not a scenario.

        `omd create` leaves a site down (--no-autostart), and so does a reboot,
        so this is the normal state of a box one comes back to.
        """
        for step in self.plan.sites:
            if step.name in self.created_sites or step.exists_on is None:
                continue
            self.log.status(f"checking whether site '{step.name}' answers")
            if self._answers(step.spec):
                continue
            self.log.info(f"site '{step.name}' exists but does not answer - starting it")
            self.started_sites.append(step.name)  # a half-started site is stopped by the revert
            try:
                self.sudo("omd", "start", step.name, what=f"omd start {step.name}")
            except CmkUpError as exc:
                if step.name in SETTINGS.protected:
                    raise
                self.start_afresh(step.name, exc)
            self.record("-", "site", step.name, "started", "was not running")
            if not self.opts.dry_run:
                self._wait_ready(step.spec)

    def start_afresh(self, site: str, exc: CmkUpError) -> None:
        """Once more on an empty tmp: `omd start` reuses a tmpfs a crash left mounted, and
        stunnel's init script removes its stale pid file but not its socket. The finding only
        once that helped: any other cause fails the second start too."""
        self.log.warning(f"site '{site}': {exc} - stopping, emptying tmp and starting again")
        for verb in ("stop", "umount", "start"):
            self.sudo("omd", verb, site, what=f"omd {verb} {site}")
        self.log.complain("stale_tmp")

    def _answers(self, spec: SiteSpec) -> bool:
        with suppress(SiteError):
            return bool(Api(spec, self.log, dry_run=False).request("GET", "/version").ok)
        return False

    def configure_site(self, step: SiteStep, version_dir: str) -> None:
        """cmk-dev-site's omd config defaults (LIVESTATUS_TCP, MCP, tracing) plus omd_config."""
        if step.spec.preset == "vanilla":
            self.configure_vanilla(step)
            return
        if not self.opts.dry_run:
            self.prime_sudo()
        configs = json.dumps(sorted(step.spec.omd_config.items()))
        explicit = ", ".join(f"{k}={v}" for k, v in sorted(step.spec.omd_config.items()))
        # a remote's tracing is configured from its central; a central covers its remotes
        remotes = json.dumps(None if step.central else step.spec.remotes)
        try:
            dev_site_child(
                "configure",
                [step.name, version_dir, configs, remotes],
                self.log,
                f"configuring site {step.name}",
                dry_run=self.opts.dry_run,
            )
        except CmkUpError as exc:  # theirs only warns as well
            self.log.warning(f"site '{step.name}': {exc}")
            self.record("-", "site config", step.name, "failed", str(exc))
            return
        note = "LIVESTATUS_TCP, MCP, tracing" + (f"; {explicit}" if explicit else "")
        self.record("-", "site config", step.name, "configured", note)

    def configure_vanilla(self, step: SiteStep) -> None:
        """Only the playbook's own omd_config pairs - and on a remote LIVESTATUS_TCP, which
        its central's connection needs. A failure is a warning, as on the development
        path."""
        pairs = {**({"LIVESTATUS_TCP": "on"} if step.central else {}), **step.spec.omd_config}
        try:
            for key, value in sorted(pairs.items()):
                self.sudo(
                    "omd", "config", step.name, "set", key, value, what=f"omd config {step.name}"
                )
        except CmkUpError as exc:
            self.log.warning(f"site '{step.name}': {exc}")
            self.record("-", "site config", step.name, "failed", str(exc))
            return
        explicit = ", ".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        self.record("-", "site config", step.name, "configured", explicit or "vanilla")

    def set_language(self, step: SiteStep) -> None:
        try:
            dev_site_child(
                "language",
                [step.name, step.spec.user, step.spec.secret],
                self.log,
                f"setting {step.spec.user}'s language on {step.name}",
                dry_run=self.opts.dry_run,
            )
        except CmkUpError as exc:
            self.log.warning(f"site '{step.name}': {exc}")
            self.record("-", "site config", f"{step.name} language", "failed", str(exc))
            return
        self.record("-", "site config", f"{step.name} language", "configured", "en")

    def connect_remotes(self) -> None:
        """Connect every remote to its central with cmk-dev-site's code; idempotent over there."""
        centrals = {step.name: step for step in self.plan.sites if step.central is None}
        for step in self.plan.sites:
            if step.central is None:
                continue
            central = centrals[step.central]
            version_dir = self._version_dir(step)
            if not self.opts.dry_run:
                self.prime_sudo()  # the child reads the remote's ports with sudo
            existed = False
            if not self.opts.dry_run:
                probe = Api(central.spec, self.log, dry_run=False).request(
                    "GET", f"/objects/site_connection/{step.name}"
                )
                existed = probe.status_code == HTTPStatus.OK
            if existed:
                self.log.complain("site_login")
                # the REST login keeps a secret it already has (site_management.py: "when
                # login is not already done"), and a remote created since has a new one
                Api(central.spec, self.log, dry_run=False).request(
                    "POST",
                    f"/objects/site_connection/{step.name}/actions/logout/invoke",
                    headers={"If-Match": "*"},
                )
            self.log.status(f"connecting {step.name} to {central.name}")
            dev_site_child(
                "connect",
                [central.name, step.name, version_dir, central.spec.user, central.spec.secret],
                self.log,
                f"connecting {step.name} to {central.name}",
                dry_run=self.opts.dry_run,
            )
            if not existed and central.name not in self.created_sites:
                self.created_connections.append((central.spec, step.name))
            self.record("-", "connection", f"{central.name} -> {step.name}", "connected")

    def _wait_ready(self, spec: SiteSpec) -> None:
        self.log.status(f"waiting for site '{spec.name}' to answer")
        api = Api(spec, self.log, dry_run=False)
        deadline = time.time() + spec.verify_timeout
        while time.time() < deadline:
            with suppress(SiteError):
                if api.request("GET", "/version").status_code == HTTPStatus.OK:
                    self.log.good(f"site '{spec.name}' is up: {site_url(spec)}")
                    return
            left = int(deadline - time.time())
            self.log.status(f"waiting for site '{spec.name}' to answer ({left}s left)")
            time.sleep(2)
        raise SiteError(f"site '{spec.name}' did not answer within {spec.verify_timeout}s")

    # -- verification -------------------------------------------------------

    def verify(self) -> list[str]:
        self.log.status("verifying versions and sites")
        failures: list[str] = []
        inventory = Inventory.discover()
        for name, version in self.plan.versions.items():
            what = f"version {name}"
            wanted = self.plan.resolved[name]
            present = sorted(d for d in inventory.versions if version.matches(d))
            if wanted and wanted in inventory.versions:
                self.record("-", "verify", what, "ok", wanted)
            elif wanted is None and present:
                self.record("-", "verify", what, "ok", present[-1])
            else:
                failures.append(f"{what}: no installed version matches {version.spec}")
                self.record("-", "verify", what, "failed", "not installed")
        for step in self.plan.sites:
            what = f"site {step.name}"
            actual = inventory.sites.get(step.name)
            if actual is None:
                failures.append(f"{what}: does not exist")
                self.record(step.name, "verify", what, "failed", "does not exist")
            elif step.version is not None and not step.version.matches(actual):
                failures.append(f"{what}: runs {actual}, not a '{step.version.name}'")
                self.record(step.name, "verify", what, "failed", f"runs {actual}")
            else:
                self.record(step.name, "verify", what, "ok", actual)
        return failures

    # -- undo ---------------------------------------------------------------

    _UNDO_ORDER = (
        "bi_aggregation",
        "bi_rule",
        "bi_pack",
        "cluster",  # before its nodes
        "host",
        "folder",
        "user",
        "role",
        "contact group",
        "host group",
        "service group",
        "time period",  # after the rules that name it
        "host tag group",  # after the hosts that use it
    )
    _UNDO_PATHS: ClassVar[dict[str, str]] = {
        "bi_aggregation": "/objects/bi_aggregation/{}",
        "bi_rule": "/objects/bi_rule/{}",
        "bi_pack": "/objects/bi_pack/{}",
        "host": "/objects/host_config/{}",
        "cluster": "/objects/host_config/{}",
        "folder": "/objects/folder_config/~{}",
        "user": "/objects/user_config/{}",
        "role": "/objects/user_role/{}",
        "contact group": "/objects/contact_group_config/{}",
        "host group": "/objects/host_group_config/{}",
        "service group": "/objects/service_group_config/{}",
        "time period": "/objects/time_period/{}",
        "host tag group": "/objects/host_tag_group/{}?repair=true",
    }

    def undo(self) -> None:
        if not self._journaled():
            return
        self.log.status("reverting")
        self.log.head("revert" + (" (dry run)" if self.opts.dry_run else ""))
        # one failing step (an activation a broken remote refuses) must not keep the
        # later ones - connections, sites, versions - from going
        steps = [
            *([self._restore_moves] if self.opts.restore_moves else []),  # before their folders go
            *([self._undo_marks] if self.marks else []),
            self._undo_objects,
            self._undo_connections,
            *([self._undo_settings] if self.settings else []),
            self._undo_files,
            self._undo_sites,
            *([self._undo_mock_auth] if self.mock_auth is not None else []),
            *([self._undo_agent] if self.installed_agent else []),
            *([self._undo_versions] if self.installed_versions else []),
        ]
        failed = [str(exc) for exc in map(self._undo_step, steps) if exc is not None]
        if failed:
            raise CmkUpError("; ".join(failed))

    def _undo_step(self, step: Callable[[], None]) -> CmkUpError | None:
        """Run one revert step; its error is logged and handed back, the revert goes on."""
        try:
            step()
        except CmkUpError as exc:
            self.log.error(f"revert: {exc} - going on with the rest")
            return exc
        return None

    def _undo_mock_auth(self) -> None:
        assert self.mock_auth is not None
        self.mock_auth.stop()
        self.mock_auth = None
        self.record("-", "mock auth", f"port {OIDC_PORT}", "stopped")

    def _undo_agent(self) -> None:
        self.sudo("dpkg", "-P", "check-mk-agent", what="purge check-mk-agent")
        self.record("-", "agent", "check-mk-agent", "removed")

    def _undo_connections(self) -> None:
        for central, remote in reversed(self.created_connections):
            api = Api(central, self.log, dry_run=self.opts.dry_run)
            api.request(
                "POST",
                f"/objects/site_connection/{remote}/actions/logout/invoke",
                headers={"If-Match": "*"},
            )
            resp = api.request(
                "DELETE", f"/objects/site_connection/{remote}", headers={"If-Match": "*"}
            )
            # astrein: disable=http-status-literal
            action = "removed" if resp.status_code in (200, 204, 404) else "failed"
            self.record("-", "connection", f"{central.name} -> {remote}", action)

    def _undo_settings(self) -> None:
        """Every global setting cmk-up changed gets its earlier value back, or goes."""
        files = sorted({(site, path) for site, path, _key in self.settings})
        for site, path in files:
            shell = SudoWriter(site, self.log, dry_run=self.opts.dry_run)
            olds = {k: v for (s, p, k), v in self.settings.items() if (s, p) == (site, path)}
            try:
                current = parse_mk(shell.read(path) or "", path)
                restored = {
                    key: value for key, value in {**current, **olds}.items() if value is not MISSING
                }
                shell.add(path, mk_text(restored).encode("utf-8"))
                shell.flush()
                if path == GLOBAL_MK:
                    shell.run("cmk -O", what=f"reloading the core of site '{site}'")
            except (CmkUpError, ValueError) as exc:
                for key in olds:
                    self.record(site, "global setting", key, "failed", str(exc))
                continue
            for key, old in olds.items():
                note = "it was not set" if old is MISSING else "earlier value back"
                self.record(site, "global setting", key, "removed", note)

    def _undo_files(self) -> None:
        for site, path in reversed(self.created_files):
            try:
                SudoWriter(site, self.log, dry_run=self.opts.dry_run).run(
                    f"rm -f {shlex.quote(path)} && cmk -O"
                )
            except CmkUpError as exc:
                self.record(site, "file", path, "failed", str(exc))
                continue
            self.record(site, "file", path, "removed")

    def _undo_sites(self) -> None:
        for site in reversed(self.created_sites):
            self.log.site_down(site)
            self.log.complain("omd_rm")
            self.sudo("omd", "-f", "rm", "--kill", "--apache-reload", site, what=f"omd rm {site}")
            self.record("-", "site", site, "removed")
            if drop_in := self.log.sudoers_installed.pop(site, ""):  # its site is gone
                self.sudo("rm", "-f", drop_in, what=f"removing {drop_in}")
                self.record("-", "sudoers rule", drop_in, "removed")
        for site in reversed(self.started_sites):
            if site in SETTINGS.protected:
                self.record("-", "site", site, "kept", "running - protected (--protect)")
                continue
            self.log.site_down(site)
            self.sudo("omd", "stop", site, what=f"omd stop {site}")
            self.record("-", "site", site, "stopped", "as it was")

    def _restore_moves(self) -> None:
        for spec, host, folder in reversed(self.moved_hosts):
            resp = Api(spec, self.log, dry_run=self.opts.dry_run).request(
                "POST",
                f"/objects/host_config/{host}/actions/move/invoke",
                payload={"target_folder": folder},
                headers={"If-Match": "*"},
            )
            ok = resp.status_code == HTTPStatus.OK
            self.record(spec.name, "host", host, "moved back" if ok else "failed", folder)

    def _undo_versions(self) -> None:
        # being the default is no reason to keep a version: the package's prerm
        # runs update-alternatives --remove, which re-points default and
        # /usr/bin/omd to a remaining version or drops both with the last one
        self.log.status("taking inventory (omd versions, omd sites)")
        inventory = self.inventory if self.opts.dry_run else Inventory.discover()
        for version_dir in reversed(self.installed_versions):
            users = sorted(s for s, v in inventory.sites.items() if v == version_dir)
            if users:
                note = "still used by " + ", ".join(users)
                self.record("-", "version", version_dir, "kept", note)
                continue
            try:
                with self.log.timed("removing", f"removing version {version_dir}"):
                    self.remove_version(version_dir)
            except CmkUpError as exc:
                # the other versions still deserve their turn
                self.record("-", "version", version_dir, "failed", str(exc))
        if not self.default_before:
            return
        if self.opts.dry_run:
            self.log.dry(f"omd setversion {self.default_before} (if the default moved)")
            return
        # postinst's `update-alternatives --set` moved the default to the new version
        # and left the group in manual mode; setversion does the same, so nothing is
        # lost by restoring the previous choice rather than a possible auto mode
        self.log.status("taking inventory (omd versions, omd sites)")
        inventory = Inventory.discover()
        if (
            self.default_before in inventory.versions
            and inventory.default_version() != self.default_before
        ):
            self.sudo("omd", "setversion", self.default_before, what="restore default version")
            self.record("-", "version", self.default_before, "default restored")

    def _undo_marks(self) -> None:
        """Acknowledgements, downtimes and comments on hosts this run did not create (the
        others go with their host). By host and service: one set by hand there goes too."""
        created = {(site, ident) for site, kind, ident in self.created_objects if kind == "host"}
        undone = [
            (site, kind, body)
            for site, kind, body in reversed(self.marks)
            if site not in self.created_sites and (site, body["host_name"]) not in created
        ]
        for site, kind, body in undone:
            service = (
                body.get("service_description") or (body.get("service_descriptions") or [""])[0]
            )
            ident = "/".join(filter(None, (body["host_name"], service)))
            if self.opts.dry_run or (runner := self.runners.get(site)) is None:
                self.log.dry(f"site '{site}': remove the {kind} on {ident}")
                continue
            target = "service" if service else "host"
            payload = (
                {"acknowledge_type": target, "host_name": body["host_name"]}
                | ({"service_description": service} if service else {})
                if kind == "acknowledgement"
                else {"delete_type": "params", "host_name": body["host_name"]}
                | ({"service_descriptions": [service]} if service else {})
            )
            domain = "acknowledge" if kind == "acknowledgement" else kind
            resp = runner.api.request(
                "POST", f"/domain-types/{domain}/actions/delete/invoke", payload=payload
            )
            ok = resp.status_code in (HTTPStatus.OK, HTTPStatus.NO_CONTENT, HTTPStatus.NOT_FOUND)
            self.record(
                site,
                kind,
                ident,
                "removed" if ok else "failed",
                "" if ok else (f"HTTP {resp.status_code}: {answer_text(resp)}"),
            )

    def _undo_objects(self) -> None:
        # rules refer to hosts and folders, aggregations to rules, users to
        # roles and contact groups: delete in that order
        rules = [(site, "rule", rule_id) for site, rule_id in reversed(self.rule_ids)]
        rank = {kind: idx for idx, kind in enumerate(self._UNDO_ORDER)}
        objects = sorted(
            (t for t in self.created_objects if t[1] in rank), key=lambda t: rank[t[1]]
        )
        if self.opts.dry_run:
            counts: dict[tuple[str, str], int] = {}
            for site, kind, _ in rules + objects:
                counts[site, kind] = counts.get((site, kind), 0) + 1
            for (site, kind), count in sorted(counts.items()):
                self.log.dry(f"site '{site}': delete {count} {kind}(s)")
            return
        touched: set[str] = set()
        for site, kind, ident in rules + objects:
            runner = self.runners.get(site)
            if runner is None:
                continue
            self.log.status(f"removing what was created on site '{site}': {kind} '{ident}'")
            if kind == "rule":
                path = f"/objects/rule/{ident}"
            elif kind == "folder":
                path = self._UNDO_PATHS[kind].format("~".join(p for p in ident.split("/") if p))
            else:
                path = self._UNDO_PATHS[kind].format(ident)
            resp = runner.api.request("DELETE", path, headers={"If-Match": "*"})
            # astrein: disable=http-status-literal
            if resp.status_code in (200, 204, 404):
                self.record(site, kind, ident, "removed")
            else:
                self.record(site, kind, ident, "failed", f"HTTP {resp.status_code}")
            touched.add(site)
        for site in sorted(touched):
            self.runners[site].activate(self.runners[site].spec.verify_timeout)

    def remove_version(self, version_dir: str, action: str = "removed") -> None:
        """cmk-dev-install's remove_package, step by step, so each one shows and streams.

        The tree goes first: the package's postrm walks what is left of it with
        one shell per directory, which on a full tree takes minutes.
        """
        self.log.status(f"finding the package that owns {version_dir}")
        package = owning_package(OMD_VERSIONS / version_dir)
        if self.opts.dry_run:
            self.log.dry(f"remove version {version_dir} (package {package or '?'})")
            return
        target = str(OMD_VERSIONS / version_dir)
        self.sudo("rm", "-rf", target, what=f"deleting {target}")
        if package:
            self.sudo(
                "apt-get",
                "purge",
                "-y",
                package,
                what=f"apt-get purge {package}: dpkg drops its file list, runs prerm/postrm",
            )
        self.record("-", "version", version_dir, action, package)


DPKG_LOCKS: Final = (Path("/var/lib/dpkg/lock-frontend"), Path("/var/lib/dpkg/lock"))
DPKG_WAIT: Final = 900  # seconds another package manager may take
DPKG_POLL: Final = 5


def dpkg_busy(
    locks: Path = Path("/proc/locks"),
    files: Sequence[Path] = DPKG_LOCKS,
    proc: Path = Path("/proc"),
) -> list[str]:
    """Who holds a dpkg lock now, `pid (name)`. /proc/locks is readable without root, unlike
    the lock files; a process name alone is no proof (unattended-upgrades idles all day as
    `unattended-upgr`). A blocked waiter (`->`) holds nothing. Matched by inode alone: on
    btrfs stat() gives the subvolume's anonymous device, /proc/locks the superblock's.
    """
    with suppress(OSError):
        inodes = {str(path.stat().st_ino) for path in files if path.exists()}
        holders = {
            fields[4]
            for line in locks.read_text().splitlines()
            if (fields := line.split())[1:2] != ["->"]
            and {key.rpartition(":")[2] for key in fields[5:6]} & inodes
        }

        def name(pid: str) -> str:
            with suppress(OSError):
                return (proc / pid / "comm").read_text().strip()
            return "?"

        return sorted(f"{pid} ({name(pid)})" for pid in holders)
    return []


def wait_for_dpkg(log: Log) -> bool:
    """Wait, at most DPKG_WAIT, while another apt or dpkg runs; True when one did."""
    if not (busy := dpkg_busy()):
        return False
    log.warning(f"another package manager runs: {', '.join(busy)} - waiting for it to finish")
    deadline = time.monotonic() + DPKG_WAIT
    while (busy := dpkg_busy()) and time.monotonic() < deadline:
        log.status(f"waiting for {', '.join(busy)} to release the dpkg lock")
        time.sleep(DPKG_POLL)
    if busy:
        raise SiteError(
            f"the package manager is still busy after {DPKG_WAIT // 60} minutes: {', '.join(busy)}"
        )
    return True


def owning_package(version_dir: Path) -> str:
    """The deb a version directory came from, or "" for one that no package owns."""
    with suppress(FileNotFoundError):
        proc = subprocess.run(
            ["dpkg", "-S", str(version_dir.resolve() / "bin" / "omd")],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.split(":", 1)[0].strip()
    return ""


# cmk-dev-install does its own logging; running it in a child of this very
# interpreter lets that output stream through the log like every other
# process instead of fighting the spinner. Its commands (apt-get install and
# friends) run captured and are logged at debug level on a logger nobody
# listens to: this handler hands every line of them over, marked as debug.
_INSTALL_CHILD = f"""
import logging, sys
from {dev_install.__name__} import run
class Each(logging.Handler):
    def emit(self, record):
        for text in record.getMessage().splitlines():
            print({CHILD_DEBUG!r} + text, flush=True)
commands = logging.getLogger("cmk_dev_site.utils")
commands.setLevel(logging.DEBUG)
commands.addHandler(Each())
commands.propagate = False
sys.exit(int(run(sys.argv[1:]).exit_code))
"""

# cmk-dev-site's post-creation steps, its own code, one child each; their
# logging is routed to stdout so it streams through the log like the rest
_DEVSITE_PRELUDE = """
import json, logging, sys
logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
from cmk_dev_site.cmk_dev_site import (
    Site, parse_version, configure_tracing, checkmk_agent_needs_installing,
    download_and_install_agent, connect_central_to_remote, activate_changes,
)
from cmk_dev_site.cmk.rest_api import APIClient
"""
# argv: site, version dir, json omd_config pairs, json remote names or null (a
# remote itself: its central's tracing call covers it)
_DEVSITE_CONFIGURE = (
    _DEVSITE_PRELUDE
    + """
site = Site(sys.argv[1], parse_version(sys.argv[2]))
site.configure_site([tuple(pair) for pair in json.loads(sys.argv[3])])
remotes = json.loads(sys.argv[4])
if remotes is not None:
    try:
        configure_tracing(site, [Site(r, site.cmk_pkg, is_remote=True) for r in remotes])
    except RuntimeError as exc:
        print(f"tracing not configured: {exc}")
"""
)
# argv: central, remote, version dir, user, secret
_DEVSITE_CONNECT = (
    _DEVSITE_PRELUDE
    + """
pkg = parse_version(sys.argv[3])
central = Site(sys.argv[1], pkg)
remote = Site(sys.argv[2], pkg, is_remote=True)
api = APIClient(site_name=sys.argv[1], username=sys.argv[4], password=sys.argv[5])
connect_central_to_remote(central, api, remote)
"""
)
_DEVSITE_LANGUAGE = (
    _DEVSITE_PRELUDE
    + """
api = APIClient(site_name=sys.argv[1], username=sys.argv[2], password=sys.argv[3])
api.set_user_language("en")
# as cmk-dev-site does: a remote with a pending change of its own refuses its central's sync
activate_changes(api)
"""
)
_DEVSITE_AGENT = (
    _DEVSITE_PRELUDE
    + """
if checkmk_agent_needs_installing():  # despite its name: True when an agent is present
    print("agent already present")
else:
    api = APIClient(site_name=sys.argv[1], username=sys.argv[2], password=sys.argv[3])
    download_and_install_agent(api)
    print("cmk-up:agent-installed")
"""
)
_DEVSITE_REGISTER = (
    _DEVSITE_PRELUDE
    + """
site = Site(sys.argv[1], parse_version(sys.argv[2]))
site.register_host_with_agent(sys.argv[5], sys.argv[3], sys.argv[4])
"""
)
_DEVSITE_DISCOVER = (
    _DEVSITE_PRELUDE
    + """
import subprocess
_run = subprocess.run
def _noting(*args, **kwargs):  # cmk-dev-site keeps the exit code to itself
    result = _run(*args, **kwargs)
    if result.returncode:
        print(f"cmk-up: exit {result.returncode}: {' '.join(kwargs.get('args') or args[0])}")
    return result
subprocess.run = _noting
site = Site(sys.argv[1], parse_version(sys.argv[2]))
site.trigger_site_checking_cycle()
subprocess.run = _run
site.discover_services()
"""
)


# trigger_site_checking_cycle runs `cmk -n <site>`, whose exit code is the Check_MK
# service's state (cmk/base/modes/check_mk.py, run_checking); cmk-dev-site calls
# any non-zero exit a failure. 1 WARN and 2 CRIT are the host's state; 3 UNKNOWN
# (checking itself failed) stays a failure. The discover child prints the code.
DEVSITE_STATE_EXIT: Final = "Failed to trigger the site checking cycle"
# what cmk-dev-site itself only warns about: a cloud site has no TRACE_RECEIVE_PORT
DEVSITE_WARNINGS: Final = ("tracing not configured",)
DEVSITE_EXIT_CODE: Final = re.compile(r"^cmk-up: exit (\d+): .*\bcmk -n\b", re.MULTILINE)

DEVSITE_STEPS = {
    "configure": _DEVSITE_CONFIGURE,
    "language": _DEVSITE_LANGUAGE,
    "connect": _DEVSITE_CONNECT,
    "agent": _DEVSITE_AGENT,
    "register": _DEVSITE_REGISTER,
    "discover": _DEVSITE_DISCOVER,
}


def dev_site_child(step: str, args: list[str], log: Log, what: str, *, dry_run: bool) -> str:
    """One step of cmk-dev-site (a DEVSITE_STEPS key), run as a child of this interpreter."""
    snippet = DEVSITE_STEPS[step]
    if dry_run:
        log.dry(f"cmk-dev-site {step} {' '.join(shlex.quote(a) for a in args)}")
        return ""
    out = log.run([sys.executable, "-u", "-c", snippet, *args], "cmk-dev-site", what)
    # cmk-dev-site reports some failures as a line and still exits 0
    lines = [line.strip() for line in out.splitlines() if "Failed to" in line]
    for line in [line for line in lines if line.startswith(DEVSITE_WARNINGS)]:
        log.warning(f"{what}: {line}")
    reported = [line for line in lines if not line.startswith(DEVSITE_WARNINGS)]
    if reported:
        log.complain("devsite_exit")
    codes = [int(code) for code in DEVSITE_EXIT_CODE.findall(out)]
    state_only = bool(codes) and all(code in (1, 2) for code in codes)
    if codes and any(DEVSITE_STATE_EXIT in line for line in reported):
        log.complain("cmk_n_exit")
    for line in [line for line in reported if DEVSITE_STATE_EXIT in line and state_only]:
        log.warning(
            f"{what}: {line} - `cmk -n` exited {codes[0]}, the host's Check_MK service "
            "state (1 WARN, 2 CRIT), not a failure"
        )
    if failed := [line for line in reported if DEVSITE_STATE_EXIT not in line or not state_only]:
        raise CmkUpError(f"{what}: {failed[0]}" + (f" (exit {codes[0]})" if codes else ""))
    return out


def pause(
    stage: str, then: str, opts: argparse.Namespace, log: Log, *, final: bool = False
) -> None:
    """`final`: the setup stands and nothing follows - leaving it is a decision."""
    if not opts.pause or opts.dry_run or opts.verify_only:
        return
    opts.keep = log.pause(stage, then, final=final, keep=opts.keep) or opts.keep


def finished_lines(rows: Sequence[Row]) -> list[str]:
    """What a run did, one line per site, for the dialog at its end

    >>> row = lambda site, action, note="": Row("main", site, "host", "h", action, note)
    >>> finished_lines([row("v300", "created", GUI_DONE), row("v300", "created"),
    ...                 row("v300", "skipped"), row("v240", "failed")])
    ['v300: 2 created (1 via GUI), 1 skipped', 'v240: 1 failed']
    """
    sites = list(dict.fromkeys(row.site for row in rows))
    return [
        f"{'this machine' if site == '-' else site}: "
        + ", ".join(
            f"{count} {action}"
            + (f" ({gui} via GUI)" if action == "created" and (gui := via_gui[site]) else "")
            for action, count in Counter(row.action for row in rows if row.site == site).items()
        )
        for via_gui in [Counter(row.site for row in rows if row.note == GUI_DONE)]
        for site in sites
    ]


def announce_finished(setup: Setup, rows: list[Row]) -> None:
    """--demo: the playbook is through and the sites stand - a dialog and a card in the
    browser say so, before the final pause."""
    if setup.opts.dry_run or setup.opts.verify_only or not SETTINGS.demo:
        return
    playbook = setup.opts.playbook
    title = f"playbook '{'stdin' if playbook in (None, STDIN) else playbook.name}' finished"
    lines = finished_lines(rows)
    setup.log.browser.finished(title, lines)
    setup.log.problem(
        title,
        lines,
        "Everything stands as the playbook says: the sites are yours to look at. "
        + ("--keep leaves it all in place." if setup.opts.keep else "The end reverts it."),
        ok=True,
    )


PROBLEM_LINES = 12
STALE_NOTE: Final = "differs from the playbook"  # the note of a skipped, differing object


def warn_problems(log: Log, rows: list[Row], failures: list[str], warned: list[int]) -> None:
    """A dialog for each kind of trouble that came up since the last one.

    `warned` holds how many failed rows, verification failures and differing skips were
    shown already.
    """
    failed = [row for row in rows if row.action == "failed"]
    differing = [row for row in rows if row.action == "skipped" and STALE_NOTE in row.note]
    new_rows, new_failures = failed[warned[0] :], failures[warned[1] :]
    new_differing = differing[warned[2] :]
    warned[:] = [len(failed), len(failures), len(differing)]
    for title, lines, implications in (
        (
            f"{len(new_differing)} existing object(s) left as they are, but they differ",
            [f"{row.site}: {row.kind} {row.ident} - {row.note}" for row in new_differing],
            (
                "on_conflict: skip keeps what is there, and what is there is not what this "
                "playbook describes (often left by another playbook's --keep run): what builds "
                "on it - discovery, verification - shows the old state. on_conflict: overwrite "
                "replaces it."
            ),
        ),
        (
            f"{len(new_rows)} step(s) failed",
            [f"{row.site}: {row.kind} {row.ident} - {row.note or row.action}" for row in new_rows],
            (
                "The setup is incomplete: whatever builds on these steps is missing or wrong "
                f"on the site. The run will exit with code {EXIT_APPLY}."
            ),
        ),
        (
            f"verification failed: {len(new_failures)} mismatch(es)",
            new_failures,
            (
                "The site does not look the way the playbook says, so a reproduction may not "
                "show what it is meant to. The run will exit with code "
                f"{EXIT_VERIFY} (or {EXIT_APPLY} if steps failed too)."
            ),
        ),
    ):
        if lines:
            more = len(lines) - PROBLEM_LINES
            shown = [*lines[:PROBLEM_LINES], *([f"... and {more} more in the log"] * (more > 0))]
            log.problem(title, shown, implications)


def warn_stopped(log: Log, message: str, exit_code: int, *, keep: bool) -> None:
    """A dialog for the error that ended the run ("" if none did), once the undo is through."""
    if not message:
        return
    left = (
        "What was created so far is left standing (--keep)"
        if keep
        else "Everything this run created has been removed again"
    )
    log.problem(
        "the run stopped",
        [message],
        f"{left}; the steps and phases after this one did not run. "
        f"The run exits with code {exit_code}.",
    )


def ask_keep(setup: Setup, message: str, exit_code: int) -> bool:
    """Before the revert of a stopped run: keep broken state (`opts.keep`) or revert and quit
    (no pause after it). False when nobody was asked, so `warn_stopped` says it after."""
    opts = setup.opts
    if (
        not opts.pause
        or opts.keep
        or opts.dry_run
        or not setup.log.ui.can_ask()
        or not setup._journaled()
    ):
        return False
    opts.keep = opts.keep or setup.log.ask(  # Ctrl-K in the dialog sets it too
        "the run stopped",
        f"{message}\n\nThe steps and phases after this one did not run, the run exits with "
        f"code {exit_code}. Keep what was created so far, to look into it, or revert it and "
        "quit?",
        yes="keep broken state",
        no="revert and quit",
    )
    opts.pause = opts.keep
    return True


# --------------------------------------------------------------------------- runner


@dataclass
class Row:
    phase: str
    site: str
    kind: str
    ident: str
    action: str
    note: str = ""


def _line_cache_note(info: dict[str, Any]) -> str:
    """The line form of `cached`: visible in the output, invisible to the core."""
    if info.get("cached_at"):
        return "cached_at set, but a line marker never reaches the core"
    if "Cache generated" not in info.get("output", ""):
        return "the local check did not report the line's cache marker"
    return ""


def _state_problem(svc: Service, info: dict[str, Any]) -> str:
    """A state that is not the declared one, or not among the flapping ones; "" if fine."""
    if svc.flap and str(info["state"]) not in svc.flap.states:
        want = "/".join(dict.fromkeys(STATE_NAME[int(s)] for s in svc.flap.states))
        return f"state {_state_label(info)}, expected one of {want}"
    if not svc.flap and svc.state != "P" and str(info["state"]) != svc.state:
        return f"state {_state_label(info)}, expected {STATE_NAME.get(int(svc.state), svc.state)}"
    return ""


def _state_label(info: dict[str, Any]) -> object:
    return STATE_NAME.get(info["state"], info["state"])


def _dump_bytes(source: Path | bytes) -> bytes:
    """What a dump or walk file on the site holds: written in the playbook, or read."""
    return source if isinstance(source, bytes) else source.read_bytes()


def _folder_ruleset(host: Host) -> str:
    """The ruleset one rule per folder can serve for this host's data, or "" if none can."""
    if host.is_snmp:
        return "usewalk_hosts"
    if not host.is_custom and (
        host.agent_dump or (host.agent_services and host.transport == "dump")
    ):
        return "datasource_programs"
    return ""


class SiteRunner:
    def __init__(
        self,
        spec: SiteSpec,
        log: Log,
        opts: argparse.Namespace,
        phase: Phase,
        setup: Setup | None = None,
    ) -> None:
        """Apply `spec` in `phase`; `setup` is the run's journal of what it created, if any."""
        self.spec = spec
        self.phase = phase
        self.setup = setup
        self.log = log
        self.opts = opts
        self.api = Api(spec, log, dry_run=opts.dry_run)
        self.shell = SudoWriter(spec.name, log, dry_run=opts.dry_run)
        self.demo = log.browser
        self.setting_domains: dict[str, str | None] = {}  # global setting -> domain
        self.rows: list[Row] = []
        self.version = "?"
        self.edition = "?"
        self._folders_done: set[str] = set()
        self._marker_cache: dict[str, dict[str, list[str]]] = {}
        self._rule_cache: dict[str, list[dict[str, Any]]] = {}
        self._relation_domain = RELATION_DOMAIN
        self.activated_at = 0  # when this phase's changes last reached the core

    # -- bookkeeping --------------------------------------------------------

    def record(self, kind: str, ident: str, action: str, note: str = "", **page: str) -> str:
        """One row; `page` says more about where the GUI shows the object (--demo)."""
        row = Row(self.phase.name, self.spec.name, kind, ident, action, note)
        self.rows.append(row)
        self.log.row(row)
        if action == "created" and note != "bulk" and self.setup is not None:
            self.setup.note_created(self.spec.name, kind, ident)
        text = f"{kind} '{ident}': {action}" + (f" ({note})" if note else "")
        (self.log.error if action == "failed" else self.log.good)(text)
        # what already stood is shown too: a rerun on a kept setup has nothing to type
        if action in ("created", "updated", "skipped") and note not in ("bulk", GUI_DONE):
            self.demo.show(self.spec, self.edition, kind, ident, page)
        return action

    # -- generic conflict handling -----------------------------------------

    def ensure(
        self,
        otype: ObjectType,
        ident: str,
        create_body: dict[str, Any],
        update_body: dict[str, Any] | None = None,
    ) -> str:
        """Create the object, or deal with the existing one as on_conflict says."""
        kind, get_path = otype.kind, otype.path(ident)
        probe = self.api.request("GET", get_path)
        if probe.status_code == HTTPStatus.OK:
            mode = self.spec.on_conflict
            if mode == "fail":
                raise ConflictError(conflict_hint(self.spec, f"{kind} '{ident}'"))
            if mode == "skip" or update_body is None:
                return self.record(kind, ident, "skipped")
            resp = self.api.request("PUT", get_path, payload=update_body, headers={"If-Match": "*"})
            self.api.expect(resp, f"update {kind} '{ident}'", 200)
            return self.record(kind, ident, "updated")

        if probe.status_code != HTTPStatus.NOT_FOUND:
            self.api.expect(probe, f"probe {kind} '{ident}'", 200, 404)
        gui = self.demo.gui(self.spec, self.edition, kind, ident, create_body)
        if gui == GUI_DONE:
            if self.api.request("GET", get_path).status_code == HTTPStatus.OK:
                if update_body is not None:  # the GUI typed the names, REST adds the rest
                    resp = self.api.request(
                        "PUT", get_path, payload=update_body, headers={"If-Match": "*"}
                    )
                    self.api.expect(resp, f"complete {kind} '{ident}'", 200)
                return self.record(kind, ident, "created", GUI_DONE)
            gui = "the GUI made nothing, done via REST"
        resp = self.api.request("POST", otype.create_path, payload=create_body)
        self.api.expect(resp, f"create {kind} '{ident}'", 200)
        return self.record(kind, ident, "created", gui or "")

    # -- phases -------------------------------------------------------------

    def step(self, what: str) -> None:
        self.log.status(f"site '{self.spec.name}': {what}")

    def announce(self, what: str, count: int | None = None) -> None:
        """--demo: what comes next, in the transcript and as the browser's caption; a step
        with a `count` of nothing to do is not worth one."""
        if count == 0:
            return
        what += f" ({count})" if count else ""
        self.log.demo(f"── next: {what}", "next")
        self.demo.caption(self.spec, self.edition, f"Next: {what}")

    def preflight(self) -> None:
        self.step("probing GET /version")
        resp = self.api.request("GET", "/version")
        if resp.status_code == HTTPStatus.UNAUTHORIZED:
            raise SiteError(
                f"site '{self.spec.name}': authentication failed for user "
                f"'{self.spec.user}' - check 'user'/'secret' in the playbook"
            )
        # astrein: disable=http-status-literal
        if resp.status_code in (404, 503):
            # 503 is Checkmk's own "Site Not Started" page, 404 apache not
            # knowing the site at all - neither is worth quoting
            raise SiteError(
                f"site '{self.spec.name}' does not answer at {site_url(self.spec)} - "
                f"is it running? (omd status {self.spec.name})"
            )
        self.api.expect(resp, f"site '{self.spec.name}': GET /version", 200)
        payload = resp.json()
        self.version = str(payload.get("versions", {}).get("checkmk", "?"))
        self.edition = str(payload.get("edition", "?"))
        self.log.info(
            f"site '{self.spec.name}' is {self.version} ({self.edition}) - {site_url(self.spec)}"
        )
        if not self.api.dry_run:  # a window needs sudo for the tail; a dry run asks for none
            self.log.site_up(
                self.spec.name,
                self.version,
                site_url(self.spec),
                self.spec.checkout,
                site_logins(self.spec),
            )

    def decide_trial_gate(self) -> None:
        """A new site sends its admins to the trial mode selection before any other page:
        decided once per site as a trial (never asked again), over plain HTTP, so a GUI
        without --demo starts at once too. Never reverted."""
        if self.opts.dry_run or self.opts.verify_only or self.edition in CLOUD_EDITIONS:
            return
        base = site_url(self.spec) + "check_mk/"
        login = {"_username": self.spec.user, "_password": self.spec.secret, "_login": "1"}
        try:
            with requests.Session() as http:
                page = http.post(f"{base}login.py", data=login, timeout=30)
                if TRIAL_GATE not in page.url:
                    return
                self.log.complain("trial_gate")
                if not (token := CSRF_TOKEN.search(page.text)):
                    raise SiteError("no CSRF token on the page")
                answer = http.post(
                    f"{base}ajax_save_trial_mode_selection.py",
                    data={
                        "request": json.dumps(
                            {**TRIAL_DECISION, "_csrf_token": token[1] or token[2]}
                        )
                    },
                    timeout=30,
                )
                if answer.json().get("result_code") != 0:
                    raise SiteError(answer.text[:200])
                http.get(f"{base}logout.py", timeout=30)
        except (requests.RequestException, ValueError, SiteError) as exc:
            self.log.warning(f"the trial mode selection stays undecided: {first_line(exc)}")
            return
        self.log.info("decided the trial mode selection: trial, never asked again")

    def apply_roles(self) -> None:
        for role_id, given in self.spec.roles.items():
            raw = _as_dict(given, f"role '{role_id}'")
            _reject_unknown(raw, {"base", "alias", "permissions"}, f"role '{role_id}'")
            base = str(raw.get("base", "user"))
            alias = str(raw.get("alias", role_id))
            permissions = _as_dict(raw.get("permissions"), f"role '{role_id}' permissions")

            update: dict[str, Any] = {"new_alias": alias, "new_basedon": base}
            if permissions:
                update["new_permissions"] = permissions

            action = self.ensure(
                ROLE,
                role_id,
                {"role_id": base, "new_role_id": role_id, "new_alias": alias},
                update,
            )
            # the clone endpoint takes no permissions - set them in a second call
            if action == "created" and permissions:
                resp = self.api.request(
                    "PUT",
                    f"/objects/user_role/{role_id}",
                    payload={"new_permissions": permissions},
                    headers={"If-Match": "*"},
                )
                self.api.expect(resp, f"set permissions on role '{role_id}'", 200)

    def apply_host_tag_groups(self) -> None:
        for ident, raw in self.spec.host_tag_groups.items():
            body = _tag_group_body(ident, raw)
            update = {key: value for key, value in body.items() if key != "id"}
            self.ensure(HOST_TAG_GROUP, ident, body, {**update, "repair": True})

    def apply_contact_groups(self) -> None:
        self._apply_groups(CONTACT_GROUP, self.spec.contact_groups)

    def apply_host_groups(self) -> None:
        self._apply_groups(HOST_GROUP, self.spec.host_groups)

    def apply_service_groups(self) -> None:
        self._apply_groups(SERVICE_GROUP, self.spec.service_groups)

    def apply_time_periods(self) -> None:
        for name, body in self.spec.time_periods.items():
            self.ensure(TIME_PERIOD, name, {"name": name, **body}, body)

    def _apply_groups(self, otype: ObjectType, groups: dict[str, Any]) -> None:
        for name, raw in groups.items():
            alias = _group_alias(name, raw, f"{otype.kind} '{name}'")
            self.ensure(otype, name, {"name": name, "alias": alias}, {"alias": alias})

    def apply_users(self) -> None:
        for username, given in self.spec.users.items():
            raw = _as_dict(given, f"user '{username}'")
            body: dict[str, Any] = {
                "username": username,
                "fullname": str(raw.get("fullname", username)),
                "roles": list(raw.get("roles") or ["user"]),
                "contactgroups": list(raw.get("contactgroups") or raw.get("contact_groups") or []),
                **_profile(raw, f"user '{username}'"),
            }
            if "password" in raw:
                body["auth_option"] = {
                    "auth_type": "password",
                    "password": str(raw["password"]),
                }
            if raw.get("email"):
                body["contact_options"] = {"email": str(raw["email"])}
            if "disable_login" in raw:
                body["disable_login"] = bool(raw["disable_login"])

            update = {k: v for k, v in body.items() if k != "username"}
            self.ensure(
                USER,
                username,
                body,
                update,
            )

    def apply_user_profiles(self) -> None:
        """`user_profile`, under each user's own settings, onto every human user of the site.

        Existing users included, whatever on_conflict says: a profile default is meant
        for everybody who logs in. Automation users have no GUI and are left out.
        """
        if not self.spec.user_profile:
            return
        for name, (wanted, ext) in self._profile_targets().items():
            if not _subset_mismatch(wanted, ext):
                self.record("profile", name, "kept", "already correct")
                continue
            resp = self.api.request(
                "PUT", f"/objects/user_config/{name}", payload=wanted, headers={"If-Match": "*"}
            )
            self.api.expect(resp, f"set the profile of user '{name}'", 200)
            self.record("profile", name, "updated")

    def _profile_targets(self) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
        """Per human user of the site: the profile `user_profile` wants (the user's own
        settings on top) and what the site has."""
        resp = self.api.request("GET", "/domain-types/user_config/collections/all")
        self.api.expect(resp, "list users", 200)
        users = {entry["id"]: entry.get("extensions", {}) for entry in resp.json().get("value", [])}
        declared = {name: _as_dict(raw, name) for name, raw in self.spec.users.items()}
        if self.api.dry_run:  # the users this run would create are not there yet
            users = {**{name: {} for name in declared}, **users}
        return {
            name: (
                _deep_merge(
                    self.spec.user_profile, _profile(declared.get(name, {}), f"user '{name}'")
                ),
                ext,
            )
            for name, ext in users.items()
            if ext.get("auth_option", {}).get("auth_type") != "automation"
        }

    def ensure_folder(self, path: str) -> None:
        if path in self._folders_done:
            return
        self._folders_done.add(path)
        parts = [p for p in path.strip().split("/") if p]
        for idx, part in enumerate(parts):
            api_id = "~" + "~".join(parts[: idx + 1])
            if (
                self.api.request("GET", f"/objects/folder_config/{api_id}").status_code
                == HTTPStatus.OK
            ):
                continue
            parent = "/" if idx == 0 else "~" + "~".join(parts[:idx])
            resp = self.api.request(
                "POST",
                "/domain-types/folder_config/collections/all",
                payload={"name": part, "title": part, "parent": parent},
            )
            self.api.expect(resp, f"create folder '/{'/'.join(parts[: idx + 1])}'", 200)
            self.record("folder", "/" + "/".join(parts[: idx + 1]), "created")

    def purge(self, folders: set[str]) -> None:
        """Delete these folders (where the playbook's hosts live), hosts and rules alike."""
        for folder in sorted(folders):
            if not folder.strip("/"):
                self.log.warning("refusing to purge the root folder")
                continue
            api_id = "~" + "~".join(part for part in folder.split("/") if part)
            resp = self.api.request(
                "DELETE", f"/objects/folder_config/{api_id}", headers={"If-Match": "*"}
            )
            # astrein: disable=http-status-literal
            if resp.status_code in (200, 204):
                self.record("purge", folder, "deleted")
            elif resp.status_code == HTTPStatus.NOT_FOUND:
                self.record("purge", folder, "skipped", "did not exist")
            else:
                self.api.expect(resp, f"purge folder '{folder}'", 200, 204, 404)
        self._folders_done.clear()

    def apply_hosts(self) -> None:
        self._apply_plain_hosts()
        for host in self.spec.clusters:
            self.ensure_folder(host.folder)
            self.step(f"cluster '{host.name}'")
            action = self.ensure(
                CLUSTER,
                host.name,
                {
                    "folder": host.folder,
                    "host_name": host.name,
                    "nodes": host.nodes,
                    "attributes": host.attributes,
                },
                {"update_attributes": host.attributes},
            )
            if action == "updated":
                resp = self.api.request(
                    "PUT",
                    f"/objects/host_config/{host.name}/properties/nodes",
                    payload={"nodes": host.nodes},
                    headers={"If-Match": "*"},
                )
                self.api.expect(resp, f"set the nodes of cluster '{host.name}'", 200)

    def _apply_plain_hosts(self) -> None:
        for host in self.spec.real_hosts:
            self.ensure_folder(host.folder)
        if len(self.spec.real_hosts) < BULK_THRESHOLD:
            self._hosts_one_by_one()
        else:
            self._hosts_in_bulk()

    def _hosts_one_by_one(self) -> None:
        total = len(self.spec.real_hosts)
        for idx, host in enumerate(self.spec.real_hosts, 1):
            self.step(f"host '{host.name}' ({idx} of {total})")
            self._ensure_host(host)
            probe = self.api.request("GET", f"/objects/host_config/{host.name}")
            if probe.status_code == HTTPStatus.OK:
                current = _folder_path(str(probe.json().get("extensions", {}).get("folder", "")))
                if current != _folder_path(host.folder):
                    self._move_hosts([host], {host.name: current})

    def _ensure_host(self, host: Host) -> None:
        self.ensure(
            HOST,
            host.name,
            {"folder": host.folder, "host_name": host.name, "attributes": host.attributes},
            {"update_attributes": host.attributes},
        )

    def _hosts_in_bulk(self) -> None:
        resp = self.api.request(
            "GET",
            "/domain-types/host_config/collections/all",
            params={"include_links": "false"},
        )
        self.api.expect(resp, "list hosts", 200)
        known = {
            entry["id"]: _folder_path(str(entry.get("extensions", {}).get("folder", "")))
            for entry in resp.json().get("value", [])
        }
        existing = [host for host in self.spec.real_hosts if host.name in known]
        missing = [host for host in self.spec.real_hosts if host.name not in known]
        if missing and self.demo.wants(self.spec.name, HOST.kind):  # --demo: a few by hand
            for host in missing[:DEMO_GUI_MAX]:
                self._ensure_host(host)
            missing = missing[DEMO_GUI_MAX:]

        if existing:
            self._bulk_existing(existing, known)

        if missing:
            self._bulk_hosts(
                "POST",
                "/domain-types/host_config/actions/bulk-create/invoke",
                [
                    {
                        "host_name": host.name,
                        "folder": host.folder,
                        "attributes": host.attributes,
                    }
                    for host in missing
                ],
                "create",
            )
            self.record("host", f"{len(missing)} new", "created", "bulk")
            if self.setup is not None:
                for host in missing:
                    self.setup.note_created(self.spec.name, "host", host.name)

    def _bulk_existing(self, existing: list[Host], known: dict[str, str]) -> None:
        mode = self.spec.on_conflict
        if mode == "fail":
            names = ", ".join(host.name for host in existing[:CONFLICT_PREVIEW])
            more = ", ..." if len(existing) > CONFLICT_PREVIEW else ""
            raise ConflictError(
                conflict_hint(self.spec, f"{len(existing)} host(s) ({names}{more})")
            )
        if mode == "skip":
            self.record("host", f"{len(existing)} existing", "skipped", "bulk")
            for host in existing:  # Demo.show stops after DEMO_GUI_MAX
                self.demo.show(self.spec, self.edition, "host", host.name, {})
        else:
            self._bulk_hosts(
                "PUT",
                "/domain-types/host_config/actions/bulk-update/invoke",
                [
                    {"host_name": host.name, "update_attributes": host.attributes}
                    for host in existing
                ],
                "update",
            )
            self.record("host", f"{len(existing)} existing", "updated", "bulk")
            self._move_hosts(existing, known)

    def _move_hosts(self, hosts: list[Host], folders: dict[str, str]) -> None:
        """An attribute update cannot move a host, so overwrite has to do it here."""
        moved = 0
        for host in hosts:
            if folders.get(host.name) == _folder_path(host.folder):
                continue
            resp = self.api.request(
                "POST",
                f"/objects/host_config/{host.name}/actions/move/invoke",
                payload={"target_folder": host.folder},
                headers={"If-Match": "*"},
            )
            self.api.expect(resp, f"move host '{host.name}' to '{host.folder}'", 200)
            if self.setup is not None and host.name in folders:
                self.setup.note_moved(self.spec, host.name, folders[host.name])
            moved += 1
        if moved:
            self.record("host", f"{moved} moved", "updated", "folder changed")

    def _bulk_hosts(self, method: str, path: str, entries: list[dict[str, Any]], what: str) -> None:
        for start in range(0, len(entries), BULK_CHUNK):
            done = min(start + BULK_CHUNK, len(entries))
            self.step(f"bulk {what}: host {start + 1}-{done} of {len(entries)}")
            resp = self.api.request(
                method, path, payload={"entries": entries[start : start + BULK_CHUNK]}
            )
            if resp.status_code == HTTPStatus.OK:
                continue
            self.log.complain("bulk_partial")
            # a partial failure answers 400 - the hosts that did work are
            # created regardless, so say so rather than implying a rollback
            failed: Any = []
            with suppress(Exception):
                failed = resp.json().get("ext", {}).get("failed_hosts", [])
            if failed:
                raise CmkUpError(
                    f"bulk {what} rejected {len(failed)} host(s): "
                    f"{', '.join(map(str, list(failed)[:5]))} - the rest of the batch "
                    f"was applied"
                )
            self.api.expect(resp, f"bulk {what} hosts", 200)

    # -- rules --------------------------------------------------------------

    def rule_entries(self, ruleset: str) -> list[dict[str, Any]]:
        # cached: this used to be re-fetched once per host, i.e. the whole
        # collection O(n) times
        if ruleset not in self._rule_cache:
            resp = self.api.request(
                "GET", "/domain-types/rule/collections/all", params={"ruleset_name": ruleset}
            )
            self._rule_cache[ruleset] = (
                resp.json().get("value", []) if resp.status_code == HTTPStatus.OK else []
            )
        return self._rule_cache[ruleset]

    def _record_skipped(
        self, ruleset: str, prefix: str, ident: str, folder: str, values: list[Any]
    ) -> None:
        """A skipped rule's row: already correct, or how it differs (a warning, too)."""
        if differs := self._stale_rules(ruleset, prefix, folder, values):
            note = f"{STALE_NOTE} ({differs}) - on_conflict: overwrite replaces it"
            self.log.warning(f"rule '{ident}' left as it is, but it {note}")
            self.record("rule", ident, "skipped", note)
            return
        self.record("rule", ident, "skipped", "already correct")

    def _stale_rules(self, ruleset: str, prefix: str, folder: str, values: list[Any]) -> str:
        """How the rules carrying `prefix` differ from what the playbook wants, or "".

        A skipped rule left by another playbook can sit in another folder - where it
        matches nothing - or feed other data; the run should say so, not verify later.
        """
        existing = [
            entry.get("extensions", {})
            for entry in self.rule_entries(ruleset)
            if (
                description := entry.get("extensions", {})
                .get("properties", {})
                .get("description", "")
            )
            == prefix
            or description.startswith(prefix + ":")
        ]
        folders = sorted({_folder_path(str(e.get("folder", ""))) for e in existing})
        # parsed, so that quoting does not count as a difference
        raws = [str(e.get("value_raw", "")) for e in existing]
        # pformat sorts dict keys: the order the site hands them back does not matter
        found = sorted(
            pprint.pformat(raw if _literal(raw) is None else _literal(raw)) for raw in raws
        )
        return "; ".join(
            [
                *(
                    [f"in folder {', '.join(folders)}, the host is in {_folder_path(folder)}"]
                    if folders != [_folder_path(folder)]
                    else []
                ),
                *(["another value"] if found != sorted(map(pprint.pformat, values)) else []),
            ]
        )

    def rules_by_marker(self, ruleset: str) -> dict[str, list[str]]:
        if ruleset in self._marker_cache:
            return self._marker_cache[ruleset]
        found: dict[str, list[str]] = {}
        for entry in self.rule_entries(ruleset):
            description = entry.get("extensions", {}).get("properties", {}).get("description", "")
            if description.startswith("cmk-up:"):
                found.setdefault(description, []).append(entry["id"])
        self._marker_cache[ruleset] = found
        return found

    def _create_rule(
        self,
        ruleset: str,
        folder: str,
        marker: str,
        conditions: dict[str, Any],
        value_raw: str,
        *,
        gui: bool = False,
    ) -> str:
        """The rule's row note: `gui` lets --demo type it in (description only, see
        _gui_rule), REST then sets value and conditions."""
        body = {
            "ruleset": ruleset,
            "folder": folder,
            "value_raw": value_raw,
            "conditions": conditions,
            "properties": {"disabled": False, "description": marker},
        }
        note = (self.demo.gui(self.spec, self.edition, "rule", marker, body) if gui else None) or ""
        if note == GUI_DONE and (rule_id := self._rule_described(ruleset, marker)):
            resp = self.api.request(
                "PUT",
                f"/objects/rule/{rule_id}",
                payload={k: body[k] for k in ("value_raw", "conditions", "properties")},
                headers={"If-Match": "*"},
            )
            self.api.expect(resp, f"complete {ruleset} rule ({marker})", 200)
        else:
            note = "the GUI made nothing, done via REST" if note == GUI_DONE else note
            self.log.complain("rule_markers")
            resp = self.api.request("POST", "/domain-types/rule/collections/all", payload=body)
            self.api.expect(resp, f"create {ruleset} rule ({marker})", 200)
            rule_id = str(resp.json().get("id", ""))
        if self.setup is not None:
            self.setup.note_rule(self.spec.name, rule_id)
        if ruleset == "datasource_programs" and conditions and rule_id:
            self.log.complain("rule_position")
            # first match wins: a host's own program goes above any folder-wide one, a
            # dump rule left by another playbook's --keep run included
            move = self.api.request(
                "POST",
                f"/objects/rule/{rule_id}/actions/move/invoke",
                payload={"position": "top_of_folder", "folder": folder},
                headers={"If-Match": "*"},
            )
            self.api.expect(move, f"move {ruleset} rule ({marker}) to the top", 200)
        return note

    def _rule_described(self, ruleset: str, marker: str) -> str:
        """The id of the rule the GUI just saved with `marker` as its description, or ""."""
        self._rule_cache.pop(ruleset, None)
        self._marker_cache.pop(ruleset, None)
        return next(iter(self.rules_by_marker(ruleset).get(marker, [])), "")

    def _clear_markers(self, ruleset: str, prefix: str, ident: str) -> str:
        """Apply the conflict mode to every rule carrying this marker prefix."""
        existing = [
            rule_id
            for marker, ids in self.rules_by_marker(ruleset).items()
            if marker == prefix or marker.startswith(prefix + ":")
            for rule_id in ids
        ]
        if not existing:
            return "created"
        mode = self.spec.on_conflict
        if mode == "fail":
            raise ConflictError(conflict_hint(self.spec, str(ident)))
        if mode == "skip":
            return "skipped"
        # rules carry no stable id and their number per host varies, so replace
        # rather than patch - a PUT-based merge would leave orphans behind
        self._delete_markers(ruleset, prefix, existing)
        return "updated"

    def _delete_markers(self, ruleset: str, prefix: str, rule_ids: list[str]) -> None:
        for rule_id in rule_ids:
            resp = self.api.request("DELETE", f"/objects/rule/{rule_id}", headers={"If-Match": "*"})
            self.api.expect(resp, f"delete rule {rule_id}", 200, 204)
        cached = self._marker_cache.get(ruleset, {})
        for marker in [m for m in cached if m == prefix or m.startswith(prefix + ":")]:
            del cached[marker]

    def _ensure_rules(
        self, ruleset: str, host: Host, kind: str, entries: list[tuple[str, Any]]
    ) -> None:
        prefix = f"cmk-up:{host.name}:{kind}"
        ident = f"{ruleset}:{host.name}"
        action = self._clear_markers(ruleset, prefix, ident)
        if action == "skipped":
            self._record_skipped(ruleset, prefix, ident, host.folder, [v for _, v in entries])
            return
        conditions = {"host_name": {"match_on": [host.name], "operator": "one_of"}}
        for suffix, value in entries:
            marker = f"{prefix}:{suffix}" if suffix else prefix
            self._create_rule(ruleset, host.folder, marker, conditions, repr(value))
        note = f"{len(entries)} rules" if len(entries) > 1 else ""
        self.record("rule", ident, action, note)

    def apply_relations(self) -> None:
        """Host relations, through Checkmk's relation discovery - the public API refuses them.

        The hosts carry labels that make one scan propose exactly the declared pairs
        (`_link_relations`); the declared proposals are accepted, everything else the
        scan proposes is excluded.
        """
        claims = relation_claims(self.spec.hosts)
        if not claims:
            return
        rounds = relation_rounds(claims)
        self.log.complain("relations")
        if self.api.dry_run:
            self.log.dry(
                f"relation scan ({len(rounds)} finding(s)) for {len(claims)} declared relation(s), "
                "then accept the ones expected to be stored"
            )
            for claim in claims:
                self.record("relation", claim.ident, "planned", claim.expect)
            return
        scan_id = self._relation_job_start(
            "scan",
            {"findings": relation_findings(rounds)},
            "relation scan",
        )
        rows = {row["key"]: row for row in self._relation_rows(scan_id, "relations")}
        disputed = {
            claim["key"]
            for conflict in self._relation_rows(scan_id, "conflicts")
            for claim in conflict.get("claims", [])
        }
        accept = [
            claim.key
            for claim in claims
            if claim.expect == "stored" and rows.get(claim.key, {}).get("outcome") == "link"
        ]
        failed: set[str] = set()
        if accept:
            run_id = self._relation_job_start(
                "accept",
                {
                    "scan_id": scan_id,
                    "findings": [finding["id"] for finding in relation_findings(rounds)],
                    "excluded": sorted(set(rows) - set(accept)),
                },
                "storing relations",
            )
            failed = {row["key"] for row in self._relation_rows(run_id, "failed")}
        for claim in claims:
            action, note = relation_outcome(
                claim, rows.get(claim.key), in_conflict=claim.key in disputed, failed=failed
            )
            self.record("relation", claim.ident, action, note)

    def _internal(
        self, method: str, path: str, **options: Unpack[RequestOptions]
    ) -> requests.Response:
        """A request to the site's internal REST API (`api/internal`), where the discovery is."""
        base = self.spec.url.rstrip("/").removesuffix("1.0") + "internal"
        return self.api.request_url(method, base + path, path, **options)

    def _relation_job_start(self, action: str, payload: dict[str, Any], what: str) -> str:
        """Start a scan or a run, wait for it, hand back its job id."""
        self.step(what)
        resp = self._relation_action(action, payload)
        if resp.status_code == HTTPStatus.NOT_FOUND and self._relation_domain == RELATION_DOMAIN:
            self._relation_domain = RELATION_DOMAIN_BEFORE_RENAME
            resp = self._relation_action(action, payload)
        self.api.expect(resp, what, 200)
        job_id = str(resp.json().get("job_id", ""))
        deadline = time.time() + self.spec.verify_timeout
        while True:
            poll = self._internal("GET", f"/objects/{self._relation_domain}/{job_id}")
            self.api.expect(poll, what, 200)
            job = poll.json()
            if not job.get("running"):
                if job.get("scan") is None and job.get("run") is None:
                    raise CmkUpError(f"{what}: {job.get('summary') or 'the job left no result'}")
                return job_id
            if time.time() > deadline:
                raise CmkUpError(f"{what}: timed out after {self.spec.verify_timeout}s")
            self.step(f"{what}: {job.get('message', '')}")
            time.sleep(0.5)

    def _relation_action(self, action: str, payload: dict[str, Any]) -> requests.Response:
        path = f"/domain-types/{self._relation_domain}/actions/{action}/invoke"
        return self._internal("POST", path, payload=payload)

    def _relation_rows(self, job_id: str, part: str) -> list[dict[str, Any]]:
        """Every row of one part of a finished scan or run, all pages."""
        rows: list[dict[str, Any]] = []
        while True:
            resp = self._internal(
                "GET",
                f"/objects/{self._relation_domain}/{job_id}/collections/rows",
                params={"part": part, "offset": str(len(rows)), "limit": "500"},
            )
            self.api.expect(resp, f"relation rows ({part})", 200)
            page = resp.json()
            batch = [
                *page.get("relations", []),
                *page.get("groups", []),
                *page.get("conflicts", []),
            ]
            rows.extend(batch)
            if not batch or len(rows) >= int(page.get("total", 0)):
                return rows

    def apply_source_rules(self) -> None:
        """The rules that feed each host its agent data: shared per folder where possible."""
        self._warn_inline()
        # a rule living in a folder applies to every host in it and below, so a
        # whole generated folder needs exactly one rule and no host condition
        shared: dict[tuple[str, str], list[Host]] = {}
        individual: list[Host] = []
        for host in self.spec.real_hosts:
            ruleset = _folder_ruleset(host)
            # the root folder would catch every host on the site
            if ruleset and host.folder.strip("/"):
                shared.setdefault((ruleset, host.folder), []).append(host)
            else:
                individual.append(host)
        # ... but only when no agent host in its reach needs another datasource:
        # the rule sits first in the folder and datasource_programs takes the first match
        mixed = {
            (ruleset, folder)
            for ruleset, folder in shared
            if ruleset == "datasource_programs"
            and any(
                not host.is_snmp
                and _folder_ruleset(host) != ruleset
                and f"{host.folder.rstrip('/')}/".startswith(f"{folder.rstrip('/')}/")
                for host in self.spec.real_hosts
            )
        }
        for ruleset, folder in mixed:
            # one left by an earlier run is outdated, not a conflict: it would shadow the host rules
            marker = f"cmk-up:folder:{folder}:{ruleset}"
            if stale := self.rules_by_marker(ruleset).get(marker, []):
                self._delete_markers(ruleset, marker, list(stale))
                self.record("rule", f"{ruleset}:{folder}", "updated", "stale folder rule deleted")
            individual.extend(shared.pop((ruleset, folder)))
        for (ruleset, folder), hosts in shared.items():
            self._folder_rule(ruleset, folder, len(hosts))
        for idx, host in enumerate(individual, 1):
            self.step(f"agent data rule for '{host.name}' ({idx} of {len(individual)})")
            self._host_rules(host)

    def _warn_inline(self) -> None:
        inline = [
            host
            for host in self.spec.real_hosts
            if host.agent_services
            and not host.is_custom
            and not host.is_snmp
            and not host.agent_dump
            and host.transport != "dump"
        ]
        if len(inline) > INLINE_WARN_THRESHOLD:
            self.log.warning(
                f"{len(inline)} hosts use transport 'inline', which needs one rule each "
                f"- 'transport: dump' gets by with one rule per folder (needs sudo)"
            )

    def _folder_rule(self, ruleset: str, folder: str, count: int) -> None:
        value: object = True if ruleset == "usewalk_hosts" else DUMP_COMMAND
        marker = f"cmk-up:folder:{folder}:{ruleset}"
        ident = f"{ruleset}:{folder}"
        action = self._clear_markers(ruleset, marker, ident)
        if action == "skipped":
            self._record_skipped(ruleset, marker, ident, folder, [value])
            return
        self._create_rule(ruleset, folder, marker, {}, repr(value))
        self.record("rule", ident, action, f"{count} hosts")

    def _host_rules(self, host: Host) -> None:
        # passive services are custom checks with freshness whatever the transport
        custom = host.services if host.is_custom else [s for s in host.services if s.passive]
        if custom:
            self._ensure_rules(
                "custom_checks",
                host,
                "custom",
                [(svc.name, custom_check_value(svc, self.spec.seed)) for svc in custom],
            )
        if host.is_snmp:
            self._ensure_rules("usewalk_hosts", host, "usewalk", [("", True)])
        elif host.is_custom:
            pass
        elif _folder_ruleset(host) == "datasource_programs":
            self._ensure_rules("datasource_programs", host, "datasource", [("", DUMP_COMMAND)])
        elif host.agent_services:
            self._ensure_rules(
                "datasource_programs",
                host,
                "datasource",
                [("", agent_command(host.agent_services, self.spec.seed))],
            )

    def apply_rules(self) -> None:
        """The playbook's own `rules:` list - a verbatim escape hatch."""
        known = {"id", "ruleset", "value", "value_raw", "folder", "conditions"}
        for idx, given in enumerate(self.spec.rules):
            where = f"rule #{idx + 1}"
            self.step(f"{where} of {len(self.spec.rules)}")
            raw = _as_dict(given, where)
            _reject_unknown(raw, known, where)
            ruleset = raw.get("ruleset")
            if not ruleset:
                raise PlaybookError(f"{where}: 'ruleset' is required")
            if ("value" in raw) == ("value_raw" in raw):
                raise PlaybookError(
                    f"{where}: give exactly one of 'value' (repr'd for you) or "
                    f"'value_raw' (passed verbatim)"
                )
            ident = str(raw.get("id", idx + 1))
            marker = f"cmk-up:rule:{ident}"
            label = f"{ruleset}:{ident}"
            action = self._clear_markers(ruleset, marker, label)
            if action == "skipped":
                self.record("rule", label, "skipped")
                continue
            note = self._create_rule(
                str(ruleset),
                str(raw.get("folder", "/")),
                marker,
                _as_dict(raw.get("conditions"), f"{where} conditions"),
                str(raw["value_raw"])
                if raw.get("value_raw") is not None
                else repr(raw.get("value")),
                gui=True,
            )
            self.record("rule", label, action, note)

    @property
    def gets_login_via_get(self) -> bool:
        """A development site, unless the playbook decides the setting itself."""
        return (
            self.spec.preset == "development"
            and SETTINGS.privileged
            and LOGIN_VIA_GET not in self.spec.global_settings
        )

    def enable_login_via_get(self) -> None:
        """The outcome's login links log in through GET (werk 14261), on a site created now
        or found: only where the GUI's global.mk does not have the setting yet. Kept on
        revert, as the admin's language; a playbook value overwrites it (_merge_settings)."""
        if not self.gets_login_via_get:
            return
        try:
            current = parse_mk(self.shell.read(GUI_GLOBAL_MK) or "", GUI_GLOBAL_MK)
        except ValueError as exc:
            raise CmkUpError(f"cannot parse the site's {GUI_GLOBAL_MK}: {exc}") from exc
        if LOGIN_VIA_GET in current:
            self.record(
                "global setting", LOGIN_VIA_GET, "kept", f"already {current[LOGIN_VIA_GET]}"
            )
            return
        self.shell.add(GUI_GLOBAL_MK, mk_text({**current, LOGIN_VIA_GET: True}).encode("utf-8"))
        self.shell.flush()
        self.record("global setting", LOGIN_VIA_GET, "set", "for the login links")

    def apply_global_settings(self) -> None:
        """Merge each setting into the global.mk of its config domain (core or GUI).

        There is no REST endpoint taking stored values (see the finding), so the files are
        edited directly - read, merge, write back, never truncated: they hold every global
        setting the site has. The site says which domain owns a variable. Written at once:
        the rules of the same phase may pick from what a GUI setting defines.
        """
        if not self.spec.global_settings:
            return
        self.log.complain("global_settings")
        routes = self.setting_files()
        for path in sorted(set(routes.values())):
            self._merge_settings(path, {k: v for k, v in routes.items() if v == path})
        self.shell.flush()
        if GUI_GLOBAL_MK in routes.values():
            self._check_gui_settings([k for k, v in routes.items() if v == GUI_GLOBAL_MK])

    def setting_files(self) -> dict[str, str]:
        """Each global setting's file, asked from the site once per run (a dry run asks none).

        An unknown variable or one of a domain without a file here is an error."""
        names = sorted(self.spec.global_settings)
        if self.opts.dry_run:
            return dict.fromkeys(names, DRY_SETTING_FILE)
        if not self.setting_domains.keys() >= set(names):
            program = shlex.quote(_SETTING_DOMAINS_PROGRAM)
            out = self.shell.run(
                f"python3 -c {program} {shlex.join(names)}",
                what=f"asking site '{self.spec.name}' for the config domains of its settings",
            )
            self.setting_domains.update(json.loads(out.strip().splitlines()[-1]))
        domains = {name: self.setting_domains.get(name) for name in names}
        if unknown := sorted(name for name, domain in domains.items() if domain is None):
            raise PlaybookError(
                f"site '{self.spec.name}' ({self.version}) knows no global "
                f"setting {', '.join(unknown)}"
            )
        if other := sorted(f"{n} ({d})" for n, d in domains.items() if d not in SETTING_FILES):
            raise PlaybookError(
                f"site '{self.spec.name}': cmk-up writes core and GUI settings only, not "
                f"{', '.join(other)}"
            )
        return {name: SETTING_FILES[str(domain)] for name, domain in domains.items()}

    def _merge_settings(self, path: str, routes: dict[str, str]) -> None:
        try:
            current = parse_mk(self.shell.read(path) or "", path)
        except ValueError as exc:
            raise CmkUpError(f"cannot parse the site's {path}: {exc}") from exc
        merged = {
            key: merged_setting(
                current.get(key, MISSING),
                self.spec.global_settings[key],
                # cmk-up's own value from an earlier run gives way without a conflict
                "overwrite" if key == LOGIN_VIA_GET else self.spec.on_conflict,
            )
            for key in sorted(routes)
        }
        if clash := [key for key, (_v, action, _n) in merged.items() if action == "conflict"]:
            raise ConflictError(conflict_hint(self.spec, f"global setting {', '.join(clash)}"))
        changed = {key: value for key, (value, action, _n) in merged.items() if action != "skipped"}
        for key, (_value, action, note) in merged.items():
            self.record("global setting", key, action, note)
            if key in changed and self.setup is not None:
                self.setup.note_setting(self.spec.name, path, key, current.get(key, MISSING))
        if changed:
            self.shell.add(path, mk_text({**current, **changed}).encode("utf-8"))

    def _check_gui_settings(self, names: list[str]) -> None:
        """The GUI reads its global.mk per request: the internal API (3.0) must see ours."""
        if self.opts.dry_run:
            return
        base = self.spec.url.rstrip("/").rsplit("/", 1)[0] + "/internal"
        for name in names:
            resp = self.api.request_url("GET", f"{base}/objects/global_setting/{name}", name)
            if resp.status_code == HTTPStatus.NOT_FOUND:
                return  # no internal endpoint on this version
            if resp.status_code != HTTPStatus.OK or resp.json().get("origin") != "global":
                self.log.warning(f"site '{self.spec.name}': the GUI does not see {name} yet")

    def stage_files(self) -> None:
        for host in self.spec.real_hosts:
            if host.snmp_walk or host.agent_dump:
                self.log.complain("dumps")
            if host.snmp_walk:
                self.shell.add(f"{WALK_DIR}/{host.name}", _dump_bytes(host.snmp_walk))
                self.record("walk", host.name, "staged")
            elif host.agent_dump:
                self.shell.add(f"{DUMP_DIR}/{host.name}", _dump_bytes(host.agent_dump))
                self.record("dump", host.name, "staged")
            elif host.agent_services and host.transport == "dump":
                services = host.agent_services
                computed = needs_program(services)
                text = (
                    f"#!/bin/sh\n{local_program(services, self.spec.seed)}\n"
                    if computed
                    else "\n".join(local_section(services)) + "\n"
                )
                self.shell.add(f"{DUMP_DIR}/{host.name}", text.encode("utf-8"), executable=computed)
                self.record("dump", host.name, "staged", "executable" if computed else "")
        if self.spec.shadow_hosts:
            entries = {host.name: _shadow_entry(host) for host in self.spec.shadow_hosts}
            body = f"# Written by cmk-up\nshadow_hosts.update({entries!r})\n"
            self.shell.add(SHADOW_MK, body.encode("utf-8"))
            for host in self.spec.shadow_hosts:
                self.record("shadow", host.name, "staged", f"{len(host.services)} services")
            if self.setup is not None:
                self.setup.note_file(self.spec.name, SHADOW_MK)
        self.shell.flush()

    def shadow_states(self) -> None:
        """Load the shadow objects into the core and push their declared states, cmcdump's way."""
        hosts = self.spec.shadow_hosts
        if not hosts:
            return
        self.step("shadow objects")
        self.log.complain("shadow")
        self.shell.run("cmk -O")  # only the core reload picks the new config file up
        now = int(time.time())
        commands = []
        for host in hosts:
            commands.append(
                _shadow_command(
                    "UPDATE_SHADOW_HOST_STATE", host.name, ShadowState("0", "shadow host"), now
                )
            )
            for svc in host.services:
                perf = "" if svc.perfdata == "-" else svc.perfdata
                commands.append(
                    _shadow_command(
                        "UPDATE_SHADOW_SERVICE_STATE",
                        f"{host.name};{svc.name}",
                        ShadowState(svc.state, svc.summary, svc.details, perf),
                        now,
                    )
                )
        script = "".join(f"printf '%s\\n' {shlex.quote(cmd)} | lq\n" for cmd in commands)
        self.shell.run("bash -s", feed=script)
        for host in hosts:
            self.record("shadow", host.name, "pushed", f"{len(host.services)} service states")

    # -- activation / discovery --------------------------------------------

    def _follow(self, resp: requests.Response, what: str, timeout: int) -> None:
        """Poll a wait-for-completion redirect until it answers 204.

        The endpoint keeps answering 3xx for as long as the job runs, so the
        redirect must be re-requested by hand - letting requests follow it
        automatically just exhausts its redirect budget.
        """
        self.step(f"waiting for {what}")
        location = resp.headers.get("Location")
        if not location:
            return
        url = urllib.parse.urljoin(self.spec.url, location)
        deadline = time.time() + timeout
        while True:
            if (left := deadline - time.time()) < 0:
                raise CmkUpError(f"{what}: timed out after {timeout}s")
            poll = self.api.request_url("GET", url, what, allow_redirects=False)
            # astrein: disable=http-status-literal
            if poll.status_code in (200, 204):
                return
            if (
                not HTTPStatus.MULTIPLE_CHOICES <= poll.status_code < HTTPStatus.BAD_REQUEST
            ):  # a redirect
                self.api.expect(poll, what, 200, 204)
            self.step(f"waiting for {what} ({int(left)}s left)")
            time.sleep(0.5)

    def activate(self, timeout: int) -> bool:
        self.step("activating changes")
        by_hand = self._pending() and (
            self.demo.gui(self.spec, self.edition, "activation", self.spec.name, {}) == GUI_DONE
        )
        # REST cannot activate while the GUI's run holds the lock: past --demo-wait, wait it out
        if (
            by_hand
            and self._wait_activations(min(timeout, SETTINGS.demo_wait))
            and self._wait_activations(timeout)
        ):
            raise SiteError(
                f"site '{self.spec.name}': the activation started in the GUI still runs after "
                f"{timeout}s"
            )
        resp = self.api.request(
            "POST",
            "/domain-types/activation_run/actions/activate-changes/invoke",
            payload={
                "redirect": True,
                "sites": [self.spec.name, *self.spec.remotes],
                "force_foreign_changes": bool(self.opts.foreign_changes),
            },
            headers={"If-Match": "*"},
            allow_redirects=False,
        )
        if resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
            (self.log.good if by_hand else self.log.debug)(
                "changes activated in the GUI" if by_hand else "no pending changes"
            )
            if by_hand:
                self.activated_at = int(time.time())
            return by_hand
        # astrein: disable=http-status-literal
        if not self.opts.foreign_changes and resp.status_code in (401, 403, 409):
            raise SiteError(
                f"site '{self.spec.name}': activation refused ({resp.status_code}) - other users "
                "have pending changes; activate or discard them, or allow --foreign-changes"
            )
        # astrein: disable=http-status-literal
        if resp.status_code in (302, 303):
            self._follow(resp, "activate changes", timeout)
            self._check_activation(resp.headers.get("Location", ""))
        else:
            self.api.expect(resp, "activate changes", 200, 204)
        self.log.good("changes activated")
        self.activated_at = int(time.time())
        return True

    def _pending(self) -> bool:
        """Whether there are changes to activate (the GUI's button needs some)."""
        if not self.demo.wants(self.spec.name, "activation"):
            return False
        resp = self.api.request("GET", "/domain-types/activation_run/collections/pending_changes")
        return resp.status_code == HTTPStatus.OK and bool(resp.json().get("value"))

    def _wait_activations(self, timeout: float) -> bool:
        """Until no activation runs (the one the GUI started), `timeout` seconds at most;
        whether one still runs."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            resp = self.api.request("GET", "/domain-types/activation_run/collections/running")
            if resp.status_code != HTTPStatus.OK or not running_activations(resp.json()):
                return False
            self.step(
                f"waiting for the activation started in the GUI ({int(deadline - time.time())}s left)"
            )
            time.sleep(1)
        return True

    def _check_activation(self, location: str) -> None:
        """A finished run can still hold a site whose sync failed: say so now, with Checkmk's
        reason, not later as a remote that lacks a host."""
        if self.api.dry_run or not (
            found := re.search(r"/objects/activation_run/([^/]+)", location)
        ):
            return
        self.log.complain("activation_result")
        resp = self.api.request("GET", f"/objects/activation_run/{found[1]}")
        self.api.expect(resp, "activation result", 200)
        sites = resp.json().get("extensions", {}).get("status_per_site", [])
        why = {
            s.get("site", "?"): f"{s.get('status_text', '')} {s.get('status_details', '')}"
            for s in sites
        }
        for site in [s.get("site", "?") for s in sites if s.get("state") == "warning"]:
            self.log.warning(f"activation on '{site}': {why[site].strip()}")
        if failed := [s.get("site", "?") for s in sites if s.get("state") == "error"]:
            raise SiteError(
                "activation failed on "
                + "; ".join(f"'{site}': {why[site].strip()}" for site in failed)
                + " - the site keeps its old configuration"
            )

    def discover(self, host: Host, timeout: int) -> None:
        gui = self.demo.gui(
            self.spec, self.edition, "discovery", host.name, {"folder": host.folder}
        )
        if gui == GUI_DONE and not self.api.dry_run:
            # one the GUI started: no longer than --demo-wait, as for its activation
            self._wait_discovery(host, min(timeout, SETTINGS.demo_wait))
            if self._undecided(host):
                self._wait_discovery(host, timeout)  # REST cannot start while it runs
                gui = "the GUI left services undecided, done via REST"
        if gui != GUI_DONE:
            resp = self.api.request(
                "POST",
                "/domain-types/service_discovery_run/actions/start/invoke",
                payload={"host_name": host.name, "mode": "tabula_rasa"},
                allow_redirects=False,
            )
            # astrein: disable=http-status-literal
            if resp.status_code in (302, 303):
                self._follow(resp, f"discovery of '{host.name}'", timeout)
            else:
                self.api.expect(resp, f"discovery of '{host.name}'", 200)
            if not self.api.dry_run:  # nothing started, so nothing to wait for on the site
                self._wait_discovery(host, timeout)
        self.record("discovery", host.name, "done", gui or "")

    def _undecided(self, host: Host) -> bool:
        """Whether services of `host` still wait for a decision: the GUI's "Accept all" did
        not take (clicked while the scan still ran)."""
        resp = self.api.request("GET", f"/objects/service_discovery/{host.name}")
        table = (
            resp.json().get("extensions", {}).get("check_table", {})
            if resp.status_code == HTTPStatus.OK
            else {}
        )
        return any(entry.get("value") == "undecided" for entry in table.values())

    def _wait_discovery(self, host: Host, timeout: float) -> None:
        """Until the discovery job of `host` is through, `timeout` seconds at most."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = self.api.request("GET", f"/objects/service_discovery_run/{host.name}")
            if status.status_code != HTTPStatus.OK:
                break
            state = status.json().get("extensions", {}).get("state")
            if state in (None, "finished"):
                break
            if state == "exception":
                raise CmkUpError(f"discovery of '{host.name}' failed: {_body(status)}")
            left = int(deadline - time.time())
            self.step(f"waiting for the discovery of '{host.name}': {state} ({left}s left)")
            time.sleep(2)

    def discover_all(self, timeout: int) -> None:
        targets = self.spec.discovered
        if len(targets) < BULK_THRESHOLD:
            for host in targets:
                self.discover(host, timeout)
        else:
            self.bulk_discover([host.name for host in targets], timeout)
        for host in self.spec.clusters:  # after the nodes it takes its services from
            self.discover(host, timeout)

    def bulk_discover(self, names: list[str], timeout: int) -> None:
        resp = self.api.request(
            "POST",
            "/domain-types/discovery_run/actions/bulk-discovery-start/invoke",
            payload={
                "hostnames": names,
                # every option defaults to false, so without this the run would
                # find services and then monitor none of them
                "options": {
                    "monitor_undecided_services": True,
                    "update_host_labels": True,
                },
                "do_full_scan": True,
                "bulk_size": 10,
                "ignore_errors": True,
            },
            allow_redirects=False,
        )
        # astrein: disable=http-status-literal
        if resp.status_code not in (200, 302, 303):
            self.api.expect(resp, "bulk discovery", 200, 303)

        job_id = (resp.headers.get("Location") or "").rstrip("/").rsplit("/", 1)[-1]
        if not job_id:
            with suppress(Exception):
                job_id = str(resp.json().get("id", ""))

        deadline = time.time() + timeout
        while job_id:
            status = self.api.request("GET", f"/objects/background_job/{job_id}")
            if status.status_code != HTTPStatus.OK:
                break
            info = _as_dict(status.json().get("extensions"), "job").get("status", {})
            state = info.get("state")
            if state in ("initialized", "running"):
                if time.time() > deadline:
                    raise CmkUpError(f"bulk discovery timed out after {timeout}s")
                left = int(deadline - time.time())
                self.step(f"waiting for the bulk discovery ({left}s left)")
                time.sleep(2)
                continue
            if state in ("exception", "stopped"):
                raise CmkUpError(f"bulk discovery {state}: {_body(status)}")
            progress = "\n".join(info.get("log_info", {}).get("JobProgressUpdate", []))
            if "Traceback (most recent call last)" in progress:
                raise CmkUpError(f"bulk discovery failed:\n{progress[-500:]}")
            break
        self.record("discovery", f"{len(names)} hosts", "done", "bulk")

    # -- BI -----------------------------------------------------------------

    def apply_bi(self) -> None:
        if not self.spec.bi_config:
            return
        _reject_unknown(self.spec.bi_config, {"packs", "rules", "aggregations"}, "bi_config")
        for section, domain in (
            ("packs", "bi_pack"),
            ("rules", "bi_rule"),
            ("aggregations", "bi_aggregation"),
        ):
            entries = _as_dict(self.spec.bi_config.get(section), f"bi_config {section}")
            for ident, raw in entries.items():
                body = dict(_as_dict(raw, f"bi_config {section} '{ident}'"))
                path = f"/objects/{domain}/{ident}"
                pack = {"pack": str(body.get("pack_id", ident))}
                # BI is the one domain where POST-on-existing and PUT-on-missing
                # both answer 404, so the probe is mandatory
                probe = self.api.request("GET", path)
                self.log.complain("bi_probe")
                if probe.status_code == HTTPStatus.OK:
                    mode = self.spec.on_conflict
                    if mode == "fail":
                        raise ConflictError(conflict_hint(self.spec, f"{domain} '{ident}'"))
                    if mode == "skip":
                        self.record(domain, ident, "skipped", **pack)
                        continue
                    # merge, so a playbook can touch one field of an object the
                    # site ships without restating the whole thing
                    if domain == "bi_pack":
                        self.log.complain("bi_shapes")
                    merged = _deep_merge(_bi_body(probe.json()), body)
                    resp = self.api.request("PUT", path, payload=merged, headers={"If-Match": "*"})
                    self.api.expect(resp, f"update {domain} '{ident}'", 200)
                    self.record(domain, ident, "updated", "merged", **pack)
                else:
                    if domain != "bi_pack":
                        body.setdefault("id", ident)
                    self.record(
                        domain, ident, "created", self._create_bi(domain, ident, body), **pack
                    )

    def _create_bi(self, domain: str, ident: str, body: dict[str, Any]) -> str:
        """A new BI object, the GUI first with --demo (it types the skeleton, REST puts the
        whole body on it); the row note."""
        path = f"/objects/{domain}/{ident}"
        gui = self.demo.gui(self.spec, self.edition, domain, ident, body)
        if gui == GUI_DONE and self.api.request("GET", path).status_code == HTTPStatus.OK:
            resp = self.api.request("PUT", path, payload=body, headers={"If-Match": "*"})
            self.api.expect(resp, f"complete {domain} '{ident}'", 200)
            return GUI_DONE
        resp = self.api.request("POST", path, payload=body)
        self.api.expect(resp, f"create {domain} '{ident}'", 200)
        return "the GUI made nothing, done via REST" if gui == GUI_DONE else gui or ""

    # -- actions ------------------------------------------------------------

    def _configured_functions(self) -> dict[str, str]:
        """rule id -> aggregation function type, as configured in this phase."""
        rules = _as_dict(self.spec.bi_config.get("rules"), "bi_config rules")
        found = {}
        for rule_id, raw in rules.items():
            function = _as_dict(raw, f"bi rule '{rule_id}'").get("aggregation_function")
            if isinstance(function, dict) and function.get("type"):
                found[rule_id] = str(function["type"])
        return found

    def action_bi_state(self) -> None:
        """Report the state of the site's BI aggregations.

        `aggregation_state` never compiles anything - it builds a
        BIManager(run_compile_check=False) and answers 503 until the
        `compile_bi_aggregations` cron job has run (every 60s). That same
        compilation is what freezes an aggregation, so polling here is
        simultaneously the wait for the freeze.
        """
        deadline = time.time() + self.spec.verify_timeout
        payload: dict[str, Any] = {}

        while True:
            try:
                resp = self.api.request(
                    "GET", "/domain-types/bi_aggregation/actions/aggregation_state/invoke"
                )
                if resp.status_code == HTTPStatus.OK:
                    payload = _as_dict(resp.json().get("aggregations"), "aggregation state")
                    if payload:
                        break
                elif resp.status_code != HTTPStatus.SERVICE_UNAVAILABLE:
                    self.api.expect(resp, "BI aggregation state", 200, 503)
                else:
                    self.log.complain("bi_compile")
            except SiteError as exc:
                # apache is restarted by activate-changes; a dropped connection
                # here is a reason to retry, not to fail the run
                self.log.debug(f"retrying: {exc}")

            if time.time() > deadline:
                self.log.warning(
                    f"no BI aggregation state after {self.spec.verify_timeout}s "
                    f"- the compile cron runs every 60s"
                )
                break
            self.step(f"waiting for the BI aggregation state ({int(deadline - time.time())}s left)")
            time.sleep(5)

        self.log.debug(f"aggregation_state: {json.dumps(payload)[:2000]}")

        for rule_id, function in sorted(self._configured_functions().items()):
            self.record("bi function", rule_id, function, "as configured")

        titles = _branch_titles(self.spec.bi_config)
        reported = sorted(key for key in payload if key in titles) or sorted(payload)
        if not reported:
            self.record("bi state", "-", "failed", "no aggregation reported by the site")
            return

        for key in reported:
            state = _aggr_state(payload[key])
            label = "unknown" if state is None else STATE_NAME.get(state, str(state))
            self.record("bi state", key, label)

    # -- runtime state: acknowledgements, downtimes, comments ----------------

    def marked(self) -> list[tuple[Host, Service | None, Marks]]:
        """Every host and service with MARK_KEYS, the host first."""
        return [
            (host, svc, marks)
            for host in self.spec.hosts
            for svc, marks in [(None, host.marks), *((svc, svc.marks) for svc in host.services)]
            if marks
        ]

    def apply_marks(self, marked: list[tuple[Host, Service | None, Marks]]) -> None:
        """What an operator would do: acknowledge (once there is a problem to acknowledge),
        a downtime from now on, comments. A refusal is a failed row, not the end of the run;
        what a kept site has already is not set twice."""
        self.step(f"setting acknowledgements, downtimes and comments ({len(marked)})")
        if any(marks.acked for _, _, marks in marked):
            self._wait_for_problems(marked)
        states = {} if self.opts.dry_run else self.mark_states(marked) or {}
        now = time.time()
        for host, svc, marks in marked:
            kind = "service" if svc else "host"
            ident = f"{host.name}/{svc.name}" if svc else host.name
            where = {"host_name": host.name, **({"service_description": svc.name} if svc else {})}
            got = states.get((host.name, svc.name if svc else ""), {})
            texts = {str(entry[-1]) for entry in got.get("comments_with_info") or []}
            if marks.acked:
                body = {"acknowledge_type": kind, **where, "comment": marks.acked, "notify": False}
                self._mark(
                    "acknowledgement",
                    ident,
                    f"acknowledge/collections/{kind}",
                    body,
                    already=bool(got.get("acknowledged")),
                )
            if marks.downtime:
                minutes, comment = marks.downtime
                body = {
                    "downtime_type": kind,
                    "host_name": host.name,
                    **({"service_descriptions": [svc.name]} if svc else {}),
                    "start_time": iso_utc(now),
                    "end_time": iso_utc(now + 60 * minutes),
                    "comment": comment,
                }
                self._mark(
                    "downtime",
                    ident,
                    f"downtime/collections/{kind}",
                    body,
                    already=bool(got.get("scheduled_downtime_depth")),
                )
            for text in marks.comments:
                body = {"comment_type": kind, **where, "comment": text, "persistent": False}
                self._mark(
                    "comment", ident, f"comment/collections/{kind}", body, already=text in texts
                )

    def _mark(
        self, kind: str, ident: str, path: str, body: dict[str, Any], *, already: bool
    ) -> None:
        if already:
            self.record(kind, ident, "skipped", "already correct")
            return
        resp = self.api.request("POST", f"/domain-types/{path}", payload=body)
        if resp.status_code not in (HTTPStatus.OK, HTTPStatus.NO_CONTENT):
            self.record(kind, ident, "failed", f"HTTP {resp.status_code}: {answer_text(resp)}")
            return
        if self.setup is not None:
            self.setup.marks.append((self.spec.name, kind, body))
        self.record(kind, ident, "set")

    def _wait_for_problems(self, marked: list[tuple[Host, Service | None, Marks]]) -> None:
        """Until every host and service to acknowledge has been checked: Checkmk refuses to
        acknowledge what has no problem, and a pending one has none yet. One the core does
        not have at all (an existing host with other agent data, say) only gets
        VERIFY_MISSING_GRACE."""
        if self.opts.dry_run:
            return
        wanted = [(host.name, svc.name if svc else "") for host, svc, m in marked if m.acked]
        self.force_checks([key for key in wanted if key[1]])
        self.demo.caption(self.spec, self.edition, "Waiting for the first check results")
        start = time.time()
        while True:
            states = self.mark_states(marked) or {}
            missing = [key for key in wanted if key not in states]
            waiting = [key for key in wanted if not states.get(key, {}).get("has_been_checked")]
            only_missing = waiting == missing and time.time() - start > VERIFY_MISSING_GRACE
            if not waiting or only_missing or time.time() - start > self.spec.verify_timeout:
                if missing:
                    names = ", ".join("/".join(filter(None, key)) for key in missing)
                    self.log.warning(f"not in the core, nothing to acknowledge: {names}")
                return
            shown = ", ".join("/".join(filter(None, key)) for key in waiting[:3])
            self.step(f"waiting for {len(waiting)} check result(s) to acknowledge: {shown}")
            time.sleep(VERIFY_POLL)

    def mark_states(
        self, marked: list[tuple[Host, Service | None, Marks]]
    ) -> dict[tuple[str, str], dict[str, Any]] | None:
        """(host, service or "") -> the core's state, acknowledgement, downtime depth and
        comments of the marked hosts and their services; None when the site did not answer."""
        names = sorted({host.name for host, _, _ in marked})
        columns = ["state", "has_been_checked", "acknowledged", "scheduled_downtime_depth"]
        rows = {
            table: self._live_rows(
                table,
                {"op": "or", "expr": [{"op": "=", "left": left, "right": n} for n in names]},
                [*keys, *columns, "comments", "comments_with_info"],
            )
            for table, left, keys in (
                ("host", "name", ["name"]),
                ("service", "host_name", ["host_name", "description"]),
            )
        }
        hosts, services = rows["host"], rows["service"]
        return (
            None
            if hosts is None or services is None
            else {(row["name"], ""): row for row in hosts}
            | {(row["host_name"], row["description"]): row for row in services}
        )

    def _live_rows(
        self, table: str, query: dict[str, Any], columns: list[str]
    ) -> list[dict[str, Any]] | None:
        try:
            resp = self.api.request(
                "POST",
                f"/domain-types/{table}/collections/all",
                payload={"query": query, "columns": columns},
                read=True,
            )
        except SiteError as exc:
            self.log.debug(f"{table} query: {exc}")
            return None
        if resp.status_code != HTTPStatus.OK:
            return None
        return [entry.get("extensions", {}) for entry in resp.json().get("value", [])]

    def verify_marks(self) -> list[str]:
        if not (marked := self.marked()):
            return []
        states = self.mark_states(marked) or {}
        failures: list[str] = []
        for host, svc, marks in marked:
            what = f"service {host.name}/{svc.name}" if svc else f"host {host.name}"
            if (got := states.get((host.name, svc.name if svc else ""))) is None:
                self._fail(what, "not in livestatus", failures)
                continue
            comments = len(got.get("comments") or [])  # an acknowledgement brings its own
            if wrong := [
                *(["not acknowledged"] * bool(marks.acked and not got.get("acknowledged"))),
                *(
                    ["not in a downtime"]
                    * bool(marks.downtime and not got.get("scheduled_downtime_depth"))
                ),
                *([f"{comments} comment(s)"] * (comments < len(marks.comments))),
            ]:
                self._fail(what, ", ".join(wrong), failures)
        self._tally("acknowledgements, downtimes and comments", len(marked), len(failures))
        return failures

    def run_actions(self) -> None:
        for name in self.phase.actions:
            if self.opts.dry_run:
                self.log.dry(f"action {name}")
                continue
            self.log.head(f"action '{name}' on site '{self.spec.name}'")
            getattr(self, f"action_{name}")()

    # -- verification -------------------------------------------------------

    # -- verification -------------------------------------------------------
    #
    # Everything the playbook declares is read back, not just services. Only
    # the keys that exist purely to drive the run - url, user, secret, seed,
    # on_conflict, transport, timeouts - have nothing to check.

    def verify_relations(self) -> list[str]:
        """What the core got: the relations custom variable of both ends of every claim.

        Polled: right after an activation the core may still answer with the old config.
        """
        claims = relation_claims(self.spec.hosts)
        if not claims:
            return []
        hosts = sorted({host for claim in claims for host in (claim.board, claim.os)})
        deadline = time.time() + VERIFY_RELATIONS_WAIT
        while True:
            held = self._relations_held(hosts)
            wrong = [c for c in claims if _relation_held(held, c) != (c.expect == "stored")]
            if not wrong or time.time() > deadline:
                break
            self.step(f"waiting for {len(wrong)} relation(s) to reach the core")
            time.sleep(VERIFY_POLL)
        failures: list[str] = []
        for claim in wrong:
            note = (
                "not in the core"
                if claim.expect == "stored"
                else ("stored, although a refusal was expected")
            )
            self._fail(f"relation {claim.ident}", note, failures)
        self._tally("relations", len(claims), len(failures))
        return failures

    def _relations_held(self, hosts: list[str]) -> dict[str, list[dict[str, Any]]]:
        """The relations custom variable (CORE_RELATIONS) of each of `hosts`, as the core
        has it."""
        resp = self.api.request(
            "POST",
            "/domain-types/host/collections/all",
            payload={
                "columns": ["name", "custom_variables"],
                "query": {
                    "op": "or",
                    "expr": [{"op": "=", "left": "name", "right": name} for name in hosts],
                },
            },
            read=True,
        )
        self.api.expect(resp, "verify relations", 200)
        return {
            entry["extensions"]["name"]: json.loads(
                core_relations(entry["extensions"].get("custom_variables", {})) or "[]"
            )
            for entry in resp.json().get("value", [])
        }

    def _fail(self, what: str, note: str, failures: list[str]) -> None:
        failures.append(f"{what}: {note}")
        self.record("verify", what, "failed", note)

    def _tally(self, kind: str, total: int, failed: int, note: str = "") -> None:
        self.record(
            "verify", f"{kind} {total - failed} of {total}", "ok" if not failed else "failed", note
        )

    def services_of(self, host_names: list[str]) -> dict[tuple[str, str], dict[str, Any]] | None:
        """Every service of the given hosts, in as few requests as possible; None when the
        site did not answer."""
        found: dict[tuple[str, str], dict[str, Any]] = {}
        for start in range(0, len(host_names), 200):
            chunk = host_names[start : start + 200]
            query: dict[str, Any] = {
                "op": "or",
                "expr": [{"op": "=", "left": "host_name", "right": name} for name in chunk],
            }
            try:
                resp = self.api.request(
                    "POST",
                    "/domain-types/service/collections/all",
                    payload={
                        "query": query,
                        "columns": [
                            "host_name",
                            "description",
                            "state",
                            "plugin_output",
                            "has_been_checked",
                            "last_check",
                            "check_command",
                            "check_type",
                            "cached_at",
                            "cache_interval",
                        ],
                    },
                    read=True,
                )
            except SiteError as exc:
                self.log.debug(f"service query: {exc}")
                return None
            if resp.status_code != HTTPStatus.OK:
                self.log.debug(f"service query: HTTP {resp.status_code}")
                return None
            for entry in resp.json().get("value", []):
                ext = entry.get("extensions", {})
                found[(ext.get("host_name"), ext.get("description"))] = {
                    "state": ext.get("state"),
                    "output": ext.get("plugin_output") or "",
                    # livestatus answers 0/1, not a bool
                    "checked": bool(ext.get("has_been_checked")),
                    "last_check": ext.get("last_check") or 0,
                    "command": ext.get("check_command") or "",
                    # 0 active, 1 passive, 2 shadow (CmcService.cc); cached_at 0 = not cached
                    "check_type": ext.get("check_type"),
                    "cached_at": ext.get("cached_at") or 0,
                    "cache_interval": ext.get("cache_interval") or 0,
                }
        return found

    def _cache_note(self, svc: Service, info: dict[str, Any]) -> str:
        """What is wrong with this service's cache state, or "" if nothing is.

        The two forms are checked for opposite things: the header form has to
        reach the core, the line form has to stay invisible to it - that is
        the whole point of being able to declare either.
        """
        if svc.cached_line:
            return _line_cache_note(info)
        if self.edition in NAGIOS_EDITIONS:
            # NebService.h hardcodes cached_at to 0 - Nagios has no slot for it
            self.log.debug(f"service '{svc.name}': raw edition, cached_at is always 0")
            return ""
        if not info.get("cached_at"):
            return "cached_at unset, expected cached agent data"
        if info.get("cache_interval") != svc.cached:
            return f"cache_interval {info.get('cache_interval')}, expected {svc.cached}"
        return ""

    def verify_services(self, timeout: int) -> list[str]:
        """Every declared service as the core reports it, once it has been checked."""
        wanted = {(host.name, svc.name): svc for host in self.spec.hosts for svc in host.services}
        if not wanted:
            return []
        self.force_checks(
            [key for key, svc in wanted.items() if not svc.passive]
            + [(cluster.name, "Check_MK") for cluster in self.spec.clusters]
        )
        located = self._wait_until_checked(wanted, timeout)
        failures: list[str] = []
        for (host_name, svc_name), svc in sorted(wanted.items()):
            info, cluster = located[(host_name, svc_name)]
            if cluster:  # a clustered_services rule moved it: its state is the cluster's
                self.log.debug(f"service {host_name}/{svc_name}: on cluster {cluster}")
                checked = info is not None and info["checked"]
                late = f"never checked within {timeout}s (on cluster {cluster})"
                problems = iter(() if checked else (late,))
            else:
                problems = self._service_problems(
                    svc, info, timeout, shadow=self._shadow(host_name)
                )
            if (problem := next(problems, None)) is not None:
                self._fail(f"service {host_name}/{svc_name}", problem, failures)
        self._tally("services", len(wanted), len(failures))
        return failures

    def _shadow(self, host_name: str) -> bool:
        return host_name in {host.name for host in self.spec.shadow_hosts}

    def force_checks(self, services: list[tuple[str, str]]) -> None:
        """These services, and the Check_MK service that feeds each host's agent-based ones,
        checked now instead of at their next interval, through the core of the site that
        monitors the host. Best effort: without sudo verify waits. CMC knows no
        SCHEDULE_FORCED_HOST_SVC_CHECKS, only one service at a time."""
        if self.opts.dry_run or not SETTINGS.privileged:
            return
        self.log.complain("reschedule")
        now = int(time.time())
        try_ = "" if self.edition in NAGIOS_EDITIONS else ";TRY"  # CMC: an unknown item is fine
        site_of = {
            host.name: str(host.attributes.get("site") or self.spec.name)
            for host in self.spec.hosts
            if not host.shadow
        }
        forced = sorted(
            (host, svc)
            for host, svc in {*services, *((host, "Check_MK") for host, _ in services)}
            if host in site_of
        )
        for site in sorted({site_of[host] for host, _ in forced}):
            commands = [
                f"COMMAND [{now}] SCHEDULE_FORCED_SVC_CHECK;{host};{svc};{now}{try_}"
                for host, svc in forced
                if site_of[host] == site
            ]
            try:
                SudoWriter(site, self.log, dry_run=False).run(
                    "bash -s",
                    feed="".join(f"printf '%s\\n' {shlex.quote(cmd)} | lq\n" for cmd in commands),
                    what=f"forcing {len(commands)} check(s)",
                )
            except CmkUpError as exc:
                self.log.debug(f"forcing checks on '{site}': {exc}")

    def _fresh(self, svc: Service, info: dict[str, Any], *, shadow: bool) -> bool:
        """Checked since this phase's changes reached the core. Passive and shadow services
        are never scheduled: for them any result counts."""
        return info["checked"] and (
            svc.passive or shadow or info.get("last_check", 0) >= self.activated_at
        )

    def _located(
        self,
        wanted: Mapping[tuple[str, str], Service],
        found: dict[tuple[str, str], dict[str, Any]],
    ) -> dict[tuple[str, str], tuple[dict[str, Any] | None, str]]:
        """Each wanted service as the core has it and the cluster it is on ("": its own host);
        a clustered_services rule moves a node's service to the clusters the node is in."""
        return {
            (host, svc): next(
                (
                    (found[(where, svc)], "" if where == host else where)
                    for where in (host, *(c.name for c in self.spec.clusters if host in c.nodes))
                    if (where, svc) in found
                ),
                (None, ""),
            )
            for host, svc in wanted
        }

    def _wait_until_checked(
        self, wanted: Mapping[tuple[str, str], Service], timeout: int
    ) -> dict[tuple[str, str], tuple[dict[str, Any] | None, str]]:
        """The services as the core reports them, polled until all were checked since the last
        activation or time is up; one the core does not have at all is waited for briefly.
        A poll the site does not answer keeps the previous answer. The hosts of stale services
        are forced again now and then: a forced check sent while the core reloads is lost."""
        host_names = sorted({host for host, _ in wanted} | {c.name for c in self.spec.clusters})
        start = forced = time.time()
        found: dict[tuple[str, str], dict[str, Any]] = {}
        while True:
            if (answer := self.services_of(host_names)) is not None:
                found = answer
            located = self._located(wanted, found)
            missing = [key for key, (info, _) in located.items() if info is None]
            stale = [
                key
                for key, (info, cluster) in located.items()
                if info is not None
                and not (
                    info["checked"]
                    if cluster
                    else self._fresh(wanted[key], info, shadow=self._shadow(key[0]))
                )
            ]
            elapsed = time.time() - start
            if elapsed > timeout or (not stale and (not missing or elapsed > VERIFY_MISSING_GRACE)):
                return located
            waiting = ", ".join(f"{host}/{svc}" for host, svc in [*stale, *missing][:3])
            self.step(
                f"waiting for {len(stale) + len(missing)} service(s) to be checked: {waiting}"
                f" ({int(timeout - elapsed)}s left)"
            )
            if stale and time.time() - forced > VERIFY_POLL * 3:
                self.log.debug(f"still waiting for {waiting}, forcing their checks again")
                self.force_checks(
                    [
                        (cluster, "Check_MK") if cluster else key
                        for key in stale
                        if not wanted[key].passive
                        for cluster in [located[key][1]]
                    ]
                )
                forced = time.time()
            time.sleep(VERIFY_POLL)

    def _service_problems(
        self, svc: Service, info: dict[str, Any] | None, timeout: int, *, shadow: bool
    ) -> Iterator[str]:
        """What is wrong with one service, most basic first; the caller takes the first."""
        if info is None:
            yield "not discovered"
            return
        if not info["checked"]:
            yield f"never checked within {timeout}s"
        elif not self._fresh(svc, info, shadow=shadow):
            yield f"not checked again within {timeout}s since the last activation"
        if shadow and info.get("check_type") != CHECK_TYPE_SHADOW:
            yield f"check_type {info.get('check_type')}, expected 2 (shadow)"
        if svc.passive and info.get("check_type") != CHECK_TYPE_PASSIVE:
            yield f"check_type {info.get('check_type')}, expected 1 (passive)"
        if svc.cached and (note := self._cache_note(svc, info)):
            yield note
        if problem := _state_problem(svc, info):
            yield problem
        if svc.summary and svc.summary not in info["output"]:
            yield f"output {info['output']!r} lacks {svc.summary!r}"

    def verify_remotes(self) -> list[str]:
        """Every remote is connected with replication and answers through the central."""
        failures: list[str] = []
        for remote in self.spec.remotes:
            what = f"remote {remote}"
            resp = self.api.request("GET", f"/objects/site_connection/{remote}")
            if resp.status_code != HTTPStatus.OK:
                self._fail(what, "no site connection on the central", failures)
                continue
            ext = resp.json().get("extensions", {})
            if not ext.get("configuration_connection", {}).get("enable_replication"):
                self._fail(what, "connected without replication", failures)
                continue
            probe = self.api.request(
                "POST",
                "/domain-types/host/collections/all",
                payload={"sites": [remote], "columns": ["name"]},
            )
            if probe.status_code != HTTPStatus.OK:
                self._fail(what, f"livestatus via the central: HTTP {probe.status_code}", failures)
        self._tally("remotes", len(self.spec.remotes), len(failures))
        return failures

    def verify_shadow_hosts(self) -> list[str]:
        hosts = self.spec.shadow_hosts
        if not hosts:
            return []
        resp = self.api.request(
            "POST",
            "/domain-types/host/collections/all",
            payload={
                "query": {
                    "op": "or",
                    "expr": [{"op": "=", "left": "name", "right": h.name} for h in hosts],
                },
                "columns": ["name", "check_type"],
            },
        )
        found = (
            {entry["id"]: entry.get("extensions", {}) for entry in resp.json().get("value", [])}
            if resp.status_code == HTTPStatus.OK
            else {}
        )
        failures: list[str] = []
        for host in hosts:
            what = f"shadow host {host.name}"
            info = found.get(host.name)
            if info is None:
                self._fail(what, "not in livestatus (shadow hosts need the CMC)", failures)
            elif info.get("check_type") != CHECK_TYPE_SHADOW:
                self._fail(what, f"check_type {info.get('check_type')}, expected 2", failures)
        self._tally("shadow hosts", len(hosts), len(failures))
        return failures

    def verify_hosts(self) -> list[str]:
        if not self.spec.real_hosts:
            return []
        resp = self.api.request(
            "GET",
            "/domain-types/host_config/collections/all",
            params={"include_links": "false", "effective_attributes": "true"},
        )
        self.api.expect(resp, "verify hosts", 200)
        found = {entry["id"]: entry.get("extensions", {}) for entry in resp.json().get("value", [])}

        failures: list[str] = []
        for host in self.spec.real_hosts:
            what = f"host {host.name}"
            info = found.get(host.name)
            if info is None:
                self._fail(what, "not on the site", failures)
                continue
            got_folder = _folder_path(str(info.get("folder", "")))
            if got_folder != _folder_path(host.folder):
                self._fail(
                    what, f"folder {got_folder}, expected {_folder_path(host.folder)}", failures
                )
                continue
            # only the attributes cmk-up sent, compared with the effective ones: a host
            # skipped as existing has the default tag_agent without it being set
            got = info.get("effective_attributes") or info.get("attributes", {})
            if bad := _subset_mismatch(host.attributes, got):
                self._fail(what, bad, failures)
        self._tally("hosts", len(self.spec.real_hosts), len(failures))
        return failures

    def verify_contact_groups(self) -> list[str]:
        return self._verify_groups(CONTACT_GROUP, self.spec.contact_groups)

    def verify_host_groups(self) -> list[str]:
        return self._verify_groups(HOST_GROUP, self.spec.host_groups)

    def verify_host_tag_groups(self) -> list[str]:
        if not self.spec.host_tag_groups:
            return []
        failures: list[str] = []
        for ident, raw in self.spec.host_tag_groups.items():
            what = f"host tag group {ident}"
            resp = self.api.request("GET", HOST_TAG_GROUP.path(ident))
            if resp.status_code != HTTPStatus.OK:
                self._fail(what, "not on the site", failures)
                continue
            got = {tag.get("id") for tag in resp.json().get("extensions", {}).get("tags", [])}
            if lacking := [
                t["id"] for t in _tag_group_body(ident, raw)["tags"] if t["id"] not in got
            ]:
                self._fail(what, f"lacks the tag(s) {', '.join(lacking)}", failures)
        self._tally("host tag groups", len(self.spec.host_tag_groups), len(failures))
        return failures

    def _verify_groups(self, otype: ObjectType, groups: dict[str, Any]) -> list[str]:
        failures: list[str] = []
        for name, raw in groups.items():
            what = f"{otype.kind} {name}"
            alias = _group_alias(name, raw, what)
            resp = self.api.request("GET", otype.path(name))
            if resp.status_code != HTTPStatus.OK:
                self._fail(what, "not on the site", failures)
                continue
            body = resp.json()
            got = body.get("extensions", {}).get("alias") or body.get("title")
            if got != alias:
                self._fail(what, f"alias {got!r}, expected {alias!r}", failures)
        self._tally(f"{otype.kind}s", len(groups), len(failures))
        return failures

    def verify_roles(self) -> list[str]:
        failures: list[str] = []
        for role_id, given in self.spec.roles.items():
            what = f"role {role_id}"
            raw = _as_dict(given, what)
            resp = self.api.request("GET", f"/objects/user_role/{role_id}")
            if resp.status_code != HTTPStatus.OK:
                self._fail(what, "not on the site", failures)
                continue
            ext = resp.json().get("extensions", {})
            alias = str(raw.get("alias", role_id))
            if ext.get("alias") != alias:
                self._fail(what, f"alias {ext.get('alias')!r}, expected {alias!r}", failures)
                continue
            # a builtin role (enrolled with --all) is based on nothing; only a
            # declared or reported base is compared
            base = str(raw.get("base", "user"))
            if ("base" in raw or ext.get("basedon") is not None) and ext.get("basedon") != base:
                self._fail(what, f"based on {ext.get('basedon')!r}, expected {base!r}", failures)
                continue
            self.log.complain("role_permissions")
            # the site answers with the full effective permission list, so a
            # requested "no" shows up as absence rather than a value
            granted = set(ext.get("permissions", []))
            bad = [
                f"{perm} is {'granted' if perm in granted else 'not granted'}"
                for perm, value in _as_dict(raw.get("permissions"), what).items()
                if (str(value).lower() in ("yes", "true")) != (perm in granted)
            ]
            if bad:
                self._fail(what, "; ".join(bad), failures)
        self._tally("roles", len(self.spec.roles), len(failures))
        return failures

    def verify_users(self) -> list[str]:
        failures: list[str] = []
        for username, given in self.spec.users.items():
            what = f"user {username}"
            raw = _as_dict(given, what)
            resp = self.api.request("GET", f"/objects/user_config/{username}")
            if resp.status_code != HTTPStatus.OK:
                self._fail(what, "not on the site", failures)
                continue
            ext = resp.json().get("extensions", {})
            # the password is never returned, so auth_option is not comparable
            wanted: dict[str, Any] = {
                "fullname": str(raw.get("fullname", username)),
                "roles": list(raw.get("roles") or ["user"]),
                "contactgroups": list(raw.get("contactgroups") or raw.get("contact_groups") or []),
            }
            if raw.get("email"):
                wanted["contact_options"] = {"email": str(raw["email"])}
            if "disable_login" in raw:
                wanted["disable_login"] = bool(raw["disable_login"])
            wanted.update(_profile(raw, what))
            if bad := _subset_mismatch(wanted, ext):
                self._fail(what, bad, failures)
        self._tally("users", len(self.spec.users), len(failures))
        return failures

    def verify_user_profiles(self) -> list[str]:
        failures: list[str] = []
        if not self.spec.user_profile:
            return failures
        targets = self._profile_targets()
        for name, (wanted, ext) in targets.items():
            if bad := _subset_mismatch(wanted, ext):
                self._fail(f"profile of user {name}", bad, failures)
        self._tally("user profiles", len(targets), len(failures))
        return failures

    def verify_rules(self) -> list[str]:
        failures: list[str] = []
        for idx, given in enumerate(self.spec.rules):
            raw = _as_dict(given, f"rule #{idx + 1}")
            ruleset = str(raw.get("ruleset", ""))
            ident = str(raw.get("id", idx + 1))
            what = f"rule {ruleset}:{ident}"
            marker = f"cmk-up:rule:{ident}"
            # by marker (a rule this tool created) or by the site's own id (a
            # rule --enroll read off the site, verified against that site)
            entries = [
                entry
                for entry in self.rule_entries(ruleset)
                if entry.get("extensions", {}).get("properties", {}).get("description") == marker
                or str(entry.get("id")) == ident
            ]
            if not entries:
                self._fail(what, "not on the site", failures)
                continue
            if len(entries) > 1:
                self._fail(what, f"{len(entries)} rules carry this marker", failures)
                continue
            ext = entries[0].get("extensions", {})
            folder = str(raw.get("folder", "/"))
            if _folder_path(str(ext.get("folder", ""))) != _folder_path(folder):
                self._fail(what, f"folder {ext.get('folder')!r}, expected {folder!r}", failures)
                continue
            # value_raw comes back as a repr() round-trip, so compare the values
            # rather than the strings
            wanted_raw = raw.get("value_raw", repr(raw.get("value")))
            try:
                if ast.literal_eval(str(ext.get("value_raw"))) != ast.literal_eval(str(wanted_raw)):
                    self._fail(
                        what, f"value {ext.get('value_raw')}, expected {wanted_raw}", failures
                    )
            except ValueError, SyntaxError:
                if str(ext.get("value_raw")) != str(wanted_raw):
                    self._fail(what, "value differs", failures)
        self._tally("rules", len(self.spec.rules), len(failures))
        return failures

    def verify_bi(self) -> list[str]:
        failures: list[str] = []
        total = 0
        for section, domain in (
            ("packs", "bi_pack"),
            ("rules", "bi_rule"),
            ("aggregations", "bi_aggregation"),
        ):
            for ident, raw in _as_dict(
                self.spec.bi_config.get(section), f"bi_config {section}"
            ).items():
                total += 1
                what = f"{domain} {ident}"
                resp = self.api.request("GET", f"/objects/{domain}/{ident}")
                if resp.status_code != HTTPStatus.OK:
                    self._fail(what, "not on the site", failures)
                    continue
                body = resp.json()
                # rules and aggregations answer flat, packs are enveloped
                got = body.get("extensions", body) if domain == "bi_pack" else body
                wanted = {
                    key: value
                    for key, value in _as_dict(raw, what).items()
                    if not (domain == "bi_pack" and key in ("id", "pack_id"))
                }
                if bad := _subset_mismatch(wanted, got):
                    self._fail(what, bad, failures)
        if total:
            self._tally("bi objects", total, len(failures))
        return failures

    def verify_global_settings(self) -> list[str]:
        if not self.spec.global_settings:
            return []
        # only the "internal" API version exposes global settings, and only from
        # 3.0 on - on older sites there is nothing to read them back with
        base = self.spec.url.rstrip("/").rsplit("/", 1)[0] + "/internal"
        failures: list[str] = []
        # the API answers in the GUI form's shape: core settings only; --verify-only has not
        # asked the site yet, and without root it cannot
        if not self.setting_domains and SETTINGS.privileged:
            with suppress(CmkUpError):
                self.setting_files()
        core = {
            key: value
            for key, value in self.spec.global_settings.items()
            if self.setting_domains.get(key) == "check_mk"
        }
        for key, value in core.items():
            what = f"global setting {key}"
            resp = self.api.request_url("GET", f"{base}/objects/global_setting/{key}", what)
            if resp.status_code == HTTPStatus.NOT_FOUND:
                self.record("verify", "global settings", "skipped", "no REST read on this version")
                return failures
            if resp.status_code != HTTPStatus.OK:
                self._fail(what, f"HTTP {resp.status_code}", failures)
                continue
            got = resp.json().get("value")
            if bad := _subset_mismatch(value, got):
                self._fail(what, bad, failures)
        self._tally("global settings", len(core), len(failures))
        return failures

    def verify(self, timeout: int) -> list[str]:
        # rules were created since the markers were last listed
        self._marker_cache.clear()
        self._rule_cache.clear()
        return [
            *self.verify_remotes(),
            *self.verify_hosts(),
            *self.verify_relations(),
            *self.verify_shadow_hosts(),
            *self.verify_services(timeout),
            *self.verify_contact_groups(),
            *self.verify_host_groups(),
            *self._verify_groups(SERVICE_GROUP, self.spec.service_groups),
            *self._verify_groups(TIME_PERIOD, self.spec.time_periods),
            *self.verify_host_tag_groups(),
            *self.verify_roles(),
            *self.verify_users(),
            *self.verify_user_profiles(),
            *self.verify_rules(),
            *self.verify_bi(),
            *self.verify_global_settings(),
        ]

    def run(self) -> list[str]:
        self.log.head(f"site '{self.spec.name}'")
        self.preflight()
        self.decide_trial_gate()

        if self.spec.generated:
            counts = ", ".join(
                f"{section} {count}" for section, count in sorted(self.spec.generated.items())
            )
            self.log.info(f"generated (seed {self.spec.seed}): {counts}")

        if self.spec.needs_sudo and not self.opts.dry_run:
            self.log.debug("this playbook writes files into the site - sudo will be needed")

        if self.opts.verify_only:
            self.log.head(f"verifying site '{self.spec.name}'")
            return [*self.verify(self.spec.verify_timeout), *self.verify_marks()]
        if self.opts.tour_only:
            return []

        # once per site and run, before its first phase: a later one must not wipe the earlier
        folders = (
            self.setup.unpurged.pop(self.spec.name, set())
            if self.setup is not None
            else {host.folder for host in self.spec.hosts}
        )
        if self.opts.purge and folders:
            self.step("deleting the playbook's folders (--purge)")
            self.purge(folders)

        label = f"{self.spec.name}: setting the site up"
        with self.log.timed("site setup", label, gate=True):
            if not self._build():
                return []

        failures: list[str] = []
        verify = self.opts.verify and not self.opts.dry_run
        if verify:
            self.log.head(f"verifying site '{self.spec.name}'")
            self.step("reading everything back to compare (--verify)")
            with self.log.timed("verifying", f"{self.spec.name}: verifying"):
                failures = self.verify(self.spec.verify_timeout)
        # once the core knows the objects and, with --verify, has checked them
        if marked := self.marked():
            self.announce("acknowledgements, downtimes and comments", len(marked))
            self.apply_marks(marked)
            failures += self.verify_marks() if verify else []

        # after verification: BI state is only meaningful once the services
        # underneath it have actually been checked
        self.step("running the phase's actions")
        self.run_actions()
        return failures

    def _build(self) -> bool:
        """Everything up to the verification; False with --no-activate (nothing to verify)."""
        spec = self.spec
        for what, count, apply in (
            ("enabling login via GET", int(self.gets_login_via_get), self.enable_login_via_get),
            ("writing global settings", len(spec.global_settings), self.apply_global_settings),
            ("creating roles", len(spec.roles), self.apply_roles),
            ("creating contact groups", len(spec.contact_groups), self.apply_contact_groups),
            ("creating host groups", len(spec.host_groups), self.apply_host_groups),
            ("creating host tag groups", len(spec.host_tag_groups), self.apply_host_tag_groups),
            ("creating service groups", len(spec.service_groups), self.apply_service_groups),
            ("creating time periods", len(spec.time_periods), self.apply_time_periods),
            ("creating users", len(spec.users), self.apply_users),
            ("setting user profiles", len(spec.user_profile), self.apply_user_profiles),
            ("creating hosts", len(spec.real_hosts) + len(spec.clusters), self.apply_hosts),
            ("storing host relations", len(relation_claims(spec.hosts)), self.apply_relations),
            ("writing agent data rules", len(spec.real_hosts), self.apply_source_rules),
            ("creating rules", len(spec.rules), self.apply_rules),
            ("staging dump and walk files", len(spec.real_hosts), self.stage_files),
        ):
            self.step(f"{what} ({count})")
            self.announce(what, count)
            with self.log.timed(what, f"{self.spec.name}: {what} ({count})", count):
                apply()

        if not self.opts.activate:
            self.log.warning("--no-activate: skipping activation, discovery and verification")
            return False

        self.announce("activating changes")
        self._timed_activation()
        self.agent_hosts()

        if self.opts.discovery:
            self.step("discovering services (REST service discovery)")
            self.announce("discovering services, then activating them")
            hosts = len(self.spec.real_hosts) + len(self.spec.clusters)
            label = f"{self.spec.name}: discovering services ({hosts} hosts)"
            with self.log.timed("discovering services", label, hosts):
                self.discover_all(self.spec.verify_timeout)
            self._timed_activation()

        self.shadow_states()

        if self.spec.bi_config:
            self.step("applying BI packs, rules and aggregations")
            self.announce("BI packs, rules and aggregations")
            with self.log.timed("applying BI", f"{self.spec.name}: applying BI"):
                self.apply_bi()
            self._timed_activation()
        return True

    def _timed_activation(self) -> None:
        with self.log.timed("activating changes", f"{self.spec.name}: activating changes"):
            self.activate(self.spec.verify_timeout)

    def agent_hosts(self) -> None:
        """cmk-dev-site's agent steps for the default host(s), with its own code.

        Install the agent from the site if the box has none, register every
        agent host; with `agent_discovery: cmk-dev-site` also one check cycle and a
        discovery (cmk -n; cmk -vI; cmk -O).
        """
        hosts = [host for host in self.spec.hosts if host.register_agent]
        if not hosts or self.setup is None:
            return
        dry = self.opts.dry_run
        version_dir = self.setup.inventory.sites.get(self.spec.name) or "<version>"
        creds = [self.spec.name, self.spec.user, self.spec.secret]
        if not dry:
            self.setup.prime_sudo()
        self.step("agent")
        out = dev_site_child(
            "agent",
            creds,
            self.log,
            f"agent for site '{self.spec.name}'",
            dry_run=dry,
        )
        if "cmk-up:agent-installed" in out.splitlines():
            self.setup.installed_agent = True
            self.record("agent", "check-mk-agent", "installed", "from the site")
        for idx, host in enumerate(hosts, 1):
            # a host of a remote registers with that remote's agent receiver
            target = str(host.attributes.get("site") or self.spec.name)
            try:
                dev_site_child(
                    "register",
                    [target, version_dir, *creds[1:], host.name],
                    self.log,
                    f"registering the agent for '{host.name}' with {target} "
                    f"({idx} of {len(hosts)})",
                    dry_run=dry,
                )
            except CmkUpError as exc:
                # best effort: an unregistered agent costs one CRIT service, not the run
                self.record("agent", host.name, "failed", str(exc))
                continue
            self.record("agent", host.name, "registered")
        if self.spec.agent_discovery != "cmk-dev-site":
            return  # discover_all takes them
        self.step("discovering services (cmk -vI)")
        try:
            dev_site_child(
                "discover",
                [self.spec.name, version_dir],
                self.log,
                f"discovering services on '{self.spec.name}'",
                dry_run=dry,
            )
        except CmkUpError as exc:
            self.record("discovery", self.spec.name, "failed", str(exc))
            return
        self.record("discovery", self.spec.name, "done", "cmk -n; cmk -vI; cmk -O")


# --------------------------------------------------------------------------- report


def print_report(rows: list[Row], log: Log) -> None:
    """The summary on stdout, one aligned line per row."""
    if not rows:
        log.info("nothing to report")
        return
    columns = ["site", "kind", "ident", "action"]
    if len({row.phase for row in rows}) > 1:
        columns.insert(0, "phase")
    width = {attr: max(len(getattr(row, attr)) for row in rows) for attr in columns}
    log.head("summary")
    for row in rows:
        line = "  ".join(f"{getattr(row, attr):<{width[attr]}}" for attr in columns)
        if row.note:
            line += f"  {row.note}"
        print(line.rstrip())


# --------------------------------------------------------------------------- enroll
#
# The inverse of a run: read what a machine has and write the playbook that
# would rebuild it. What a fresh site ships is left out unless --all, and
# whatever the schema cannot hold is counted into a warning that also lands
# in the file's header.

ENROLL_PASSWORD = "cmk-up-enrolled"
# an enrolled playbook is meant to be handed around and run, not explained
SHEBANG = "#!/usr/bin/env -S uvx cmk-up"
SHIPPED_RULE_COMMENT = "This rule is shipped with Checkmk."
SHIPPED_RULE_DESCRIPTIONS = frozenset(
    {
        "Factory default. Required for the shipped dashboards.",
        "Default RRD configuration, using new single RRD format",  # CMC editions
    }
)
# cmk/gui/watolib/sample_config/_constants.py - the shipped rules that carry
# neither the comment nor the description above
SHIPPED_RULE_IDS = frozenset(
    {
        "10843c55-11ea-4eb2-bfbc-bce65cd2ae22",  # only_hosts
        "0365b634-30bf-40a3-8516-08e86051508e",  # ping_levels
        "b92a5406-1d57-4f1d-953d-225b111239e5",  # bulkwalk_hosts
        "59d84cde-ee3a-4f8d-8bec-fce35a2b0d15",  # management_bulkwalk_hosts
        "efd67dab-68f8-4d3c-a417-9f7e29ab48d5",  # host_contactgroups
        "24da4ccd-0d1b-40e3-af87-0097df8668f2",  # host_check_commands (docker)
        "1c07de55-49b2-4ceb-839f-9afa81bf1d03",  # host_check_commands (podman)
        "b3847203-84b3-4f5b-ac67-0f06d4403905",  # extra_service_conf:check_interval
        "814bf932-6341-4f96-983d-283525b5416d",  # extra_host_conf:notification_options
        "95a56ffc-f17e-44e7-a162-be656f19bedf",  # periodic_discovery
        "b0ee8a51-703c-47e4-aec4-76430281604d",  # discovery_parameters:inventory_df_rules
        "de3be70a-5efb-4a00-8173-441329887c4a",  # active_checks:cmk_inv
        "2dfb153b-ea69-4201-a96c-7156b3fa2d43",  # cmc_service_rrd_config
        "ff00f77d-d870-4db4-89d7-d3865a3478a6",  # cmc_host_rrd_config
    }
)
STOCK_USERS = frozenset({"agent_registration", "automation"})
STOCK_CONTACT_GROUPS = frozenset({"all"})
SAMPLE_BI_RULES = frozenset(
    {
        "applications",
        "checkmk",
        "filesystem",
        "filesystems",
        "general",
        "hardware",
        "host",
        "logfiles",
        "multipathing",
        "networking",
        "other",
        "performance",
    }
)
SAMPLE_BI_AGGREGATIONS = frozenset({"default_aggregation"})
LOGIN_VIA_GET: Final = "enable_login_via_get"  # for the login links, see enable_login_via_get
STOCK_GLOBAL_SETTINGS = frozenset(
    {
        "use_new_descriptions_for",
        "trusted_certificate_authorities",
        "inventory_cleanup",
        "snmp_backend_default",
        LOGIN_VIA_GET,  # cmk-up's own, see enable_login_via_get
    }
)
GUI_GLOBAL_MK = "etc/check_mk/multisite.d/wato/global.mk"
SETTING_FILES: Final = {"check_mk": GLOBAL_MK, "multisite": GUI_GLOBAL_MK}  # domain -> file
DRY_SETTING_FILE: Final = "<the global.mk of its config domain>"
# run as the site user: each variable's config domain, None for one the site does not know;
# register() since 2.5, load_plugins() before; primary_domain() since 2.5, domain() before
_SETTING_DOMAINS_PROGRAM: Final = r"""
import inspect, json, sys
from cmk.gui import main_modules
if hasattr(main_modules, "register"):
    from cmk.ccc.version import edition
    from cmk.utils import paths
    debug = {"debug": False} if "debug" in inspect.signature(main_modules.register).parameters else {}
    main_modules.register(edition(paths.omd_root), **debug)  # 2.5 has no debug
else:
    main_modules.load_plugins()
from cmk.gui.watolib.config_domain_name import config_variable_registry as known
def domain(var):
    return (var.primary_domain() if hasattr(var, "primary_domain") else var.domain()).ident()
print(json.dumps({name: domain(known[name]) if name in known else None for name in sys.argv[1:]}))
"""
MISSING: Final = object()  # a global setting the file did not have
CHOICE_SETTINGS: Final = {  # rulesets whose drop-down lists what a global setting defines
    "host_icons_and_actions": "user_icons_and_actions",
    "service_icons_and_actions": "user_icons_and_actions",
}
# read-only or state-ish host attributes the site adds on its own
HOST_STATE_ATTRIBUTES = frozenset(
    {
        "meta_data",
        "network_scan_result",
        "inventory_failed",
        "waiting_for_discovery",
        "locked_by",
        "locked_attributes",
    }
)
# user fields the schema carries, plus the ones every user has at a default
USER_FIELDS_KNOWN = frozenset(
    {
        "fullname",
        "roles",
        "contactgroups",
        "contact_options",
        "disable_login",
        "auth_option",
        "customer",
        "interface_options",
        "idle_timeout",
        "disable_notifications",
        "language",
        "temperature_unit",
        "start_url",
    }
)
STOCK_NOTIFICATION_RULE = "HTML email to all contacts about service/host status changes"
# object types the schema has no section for: (label, collection path, stock ids)
UNSUPPORTED_COLLECTIONS: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("service groups", "/domain-types/service_group_config/collections/all", frozenset()),
    ("time periods", "/domain-types/time_period/collections/all", frozenset({"24X7"})),
    ("passwords", "/domain-types/password/collections/all", frozenset()),
    (
        "host tag groups",
        "/domain-types/host_tag_group/collections/all",
        frozenset({"agent", "snmp_ds", "piggyback", "address_family", "criticality", "networking"}),
    ),
    (
        "auxiliary tags",
        "/domain-types/aux_tag/collections/all",
        frozenset({"ip-v4", "ip-v6", "snmp", "tcp", "ping", "checkmk-agent"}),
    ),
    ("notification rules", "/domain-types/notification_rule/collections/all", frozenset()),
    ("site connections", "/domain-types/site_connection/collections/all", frozenset()),
)


def _plain(value: object) -> object:
    """YAML-safe data: tuples become lists (global.mk literals carry tuples)."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def _has_tuple(value: object) -> bool:
    if isinstance(value, tuple):
        return True
    if isinstance(value, dict):
        return any(_has_tuple(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_tuple(v) for v in value)
    return False


def _link_id(member: object) -> str:
    """An object's id: its `id`, else the last segment of its (first) link href.

    The legacy collection endpoints (BI packs among them) answer with
    `collection_item`s that carry a title and links but no id.
    """
    if not isinstance(member, dict):
        return str(member)
    if member.get("id"):
        return str(member["id"])
    hrefs = [member.get("href", "")] + [link.get("href", "") for link in member.get("links", [])]
    return next((str(h).rstrip("/").rsplit("/", 1)[-1] for h in hrefs if h), "")


def _enrolled_user(name: str, ext: dict[str, Any]) -> dict[str, Any]:
    """One user_config object in playbook shape; the password is a placeholder."""
    spec: dict[str, Any] = {
        "fullname": str(ext.get("fullname", name)),
        "password": ENROLL_PASSWORD,
    }
    if ext.get("roles"):
        spec["roles"] = [str(r) for r in ext["roles"]]
    if ext.get("contactgroups"):
        spec["contactgroups"] = [str(g) for g in ext["contactgroups"]]
    if email := ext.get("contact_options", {}).get("email"):
        spec["email"] = str(email)
    if ext.get("disable_login"):
        spec["disable_login"] = True
    return spec | _enrolled_profile(ext)


def _enrolled_profile(ext: dict[str, Any]) -> dict[str, Any]:
    """A user's profile settings the schema takes and that differ from a fresh site's,
    so every enrolled user does not repeat the stock interface options."""
    options = {
        key: value
        for key, value in (ext.get("interface_options") or {}).items()
        if value in PROFILE_OPTIONS.get(key, ()) and PROFILE_STOCK.get(key) != value
    }
    return {
        **({"interface_options": options} if options else {}),
        **(
            {"temperature_unit": ext["temperature_unit"]}
            if ext.get("temperature_unit") in set(TEMPERATURE_UNITS) - {"default"}
            else {}
        ),
        **(
            {"language": str(ext["language"])}
            if ext.get("language") not in (None, "", "en")
            else {}
        ),
        **(
            {"start_url": str(ext["start_url"])}
            if ext.get("start_url") not in (None, "", "welcome_page")  # 3.0's stock start
            else {}
        ),
    }


class Enroller:
    """Reads one site's configuration into the playbook shape."""

    def __init__(self, runner: SiteRunner, log: Log, *, everything: bool) -> None:
        """Read through `runner`'s REST session; `everything` keeps what a fresh site ships."""
        self.runner = runner
        self.api = runner.api
        self.log = log
        self.everything = everything
        self.site = runner.spec.name
        self.warnings: list[str] = []

    def warn(self, text: str) -> None:
        # one line: the header is YAML comments, a stray newline would be a key
        text = " ".join(text.split())
        self.warnings.append(f"{self.site}: {text}")
        self.log.warning(f"site '{self.site}': {text}")

    def _list(self, path: str, **params: str) -> list[dict[str, Any]]:
        resp = self.api.request("GET", path, params=params)  # {} sends no query string
        if resp.status_code != HTTPStatus.OK:
            self.log.debug(f"GET {path}: HTTP {resp.status_code} - treated as empty")
            return []
        value = resp.json().get("value", [])
        return [entry for entry in value if isinstance(entry, dict)]

    def enroll(self) -> dict[str, Any]:
        """The site's configuration in playbook shape, stock objects left out unless asked."""
        site: dict[str, Any] = {}
        for key, reader in (
            ("remotes", self.remotes),
            ("roles", self.roles),
            ("contact_groups", self.contact_groups),
            ("host_groups", self.host_groups),
            ("users", self.users),
            ("hosts", self.hosts),
            ("rules", self.rules),
            ("bi_config", self.bi),
            ("global_settings", self.global_settings),
        ):
            self.log.status(f"enrolling site '{self.site}': {key.replace('_', ' ')}")
            try:
                value = reader()
            except Exception as exc:
                self.warn(f"{key.replace('_', ' ')} not enrolled - {type(exc).__name__}: {exc}")
                continue
            # hosts always: a site without the key gets the default host on replay
            if value or key == "hosts":
                site[key] = value
        self.log.status(f"enrolling site '{self.site}': other object types")
        self.unsupported()
        return site

    def remotes(self) -> list[str]:
        """Local sites this one replicates to - what a `remotes:` entry would recreate."""
        result: list[str] = []
        for entry in self._list("/domain-types/site_connection/collections/all"):
            ident = str(entry.get("id", ""))
            ext = entry.get("extensions", {})
            replicating = ext.get("configuration_connection", {}).get("enable_replication")
            host = str(ext.get("status_connection", {}).get("connection", {}).get("host", ""))
            if ident != self.site and replicating and host in ("localhost", "127.0.0.1"):
                result.append(ident)
        self._remotes = result
        return result

    # -- authorization ------------------------------------------------------

    def roles(self) -> dict[str, Any]:
        entries = self._list("/domain-types/user_role/collections/all")
        effective = {
            str(e["id"]): set(e.get("extensions", {}).get("permissions", [])) for e in entries
        }
        result: dict[str, Any] = {}
        for entry in entries:
            role_id, ext = str(entry["id"]), entry.get("extensions", {})
            if ext.get("builtin") and not self.everything:
                continue
            spec: dict[str, Any] = {"alias": str(ext.get("alias", role_id))}
            if not ext.get("builtin"):
                base = str(ext.get("basedon") or "user")
                spec["base"] = base
                self.runner.log.complain("role_permissions")
                # the site answers with effective permissions, the schema wants
                # the difference to the base role
                added = sorted(effective[role_id] - effective.get(base, set()))
                removed = sorted(effective.get(base, set()) - effective[role_id])
                permissions = {**dict.fromkeys(added, "yes"), **dict.fromkeys(removed, "no")}
                if permissions:
                    spec["permissions"] = permissions
            if ext.get("enforce_two_factor_authentication"):
                self.warn(f"role '{role_id}': two-factor enforcement is not in the schema")
            result[role_id] = spec
        return result

    def contact_groups(self) -> dict[str, Any]:
        return self._groups(CONTACT_GROUP, STOCK_CONTACT_GROUPS)

    def host_groups(self) -> dict[str, Any]:
        return self._groups(HOST_GROUP, frozenset())

    def _groups(self, otype: ObjectType, stock: frozenset[str]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for entry in self._list(otype.create_path):
            name = str(entry["id"])
            if name in stock and not self.everything:
                continue
            result[name] = str(
                entry.get("title") or entry.get("extensions", {}).get("alias") or name
            )
        return result

    def users(self) -> dict[str, Any]:
        # the credential user lives in defaults: and must never get the placeholder
        skip = {self.runner.spec.user} | (set() if self.everything else STOCK_USERS)
        dropped: dict[str, int] = {}
        result: dict[str, Any] = {}
        for entry in self._list("/domain-types/user_config/collections/all"):
            name, ext = str(entry["id"]), entry.get("extensions", {})
            if name in skip:
                continue
            auth = ext.get("auth_option", {}).get("auth_type", "password")
            if auth != "password":
                self.warn(f"user '{name}': {auth} authentication is not in the schema - skipped")
                continue
            for key, value in ext.items():
                if key not in USER_FIELDS_KNOWN and value not in (None, "", [], {}, False):
                    dropped[key] = dropped.get(key, 0) + 1
            result[name] = _enrolled_user(name, ext)
        if dropped:
            summary = ", ".join(f"{k} ({n})" for k, n in sorted(dropped.items()))
            self.warn(f"user attributes not in the schema dropped: {summary}")
        return result

    # -- hosts and faked services ------------------------------------------

    def _faked_hosts(self, folders: dict[str, str]) -> dict[str, str]:
        """host -> transport for hosts whose agent data cmk-up produced (its markers)."""
        faked: dict[str, str] = {}
        folder_transport: dict[str, str] = {}
        for entry in self.runner.rule_entries("datasource_programs"):
            ext = entry.get("extensions", {})
            marker = str(ext.get("properties", {}).get("description", ""))
            transport = "dump" if DUMP_DIR in str(ext.get("value_raw", "")) else "inline"
            if marker.startswith("cmk-up:folder:"):
                folder_transport[_folder_path(str(ext.get("folder", "/")))] = transport
            elif marker.startswith("cmk-up:") and marker.endswith(":datasource"):
                faked[marker[len("cmk-up:") : -len(":datasource")]] = transport
        for entry in self.runner.rule_entries("custom_checks"):
            marker = str(entry.get("extensions", {}).get("properties", {}).get("description", ""))
            if marker.startswith("cmk-up:") and ":custom" in marker:
                faked[marker[len("cmk-up:") : marker.index(":custom")]] = "custom_check"
        walkers = [
            m[len("cmk-up:") : -len(":usewalk")]
            for m in self.runner.rules_by_marker("usewalk_hosts")
            if m.endswith(":usewalk")
        ]
        if walkers:
            self.warn(
                f"SNMP walk files of {len(walkers)} host(s) cannot be read back - enrolled "
                f"without them: {', '.join(sorted(walkers))}"
            )
        for host, folder in folders.items():
            for rule_folder, transport in folder_transport.items():
                below = folder == rule_folder or folder.startswith(rule_folder + "/")
                if host not in faked and below:
                    faked[host] = transport
        return faked

    def hosts(self) -> dict[str, Any]:
        entries = self._list("/domain-types/host_config/collections/all", include_links="false")
        folders = {
            str(e["id"]): _folder_path(str(e.get("extensions", {}).get("folder", "/")))
            for e in entries
        }
        faked = self._faked_hosts(folders)
        services = (self.runner.services_of(sorted(faked)) if faked else None) or {}
        result: dict[str, Any] = {}
        for entry in entries:
            name, ext = str(entry["id"]), entry.get("extensions", {})
            spec: dict[str, Any] = {"folder": folders[name]}
            if ext.get("is_cluster"):
                spec["nodes"] = list((ext.get("cluster_info") or {}).get("nodes") or [])
            attributes = {
                k: v for k, v in ext.get("attributes", {}).items() if k not in HOST_STATE_ATTRIBUTES
            }
            if attributes:
                spec["attributes"] = attributes
            if name in faked:
                if faked[name] != "inline":
                    spec["transport"] = faked[name]
                faked_services = [
                    {
                        "name": desc,
                        "state": STATE_NAME.get(info.get("state", 3), "UNKNOWN"),
                        "summary": str(info.get("output", "")).split("\n", 1)[0],
                        **(
                            {"passive": True}
                            if info.get("check_type") == CHECK_TYPE_PASSIVE
                            else {}
                        ),
                    }
                    for (host, desc), info in sorted(services.items())
                    if host == name
                    and str(info.get("command", "")) in ("check_mk-local", "check-mk-custom")
                ]
                if faked_services:
                    spec["services"] = faked_services
            result[name] = spec
        return result

    # -- rules ----------------------------------------------------------------

    @staticmethod
    def _shipped(rule_id: str, properties: dict[str, Any]) -> bool:
        return (
            rule_id in SHIPPED_RULE_IDS
            or str(properties.get("comment", "")).startswith(SHIPPED_RULE_COMMENT)
            or properties.get("description") in SHIPPED_RULE_DESCRIPTIONS
        )

    def rules(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        disabled = 0
        if not self.everything:
            self.runner.log.complain("enroll_shipped")
        for ruleset_entry in self._list("/domain-types/ruleset/collections/all"):
            ruleset = str(ruleset_entry.get("extensions", {}).get("name") or ruleset_entry["id"])
            for entry in self.runner.rule_entries(ruleset):
                ext = entry.get("extensions", {})
                properties = ext.get("properties", {})
                description = str(properties.get("description", ""))
                if description.startswith("cmk-up:rule:"):
                    ident = description[len("cmk-up:rule:") :]
                elif description.startswith("cmk-up:"):
                    continue  # regenerated from the hosts
                elif not self.everything and self._shipped(str(entry["id"]), properties):
                    continue
                else:
                    ident = str(entry["id"])
                if properties.get("disabled"):
                    disabled += 1
                rule: dict[str, Any] = {
                    "id": ident,
                    "ruleset": ruleset,
                    "folder": _folder_path(str(ext.get("folder", "/"))),
                    "value_raw": str(ext.get("value_raw", "")),
                }
                conditions = {
                    k: v
                    for k, v in (ext.get("conditions") or {}).items()
                    if v not in (None, [], {})
                }
                if conditions:
                    rule["conditions"] = conditions
                result.append(rule)
        if disabled:
            self.warn(
                f"{disabled} disabled rule(s) enrolled as enabled - no 'disabled' in the schema"
            )
        return result

    # -- BI ---------------------------------------------------------------------

    def bi(self) -> dict[str, Any]:
        packs: dict[str, Any] = {}
        rules: dict[str, Any] = {}
        aggregations: dict[str, Any] = {}
        for pack_entry in self._list("/domain-types/bi_pack/collections/all"):
            pack_id = _link_id(pack_entry)
            resp = self.api.request("GET", f"/objects/bi_pack/{pack_id}")
            if resp.status_code != HTTPStatus.OK:
                continue
            body = resp.json()
            members = body.get("members", {})
            rule_ids = [_link_id(m) for m in members.get("rules", {}).get("value", [])]
            aggr_ids = [_link_id(m) for m in members.get("aggregations", {}).get("value", [])]
            if (
                pack_id == "default"
                and not self.everything
                and set(rule_ids) <= SAMPLE_BI_RULES
                and set(aggr_ids) <= SAMPLE_BI_AGGREGATIONS
            ):
                self.warn("BI pack 'default' looks stock - skipped; --all enrolls it anyway")
                continue
            ext = body.get("extensions", body)
            packs[pack_id] = {
                key: ext[key] for key in ("title", "contact_groups", "public") if key in ext
            }
            for domain, ids, target in (
                ("bi_rule", rule_ids, rules),
                ("bi_aggregation", aggr_ids, aggregations),
            ):
                for ident in ids:
                    obj = self.api.request("GET", f"/objects/{domain}/{ident}")
                    if obj.status_code == HTTPStatus.OK:
                        target[ident] = _bi_body(obj.json())
        sections = {"packs": packs, "rules": rules, "aggregations": aggregations}
        return {key: value for key, value in sections.items() if value}

    # -- global settings ---------------------------------------------------------

    def global_settings(self) -> dict[str, Any]:
        if self.runner.opts.dry_run:
            self.warn("global settings not read in a dry run (needs sudo)")
            return {}
        try:
            core = self.runner.shell.read(GLOBAL_MK) or ""
            gui = self.runner.shell.read(GUI_GLOBAL_MK) or ""
        except CmkUpError as exc:
            self.warn(f"global settings not enrolled - {exc}")
            return {}
        found = {**self._parse_mk(core, GLOBAL_MK), **self._parse_mk(gui, GUI_GLOBAL_MK)}
        return {
            key: enrolled_setting(value)
            for key, value in sorted(found.items())
            if key not in STOCK_GLOBAL_SETTINGS or self.everything
        }

    def _parse_mk(self, text: str, what: str) -> dict[str, Any]:
        try:
            return parse_mk(text, what)
        except ValueError as exc:
            self.warn(f"cannot parse {what}: {exc}")
            return {}

    # -- what the schema cannot hold ----------------------------------------------

    def unsupported(self) -> None:
        for label, path, stock in UNSUPPORTED_COLLECTIONS:
            count = 0
            for entry in self._list(path):
                ident = str(entry.get("id", ""))
                if ident in stock or (label == "site connections" and ident == self.site):
                    continue
                if label == "site connections" and ident in getattr(self, "_remotes", []):
                    continue  # enrolled as remotes
                if label == "notification rules" and STOCK_NOTIFICATION_RULE in json.dumps(entry):
                    continue
                count += 1
            if count:
                self.warn(f"{count} {label} not enrolled - not in the playbook schema")
        resp = self.api.request(
            "POST",
            "/domain-types/host/collections/all",
            payload={"columns": ["name", "custom_variables"]},
        )
        related = [
            entry
            for entry in (resp.json().get("value", []) if resp.status_code == HTTPStatus.OK else [])
            if core_relations(entry.get("extensions", {}).get("custom_variables", {}))
        ]
        if related:
            self.warn(
                f"relations of {len(related)} host(s) not enrolled - the REST API does not show "
                "them (declare them as 'relations:' by hand)"
            )


def _dump_yaml(data: object) -> str:
    class Dumper(yaml.SafeDumper):
        pass

    def text(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
        style = "|" if "\n" in value else None
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)

    Dumper.add_representer(str, text)
    return yaml.dump(_plain(data), Dumper=Dumper, sort_keys=False, allow_unicode=True, width=100)


def _enroll_spec(name: str, opts: argparse.Namespace) -> SiteSpec:
    return SiteSpec(
        name=name,
        url=str(DEFAULTS["url"]).format(site=name),
        user=str(opts.user),
        secret=str(opts.secret),
        on_conflict=str(DEFAULTS["on_conflict"]),
        folder=str(DEFAULTS["folder"]),
        transport=str(DEFAULTS["transport"]),
        verify_timeout=int(DEFAULTS["verify_timeout"]),
    )


def enroll(opts: argparse.Namespace, log: Log) -> int:
    """--enroll: write this machine's versions and sites as a playbook; the exit code."""
    log.status("discovering installed versions and sites")
    inventory = Inventory.discover()
    names = sorted(inventory.sites)
    if opts.only_site:
        unknown = sorted(set(opts.only_site) - set(names))
        if unknown:
            raise SiteError(f"--only-site: not on this machine: {', '.join(unknown)}")
        names = [n for n in names if n in set(opts.only_site)]
    if not names:
        raise SiteError("nothing to enroll - no site on this machine")

    versions: dict[str, Any] = {}
    sites: dict[str, Any] = {}
    warnings: list[str] = []
    for name in names:
        site: dict[str, Any] = {}
        if version_dir := inventory.sites.get(name):
            key = version_dir.rsplit(".", 1)[0]  # 3.0.0-2026.09.22.pro -> 3.0.0-2026.09.22
            versions.setdefault(key, {"edition": _edition_of(version_dir)})
            site["version"] = key
        runner = SiteRunner(_enroll_spec(name, opts), log, opts, Phase("enroll", ""))
        try:
            runner.preflight()
        except CmkUpError as exc:
            log.warning(f"site '{name}': {exc}")
            warnings.append(f"{name}: not reachable, enrolled without its configuration")
            sites[name] = site
            continue
        enroller = Enroller(runner, log, everything=bool(opts.all))
        site.update(enroller.enroll())
        warnings.extend(enroller.warnings)
        sites[name] = site
        log.good(f"site '{name}': enrolled")

    data: dict[str, Any] = {"defaults": {"user": str(opts.user), "secret": str(opts.secret)}}
    if versions:
        data["versions"] = versions
    data["sites"] = sites

    header = [
        SHEBANG,
        "#",
        f"# cmk-up playbook enrolled from {socket.gethostname()} on "
        f"{time.strftime('%Y-%m-%d %H:%M')}"
        + (" (--all: stock objects included)" if opts.all else ""),
        "#",
        f"# Users got the password '{ENROLL_PASSWORD}' - the site never hands passwords back.",
        "# Role permissions are the difference to the base role's effective set.",
        "# Rule values that hold secrets arrive masked by the site.",
    ]
    if warnings:
        header += ["#", "# Not enrolled:"] + [f"#   - {' '.join(w.split())}" for w in warnings]
    text = playbook_text(data, header, [])
    return _write_playbook(opts, log, text, f"{len(sites)} site(s) enrolled")


def playbook_text(data: dict[str, Any], header: list[str], footer: list[str]) -> str:
    """A written playbook: its comment header, the YAML, and an optional commented footer."""
    text = "\n".join(header) + "\n\n" + _dump_yaml(data)
    return text + ("\n" + "\n".join(footer) + "\n" if footer else "")


def _write_playbook(opts: argparse.Namespace, log: Log, text: str, what: str) -> int:
    """The last step of every playbook writer: print it, or write it and load it back."""
    log.stop_status()
    if opts.dry_run:
        print(text, end="")
        return EXIT_OK
    opts.enroll.write_text(text, encoding="utf-8")
    mode = opts.enroll.stat().st_mode
    opts.enroll.chmod(mode | (mode & 0o444) >> 2)  # +x wherever it is readable
    log.good(f"{what} into {opts.enroll}")
    try:
        load_playbook(opts.enroll, {})
    except CmkUpError as exc:
        log.error(f"the written playbook does not load - kept for inspection: {exc}")
        return EXIT_PLAYBOOK
    return EXIT_OK


# --------------------------------------------------------------------------- rm
#
# `omd rm` without --kill gives up the moment someone is logged in as the site
# user, and it does so *before* it has unmounted the tmpfs, dropped the
# /etc/fstab line or removed the user and the group (omdlib/main.py:2028). A
# script that then runs `rm -rf /omd/sites` deletes the directory out from
# under a live mount and leaves the rest behind. So: --kill, check the exit
# code, sweep whatever an earlier run left, and only then touch the versions.

RM_TARGETS = ("sites", "all")
RM_TREE = ("/opt/omd/versions", "/opt/omd/sites", "/omd", "/opt/omd")
# omd-hauweg's list; none of them matches check-mk-agent, which is installed
# deliberately and journaled separately
EDITION_PATTERNS = (
    "check-mk-enterprise*",
    "check-mk-cloud*",
    "check-mk-saas*",
    "check-mk-managed*",
    "check-mk-community*",
    "check-mk-raw*",
    "check-mk-pro*",
    "check-mk-ultimate*",
)
MOUNTS_FILE = Path("/proc/mounts")
FSTAB_FILE = Path("/etc/fstab")
_SITE_PATH = re.compile(r"^(?:/opt)?/omd/sites/([^/]+)")
_FSTAB_CHILD = (
    "import sys; from pathlib import Path; f = Path(sys.argv[1]); gone = sys.argv[2:]; "
    "f.write_text(''.join(line for line in f.read_text().splitlines(keepends=True) "
    "if not any(f'/omd/sites/{g}/' in line for g in gone)))"
)


def _site_of(path: str) -> str:
    """The site a path under /omd/sites belongs to, or ''."""
    match = _SITE_PATH.match(path)
    return match.group(1) if match else ""


def _mounted_sites() -> list[str]:
    """Sites with something still mounted under them - the tmpfs, normally."""
    found = set()
    with suppress(OSError):
        for line in MOUNTS_FILE.read_text().splitlines():
            fields = line.split()
            if len(fields) > 1 and (site := _site_of(fields[1])):
                found.add(site)
    return sorted(found)


def _fstab_sites() -> list[str]:
    """Sites named by an /etc/fstab entry - what omd adds on create."""
    found = set()
    with suppress(OSError):
        for line in FSTAB_FILE.read_text().splitlines():
            if line.lstrip().startswith("#"):
                continue
            for field in line.split():
                if site := _site_of(field):
                    found.add(site)
    return sorted(found)


def _passwd_sites() -> list[str]:
    """Users omd made for a site: the home directory is the site and is named after it."""
    return sorted(
        entry.pw_name
        for entry in pwd.getpwall()  # NSS, like getent: local files and directories alike
        if _site_of(entry.pw_dir) == entry.pw_name and entry.pw_dir.endswith(entry.pw_name)
    )


def _group_exists(name: str) -> bool:
    """Whether NSS knows the group, as `getent group` would say."""
    try:
        grp.getgrnam(name)
    except KeyError:
        return False
    return True


def _site_dirs() -> list[str]:
    with suppress(OSError):
        return sorted(p.name for p in OMD_SITES.iterdir())
    return []


def _installed_editions() -> list[str]:
    """The Checkmk version packages, by omd-hauweg's patterns, that are really installed."""
    proc = subprocess.run(
        ["dpkg-query", "-W", "-f=${Package} ${Status}\n", *EDITION_PATTERNS],
        capture_output=True,
        text=True,
        check=False,
    )
    return sorted(
        line.split()[0]
        for line in proc.stdout.splitlines()
        if line.endswith(" install ok installed")
    )


def _survivors() -> list[str]:
    """Sites that are not gone, and what is left of each."""
    mounted, fstab, users, dirs = _mounted_sites(), _fstab_sites(), _passwd_sites(), _site_dirs()
    out = []
    for site in sorted({*mounted, *fstab, *users, *dirs}):
        left = [
            what
            for what, yes in (
                ("mounted", site in mounted),
                ("in /etc/fstab", site in fstab),
                ("user", site in users),
                ("group", _group_exists(site)),
                ("directory", site in dirs),
            )
            if yes
        ]
        out.append(f"{site} ({', '.join(left)})")
    return out


def remove_machine(opts: argparse.Namespace, log: Log, rows: list[Row]) -> int:
    """--rm: every site, and with 'all' every version and the tree they live in."""
    log.status("taking inventory (omd versions, omd sites)")
    inventory = Inventory.discover()
    # a Setup for its sudo, its dry-run handling and its reporting; never
    # entered as a context manager, so nothing of it is ever undone
    setup = Setup(SetupPlan(versions={}, resolved={}, sites=[]), inventory, log, opts, rows)
    also = " and every version" if opts.rm == "all" else ""
    log.head(f"--rm={opts.rm}: removing every site{also}")

    keep = sorted(SETTINGS.protected & set(inventory.sites))
    for site in keep:
        setup.record("-", "site", site, "kept", "protected (--protect)")
    if keep and opts.rm == "all":
        raise SiteError(
            f"--rm=all would take away the tree protected site(s) {', '.join(keep)} live in "
            "- use --rm=sites, or drop --protect"
        )
    for site in sorted(set(inventory.sites) - SETTINGS.protected):
        log.status(f"removing site '{site}'")
        log.site_down(site)
        with suppress(CmkUpError):  # a site that is already down is no reason to stop
            setup.sudo("omd", "stop", site, what=f"omd stop {site}")
        setup.sudo("omd", "-f", "rm", "--kill", "--apache-reload", site, what=f"omd rm {site}")
        setup.record("-", "site", site, "deleted")

    _sweep_leftovers(setup, opts, log)

    log.status("checking what is left: mounts, fstab, users, groups, directories")
    if not opts.dry_run and (left := _survivors()):
        raise SiteError(
            "these sites are not gone: " + "; ".join(left) + " - the versions stay until they are"
        )
    if opts.rm == "all":
        _remove_versions(setup, opts, log)
    return EXIT_OK


def _sweep_leftovers(setup: Setup, opts: argparse.Namespace, log: Log) -> None:
    """What a failed `omd rm` leaves behind, including one from an earlier run."""
    log.status("looking for leftovers of earlier removals: mounts, fstab, users, groups")
    live = set(Inventory.discover().sites)
    note = "left behind by an earlier run"
    for site in _mounted_sites():
        if site in live:
            continue
        tmpfs = OMD_SITES / site / "tmp"  # the site's own tmpfs mount, not a temp dir
        setup.sudo("umount", "-l", str(tmpfs), what=f"unmount {site}'s tmpfs")
        setup.record("-", "mount", site, "deleted", note)

    if stale := [site for site in _fstab_sites() if site not in live]:
        if opts.dry_run:
            log.dry(f"drop the /etc/fstab line(s) of {', '.join(stale)}")
        else:
            setup.sudo(
                sys.executable,
                "-u",
                "-c",
                _FSTAB_CHILD,
                str(FSTAB_FILE),
                *stale,
                what=f"dropping {len(stale)} line(s) from {FSTAB_FILE}",
            )
        for site in stale:
            setup.record("-", "fstab", site, "deleted", note)

    for site in _passwd_sites():
        if site in live:
            continue
        setup.sudo("userdel", site, what=f"remove the user '{site}'")
        setup.record("-", "user", site, "deleted", note)
        if _group_exists(site) and not opts.dry_run:
            setup.sudo("groupdel", site, what=f"remove the group '{site}'")
            setup.record("-", "group", site, "deleted", note)


def _remove_versions(setup: Setup, opts: argparse.Namespace, log: Log) -> None:
    """Every version, then the edition packages whose directory was already gone."""
    log.status("taking inventory (omd versions, omd sites)")
    inventory = setup.inventory if opts.dry_run else Inventory.discover()
    for version_dir in inventory.versions:
        if version_dir == "default":
            continue
        try:
            setup.remove_version(version_dir, action="deleted")
        except CmkUpError as exc:
            setup.record("-", "version", version_dir, "failed", str(exc))

    log.status("looking for edition packages whose directory is gone (dpkg-query)")
    if packages := _installed_editions():
        setup.sudo("apt-get", "purge", "-y", *packages, what=f"purge {len(packages)} package(s)")
        for name in packages:
            setup.record("-", "package", name, "deleted")

    for path in RM_TREE:
        setup.sudo("rm", "-rf", path, what=f"rm -rf {path}")
    setup.record("-", "tree", "/omd", "deleted", ", ".join(RM_TREE))


# --------------------------------------------------------------------------- init
#
# The starting playbook: a runnable minimal one, and the rest of the schema
# below it as commented reference. One line per feature - a wall of prose is
# no more use in a template than it is anywhere else.

INIT_BODY = """
sites:
  v300: {} # the name says the version; host, agent and discovery come along


# Everything below is reference. Uncomment what you need, delete the rest.
# include: [common.yaml]                     # merged in like one more playbook on the
#                                            # command line (relative to this file)
# mock_auth: cloud-sites                     # cmk-dev-site-mock-auth (a cloud site's login)
#                                            # runs along: cloud-sites|created-cloud-sites|
#                                            # always|never
# demo: hybrid                               # a watchable run: hybrid|showcase|full|off
#                                            # (--demo overrides it)
# deploy: watch                              # cmk-dev-deploy once a site stands: yes|watch|off
#                                            # (--deploy overrides it)
# complain: false                            # no findings on what Checkmk could do better
#                                            # (on by default; --complain overrides it)
# ----------------------------------------------------------------- versions
# versions:
#   "2.4": {}                                # installed by cmk-dev-install if missing
#   "3.0": {spec: 3.0.0-2026.09.23, edition: pro}   # spec: what to install; else the key
#   recent-master: {spec: "3.0>=2026.09.29"}   # a daily of 3.0 from that date on (> after it):
#                                            # an installed one if new enough, else the newest
#                                            # community|pro|ultimate|ultimatemt|cloud
#   nightly-master: {alias: master, keep_updated: true}   # BRANCH_VERSION of the checkout;
#                                            # outside one an error: give spec: "3.0"
#   own: {local_path: ~/some-checkmk.deb}
#   spare: {spec: "2.4", force_install: true}   # installed though no site runs on it
#   old: {spec: "2.3", disabled: true}       # disabled: as if the entry was not there
#                                            # (versions, sites and hosts)
#
# ----------------------------------------------------------------- defaults
# defaults:                                  # every key here is also a site key
#   user: cmkadmin
#   secret: cmk
#   url: http://localhost/{site}/check_mk/api/1.0
#   on_conflict: skip                        # skip|fail|overwrite
#   folder: /cmk-up
#   transport: inline                        # inline|dump|custom_check
#   verify_timeout: 180
#   agent_discovery: rest                    # rest|cmk-dev-site (cmk -vI, all hosts)
#   preset: development                      # development|vanilla (a site as omd creates it)
#   seed: 0                                  # what the generators are seeded with
#   checkout: ~/git/check_mk               # deploy from here, not the current directory
#   user_profile:                            # every human user, existing ones too
#     interface_options: {mega_menu_icons: entry}   # a site's own merges on top; built in:
#                                            # show_mode: default_show_more
#
# -------------------------------------------------------------------- sites
# sites:
#   v300:
#     version: "3.0"                         # a versions: key; else read off the name
#     omd_config: {MCP_TRACE_FORWARD: off}
#     remotes: [v300_r1]                     # created on this version and connected
#     disabled: false                        # true: the site is left out
#     global_settings:                       # into its config domain's global.mk, needs sudo
#       use_dns_cache: false                 # core
#       user_icons_and_actions:              # GUI; a mapping merges entry by entry
#         wiki: {value_raw: "{'icon': 'notes', 'url': ('https://wiki/$HOSTNAME$', '_blank')}"}
#     contact_groups: {cg_ops: Operations}
#     host_groups: {hg_web: Web servers}      # members come from a host_groups rule
#     host_tag_groups: {env: {title: Environment, tags: {prod: Production, test: Test}}}
#     service_groups: {sg_web: Web services} # members come from a service_groups rule
#     time_periods:                          # no active_time_ranges: never active
#       never: Never
#       office: {alias: Office, active_time_ranges: [{day: monday,
#                time_ranges: [{start: "08:00", end: "17:00"}]}]}
#     roles:
#       viewer: {base: user, alias: Read-only, permissions: {bi.see_all: "yes"}}
#     users:
#       red: {fullname: Red, password: cmk-up-pw-1234, roles: [viewer],
#             contactgroups: [cg_ops], email: red@example.com,
#             interface_options: {mega_menu_icons: entry, interface_theme: dark},
#             language: en, temperature_unit: celsius, start_url: welcome_page}
#     rules:                                 # value is repr'd, value_raw goes verbatim
#       - {id: ops, ruleset: host_contactgroups, value: cg_ops}
#       - {id: lvl, ruleset: checkgroup_parameters:filesystem,
#          value_raw: "{'levels': (80.0, 90.0)}"}
#     bi_config:                             # merged into the pack the site ships
#       rules: {host: {aggregation_function: {type: worst, count: 1, restrict_state: 2}}}
#       aggregations: {default_aggregation: {computation_options: {disabled: false}}}
#
# -------------------------------------------------------------------- hosts
#     hosts:
#       h1:                                  # services, a dump and a walk exclude
#         attributes: {alias: First, ipaddress: 127.0.0.1, site: v300_r1}
#         folder: /cmk-up
#         register_agent: true               # the real agent, needs sudo
#         transport: inline                  # dump: one rule per folder, not per host
#         services:
#           - {name: Load, state: OK, summary: fine}
#           - {name: Disk, state: CRIT, summary: 98% used, perfdata: "used=98;80;90;0;100"}
#           - {name: Long, state: WARN, summary: first line, details: "and the rest"}
#           - {name: Derived, state: P, perfdata: "temp=91;80;90"}    # state from levels
#           - {name: Old local, state: WARN, cached: {interval: 300, form: line}}
#           - {name: Heartbeat, state: CRIT, passive: true, freshness: 2}
#           - {name: Unstable, flap: {interval: 60, policy: random, states: [OK, CRIT]}}
#                                              # policy: random|cycle
#       h2: {agent_dump: linux-ps}           # a bare name is looked up in zeug_cmk
#       h3: {snmp_walk: printer-brother-nc340h}       # tags the host snmp / no-agent
#       h6:                                  # a multi-line string is the content itself
#         agent_dump: |                      # (snmp_walk too; !!binary for non-UTF-8)
#           <<<check_mk>>>
#           Version: 2.4.0
#       h4: {shadow: true, services: [{name: Mirror, state: OK}]}   # pushed, not checked
#       h5: {services: [{name: Old, state: WARN, cached: 300}]}
#       h9:                                  # runtime state, once the core has checked it
#         acked: true                        # or the acknowledgement's comment
#         downtime: 60                       # minutes from now; or {duration, comment}
#         comments: [look here]              # services take all three as well
#         services: [{name: Backup, state: CRIT, acked: "known, ticket 123"}]
#       h8: {disabled: true, agent_dump: linux-ps}    # left out
#       c1: {nodes: [h1, h2]}                # a cluster; services via rule clustered_services
#       h7: {relations: [{host: h1, direction: parent}]}   # h7 is h1's management board
#                                            # (child: the reverse; expect: refused when
#                                            # Checkmk's relation discovery must say no)
#                                            # cached: N marks the whole section, so
#                                            # every service of that host must say it
#
# --------------------------------------------------------------- generators
#     hosts: |                               # a container may be a Python expression
#       {name: {"services": [{"name": "Load", "state": random_state()}]}
#        for name in random_host_names(25)}
#       # also random_host_name, random_alias, random_address, FlappyService(...)
#       # a top-level `imports: {hg: ./hostgen.py}` (relative to the playbook, or
#       # absolute) adds your own module: hg.names(random, 8)
#       # a top-level `script: |` adds your own Python inline, its functions
#       # callable by name: def services_for(name): ...
#
# ------------------------------------------------------------------- phases
# phases:                                    # instead of sites:, an ordered list
#   - name: build
#     description: what this step sets up
#     sites: {v300: {hosts: {h1: {services: [{name: Load, state: OK}]}}}}
#   - name: break
#     actions: [bi_state]                    # reported at the end of the phase
#     sites: {v300: {hosts: {h1: {services: [{name: Load, state: CRIT}]}}}}
#     tour:                                  # GUI steps once the phase stands (implies
#       - {open: view.py?view_name=allhosts, as: red}   # --demo); with sites: top level
#       - {caption: what the viewer should look at}
#       - {scroll: table, to: bottom, speed: 0.5}       # to: top|bottom|<row>
#       - {type: h1, into: search}
#       - {hover: {row: h1, column: name}, hold: 2}     # also {text: ...}, {role, name}
#       - {click: {row: h1, column: name}}              # or a CSS selector
#       - {key: [Alt, k], hold: 3}
#       - {wait: {text: Run service discovery}}         # at most --demo-wait
#       - {shot: slide-in.png, of: .slide-in}           # beside the playbook
#       - {pause: now try it yourself}
"""


def init_text(name: str) -> str:
    """The template, with the file's own name in the usage lines."""
    header = [
        SHEBANG,
        "#",
        "# a cmk-up scenario: what it declares, it builds - and takes back again",
        f"#   cmk-up {name}            build it, then revert it",
        f"#   cmk-up {name} --keep     leave it standing",
        f"#   cmk-up {name} --verify   read every declared thing back",
        f"#   cmk-up {name} -n         say what it would do, change nothing",
    ]
    return "\n".join(header) + "\n" + INIT_BODY


def init_playbook(opts: argparse.Namespace, log: Log) -> int:
    """--init: write the starter playbook; the exit code."""
    target: Path = opts.init
    text = init_text(target.name)
    log.stop_status()
    if opts.dry_run:
        print(text, end="")
        return EXIT_OK
    if target.exists():
        raise PlaybookError(f"--init: {target} exists - name another file or move it away")
    target.write_text(text, encoding="utf-8")
    mode = target.stat().st_mode
    target.chmod(mode | (mode & 0o444) >> 2)  # +x wherever it is readable
    log.good(f"a playbook to start from in {target}")
    load_playbook(target, {})  # the live part has to run
    return EXIT_OK


# --------------------------------------------------------------------------- crash
#
# A crash report is the same kind of input as a machine: something that exists
# and has to become a playbook. var/check_mk/crashes/<type>/<uuid>/ holds
# crash.info and, for check and section crashes, agent_output and (up to 2.3)
# snmp_info. How much of a reproduction that makes depends on the type and on
# what the report kept, so the header always says so rather than letting a
# bare site look like one. Agent data the playbook needs is written next to it.

STATUS_HINT = "click a status item for more info"
CRASH_URL = "https://crash.checkmk.com/gui/crashreportview/show/{}"
CRASH_MEMBER_LIMIT = 256 * 1024 * 1024  # one crash file
CRASH_MEMBER_DEPTH = 2  # 'crash.info' or '<uuid>/crash.info', nothing deeper
CRASH_FILES = ("crash.info", "agent_output", "snmp_info")
CRASH_DATA_TYPES = ("check", "section")  # the only ones that carry agent output
CRASH_USER_TYPES = ("gui", "javascript", "rest_api")
CRASH_TIERS = {
    1: "a reproduction - the agent data is in the report",
    2: "a likely reproduction - the crashing section is rebuilt from the report's string table",
    3: "no raw data for the crashing section in this report, so the host comes up without it",
    4: "the site, the user and what the request carried; what the page showed is not in a report",
    5: "the version and the exception - this crash type carries no reproducible state",
}
CRASH_CUT = 300  # one value in the header or footer
CRASH_FRAME_FIELDS = 4  # path, line, function, code
CRASH_SITE_PATH = re.compile(r"^/omd/sites/([^/]+)/")
CRASH_OBJECT_REPR = re.compile(
    r"""(?P<string>'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*")|<[^<>\n]*>"""
)
CRASH_WALK = re.compile(rb"\s*\.?1\.3\.6\.1\.")
CRASH_RULE_MODES = ("edit_rule", "new_rule", "clone_rule")
CRASH_EXPLICIT_HOST = re.compile(r"^explicit_conditions_p_explicit_hosts_\d+_0$")
# rendered on their own, everything else in details lands in the leftovers
CRASH_SHOWN_DETAILS = frozenset(
    {
        "host",
        "host_name",
        "description",
        "check_type",
        "section_name",
        "item",
        "params",
        "section",
        "section_content",
        "page",
        "url",
        "vars",
        "username",
        "user_roles",
        "request_method",
        "referer",
        "user_agent",
        "language",
        "is_mobile",
        "is_ssl_request",
    }
)
CRASH_SHOWN_INFO = frozenset(
    {
        "core",
        "crash_type",
        "details",
        "edition",
        "exc_traceback",
        "exc_type",
        "exc_value",
        "id",
        "local_vars",
        "os",
        "python_version",
        "time",
        "version",
        "python_paths",  # the same six paths on every site
    }
)


def load_crash(source: Path) -> tuple[dict[str, Any], Path]:
    """A crash directory, the tarball packed for support, or a bare crash.info."""
    source = source.expanduser()
    _readable(source, "--from-crash")
    if not source.exists():
        raise PlaybookError(f"--from-crash: no such file or directory: {source}")
    if source.is_dir():
        crash_dir = source
    elif source.name == "crash.info":
        crash_dir = source.parent
    elif tarfile.is_tarfile(source):
        crash_dir = _extract_crash(source)
    else:
        raise PlaybookError(
            f"--from-crash: {source} is neither a crash directory, a crash tarball nor a crash.info"
        )
    info_path = crash_dir / "crash.info"
    if not info_path.is_file():
        raise PlaybookError(f"--from-crash: no crash.info in {crash_dir}")
    try:
        info = json.loads(info_path.read_text(encoding="utf-8", errors="replace"))
    except ValueError as exc:
        raise PlaybookError(f"--from-crash: {info_path} is not JSON: {exc}") from exc
    if not isinstance(info, dict) or "crash_type" not in info:
        raise PlaybookError(f"--from-crash: {info_path} has no 'crash_type' - not a crash report")
    return info, crash_dir


def _extract_crash(source: Path) -> Path:
    """Unpack beside the tarball, by basename.

    A crash archive holds a few known names and nothing else, so each member
    is written to target/<basename> after its name is checked - never through
    extractall, whose member names are chosen by whoever sent the file.
    """
    target = source.parent / source.name.split(".tar")[0]
    found: list[str] = []
    target.mkdir(parents=True, exist_ok=True)
    # astrein: disable=tarfile-open-read
    with tarfile.open(source) as tar:
        for member in tar.getmembers():
            if member.isdir():
                continue
            name = Path(member.name).name
            if (
                not member.isfile()
                or name not in CRASH_FILES
                or len(Path(member.name).parts) > CRASH_MEMBER_DEPTH
            ):
                raise PlaybookError(
                    f"{source}: '{member.name}' is not part of a crash report - a crash "
                    f"archive holds {', '.join(sorted(CRASH_FILES))}"
                )
            if member.size > CRASH_MEMBER_LIMIT:
                raise PlaybookError(f"{source}: '{member.name}' is {member.size} bytes")
            if (content := tar.extractfile(member)) is None:
                raise PlaybookError(f"{source}: '{member.name}' has no content")
            (target / name).write_bytes(content.read())
            found.append(name)
    if "crash.info" not in found:
        raise PlaybookError(f"{source}: no crash.info in the archive")
    return target


def _cut(text: str, width: int = CRASH_CUT) -> str:
    """One line, at most width characters."""
    flat = " ".join(text.split())
    return flat if len(flat) <= width else flat[: width - 1] + "…"


def _crash_frames(info: dict[str, Any]) -> list[tuple[str, int, str, str]]:
    return [
        (str(path), int(line), str(func), str(code))
        for path, line, func, code, *_ in (
            frame
            for frame in info.get("exc_traceback") or []
            if isinstance(frame, list) and len(frame) >= CRASH_FRAME_FIELDS
        )
    ]


def _crash_frame(info: dict[str, Any]) -> str:
    """The innermost traceback frame - where to start reading."""
    return next(
        (f"{path}:{line} in {func}" for path, line, func, _ in reversed(_crash_frames(info))), ""
    )


def _crash_locals(info: dict[str, Any]) -> dict[str, str]:
    """The innermost frame's locals, name → repr source text (the report pformats a dict)."""
    try:
        raw = b64decode(str(info.get("local_vars") or "")).decode("utf-8", "replace")
        text = CRASH_OBJECT_REPR.sub(  # <x object at 0x..>, but not inside a string
            lambda m: m.group() if m["string"] else repr(m.group()), raw
        )
        tree = ast.parse(text, mode="eval").body
    except ValueError, SyntaxError:
        return {}
    if not isinstance(tree, ast.Dict):
        return {"<locals>": text}
    return {
        str(ast.literal_eval(key)): ast.get_source_segment(text, value) or ""
        for key, value in zip(tree.keys, tree.values, strict=True)
        if isinstance(key, ast.Constant)
    }


def _literal(source: str) -> object:
    """A repr back as a value, None where it is not a literal (objects, Parameters(...))."""
    try:
        return ast.literal_eval(source)
    except ValueError, SyntaxError, TypeError, MemoryError, RecursionError:
        return None


def _unwrap_params(params: object) -> str:
    """`Parameters({...})` as the crash report writes it → `{...}`, usable as value_raw."""
    text = str(params).strip()
    match = re.fullmatch(r"Parameters\((.*)\)", text, re.DOTALL)
    return match.group(1) if match else text


def _string_table(obj: object) -> list[list[str]] | None:
    """Raw agent lines, split - what a legacy check or a parse function gets."""
    return (
        obj
        if isinstance(obj, list)
        and obj
        and all(isinstance(row, list) and all(isinstance(c, str) for c in row) for row in obj)
        else None
    )


def agent_section(name: str, table: list[list[str]]) -> str:
    """A string table as agent output: split on whitespace if that gives it back."""
    cells = [cell for row in table for cell in row]
    plain = all(cell and not re.search(r"\s", cell) for cell in cells)
    sep = next((c for c in "|;\t\x1f" if not any(c in cell for cell in cells)), "\x1f")
    header = f"<<<{name}>>>" if plain else f"<<<{name}:sep({ord(sep)})>>>"
    return "\n".join([header, *((" " if plain else sep).join(row) for row in table)]) + "\n"


def _has_section(output: bytes, name: str) -> bool:
    return (
        re.search(rb"^<<<" + re.escape(name.encode()) + rb"[:>]", output, re.MULTILINE) is not None
    )


@dataclass(frozen=True)
class _Crash:
    """What a crash report says about itself, the way the playbook needs it."""

    ident: str
    ctype: str
    version: str
    edition: str
    short: str  # the id, cut to eight characters: the site name's tail
    host: str
    core: str
    exc_value: str
    details: dict[str, Any]
    local_vars: dict[str, str]

    @property
    def site_name(self) -> str:
        return f"crash_{self.short}"

    @property
    def form(self) -> dict[str, Any]:
        """A GUI request's variables."""
        form = self.details.get("vars")
        return form if isinstance(form, dict) else {}

    @property
    def section_name(self) -> str:
        """The agent section the crashing plugin reads, as far as the report tells."""
        return str(
            self.details.get("section_name") or str(self.details.get("check_type") or "")
        ).split(".")[0]

    @property
    def section_known(self) -> bool:
        """The report names the section; a check_type is a plugin and only a guess."""
        return bool(self.details.get("section_name"))

    @property
    def string_table(self) -> list[list[str]] | None:
        """The crashing section's raw lines, wherever the report kept them."""
        return next(
            (
                table
                for table in (
                    _string_table(self.details.get("section_content")),
                    _string_table(self.details.get("section")),
                    *(
                        _string_table(_literal(self.local_vars.get(name, "")))
                        for name in ("string_table", "info")
                    ),
                )
                if table
            ),
            None,
        )


@dataclass
class _CrashOut:
    """What playbook_from_crash collects: the files beside the playbook and the notes."""

    stem: str
    files: dict[str, bytes] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add(self, suffix: str, content: bytes) -> str:
        """Keep one file for beside the playbook; the playbook's reference to it."""
        name = f"{self.stem}.{re.sub(r'[^\w.-]', '_', suffix)}"  # suffix holds a host name
        self.files[name] = content
        return f"./{name}"


def _crash(info: dict[str, Any], crash_dir: Path) -> _Crash:
    raw_details = info.get("details")
    details: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}
    ident = str(info.get("id") or crash_dir.name)
    return _Crash(
        ident=ident,
        ctype=str(info.get("crash_type") or "?"),
        version=str(info.get("version") or ""),
        edition=str(info.get("edition") or ""),
        short=re.sub(r"[^0-9a-z]", "", ident.lower())[:8] or "unknown",
        host=str(details.get("host") or details.get("host_name") or ""),
        core=str(info.get("core") or ""),
        exc_value=str(info.get("exc_value") or ""),
        details=details,
        local_vars=_crash_locals(info),
    )


def playbook_from_crash(
    info: dict[str, Any], crash_dir: Path, stem: str = "crash"
) -> tuple[dict[str, Any], list[str], list[str], dict[str, bytes]]:
    """(playbook, header lines, footer lines, files to write beside the playbook).

    stem names those files: `<stem>.<what>`, referenced as `./<stem>.<what>`.
    """
    crash = _crash(info, crash_dir)
    out = _CrashOut(stem)
    site, tier = _crash_site(crash, crash_dir, out)
    if info.get("occurrences"):
        out.warnings.append(
            "this crash was merged into an earlier one, so the data above is the first "
            "occurrence's and may be much older than the report"
        )
    data: dict[str, Any] = {}
    if crash.version:
        data["versions"] = {crash.version: {"edition": crash.edition} if crash.edition else {}}
    data["sites"] = {crash.site_name: site}
    return (
        data,
        _crash_header(crash, info, tier, out),
        _crash_footer(crash, info),
        out.files,
    )


def _crash_site(crash: _Crash, crash_dir: Path, out: _CrashOut) -> tuple[dict[str, Any], int]:
    """The site to rebuild, and how much of a reproduction it is (CRASH_TIERS)."""
    site: dict[str, Any] = {}
    if crash.version:
        site["version"] = crash.version
    else:
        out.warnings.append("no Checkmk version - the site is created on whatever is installed")
    if crash.core:
        site["omd_config"] = {"CORE": crash.core}
    if crash.ctype in CRASH_DATA_TYPES and crash.host:
        entry, tier = _crash_host(crash, crash_dir, out)
        site["hosts"] = {crash.host: entry}
    elif crash.ctype in CRASH_USER_TYPES:
        tier = 4
        site |= _crash_gui(crash, out)
    else:
        tier = 5
        out.warnings.append(f"a '{crash.ctype}' crash records no host and no data to rebuild")
    return site, tier


def _crash_host(crash: _Crash, crash_dir: Path, out: _CrashOut) -> tuple[dict[str, Any], int]:
    """The crashing host with the best agent data the report allows."""
    name = crash.section_name
    agent = _nonempty(crash_dir / "agent_output")
    snmp = _nonempty(crash_dir / "snmp_info")
    table = crash.string_table
    rebuilt = agent_section(name, table).encode() if name and table else b""
    if snmp and CRASH_WALK.match(snmp):
        return {"snmp_walk": str(crash_dir / "snmp_info")}, 1
    if snmp:
        rebuilt += _snmp_sections(snmp, out)
    if agent and (not name or not crash.section_known or _has_section(agent, name)):
        return {"agent_dump": str(crash_dir / "agent_output")}, 1
    if agent and rebuilt:
        out.warnings.append(
            f"section '{name}' is not in agent_output (piggyback or a special agent "
            "delivered it) - it is rebuilt from the string table and appended"
        )
        return {"agent_dump": out.add(f"{crash.host}.agent_output", agent + b"\n" + rebuilt)}, 2
    if rebuilt:
        out.warnings.append(
            f"no agent_output - section '{name}' is rebuilt from the report's string table "
            "and delivered as agent data; an SNMP section read that way is best effort"
            + ("" if crash.section_known else f" - '{name}' is the plugin's name, check it")
        )
        return {"agent_dump": out.add(f"{crash.host}.agent_output", rebuilt)}, 2
    if section := crash.details.get("section"):
        parsed = section if isinstance(section, str) else json.dumps(section, indent=1)
        ref = out.add(f"{crash.host}.section.txt", parsed.encode())
        out.notes.append(f"the parsed section, for reading: {ref}")
    what = (
        "the report keeps only the parsed section"
        if crash.details.get("section")
        else "no agent_output and no string table"
    )
    out.warnings.append(
        f"raw data for {f'section {name!r}' if name else 'the host'} - {what}; "
        "put a dump next to the playbook"
    )
    return ({"agent_dump": str(crash_dir / "agent_output")} if agent else {}), 3


def _nonempty(path: Path) -> bytes:
    """A crash member's content; empty where it is missing (a 0-byte member is common)."""
    return path.read_bytes() if path.is_file() else b""


def _snmp_sections(raw: bytes, out: _CrashOut) -> bytes:
    """snmp_info as a Python literal {section: string table} → agent sections."""
    parsed = _literal(raw.decode("utf-8", "replace"))
    tables = {
        str(name): table
        for name, value in (parsed.items() if isinstance(parsed, dict) else [])
        if (table := _string_table(value))
    }
    if not tables:
        out.warnings.append("snmp_info is neither a walk nor section tables - left as it is")
    return "".join(agent_section(name, table) for name, table in tables.items()).encode()


def _crash_gui(crash: _Crash, out: _CrashOut) -> dict[str, Any]:
    """The user of a GUI crash and, for a rule being saved, that rule and its hosts."""
    details = crash.details
    site: dict[str, Any] = {}
    if user := str(details.get("username") or ""):
        roles = details.get("user_roles") or ["admin"]
        site["users"] = {
            user: {
                "fullname": f"crash {crash.short}",
                "password": ENROLL_PASSWORD,
                "roles": [str(r) for r in roles] if isinstance(roles, list) else ["admin"],
            }
        }
        out.warnings.append(f"user '{user}' recreated with role(s) only - its rights are a guess")
    form = crash.form
    if form.get("mode") in CRASH_RULE_MODES and (ruleset := form.get("varname")):
        site |= _crash_rule(crash, form, str(ruleset), out)
    return site


def _crash_rule(
    crash: _Crash, form: dict[str, Any], ruleset: str, out: _CrashOut
) -> dict[str, Any]:
    """A crash while saving a rule: the rule as the report shows its value."""
    folder = "/" + str(
        form.get("explicit_conditions_p_folder_path") or form.get("rule_folder") or ""
    ).strip("/")
    hosts = [str(v) for k, v in form.items() if CRASH_EXPLICIT_HOST.match(k) and v]
    value = next(
        (src for name in ("match_value", "value") if (src := crash.local_vars.get(name))),
        crash.exc_value.removeprefix("Invalid value: ")
        if crash.exc_value.startswith("Invalid value: ")
        else "",
    )
    if not value:
        out.warnings.append(f"the value of the '{ruleset}' rule being saved")
        return {}
    rule: dict[str, Any] = {"id": "crash", "ruleset": ruleset, "folder": folder}
    if hosts:
        rule["conditions"] = {"host_name": {"match_on": hosts, "operator": "one_of"}}
    literal = _literal(value)
    rule["value_raw"] = value if literal is None else pprint.pformat(literal, width=90)
    out.notes.append(
        f"then: Setup > rule '{ruleset}' > edit the cmk-up rule > save "
        f"(the crash was mode={form.get('mode')})"
    )
    out.warnings.append(
        "the REST API validates value_raw - it may refuse the value for the same reason "
        "the GUI crashed; then write the rule into rules.mk by hand"
    )
    return {
        "hosts": {host: {"folder": folder} for host in hosts},
        "rules": [rule],
    }


def _crash_footer(crash: _Crash, info: dict[str, Any]) -> list[str]:
    """Everything that is information, not playbook: commented out after the YAML."""
    params = crash.details.get("params")
    item = crash.details.get("item")
    rule: dict[str, Any] = {
        "id": f"{crash.site_name}_params",
        "ruleset": "checkgroup_parameters:TODO",
        "folder": "/",
    }
    if item:
        rule["conditions"] = {
            "service_description": {"match_on": [f"{re.escape(str(item))}$"], "operator": "one_of"}
        }
    rule["value_raw"] = _unwrap_params(params)
    agent = _special_agent(info)
    form = crash.form
    return [
        *(
            [
                "# The effective check parameters when it crashed. The ruleset is not in the",
                "# report, so this is left for you to name rather than guessed:",
                "#",
                *_commented(_dump_yaml({"rules": [rule]})),
                "",
            ]
            if params and _unwrap_params(params) not in ("{}", "")
            else []
        ),
        *(
            [
                f"# A special agent crashed: {agent}. Its configuration is not in the report;",
                "# a rule to start from:",
                "#",
                *_commented(
                    _dump_yaml(
                        {
                            "rules": [
                                {
                                    "id": agent,
                                    "ruleset": f"special_agents:{agent}",
                                    "value_raw": "{}",
                                }
                            ]
                        }
                    )
                ),
                "",
            ]
            if agent
            else []
        ),
        *(
            [
                "# The innermost frame's locals:",
                *(f"#   {name} = {_cut(src)}" for name, src in crash.local_vars.items()),
                "",
            ]
            if crash.local_vars
            else []
        ),
        *(
            [
                f"# The request's {len(form)} form variables:",
                *(f"#   {key} = {_cut(str(value))}" for key, value in form.items()),
                "",
            ]
            if form
            else []
        ),
    ][:-1] or []


def _commented(text: str) -> list[str]:
    return [f"#     {line}".rstrip() for line in text.splitlines()]


def _special_agent(info: dict[str, Any]) -> str:
    """`proxmox_ve` for a crash in cmk/special_agents/agent_proxmox_ve.py."""
    return next(
        (
            match.group(1)
            for path, *_ in _crash_frames(info)
            if (match := re.search(r"/special_agents/agent_(\w+)\.py$", path))
        ),
        "",
    )


def _crash_header(crash: _Crash, info: dict[str, Any], tier: int, out: _CrashOut) -> list[str]:
    details = crash.details
    frames = _crash_frames(info)
    origin = next((m.group(1) for p, *_ in frames if (m := CRASH_SITE_PATH.match(p))), "")
    stamp = info.get("time")
    header = [
        SHEBANG,
        "#",
        f"# cmk-up playbook from crash {crash.ident} ({crash.ctype})",
        f"# Tier {tier}: {CRASH_TIERS[tier]}.",
        "#",
        _cut(f"# {info.get('exc_type', '?')}: {info.get('exc_value', '')}"),
    ]
    if frame := _crash_frame(info):
        header.append(f"#   {frame}")
    header += [
        (
            f"# Checkmk {crash.version or '?'} {crash.edition or '?'}, core {info.get('core', '?')}, "
            f"{info.get('os', '?')}, Python {info.get('python_version', '?')}"
        ),
        "# crashed "
        + (
            time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(float(stamp)))
            if isinstance(stamp, int | float)
            else "?"
        )
        + (f" on site '{origin}'" if origin else ""),
    ]
    if crash.host:
        where = f"# host '{crash.host}'"
        if descr := details.get("description"):
            where += f", service '{descr}'"
        if item := details.get("item"):
            where += f", item '{item}'"
        if plugin := details.get("check_type") or details.get("section_name"):
            where += f", plugin '{plugin}'"
        header.append(where)
    header += _crash_request(crash)
    header += [f"# {note}" for note in out.notes]
    header.append(f"# {CRASH_URL.format(crash.ident)}")
    if frames:
        header += ["#", "# Traceback (most recent call last):"]
        header += [
            line
            for path, lineno, func, code in frames
            for short in [CRASH_SITE_PATH.sub("", path)]
            for line in (
                f"#   {short}:{lineno} in {func}"
                + (" (local override)" if short.startswith("local/") else ""),
                f"#       {_cut(code)}",
            )
        ]
    leftovers = [
        *((k, v) for k, v in details.items() if k not in CRASH_SHOWN_DETAILS),
        *((k, v) for k, v in info.items() if k not in CRASH_SHOWN_INFO),
    ]
    if leftovers:
        header += ["#", "# Also in the report:"]
        header += [f"#   {k}: {_cut(json.dumps(v, default=str))}" for k, v in leftovers]
    if out.warnings:
        header += ["#", "# Not in this crash report:"]
        header += [f"#   - {' '.join(w.split())}" for w in out.warnings]
    return [  # a value with a newline (python_version has one) must stay a comment
        part if idx == 0 else f"#   {part}"
        for line in header
        for idx, part in enumerate(line.splitlines() or [""])
    ]


def _crash_request(crash: _Crash) -> list[str]:
    """Where a GUI crash happened, rewritten onto the crash site."""
    details = crash.details
    page = str(details.get("page") or details.get("url") or "")
    if crash.ctype not in CRASH_USER_TYPES or not page:
        return []
    form = crash.form
    method = str(details.get("request_method") or "GET")
    query = urllib.parse.urlencode(form) if method == "GET" else ""
    url = f"/{crash.site_name}/check_mk/{page.removesuffix('.py')}.py" + (
        f"?{query}" if query else ""
    )
    flags = [
        f"language {details['language']}" if details.get("language") else "",
        "https" if details.get("is_ssl_request") else "",
        "mobile" if details.get("is_mobile") else "",
    ]
    return [
        _cut(f"# open: {url}", 1000),
        f"#   {method}"
        + (f" with {len(form)} form variables (see the end)" if method != "GET" and form else "")
        + "".join(f", {flag}" for flag in flags if flag),
        *(
            ["#   referer: " + _cut(str(details["referer"]), 1000)]
            if details.get("referer")
            else []
        ),
        *([f"#   user agent: {details['user_agent']}"] if details.get("user_agent") else []),
    ]


def from_crash(opts: argparse.Namespace, log: Log) -> int:
    """--enroll --from-crash: write a crash report as a playbook; the exit code."""
    log.status(f"reading crash report {opts.from_crash}")
    info, crash_dir = load_crash(opts.from_crash)
    log.info(f"crash {info.get('id', '?')} ({info.get('crash_type', '?')}) from {crash_dir}")
    data, header, footer, files = playbook_from_crash(info, crash_dir, opts.enroll.stem)
    if not opts.dry_run:
        for name, content in files.items():
            (opts.enroll.parent / name).write_bytes(content)
            log.info(f"wrote {opts.enroll.parent / name}")
    return _write_playbook(opts, log, playbook_text(data, header, footer), "crash report written")


# --------------------------------------------------------------------------- tui
#
# The run is unchanged and blocking: it lives in a worker thread and leaves
# its work in a deque, which a timer drains on the UI thread. Nothing here
# reaches into the run and the run never touches a widget - that is what keeps
# the screen from repainting once per log line.
#
# The status view is the report rows made visible: planned_items() creates
# every box the run is expected to tick before it starts, rows tick them, and
# the undo unticks them again.

CHECKBOX_TODO = "☐"
CHECKBOX_DONE = "☑"
CHECKBOX_FAILED = "☒"
DONE_ACTIONS = frozenset(
    {
        "created",
        "installed",
        "registered",
        "staged",
        "updated",
        "done",
        "deleted",
        "default restored",
        "enrolled",
        "configured",
        "pushed",
        "connected",
        "ok",
        "started",
        "set",
        "deployed",
    }
)
# nothing was done because it was already so - satisfied, but not by this run
ALREADY_ACTIONS = frozenset({"skipped", "kept", "reused", "refused"})
LEAF_STYLE = {"todo": "dim", "done": "green", "already": "blue", "failed": "red"}
LEAF_GLYPH = {
    "todo": CHECKBOX_TODO,
    "done": CHECKBOX_DONE,
    "already": CHECKBOX_DONE,
    "failed": CHECKBOX_FAILED,
}
GROUP_DEPTH, LEAF_DEPTH = 2, 3  # status tree keys: (stage,), (stage, kind), (stage, kind, ident)
LEAF_CAP = 200
LOG_LINES = 10_000


class StatusTree(Tree[Any]):
    """The status tree: its durations sit at the right edge, so a new width means new labels.

    Its own width, not the terminal's: a splitter changes it too.
    """

    def on_resize(self) -> None:
        self.call_after_refresh(cast("CmkUpApp", self.app)._cu_realign)


def _drain[T](queue_: deque[T]) -> Iterator[T]:
    """Pop from the left until empty - safe while another thread appends on the right."""
    while True:
        try:
            yield queue_.popleft()
        except IndexError:
            return


# the TUI's keys and generic widgets: the help panel (h, ?, F1), the palette (Ctrl-P) and tooltips
# where feedback goes (FeedbackScreen): the channel, then what every tool has
FEEDBACK_SLACK_CHANNEL: Final = "https://tribe29.slack.com/archives/C0CAFFNLSAX"
FEEDBACK_WAYS: Final = [
    FeedbackWay(
        "Slack channel",
        " - bugs, ideas, questions; others see the answers too",
        FEEDBACK_SLACK_CHANNEL,
        "#cmk-up",
    ),
    *feedback_ways("cmk-up", "packages/cmk-dev/cmk_up/cli.py", "packages/cmk-dev/docs/cmk-up.md"),
]

HELP: Final = {
    "feedback": "How to tell us what works, what doesn't and what's missing: Slack, a Gerrit "
    "change or Frans directly.",
    "next_step": "Between phases: go on with the next one (the pause dialog's continue). "
    "Mid-run and at the end it only reminds you of Ctrl-K / Ctrl-Q - it never tears "
    "anything down. In the filter it closes the filter.",
    "quit_undo": "Leave after the revert: what this run created is removed (sites with "
    "`omd -f rm --kill --apache-reload`, versions with `apt-get purge`, objects by REST "
    "DELETE), sites it started are stopped again. Mid-run: at the next step.",
    "quit_keep": "Leave now and keep everything standing - no revert, nothing is stopped.",
    "suspend": "Suspend cmk-up to the shell (SIGTSTP); `fg` brings it back. "
    "Children it started keep running.",
    "toggle_help": "Show or hide this panel: every key of the focused widget and of cmk-up, "
    "with what it runs. Ctrl-P searches every command.",
    "toggle_keep": "Toggle what happens at the end: keep (like --keep) leaves everything "
    "standing, revert removes what the run created.",
    "toggle_debug": "Show or hide the debug lines in the log: every `$ command` cmk-up "
    "runs, the REST requests (`~ POST ...`), what children log at DEBUG.",
    "filter": "Show only log lines containing the text (case-insensitive); Esc clears it.",
    "clear_filter": "Clear and close the log filter.",
    "show_log": "The log tab: everything cmk-up and its children said, stamped mm:ss.",
    "next_site": "Bring the next site window to the front (one per site that is up).",
    "add_playbook": "Apply one more playbook to this session (only while paused): pick the "
    "file, choose `on_conflict` and verify; what it creates is reverted with the rest.",
    "add_cancel": "Close the dialog without adding a playbook.",
    "add_up": "Show the folder above (Backspace while the tree has the focus).",
    "changes_later": "Close the dialog; the change is not applied (edit again to be asked again).",
    "edit_playbook": "Open the playbook in your editor, detached from this terminal: "
    "`editor` in ~/.config/cmk-up.toml, else $VISUAL, else $EDITOR, else xdg-open; "
    "terminal editors are refused.",
    **{
        f"site_{act}": "For the site window in front: "
        + site_action_help("SITE", act, ["sudo", "-n"], None)
        for act in ("restart", "apache", "cmk_r", "stop")
    },
    "site_deploy": "For the site window in front: start or stop cmk-dev-deploy, as the "
    "deploy button does (only in a Checkmk checkout of the site's branch).",
    "password_abort": "Leave cmk-up now: the run stops at this dialog, reverts what it "
    "created, and does not ask for root again.",
    "password_cancel": "Submit nothing - counts as a wrong try (three in all).",
    "pause_later": "Close this dialog; the pause stays and Enter still continues.",
    "ask_yes": "Answer yes.",
    "ask_no": "Answer no.",
    "problem_ok": "Close this warning; the details stay in the log tab and the Status tree.",
    "rebase_escape": "Abort before the rebase, keep a stopped one as it is, or close at the end;"
    " nothing while git runs.",
}


class TextualUI(UI):
    """The worker thread's side of the app.

    write/row/planned/status only queue; the app drains them on its own
    schedule, so a chatty child costs one repaint per tick instead of one per
    line. pause and sudo_password have to block, so those do hop threads.
    """

    keeps_debug: ClassVar[bool] = True
    has_site_windows: ClassVar[bool] = True

    def __init__(self, app: CmkUpApp) -> None:
        """The half of `app` that the worker thread talks to."""
        self.app = app
        # (kind, arguments) for the app's pump; see CmkUpApp._cu_pump for the kinds
        self.pending: deque[tuple[str, tuple[Any, ...]]] = deque()
        self.status_text = "starting"
        self._resume = threading.Event()
        self.requests: deque[ApplyRequest] = deque()  # the app's, for the worker's next pause
        self._password: queue.Queue[str | None] = queue.Queue()  # None: the user aborted
        self._answer: queue.Queue[bool] = queue.Queue()
        self._abort = False

    def call(self, func: Callable[..., object], *args: object, **kwargs: object) -> None:
        with suppress(RuntimeError):  # the app is gone (closed while the worker still ran)
            self.app.call_from_thread(func, *args, **kwargs)

    @override
    def write(self, text: RenderableType, *, debug: bool = False) -> None:
        self.pending.append(("log", (text, debug)))

    @override
    def row(self, row: Row) -> None:
        self.pending.append(("row", (row,)))

    @override
    def planned(self, items: list[tuple[tuple[str, ...], int]]) -> None:
        self.pending.append(("plan", (items,)))

    @override
    def demo(self, text: str, kind: str) -> None:
        self.pending.append(("demo", (text, kind)))
        time.sleep(typing_seconds(text, SETTINGS.demo_speed, kind))  # the app types meanwhile

    @override
    def complaint(self, text: str, kind: str) -> None:
        self.pending.append(("complaint", (text, kind)))

    @override
    def status(self, msg: str, *, live: bool = True) -> None:
        self.status_text = msg  # the app has no live display to get in the way

    @override
    def stop_status(self) -> None:
        pass

    @override
    def pause(self, stage: str, then: str, *, final: bool = False, keep: bool = False) -> bool:
        prompt = (
            "everything is up - Ctrl-K to leave it standing, Ctrl-Q to revert and leave"
            if final
            else f"{stage} done - Enter for the next step, Ctrl-Q to abort"
        )
        self._resume.clear()
        self.call(self.app.begin_pause, prompt, final=final)
        self._resume.wait()
        # a playbook added or changed meanwhile: applied right here, then the pause goes on
        while not self._abort and self.requests and self.on_request is not None:
            self._resume.clear()
            self.call(self.app.end_pause)
            self.on_request(self.requests.popleft())
            self.call(self.app.begin_pause, prompt, final=final)
            self._resume.wait()
        self.call(self.app.end_pause)
        if self._abort:
            raise KeyboardInterrupt
        return False  # the app sets opts.keep itself (Ctrl-K, k)

    def request(self, request: ApplyRequest) -> None:
        """The app's: apply a playbook at this pause."""
        self.requests.append(request)
        self._resume.set()

    @override
    def sudo_password(self, attempt: int) -> str | None:
        if self._abort:  # e.g. the undo after an abort at the dialog: do not ask again
            raise KeyboardInterrupt
        self.call(self.app.ask_password, attempt)
        if (password := self._password.get()) is None:
            raise KeyboardInterrupt
        return password

    def deliver_password(self, password: str | None) -> None:
        self._password.put(password)

    @override
    def ask(self, title: str, question: str, yes: str = "yes", no: str = "no") -> bool:
        if self._abort:
            raise KeyboardInterrupt
        self.call(self.app.ask_question, title, question, yes, no)
        return self._answer.get()

    def deliver_answer(self, yes: bool) -> None:
        self._answer.put(yes)

    @override
    def site_up(
        self,
        site: str,
        version: str,
        url: str,
        checkout: Path | None,
        log: Log,
        logins: tuple[Login, ...] = (),
    ) -> None:
        # priming asks through the dialog, which has to block this thread, not the app's
        log.sudo.prime(log)
        self.pending.append(("site_up", (site, version, url, checkout, log.sudo.prefix(), logins)))

    @override
    def site_ready(self, site: str) -> None:
        self.pending.append(("site_ready", (site,)))

    @override
    def problem(self, title: str, lines: list[str], implications: str, *, ok: bool = False) -> None:
        # a hop, not the queue: the dialog must be up before a pause that follows it
        self.call(self.app.show_problem, title, lines, implications, ok=ok)

    @override
    def site_down(self, site: str) -> None:
        self.pending.append(("site_down", (site,)))

    @override
    def stop_tails(self) -> None:
        pass  # the app tears its own windows down

    def resume(self) -> None:
        self._resume.set()

    def request_abort(self) -> None:
        self._abort = True
        self._resume.set()

    @override
    def abort_requested(self) -> bool:
        return self._abort


class PasswordScreen(ModalScreen[str | None]):
    """One masked field; Enter submits, Escape submits nothing (counts as a wrong try).

    Ctrl-C and Ctrl-Q leave cmk-up (None), Ctrl-Z suspends it: the field would
    otherwise take Ctrl-C as copy, and the app's keys do not reach a modal screen.
    """

    DEFAULT_CSS = """
    PasswordScreen { align: center middle; }
    #dialog { width: 60; height: auto; border: thick $accent; background: $surface; padding: 1 2; }
    #dialog Label { margin-bottom: 1; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False, tooltip=HELP["password_cancel"]),
        Binding(
            "ctrl+c,ctrl+q",
            "abort",
            "Quit",
            show=False,
            priority=True,
            tooltip=HELP["password_abort"],
        ),
        Binding(
            "ctrl+z",
            "app.suspend_process",
            "Suspend",
            show=False,
            priority=True,
            tooltip=HELP["suspend"],
        ),
    ]

    def __init__(self, attempt: int) -> None:
        """`attempt` counts from 0, so the dialog can say the last try was wrong."""
        super().__init__()
        self.attempt = attempt

    def compose(self) -> ComposeResult:
        again = " (try again)" if self.attempt else ""
        with Vertical(id="dialog"):
            yield Label(f"sudo password (for sites/versions/deploy){again}")
            yield Input(
                password=True,
                placeholder="password",
                id="password",
                tooltip=marked(
                    "Your own password for sudo. Checked with `sudo -S -p '' -v` (it goes "
                    f"in on stdin, never on a command line), refreshed every {Sudo.KEEPALIVE} s "
                    "the same way, kept in memory only; commands then run `sudo -n`."
                ),
            )
            yield Label("(needed only once, then kept alive)")
        yield Label(Text("Ctrl-C / Ctrl-Q: quit   Ctrl-Z: suspend", style="dim"))

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    def submit(self) -> None:
        """Enter is routed here by the app, which owns that key everywhere."""
        self.dismiss(self.query_one(Input).value)

    def action_cancel(self) -> None:
        self.dismiss("")

    def action_abort(self) -> None:
        self.dismiss(None)


class PauseScreen(ModalScreen[bool]):
    """Between phases: continue, or close it and look around (Enter still continues)."""

    DEFAULT_CSS = """
    PauseScreen { align: center middle; }
    #pause-dialog { width: 64; height: auto; border: thick $warning; background: $surface;
                    padding: 1 2; }
    #pause-dialog Label { margin-bottom: 1; }
    #pause-buttons { height: auto; align-horizontal: center; }
    #pause-buttons Button { margin: 0 1; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "later", "Not yet", show=False, tooltip=HELP["pause_later"]),
        # the app's own do not reach through a modal screen
        Binding("ctrl+q", "app.quit_undo", "Quit + revert", show=False, tooltip=HELP["quit_undo"]),
        Binding("ctrl+k", "app.quit_keep", "Quit, keep", show=False, tooltip=HELP["quit_keep"]),
    ]

    def __init__(self, prompt: str) -> None:
        """`prompt` says what the pause is waiting for."""
        super().__init__()
        self.prompt = prompt

    def compose(self) -> ComposeResult:
        with Vertical(id="pause-dialog"):
            yield Label(self.prompt)
            with Horizontal(id="pause-buttons"):
                yield Button(
                    "continue",
                    variant="primary",
                    id="pause-continue",
                    tooltip=marked("Go on with the next phase - the same as Enter."),
                )
                yield Button("not yet", id="pause-later", tooltip=marked(HELP["pause_later"]))

    def on_mount(self) -> None:
        self.query_one("#pause-continue", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "pause-continue")

    def action_later(self) -> None:
        self.dismiss(result=False)


class AskScreen(ConfirmScreen):
    """A yes/no decision the run waits for: y / Enter on yes, n / Esc."""

    DEFAULT_CSS = """
    AskScreen > Vertical { width: 80; max-width: 100%; }
    AskScreen Label { width: 1fr; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "answer(True)", "Yes", show=False, tooltip=HELP["ask_yes"]),
        Binding("n,escape", "answer(False)", "No", show=False, tooltip=HELP["ask_no"]),
        # the app's own do not reach through a modal screen
        Binding("ctrl+q", "app.quit_undo", "Quit + revert", show=False, tooltip=HELP["quit_undo"]),
        Binding("ctrl+k", "app.quit_keep", "Quit, keep", show=False, tooltip=HELP["quit_keep"]),
    ]

    def __init__(self, title: str, question: str, yes: str = "yes", no: str = "no") -> None:
        """`question` is answered with yes or no, the buttons saying `yes` and `no`."""
        super().__init__(question, title=f"? {title}", yes=yes, no=no, variant="warning")


class _YamlTree(DirectoryTree):
    """Directories and playbooks only."""

    def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
        return [
            p
            for p in paths
            if not p.name.startswith(".") and (p.is_dir() or p.suffix in (".yaml", ".yml"))
        ]


class ChangesScreen(ModalScreen["tuple[str, bool] | None"]):
    """The playbook changed on disk: the diff, on_conflict, apply or not now - and, while
    cmk-dev-deploy runs for a site, whether to hold it during the apply."""

    DEFAULT_CSS = """
    ChangesScreen { align: center middle; }
    #changes-dialog { width: 110; max-width: 100%; height: 80%; border: thick $warning;
                      background: $surface; padding: 1 2; }
    #changes-summary { height: auto; max-height: 12; margin-bottom: 1; overflow-y: auto; }
    #changes-diff { height: 1fr; }
    #changes-options { height: auto; margin-top: 1; }
    #changes-deploying { color: $warning; margin-top: 1; }
    #changes-buttons { height: auto; align-horizontal: center; }
    #changes-buttons Button { margin: 0 1; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "later", "Not now", show=False, tooltip=HELP["changes_later"]),
        Binding("ctrl+q", "app.quit_undo", "Quit + revert", show=False, tooltip=HELP["quit_undo"]),
        Binding("ctrl+k", "app.quit_keep", "Quit, keep", show=False, tooltip=HELP["quit_keep"]),
    ]

    def __init__(
        self, diff: Text, deploying: Sequence[str] = (), summary: Text | None = None
    ) -> None:
        """`diff`: playbook_diff of what the session applied and what the files say now;
        `deploying`: the sites cmk-dev-deploy runs for; `summary`: summary_text of it."""
        super().__init__()
        self.diff, self.deploying, self.summary = diff, list(deploying), summary or Text()

    def compose(self) -> ComposeResult:
        with Vertical(id="changes-dialog"):
            yield Label(Text("the playbook changed", style="bold"))
            if self.summary:
                yield Static(self.summary, id="changes-summary")
            log = RichLog(id="changes-diff", markup=False, wrap=False)
            log.write(self.diff)
            yield log
            yield Label(
                Text(
                    "apply re-runs the playbook on the sites as they stand; what the new "
                    "version no longer declares stays until the revert",
                    style="dim",
                )
            )
            if self.deploying:
                yield Label(Text(deploying_warning(self.deploying)), id="changes-deploying")
            with Horizontal(id="changes-options"):
                with RadioSet(id="changes-conflict"):
                    for mode in CONFLICT_MODES:
                        yield RadioButton(f"on_conflict: {mode}", value=mode == "overwrite")
                if self.deploying:
                    yield Checkbox("hold cmk-dev-deploy meanwhile", value=True, id="changes-hold")
            with Horizontal(id="changes-buttons"):
                yield Button("apply", variant="warning", id="changes-apply")
                yield Button("not now", id="changes-no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        index = self.query_one("#changes-conflict", RadioSet).pressed_index
        hold = bool(self.deploying) and self.query_one("#changes-hold", Checkbox).value
        apply = event.button.id == "changes-apply"
        self.dismiss((CONFLICT_MODES[max(index, 0)], hold) if apply else None)

    def action_later(self) -> None:
        self.dismiss(None)


class AddScreen(ModalScreen["ApplyRequest | None"]):
    """A playbook for the running session: the file, on_conflict, verify; Esc cancels."""

    DEFAULT_CSS = """
    AddScreen { align: center middle; }
    #add-dialog { width: 90; max-width: 100%; height: 80%; border: thick $accent;
                  background: $surface; padding: 1 2; }
    #add-tree { height: 1fr; }
    #add-where { height: auto; }
    #add-where Button { min-width: 6; margin-right: 1; }
    #add-dir { width: 1fr; height: 3; content-align: left middle; color: $text-muted; }
    #add-options { height: auto; margin-top: 1; }
    #add-options RadioSet { width: auto; margin-right: 2; }
    #add-buttons { height: auto; align-horizontal: center; }
    #add-buttons Button { margin: 0 1; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Cancel", show=False, tooltip=HELP["add_cancel"]),
        Binding("backspace", "up", "Up", show=False, tooltip=HELP["add_up"]),
        # the app's own do not reach through a modal screen
        Binding("ctrl+q", "app.quit_undo", "Quit + revert", show=False, tooltip=HELP["quit_undo"]),
        Binding("ctrl+k", "app.quit_keep", "Quit, keep", show=False, tooltip=HELP["quit_keep"]),
    ]

    def __init__(self, start: Path, on_conflict: str) -> None:
        """Browse from `start` (a typed path starts there too); `on_conflict` preselected."""
        super().__init__()
        self.start, self.on_conflict = start, on_conflict

    def compose(self) -> ComposeResult:
        with Vertical(id="add-dialog"):
            yield Label(Text("+ add a playbook to this session", style="bold"))
            with Horizontal(id="add-where"):
                yield Button("⬆ ..", id="add-up", tooltip=HELP["add_up"])
                yield Label(hint_path(self.start), id="add-dir")
            yield _YamlTree(self.start, id="add-tree")
            yield Input(placeholder="playbook path (or pick one above)", id="add-path")
            with Horizontal(id="add-options"):
                with RadioSet(id="add-conflict"):
                    for mode in CONFLICT_MODES:
                        yield RadioButton(f"on_conflict: {mode}", value=mode == self.on_conflict)
                yield Checkbox("verify", id="add-verify")
            with Horizontal(id="add-buttons"):
                yield Button("add", variant="primary", id="add-ok")
                yield Button("cancel", id="add-no")

    def on_directory_tree_file_selected(self, event: DirectoryTree.FileSelected) -> None:
        self.query_one("#add-path", Input).value = str(event.path)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._cu_add()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "add-up":
            self.action_up()
        elif event.button.id == "add-ok":
            self._cu_add()
        else:
            self.dismiss(None)

    def action_up(self) -> None:
        """The tree one folder up."""
        tree = self.query_one("#add-tree", _YamlTree)
        tree.path = Path(tree.path).parent
        self.query_one("#add-dir", Label).update(hint_path(Path(tree.path)))

    def _cu_add(self) -> None:
        given = self.query_one("#add-path", Input).value.strip()
        path = (self.start / Path(given).expanduser()) if given else None
        if path is None or not path.is_file():
            self.notify(f"no such playbook: {given or '(none)'}", severity="warning")
            return
        index = self.query_one("#add-conflict", RadioSet).pressed_index
        self.dismiss(
            ApplyRequest(
                (path,),
                CONFLICT_MODES[max(index, 0)],
                verify=self.query_one("#add-verify", Checkbox).value,
            )
        )

    def action_cancel(self) -> None:
        self.dismiss(None)


START_RM: Final = (  # the start dialog's removal choices and what each adds to the command line
    ("keep sites and versions", ()),
    ("rm sites (--rm=sites)", ("--rm=sites",)),
    ("rm sites and versions (--rm=all)", ("--rm=all",)),
)


class StartApp(App["list[str] | None"]):
    """`cmk-up` without a playbook: recent, shipped and browsed playbooks to tick (several
    merge, in the order ticked), a removal and deploy; the answer is more command line."""

    TITLE = "cmk-up"
    CSS = """
    Screen { padding: 1 2; }
    #start-lists { height: 1fr; }
    #start-lists > Vertical { width: 1fr; }
    #start-picks, #start-tree { height: 1fr; }
    #start-where { height: auto; }
    #start-where Button { min-width: 6; margin-right: 1; }
    #start-dir { width: 1fr; height: 3; content-align: left middle; color: $text-muted; }
    #start-options { height: auto; margin-top: 1; }
    #start-options RadioSet { width: 44; margin-right: 2; }
    #start-buttons { height: auto; align-horizontal: center; }
    #start-buttons Button { margin: 0 1; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,ctrl+q", "quit", "Quit"),
        Binding("backspace", "up", "Up", show=False),
    ]

    def __init__(self, recent: Sequence[str], examples: Mapping[str, Path], start: Path) -> None:
        """`recent`: recent_playbooks(); `examples`: example_playbooks(); browse from `start`."""
        super().__init__()
        self.picks = [(tilde(entry), entry) for entry in recent] + [
            (f"example: {name}", str(path)) for name, path in examples.items()
        ]
        self.start = start

    def compose(self) -> ComposeResult:
        yield Label(Text("cmk-up: what to run", style="bold"))
        with Horizontal(id="start-lists"):
            with Vertical():
                yield Label("tick playbooks - several merge, in the order ticked")
                yield SelectionList[str](*self.picks, id="start-picks")
            with Vertical():
                with Horizontal(id="start-where"):
                    yield Button("⬆ ..", id="start-up")
                    yield Label(hint_path(self.start), id="start-dir")
                yield _YamlTree(self.start, id="start-tree")
        with Horizontal(id="start-options"):
            with RadioSet(id="start-rm"):
                for index, (label, _) in enumerate(START_RM):
                    yield RadioButton(label, value=index == 0)
            yield Checkbox("deploy (--deploy=watch)", id="start-deploy")
        with Horizontal(id="start-buttons"):
            yield Button("run", variant="primary", id="start-run")
            yield Button("quit", id="start-quit")

    def on_directory_tree_file_selected(self, event: DirectoryTree.FileSelected) -> None:
        """A browsed file joins the list, ticked."""
        picks, value = self.query_one("#start-picks", SelectionList), str(event.path.resolve())
        if value not in {pick for _, pick in self.picks}:
            self.picks.append((tilde(value), value))
            picks.add_option((tilde(value), value))
        picks.select(value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        {"start-up": self.action_up, "start-run": self.run_chosen}.get(
            event.button.id or "", lambda: self.exit(None)
        )()

    def action_up(self) -> None:
        """The tree one folder up."""
        tree = self.query_one("#start-tree", _YamlTree)
        tree.path = Path(tree.path).parent
        self.query_one("#start-dir", Label).update(hint_path(Path(tree.path)))

    def run_chosen(self) -> None:
        """Leave with the command line the choices add, unless there is nothing to do."""
        rm = START_RM[max(self.query_one("#start-rm", RadioSet).pressed_index, 0)][1]
        picked = self.query_one("#start-picks", SelectionList).selected
        deploy = ["--deploy=watch"] if self.query_one("#start-deploy", Checkbox).value else []
        if not picked and not rm:
            self.notify("tick a playbook or a removal", severity="warning")
            return
        self.exit([*picked, *rm, *deploy])


class ProblemScreen(ModalScreen[None]):
    """Something failed: what, and what it means for the run - or, `ok`, the playbook is
    through (green)."""

    DEFAULT_CSS = """
    ProblemScreen { align: center middle; }
    #problem-dialog { width: 90; max-width: 100%; height: auto; max-height: 90%;
                      border: thick $error; background: $surface; padding: 1 2; }
    #problem-dialog Label { margin-bottom: 1; width: 1fr; }  /* 1fr: long text wraps */
    #problem-title { text-style: bold; color: $error; }
    #problem-lines { height: auto; max-height: 16; margin-bottom: 1; }
    #problem-buttons { height: auto; align-horizontal: center; }
    #problem-dialog.-ok { border: thick $success; }
    #problem-dialog.-ok #problem-title { color: $success; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "close", "Close", show=False, tooltip=HELP["problem_ok"]),
        Binding("ctrl+q", "app.quit_undo", "Quit + revert", show=False, tooltip=HELP["quit_undo"]),
        Binding("ctrl+k", "app.quit_keep", "Quit, keep", show=False, tooltip=HELP["quit_keep"]),
    ]

    def __init__(
        self, title: str, lines: list[str], implications: str, *, ok: bool = False
    ) -> None:
        """`lines` say what went wrong, `implications` what that means for the run."""
        super().__init__()
        self.title_text, self.lines, self.implications = title, lines, implications
        self.ok = ok

    def compose(self) -> ComposeResult:
        with Vertical(id="problem-dialog", classes="-ok" if self.ok else ""):
            yield Label(Text(f"{'✓' if self.ok else '⚠'} {self.title_text}"), id="problem-title")
            with VerticalScroll(id="problem-lines"):
                yield Static(Text("\n".join(self.lines)))
            yield Label(Text(self.implications))
            with Horizontal(id="problem-buttons"):
                yield Button(
                    "ok",
                    variant="success" if self.ok else "error",
                    id="problem-ok",
                    tooltip=marked(HELP["problem_ok"]),
                )

    def on_mount(self) -> None:
        self.query_one("#problem-ok", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class RebaseScreen(ModalScreen[str]):
    """The site window's rebase: git's output (stderr red) and the buttons each step asks
    with; dismissed with what came of it."""

    DEFAULT_CSS = """
    RebaseScreen { align: center middle; }
    #rebase-dialog { width: 110; max-width: 100%; height: auto; max-height: 90%;
                     border: thick $warning; background: $surface; padding: 1 2; }
    #rebase-title { text-style: bold; color: $warning; margin-bottom: 1; }
    #rebase-log { height: 16; }
    #rebase-busy { height: 1; margin-bottom: 1; color: $warning; }
    #rebase-buttons { height: auto; align-horizontal: center; }
    #rebase-buttons Button { margin: 0 1; }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "escape", "Close", show=False, tooltip=HELP["rebase_escape"]),
    ]

    def __init__(self, site: str, checkout: Path, commit_file: Path) -> None:
        """Rebase `checkout` onto the commit named in `commit_file`."""
        super().__init__()
        self.site, self.checkout, self.commit_file = site, checkout, commit_file
        self._answer: asyncio.Future[str] | None = None
        self._escape = ""
        self._git_now = ""  # the git command that runs now, for the spinner
        self._tick = 0

    def compose(self) -> ComposeResult:
        with Vertical(id="rebase-dialog"):
            yield Label(
                Text(f"rebase {tilde(self.checkout)} onto {self.site}'s build"), id="rebase-title"
            )
            yield RichLog(id="rebase-log", wrap=True, markup=False, highlight=False)
            yield Label(id="rebase-busy")
            yield Horizontal(id="rebase-buttons")

    def on_mount(self) -> None:
        self.set_interval(0.1, self._spin)
        self.run_worker(self._run(), exclusive=True)

    def _spin(self) -> None:
        self._tick += 1
        self.query_one("#rebase-busy", Label).update(
            f"{SPINNER[self._tick % len(SPINNER)]} {self._git_now} …" if self._git_now else ""
        )

    async def _run(self) -> None:
        self.dismiss(await self._steps())

    def _say(self, text: str, style: str = "") -> None:
        self.query_one("#rebase-log", RichLog).write(Text(text, style=style))

    async def _git(self, argv: list[str], *, echo: bool = True) -> tuple[int, str]:
        """Run `argv` in the checkout, its output into the log; its exit code and stdout."""
        log = self.query_one("#rebase-log", RichLog)
        if echo:
            self._say(help_command(argv), "dim")
        self._git_now = " ".join(argv[:2])
        self._spin()
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=self.checkout,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "GIT_EDITOR": "true", "GIT_TERMINAL_PROMPT": "0"},
            start_new_session=True,  # nothing may prompt on the terminal Textual owns
        )
        out: list[str] = []

        async def pump(stream: asyncio.StreamReader | None, *, err: bool) -> None:
            while stream and (raw := await stream.readline()):
                line = raw.decode(errors="replace").rstrip("\n")
                if not err:
                    out.append(line)
                if echo:
                    log.write(
                        Text(clean_line(line).plain, style="red") if err else clean_line(line)
                    )

        await asyncio.gather(pump(proc.stdout, err=False), pump(proc.stderr, err=True))
        rc = await proc.wait()
        self._git_now = ""
        self._spin()  # gone before the next buttons come
        return rc, "\n".join(out)

    async def _ask(self, *choices: tuple[str, str], escape: str) -> str:
        """Buttons (key, label), the first focused; the key of the one pressed (Esc: `escape`)."""
        row = self.query_one("#rebase-buttons", Horizontal)
        await row.remove_children()
        await row.mount_all(Button(label, id=f"rebase-{key}") for key, label in choices)
        row.children[0].focus()
        self._answer, self._escape = asyncio.get_running_loop().create_future(), escape
        answer = await self._answer
        self._answer = None
        await row.remove_children()
        return answer

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self._answer is not None and not self._answer.done():
            self._answer.set_result((event.button.id or "").removeprefix("rebase-"))

    def action_escape(self) -> None:  # nothing while git runs
        if self._answer is not None and not self._answer.done():
            self._answer.set_result(self._escape)

    async def _end(self, said: str, *, ok: bool = False) -> str:
        self._say(f"{'✓' if ok else '✗'} {said}", "green" if ok else "red")
        await self._ask(("ok", "ok"), escape="ok")
        return said

    async def _stopped(self) -> list[str]:
        """What a rebase, merge or cherry-pick that waits for someone left in the checkout."""
        _, paths = await self._git(rebase_argvs("", "")["stopped"], echo=False)
        return [p for p in paths.splitlines() if (self.checkout / p).exists()]

    async def _steps(self) -> str:
        """The rebase from reading the site's commit to the last button; what came of it."""
        try:
            return await self._rebase(*await self._ready())
        except _RebaseEnd as ended:
            return await self._end(ended.said, ok=ended.ok)

    async def _ready(self) -> tuple[str, str, list[str]]:
        """The site's commit, where the checkout's own commits start, the conflicts a rebase
        would meet; `_RebaseEnd` when there is nothing to rebase or it cannot be done now."""
        try:
            base = self.commit_file.read_text().strip()
        except OSError as exc:
            raise _RebaseEnd(f"no commit for {self.site}'s build: {exc}") from exc
        argv = rebase_argvs(base, "")
        for step in ("fetch", "show"):
            if (await self._git(argv[step]))[0]:
                raise _RebaseEnd(f"git {step} failed")
        if stopped := await self._stopped():
            raise _RebaseEnd(f"something waits to be finished first: {', '.join(stopped)}")
        rc, upstream = await self._git(argv["merge_base"], echo=False)
        if rc:
            raise _RebaseEnd("the checkout's branch has no upstream to start from")
        rc, on_base = await self._git(argv["on_base"], echo=False)
        later = not rc and not (await self._git(rebase_argvs(on_base, upstream)["behind"]))[0]
        merge_base = (on_base if later else upstream).strip()
        argv = rebase_argvs(base, merge_base)
        if not any([(await self._git(argv[s], echo=False))[0] for s in ("contains", "behind")]):
            raise _RebaseEnd(f"already there: the checkout starts at {base[:11]}", ok=True)
        rc, tree = await self._git(argv["dry_run"], echo=False)
        if rc > 1:
            raise _RebaseEnd("the dry run (git merge-tree) failed")
        return base, merge_base, list(itertools.takewhile(bool, tree.splitlines()[1:]))

    async def _rebase(self, base: str, merge_base: str, conflicts: list[str]) -> str:
        """Asks, rebases, and on a conflict asks again: abort it or leave it stopped."""
        argv = rebase_argvs(base, merge_base)
        self._say(
            f"conflicts expected in: {', '.join(conflicts)}"
            if conflicts
            else "no conflict expected",
            "yellow" if conflicts else "green",
        )
        choices = (("abort", "abort"), ("go", "go ahead"))  # the first one is focused
        if await self._ask(*(choices if conflicts else choices[::-1]), escape="abort") != "go":
            return "not rebased"
        if not (await self._git(argv["rebase"]))[0]:
            raise _RebaseEnd(f"rebased onto {base[:11]}", ok=True)
        if not await self._stopped():
            raise _RebaseEnd("git rebase failed, nothing changed")
        kept = ("abort_rebase", "abort rebase"), ("keep", "keep it, I'll handle it")
        if await self._ask(*kept, escape="keep") == "keep":
            return f"stopped on a conflict, left for you in {tilde(self.checkout)}"
        if (await self._git(argv["abort"]))[0]:
            raise _RebaseEnd("git rebase --abort failed")
        raise _RebaseEnd("rebase aborted, the checkout is as it was")


class _RebaseEnd(Exception):
    """Ends `RebaseScreen`'s steps: what to say, and whether that is a success."""

    def __init__(self, said: str, *, ok: bool = False) -> None:
        super().__init__(said)
        self.said, self.ok = said, ok


TERMINAL_EDITORS = frozenset(
    {"vi", "vim", "nvim", "nano", "micro", "hx", "helix", "emacs", "joe", "mcedit"}
)


def editor_command(configured: str | None) -> list[str]:
    """The config file's `editor`, else $VISUAL, else $EDITOR, else the desktop's default."""
    for candidate in (configured, os.environ.get("VISUAL"), os.environ.get("EDITOR")):
        if candidate and candidate.strip():
            return shlex.split(candidate)
    return ["xdg-open"]


def open_in_editor(command: list[str], path: Path) -> None:
    """Start the editor on the file, detached: the TUI keeps the terminal.

    A terminal editor cannot be detached from the terminal it needs, so that is
    refused with the hint instead of started headless.
    """
    if Path(command[0]).name in TERMINAL_EDITORS:
        raise CmkUpError(
            f"{Path(command[0]).name} needs a terminal - set `editor` in {CONFIG_PATH} to a GUI one"
        )
    subprocess.Popen(
        [*command, str(path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def merged_setting(old: object, new: object, mode: str) -> tuple[object, str, str]:
    """A global setting's value after the playbook's, plus the row's action and note.

    A mapping on both sides merges entry by entry (custom icons, log levels); `mode`
    (on_conflict) decides what both declare differently; action "conflict" for fail.

    >>> merged_setting(MISSING, 1, "skip")
    (1, 'created', '')
    >>> merged_setting({"a": 1, "b": 2}, {"b": 3, "c": 4}, "skip")
    ({'a': 1, 'b': 2, 'c': 4}, 'updated', 'added c; kept b')
    >>> merged_setting({"a": 1, "b": 2}, {"b": 3}, "overwrite")
    ({'a': 1, 'b': 3}, 'updated', 'replaced b')
    >>> merged_setting({"a": 1}, {"a": 1}, "fail")
    ({'a': 1}, 'skipped', 'already correct')
    >>> merged_setting({"a": 1, "b": 2}, {"a": 1}, "fail")
    ({'a': 1, 'b': 2}, 'skipped', 'already correct')
    >>> merged_setting(True, False, "skip")
    (True, 'skipped', '')
    >>> merged_setting(True, False, "fail")[1]
    'conflict'
    """
    if old is MISSING:
        return new, "created", ""
    if old == new:
        return old, "skipped", "already correct"
    if not (isinstance(old, dict) and isinstance(new, dict)):
        return {"fail": (old, "conflict", ""), "skip": (old, "skipped", "")}.get(
            mode, (new, "updated", "")
        )
    clash = sorted(key for key in new if key in old and old[key] != new[key])
    if clash and mode == "fail":
        return old, "conflict", ", ".join(clash)
    added = sorted(key for key in new if key not in old)
    merged = {**old, **{k: v for k, v in new.items() if k in added or mode == "overwrite"}}
    notes = (
        f"added {', '.join(added)}" if added else "",
        f"{'replaced' if mode == 'overwrite' else 'kept'} {', '.join(clash)}" if clash else "",
    )
    note = "; ".join(n for n in notes if n) or "already correct"
    return merged, "skipped" if merged == old else "updated", note


def enrolled_setting(value: object) -> object:
    """A global setting as a playbook writes it: what holds a tuple (YAML has none) as
    value_raw, as deep inside its mappings as possible.

    >>> enrolled_setting({"wiki": {"url": ("u", "_blank")}, "plain": {"icon": "x"}})
    {'wiki': {'url': {'value_raw': "('u', '_blank')"}}, 'plain': {'icon': 'x'}}
    """
    if isinstance(value, dict):
        return {key: enrolled_setting(item) for key, item in value.items()}
    return {"value_raw": repr(value)} if _has_tuple(value) else value


def mk_text(settings: dict[str, Any]) -> str:
    """A global.mk with `settings`, sorted, under cmk-up's header."""
    return "# Written by cmk-up\n" + "".join(
        f"{key} = {value!r}\n" for key, value in sorted(settings.items())
    )


def parse_mk(text: str, what: str) -> dict[str, Any]:
    """A Checkmk .mk settings file as the `key = literal` lines it is made of.

    Checkmk writes global.mk as plain assignments of Python literals, so reading it
    needs no interpreter: anything else is reported as a ValueError, not run.
    """
    try:
        tree = ast.parse(text, what)
    except SyntaxError as exc:
        raise ValueError(f"line {exc.lineno}: {exc.msg}") from exc
    settings: dict[str, Any] = {}
    for stmt in tree.body:
        match stmt:
            case ast.Assign(targets=[ast.Name(id=key)], value=value):
                try:
                    settings[key] = ast.literal_eval(value)
                except ValueError as exc:
                    raise ValueError(f"line {stmt.lineno}: {key} is not a literal") from exc
            case _:
                raise ValueError(f"line {stmt.lineno}: not a `key = value` assignment")
    return settings


def export_pane(site: str, pane: str, lines: Iterable[str]) -> Path:
    """Dump a site window pane into the current directory - fixed name, for debugging."""
    target = Path.cwd() / f"cmk-up-{site}-{pane}-{time.strftime('%Y%m%d-%H%M%S')}.log"
    target.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return target


@dataclass
class _SiteWindow:
    """One site's tab: its tail, its deploy watcher, what may run in it, and what it showed."""

    site: str
    version: str
    prefix: list[str]  # the sudo prefix that was primed when the site came up
    checkout: Path | None  # where cmk-dev-deploy runs from, if it can from here
    tail: Tail | None = None
    watcher: Watcher | None = None
    busy: bool = False  # one command at a time per site
    failed: bool = False  # the last start or restart failed: a red tab
    auto_deployed: bool = False  # --deploy=watch pressed deploy already
    # the panes' lines as plain text, for the export buttons
    log_lines: deque[str] = field(default_factory=lambda: deque(maxlen=LOG_LINES))
    deploy_lines: deque[str] = field(default_factory=lambda: deque(maxlen=LOG_LINES))
    deploy_state: str = ""  # deploy_phase: "deploying …" / "watching" / "" (stopped)
    levels: Counter[str] = field(default_factory=Counter)  # log_level of the site log lines


def _already(row: Row) -> bool:
    """A row that changed nothing because it was already so."""
    return row.action in ALREADY_ACTIONS or row.note == "already correct"


@dataclass
class _Group:
    """One kind of object in the status view: its node and how far it has got."""

    node: TreeNode[Any]
    name: str
    stage: str
    expected: int = 0  # what the forecast said
    leaves: dict[str, str] = field(default_factory=dict)  # ident -> LEAF_STYLE key
    extra: int = 0  # bulk rows and leaves past the cap: counted, not shown
    extra_done: int = 0
    seconds: float = 0.0  # what its rows took, see _cu_place

    @property
    def done(self) -> int:
        return sum(state in ("done", "already") for state in self.leaves.values()) + self.extra_done

    @property
    def total(self) -> int:
        # reconciled, never trusted: a wrong forecast shows a different total
        return max(self.expected, len(self.leaves) + self.extra)


class CmkUpCommands(Provider):
    """Ctrl-P: every cmk-up action and every site window control, with the command it runs."""

    def _commands(self) -> list[tuple[str, str, Callable[[], object]]]:
        app = self.app
        if not isinstance(app, CmkUpApp):
            return []
        general = [
            ("next step", "next_step", app.action_next_step),
            ("leave - revert first", "quit_undo", app.action_quit_undo),
            ("leave - keep everything", "quit_keep", app.action_quit_keep),
            ("toggle keep at the end", "toggle_keep", app.action_toggle_keep),
            ("toggle debug lines", "toggle_debug", app.action_toggle_debug),
            ("filter the log", "filter", app.action_filter),
            ("show the log", "show_log", app.action_show_log),
            ("next site window", "next_site", app.action_next_site),
            ("edit the playbook", "edit_playbook", app.action_edit_playbook),
            ("add a playbook", "add_playbook", app.action_add_playbook),
            ("feedback", "feedback", app.action_feedback),
            ("help panel", "toggle_help", app.action_toggle_help),
        ]
        return [
            *((name, HELP[key], action) for name, key, action in general),
            *(
                (
                    f"{site}: {label}",
                    site_action_help(site, act, window.prefix, window.checkout),
                    lambda site=site, act=act: app.site_action(site, act),
                )
                for site, window in app.site_windows().items()
                for act, label in (
                    *SITE_ACTIONS,
                    ("clear_log", "clear site log"),
                    ("export_log", "save logs to file"),
                    *(
                        (
                            ("deploy", "deploy / stop"),
                            ("redeploy", "redeploy everything changed"),
                            ("clear_deploy", "clear deploy log"),
                            ("export_deploy", "save deploy to file"),
                            ("rebase", "rebase checkout onto site"),
                        )
                        if window.checkout
                        else ()
                    ),
                )
            ),
        ]

    async def discover(self) -> Hits:
        for name, text, action in self._commands():
            yield DiscoveryHit(name, action, help=marked(text).markup)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for name, text, action in self._commands():
            if (score := matcher.match(name)) > 0:
                yield Hit(score, matcher.highlight(name), action, help=marked(text).markup)


def tipped[W: Widget](widget: W, tip: str) -> W:
    """The widget with a tooltip, for widgets whose constructor takes none."""
    widget.tooltip = marked(tip)
    return widget


class CmkUpApp(FramedApp):
    TOOL = "cmk-up"
    FEEDBACK_WAYS = FEEDBACK_WAYS
    COMMANDS: ClassVar[set[type[Provider] | Callable[[], type[Provider]]]] = App.COMMANDS | {
        CmkUpCommands
    }
    CSS = (
        HEADER_CSS
        + FEEDBACK_CSS
        + """
    #main { width: 1fr; }
    #side { width: 56; }
    #status-box { height: 1fr; border: round $accent; padding: 0 1; }
    #playbook { height: 1; }
    #status-box.paused { border: round $warning; }
    #status-box.finished { border: round $success; }
    #activity { width: 1fr; height: auto; max-height: 3; }
    #state { height: 1fr; }
    #details { height: auto; max-height: 8; margin-top: 1; }
    #filter { display: none; }
    #filter.shown { display: block; }
    .site-link { height: 1; margin: 0 1; }
    .site-buttons { height: 1; }
    .site-buttons Button { height: 1; border: none; margin: 0 1; min-width: 12; }
    .site-buttons Checkbox { height: 1; border: none; padding: 0; margin: 0 1; }
    .site-buttons .pane-tool { background: $panel; color: $text-muted; text-style: none; }
    .site-buttons .pane-tool:hover { background: $primary; color: $text; }
    .site-buttons .deploy { width: 15; }  /* a label change does not resize a button */
    .site-buttons .deploy-state { width: 1fr; height: 1; content-align: left middle; }
    .site-buttons .deploy-state.-flash { background: $success 60%; }
    Tab.-flash { background: $success; color: $text; }
    .site-buttons .row-gap { width: 1fr; height: 1; }
    .site-buttons .deploy-hint {
        width: 1fr; height: 1; content-align: left middle; color: $text-muted;
    }
    .site-logs { height: 1fr; }
    #demoview { height: 1fr; }
    #demo-controls { height: 1; }
    #demo-controls Button { height: 1; border: none; min-width: 14; margin: 0 1; }
    #demo-typing { height: auto; }
    #complainview { height: 1fr; }
    #complain-legend { height: 1; color: $text-muted; }
    .site-logs .site-log { height: 1fr; border: round $accent; }
    .site-logs Collapsible { height: 16; padding: 0; border-top: none; }
    .site-logs Collapsible.-collapsed { height: auto; }
    .site-logs Collapsible > Contents { height: 1fr; padding: 0; }
    """
    )
    BINDINGS: ClassVar[list[BindingType]] = [
        # priority: a focused tree or table would otherwise eat the step key.
        # Leaving is deliberate and takes a modifier - Enter and Escape must
        # never be able to tear a site down by accident.
        Binding("enter", "next_step", "Next step", priority=True, tooltip=HELP["next_step"]),
        Binding(
            "space",
            "next_step_space",
            "Next step",
            priority=True,
            show=False,
            tooltip=HELP["next_step"],
        ),
        Binding("ctrl+q", "quit_undo", "Quit + revert", tooltip=HELP["quit_undo"]),
        Binding("ctrl+k", "quit_keep", "Quit, keep", tooltip=HELP["quit_keep"]),
        Binding(
            "ctrl+z",
            "suspend_process",
            "Suspend",
            show=False,
            priority=True,
            tooltip=HELP["suspend"],
        ),
        # h too: terminals take F1 for their own help, some keyboards never deliver a plain ?
        Binding("f1,question_mark,h", "toggle_help", "Help", tooltip=HELP["toggle_help"]),
        Binding("k", "toggle_keep", "Keep", tooltip=HELP["toggle_keep"]),
        Binding("d", "toggle_debug", "Debug", tooltip=HELP["toggle_debug"]),
        Binding("slash", "filter", "Filter", tooltip=HELP["filter"]),
        Binding("escape", "clear_filter", "Clear filter", show=False, tooltip=HELP["clear_filter"]),
        Binding("l", "show_log", "Log", tooltip=HELP["show_log"]),
        # capitals: nothing else uses them, and they act on the site window in front
        Binding("R", "site('restart')", "Restart site", show=False, tooltip=HELP["site_restart"]),
        Binding("A", "site('apache')", "Restart apache", show=False, tooltip=HELP["site_apache"]),
        Binding("C", "site('cmk_r')", "cmk -R", show=False, tooltip=HELP["site_cmk_r"]),
        Binding("S", "site('stop')", "Stop site", show=False, tooltip=HELP["site_stop"]),
        Binding("D", "site('deploy')", "Deploy watcher", show=False, tooltip=HELP["site_deploy"]),
        Binding("s", "next_site", "Next site window", show=False, tooltip=HELP["next_site"]),
        Binding(
            "e", "edit_playbook", "Edit the playbook", show=False, tooltip=HELP["edit_playbook"]
        ),
        Binding("a", "add_playbook", "Add a playbook", show=False, tooltip=HELP["add_playbook"]),
    ]

    def __init__(self, opts: argparse.Namespace, prepared: Prepared | None = None) -> None:
        """Run `opts` in the app; `prepared` is what prepare() already checked on the terminal."""
        super().__init__()
        self.opts = opts
        self.prepared = prepared
        self.ui = TextualUI(self)
        self.run_log = Log(verbose=opts.verbose, ui=self.ui)
        self.rows: list[Row] = []
        self.exit_code: int | None = None
        self._cu_lines: deque[tuple[Any, bool]] = deque(maxlen=LOG_LINES)
        self._cu_filter = ""
        self._cu_stages: dict[str, TreeNode[Any]] = {}
        self._cu_groups: dict[tuple[str, str], _Group] = {}
        self._cu_leaf_nodes: dict[tuple[str, str, str], TreeNode[Any]] = {}
        self._cu_rows_of: dict[tuple[str, ...], list[Row]] = {}
        self._cu_selected: tuple[str, ...] | None = None  # the item the details describe
        self._cu_activity = ""
        self._cu_clock = ""
        self._cu_paused = False
        self._cu_final_pause = False
        self._cu_pause_prompt = ""
        self._cu_leaving = False  # a quit key was pressed; do not wait again
        self._cu_finished = False
        self._cu_findings = 0  # complaints so far, on the findings tab
        # the playbook's files as the session applied them, and newer texts not applied yet
        self._cu_watched = file_texts(sorted(PLAYBOOK_FILES))
        self._cu_changed: dict[Path, str] = {}
        # PLAYBOOK_FILES when the run's playbook went to be re-applied: what it reads anew
        self._cu_known: frozenset[Path] | None = None

        # sites whose cmk-dev-deploy waits for an apply, and whether it was watching
        self._cu_held: dict[str, bool] = {}
        self._cu_spin = 0
        self._cu_ticks = 0  # every spinner tick, for the deploy scanner's sweep
        self._cu_started = time.time()
        # status tree durations: time between the rows that reach it, waits for a human excluded
        self._cu_last_row_at = time.monotonic()
        self._cu_wait_since: float | None = None
        self._cu_stage_seconds: dict[str, float] = {}
        self._cu_leaf_seconds: dict[tuple[str, str, str], float] = {}
        self._cu_sites: dict[str, _SiteWindow] = {}
        # the big frames' tooltips, shown only over their title row (see on_mouse_move)
        self._cu_title_tips: dict[Widget, Text] = {}
        self._cu_site_buffer: dict[str, list[Text]] = {}  # lines for a pane not yet mounted
        self._cu_demo_lines: deque[tuple[str, str]] = deque()  # --demo: (text, kind) to type
        self._cu_typing: tuple[Text, float, float] | None = None  # line, since, seconds

    # -- layout -------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield from tool_frame(
            "cmk-up",
            cmk_up_version(),
            marked(HELP["feedback"]),
            f"[@click=app.toggle_help]{escape('[h] or [?] for help')}[/]",
        )
        side = Vertical(id="side")
        with Horizontal():
            with Vertical(id="main"):
                with TabbedContent(id="tabs"):
                    with TabPane("log", id="log"):
                        yield LockingRichLog(id="logview", highlight=False, markup=False, wrap=True)
                    if SETTINGS.demo:
                        with TabPane("demo", id="demo"):
                            with Horizontal(id="demo-controls"):
                                yield Button("⏸ pause", id="demo-pause", classes="demo-pause")
                            yield LockingRichLog(id="demoview", markup=False, wrap=True)
                            yield Static("", id="demo-typing")  # the line being typed
                    if SETTINGS.complain:
                        with TabPane("findings", id="complaints"):
                            yield RichLog(id="complainview", markup=False, wrap=True)
                            yield Static(
                                Text("  ").join(
                                    Text(f"■ {word}", style=color)
                                    for word, color in COMPLAINT_KINDS.values()
                                ),
                                id="complain-legend",
                            )
                yield Input(placeholder="filter the log (Esc clears)", id="filter")
            yield Splitter(side, vertical=True)
            with side, Vertical(id="status-box"):
                yield Static("", id="playbook")  # the link to the file, see on_mount
                yield Label("", id="activity")
                yield StatusTree("run", id="state")
                yield Static("", id="details")  # what a clicked item did

    def on_mount(self) -> None:
        target = self.opts.enroll or self.opts.playbook
        more = len(getattr(self.opts, "more_playbooks", []))
        name = ("stdin" if target == STDIN else target.name if target else "") + (
            f" + {more} more" if more and not self.opts.enroll else ""
        )
        self.title = f"cmk-up · {name}"
        self._cu_logview = self.query_one("#logview", LockingRichLog)
        self._cu_tree = self.query_one("#state", Tree)
        self._cu_activity_label = self.query_one("#activity", Label)
        self._cu_details = self.query_one("#details", Static)
        self._cu_status_box = self.query_one("#status-box", Vertical)
        self._cu_status_box.border_title = "Status"
        self.query_one("#status-tool", Label).tooltip = version_tip(version_info(Path.cwd()))
        if self.opts.playbook is not None and self.opts.playbook != STDIN:
            link = self.query_one("#playbook", Static)
            name = escape(self.opts.playbook.name)
            link.update(
                f"playbook: [@click=app.edit_playbook][underline]{name}[/][/]"
                "  [@click=app.add_playbook][underline]+ add[/][/]"
            )
        self._cu_tooltips()
        self._cu_logview.max_lines = LOG_LINES
        self._cu_tree.show_root = False
        self._cu_tree.guide_depth = 2  # the default of 4 eats a third of the pane
        self._cu_details.update(Text(STATUS_HINT, style="dim"))  # until something is clicked
        self._cu_render_subtitle()
        self._cu_refresh_activity()
        self.set_interval(0.1, self._cu_pump)
        self.set_interval(0.125, self._cu_spin_tick)
        if self._cu_watched:
            self.set_interval(PLAYBOOK_POLL, self._cu_watch_playbook)
        if SETTINGS.demo:
            self.query_one("#tabs", TabbedContent).active = "demo"
            self.set_interval(0.03, self._cu_type_tick)
        self.run_worker(self._cu_run, thread=True, exit_on_error=False, name="cmk-up")

    def _cu_tooltips(self) -> None:
        """What every generic part of the screen is, and where its content comes from."""
        tabs = self.query_one("#tabs", TabbedContent)
        tips: list[tuple[Any, str]] = [
            (
                tabs.get_tab("log"),
                HELP["show_log"] + " Key l. Scrolling up stops following; scroll to the end "
                f"to follow again. Keeps the last {LOG_LINES} lines.",
            ),
            (self.query_one("#filter", Input), HELP["filter"]),
            (
                self._cu_activity_label,
                (
                    "What the run does right now; the seconds count once a "
                    f"step stands still for {STATUS_TICK_AFTER} s."
                ),
            ),
        ]
        self._cu_title_tip(
            self._cu_status_box,
            "Every step of the run, forecast before it starts: stage > kind "
            "(done/total) > item. ☐ to do, ☑ green done, ☑ blue already so, ☒ failed, "
            "✓/✗ verified; the revert unticks. mm:ss: time between the rows that reached it, "
            "waits for you excluded. Click an item: its last six rows below, following "
            "new ones (kind, ident, action, note).",
        )
        if self.opts.playbook is not None and self.opts.playbook != STDIN:
            tips.append(
                (
                    self.query_one("#playbook", Static),
                    (
                        f"{tilde(self.opts.playbook.resolve())} - click or press e to open it "
                        f"with `{shlex.join(editor_command(self.opts.editor))}`, detached "
                        "(editor in ~/.config/cmk-up.toml, else $VISUAL, $EDITOR, xdg-open)."
                    ),
                )
            )
        for widget, tip in tips:
            widget.tooltip = marked(tip)

    def _cu_title_tip(self, frame: Widget, tip: str) -> None:
        """A tooltip for a big frame - over its whole area it would be in the way."""
        self._cu_title_tips[frame] = marked(tip)

    def on_mouse_move(self, event: events.MouseMove) -> None:
        for frame, tip in self._cu_title_tips.items():
            region = frame.region
            over = event.screen_y == region.y and region.contains(event.screen_x, region.y)
            if frame.tooltip is not (wanted := tip if over else None):
                frame.tooltip = wanted

    def action_toggle_help(self) -> None:
        """h / ? / F1: Textual's help panel - the keys of the focused widget and ours, with tooltips."""
        (
            self.action_hide_help_panel
            if self.screen.query(HelpPanel)
            else self.action_show_help_panel
        )()

    def _cu_run(self) -> None:
        try:
            code = _execute(self.opts, self.run_log, report=False, prepared=self.prepared)[0]
        except KeyboardInterrupt:
            code = 130
        except Exception as exc:
            self.run_log.error(f"{type(exc).__name__}: {exc}")
            code = EXIT_APPLY
        self.ui.call(self._cu_finish, code)

    def _cu_finish(self, code: int) -> None:
        self._cu_pump()  # whatever the worker queued on its way out
        self.exit_code = code
        self._cu_finished = True
        if self._cu_leaving or not self.opts.pause:
            self._cu_teardown()
            self.exit(return_code=code)
            return
        self.ui.status_text = f"finished with exit code {code} - Ctrl-Q to leave"
        self._cu_status_box.add_class("finished")
        self._cu_refresh_activity()
        self._cu_alert(self.ui.status_text)

    # -- the pump: everything the worker queued, once per tick --------------

    def _cu_pump(self) -> None:
        """Everything the worker queued, in order, as one repaint."""
        handlers: dict[str, Callable[..., None]] = {
            "log": lambda text, debug: self._cu_add_log(text, debug=debug),
            "row": self._cu_add_row,
            "plan": self._cu_apply_plan,
            "site_up": self._cu_site_up,
            "site_down": self._cu_site_down,
            "site_ready": self._cu_site_ready,
            "tail": self._cu_tail_line,
            "demo": lambda text, kind: self._cu_demo_lines.append((text, kind)),
            "complaint": self._cu_complaint,
        }
        if self.ui.pending:
            with self.batch_update():
                for kind, args in _drain(self.ui.pending):
                    handlers[kind](*args)
        self._cu_refresh_activity()

    def _cu_complaint(self, text: str, kind: str) -> None:
        color = COMPLAINT_KINDS[kind][1]
        self.query_one("#complainview", RichLog).write(Text(f"• {text}\n", style=color))
        self._cu_findings += 1
        with suppress(Exception):
            tab = self.query_one("#tabs", TabbedContent).get_tab("complaints")
            tab.label = Text(f"findings ({self._cu_findings})", style="bold")

    @on(Button.Pressed, "#demo-pause")
    def _cu_demo_pause(self, event: Button.Pressed) -> None:
        event.stop()
        self.run_log.browser.toggle()
        self._cu_show_demo_pause()

    def _cu_show_demo_pause(self) -> None:
        """The button says what a press does; a click on the page's button counts too."""
        paused = self.run_log.browser.paused.is_set()
        with suppress(NoMatches):
            button = self.query_one("#demo-pause", Button)
            label = "▶ continue" if paused else "⏸ pause"
            if str(button.label) != label:
                button.label = label
                button.variant = "success" if paused else "default"

    def _cu_type_tick(self) -> None:
        """--demo: the line being typed grows; a finished one moves into the Demo log."""
        self._cu_show_demo_pause()
        now = time.monotonic()
        if self._cu_typing is None:
            if not self._cu_demo_lines:
                return
            text, kind = self._cu_demo_lines.popleft()
            seconds = typing_seconds(text, SETTINGS.demo_speed, kind)
            self._cu_typing = (Text(text, style=DEMO_STYLES[kind]), now, seconds)
        line, since, seconds = self._cu_typing
        typing = self.query_one("#demo-typing", Static)
        # the next line waits already: finish this one, never fall behind for good
        if now - since < seconds and not self._cu_demo_lines:
            typing.update(line[: int(len(line) * (now - since) / seconds)] + Text("▌"))
            return
        self.query_one("#demoview", LockingRichLog).write(line)
        typing.update("")
        self._cu_typing = None

    def _cu_deploying(self) -> list[_SiteWindow]:
        """The site windows whose cmk-dev-deploy deploys right now (not just watching)."""
        return [w for w in self._cu_sites.values() if w.deploy_state.startswith("deploying")]

    def _cu_spin_tick(self) -> None:
        deploying = self._cu_deploying()
        if (self._cu_finished or self._cu_paused) and not deploying:
            return  # a deploy turns the spinner on a finished or paused screen too
        self._cu_spin = (self._cu_spin + 1) % len(SPINNER)
        self._cu_ticks += 1
        for window in deploying:
            self._cu_show_deploy_state(window)
        self._cu_refresh_activity()

    def _cu_flash_deploy(self, site: str) -> None:
        """A deploy is through: the deploy row lights up, the tab blinks, the bell rings."""
        with suppress(NoMatches):
            row = self.query_one(f"#deploy-state-{site}", Label)
            row.add_class("-flash")
            self.set_timer(DEPLOY_FLASH, lambda: row.remove_class("-flash"))
        with suppress(Exception):
            tab = self.query_one("#tabs", TabbedContent).get_tab(f"site-{site}")
            self.set_interval(DEPLOY_FLASH / 6, lambda: tab.toggle_class("-flash"), repeat=6)
        if self.opts.alert:
            self.bell()

    def _cu_show_deploy_state(self, window: _SiteWindow) -> None:
        state = window.deploy_state
        with suppress(NoMatches):
            self.query_one(f"#deploy-state-{window.site}", Label).update(
                scanner(self._cu_ticks, state)
                if state.startswith("deploying")
                else Text(state, style="dark_cyan")
                if state
                else Text(NOT_DEPLOYING, style="grey50")
            )

    def _cu_refresh_activity(self) -> None:
        deploying = self._cu_deploying()
        idle = (self._cu_finished or self._cu_paused) and not deploying
        glyph = " " if idle else SPINNER[self._cu_spin]
        line = f"{glyph} {self.ui.status_text}" + "".join(
            f" · {window.site}: deploying…" for window in deploying
        )
        if line != self._cu_activity:  # only a change is worth a repaint
            self._cu_activity = line
            text = Text(line, overflow="ellipsis")
            text.highlight_words(["everything is up"], "bold green")
            self._cu_activity_label.update(text)
        elapsed = int(time.time() - self._cu_started)
        clock = f"{elapsed // 60:02d}:{elapsed % 60:02d}"
        if clock != self._cu_clock:
            self._cu_clock = clock
            self._cu_status_box.border_subtitle = clock

    # -- log and report -----------------------------------------------------

    def _cu_add_log(self, text: object, *, debug: bool) -> None:
        self._cu_lines.append((text, debug))
        if self._cu_visible(text, debug=debug):
            self._cu_logview.write(text)

    def _cu_visible(self, text: object, *, debug: bool) -> bool:
        if debug and not self.run_log.verbose:
            return False
        if not self._cu_filter:
            return True
        return self._cu_filter.lower() in getattr(text, "plain", str(text)).lower()

    def _cu_render_log(self) -> None:
        with self.batch_update():
            self._cu_logview.clear()
            for text, debug in self._cu_lines:
                if self._cu_visible(text, debug=debug):
                    self._cu_logview.write(text)

    def _cu_add_row(self, row: Row) -> None:
        self.rows.append(row)
        self._cu_place(row)
        if (sel := self._cu_selected) and self._cu_key(row)[: len(sel)] == sel:
            self._cu_show_details()  # the clicked item moved on: so do its details

    # -- the status view ----------------------------------------------------

    @staticmethod
    def _cu_key(row: Row) -> tuple[str, str, str]:
        """Where a row belongs - the same key planned_items() forecasts."""
        if row.phase == "setup":
            stage = "setup"
        elif row.phase == "main":
            stage = row.site
        else:
            stage = f"{row.phase} / {row.site}"
        return (stage, row.kind, row.ident)

    def _cu_group(self, stage: str, kind: str) -> _Group:
        key = (stage, kind)
        if key not in self._cu_groups:
            if stage not in self._cu_stages:
                self._cu_stages[stage] = self._cu_tree.root.add(
                    Text(stage, style="bold"), data=(stage,), expand=True
                )
                self._cu_rows_of[(stage,)] = []
            group = _Group(self._cu_stages[stage].add("", data=key, expand=True), kind, stage)
            self._cu_groups[key] = group
            self._cu_rows_of[key] = []
            self._cu_relabel(group)
        return self._cu_groups[key]

    def _cu_leaf(self, key: tuple[str, str, str], group: _Group) -> TreeNode[Any] | None:
        """The node for one box, or None once the group is past the cap."""
        if key in self._cu_leaf_nodes:
            return self._cu_leaf_nodes[key]
        if len(group.leaves) >= LEAF_CAP:
            return None
        node = group.node.add(Text(f"{CHECKBOX_TODO} {key[2]}", style="dim"), data=key)
        node.allow_expand = False
        self._cu_leaf_nodes[key] = node
        self._cu_rows_of[key] = []
        group.leaves[key[2]] = "todo"
        return node

    def _cu_apply_plan(self, items: list[tuple[tuple[str, ...], int]]) -> None:
        for key, expected in items:
            group = self._cu_group(key[0], key[1])
            if len(key) == LEAF_DEPTH:
                leaf = (key[0], key[1], key[2])
                if key[2] not in group.leaves and self._cu_leaf(leaf, group) is None:
                    group.extra += 1
            else:
                group.expected = max(group.expected, expected)
            self._cu_relabel(group)

    def _cu_place(self, row: Row) -> None:
        key = self._cu_key(row)
        group = self._cu_group(key[0], key[1])
        self._cu_rows_of[(key[0], key[1])].append(row)
        # a step took the time since the previous row; the undo's rows unroll, that is nobody's
        now = time.monotonic()
        delta = 0.0 if row.action in ("removed", "stopped") else now - self._cu_last_row_at
        self._cu_last_row_at = now
        group.seconds += delta
        self._cu_stage_seconds[key[0]] = self._cu_stage_seconds.get(key[0], 0.0) + delta
        self._cu_leaf_seconds[key] = self._cu_leaf_seconds.get(key, 0.0) + delta
        first = row.ident.split()[0] if row.ident.split() else ""
        satisfied = row.action in DONE_ACTIONS or _already(row)
        if row.note == "bulk":  # "100 new", "3 existing": a counter, not a box
            amount = int(first) if first.isdigit() else 1
            group.extra += amount
            group.extra_done += amount if satisfied else 0
            self._cu_relabel(group)
            return
        node = self._cu_leaf(key, group)
        if node is None:  # past the cap: the counter still moves
            group.extra += 1
            group.extra_done += 1 if satisfied else 0
            self._cu_relabel(group)
            return
        self._cu_rows_of[key].append(row)
        state = self._cu_state(row, group.leaves.get(key[2], "todo"))
        group.leaves[key[2]] = state
        node.set_label(self._cu_timed(self._cu_leaf_label(row, state), key))
        self._cu_relabel(group)

    @staticmethod
    def _cu_state(row: Row, was: str) -> str:
        """todo, done, already or failed - what one more row makes of a box."""
        if row.action in ("removed", "stopped"):
            return "todo"  # the undo, unrolling what the run created or started
        if row.action == "failed":
            return "failed"
        if row.action in DONE_ACTIONS:
            return "done"
        if _already(row):
            return "already"  # it was there before us: satisfied, but not ours
        return was

    @staticmethod
    def _cu_leaf_label(row: Row, state: str) -> Text:
        if row.kind == "verify":
            glyph, style = ("✓", "green") if row.action == "ok" else ("✗", "red")
        else:
            glyph, style = LEAF_GLYPH[state], LEAF_STYLE[state]
        label = Text(f"{glyph} {row.ident}", style=style)
        if row.note and row.action in ("failed", "skipped", "kept", "reused"):
            label.append(f"  {row.note}", style="dim")
        return label

    def _cu_timed(self, label: Text, key: tuple[str, ...]) -> Text:
        """A tree label with its duration at the right edge; the depth is the key's length.

        Nothing under a second: a clock reading 00:00 says less than no clock.
        """
        seconds = (
            self._cu_stage_seconds.get(key[0], 0.0)
            if len(key) == 1
            else self._cu_groups[(key[0], key[1])].seconds
            if len(key) == GROUP_DEPTH
            else self._cu_leaf_seconds.get((key[0], key[1], key[2]), 0.0)
        )
        if int(seconds) == 0:
            return label
        indent = tree_indent(
            len(key), expandable=len(key) < LEAF_DEPTH, guide_depth=self._cu_tree.guide_depth
        )
        return aligned_label(label, seconds, self._cu_tree.size.width - 2 - indent)

    def _cu_relabel(self, group: _Group) -> None:
        done, total = group.done, group.total
        style = "green" if total and done == total else ("dim" if not done else "")
        key = (group.stage, group.name)
        group.node.set_label(self._cu_timed(Text(f"{group.name} {done}/{total}", style=style), key))
        stage_node = self._cu_stages[group.stage]
        stage_node.set_label(self._cu_timed(Text(group.stage, style="bold"), (group.stage,)))

    def _cu_realign(self) -> None:
        for group in self._cu_groups.values():
            self._cu_relabel(group)
        for key, node in self._cu_leaf_nodes.items():
            if (rows := self._cu_rows_of.get(key)) and key in self._cu_leaf_seconds:
                state = self._cu_groups[(key[0], key[1])].leaves.get(key[2], "todo")
                node.set_label(self._cu_timed(self._cu_leaf_label(rows[-1], state), key))

    def on_tree_node_selected(self, event: Tree.NodeSelected[Any]) -> None:
        self._cu_selected = event.node.data
        self._cu_show_details()

    def _cu_show_details(self) -> None:
        key = self._cu_selected
        rows = self._cu_rows_of.get(key, []) if key else []
        body = Text(" / ".join(key) if key else "run", style="bold")
        if not rows:
            body.append("\nnothing recorded yet", style="dim")
        for row in rows[-6:]:
            style = "green" if row.action in DONE_ACTIONS else ""
            style = "blue" if _already(row) else style
            style = "red" if row.action == "failed" else style
            body.append(f"\n{row.action}", style=style)
            if key and row.ident != key[-1]:
                body.append(f"  {row.ident}", style="dim")
            if row.note:
                body.append(f"  {row.note}", style="dim")
        self._cu_details.update(body)

    def _cu_render_subtitle(self) -> None:
        """keep and debug, as k and d left them"""
        self.sub_title = ("keeping everything" if self.opts.keep else "revert on shutdown") + (
            " · debug" if self.run_log.verbose else ""
        )

    # -- calls from the worker, hopped onto this thread ---------------------

    def _cu_alert(self, what: str) -> None:
        """Bell through Textual, the desktop notification through alert(); off with --no-alert."""
        if self.opts.alert:
            self.bell()
            alert(what, bell=False)

    def _cu_wait_begins(self) -> None:
        """A pause or a password prompt: that time belongs to no step in the status tree."""
        self._cu_wait_since = time.monotonic()

    def _cu_wait_ends(self) -> None:
        if self._cu_wait_since is not None:
            self._cu_last_row_at += time.monotonic() - self._cu_wait_since
            self._cu_wait_since = None

    def begin_pause(self, prompt: str, *, final: bool = False) -> None:
        self._cu_pump()
        self._cu_paused = True
        self._cu_final_pause = final
        if final:  # the demo is through: nothing left to pause
            self.run_log.browser.paused.clear()
            with suppress(NoMatches):
                self.query_one("#demo-pause", Button).display = False
        self.ui.status_text = prompt
        self._cu_status_box.add_class("paused")
        self._cu_refresh_activity()
        self._cu_wait_begins()
        self._cu_alert(prompt)
        self._cu_pause_prompt = prompt
        self._cu_offer_pause()
        self._cu_watch_new()

        self._cu_resume_held()
        self._cu_offer_changes()

    def _cu_watch_playbook(self) -> None:
        """A watched file changed: said once per change, offered at the final pause; an
        edit undone meanwhile is no change any more."""
        now = file_texts(self._cu_watched)
        changed = {p: text for p, text in now.items() if text != self._cu_watched[p]}
        if changed == self._cu_changed:
            return
        self._cu_changed = changed
        if changed:
            names = ", ".join(path.name for path in changed)
            self.notify(f"{names} changed - shown at the final pause", timeout=6)
            self._cu_offer_changes()

    def _cu_watch_new(self) -> None:
        """Files only the re-applied version read (a new include: or imports:) are watched
        from now on; one an added playbook read is not."""
        if self._cu_known is not None:
            new = sorted(PLAYBOOK_FILES - self._cu_known - set(self._cu_watched))
            self._cu_watched.update(file_texts(new))
            self._cu_known = None

    def _cu_offer_changes(self) -> None:
        """Only at the final pause: between phases the run would go on with the old
        version's later phases and put back what the new one changed."""
        if (
            self._cu_changed
            and self._cu_paused
            and self._cu_final_pause
            and not self._cu_finished
            and not isinstance(self.screen, ChangesScreen)
        ):
            old = {p: self._cu_watched[p] for p in self._cu_changed}
            deploying = [s for s, w in self._cu_sites.items() if w.watcher and w.watcher.alive()]
            main = self.opts.playbook.resolve() if self.opts.playbook not in (None, STDIN) else None
            lines = [
                (where if path == main else f"{path.name}: {where}", mark, what)
                for path, text in self._cu_changed.items()
                for where, mark, what in (
                    change_summary(old[path], text)
                    if path.suffix in (".yaml", ".yml")
                    else [("playbook", "✓", f"~{path.name} - imported again")]
                )
            ]
            self.push_screen(
                ChangesScreen(playbook_diff(old, self._cu_changed), deploying, summary_text(lines)),
                callback=self._cu_changes_answered,
            )

    def _cu_changes_answered(self, answer: tuple[str, bool] | None) -> None:
        """apply re-runs the run's playbooks, cmk-dev-deploy held if asked; either way this
        version counts as seen."""
        self._cu_watched.update(self._cu_changed)
        self._cu_changed = {}
        target = self.opts.playbook
        if answer is None or target in (None, STDIN) or not self._cu_paused:
            return
        on_conflict, hold = answer
        for window in self._cu_sites.values():
            if hold and window.watcher is not None and window.watcher.alive():
                window.watcher.stop()
                window.watcher = None
                self._cu_deploy_label(window.site, running=False)
                self._cu_held[window.site] = self._cu_checked(window.site, "watch")
        paths = (target, *getattr(self.opts, "more_playbooks", []))
        self._cu_known = frozenset(PLAYBOOK_FILES)
        self.ui.request(ApplyRequest(paths, on_conflict, verify=bool(self.opts.verify), own=True))

    def _cu_resume_held(self) -> None:
        """The playbook is applied (the worker paused again): held deploys go on as they
        were - watching or one deploy - unless the site is down or one was started by hand
        meanwhile."""
        for site, watch in sorted(self._cu_held.items()):
            window = self._cu_sites.get(site)
            if window is None or window.tail is None:
                continue
            if window.watcher is not None and window.watcher.alive():
                continue  # started again by hand meanwhile
            self._cu_deploy_go(site, ready=True, full=False, watch=watch)
        self._cu_held.clear()

    def _cu_offer_pause(self, _closed: None = None) -> None:
        """The pause dialog, once no warning is in front of it any more."""
        if (
            self._cu_paused
            and not self._cu_final_pause
            and not isinstance(self.screen, (PauseScreen, ProblemScreen))
        ):
            self.push_screen(PauseScreen(self._cu_pause_prompt), callback=self._cu_pause_answered)

    def _cu_pause_answered(self, go_on: bool | None) -> None:
        if go_on and self._cu_paused:
            self.ui.resume()

    def end_pause(self) -> None:
        self._cu_wait_ends()
        self._cu_paused = False
        self._cu_final_pause = False
        self._cu_status_box.remove_class("paused")
        if isinstance(self.screen, PauseScreen):  # left by Ctrl-Q/Ctrl-K or by Enter
            self.pop_screen()

    def show_problem(
        self, title: str, lines: list[str], implications: str, *, ok: bool = False
    ) -> None:
        self._cu_pump()
        self._cu_alert(title)
        self.push_screen(
            ProblemScreen(title, lines, implications, ok=ok), callback=self._cu_offer_pause
        )

    def ask_question(self, title: str, question: str, yes: str = "yes", no: str = "no") -> None:
        self._cu_pump()
        self._cu_wait_begins()
        self._cu_alert(title)
        self.push_screen(AskScreen(title, question, yes, no), callback=self._cu_question_answered)

    def _cu_question_answered(self, yes: bool | None) -> None:
        self._cu_wait_ends()
        self.ui.deliver_answer(bool(yes))

    def ask_password(self, attempt: int) -> None:
        self._cu_pump()
        self._cu_wait_begins()
        self._cu_alert("sudo needs your password")
        self.push_screen(PasswordScreen(attempt), callback=self._cu_password_answered)

    def _cu_password_answered(self, password: str | None) -> None:
        self._cu_wait_ends()
        if password is None:  # Ctrl-C / Ctrl-Q: leave now, the worker raises at the dialog
            self.opts.keep = False
            self._cu_leaving = True
            self.ui.request_abort()
        self.ui.deliver_password(password)  # "" (Escape) counts as a wrong try

    # -- site windows --------------------------------------------------------

    def _cu_sink(self, site: str) -> Sink:
        """Where a site's tail and its commands write: the pump, like everything else."""
        return lambda source, line: self.ui.pending.append(("tail", (site, source, line)))

    def _cu_site_up(
        self,
        site: str,
        version: str,
        url: str,
        where: Path | None,
        prefix: list[str],
        logins: tuple[Login, ...] = (),
    ) -> None:
        if (window := self._cu_sites.get(site)) is not None:
            if window.tail is None or not window.tail.alive():  # back after a stop
                window.tail = Tail(site, window.prefix, self._cu_sink(site))
                window.failed = False
                self._cu_pane_title(site, up=True)
            return
        checkout, no_deploy = deploy_checkout(version, where)

        def tip(act: str) -> Text:
            return marked(site_action_help(site, act, prefix, checkout))

        site_log = self._cu_log_pane(f"site-log-{site}", "site logs")
        site_log.border_subtitle = f"$ {shlex.join(prefix)} tail -F {' '.join(SITE_LOGS)}"
        self._cu_title_tip(
            site_log,
            f"{site}'s logs, followed across rotation, the newest 20 lines of each first:\n"
            f"{help_command(tail_argv(prefix, site))}\n"
            "as root, its own process group; left out: tail's own chatter and "
            f"GUI polling ({LOG_CLUTTER.pattern}). Button output lands here too.",
        )
        # top to bottom: the site's buttons, its logs; then, when cmk-dev-deploy can run
        # from here, its controls and its own pane
        rows = [
            tipped(
                Label(site_banner(site, url, logins, hint=True), classes="site-link"),
                f"{site}'s GUI, logged in - Ctrl-click (or click) opens it in your "
                "browser, a right click copies the link",
            ),
            Horizontal(
                *(
                    Button(
                        label,
                        id=f"btn-{site}-{act}",
                        variant="warning",  # runs a command on the site
                        tooltip=tip(act),
                    )
                    for act, label in SITE_ACTIONS
                ),
                # the room in between: the hint why there is no deploy, or nothing
                tipped(
                    Label(f"no deploy: {no_deploy}", classes="deploy-hint", markup=True),
                    "The deploy controls need the site's checkout: (else the current "
                    "directory) to be a Checkmk checkout of this site's branch, with "
                    "scripts/cmk-dev-deploy.py and .venv/bin/python3 (make .venv).",
                )
                if no_deploy
                else Label("", classes="row-gap"),
                Button(
                    "clear log",
                    id=f"btn-{site}-clear_log",
                    classes="pane-tool",
                    tooltip=tip("clear_log"),
                ),
                Button(
                    "save to file",
                    id=f"btn-{site}-export_log",
                    classes="pane-tool",
                    tooltip=tip("export_log"),
                ),
                classes="site-buttons",
            ),
            site_log,
        ]
        if checkout is not None:
            deploy_log = self._cu_log_pane(f"deploy-log-{site}", "cmk-dev-deploy")
            deploy_log.border_subtitle = "not running"
            self._cu_title_tip(
                deploy_log,
                "cmk-dev-deploy's output, stdout and stderr, run with -v; the subtitle shows "
                "the command line while it runs.",
            )
            # folded until the first deploy (_cu_uncover_deploy); folded, it drops a dragged
            # height, so the site log takes the room
            split, box = collapsible_log(
                deploy_log,
                title="cmk-dev-deploy log",
                collapsed=True,
                box_id=f"deploy-box-{site}",
                split_id=f"split-{site}",
                size_box=True,
            )
            rows += [
                Horizontal(
                    Button(
                        "deploy",
                        id=f"btn-{site}-deploy",
                        variant="primary",
                        classes="deploy",
                        tooltip=tip("deploy"),
                    ),
                    Checkbox("watch", value=True, id=f"chk-{site}-watch", tooltip=tip("watch")),
                    Checkbox("full", value=True, id=f"chk-{site}-full", tooltip=tip("full")),
                    Button("redeploy", id=f"btn-{site}-redeploy", tooltip=tip("redeploy")),
                    Button(
                        "rebase checkout onto site", id=f"btn-{site}-rebase", tooltip=tip("rebase")
                    ),
                    # takes the room in between, its text right next to the deploy buttons
                    Label(
                        Text(NOT_DEPLOYING, style="grey50"),
                        id=f"deploy-state-{site}",
                        classes="deploy-state",
                    ),
                    Button(
                        "clear log",
                        id=f"btn-{site}-clear_deploy",
                        classes="pane-tool",
                        tooltip=tip("clear_deploy"),
                    ),
                    Button(
                        "save to file",
                        id=f"btn-{site}-export_deploy",
                        classes="pane-tool",
                        tooltip=tip("export_deploy"),
                    ),
                    classes="site-buttons",
                ),
                split,
                box,
            ]
        pane = TabPane(site, Vertical(*rows, classes="site-logs"), id=f"site-{site}")
        tabs = self.query_one("#tabs", TabbedContent)
        tabs.add_pane(pane)
        self.call_after_refresh(
            lambda: setattr(
                tabs.get_tab(f"site-{site}"),
                "tooltip",
                marked(
                    f"{site} ({version}): its logs, its buttons"
                    + (" and cmk-dev-deploy" if checkout else "")
                    + ". Key s cycles the site windows; R A C S D act on the one in front."
                ),
            )
        )
        self._cu_sites[site] = _SiteWindow(
            site, version, list(prefix), checkout, Tail(site, prefix, self._cu_sink(site))
        )
        self._cu_sink(site)("log", f"tailing {', '.join(SITE_LOGS)} - clutter dropped")
        self.call_after_refresh(self._cu_pane_title, site, up=True)

    @staticmethod
    def _cu_log_pane(widget_id: str, title: str) -> LockingRichLog:
        view = LockingRichLog(
            id=widget_id, classes="site-log", highlight=False, markup=False, wrap=True
        )
        view.border_title = title
        return view

    def _cu_uncover_deploy(self, site: str) -> None:
        """The cmk-dev-deploy pane unfolds with the first deploy; folding it is the user's."""
        with suppress(NoMatches):
            box = self.query_one(f"#deploy-box-{site}", Collapsible)
            if not box.has_class("-uncovered"):
                box.add_class("-uncovered")
                box.collapsed = False

    def _cu_site_ready(self, site: str) -> None:
        """The site stands: its window comes to the front (a dry run has none);
        --deploy=watch presses its deploy, once."""
        with suppress(Exception):
            self.query_one("#tabs", TabbedContent).active = f"site-{site}"
        window = self._cu_sites.get(site)
        if SETTINGS.deploy == "watch" and window is not None and not window.auto_deployed:
            window.auto_deployed = True
            self._cu_toggle_deploy(window)

    def _cu_site_down(self, site: str) -> None:
        if (window := self._cu_sites.get(site)) is None:
            return
        if window.watcher is not None:
            window.watcher.stop()
            window.watcher = None
            self._cu_deploy_label(site, running=False)
        if window.tail is not None:
            window.tail.stop()
            window.tail = None
        self._cu_pane_title(site, up=False)

    def _cu_pane_title(self, site: str, *, up: bool) -> None:
        window = self._cu_sites.get(site)
        counts = window.levels if window is not None else Counter[str]()
        with suppress(Exception):
            self.query_one("#tabs", TabbedContent).get_tab(f"site-{site}").label = tab_label(
                site,
                state="failed" if window and window.failed else "up" if up else "down",
                counts=counts,
            )
        with suppress(NoMatches):  # one button: omd stop while up, omd start while down
            button = self.query_one(f"#btn-{site}-stop", Button)
            act = "stop" if up else "start"
            button.label = f"omd {act}"
            if window is not None:
                button.tooltip = marked(site_action_help(site, act, window.prefix, window.checkout))

    def _cu_tail_line(self, site: str, source: str, line: str) -> None:
        window = self._cu_sites.get(site)
        current = window.watcher if window is not None else None
        # on its own or stopped; after a redeploy the stopped one's last line may come in
        # when its successor already runs - that one is left alone
        live_end = current is None or current.ended
        if (
            window is not None
            and source == "deploy"
            and (phase := deploy_phase(line))
            and (phase != "stopped" or live_end)
        ):
            was, window.deploy_state = window.deploy_state, "" if phase == "stopped" else phase
            self._cu_show_deploy_state(window)
            # on its own and with 0: not stopped by a press, a redeploy or the site going down
            ended_well = (
                phase == "stopped"
                and current is not None
                and not current.failed
                and not current.stopped
            )
            if was.startswith("deploying") and (phase == "watching" or ended_well):
                self._cu_flash_deploy(site)
        if source == "deploy" and line.startswith(WATCHER_ENDED) and live_end:
            if window is not None:
                window.watcher = None
            self._cu_deploy_label(site, running=False, failed=bool(current and current.failed))
            with suppress(NoMatches):
                self.query_one(f"#deploy-log-{site}", LockingRichLog).border_subtitle = line
        style = {"cmd": "bold", "deploy": "magenta", "error": "red"}.get(source, "cyan")
        text = self.run_log.stamp() + Text(f"{source}> ", style=style) + clean_line(line)
        if (window := self._cu_sites.get(site)) is not None:
            (window.deploy_lines if source == "deploy" else window.log_lines).append(text.plain)
            if level := log_level(source, line):
                window.levels[level] += 1
                self._cu_pane_title(site, up=window.tail is not None)
        pane = f"#deploy-log-{site}" if source == "deploy" else f"#site-log-{site}"
        if source == "deploy":
            self._cu_uncover_deploy(site)
        try:
            view = self.query_one(pane, LockingRichLog)
        except NoMatches:  # add_pane has not mounted it yet
            self._cu_site_buffer.setdefault(pane, []).append(text)
            return
        for waiting in self._cu_site_buffer.pop(pane, []):
            view.write(waiting)
        view.write(text)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if (bid := event.button.id) and bid.startswith("btn-"):
            _, site, action = bid.split("-", 2)  # a site name has no dash in it
            self.site_action(site, action)

    def site_windows(self) -> dict[str, _SiteWindow]:
        """The open site windows, for the command palette."""
        return self._cu_sites

    def site_action(self, site: str, action: str) -> None:
        """One site window control, as its button would run it."""
        if action == "rebase":
            self._cu_rebase(site)
        else:
            self._cu_site_action(site, action)

    def _cu_site_action(self, site: str, action: str) -> None:
        if (window := self._cu_sites.get(site)) is None:
            return
        if action in ("deploy", "redeploy"):
            self._cu_toggle_deploy(window, forget=action == "redeploy")
            return
        if action in ("clear_log", "clear_deploy"):
            deploy = action == "clear_deploy"
            (window.deploy_lines if deploy else window.log_lines).clear()
            if not deploy:
                window.levels.clear()
                self._cu_pane_title(site, up=window.tail is not None)
            with suppress(NoMatches):
                pane = f"#{'deploy' if deploy else 'site'}-log-{site}"
                self.query_one(pane, LockingRichLog).clear()
            return
        if action in ("export_log", "export_deploy"):
            deploy = action == "export_deploy"
            lines = window.deploy_lines if deploy else window.log_lines
            try:
                target = export_pane(site, "cmk-dev-deploy" if deploy else "site-logs", lines)
            except OSError as exc:
                self.notify(f"{site}: export failed: {exc}", severity="error")
                return
            self.notify(f"{site}: {len(lines)} lines -> {target}")
            self._cu_sink(site)("cmd", f"exported {len(lines)} lines to {target}")
            return
        if window.busy:
            self.notify(f"{site}: still busy", severity="warning")
            return
        action = "start" if action == "stop" and window.tail is None else action
        tail = site_command(site, action)
        cmd = [*window.prefix, *tail]
        window.busy = True
        self._cu_set_buttons(site, disabled=True)
        sink = self._cu_sink(site)
        sink("cmd", "$ " + " ".join(shlex.quote(part) for part in tail))

        def work() -> None:
            ok = True
            try:
                self.run_log.sudo.prime(self.run_log)
                self.run_log.run(
                    cmd,
                    "site",
                    f"{site}: {' '.join(tail)}",
                    sink=lambda line, err: sink("error" if err else "cmd", line),
                )
            except (CmkUpError, KeyboardInterrupt) as exc:
                sink("error", f"! {exc}")
                ok = False
            self.ui.call(self._cu_site_done, site, action, ok=ok)

        self.run_worker(work, thread=True, exit_on_error=False, name=f"{site} {action}")

    def _cu_rebase(self, site: str) -> None:
        """The rebase dialog, unless cmk-dev-deploy runs: it would deploy a half-rebased tree."""
        if (window := self._cu_sites.get(site)) is None or window.checkout is None:
            return
        if window.watcher is not None and window.watcher.alive():
            self.notify(f"{window.site}: stop deploy first", severity="warning")
            return
        sink = self._cu_sink(window.site)
        self.push_screen(
            RebaseScreen(
                window.site, window.checkout, OMD_VERSIONS / window.version / REBASE_COMMIT
            ),
            lambda said: sink("cmd", f"rebase: {said}"),
        )

    def _cu_site_done(self, site: str, action: str, *, ok: bool = True) -> None:
        if (window := self._cu_sites.get(site)) is None:
            return
        window.busy = False
        self._cu_set_buttons(site, disabled=False)
        if action in ("start", "restart", "stop"):
            window.failed = action != "stop" and not ok
            self._cu_pane_title(site, up=window.tail is not None)
        if not ok:  # the window stays as it was; the pane shows what failed
            return
        if action == "stop":
            self._cu_site_down(site)
        elif window.tail is None or not window.tail.alive():  # a restart brought it back
            window.tail = Tail(site, window.prefix, self._cu_sink(site))
            self._cu_pane_title(site, up=True)

    def _cu_set_buttons(self, site: str, *, disabled: bool) -> None:
        for button in self.query(f"#site-{site} Button").results(Button):
            if not any(
                part in (button.id or "")
                for part in ("-deploy", "-redeploy", "-export", "-clear", "-rebase")
            ):
                # the watcher toggles on its own; exports and clears never wait
                button.disabled = disabled

    def _cu_checked(self, site: str, name: str) -> bool:
        with suppress(NoMatches):
            return self.query_one(f"#chk-{site}-{name}", Checkbox).value
        return False

    def _cu_toggle_deploy(self, window: _SiteWindow, *, forget: bool = False) -> None:
        """deploy starts or stops cmk-dev-deploy; redeploy (`forget`) restarts it from scratch."""
        sink = self._cu_sink(window.site)
        full, watch = self._cu_checked(window.site, "full"), self._cu_checked(window.site, "watch")
        if window.watcher is not None and window.watcher.alive():
            window.watcher.stop()
            window.watcher = None
            self._cu_deploy_label(window.site, running=False)
            if not forget:
                return
        if window.checkout is None:
            self.notify(f"{window.site}: not deployable from here", severity="warning")
            return
        if window.tail is None:
            self.notify(f"{window.site} is down - omd start first", severity="warning")
            return
        if window.busy:
            self.notify(f"{window.site}: still busy", severity="warning")
            return
        window.busy = True
        self._cu_set_buttons(window.site, disabled=True)
        self._cu_deploy_label(window.site, running=False)  # a failure's red goes with the press
        self._cu_uncover_deploy(window.site)

        def work() -> None:
            try:
                self.run_log.sudo.prime(self.run_log)
                ready = deploy_ready(window.site) or self._cu_deploy_setup(window, sink)
            except (CmkUpError, KeyboardInterrupt) as exc:
                sink("error", f"! {exc}")
                ready = False
            self.ui.call(
                self._cu_deploy_go, window.site, ready=ready, full=full, watch=watch, forget=forget
            )

        self.run_worker(work, thread=True, exit_on_error=False, name=f"{window.site} deploy")

    def _cu_deploy_setup(self, window: _SiteWindow, sink: Sink) -> bool:
        assert window.checkout is not None
        return deploy_setup(self.run_log, window.checkout, window.site, sink)

    def _cu_deploy_go(
        self, site: str, *, ready: bool, full: bool, watch: bool, forget: bool = False
    ) -> None:
        if (window := self._cu_sites.get(site)) is None:
            return
        window.busy = False
        self._cu_set_buttons(site, disabled=False)
        if window.tail is None:
            self._cu_sink(site)("error", "! not deployed: the site went down meanwhile")
        if not ready or window.checkout is None or window.tail is None:
            return  # said why in the pane
        steps = [
            *([forget_argv(window.checkout, site)] if forget else []),
            *deploy_argvs(window.checkout, site, full=full and not forget, watch=watch),
        ]
        with suppress(NoMatches):
            self.query_one(f"#deploy-log-{site}", LockingRichLog).border_subtitle = help_command(
                steps[-1]
            )
        window.watcher = Watcher(window.checkout, site, self._cu_sink(site), steps)
        self._cu_deploy_label(site, running=True)

    def _cu_deploy_label(self, site: str, *, running: bool, failed: bool = False) -> None:
        """One cmk-dev-deploy per site: the button says so while it runs, the modifiers freeze;
        red once it `failed`, until the next press."""
        with suppress(NoMatches):
            button = self.query_one(f"#btn-{site}-deploy", Button)
            button.label = "stop deploy" if running else "deploy"
            button.variant = "warning" if running else "error" if failed else "primary"
        for name in ("watch", "full"):
            with suppress(NoMatches):
                self.query_one(f"#chk-{site}-{name}", Checkbox).disabled = running

    def _cu_teardown(self) -> None:
        """Nothing outlives the app: every tail, every watcher, the sudo keep-alive.

        The run stops the keep-alive when it ends; a site window's button or
        deploy on the finished screen primes, which refreshes and restarts it.
        """
        for window in self._cu_sites.values():
            if window.watcher is not None:
                window.watcher.stop()
            if window.tail is not None:
                window.tail.stop()
        self.run_log.sudo.stop()

    def on_unmount(self) -> None:
        self._cu_teardown()

    def action_site(self, action: str) -> None:
        """A capital key: the command for the site whose window is in front."""
        active = self.query_one("#tabs", TabbedContent).active or ""
        if not active.startswith("site-"):
            self.notify("no site window in front - s brings one up", severity="warning")
            return
        self._cu_site_action(active[len("site-") :], action)

    def action_edit_playbook(self) -> None:
        """The link in the Status box: the playbook in an editor, detached from the TUI."""
        if self.opts.playbook is None or self.opts.playbook == STDIN:
            return
        command = editor_command(self.opts.editor)
        try:
            open_in_editor(command, self.opts.playbook)
        except (CmkUpError, OSError) as exc:
            self.notify(str(exc), severity="warning", timeout=8)
            return
        self.notify(
            f"{command[0]}: {self.opts.playbook.name} - a change is offered at the next pause"
        )

    def action_add_playbook(self) -> None:
        """The Status box's add: a playbook into the session, at a pause only."""
        if not self._cu_paused or self._cu_finished:
            self.notify("a playbook can be added while the run is paused", severity="warning")
            return
        conflict = self.opts.on_conflict or DEFAULTS["on_conflict"]
        self.push_screen(AddScreen(Path.cwd(), conflict), callback=self._cu_add_chosen)

    def _cu_add_chosen(self, request: ApplyRequest | None) -> None:
        if request is not None and self._cu_paused:
            self.ui.request(request)

    def action_next_site(self) -> None:
        ids = [f"site-{site}" for site in self._cu_sites]
        if not ids:
            self.notify("no site is up yet")
            return
        tabs = self.query_one("#tabs", TabbedContent)
        tabs.active = ids[(ids.index(tabs.active) + 1) % len(ids)] if tabs.active in ids else ids[0]

    # -- actions ------------------------------------------------------------

    def action_next_step(self) -> None:
        """Enter: the dialog, the filter, or the next phase. Never the way out."""
        if isinstance(self.screen, PasswordScreen):
            self.screen.submit()
        elif isinstance(self.screen, ProblemScreen):
            self.screen.dismiss(None)
        elif isinstance(self.screen, PauseScreen):
            self.screen.dismiss(result=True)
        elif isinstance(self.screen, AskScreen):  # the button in focus answers
            self.screen.dismiss(self.focused is not None and self.focused.id == "yes")
        elif self.focused is not None and self.focused.id == "filter":
            self.action_clear_filter()
        elif self._cu_paused and not self._cu_final_pause:
            self.ui.resume()
        elif self._cu_final_pause:
            self.notify("the setup stands - Ctrl-K keeps it, Ctrl-Q reverts it")

    def action_next_step_space(self) -> None:
        """Space does the same, except where a space is a character."""
        if isinstance(self.focused, Input):
            self.focused.insert_text_at_cursor(" ")
            return
        self.action_next_step()

    def _cu_leave(self, *, keep: bool) -> None:
        self.opts.keep = keep  # before the answer: a stopped run's question reads it
        if isinstance(self.screen, AskScreen):  # the worker waits for the answer
            self.screen.dismiss(result=False)
        self._cu_leaving = True
        self._cu_render_subtitle()
        if self._cu_finished:
            self._cu_teardown()
            self.exit(return_code=self.exit_code or 0)
        elif self._cu_final_pause:
            self.ui.status_text = "keeping everything" if keep else "reverting"
            self.ui.resume()  # the run is done; let it end normally
        elif self._cu_paused:
            self.ui.status_text = "leaving - keeping everything" if keep else "leaving - reverting"
            self.ui.request_abort()
        else:
            self.ui.request_abort()
            self.notify(
                "leaving at the next step - "
                + ("everything stays" if keep else "the revert runs afterwards"),
                severity="warning",
            )

    def action_quit_undo(self) -> None:
        self._cu_leave(keep=False)

    def action_quit_keep(self) -> None:
        self._cu_leave(keep=True)

    def action_toggle_keep(self) -> None:
        self.opts.keep = not self.opts.keep
        self._cu_render_subtitle()

    def action_toggle_debug(self) -> None:
        self.run_log.verbose = not self.run_log.verbose
        self._cu_render_log()
        self._cu_render_subtitle()

    def action_filter(self) -> None:
        field = self.query_one("#filter", Input)
        field.add_class("shown")
        field.focus()

    def action_clear_filter(self) -> None:
        field = self.query_one("#filter", Input)
        field.value = ""
        field.remove_class("shown")
        self._cu_filter = ""
        self._cu_render_log()
        self._cu_tree.focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "filter":
            self._cu_filter = event.value
            self._cu_render_log()

    def action_show_log(self) -> None:
        self.query_one("#tabs", TabbedContent).active = "log"


# --------------------------------------------------------------------------- main


def parse_args(argv: list[str]) -> argparse.Namespace:
    """The command line, with the config file's defaults filled in."""
    parser = argparse.ArgumentParser(
        prog="cmk-up",
        description=(
            "Apply a Checkmk playbook to local OMD sites, installing versions and "
            "creating sites where the playbook needs them. What a run created is "
            "removed again at the end (see --keep)."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"cmk-up {cmk_up_version()}",
        help="print cmk-up's version and quit",
    )
    parser.add_argument(
        "--version-info",
        action="store_true",
        help="print the version and location of cmk-up and of the Checkmk code it runs "
        "(cmk-dev-site, cmk-dev-deploy, zeug_cmk, python) and quit",
    )
    parser.add_argument(
        "playbook",
        nargs="?",
        help="path to the YAML playbook, '-' to read it from stdin (a heredoc, a pipe), an "
        "http(s):// or sftp:// URL (its relative includes, imports and dumps come from the same "
        "server), or the name of a shipped example "
        f"({', '.join(example_playbooks()) or 'none found'})",
    )
    parser.add_argument(
        "more_playbooks",
        nargs="*",
        metavar="PLAYBOOK",
        help="more playbooks, merged into the first: mappings merge, phases merge by name, "
        "a value given twice must be the same - any conflict is listed and nothing runs",
    )
    parser.add_argument(
        "--enroll",
        type=Path,
        metavar="FILE",
        help="instead of applying a playbook, write this machine's current setup as one to "
        "FILE (honours --only-site, --user, --secret, --all and -n, which prints instead)",
    )
    parser.add_argument(
        "--rm",
        choices=RM_TARGETS,
        metavar="|".join(RM_TARGETS),
        help="remove every site on this machine ('sites'), or every site, every version "
        "and the tree they live in ('all'). Without a playbook that is the whole run; "
        "with one it happens first",
    )
    parser.add_argument(
        "--hauweg",
        action="store_const",
        const="all",
        dest="rm",
        help="alias for --rm=all",
    )
    parser.add_argument(
        "--init",
        type=Path,
        nargs="?",
        const=Path("scenario.yaml"),
        metavar="FILE",
        help="write a playbook to start from (default: %(const)s): a runnable minimal "
        "one with the rest of the schema below it, commented out",
    )
    parser.add_argument(
        "--from-crash",
        type=Path,
        metavar="SOURCE",
        help="with --enroll: build the playbook from a Checkmk crash report instead of "
        "from this machine. SOURCE is a crash directory, the tarball packed for support, "
        "or a crash.info",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="--enroll: include what a fresh site ships (builtin roles, stock users and "
        "groups, shipped rules, the default BI pack, stock global settings)",
    )
    parser.add_argument(
        "--user",
        help=f"--enroll: REST user for every site [{DEFAULTS['user']}]",
    )
    parser.add_argument(
        "--secret",
        help=f"--enroll: that user's password or automation secret [{DEFAULTS['secret']}]",
    )
    parser.add_argument(
        "--only-site",
        action="append",
        metavar="SITE",
        help="only apply this site (repeatable); default: every site in the playbook",
    )
    parser.add_argument(
        "--only-host",
        action="append",
        metavar="HOST",
        help="only apply this host (repeatable); everything else of the site still applies",
    )
    parser.add_argument(
        "--skip",
        action="append",
        metavar="FEATURE",
        choices=SKIPPABLE,
        help=f"leave out one kind of thing (repeatable): {', '.join(SKIPPABLE)}",
    )
    parser.add_argument(
        "--protect",
        action="append",
        metavar="SITE",
        help="never stop, remove or re-version this site, whatever the run or --rm says "
        "(repeatable)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        metavar="FILE",
        help="append every line of the run to FILE with the wall-clock time, debug lines "
        "and request timings included",
    )
    parser.add_argument(
        "--phase",
        action="append",
        metavar="NAME",
        help="only run this phase (repeatable); default: every phase, in order",
    )
    parser.add_argument(
        "--list-phases",
        action="store_true",
        help="list the phases the playbook defines and exit",
    )
    parser.add_argument(
        "--on-conflict",
        choices=CONFLICT_MODES,
        help="what to do with objects that already exist (default: from the playbook, else skip)",
    )
    parser.add_argument(
        "--mock-auth",
        choices=MOCK_AUTH_MODES,
        help="when cmk-dev-site-mock-auth (the OIDC login a cloud site needs) runs along: "
        "for every cloud site of the run, only for those it creates, always or never "
        f"(default: from the playbook, else {MOCK_AUTH_DEFAULT})",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="change nothing; replay the playbook's generators and check the site against it",
    )
    parser.add_argument(
        "--tour-only",
        action="store_true",
        help="change nothing; replay the playbook's tours on the sites as they stand",
    )
    parser.add_argument(
        "--seed",
        metavar="VALUE",
        help="override the playbook's seed for Python snippets",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="run the probes, print every write that would happen, change nothing",
    )
    parser.add_argument(
        "--demo",
        nargs="?",
        const=DEMO_MODES[0],
        choices=DEMO_CHOICES,
        metavar="MODE",
        help="do it visibly: every command and REST call typed out in a demo tab, a browser "
        "showing the GUI - 'hybrid' (default) types groups, users and hosts into it and "
        "clicks discovery and activation, 'showcase' only shows what REST made, 'full' also "
        "starts each rule there (needs Playwright); 'off' overrides the playbook's `demo:`",
    )
    parser.add_argument(
        "--demo-speed",
        type=float,
        default=1.0,
        metavar="FACTOR",
        help="--demo's typing and pointer speed (2: twice as fast)",
    )
    parser.add_argument(
        "--demo-wait",
        type=float,
        default=10.0,
        metavar="SECONDS",
        help="--demo: how long to wait for an activation or service discovery clicked in the "
        "GUI before the run goes on (default: 10)",
    )
    parser.add_argument(
        "--deploy",
        nargs="?",
        const="yes",
        choices=DEPLOY_CHOICES,
        metavar="MODE",
        help="cmk-dev-deploy from the site's checkout once a site stands: 'yes' deploys once "
        "(--full) as a step of the run, 'watch' presses the site window's deploy (full, then "
        "watch; without the full screen: like 'yes'), 'no'/'off' (default) leaves it to the "
        "button; overrides the playbook's `deploy:`",
    )
    parser.add_argument("--report", type=Path, metavar="FILE", help="write the summary as JSON")
    parser.add_argument(
        "--dump-root",
        metavar="DIR",
        help="the zeug_cmk checkout a bare 'agent_dump'/'snmp_walk' name is looked up in "
        "(default: from use-dump on the PATH, else a zeug_cmk beside the playbook's checkout "
        "or the current directory)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help=f"read defaults from FILE instead of {CONFIG_PATH}",
    )
    for name, (default, text) in BOOL_FLAGS.items():
        flag = f"--{name.replace('_', '-')}"  # the config file keeps the underscore
        flags = ["-v", flag] if name == "verbose" else [flag]
        parser.add_argument(
            *flags,
            action=argparse.BooleanOptionalAction,
            default=None,
            help=f"{text} [{'on' if default else 'off'}]",
        )
    opts = parser.parse_args(argv)
    # what the command line actually said, before the config file fills the gaps
    opts.from_cli = {
        name
        for name in (*BOOL_FLAGS, *CONFIG_STRINGS, "demo")
        if getattr(opts, name, None) is not None
    }
    apply_config(opts, read_config(opts.config, parser.error))
    return opts


def read_config(path: Path | None, fail: Callable[[str], NoReturn]) -> dict[str, Any]:
    """The defaults file. Only what the command line also offers, so nothing is hidden."""
    explicit = path is not None
    path = path or CONFIG_PATH
    if not path.is_file():
        if explicit:
            fail(f"--config: no such file: {path}")
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        fail(f"{path}: {exc}")
        return {}
    known = set(BOOL_FLAGS) | set(CONFIG_STRINGS)
    for key, value in data.items():
        if key not in known:
            fail(f"{path}: unknown setting '{key}' - known: {', '.join(sorted(known))}")
        elif key in BOOL_FLAGS and not isinstance(value, bool):
            fail(f"{path}: '{key}' must be true or false, not {value!r}")
        elif key in CONFIG_STRINGS:
            choices = CONFIG_STRINGS[key]
            if not isinstance(value, str):
                fail(f"{path}: '{key}' must be a string, not {value!r}")
            elif choices and value not in choices:
                fail(f"{path}: '{key}' must be one of {', '.join(choices)}, not '{value}'")
    return data


def apply_config(opts: argparse.Namespace, config: dict[str, Any]) -> None:
    """Command line beats playbook beats config file beats built-in."""
    CONFIG_DEFAULTS.clear()
    CONFIG_DEFAULTS.update({k: v for k, v in config.items() if k in DEFAULTS})
    for name, (default, _) in BOOL_FLAGS.items():
        if getattr(opts, name) is None:
            setattr(opts, name, bool(config.get(name, default)))
    for name in CONFIG_STRINGS:
        # on_conflict and dump_root have no built-in default and must stay None:
        # on_conflict None is "whatever the playbook says", and DEFAULTS["on_conflict"]
        # is the fallback for a playbook that says nothing, not a command-line default
        if getattr(opts, name, None) is None:  # `editor` has no command-line option
            setattr(opts, name, config.get(name, None if name in NO_BUILTIN else DEFAULTS[name]))
    SETTINGS.dump_root = Path(opts.dump_root).expanduser() if opts.dump_root else None
    SETTINGS.alerts = bool(opts.alert)
    SETTINGS.privileged = bool(opts.privileged)
    SETTINGS.log_file = opts.log_file
    SETTINGS.protected = frozenset(opts.protect or ())
    SETTINGS.demo_speed = max(getattr(opts, "demo_speed", 1.0), 0.05)
    SETTINGS.demo_wait = max(getattr(opts, "demo_wait", 10.0), 0.0)
    SETTINGS.complain = bool(opts.complain)
    apply_demo(opts)


def apply_demo(opts: argparse.Namespace) -> None:
    """--demo and --deploy (or the playbook's `demo:`, `deploy:`) into SETTINGS; 'off' and
    nothing are the same."""
    demo = getattr(opts, "demo", None)
    SETTINGS.demo = None if demo in (None, "off") else demo
    SETTINGS.demo_browser = bool(SETTINGS.demo) and not getattr(opts, "dry_run", False)
    deploy = getattr(opts, "deploy", None) or "off"
    # --verify-only and --tour-only build nothing: nothing to deploy either
    idle = getattr(opts, "verify_only", False) or getattr(opts, "tour_only", False)
    SETTINGS.deploy = "off" if deploy == "no" or idle else deploy


def planned_items(
    phases: list[Phase], plan: SetupPlan, opts: argparse.Namespace
) -> list[tuple[tuple[str, ...], int]]:
    """The boxes this run is expected to tick, before it starts.

    Keys are the (stage, kind, ident) the report rows carry: a three-part key
    is one box, a two-part key a group that many boxes are expected in. It is
    a forecast, not a contract - a view reconciles it with what arrives, so a
    wrong number costs nothing but a different total.
    """
    forecast = _Forecast(verify=bool(opts.verify))
    forecast.setup(
        plan,
        verify=bool(opts.verify or opts.verify_only),
        mock_auth=getattr(opts, "mock_auth", None) or MOCK_AUTH_DEFAULT,
    )
    only = set(opts.only_site or [])
    for phase in phases:
        for spec in phase.specs:
            if (not only or spec.name in only) and not getattr(opts, "tour_only", False):
                forecast.site(_stage(phase, spec.name), spec)
        if SETTINGS.demo_browser:
            for idx, (step, site) in enumerate(zip(phase.tour, tour_sites(phase), strict=True), 1):
                forecast.box(_stage(phase, site), "tour", tour_ident(idx, step))
    forecast.deploys(phases, only)
    return forecast.items


def _stage(phase: Phase, site: str) -> str:
    """The status tree's stage of a site in a phase."""
    return site if phase.name == "main" else f"{phase.name} / {site}"


class _Forecast:
    """planned_items() in parts, in the order the run reports its rows."""

    def __init__(self, *, verify: bool) -> None:
        """Nothing forecast yet; `verify` adds the read-back of every site."""
        self.verify = verify
        self.items: list[tuple[tuple[str, ...], int]] = []

    def box(self, *key: str) -> None:
        self.items.append((key, 0))

    def group(self, stage: str, kind: str, expected: int) -> None:
        self.items.append(((stage, kind), expected))

    def deploys(self, phases: list[Phase], only: set[str]) -> None:
        """--deploy=yes: one box in each site's first phase."""
        first = {s.name: _stage(phase, s.name) for phase in reversed(phases) for s in phase.specs}
        for site, stage in first.items():
            if SETTINGS.deploy == "yes" and (not only or site in only):
                self.box(stage, "deploy", site)

    def created(self, plan: SetupPlan) -> None:
        for step in plan.to_create():
            self.box("setup", "site", step.name)
            self.box("setup", "site config", step.name)
            if step.spec.preset == "development":
                self.box("setup", "site config", f"{step.name} language")

    def setup(self, plan: SetupPlan, *, verify: bool, mock_auth: str) -> None:
        for name in plan.versions:
            self.box("setup", "version", name)
        if plan.needs_mock_auth(mock_auth):
            self.box("setup", "mock auth", f"port {OIDC_PORT}")
        self.created(plan)
        for step in plan.to_update():
            self.box("setup", "site update", step.name)
        for step in plan.sites:
            if step.central:
                self.box("setup", "connection", f"{step.central} -> {step.name}")
        if verify:
            for name in plan.versions:
                self.box("setup", "verify", f"version {name}")
            for step in plan.sites:
                self.box("setup", "verify", f"site {step.name}")

    def site(self, stage: str, spec: SiteSpec) -> None:
        self._configuration(stage, spec)
        self._hosts(stage, spec)
        self._discovery(stage, spec)
        if self.verify:
            self._verification(stage, spec)

    def _configuration(self, stage: str, spec: SiteSpec) -> None:
        for kind, names in (
            ("role", spec.roles),
            ("contact group", spec.contact_groups),
            ("host group", spec.host_groups),
            ("host tag group", spec.host_tag_groups),
            ("user", spec.users),
            ("global setting", spec.global_settings),
        ):
            for name in names:
                self.box(stage, kind, str(name))
        for section, domain in (
            ("packs", "bi_pack"),
            ("rules", "bi_rule"),
            ("aggregations", "bi_aggregation"),
        ):
            entries = spec.bi_config.get(section)
            for ident in entries if isinstance(entries, dict) else ():
                self.box(stage, domain, str(ident))
        for idx, raw in enumerate(spec.rules):
            if isinstance(raw, dict) and raw.get("ruleset"):
                self.box(stage, "rule", f"{raw['ruleset']}:{raw.get('id', idx + 1)}")

    def _hosts(self, stage: str, spec: SiteSpec) -> None:
        hosts = spec.real_hosts
        for folder in sorted({host.folder for host in hosts + spec.clusters}):
            self.box(stage, "folder", folder)
        self._boxes_or_group(stage, "host", [host.name for host in hosts])
        for host in hosts:
            if host.snmp_walk:
                self.box(stage, "walk", host.name)
            elif host.agent_dump or (host.agent_services and host.transport == "dump"):
                self.box(stage, "dump", host.name)
            if host.register_agent:
                self.box(stage, "agent", host.name)
        for host in spec.clusters:
            self.box(stage, "cluster", host.name)
        for host in spec.shadow_hosts:
            self.box(stage, "shadow", host.name)
        for claim in relation_claims(spec.hosts):
            self.box(stage, "relation", claim.ident)

    def _discovery(self, stage: str, spec: SiteSpec) -> None:
        if spec.agent_discovery == "cmk-dev-site" and any(h.register_agent for h in spec.hosts):
            self.box(stage, "discovery", spec.name)  # the cmk -n; cmk -vI pass
        self._boxes_or_group(stage, "discovery", [host.name for host in spec.discovered])
        for host in spec.clusters:
            self.box(stage, "discovery", host.name)

    def _verification(self, stage: str, spec: SiteSpec) -> None:
        # remotes, contact groups, host groups, roles, users and rules always report
        sections = 6 + sum(
            bool(x)
            for x in (
                spec.real_hosts,
                spec.shadow_hosts,
                spec.bi_config,
                spec.global_settings,
                spec.host_tag_groups,
                any(host.services for host in spec.hosts),
            )
        )
        self.group(stage, "verify", sections)

    def _boxes_or_group(self, stage: str, kind: str, names: list[str]) -> None:
        """One box per name - or, from BULK_THRESHOLD on, a counted group, as bulk calls report."""
        if len(names) < BULK_THRESHOLD:
            for name in names:
                self.box(stage, kind, name)
        elif names:
            self.group(stage, kind, len(names))


def print_outcome(opts: argparse.Namespace, setup: Setup, exit_code: int | None, log: Log) -> None:
    """Where to go and look.

    `exit_code is None` is the moment the sites are up and the run is about to
    wait - that is when the url is worth something. The closing box is then
    left out unless the run failed after all, because it would say the same
    thing about sites that are gone.
    """
    if opts.dry_run or (exit_code == EXIT_OK and setup.outcome_shown):
        return
    sys.stdout.flush()  # the summary table goes to stdout; the box is the last word
    setup.outcome_shown = True
    specs = [step.spec for step in setup.plan.sites if step.central is None]
    standing = exit_code is None or opts.keep
    exists = set(setup.inventory.sites) | set(setup.created_sites)
    live = [
        spec
        for spec in specs
        if spec.name in exists and (standing or spec.name not in setup.created_sites)
    ]
    gone = [spec.name for spec in specs if spec not in live]
    body = Text()
    width = max((len(spec.name) for spec in live), default=0)
    for spec in live:
        hint = isinstance(log.ui, TextualUI)
        body.append(site_banner(spec.name, site_url(spec), site_logins(spec), width, hint=hint))
        body.append("\n")
    if gone:
        body.append(f"removed again (no --keep): {', '.join(gone)}\n", style="dim")
    if not body.plain:
        body.append("nothing to show", style="dim")
    ok = exit_code is None or exit_code == EXIT_OK
    what = "ready" if len(live) != 1 else "site ready"
    title = Text(
        f"✓ {len(live)} {what}" if ok else f"✗ failed - exit code {exit_code}",
        style="bold green" if ok else "bold red",
    )
    body.rstrip()  # in place, and it returns None - the panel needs the Text itself
    log.box(Panel(body, title=title, border_style="green" if ok else "red", expand=False))


def print_machine() -> None:
    """The last word: what the machine has now, one line per directory."""
    sys.stdout.flush()
    print("\n== what is left on this machine")
    for directory in (OMD_VERSIONS, OMD_SITES):
        try:
            names = sorted(entry.name for entry in directory.iterdir())
        except OSError:  # missing, or not readable: nothing to show either way
            names = []
        print(f"{directory}: {' '.join(names) or 'none'}")


def run_stages(
    phases: list[Phase], playbook: Playbook, setup: Setup, rows: list[Row], failures: list[str]
) -> None:
    """The run inside `setup`: every phase, every site, the pauses between them."""
    warned = [0, 0, 0]
    setup.unpurged = purge_folders(phases)
    setup.log.ui.on_request = lambda request: apply_playbooks(
        request, setup, rows, failures, warned
    )
    _build_stage(playbook, setup, rows, failures, warned)
    show_unmanaged(setup)
    done: list[str] = []
    for idx, phase in enumerate(phases):
        if len(phases) > 1 or phase.name != "main":
            headline = f"phase '{phase.name}'"
            setup.log.head(headline + (f" - {phase.description}" if phase.description else ""))
        _run_phase(phase, setup, rows, failures, done)
        run_tour(phase, setup, rows)
        # implicit 'main' phase: the only wait is the one before shutdown
        stage = f"phase '{phase.name}'" if playbook.explicit else "setup"
        warn_problems(setup.log, rows, failures, warned)
        if idx == len(phases) - 1:
            print_outcome(setup.opts, setup, None, setup.log)  # while the sites are still up
            announce_finished(setup, rows)
            then = "finish" if setup.opts.keep else "revert and finish"
            pause(stage, then, setup.opts, setup.log, final=True)
        elif playbook.explicit:
            pause(stage, "continue", setup.opts, setup.log)


# what a re-run does with a change on a site that stands (change_summary)
CREATION_ONLY: Final = ("omd_config", "preset")  # only `omd create` takes them
STARTUP_ONLY: Final = (*PLAYBOOK_CHOICES, "complain")  # read when cmk-up starts
NAMED_KEYS: Final = (
    "hosts",
    "users",
    "roles",
    "contact_groups",
    "host_groups",
    "host_tag_groups",
    "service_groups",
    "time_periods",
)
SUMMARY_STYLES: Final = {"✓": "green", "⚠": "yellow", "✗": "red", "+": "cyan", "-": "dim"}


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _phases_of(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """A phases playbook's phases by name (a half-typed one is no phase)."""
    phases: list[Any] = raw["phases"] if isinstance(raw.get("phases"), list) else []
    return {
        str(phase.get("name", idx + 1)): phase
        for idx, phase in enumerate(phases)
        if isinstance(phase, dict)
    }


def _sites_of(raw: dict[str, Any]) -> dict[str, object]:
    """A playbook's sites by name, `phase/site` in a phases playbook; a generator (a
    string) declares none here, it counts as one change of its own."""
    return {
        **{str(name): spec for name, spec in _mapping(raw.get("sites")).items()},
        **{
            f"{phase}/{name}": spec
            for phase, raw_phase in _phases_of(raw).items()
            for name, spec in _mapping(raw_phase.get("sites")).items()
        },
    }


def _site_lines(before: dict[str, object], after: dict[str, object]) -> list[tuple[str, str, str]]:
    """change_summary for the sites: created, dropped, half-typed, and key by key."""
    gone = [name for name in before if name not in after]
    new_sites = [name for name in after if name not in before]
    renamed = (
        f" (renamed from {gone[0]}? that one stays)" if len(gone) == len(new_sites) == 1 else ""
    )
    return [
        *((name, "+", f"new site - created{renamed}") for name in new_sites),
        *((name, "-", "site no longer declared - stays until the revert") for name in gone),
        *(
            (name, "✗", "not a mapping - the playbook would not load")
            for name, spec in after.items()
            if spec is not None and not isinstance(spec, dict)
        ),
        *(
            (name, mark, what)
            for name, spec in after.items()
            if name in before and isinstance(spec, dict | None)
            for old in [_mapping(before[name])]
            for key in sorted(set(_mapping(spec)) | set(old))
            if _mapping(spec).get(key) != old.get(key)
            for mark, what in _key_changes(key, old.get(key), _mapping(spec).get(key))
        ),
    ]


def _phase_lines(was: dict[str, Any], now: dict[str, Any]) -> list[tuple[str, str, str]]:
    """change_summary for what a phase declares besides its sites' entries."""
    before, after = _phases_of(was), _phases_of(now)
    return [
        *((f"phase {name}", "+", "new phase - runs") for name in after if name not in before),
        *(
            (f"phase {name}", "-", "phase dropped - what it made stays until the revert")
            for name in before
            if name not in after
        ),
        *(
            (f"phase {name}", "✓", f"~{key}" + (" (a generator)" if key == "sites" else ""))
            for name, phase in after.items()
            if name in before
            for key in ("description", "actions", "tour", "sites")
            if (key != "sites" or isinstance(phase.get(key), str))
            and phase.get(key) != before[name].get(key)
        ),
    ]


def _named(value: object, key: str) -> dict[str, object] | None:
    """A container as {name: entry}; None for a generator (a string) or something odd."""
    if key == "rules" and isinstance(value, list):
        return {
            str(r.get("id", idx)) if isinstance(r, dict) else str(idx): r
            for idx, r in enumerate(value)
        }
    return {str(k): v for k, v in value.items()} if isinstance(value, dict) else None


def _key_changes(key: str, old: object, new: object) -> list[tuple[str, str]]:
    """(mark, what) for one changed site key."""
    kind = key.removesuffix("s") if key in (*NAMED_KEYS, "rules") else key
    was, now = _named(old or {}, key), _named(new or {}, key)
    if key in CREATION_ONLY:
        return [("⚠", f"{key} changed - only taken when a site is created, ignored here")]
    if key == "version":
        return [("✗", "version changed - a standing site keeps its own: refused")]
    if key == "disabled" and new:
        return [("-", "disabled - what it made stays until the revert")]
    if key not in (*NAMED_KEYS, "rules") or was is None or now is None:
        return [("✓", f"~{key}" + (" (a generator)" if isinstance(new, str) else ""))]
    return [
        *(("✓", f"+{kind} {name}") for name in now if name not in was),
        *(("✓", f"~{kind} {name}") for name in now if name in was and now[name] != was[name]),
        *(
            ("-", f"{kind} {name} dropped - stays until the revert")
            for name in was
            if name not in now
        ),
    ]


def change_summary(old: str, new: str) -> list[tuple[str, str, str]]:
    r"""What re-running a changed playbook does to the sites that stand: (where, mark, what),
    ✓ applied, ⚠ ignored on a standing site, ✗ refused, + created, - left until the revert.

    >>> old = "sites: {v300: {users: {red: {}}, omd_config: {CORE: cmc}}}\n"
    >>> new = ("sites: {v300: {users: {red: {}, blue: {}}, omd_config: {CORE: nagios}},"
    ...        " v301: {}}\n")
    >>> for line in change_summary(old, new): print(*line)
    v300 ⚠ omd_config changed - only taken when a site is created, ignored here
    v300 ✓ +user blue
    v301 + new site - created
    >>> for line in change_summary("sites: {v300: {}}", "sites: {v310: {}}\ndemo: full"):
    ...     print(*line)
    v300 - site no longer declared - stays until the revert
    v310 + new site - created (renamed from v300? that one stays)
    playbook ⚠ demo changed - read when cmk-up starts, ignored here
    """
    try:
        was, now = (_as_dict(yaml.safe_load(text), "playbook") for text in (old, new))
    except (yaml.YAMLError, PlaybookError) as exc:
        return [("playbook", "✗", f"cannot be read: {str(exc).splitlines()[0]}")]
    every_site = ("defaults", "versions", "imports", "script", "include")
    lines = [
        *_site_lines(_sites_of(was), _sites_of(now)),
        *_phase_lines(was, now),
        *(
            ("playbook", "⚠", f"{key} changed - read when cmk-up starts, ignored here")
            for key in STARTUP_ONLY
            if was.get(key) != now.get(key)
        ),
        *(
            ("playbook", "✓", f"~{key} - every site")
            for key in every_site
            if was.get(key) != now.get(key)
        ),
        *(
            ("playbook", "✓", f"~{key}" + (" (a generator)" if key == "sites" else ""))
            for key in sorted(set(was) | set(now))
            if key not in (*STARTUP_ONLY, *every_site, "phases")
            and (key != "sites" or isinstance(now.get(key), str))
            and was.get(key) != now.get(key)
        ),
    ]
    return sorted(lines, key=lambda line: (line[0] == "playbook", line[0]))  # stable per site


def summary_text(lines: Sequence[tuple[str, str, str]]) -> Text:
    """change_summary as the dialog shows it, one line per change, the site in front."""
    width = max((len(where) for where, _, _ in lines), default=0)
    return Text("\n").join(
        Text.assemble((f"{where:<{width}}  ", "bold"), (f"{mark} {what}", SUMMARY_STYLES[mark]))
        for where, mark, what in lines
    )


def deploying_warning(sites: Sequence[str]) -> str:
    """What applying a playbook means for a running cmk-dev-deploy.

    >>> print(deploying_warning(["v300"]))
    ⚠ cmk-dev-deploy runs for v300. Applying does not stop it: the playbook's
    activations, restarts and a keep_updated `omd update` happen beside it, and a deploy
    in flight may fail or land in a site that is restarting. Held, it stops now and goes
    on as it was once the playbook is applied (watching or one deploy, no --full).
    """
    return (
        f"⚠ cmk-dev-deploy runs for {', '.join(sites)}. Applying does not stop it: the "
        "playbook's\nactivations, restarts and a keep_updated `omd update` happen beside it, "
        "and a deploy\nin flight may fail or land in a site that is restarting. Held, it "
        "stops now and goes\non as it was once the playbook is applied (watching or one deploy, "
        "no --full)."
    )


def file_texts(paths: Iterable[Path]) -> dict[Path, str]:
    """What the files say now; a file that is gone or unreadable says nothing."""
    texts = {}
    for path in paths:
        with suppress(OSError, UnicodeDecodeError):
            texts[path] = path.read_text(encoding="utf-8")
    return texts


def playbook_diff(old: dict[Path, str], new: dict[Path, str]) -> Text:
    r"""What changed in the watched files, as a coloured unified diff.

    >>> print(playbook_diff({Path("a.yaml"): "x: 1\n"}, {Path("a.yaml"): "x: 2\n"}).plain)
    --- a.yaml
    +++ a.yaml
    @@ -1 +1 @@
    -x: 1
    +x: 2
    """
    style = {"+": "green", "-": "red", "@": "cyan"}
    lines = [
        line.rstrip("\n")
        for path in sorted(set(old) | set(new))
        if old.get(path) != new.get(path)
        for line in difflib.unified_diff(
            old.get(path, "").splitlines(keepends=True),
            new.get(path, "").splitlines(keepends=True),
            str(path),
            str(path),
        )
    ]
    return Text("\n").join(Text(line, style=style.get(line[:1], "")) for line in lines)


@dataclass(frozen=True)
class ApplyRequest:
    """A playbook to apply at a pause of the running session (the Status box's add)."""

    paths: tuple[Path, ...]  # merged like several playbooks on the command line
    on_conflict: str  # CONFLICT_MODES
    verify: bool = False
    own: bool = False  # the run's own playbook again: --phase and --only-site name its parts


def merged_plans(old: SetupPlan, new: SetupPlan) -> SetupPlan:
    """What the revert has to know of after a playbook was added: both plans' versions and
    sites, the earlier step of a site in both.

    >>> a = SetupPlan({}, {"3.0": "dir-a"}, [SiteStep(SiteSpec("v300", "", "", "", "", "", "", 1),
    ...                                                None, None)])
    >>> b = SetupPlan({}, {"2.5": None}, [SiteStep(SiteSpec("v300", "", "", "", "", "", "", 1),
    ...                                            None, "x"), SiteStep(SiteSpec("v250", "", "",
    ...                                            "", "", "", "", 1), None, None)])
    >>> merged = merged_plans(a, b)
    >>> merged.resolved, [(s.name, s.exists_on) for s in merged.sites]
    ({'3.0': 'dir-a', '2.5': None}, [('v300', None), ('v250', None)])
    """
    known = {step.name for step in old.sites}
    return SetupPlan(
        versions={**old.versions, **new.versions},
        resolved={**old.resolved, **new.resolved},
        sites=[*old.sites, *(step for step in new.sites if step.name not in known)],
        unused=old.unused,
    )


def apply_playbooks(
    request: ApplyRequest, setup: Setup, rows: list[Row], failures: list[str], warned: list[int]
) -> None:
    """One more playbook into the running session, at a pause: built and applied like the
    run's own - the command line's layer, --skip, --no-privileged and --only-host included,
    --phase only for the run's own playbook - without pauses; the revert takes back what it
    created as well. A failure is a dialog, the session goes on. `warned`: run_stages', so
    no problem is shown twice."""
    log, opts = setup.log, setup.opts
    name = ", ".join(path.name for path in request.paths)
    log.head(f"applying {name} ({request.on_conflict})")
    remember_playbooks([str(path) for path in request.paths], request.paths)
    saved = opts.pause, opts.verify
    old = setup.plan
    try:
        overrides = {**_overrides(opts), "on_conflict": request.on_conflict}
        playbook = load_playbook(request.paths[0], overrides, also=request.paths[1:])
        phases = _selected_phases(playbook.phases, opts) if request.own else playbook.phases
        prepared = _prepared(playbook, phases, opts, log)
        assert prepared.inventory is not None and prepared.plan is not None  # _prepared's
        setup.inventory, setup.plan = prepared.inventory, prepared.plan
        for row in prepared.skipped:
            rows.append(row)
            log.row(row)
        opts.pause, opts.verify = False, request.verify
        log.planned(planned_items(prepared.phases, setup.plan, opts))
        _build_stage(playbook, setup, rows, failures, warned)
        done: list[str] = []
        for phase in prepared.phases:
            _run_phase(phase, setup, rows, failures, done)
            run_tour(phase, setup, rows)
        log.good(f"{name}: applied")
    except CmkUpError as exc:
        log.error(f"{name}: {exc}")
        log.problem(
            f"{name} not applied",
            str(exc).splitlines(),
            "What it did so far stays and is reverted with the rest; the session goes on.",
        )
    finally:
        opts.pause, opts.verify = saved
        setup.plan = merged_plans(old, setup.plan)
    warn_problems(log, rows, failures, warned)


def show_unmanaged(setup: Setup) -> None:
    """Every other site on the machine gets a window too, to watch and control: its logs,
    its buttons, deploy - links without credentials, cmk-up knows none."""
    if setup.opts.dry_run or not SETTINGS.privileged or not setup.log.ui.has_site_windows:
        return
    managed = {step.name for step in setup.plan.sites}
    for site, version in sorted(setup.inventory.sites.items()):
        if site not in managed:
            setup.log.site_up(site, version, f"http://localhost/{site}/")
            if not site_running(site):
                setup.log.site_down(site)


def site_running(site: str) -> bool:
    """Whether the site's own Apache answers: the system one says 503 for a stopped site."""
    with suppress(requests.RequestException):
        url = f"http://localhost/{site}/check_mk/login.py"
        return requests.get(url, timeout=5, allow_redirects=False).status_code != (
            HTTPStatus.SERVICE_UNAVAILABLE
        )
    return False


def purge_folders(phases: list[Phase]) -> dict[str, set[str]]:
    """Per site, the folders --purge deletes before its first phase: those of its hosts in
    every phase, so no phase wipes what an earlier one built."""
    names = {spec.name for phase in phases for spec in phase.specs}
    return {
        name: {
            host.folder
            for phase in phases
            for spec in phase.specs
            if spec.name == name
            for host in spec.hosts
        }
        for name in names
    }


def _build_stage(
    playbook: Playbook, setup: Setup, rows: list[Row], failures: list[str], warned: list[int]
) -> None:
    """Versions and sites, before any phase: installed, created, started, verified."""
    opts, plan = setup.opts, setup.plan
    # one stage: versions get installed on the way to the sites that need
    # them. Silent unless the playbook declares versions or something has to
    # be installed or created - a plain playbook on existing sites looks as before
    building = bool(plan.versions) and bool(
        playbook.versions or plan.to_install() or plan.to_create()
    )  # plan.versions is empty when --no-privileged left every version out
    if not opts.verify_only:  # before any site is created: cmk-dev-site checks for it too
        setup.start_mock_auth()
    if building:
        setup.describe()
        if not (opts.verify_only or opts.tour_only):
            setup.install_versions()
            setup.create_sites()
            setup.update_sites()
        if (opts.verify or opts.verify_only) and not opts.dry_run:
            failures.extend(setup.verify())
    # outside that block: a site can be stopped without anything to build
    if not opts.verify_only:
        setup.ensure_running()
    if building and playbook.explicit:
        warn_problems(setup.log, rows, failures, warned)
        pause("sites", "continue", opts, setup.log)


def _run_phase(
    phase: Phase, setup: Setup, rows: list[Row], failures: list[str], done: list[str]
) -> None:
    """Every site of one phase; `done` collects what was applied, for the error message."""
    for spec in phase.specs:
        if (why := _not_running(spec, setup)) is not None:
            if why:
                setup.log.warning(why)
            continue
        runner = SiteRunner(spec, setup.log, setup.opts, phase, setup)
        setup.runners[spec.name] = runner
        try:
            failures.extend(runner.run())
        except CmkUpError:
            if done:
                setup.log.info(f"already applied: {', '.join(done)}")
            raise
        finally:
            rows.extend(runner.rows)
        done.append(f"{phase.name}/{spec.name}")
        _deploy_once(runner, setup)
        setup.log.site_ready(spec.name)


def _deploy_once(runner: SiteRunner, setup: Setup) -> None:
    """--deploy=yes (watch without a site window): cmk-dev-deploy once, after the site's
    first phase, as the developer from the site's checkout."""
    site = runner.spec.name
    if (
        SETTINGS.deploy == "off"
        or (SETTINGS.deploy == "watch" and setup.log.ui.has_site_windows)
        or site in setup.deployed
    ):
        return
    setup.deployed.add(site)
    checkout, why = deploy_checkout(setup.inventory.sites[site], runner.spec.checkout)
    if checkout is None:
        runner.record("deploy", site, "skipped", Text.from_markup(why).plain)
        return
    (argv,) = deploy_argvs(checkout, site, full=True, watch=False)
    if setup.opts.dry_run:
        setup.log.dry(help_command(argv))
        runner.record("deploy", site, "deployed", "dry run")
        return

    def sink(source: str, line: str) -> None:
        setup.log.proc(f"{site} {source}", line)

    try:
        setup.prime_sudo()
        if not (deploy_ready(site) or deploy_setup(setup.log, checkout, site, sink)):
            raise CmkUpError("cmk-dev-deploy is not set up - see above")
        # stdin closed (feed), unbuffered, in the checkout: as the Watcher starts it
        cmd = ["env", "-C", str(checkout), "PYTHONUNBUFFERED=1", *argv]
        setup.log.run(cmd, "deploy", f"deploying {site}", feed="")
    except CmkUpError as exc:
        runner.record("deploy", site, "failed", str(exc))
        return
    runner.record("deploy", site, "deployed", f"from {checkout}")


def _not_running(spec: SiteSpec, setup: Setup) -> str | None:
    """Why this site is left out of the phase ("" to say nothing), or None to run it."""
    opts = setup.opts
    if opts.only_site and spec.name not in set(opts.only_site):
        return ""
    if spec.name not in setup.inventory.sites:
        why = "yet - skipping its probes" if opts.dry_run else "- skipping it"
        return f"site '{spec.name}' does not exist {why}"
    if opts.dry_run and spec.name in setup.started_sites:
        # a dry run only said it would start it, so it still answers nothing
        return f"site '{spec.name}' would be started first - skipping its probes"
    return None


def main(argv: list[str] | None = None) -> int:
    """`main()` reads the command line; `main([...])` serves callers and tests."""
    try:
        return _cli(sys.argv[1:] if argv is None else argv)
    except KeyboardInterrupt:
        # the Setup context manager has already undone what it could
        print("\ninterrupted", file=sys.stderr)
        return 130


def _start_dialog_wanted(opts: argparse.Namespace) -> bool:
    """Nothing to do on the command line, but a terminal to ask on."""
    return (
        opts.playbook is None
        and opts.rm is None
        and opts.enroll is None
        and opts.init is None
        and bool(opts.tui)
        and sys.stdin.isatty()
        and sys.stdout.isatty()
    )


def _argument_error(opts: argparse.Namespace) -> str | None:
    """What does not go together on this command line, or None."""
    writing = opts.enroll if opts.enroll is not None else opts.init
    if writing is not None and opts.playbook is not None:
        return "--enroll and --init take no playbook - they write one"
    if opts.rm is not None and writing is not None:
        return "--rm takes the machine apart; --enroll and --init write a file - pick one"
    if opts.enroll is not None and opts.init is not None:
        return "--enroll reads this machine, --init writes a blank one - pick one"
    if writing is None and opts.rm is None and opts.playbook is None:
        return "a playbook is required (--init FILE writes one to start from)"
    if opts.from_crash is not None and opts.enroll is None:
        return "--from-crash writes a playbook - say where with --enroll FILE"
    return None


def _cli(argv: list[str]) -> int:
    opts = parse_args(argv)
    if opts.version_info:
        print(version_table(version_info(Path.cwd())))
        return 0
    if not _start_dialog_wanted(opts):
        return _run_cli(opts)
    chosen = StartApp(recent_playbooks(), example_playbooks(), Path.cwd()).run()
    return _cli([*chosen, *argv]) if chosen else EXIT_OK


def _run_cli(opts: argparse.Namespace) -> int:
    if (problem := _argument_error(opts)) is not None:
        Log().error(problem)
        return EXIT_PLAYBOOK
    given = [*([opts.playbook] if opts.playbook is not None else []), *opts.more_playbooks]
    if given.count(str(STDIN)) > 1:
        Log().error("'-' (stdin) can be given once")
        return EXIT_PLAYBOOK
    if str(STDIN) in given:
        try:
            SETTINGS.stdin_playbook = read_stdin_playbook()
        except PlaybookError as exc:
            Log().error(str(exc))
            return EXIT_PLAYBOOK
    if given:
        try:
            opts.playbook, *opts.more_playbooks = [
                STDIN if arg == str(STDIN) else resolve_playbook(arg) for arg in given
            ]
        except PlaybookError as exc:
            Log().error(str(exc))
            return EXIT_PLAYBOOK
        remember_playbooks(given, [opts.playbook, *opts.more_playbooks])

    # a full screen is for a run; writing a playbook is not one, and --list-phases
    # writes to stdout for a pipe
    plain_only = (
        opts.list_phases
        or opts.enroll is not None
        or opts.init is not None
        or (opts.rm is not None and opts.playbook is None)  # a wipe is not a run to watch
    )
    on_terminal = sys.stdin.isatty() and sys.stdout.isatty()
    if opts.tui and on_terminal and not plain_only:
        return _run_tui(opts)

    log = Log(verbose=opts.verbose)
    if opts.tui and not plain_only and not on_terminal:
        log.warning("the UI needs a terminal on both ends - printing the run instead (--no-tui)")
    try:
        return _execute(opts, log, report=True)[0]
    finally:
        log.stop_status()


@dataclass
class Prepared:
    """What a run knows before it touches anything - and what can fail early."""

    playbook: Playbook
    phases: list[Phase]
    specs: dict[str, SiteSpec]
    inventory: Inventory | None = None  # None: --rm goes first, so look later
    plan: SetupPlan | None = None
    skipped: list[Row] = field(default_factory=list)  # left out by --skip, --no-privileged


SKIPPABLE = (
    "agent",
    "bi",
    "contact_groups",
    "dumps",
    "global_settings",
    "host_groups",
    "remotes",
    "roles",
    "rules",
    "shadow",
    "users",
    "walks",
)
# what --no-privileged leaves out: everything that writes into a site as root or makes a site
PRIVILEGED = frozenset({"agent", "dumps", "global_settings", "remotes", "shadow", "walks"})
_SPEC_FEATURES = (  # feature -> SiteSpec field emptied by --skip
    ("global_settings", "global_settings"),
    ("bi", "bi_config"),
    ("rules", "rules"),
    ("users", "users"),
    ("roles", "roles"),
    ("contact_groups", "contact_groups"),
    ("host_groups", "host_groups"),
)


def _trimmed_phases(
    phases: list[Phase], opts: argparse.Namespace, skipped: list[Row]
) -> list[Phase]:
    """--skip, --no-privileged and --only-host applied to what the playbook declares."""
    skip = {feature: f"--skip {feature}" for feature in opts.skip or ()}
    if not opts.privileged:
        skip |= dict.fromkeys(PRIVILEGED - set(skip), "needs root (--no-privileged)")
    only = set(opts.only_host or ())
    if only and (unknown := only - {h.name for p in phases for s in p.specs for h in s.hosts}):
        raise PlaybookError(f"--only-host: not in the playbook: {', '.join(sorted(unknown))}")
    if not skip and not only:
        return phases
    return [
        replace(
            phase, specs=[_trimmed(phase.name, spec, skip, only, skipped) for spec in phase.specs]
        )
        for phase in phases
    ]


def _trimmed(
    phase: str, spec: SiteSpec, skip: dict[str, str], only: set[str], skipped: list[Row]
) -> SiteSpec:
    def note(kind: str, ident: str, why: str) -> None:
        skipped.append(Row(phase, spec.name, kind, ident, "skipped", why))

    hosts = []
    for declared in spec.hosts:
        if only and declared.name not in only:
            continue
        if feature := _host_feature(declared, spec, skip):
            note("host", declared.name, skip[feature])
            continue
        if declared.register_agent and "agent" in skip:
            note("agent", declared.name, skip["agent"])
            hosts.append(replace(declared, register_agent=False))
        else:
            hosts.append(declared)
    changes: dict[str, Any] = {"hosts": hosts}
    for feature, name in _SPEC_FEATURES:
        if feature in skip and (value := getattr(spec, name)):
            note(feature.replace("_", " "), f"{len(value)} declared", skip[feature])
            changes[name] = type(value)()
    if "remotes" in skip and spec.remotes:
        for remote in spec.remotes:
            note("site", remote, skip["remotes"])
        changes["remotes"] = []
    return replace(spec, **changes)


def _host_feature(host: Host, spec: SiteSpec, skip: dict[str, str]) -> str | None:
    """The skipped feature this host stands on, if any - such a host is left out whole."""
    uses = {
        "shadow": host.shadow,
        "walks": host.is_snmp,
        "dumps": bool(host.agent_dump or (host.services and host.transport == "dump")),
        "remotes": host.attributes.get("site") in spec.remotes,
    }
    return next((feature for feature, used in uses.items() if used and feature in skip), None)


def _overrides(opts: argparse.Namespace) -> dict[str, Any]:
    """The command line's layer; the config file is a layer below the playbook, not here."""
    overrides: dict[str, Any] = {}
    if opts.on_conflict and "on_conflict" in getattr(opts, "from_cli", {"on_conflict"}):
        overrides["on_conflict"] = opts.on_conflict
    if opts.seed is not None:
        overrides["seed"] = opts.seed
    return overrides


def _selected_phases(phases: list[Phase], opts: argparse.Namespace) -> list[Phase]:
    """--phase and --only-site applied; naming something the playbook lacks is an error."""
    if opts.phase:
        wanted = set(opts.phase)
        if unknown := wanted - {phase.name for phase in phases}:
            raise PlaybookError(f"--phase: not in the playbook: {', '.join(sorted(unknown))}")
        phases = [phase for phase in phases if phase.name in wanted]
    if opts.only_site:
        known = {spec.name for phase in phases for spec in phase.specs}
        if unknown := set(opts.only_site) - known:
            raise PlaybookError(f"--only-site: not in the playbook: {', '.join(sorted(unknown))}")
    return phases


def _imply_demo(opts: argparse.Namespace, phases: list[Phase]) -> None:
    """A tour needs the --demo browser: one without --demo (or `demo:`) gets the default."""
    toured = any(phase.tour for phase in phases)
    if getattr(opts, "tour_only", False) and not toured:
        raise PlaybookError("--tour-only: the playbook has no tour:")
    if toured and getattr(opts, "demo", None) is None:
        opts.demo = DEMO_MODES[0]


def prepare(opts: argparse.Namespace, log: Log) -> Prepared:
    """Load, filter and plan; raise on anything wrong. Nothing here needs sudo.

    Called before the full screen comes up, so a broken playbook is a line on
    the terminal and not a red line inside an app that closes over it. With
    --rm the plan is built later, against the machine the cleanup leaves.
    """
    playbook = load_playbook(
        opts.playbook, _overrides(opts), also=getattr(opts, "more_playbooks", [])
    )
    for url, copy in FETCHED.items():
        log.info(f"fetched {url} -> {tilde(copy)}")
    for key in PLAYBOOK_CHOICES:  # command line > playbook > config file
        if key not in getattr(opts, "from_cli", set()):
            setattr(opts, key, getattr(playbook, key) or getattr(opts, key, None))
    if "complain" not in getattr(opts, "from_cli", set()) and playbook.complain is not None:
        opts.complain = playbook.complain
    SETTINGS.complain = bool(getattr(opts, "complain", True))
    phases = _selected_phases(playbook.phases, opts)
    _imply_demo(opts, phases)
    apply_demo(opts)
    if SETTINGS.demo_browser and importlib.util.find_spec("playwright") is None:
        raise PlaybookError(PLAYWRIGHT_HINT)
    return _prepared(playbook, phases, opts, log, plan=opts.rm is None and not opts.list_phases)


def _prepared(
    playbook: Playbook,
    phases: list[Phase],
    opts: argparse.Namespace,
    log: Log,
    *,
    plan: bool = True,
) -> Prepared:
    """--skip, --no-privileged, --only-host and --only-site applied to `phases`, and
    (`plan`) the plan: the run's own playbook and one added to the session alike."""
    skipped: list[Row] = []
    phases = _trimmed_phases(phases, opts, skipped)
    # one spec per site name (the first phase's) decides version and creation
    specs: dict[str, SiteSpec] = {}
    for phase in phases:
        for spec in phase.specs:
            if not opts.only_site or spec.name in set(opts.only_site):
                specs.setdefault(spec.name, spec)
    prepared = Prepared(playbook, phases, specs, skipped=skipped)
    if plan:
        _plan(prepared, log)
    return prepared


def _run_tui(opts: argparse.Namespace) -> int:
    """The full-screen run; what can be wrong with the playbook is said before it opens."""
    # found here, on the terminal, not inside a screen that closes over its own error message
    early = Log(verbose=opts.verbose)
    try:
        prepared = prepare(opts, early)
    except CmkUpError as exc:
        early.stop_status()
        early.error(str(exc))
        return exc.exit_code
    finally:
        early.stop_status()
    app = CmkUpApp(opts, prepared)
    app.run()
    if app.rows:
        print_report(app.rows, Log(verbose=False))
    print_machine()
    return app.exit_code if app.exit_code is not None else (app.return_code or 0)


def _plan(prepared: Prepared, log: Log) -> None:
    log.status("discovering installed versions and sites")
    try:
        prepared.inventory = Inventory.discover()
        prepared.plan = SetupPlan.build(
            prepared.playbook.versions, list(prepared.specs.values()), prepared.inventory
        )
        if not SETTINGS.privileged:
            _unprivileged_plan(prepared, log)
        why = "no site of this run uses it (force_install: true installs it anyway)"
        for name in prepared.plan.unused:
            log.info(f"version '{name}': {why} - skipped")
            prepared.skipped.append(Row("setup", "-", "version", name, "skipped", why))
    finally:
        log.stop_status()


def _unprivileged_plan(prepared: Prepared, log: Log) -> None:
    """--no-privileged: no site gets created and no version installed; the rest runs."""
    assert prepared.plan is not None and prepared.inventory is not None
    why = "needs root (--no-privileged)"
    if missing := {step.name for step in prepared.plan.to_create()}:
        for name in sorted(missing):
            log.warning(f"site '{name}' does not exist - creating it {why}: skipped")
            prepared.skipped.append(Row("setup", name, "site", name, "skipped", why))
        prepared.specs = {n: s for n, s in prepared.specs.items() if n not in missing}
        prepared.plan = SetupPlan.build(
            prepared.playbook.versions, list(prepared.specs.values()), prepared.inventory
        )
    plan = prepared.plan
    for name in [n for n, where in plan.resolved.items() if where is None]:
        log.warning(f"version '{name}' would be installed - that {why}: skipped")
        prepared.skipped.append(Row("setup", "-", "version", name, "skipped", why))
        del plan.versions[name], plan.resolved[name]


def _execute(
    opts: argparse.Namespace, log: Log, *, report: bool, prepared: Prepared | None = None
) -> tuple[int, list[Row]]:
    """The run after argument checks; shared by the console and the TUI.

    `prepared` is what _cli worked out before the screen came up; the console
    path passes nothing and prepares here.
    """
    if opts.init is not None or opts.enroll is not None:
        return _write_mode(opts, log), []
    rows: list[Row] = []  # the cleanup writes into the same report the run does
    if opts.rm is not None:
        code = _wipe(opts, log, rows)
        if opts.playbook is None or code != EXIT_OK:
            if report:
                print_report(rows, log)
                print_machine()
            return code, rows
    if isinstance(log.ui, PlainUI):
        log.ui.tail_logs = bool(getattr(opts, "logs", False))
    ready = _ready(opts, log, prepared)
    if isinstance(ready, int):  # listed the phases, or found something wrong
        return ready, [] if ready == EXIT_OK else rows
    return _run(opts, log, ready, rows, report=report)


def _write_mode(opts: argparse.Namespace, log: Log) -> int:
    """--init and --enroll: write a playbook instead of applying one."""
    try:
        if opts.init is not None:
            return init_playbook(opts, log)
        return (from_crash if opts.from_crash else enroll)(opts, log)
    except CmkUpError as exc:
        log.error(str(exc))
        return exc.exit_code
    finally:
        if opts.init is None:
            log.sudo.stop()


def _wipe(opts: argparse.Namespace, log: Log, rows: list[Row]) -> int:
    """--rm, before anything else a run does."""
    try:
        return remove_machine(opts, log, rows)
    except CmkUpError as exc:
        log.error(str(exc))
        return exc.exit_code
    finally:
        log.stop_status()
        log.sudo.stop()


def _ready(opts: argparse.Namespace, log: Log, prepared: Prepared | None) -> Prepared | int:
    """The prepared run with its plan - or the exit code when there is nothing to run."""
    try:
        if prepared is None:
            prepared = prepare(opts, log)
        if opts.list_phases:  # a listing needs no plan, and no omd on the box
            for phase in prepared.phases:
                sites = ", ".join(spec.name for spec in phase.specs)
                print(f"{phase.name}\t{sites}\t{phase.description}")
                for idx, step in enumerate(phase.tour, 1):
                    print(f"\ttour {tour_ident(idx, step)}")
            return EXIT_OK
        if prepared.plan is None:  # --rm went first; the plan waits for what is left
            _plan(prepared, log)
    except CmkUpError as exc:
        log.error(str(exc))
        return exc.exit_code
    return prepared


def _run(
    opts: argparse.Namespace, log: Log, prepared: Prepared, rows: list[Row], *, report: bool
) -> tuple[int, list[Row]]:
    """Set up, apply every phase, undo - then say how it went."""
    inventory, plan = prepared.inventory, prepared.plan
    assert inventory is not None and plan is not None
    failures: list[str] = []
    exit_code = EXIT_OK
    stopped = ""
    for row in prepared.skipped:  # left out before anything ran: the report says so
        rows.append(row)
        log.row(row)
    log.planned(planned_items(prepared.phases, plan, opts))
    try:
        with Setup(plan, inventory, log, opts, rows) as setup:
            try:
                run_stages(prepared.phases, prepared.playbook, setup, rows, failures)
            except CmkUpError as exc:
                log.error(str(exc))
                exit_code = exc.exit_code
                stopped = "" if ask_keep(setup, str(exc), exit_code) else str(exc)
    finally:
        log.stop_status()
        log.ui.stop_tails()
        log.sudo.stop()
        log.browser.close()
    warn_stopped(log, stopped, exit_code, keep=opts.keep)
    if report:
        print_report(rows, log)
    if opts.report:
        opts.report.write_text(
            json.dumps([row.__dict__ for row in rows], indent=2), encoding="utf-8"
        )
        log.info(f"report written to {opts.report}")
    if exit_code == EXIT_OK and (broken := [row for row in rows if row.action == "failed"]):
        log.error(f"{len(broken)} step(s) failed - see the summary")
        exit_code = EXIT_APPLY
    if failures:
        log.error(f"{len(failures)} verification failure(s):")
        for failure in failures:
            log.error(f"  {failure}")
        if exit_code == EXIT_OK:
            exit_code = EXIT_VERIFY
    if report:
        print_outcome(opts, setup, exit_code, log)
        print_machine()
    return exit_code, rows


if __name__ == "__main__":
    sys.exit(main())
