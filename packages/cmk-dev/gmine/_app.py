#!/usr/bin/env python3
"""gmine — a Textual TUI for Gerrit changes.

Tabs: Mine / Review / CC / Closed / Merged·<branch> / Search (Closed/Merged/Search are
lazy + paged with a "load more" row; Ctrl+F searches any Gerrit query with autocomplete
and history; b picks the Merged branch). Left = change list (chains ┌│└, ├ fork, ┆ off-view, State chips,
CI per job, votes CR/O/MCV/V, PS count, age, 💬 unresolved (💭 = my own) + ✎ drafts, reviewers with vote
chips, topic); right = detail pane (commit hash to copy, per-reviewer votes, markdown
commit message, CI links, files).

Keys (press ? or F1 in-app for the full, always-current list):
  navigation  ↑↓ · Ctrl+↑/↓ chains · Ctrl+Shift+↑/↓ top/bottom · PgUp/PgDn ±25
              E expand/collapse the off-view members of the chain under the cursor
  views       Enter/d diff · h change log · g gerrit · j jenkins · J jira ·
              X crash group (Crash-Group-ID trailer) · y copy menu
  actions     v vote (arrow-navigable) · o owner+1 · Ctrl+o remove owner vote ·
              a reviewer · O suggest owners · t trigger CI · s submit ·
              R rebase (onto parent or branch head) · w wip · x abandon/restore ·
              m edit commit msg · M move the Jira ticket · Space select ·
              Shift+Space select to here ·
              U unselect all · ! attention · ctrl+r reload · ctrl+q quit
Diff view: side-by-side default (b inline) · syntax highlighting · +/- patchsets ·
P interdiff · comments pane (c new, r reply, m edit draft, t resolve, p publish,
w withdraw, @mention Tab-completion) · v mark file reviewed · n/N hunk jump.

Performance: instant startup from ~/.cache/gmine/state.json; parallel reloads;
silent 5 min auto-reload diff-patches rows in place; actions refresh only the touched
changes (dimmed + ⟳ while in flight); merge-conflict probes run async.
Desktop notifications (new review/CC/comments/CI fail) + dock badge.

Data: `ssh ... gerrit query` for lists; Gerrit REST for everything else, with the
credentials cwz.credentials finds (~/.netrc, keyring, --gerrit-*-var; asked once if none).
Env: GMINE_FAKE=1 offline sample data · GMINE_AUTORELOAD=<s> (0=off) ·
GMINE_DIFF_CONTEXT=<n> · GMINE_NOTIFY=0.
Config: ~/.config/gmine.toml (gmine --config-sample prints a commented template).
Install: part of cmk-werk-zeug — `pipx install cmk-werk-zeug` or `uv tool install
cmk-werk-zeug`; `uvx --from cmk-werk-zeug gmine` runs it without installing. gmine
--install-desktop [--autostart] [--force] writes the launcher/autostart .desktop files
(notifications, dock badge, app grid) from the config.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import functools
import inspect
import json
import math
import os
import re
import shlex
import subprocess
import sys
import time
import traceback
import unicodedata
import urllib.parse
import webbrowser
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import aiohttp
from rich import box
from rich.cells import cell_len
from rich.console import Group
from rich.markdown import Markdown
from rich.panel import Panel
from rich.segment import Segment
from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.geometry import Size
from textual.message_pump import MessagePump
from textual.screen import ModalScreen
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.suggester import Suggester
from textual.widget import Widget
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    LoadingIndicator,
    Static,
    TabbedContent,
    TabPane,
    Tabs,
    TextArea,
)

from cwz.credentials import (
    CredentialPrompt,
    CredentialsError,
    alookup_credentials,
    lookup_secret,
    store_secret,
)
from cwz.credentials_dialog import CredentialsDialog
from cwz.gerrit_utils.client import (
    DEFAULT_GERRIT_URL,
    CodeOwner,
    GerritClient,
    apply_common_gerrit_cli_args,
    gerrit_env_vars,
    gerrit_time,
    select_credentials,
)
from cwz.gerrit_utils.remote import GerritRemote, ssh_query
from cwz.jira_utils.client import (
    JiraClient,
    alookup_token,
    aselect_token,
    select_token,
    store_token,
)
from cwz.memo import TtlMemo

if TYPE_CHECKING:
    import socket
    from types import SimpleNamespace

    import yarl
    from rich.console import Console, ConsoleOptions
    from textual.selection import Selection


# --------------------------------------------------------------------------- data

FAKE = os.environ.get("GMINE_FAKE") == "1"


def repo_dir() -> str:
    return os.path.expanduser(os.environ.get("CMK_REPO", CFG.get("repo", "~/git/checkmk")))


def remote() -> GerritRemote:
    """The Gerrit connection main() gave the network object (see find_remote)."""
    if NET.remote is None:
        raise RuntimeError("no Gerrit connection: find_remote has not run")
    return NET.remote


async def find_remote(args: argparse.Namespace) -> GerritRemote:
    """The Gerrit connection. --gerrit-url (or gerrit_url in the config) names the REST
    base as given and its host; else gerrit_* in the config, else the origin remote of the
    checkout (repo / $CMK_REPO), else the package's DEFAULT_GERRIT_URL. --project-name
    (gerrit_project) names the project over any of them."""
    import getpass

    user = str(CFG.get("gerrit_user", getpass.getuser()))
    port = int(CFG.get("gerrit_port", 29418))
    if args.gerrit_url:
        found = GerritRemote(
            user, urllib.parse.urlparse(args.gerrit_url).hostname or "", port, "", args.gerrit_url
        )
    elif CFG.get("gerrit_host"):  # explicit connection — no checkout needed
        found = GerritRemote(user, str(CFG["gerrit_host"]), port, "")
    else:
        found = await GerritRemote.from_checkout(Path(repo_dir()), default_user=user) or (
            GerritRemote(
                user, urllib.parse.urlparse(DEFAULT_GERRIT_URL).hostname or "", port, "", ""
            )
        )
    return dataclasses.replace(found, project=args.project_name or found.project)


# ----------------------------------------------------------------- request log
# Counting is ALWAYS on (a few dict updates per request — the rates show up in the
# subtitle and in --net-stats). Writing the tailable log file is opt-in: `net_log =
# true` in the config, GMINE_NETLOG=1 or --net-log (NET_LOG_ON / NET_LOG live with
# the other config-derived settings below). With it on, every request, cache hit and
# skipped probe lands in one file, so "what is gmine actually asking Gerrit for?" is
# answerable without a debugger:
#
#   tail -f ~/.cache/gmine/net.log        # live
#   gmine --net-stats                     # tally by endpoint + per-hour history
NET_WINDOWS = (60, 300, 900)  # rate windows reported everywhere: 1m / 5m / 15m
NET_KINDS = {"GET", "POST", "PUT", "DELETE", "ssh"}  # real round-trips (what gets counted)
_NET_EVENTS: deque = deque(maxlen=5000)  # (ts, kind) — pruned to the widest rate window
_NET_TOTALS: dict[str, int] = {}  # kind -> count this session
_NET_PATHS: dict[str, list] = {}  # endpoint -> [count, total ms] this session
_NET_WRITES = 0  # writes since the last size check (rotation)


def _endpoint(target: str) -> str:
    """Collapse a request target into something groupable: change numbers become N,
    a query string is kept (truncated) because for `changes/?q=…` it *is* the endpoint."""
    t = re.sub(r"\b\d{4,}\b", "N", target)
    head, sep, q = t.partition("?")
    return f"{head}?{q[:40]}" if sep else t


def net_rates(now: float | None = None) -> dict:
    """{'1m': n, '5m': n, '15m': n, 'total': n} — Gerrit interactions per window."""
    now = now if now is not None else time.time()
    events = list(_NET_EVENTS)
    total = sum(_NET_TOTALS.values())
    out = {f"{w // 60}m": sum(1 for ts, _ in events if now - ts <= w) for w in NET_WINDOWS}
    out["total"] = total
    return out


def rotate_log(path: str, limit: int) -> None:
    """Keep one previous generation of `path` and start over once it exceeds `limit`."""
    try:
        if os.path.getsize(path) < limit:
            return
        os.replace(path, path + ".1")
    except OSError:  # missing file / unwritable dir — nothing to rotate
        pass


def netlog(kind: str, target: str, ms: float | None = None, note: str = "") -> None:
    """Record one Gerrit interaction: always counted, written to NET_LOG when enabled.

    Never raises — instrumentation must not break a fetch."""
    global _NET_WRITES
    if kind in NET_KINDS:  # annotations (hit/probe/reload/stats) are log-only
        now = time.time()
        _NET_EVENTS.append((now, kind))
        horizon = now - NET_WINDOWS[-1]  # keep the window small: net_rates runs 1×/s
        while _NET_EVENTS and _NET_EVENTS[0][0] < horizon:
            _NET_EVENTS.popleft()
        _NET_TOTALS[kind] = _NET_TOTALS.get(kind, 0) + 1
        ent = _NET_PATHS.setdefault(_endpoint(target), [0, 0.0])
        ent[0] += 1
        ent[1] += ms or 0.0
    if not NET_LOG_ON:
        return
    try:
        if _NET_WRITES % 256 == 0:  # stat once per 256 lines, not per line
            os.makedirs(os.path.dirname(NET_LOG), exist_ok=True)
            rotate_log(NET_LOG, NET_LOG_MAX)
        _NET_WRITES += 1
        dur = f"{ms:7.0f}ms" if ms is not None else " " * 9
        with open(NET_LOG, "a") as f:
            # Full date, not just the clock: the log outlives a day (and several
            # gmine restarts), so "how many requests yesterday" is otherwise
            # unanswerable — hours from different days look identical, and a
            # restart is the only hint that midnight passed.
            f.write(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')} {kind:<8}{dur}  {target}"
                f"{'  · ' + note if note else ''}\n"
            )
    except Exception:
        pass


# ------------------------------------------------------------------- network
def _hit_logger(target: str) -> Callable[[str], None]:
    """A TtlMemo on_hit that notes an answer served from memory in the request log."""
    return lambda note: netlog("hit", target, note=note)


class Net:
    """gmine's connections, shared: a GerritClient for REST, a JiraClient and one aiohttp
    session for plain HTTP (compass, the absence feed, Chrome's debugging endpoint),
    created on first use on the running event loop — the TUI's, or a command-line run's
    (see `closing`)."""

    def __init__(self, remote: GerritRemote | None = None) -> None:
        self.remote = remote  # the Gerrit connection, see find_remote
        self._clients = contextlib.AsyncExitStack()  # closes what gerrit/jira/http opened
        # asks for a missing Jira token (the TUI's dialog); without one nobody is asked
        self.prompt: CredentialPrompt | None = None
        # answers kept between reloads; each method below says what it keeps and why
        self.account_id: TtlMemo[int] = TtlMemo(self._account_id, math.inf)
        self.drafts: TtlMemo[set[int]] = TtlMemo(
            self._drafts, lambda: DRAFTS_TTL, on_hit=_hit_logger("changes/?q=has:draft")
        )
        self.locked: TtlMemo[set[str]] = TtlMemo(
            self._locked, lambda: LOCKED_TTL, on_hit=_hit_logger("projects/*/access")
        )
        self.compass: TtlMemo[list] = TtlMemo(self._compass, lambda: COMPASS_TTL)
        self.absences: TtlMemo[dict[str, bool]] = TtlMemo(
            self._absences, lambda: VACATION_TTL, key=date.today
        )
        self.absence_feed: TtlMemo[str] = TtlMemo(self._absence_feed, math.inf)
        self._gerrit: GerritClient | None = None
        self._jira: JiraClient | None = None
        self._http: aiohttp.ClientSession | None = None
        # --gerrit-username-var / --gerrit-api-token-var (gerrit_env_vars)
        self.gerrit_env_vars: tuple[str, str] | None = None
        # what main() got from select_credentials, before the TUI owns the terminal
        self.gerrit_credentials: tuple[str, str] | None = None

    async def gerrit(self) -> GerritClient:
        if self._gerrit is None:
            url = remote().https_url
            creds = self.gerrit_credentials or await alookup_credentials(
                hostname=urllib.parse.urlparse(url).netloc, env_vars=self.gerrit_env_vars
            )
            if creds is None:
                raise RuntimeError(f"no Gerrit credentials for {url}: run gmine --configure")
            self._gerrit = await self._clients.enter_async_context(
                GerritClient(url, *creds, trace_configs=[self._request_log()])
            )
        return self._gerrit

    @staticmethod
    def _request_log() -> aiohttp.TraceConfig:
        """Every request the Gerrit session makes lands in the request log, the ones made
        inside the package's client helpers included: that log is the request budget."""

        def target(url: yarl.URL) -> str:
            path = url.raw_path_qs
            return path[3:] if path.startswith("/a/") else path.lstrip("/")

        async def started(
            _session: aiohttp.ClientSession,
            ctx: SimpleNamespace,
            _params: aiohttp.TraceRequestStartParams,
        ) -> None:
            ctx.t0 = time.perf_counter()

        async def ended(
            _session: aiohttp.ClientSession,
            ctx: SimpleNamespace,
            params: aiohttp.TraceRequestEndParams,
        ) -> None:
            status = params.response.status
            note = f"✗ HTTP {status}" if status >= 400 else ""
            netlog(params.method, target(params.url), (time.perf_counter() - ctx.t0) * 1000, note)

        async def failed(
            _session: aiohttp.ClientSession,
            ctx: SimpleNamespace,
            params: aiohttp.TraceRequestExceptionParams,
        ) -> None:
            note = f"✗ {type(params.exception).__name__}"
            netlog(params.method, target(params.url), (time.perf_counter() - ctx.t0) * 1000, note)

        trace = aiohttp.TraceConfig()
        trace.on_request_start.append(started)
        trace.on_request_end.append(ended)
        trace.on_request_exception.append(failed)
        return trace

    async def jira(self) -> JiraClient:
        if self._jira is None:
            command = JIRA_TOKEN_CMD or None
            token = (
                await aselect_token(JIRA_API, self.prompt, token_command=command)
                if self.prompt
                else await alookup_token(JIRA_API, token_command=command)
            )
            if token is None:
                raise RuntimeError(
                    "no Jira token — export JIRA_PAT, set jira_token_cmd or run gmine --configure"
                )
            self._jira = await self._clients.enter_async_context(JiraClient(JIRA_API, token))
        return self._jira

    async def closing[T](self, coro: Awaitable[T]) -> T:
        """Await @coro, then close the clients (a command-line run's whole life)."""
        try:
            return await coro
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        clients, self._clients = self._clients, contextlib.AsyncExitStack()
        self._gerrit = self._jira = self._http = None
        await clients.aclose()

    async def http(self) -> aiohttp.ClientSession:
        if self._http is None:
            self._http = await self._clients.enter_async_context(
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
            )
        return self._http

    async def fetch_text(self, url: str, seconds: float = 20) -> str:
        """GET @url with the shared session (not Gerrit: no auth, not in the request log)."""
        async with (await self.http()).get(
            url, raise_for_status=True, timeout=aiohttp.ClientTimeout(total=seconds)
        ) as response:
            return await response.text()

    async def gerrit_call(self, kind: str, path: str, body: dict | None = None) -> Any:  # noqa: ANN401 - Gerrit's JSON
        """One Gerrit REST call (the request log hears of it through _request_log)."""
        client = await self.gerrit()
        request = f"a/{path}"
        if kind == "GET":
            answer = await client.get(request)
        elif kind == "POST":
            answer = await client.post(request, body=body)
        elif kind == "PUT":
            answer = await client.put(request, body)
        else:
            await client.delete(request)
            return None
        return None if answer == "" else answer

    # ------------------------------------------------------ answers kept between reloads
    async def my_account_id(self) -> str:
        """My Gerrit numeric account id (str), kept for the session; '' while Gerrit can't
        be asked — a failure is not kept, so an offline start learns it later."""
        try:
            return str(await self.account_id.get())
        except Exception:
            return ""

    async def _account_id(self) -> int:
        return (await (await self.gerrit()).current_account()).account_id

    async def changes_with_drafts(self, force: bool = False) -> set[int]:
        """Change numbers where I have unpublished draft comments (kept ~DRAFTS_TTL, and
        dropped on every draft edit via `drafts.invalidate()`).

        A single global query that every extras_map() call needs, so without the memo
        it ran once per view per reload; the views reload concurrently and share one
        load. On a failed refetch the last-known set is kept — an offline blip shouldn't
        drop the ✎ markers."""
        try:
            return await self.drafts.get(force=force)
        except Exception:
            return set()

    async def _drafts(self) -> set[int]:
        return {c["_number"] for c in await rest("changes/?q=has:draft&n=100")}

    async def locked_branches(self, force: bool = False) -> set[str]:
        """Branch names whose `submit` is BLOCKed in the project's Gerrit access rules —
        i.e. locked for submit (release branches, or an active branch frozen during a
        release). Heuristic: a BLOCK rule on the exact branch ref; group membership isn't
        resolved (a freeze blocks broadly), so any exact-ref submit BLOCK counts as locked.

        Kept for LOCKED_TTL: the access map is a fat payload that used to be re-fetched
        on every background reload. `force` (manual refresh) bypasses the memo; offline
        or without access, nothing is locked."""
        if FAKE:
            return set(_FAKE_LOCKED)
        try:
            return await self.locked.get(force=force)
        except Exception:
            return set()

    async def _locked(self) -> set[str]:
        proj = urllib.parse.quote(remote().project, safe="")
        local = (await rest(f"projects/{proj}/access")).get("local", {})
        out = set()
        for ref, info in local.items():
            if not ref.startswith("refs/heads/") or "*" in ref:  # exact branch refs only
                continue
            rules = info.get("permissions", {}).get("submit", {}).get("rules", {})
            if any(r.get("action") == "BLOCK" for r in rules.values()):
                out.add(ref[len("refs/heads/") :])
        return out

    def compass_registry(self) -> list:
        """The compass component list as last loaded (memo, else the file cache even when
        stale, else []). Never touches the network: `NET.refresh_compass()` does, and the
        workers that need owners await it first."""
        if (kept := self.compass.peek()) is not None:
            return kept
        try:
            with open(COMPASS_CACHE) as f:
                return json.load(f)
        except (OSError, ValueError):
            return []

    async def refresh_compass(self) -> list:
        """The compass component list, loaded when older than COMPASS_TTL: the file cache
        if fresh, else the net; a failed fetch keeps a stale cache, else []."""
        try:
            return await self.compass.get()
        except Exception:
            return []

    async def _compass(self) -> list:
        try:
            if time.time() - os.path.getmtime(COMPASS_CACHE) < COMPASS_TTL:
                with open(COMPASS_CACHE) as f:
                    data = json.load(f)
                netlog("compass", "atlas/compass.json", note="cached")
                return data
        except (OSError, ValueError):
            pass
        try:
            data = json.loads(await self.fetch_text(COMPASS_URL))
        except Exception:  # VPN down: stale cache, else give up (raises: not kept)
            with open(COMPASS_CACHE) as f:
                data = json.load(f)
            netlog("compass", "atlas/compass.json", note="stale (fetch failed)")
            return data
        with open(COMPASS_CACHE, "w") as f:
            json.dump(data, f)
        netlog("compass", "atlas/compass.json", note=f"{len(data)} components")
        return data

    def absent_today(self) -> dict[str, bool]:
        """{match key: is_half_day} for everyone away today, as last loaded — never waits.

        Row and detail rendering call this: on a stale memo it returns the last answer (or
        {}) at once and has `refresh_absences()` run in the background, instead of freezing
        navigation behind a 20 s feed fetch. The next repaint picks the fresh answer up.
        The memo is keyed on the day, not just the TTL: gmine gets left open for days.
        Any failure degrades to "nobody is away": this only decorates a name."""
        if FAKE:  # so GMINE_FAKE=1 shows the marker with no feed
            return dict.fromkeys(absence_keys("Logan Connolly"), False)
        if (VACATION_URL or self.absence_feed.peek()) == "":  # none configured, none stored
            return {}
        if not self.absences.fresh() and not self.absences.loading():
            in_background(self.refresh_absences())
        return self.absences.peek() or {}

    async def refresh_absences(self) -> dict[str, bool]:
        """Today's absences, loaded when the memo is stale: the file cache if fresh, else
        the feed; offline, a stale cache beats no answer (mirrors refresh_compass)."""
        if FAKE:
            return self.absent_today()
        if not await self.vacation_url():
            return {}
        try:
            return await self.absences.get()
        except Exception:
            return {}

    async def vacation_url(self) -> str:
        """The absence feed: $GMINE_VACATION_URL or vacation_ical_url, else the one
        `gmine --configure` stored in the keyring (asked once, in a thread); '' for none."""
        if VACATION_URL:
            return VACATION_URL
        try:
            return await self.absence_feed.get()
        except Exception:
            return ""

    async def _absence_feed(self) -> str:
        return await asyncio.to_thread(lambda: lookup_secret(ABSENCE_SECRET) or "")

    async def _absences(self) -> dict[str, bool]:
        text = None
        try:
            if time.time() - os.path.getmtime(VACATION_CACHE) < VACATION_TTL:
                with open(VACATION_CACHE, encoding="utf-8") as f:
                    text = f.read()
                netlog("absence", "personio/time-off.ics", note="cached")
        except OSError:
            text = None
        if text is None:
            try:
                text = await self.fetch_text(await self.vacation_url())
            except Exception:  # offline: stale cache, else nobody is away (not kept)
                with open(VACATION_CACHE, encoding="utf-8") as f:
                    text = f.read()
                netlog("absence", "personio/time-off.ics", note="stale (fetch failed)")
            else:
                os.makedirs(os.path.dirname(VACATION_CACHE), exist_ok=True)
                with open(VACATION_CACHE, "w", encoding="utf-8") as f:
                    f.write(text)
                netlog(
                    "absence", "personio/time-off.ics", note=f"{text.count('BEGIN:VEVENT')} events"
                )
        return parse_absences(text, date.today())


NET = Net()


async def gather_bounded[T, R](
    fn: Callable[[T], Awaitable[R]], items: Iterable[T], parallel: int = 10
) -> list[R]:
    """[await fn(item) for item in items], at most @parallel at a time, in order."""
    gate = asyncio.Semaphore(parallel)

    async def one(item: T) -> R:
        async with gate:
            return await fn(item)

    return list(await asyncio.gather(*(one(i) for i in items)))


_BACKGROUND: set = set()  # running in_background() tasks, so none is garbage-collected


def in_background(coro: Coroutine[Any, Any, object]) -> None:
    """Run @coro as a task on the running event loop, for sync code (rendering, key
    handlers) that must not wait for it. Without a running loop it is dropped: a reader
    that can't refresh in the background returns what it has rather than block."""
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


async def rest(path: str) -> Any:  # noqa: ANN401 - Gerrit's JSON
    return await NET.gerrit_call("GET", path)


async def rest_post(path: str, body: dict) -> Any:  # noqa: ANN401 - Gerrit's JSON
    return await NET.gerrit_call("POST", path, body)


async def rest_put(path: str, body: dict | None = None) -> Any:  # noqa: ANN401 - Gerrit's JSON
    return await NET.gerrit_call("PUT", path, body)


async def rest_delete(path: str) -> None:
    return await NET.gerrit_call("DELETE", path)


# --------------------------------------------------------------- request budget
# Several answers are global (not per-view) and change far slower than the reload
# cadence, yet every view used to re-ask them on every reload. These TTLs collapse
# that duplication; anything the user can change from inside gmine invalidates its
# cache explicitly rather than waiting the TTL out.
#
# These are the built-in defaults; `drafts_ttl` / `conflict_ttl` in the config
# override them (applied next to the other CFG reads, once the config exists).
# They are the only knobs that trade marker freshness for request volume, so
# raise them if Gerrit complains about your request count: the drafts query and
# the mergeable probe together are ~25% of a reload's traffic.
# Kept in a dict because the CFG read below rebinds the constants in place: the
# built-in default has to survive that (the config sample is checked against it).
TTL_DEFAULTS = {"drafts_ttl": 120.0, "conflict_ttl": 900.0}
DRAFTS_TTL = TTL_DEFAULTS[
    "drafts_ttl"
]  # "which changes hold my drafts" — invalidated on any draft edit
LOCKED_TTL = 600.0  # branch submit-freezes: changed by admins, on the order of weeks
CONFLICT_TTL = TTL_DEFAULTS["conflict_ttl"]  # mergeable re-probe cadence for an unchanged patchset


_FAKE_LOCKED: set[str] = set()  # tests can populate this to exercise the lock banner


def lock_project() -> str:
    """The project locked_branches() reads the access map of — its locks mean nothing
    for any other repo. A `2.4.0` of cmk-frontend is not frozen because check_mk's is."""
    if FAKE:
        return "check_mk"
    try:
        return remote().project.removesuffix(".git")
    except BaseException:
        return ""


def branch_locked(ch: dict, locked: set[str]) -> bool:
    """Whether `ch` sits on a submit-frozen branch of the project the locks came from.
    A change without a project (sample/test data) counts as that project."""
    if ch.get("branch") not in locked:
        return False
    proj = ch.get("project")
    return not proj or proj == lock_project()


async def gerrit_query(query: str) -> list[dict]:
    """`gerrit query` over ssh (gerrit_utils.remote.ssh_query), timed into the request
    log. A failure raises: [] would look like an empty reload and reset the
    notification baselines."""
    if FAKE:
        return _FAKE_CHANGES
    t0 = time.perf_counter()
    try:
        changes = await ssh_query(remote(), query)
    except Exception as e:
        netlog("ssh", query, (time.perf_counter() - t0) * 1000, f"✗ {type(e).__name__}")
        raise
    netlog("ssh", query, (time.perf_counter() - t0) * 1000)
    # the rows as the server sent them: gmine's rows (and state.json) are the JSON
    return [c.model_dump(by_alias=True, exclude_unset=True) for c in changes]


def tally(change: dict, label: str) -> int:
    vals = [
        int(a["value"])
        for a in change.get("currentPatchSet", {}).get("approvals", [])
        if a.get("type") == label
    ]
    if not vals:
        return 0
    return min(vals) if any(v < 0 for v in vals) else max(vals)


_LABEL_ABBR = {"Code-Review": "CR", "Verified": "V", "Ignore-Ownership": "O"}


def my_cr_vote(change: dict, me: str) -> int:
    """My own Code-Review value on the CURRENT patchset (0 if I haven't voted).

    Read from the ssh query's `currentPatchSet.approvals`, which every reload
    already carries — this costs no request. Gerrit drops the vote when a new
    patchset lands, so "no approval of mine" and "my vote is stale" are the same
    answer here, which is exactly what the +2 auto-snooze wants.
    """
    if not me:
        return 0
    for a in (change.get("currentPatchSet") or {}).get("approvals", []):
        if a.get("type") != "Code-Review":
            continue
        by = a.get("by") or {}
        if me in (by.get("username"), (by.get("email") or "").split("@")[0]):
            try:
                return int(a.get("value", 0))
            except (TypeError, ValueError):
                return 0
    return 0


def votes_text(change: dict) -> Text | None:
    """Per-reviewer vote breakdown, e.g. 'Logan Connolly: CR +2'. None if no votes.

    A CR vote a reviewer left on an earlier patchset — dropped by Gerrit when the
    next one landed — is carried in as `CR +2 ⟲PS3`, dim, so it stays visible after
    you address their comments (see stale_cr_votes)."""
    aps = change.get("currentPatchSet", {}).get("approvals", [])
    stale = stale_cr_votes(change)
    if not aps and not stale:
        return None
    by_person: dict[str, list] = {}
    order: list[str] = []
    voted_cr: set[str] = set()  # identities with a *current* CR vote — no ⟲ for them

    def slot(who: str) -> list:
        if who not in by_person:
            by_person[who] = []
            order.append(who)
        return by_person[who]

    for a in aps:
        by = a.get("by", {})
        who = by.get("name") or by.get("username") or by.get("email") or "?"
        lab = _LABEL_ABBR.get(a.get("type"), a.get("type", "?"))
        try:
            val = int(a.get("value", 0))
        except (TypeError, ValueError):
            val = 0
        if a.get("type") == "Code-Review":
            voted_cr.update(k for k in (by.get("username"), by.get("name"), who) if k)
        slot(who).append((lab, val, None))
    # allReviewers is the one place each person appears exactly once with both
    # identities, so use it to attribute stale votes without double-listing anyone.
    for r in change.get("allReviewers", []):
        u, nm = r.get("username"), r.get("name")
        if u in voted_cr or nm in voted_cr or u == CI_BOT:
            continue
        sv = stale.get(u, stale.get(nm))
        if sv:
            slot(nm or u or "?").append(("CR", sv[0], sv[1]))
    t = Text()
    for who in order:
        t.append(f"  {who}:  ", style="bold")
        for i, (lab, val, sps) in enumerate(by_person[who]):
            if i:
                t.append("  ")
            color = "green" if val > 0 else "red" if val < 0 else "grey62"
            t.append(f"{lab} {val:+d}", style=f"{color} dim" if sps else color)
            if sps:
                t.append(f" ⟲PS{sps}", style="dim")
        t.append("\n")
    return t


OWNER_FILE_CAP = 25  # max files probed for code owners (one request each)
OWNER_PREFETCH_DELAY = 0.6  # cursor-settle delay before that fan-out fires (see _queue_owner_fetch)
# Owners returned per path. Costs no extra requests — it is a query param on the one
# call a path already makes — but it does bound what [O] can offer: at the old value
# of 5, a single-file change could never suggest the 6th owner, and on a wide change
# the truncation silently biased the ×file counts toward whoever Gerrit ranks first.
OWNER_LIMIT = 50
_OWNERS_CACHE: dict[tuple, list[CodeOwner]] = {}  # (num, ps, path) -> its owners


async def code_owners_for_paths(num: int, ps: int | None, paths: list) -> list[CodeOwner]:
    """The code owners of `paths` in change `num` as of patchset `ps` — one REST call
    per uncached path (GerritClient.code_owners), 10 in flight, capped at OWNER_FILE_CAP
    paths.

    Only a *fallback* now: both the detail pane and the `O` picker answer from
    compass (see below), and this runs only where compass has nothing to say — a
    non-checkmk Gerrit, or compass unreachable with no cache. Cached per (change,
    patchset, path); a failed path isn't, so it is asked again next time. Deliberately
    NOT deduped per directory: checkmk's OWNERS files use `per-file … = set noparent`
    rules, so two files in the same directory can have entirely different owners."""
    todo = [p for p in paths[:OWNER_FILE_CAP] if (num, ps, p) not in _OWNERS_CACHE]
    if todo:
        client = await NET.gerrit()

        async def one(path: str) -> None:
            try:
                _OWNERS_CACHE[(num, ps, path)] = list(
                    await client.code_owners(
                        path,
                        project=remote().project,
                        branch="",  # the change's, as the scope says
                        change=num,
                        revision=str(ps or "current"),
                        limit=OWNER_LIMIT,
                    )
                )
            except (aiohttp.ClientError, TimeoutError):
                pass

        await gather_bounded(one, todo)
    netlog(
        "owners",
        f"change {num} ps {ps}",
        note=f"{len(todo)} fetched · {len(paths[:OWNER_FILE_CAP]) - len(todo)} cached",
    )
    out: list[CodeOwner] = []
    for p in paths[:OWNER_FILE_CAP]:
        out.extend(_OWNERS_CACHE.get((num, ps, p), ()))
    return out


# ------------------------------------------------------------- compass registry
# The component registry (leads / members / codePaths) as one JSON file. It answers
# the detail pane's "which reviewers are code owners" without touching Gerrit, where
# that marker used to cost one REST call per changed file — 27 requests in a single
# second on a 27-file change, the largest per-change item in the request log.
#
# It backs the `O` picker too. Gerrit's own resolution reads the OWNERS files of the
# change's *target branch*, and those diverge from master the moment a component is
# reorganised: on a 2.5.0 change the picker offered a different set of people than
# the detail pane listed, and the stable branches older than 2.5.0 carry no OWNERS
# files at all, so `O` could only ever say "no suggestions" there. compass is
# branch-free and always master-current, which is what you actually want to know
# when deciding who to put on a review — and it makes the two lists agree.
COMPASS_URL = os.environ.get(
    "GMINE_COMPASS_URL", "https://devdocs.lan.checkmk.net/atlas/compass.json"
)
COMPASS_CACHE = os.path.expanduser(
    "~/.cache/cmk-compass.json"
)  # shared with the pr/forum-watch skills
COMPASS_TTL = 43200.0  # 12h — component membership moves on the order of weeks


def compass_owner_counts(paths: list) -> dict[str, int]:
    """{display name: how many of `paths` they own}, via the component owning each path.

    Longest matching codePath wins, so a file under cmk/plugins/synology resolves to
    that component and not the broad `Plugins` bucket. The count is what `O` ranks
    on — the same "×N files" the Gerrit fan-out used to produce."""
    index = sorted(
        ((p.strip("/"), e) for e in NET.compass_registry() for p in e.get("codePaths") or ()),
        key=lambda t: len(t[0]),
        reverse=True,
    )
    counts: dict[str, int] = {}
    for path in paths:
        for prefix, entry in index:
            if path == prefix or path.startswith(prefix + "/"):
                for who in (*(entry.get("leads") or ()), *(entry.get("members") or ())):
                    counts[who] = counts.get(who, 0) + 1
                break
    return counts


def compass_owners(paths: list) -> list:
    """[{"name", "keys"}] for `paths` — `compass_owner_counts` without the counts.

    `keys` carries display names only — that is all compass has, and it is enough to
    intersect against the reviewer/CC sets, which hold each account's name alongside
    its username."""
    return [{"name": who, "keys": {who}} for who in compass_owner_counts(paths)]


_UMLAUT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def name_keys(name: str) -> set[str]:
    """Comparable forms of a person's name — compass and Gerrit disagree on umlauts.

    compass says "Sebastian Grömcke"; the Gerrit account is named "Sebastian
    Groemcke" and its email transliterates too (sebastian.groemcke@). Matching on the
    raw string alone loses those people twice over: they never mark as a reviewer in
    the detail pane, and [O] can't resolve them to an account to add. Both the German
    transliteration (ö→oe) and the plain accent-stripped form (ö→o) are compared,
    since either spelling turns up. Usernames and emails pass through casefolded, so
    the same keys can carry them."""
    low = " ".join(name.casefold().split())
    plain = unicodedata.normalize("NFKD", low).encode("ascii", "ignore").decode()
    return {k for k in (low, low.translate(_UMLAUT), plain) if k}


def fold_keys(keys: Iterable[str]) -> set[str]:
    """`name_keys` over a whole set of names/usernames, ignoring the empty ones."""
    return {k2 for k in keys if k for k2 in name_keys(k)}


def lookup_tokens(name: str) -> list[str]:
    """Up to two `suggest_reviewers` queries for `name`, most promising first.

    That endpoint prefix-matches per token, so the whole "First Last" string finds
    nothing — and neither does an accented token when Gerrit spells the account in
    ASCII ("Grömcke" → 0 hits, "Sebastian" → the account). Longest token first, ASCII
    ahead of accented, with the transliteration of an accented token as the last
    resort for a name that is accented throughout."""
    toks = [t for t in name.split() if len(t) > 1]
    plain = sorted((t for t in toks if t.isascii()), key=len, reverse=True)
    other = sorted((t for t in toks if not t.isascii()), key=len, reverse=True)
    return (plain + other + [t.casefold().translate(_UMLAUT) for t in other])[:2]


_ACCOUNT_BY_NAME: dict[str, str] = {}


async def account_key(name: str, num: int | None = None) -> str:
    """A Gerrit account identifier for a compass display name — one cached request.

    compass knows display names only and `POST reviewers` wants something Gerrit can
    resolve. Anything without a space is already a username or email and goes through
    untouched, so the plain [a] add path costs nothing extra.

    The lookup goes through `suggest_reviewers` on the change being added to — the
    change-scoped endpoint [a]'s autocomplete already uses — queried by token (see
    `lookup_tokens`) and matched back on `name_keys`, which is what bridges the
    umlaut spellings. The global `accounts/?q=` index is not a usable substitute: it
    answers 0 hits for a full name it certainly knows, plain, quoted and as
    `name:"…"` alike.

    An unresolved name is handed to Gerrit as-is rather than blocking the add — its
    own resolver matches full names too, and its error message beats an invented one.
    Only successes are memoized, so a name this change can't resolve is still tried
    against the next one."""
    if " " not in name or num is None:
        return name
    if name in _ACCOUNT_BY_NAME:
        return _ACCOUNT_BY_NAME[name]
    want = name_keys(name)
    for token in lookup_tokens(name):
        try:
            hits = await rest(f"changes/{num}/suggest_reviewers?q={urllib.parse.quote(token)}&n=20")
        except Exception:
            return name
        for h in hits:
            acc = h.get("account") or {}
            key = acc.get("username") or acc.get("email")
            if key and name_keys(acc.get("name") or "") & want:
                _ACCOUNT_BY_NAME[name] = key
                return key
    return name


async def fetch_detail_owners(num: int, files: list, ps: int | None = None) -> list:  # noqa: ARG001
    """Code owners for a change, unioned across its files — from compass, no Gerrit.

    Returns [{"name": display, "keys": {…}}] — `keys` is what we intersect against
    the reviewer/CC sets to mark which of them are code owners. `num`/`ps` are kept
    for the call sites (and because a future fallback would need them)."""
    if FAKE:
        return [{"name": "Logan Connolly", "keys": {"logan.connolly", "Logan Connolly"}}]
    await NET.refresh_compass()
    return compass_owners(files)


async def owner_candidates(num: int, ps: int | None, files: list) -> dict:
    """{key: [display name, file count]} — what [O] ranks and offers.

    compass answers this for free and with the same people the detail pane lists, so
    the two can't disagree. Gerrit's per-file resolution is kept only for the case
    compass has nothing to say (a non-checkmk Gerrit, or no registry and no cache),
    where it costs one request per uncached file."""
    if FAKE:
        return {"logan.connolly": ["Logan Connolly", 2]}
    await NET.refresh_compass()
    counts = {nm: [nm, c] for nm, c in compass_owner_counts(files).items()}
    if counts:
        return counts
    for co in await code_owners_for_paths(num, ps, files):
        if u := co.account.username or co.account.email:
            ent = counts.setdefault(u, [co.account.name or u, 0])
            ent[1] += 1
    return counts


# A vote-carrying change message starts "Patch Set 7: Code-Review+2 Verified+1"; the
# tokens only ever appear on that header line, so parsing it (and not the body) keeps a
# reviewer who *writes* "Code-Review+2" in prose from being counted as a voter.
_PS_HEADER = re.compile(r"^Patch Set (\d+):([^\n]*)")
_CR_TOKEN = re.compile(r"(?:^|\s)(-?)Code-Review(?:([+-]\d+))?(?=\s|$)")


def stale_cr_votes(change: dict) -> dict[str, tuple[int, int]]:
    """Latest Code-Review vote per reviewer from *older* patchsets: {key: (value, ps)}.

    Gerrit clears CR votes when a new patchset lands, so a +2 given before a
    typo-fix or comment-addressing revision disappears from
    `currentPatchSet.approvals` — and here a "+2 with comments" means "+2 once the
    comments are implemented", i.e. exactly the vote you most need to still see
    after implementing them.

    Costs no Gerrit request: the votes are recovered from the change messages the
    ssh query already returns via `--comments` (the same source `ci_jobs` parses).
    Keyed by both username and display name, mirroring the `cr` map built from
    approvals, so either identity resolves.

    A vote is superseded by any later one from the same account, including a
    removal (`-Code-Review`, value 0) — those are kept out of the result but still
    bury an older +2 rather than letting it resurface. Messages are folded onto one
    canonical account first: a removal that names only the username has to cancel a
    +2 that also carried the display name, or the stale vote would outlive it."""
    cur = _cur_ps(change)
    alias: dict[str, str] = {}  # username / display name -> canonical key

    def canon(u: str, nm: str) -> str:
        key = alias.get(u) or alias.get(nm) or u or nm
        for k in (u, nm):
            if k:
                alias[k] = key
        return key

    for r in change.get("allReviewers", []):
        canon(r.get("username"), r.get("name"))
    latest: dict[str, tuple[tuple[int, int], int]] = {}
    for i, c in enumerate(change.get("comments", [])):
        m = _PS_HEADER.match(c.get("message", ""))
        if not m:
            continue
        psn = int(m.group(1))
        if cur is not None and psn >= cur:  # current-patchset votes are in `approvals`
            continue
        tok = _CR_TOKEN.search(m.group(2))
        if not tok:
            continue
        val = 0 if tok.group(1) else int(tok.group(2) or 0)
        by = c.get("reviewer") or {}
        if by.get("username") == CI_BOT:
            continue
        key = canon(by.get("username"), by.get("name"))
        if not key:
            continue
        # Chronological order is the norm but not guaranteed (a vote can land on an
        # older patchset after a newer one exists), so rank by (patchset, position).
        rank = (psn, i)
        if key not in latest or latest[key][0] < rank:
            latest[key] = (rank, val)
    out: dict[str, tuple[int, int]] = {}
    for k, key in alias.items():  # publish under every identity of the account
        (psn, _i), val = latest.get(key, ((0, 0), 0))
        if val:
            out[k] = (val, psn)
    return out


def reviewers_cell(
    change: dict, owner_u: str, attn: Iterable[str] = (), ccs: Iterable[str] = ()
) -> Text:
    """Reviewer names (owner + jenkins excluded), each with a colored CR-vote chip.
    A reviewer in the change's attention set gets a leading red '!', one who is away
    today a leading 🌴 (see NET.absent_today() — free, no per-row request).

    A reviewer with no vote on the current patchset falls back to their newest vote
    from an earlier one (see stale_cr_votes), chipped dim with a leading ⟲ — the
    same "bubbled up from an older patchset" marker the detail pane's comment
    preview uses."""
    away = NET.absent_today()  # rendering: never waits on the feed
    stale = stale_cr_votes(change)
    cr: dict[str, int] = {}
    for a in change.get("currentPatchSet", {}).get("approvals", []):
        if a.get("type") != "Code-Review":
            continue
        by = a.get("by", {})
        try:
            v = int(a.get("value", 0))
        except (TypeError, ValueError):
            v = 0
        for k in (by.get("username"), by.get("name")):
            if k:
                cr[k] = v
    t = Text()
    first = True
    for r in change.get("allReviewers", []):
        u, nm = r.get("username"), r.get("name")
        key = u or nm
        if not key or key in (owner_u, CI_BOT):
            continue
        if not first:
            t.append("  ")
        first = False
        if u in attn or nm in attn:
            t.append("!", style="bold red")
        t.append(absence_mark(away, u, nm))
        is_cc = u in ccs or nm in ccs
        t.append(ell(key, 12), style="dim" if is_cc else "")  # CCs render darker
        v = cr.get(u, cr.get(nm))
        if v:  # non-zero CR vote on the current patchset -> chip
            t.append(f" {v:+d}", style="bold green" if v > 0 else "bold red")
        else:
            sv = stale.get(u, stale.get(nm))
            if sv:  # ⟲ = carried over from an earlier patchset, no longer counted
                t.append(f" ⟲{sv[0]:+d}", style="green dim" if sv[0] > 0 else "red dim")
    return t


_JENKINS_URL = re.compile(r"https?://\S+/\d+/")


def ci_jobs(change: dict) -> dict[str, dict]:
    cur = change.get("currentPatchSet", {}).get("number")
    try:
        cur = int(cur)
    except (TypeError, ValueError):
        cur = None
    by_ps: dict[int, dict] = {}  # patchset number -> {job: {state,url}}
    for c in change.get("comments", []):
        if c.get("reviewer", {}).get("username") != CI_BOT:
            continue
        msg = c.get("message", "")
        mp = re.match(r"Patch Set (\d+):", msg)
        if not mp:
            continue
        psn = int(mp.group(1))
        for line in msg.splitlines():
            m = _JENKINS_URL.search(line)
            if not m:
                continue
            url = m.group(0)
            job = url.rstrip("/").split("/")[-2]
            if ": SUCCESS" in line:
                state = "ok"
            elif any(s in line for s in (": FAILURE", ": ABORTED", ": UNSTABLE")):
                state = "fail"
            else:
                state = "run"
            by_ps.setdefault(psn, {})[job] = {"state": state, "url": url}
    if not by_ps:
        return {}
    # current patchset's CI if it has any, else the latest patchset that ran CI
    # (merged changes are often submitted on a later PS than the one CI ran on)
    return by_ps.get(cur) or by_ps[max(by_ps)]


def is_running(change: dict) -> bool:
    return any(j["state"] == "run" for j in ci_jobs(change).values())


def _cur_ps(change: dict) -> int | None:
    try:
        return int(change.get("currentPatchSet", {}).get("number"))
    except (TypeError, ValueError):
        return None


def gated_trigger_ps(change: dict) -> int | None:
    """Highest patchset number carrying a `gated-submit:` trigger comment, or None. Set
    the instant the comment is posted — before Jenkins reports the cascade starting
    (~40s later)."""
    best = None
    for c in change.get("comments", []):
        if GATED_SUBMIT_COMMENT not in c.get("message", ""):
            continue
        mp = re.match(r"Patch Set (\d+):", c.get("message", ""))
        if mp:
            psn = int(mp.group(1))
            best = psn if best is None else max(best, psn)
    return best


def gated_triggered(change: dict) -> bool:
    """True if a `gated-submit:` trigger comment sits on the *shown* patchset."""
    cur, tps = _cur_ps(change), gated_trigger_ps(change)
    return tps is not None and (cur is None or tps == cur)


def _gated_cascade_builds(change: dict) -> dict[int, list]:
    """{build_no: [state, url]} for every medium-chain cascade build seen across ALL
    patchsets. The cascade rebases the chain onto a new patchset mid-run and posts nothing
    there, so its start comment is stranded on an older patchset — reading it per build
    number (not per current patchset) is the only way to see it's still running."""
    builds: dict[int, list] = {}
    for c in change.get("comments", []):
        for line in c.get("message", "").splitlines():
            u = _JENKINS_URL.search(line)
            if not u or GATED_JOB_MATCH not in u.group(0):
                continue
            url = u.group(0)
            try:
                bno = int(url.rstrip("/").split("/")[-1])
            except ValueError:
                continue
            if builds.get(bno, [None])[0] in ("ok", "fail"):
                continue  # keep the terminal result already seen
            if ": SUCCESS" in line:
                st = "ok"
            elif any(s in line for s in (": FAILURE", ": ABORTED", ": UNSTABLE")):
                st = "fail"
            else:
                st = "run"
            builds[bno] = [st, url]
    return builds


def gated_cascade_state(change: dict) -> str | None:
    """Latest cascade build's state ('run'/'ok'/'fail'), or None if it never ran."""
    builds = _gated_cascade_builds(change)
    return builds[max(builds)][0] if builds else None


def gated_cascade_url(change: dict) -> str | None:
    """Latest cascade build's Jenkins URL, or None if it never ran."""
    builds = _gated_cascade_builds(change)
    return builds[max(builds)][1] if builds else None


def gated_run_state(change: dict) -> str | None:
    """Where the medium-chain gated submit stands, or None if it isn't in the gated flow:
    'pending' — the `gated-submit:` comment is in on the shown patchset but no cascade
                build is running yet
    'run'     — a cascade build is in flight (survives the mid-run rebase onto a new
                patchset, and covers the cv/tests it kicks off there)
    'ok'      — cascade green
    'fail'    — cascade red or MCV voted down"""
    cs = gated_cascade_state(change)
    if cs == "run":
        return "run"
    cur, tps = _cur_ps(change), gated_trigger_ps(change)
    if tps is not None and (cur is None or tps == cur):
        return "pending"  # (re-)triggered on the shown patchset
    if cs == "fail" or tally(change, MCV_LABEL) < 0:
        return "fail"
    if tps is not None and cur is not None and tps < cur and is_running(change):
        return "run"  # older-PS trigger, CI still churning post-rebase
    return None


# How "advanced" a gated state is, for picking between a change's own and its chain's.
_GATE_RANK = {"pending": 1, "run": 2}


def chain_gate(head: dict) -> tuple[str, int] | None:
    """(state, head_number) when this chain head is in flight in a gated submit
    ('run'/'pending'), else None — this is what order_chains stamps onto the head's
    ancestors as `_chain_gate`. A merged/abandoned head is out of the flow and
    propagates nothing."""
    if head.get("status") in ("MERGED", "ABANDONED"):
        return None
    st = gated_run_state(head)
    return (st, head["number"]) if st in ("pending", "run") else None


def effective_gate(change: dict) -> str | None:
    """The gated-submit state to *show* for a change: its own `gated_run_state`, or the
    one inherited from its chain head via `_chain_gate` (set by order_chains). A gated
    submit on the head rebases and submits the whole ancestor chain, so every member of
    that chain is really in the same flight — the head's ' gating '/' submitted ' applies
    to all of them. The more advanced state wins ('run' > 'pending'), and an inherited run
    overrides a member's own stale 'fail'/'ok' left from an earlier attempt."""
    own = gated_run_state(change)
    inh = (change.get("_chain_gate") or (None, None))[0]
    return inh if _GATE_RANK.get(inh, 0) > _GATE_RANK.get(own, 0) else own


def submit_gate(sr: dict[str, str | None]) -> tuple[str | None, bool]:
    """From a change's {submit-requirement-name: status} map, classify how it must
    be submitted. Returns (mcv_status, needs_gated_submit):
      - mcv_status: the Medium-Chain-Verified requirement's status (or None if the
        change isn't gated by it — e.g. stable branches use plain submit).
      - needs_gated_submit: True when MCV is the *only* thing still blocking merge
        (MCV UNSATISFIED, every other requirement already satisfied). That's the
        cue for [s] to post `gated-submit: medium-chain` instead of a doomed
        POST .../submit."""
    mcv = sr.get(MCV_REQUIREMENT)
    others_ok = all(v != "UNSATISFIED" for k, v in sr.items() if k != MCV_REQUIREMENT)
    return mcv, mcv == "UNSATISFIED" and others_ok


EXTRAS_OPTS = "&o=SUBMITTABLE&o=SUBMIT_REQUIREMENTS&o=DETAILED_ACCOUNTS&o=DETAILED_LABELS&n=200"
EXTRAS_FAKE = {
    138557: {
        "unres": 2,
        "unres_mine": 1,
        "state": "ready",
        "owner": "ok",
        "conflict": True,
        "mcv": "SATISFIED",
        "needs_mcv": False,
        "attention": True,
        "attn_users": {"logan.connolly", "Logan Connolly"},
        "drafts": True,
    },
    141418: {
        "unres": 0,
        "state": "WIP",
        "owner": "no",
        "conflict": False,
        "mcv": None,
        "needs_mcv": False,
        "attention": False,
        "attn_users": set(),
        "drafts": False,
        "ccs": {"logan.connolly", "Logan Connolly"},
    },
}


async def _probe_conflicts_for(out: dict[int, dict], open_nums: set[int]) -> None:
    """Fill `conflict` in place for the open changes in `out` (one request each).

    Only open changes: a merged change is merged and an abandoned one is never
    submitted, so their mergeability is a wasted round-trip *per change* — and this is
    the one conflict path with no memo in front of it. The list endpoint can't answer
    it in bulk either: this Gerrit rejects `o=MERGEABLE` with HTTP 400, which is
    exactly why the web UI's one-call dashboard shows no ⚡ at all."""
    for n, conflict in await gather_bounded(probe_conflict, [n for n in out if n in open_nums]):
        out[n]["conflict"] = bool(conflict)


async def extras_maps(queries: list[str], conflicts: bool = False) -> dict[str, dict[int, dict]]:
    """{query: extras_map} for several queries in ONE request.

    Gerrit accepts repeated `q=` on /changes/ and answers with one result set per
    query, in order — so the six views' extras cost one round-trip instead of six.
    (With a single `q=` it answers with a flat list, hence the re-wrap.)

    Returns {} if the batch fails, which is the caller's signal to fall back to
    per-view extras_map() calls: one shared request means one failure would
    otherwise blank the extras for every view at once.
    """
    qs = list(dict.fromkeys(queries))  # dedupe, keep order
    if not qs:
        return {}
    if FAKE:
        return {q: dict(EXTRAS_FAKE) for q in qs}
    try:
        data = await rest(
            "changes/?" + "&".join(f"q={urllib.parse.quote(q)}" for q in qs) + EXTRAS_OPTS
        )
    except Exception:
        return {}
    sets = [data] if qs[1:] == [] or (data and isinstance(data[0], dict)) else data
    if len(sets) != len(qs):  # unexpected shape -> let the caller retry
        return {}
    mid, drafted = await NET.my_account_id(), await NET.changes_with_drafts()
    out: dict[str, dict[int, dict]] = {}
    merged_open: set[int] = set()
    for q, changes in zip(qs, sets, strict=False):
        per, open_nums = _extras_from_changes(changes, mid, drafted)
        out[q] = per
        merged_open |= open_nums
    if conflicts:  # probe each change once, not once per view
        seen: dict[int, dict] = {}
        for per in out.values():
            for n, ex in per.items():
                seen.setdefault(n, ex)
        await _probe_conflicts_for(seen, merged_open)
        for per in out.values():  # share the verdict with the other views
            for n, ex in per.items():
                ex["conflict"] = seen[n]["conflict"]
    return out


async def extras_map(query: str, conflicts: bool = True) -> dict[int, dict]:
    """Per-change extras (REST): unresolved count, state (WIP/ready), merge conflict."""
    if FAKE:
        return dict(EXTRAS_FAKE)
    try:
        data = await rest(f"changes/?q={urllib.parse.quote(query)}" + EXTRAS_OPTS)
    except Exception:
        return {}
    out, open_nums = _extras_from_changes(
        data, await NET.my_account_id(), await NET.changes_with_drafts()
    )
    if conflicts:  # else: caller probes asynchronously (probe_conflicts)
        await _probe_conflicts_for(out, open_nums)
    return out


def _extras_from_changes(
    data: list[dict], mid: str, drafted: set[int]
) -> tuple[dict[int, dict], set[int]]:
    """One ChangeInfo list -> (extras map, open change numbers)."""
    out: dict[int, dict] = {}
    open_nums: set[int] = set()
    for c in data:
        if c.get("status") == "NEW":
            open_nums.add(c["_number"])
        sr = {r["name"]: r.get("status") for r in c.get("submit_requirements", [])}
        co = sr.get(OWNER_REQUIREMENT)
        mcv_status, needs_mcv = submit_gate(sr)
        att = c.get("attention_set") or {}
        attn_users: set = set()
        for v in att.values():
            acc = v.get("account", {})
            attn_users.update(k for k in (acc.get("username"), acc.get("name")) if k)
        ccs: set = set()
        for acc in (c.get("reviewers") or {}).get("CC", []):
            ccs.update(k for k in (acc.get("username"), acc.get("name")) if k)
        out[c["_number"]] = {
            "ccs": ccs,
            "unres": c.get("unresolved_comment_count", 0),
            "resolved": max(
                0, c.get("total_comment_count", 0) - c.get("unresolved_comment_count", 0)
            ),
            "state": "WIP"
            if c.get("work_in_progress")
            else ("ready" if c.get("submittable") else ""),
            "owner": "ok" if co == "SATISFIED" else ("no" if co == "UNSATISFIED" else ""),
            "mcv": mcv_status,
            "needs_mcv": needs_mcv,
            "conflict": False,
            "attention": bool(mid) and mid in att,
            "attn_users": attn_users,
            "drafts": c["_number"] in drafted,  # easy to forget an unpublished draft
            "reply": False,  # awaiting my reply — probed async
            "unres_mine": 0,  # of `unres`, threads I had the last word in
        }
    return out, open_nums


def _revisions(changes: list[dict]) -> dict[int, str]:
    """{number: current revision} — the probe-cache key for mergeability."""
    return {
        c["number"]: (c.get("currentPatchSet") or {}).get("revision", "")
        for c in changes
        if c.get("number") is not None
    }


def _stamps(changes: list[dict]) -> dict[int, str]:
    """{number: lastUpdated} — the probe-cache key for 'awaiting my reply'."""
    return {
        c["number"]: str(c.get("lastUpdated", "")) for c in changes if c.get("number") is not None
    }


def author_id(comment: dict) -> str:
    """A comment's author as a string id, comparable to NET.my_account_id()."""
    acc = comment.get("author") or {}
    return str(acc.get("_account_id", ""))


def carry_probe_state(old_ex: dict, unres: dict, conflict: bool = True) -> None:
    """Carry the async-probed fields of a view's previous extras onto the fresh ones.

    A reload rebuilds the extras from the list query, which knows nothing the probes
    found out — without this the ⚡/↩ markers and the 💬/💭 split would blank on every
    silent reload and pop back a moment later. The probes re-run right after and
    correct anything stale (their memos key on revision / lastUpdated, so a change
    that actually moved is re-fetched, not replayed).

    `conflict=False` for the targeted refresh: extras_map() probed mergeability there
    itself, so the fresh verdict must win over the carried one."""
    for n, ex in unres.items():
        prev = old_ex.get(n, {})
        if conflict:
            ex["conflict"] = prev.get("conflict", False)
        ex["reply"] = prev.get("reply", False)
        ex["unres_mine"] = prev.get("unres_mine", 0)


async def probe_reply(n: int, me: str) -> tuple[int, dict | None]:
    """(n, {"reply": bool, "mine": int}) — one pass over the change's unresolved threads.

    `reply`: some unresolved thread has a comment of mine but the latest one is
    someone else's — a reply awaiting my response (↩).
    `mine`: unresolved threads whose latest comment is mine — *I* am waiting on
    them, so they must not read as "a new comment for me" in the list (💭 vs 💬).

    Both fall out of the same `changes/N/comments` fetch, so the split costs no
    extra request. (n, None) = the probe failed; keep the last-known verdict.
    """
    verdict = {"reply": False, "mine": 0}
    try:
        by_file = await rest(f"changes/{n}/comments")
    except Exception:
        return n, None
    # NET.my_account_id() is a str (the attention set is a JSON object keyed by id), while
    # a comment's author._account_id comes back an int — compare them raw and NOTHING
    # is ever mine, which is how ↩ silently never fired.
    me = str(me)
    if not me:  # can't tell mine from theirs without knowing who I am;
        return n, verdict  # an author-less comment would otherwise match ""
    for path, items in (by_file or {}).items():
        for th in build_threads({path: items}).get(path, []):
            if not thread_unresolved(th):
                continue
            if author_id(th[-1]) == me:  # I had the last word: waiting on them
                verdict["mine"] += 1
            elif any(author_id(c) == me for c in th):
                verdict["reply"] = True
    return n, verdict


async def probe_conflict(n: int) -> tuple[int, bool | None]:
    """(n, is_conflict|None) — None = probe failed, keep the last-known value."""
    try:
        return n, not (await rest(f"changes/{n}/revisions/current/mergeable")).get(
            "mergeable", True
        )
    except Exception:
        return n, None


# --------------------------------------------------------------------------- config
CONFIG_FILE = os.path.expanduser(os.environ.get("GMINE_CONFIG", "~/.config/gmine.toml"))

CONFIG_SAMPLE = """\
# gmine configuration (~/.config/gmine.toml)
#
# Every key is optional — anything missing falls back to the built-in default
# (the values shown here ARE the defaults). Precedence:
#   environment variable  >  this file  >  built-in default
# (env overrides: GMINE_AUTORELOAD, GMINE_DIFF_CONTEXT, GMINE_NOTIFY,
#  GMINE_CONFIG to point at a different config file)
# A malformed file is ignored with a warning on stderr — gmine still starts.
# Changes take effect on the next gmine start.

# How often (seconds) all tabs reload silently in the background. Affects how
# fresh votes/CI/comments are and how quickly desktop notifications fire.
# Every reload is a full round of Gerrit requests for every user, so keep it modest.
# Values: integer ≥ 0 · 0 disables auto-reload entirely (manual Ctrl+R only).
autoreload = 300

# Unchanged context lines shown around each changed hunk in the diff view
# (like git -U<n>). Bigger = more surrounding code, longer diffs.
# Values: integer ≥ 0 · 0 shows only the changed lines themselves.
diff_context = 10

# Master switch for desktop notifications (new review/CC, new comments,
# CI failed, test finished) and the dock-icon badge counter.
# Values: true / false.
notifications = true

# Opening the Closed / Merged / Search tab reloads it — unless its data is
# younger than this many seconds (then the cached rows are shown as-is).
# Explicit actions (new search, branch switch, load-more) always reload.
# Values: integer ≥ 0 · 0 reloads on every tab switch.
lazy_throttle = 60

# Review tab: once YOU have given a change +2, snooze it until its next
# patchset (the same state as pressing z -> "Until next patchset"). The review
# is done; the change only needs you again when new code lands. Waking one by
# hand (z) sticks — the rule re-arms only when a new patchset arrives. Costs no
# request: your vote rides in on the reload gmine already makes.
# Values: true / false.
auto_snooze_plus2 = true

# Review tab: the same, for a comment you PUBLISH on a change you review (typed in
# the list, a reply to a patchset thread, or drafts published from the list or the
# diff view). You have said your say; the change needs you again when the owner
# pushes. Unlike the +2 rule it fires on the action, so commenting again after
# waking a row hides it again. Your own changes (Mine) are never touched.
# Values: true / false.
auto_snooze_comment = true

# Request budget: how long the two per-reload extras may be served from cache.
# Both trade marker freshness for Gerrit request volume — raise them if your
# request count is a problem, lower them if a stale marker bothers you more.
#
# drafts_ttl   the ✎ (I have unpublished drafts) set. Your own draft edits
#              invalidate it immediately; only drafts made *elsewhere* (web UI,
#              an automation) can be this stale.
# conflict_ttl the merge-conflict marker for an UNCHANGED patchset. A new
#              patchset is always re-probed at once; this cadence only covers
#              the target branch moving underneath, which gmine cannot see.
# Values: seconds, number ≥ 0 · 0 re-asks on every reload (the old behaviour).
drafts_ttl = 120
conflict_ttl = 900

# Send matching URLs to a specific app instead of the default browser.
# Only relevant with `gmine --install-url-handler` (gmine as default browser):
# Gerrit change links open in gmine, [[routes]] claim the next tier, the rest
# go to the browser. First match wins. `gmine --list-apps` prints the ids.
#
#   [[routes]]
#   match = "github.com"      # substring; add regex = true for a pattern
#   app_id = "mjoklpl…"       # Chrome app id -> its .desktop, launch and WM class
#   # desktop = "foo.desktop" # …or any installed .desktop id
#   # exec = "firefox -P work"  # …or a raw command (URL appended, or put %u)
#   # wmclass = "…"           # override the window to raise (auto-detected)
#   # capture = true          # hand the URL to Chrome instead of the app window,
#   #                         # so an app with "Open supported links in this app"
#   #                         # reuses its window instead of opening a new one
#   # navigate = false        # never reuse an open window for this route
#
# Reusing an open app window (instead of launching another one) needs help from
# inside the browser — `gmine --install-app-router` generates an extension for it.
# Where policy blocks extensions, cdp_port talks to Chrome's debugging port
# instead (`gmine --install-cdp-launcher` adds the flag to Chrome's launcher):
#
#   cdp_port = 9222     # 0/unset = off. WARNING: while Chrome runs with this port
#                       # open, any local process can drive the browser through it.
#
# Log every Gerrit request (and every cache hit / skipped probe) to
# ~/.cache/gmine/net.log, add a stats line every minute, and show the live
# request rate in the header. Every line is stamped with the date, so the log
# stays readable across days and restarts (the header/stats counters only ever
# cover the running process). Rotates at net_log_max bytes, keeping one
# previous generation (net.log.1). `gmine --net-stats` tallies the result
# per day, then by endpoint.
# Values: true / false · also GMINE_NETLOG=1 or `gmine --net-log`.
net_log = false
net_log_max = 2000000

# How many changes the Closed / Merged / Search tabs fetch initially, and how
# many each press of the "⬇ Load N more…" row adds.
# Values: integer ≥ 1 · Gerrit caps very large values server-side.
page_size = 25

# How many of your recent Ctrl+F queries are kept (shown under the search
# input, newest first; ↓ + Enter re-runs one).
# Values: integer ≥ 0 · 0 keeps no history.
search_history = 10

# Branches offered by the Merged tab's branch picker ([b]). First entry is
# the default at startup. Add release branches as they appear (e.g. "2.6.0").
# Values: list of Gerrit branch names (must exist on the server).
merge_branches = ["master", "2.5.0", "2.4.0"]

# Age column staleness colours: younger than 1 day renders dim, then plain;
# yellow after age_yellow_days; red after age_red_days.
# Values: integers ≥ 0, yellow ≤ red to make sense.
age_yellow_days = 3
age_red_days = 7

# ── Gerrit connection ────────────────────────────────────────────────────────
# By default gmine derives host/port/user/project from the `origin` remote of
# the checkout below. Set gerrit_host (or gerrit_url) to skip the checkout;
# without either and without a checkout it is the package's default Gerrit.

# Checkout whose `origin` points at Gerrit (env CMK_REPO overrides).
# Values: a path to a git repo with an ssh://user@host:port/project remote.
# repo = "~/git/checkmk"

# Explicit connection (takes precedence over `repo`); gerrit_project is needed
# for browser links (https://<host>/c/<project>/+/<nr>).
# gerrit_host = "review.lan.tribe29.com"
# gerrit_port = 29418
# gerrit_user = "your.username"      # default: your local username
# gerrit_project = "check_mk"        # the default of --project-name
# The REST base when it isn't https://<host> (scheme, port or path); names the
# host too. The default of --gerrit-url.
# gerrit_url = "https://review.lan.tribe29.com"

# ── Organisation specifics ───────────────────────────────────────────────────
# Issue tracker: ticket ids matching ticket_pattern (a Python regex, no groups)
# become links to jira_url + <ticket> (linkify, [J], copy menu).
# jira_url = "https://jira.lan.tribe29.com/browse/"
# ticket_pattern MUST be single-quoted: TOML basic strings reject the \\d escape,
# and a malformed config is ignored wholesale (you lose every key, not just this one).
# ticket_pattern = '(?:CMK|SUP)-\\d+'

# Werk (changelog) links for 'Werk #NNNN' / leading werk ids; "" disables.
# werk_url = "https://checkmk.com/werk/"

# Move the Jira ticket a change names when you submit it. After a successful
# submit (direct or medium-chain gated) gmine asks once per ticket found in the
# commit message — Resolve (the default, taken by Enter), In Acceptance, or Cancel
# to leave it alone; nothing ever moves unattended. Needs a Jira personal access
# token in $JIRA_PAT (or jira_token_cmd).
# Values: true / false.
# jira_close = false

# REST base of the Jira instance. Unset = jira_url with its trailing /browse/ cut.
# jira_api_url = "https://jira.lan.tribe29.com"

# Which ticket prefixes may be closed this way. ticket_pattern also matches SUP-
# (customer support tickets, closed by the supporter, not by a merge), so this is
# a separate, narrower list.
# jira_close_projects = ["CMK"]

# Target status and resolution for [Resolve]. The transition is looked up by target
# status name, so this keeps working across issue types with their own workflow ids.
# jira_close_status = "Closed"
# jira_close_resolution = "Done"

# Target status for the second button, for a change that merged but still wants QA.
# It is also the button's label, and no resolution is sent with it.
# jira_accept_status = "In Acceptance"

# Comment posted with that move. {url}, {num}, {subject} as above, plus {reporter} —
# a [~name] mention of whoever filed the ticket, so they are told it is ready to try
# (it drops out, trailing space and all, when the ticket has no reporter).
# jira_accept_comment = "{reporter} this can be tested with the next daily build.\\n\\nSubmitted in Gerrit: {url}\\n{subject}"

# Comment posted with the transition. {url}, {num}, {subject} are substituted;
# "" posts no comment.
# jira_close_comment = "Submitted in Gerrit: {url}\\n{subject}"

# Shell command printing the Jira token, for launchers started outside the login
# shell (where $JIRA_PAT is not in the environment). "" = env only.
# jira_token_cmd = ""


# Crash server: the 'Crash-Group-ID: NNNN' commit trailer links its id to
# crash_url + <id> (linkify, [X], copy menu). "" disables.
# crash_url = "https://crash.checkmk.com/gui/crashreportgroupview/show/"

# Gerrit account of the CI bot: its messages are parsed for CI status, hidden
# in the change log, and excluded from the Reviewers column.
# ci_bot = "jenkins"

# Comment posted by [t] to trigger a CI job; {job} is replaced by the job name.
# ci_trigger_format = "start: {job}"

# Owner/code-owner integration (Checkmk-specific Gerrit setup). owner_column =
# false hides the O vote column and disables [o]/the Owner vote row for plain
# Gerrit instances. owner_label is the votable label, owner_requirement the
# submit requirement shown as the O column state.
# owner_column = true
# owner_label = "Ignore-Ownership"
# owner_requirement = "Code-Owners"

# As soon as it is seen (reload or targeted refresh), offer to vote Code-Review+2 + owner_label+1 on your own open
# cherry-picks whose ORIGINAL has merged or is in a gated submit — the review
# already happened on the original. It always asks first, lists exactly what it
# would touch, and a declined offer is not raised again in that session.
# backport_autovote = true

# Medium-Chain-Verified (MCV) vote integration (Checkmk-specific). mcv_column =
# false hides the MCV vote column and its row in the [v]ote dialog for plain
# Gerrit instances. mcv_label is the votable label (range -1..+2).
# mcv_column = true
# mcv_label = "Medium-Chain-Verified"
# mcv_requirement is the submit *requirement* (not the label) that gates merge
# behind a medium-chain run; when it's the only unsatisfied gate, [s] posts a
# gated-submit comment instead of a (doomed) direct submit and Gerrit auto-merges
# on green. gated_submit_keyword is the token after "gated-submit: " in that
# comment. Set mcv_column = false on plain Gerrit to disable the whole flow.
# mcv_requirement = "Medium-Chain-Verified"
# gated_submit_keyword = "medium-chain"
# gated_job_match is a substring of the Jenkins job the gated-submit comment starts;
# the list uses it to mark a change whose gated submit is already running (" gating ")
# vs. one still waiting to be triggered (" gated "), and shows it as the `mc` CI chip.
# It must uniquely name the *outer* job that posts the terminal SUCCESS/FAILURE result,
# not an inner sub-job that only posts "Build started" (that strands the status at
# " gating "); e.g. use "tests-medium-gated", not the broader "medium-gated".
# gated_job_match = "tests-medium-gated"

# Mark reviewers who are out of office today with a leading 🌴, from an iCal feed of
# time-off events (Personio: Settings → Calendar → iCal link, "absences"). One GET per
# vacation_ttl covers everyone, so this costs nothing per change or per row.
#
# TREAT THIS URL AS A PASSWORD: it needs no login, so anyone holding it can read the
# whole company's absences. Keep it here (this file is not in git) and out of any repo.
# With no URL set, nothing is marked. Names are matched against both the Gerrit display
# name and a first.last username derived from it.
# vacation_ical_url = "https://<org>.personio.de/calendar/ical-links/…/….ics"
# vacation_ttl = 21600     # 6h
# vacation_mark = "🌴"
# Half days ("½ first day"/"½ last day", or a few-hours booking) get their own mark, so
# someone in for the morning doesn't read as gone. Set it to vacation_mark to merge them.
# Pick a double-width emoji: a narrow one gets a trailing space so it cannot paint over
# the name behind it, which costs a column.
# vacation_half_mark = "⏳"
#
# Umlauts (Fürst -> fuerst), dropped accents (Račić -> racic) and compound names
# (Yunta Hernandez -> alejandro.yunta) are derived automatically. Nicknames are not
# derivable from a name, so map those explicitly (value: username or list of them):
# [vacation_aliases]
# "Jay Shah" = "dhananjay.shah"

# Short chip labels for CI jobs in the list's CI column (job name -> chip).
# Unlisted jobs show a trimmed job name.
# [ci_labels]
# "test-gerrit" = "cv"
# "test-system-gui-pro" = "e2e"

# ── Notifications / desktop ──────────────────────────────────────────────────
# Which events fire a desktop notification (and bump the dock badge).
# Values: any subset of ["ci-fail", "ci-recovered", "test-done", "comments", "review",
# "cc", "attention", "merged", "abandoned"].
# These are the AMBIENT notifications only — they skip snoozed changes and are held
# while do-not-notify (ctrl+n) is on. A watch you armed yourself with N is not listed
# here and is never silenced by either.
# notify_on = ["ci-fail", "ci-recovered", "test-done", "comments", "review", "cc", "attention", "merged", "abandoned"]

# Roll a reload's notifications up per kind: once this many of ONE kind arrive at
# once you get a single "10 new reviews" instead of ten banners. Per kind, never
# across kinds — "10 new reviews" and "2 CI failures" are different decisions. A
# rollup lists the changes in its body (notify_bulk_lines of them) and opens the
# first of them when clicked.
# Values: integer ≥ 0 · 0 turns the rollup off (one notification per change).
# notify_bulk = 3
# notify_bulk_lines = 8
# How long a non-critical event waits for company before it is sent (seconds). Reviews
# trickle in over several reloads, so without this the rollup only ever caught the ones
# that happened to land in the same tick. 0 = send on arrival. CI failures and attention
# never wait.
# notify_bulk_window = 150

# Notification style. urgency "normal"/"low": the on-screen banner fades after a
# few seconds but the entry stays in the notification list. "critical": banner
# stays pinned until dismissed. notify_timeout forces a hard expire in ms — leave
# at 0 (a non-zero value makes some servers drop the entry from the list too).
# notify_urgency = "normal"
# notify_timeout = 0

# Icon for desktop notifications and the launcher (PNG path). If unset, gmine
# writes its embedded icon next to this config (~/.config/gmine.png) and uses it.
# The .desktop id is what the dock badge attaches to (must match your launcher).
# notify_icon = "~/.config/gmine.png"
# desktop_id = "gmine.desktop"

# ── Tabs ─────────────────────────────────────────────────────────────────────
# Define your own tabs; this REPLACES the default six. Each entry:
#   id         unique slug ("merged" and "search" keep their special dynamic
#              behaviour — include them to keep the branch picker / Ctrl+F)
#   title      tab label
#   query      any Gerrit search query ("" for merged/search)
#   show_owner true adds the Submitter column (for tabs of others' changes)
#   paged      true adds the "load more" row (page_size steps)
#   lazy       true loads only when the tab is opened
# [[tabs]]
# id = "mine"
# title = "Mine"
# query = "status:open owner:self"
# [[tabs]]
# id = "team"
# title = "Team"
# query = "status:open reviewerin:my-team -owner:self"
# show_owner = true
# lazy = true
# paged = true

# Tab to activate at startup. Values: any tab id; "" = first tab.
# start_tab = "mine"

# Prefill for the Ctrl+F search input. Values: any Gerrit query string.
# default_search = ""

# ── Keybindings ──────────────────────────────────────────────────────────────
# Remap list/diff actions to other keys (action = "key"). Key names are
# Textual's: single letters, "ctrl+x", "shift+space", "f5", "plus", ...
# Main list actions: refresh open jenkins jira detail history vote owner_plus owner_clear
#   add_reviewer publish_drafts submit trigger_ci rebase wip copy_menu
#   edit_message move_jira gerrit_search toggle_select select_range clear_select ...
# Diff view actions: vote toggle_sxs toggle_reviewed new_comment reply edit_comment
#   toggle_resolved publish withdraw ps_next ps_prev ps_compare next_hunk prev_hunk
# Other screens: toggle_jenkins (change log) · submit/save (comment & commit-msg
#   editors, default ctrl+s) · nav/switch_row (vote dialog arrows)
# Scoping: a bare action name remaps it everywhere; prefix with a scope to
#   target one screen: list. diff. comment. editmsg. log. vote.
#   e.g.  "comment.submit" = "ctrl+enter"   leaves the list's submit untouched.
# key_preset picks a named set first: "default", or "vim" (j/k move, g/G top/bottom,
# ctrl+d/u page, {/} chains, h/l tabs; Jenkins moves to i, change log to H, open
# in Gerrit to W), or "gerrit" (the web UI's keys: j/k, o open, ]/[ pages, a reply,
# S submit, s pin, R reload, T attention, x select, X abandon; in the diff a reply,
# r reviewed, m split/inline). Entries under [keys] override the preset.
# key_preset = "default"
# [keys]
# vote = "V"
# trigger_ci = "ctrl+t"

# ── Theme ────────────────────────────────────────────────────────────────────
# Chip background colors as [even-row, odd-row] pairs (or one color for both).
# Values: Rich color names or "#rrggbb".
# [theme]
# chip_pos = ["#1aa01a", "green"]
# chip_neg = ["#790000", "red"]
# chip_zero = ["#3f3f3f", "grey37"]
# chip_wip = ["#797900", "yellow"]
# Diff line tints and word-level-diff highlight colors (hex backgrounds):
# add_bg = "#10311e"     # added-line tint
# del_bg = "#311414"     # removed-line tint
# add_word = "#1f6b38"   # changed words on an added line
# del_word = "#6b1f1f"   # changed words on a removed line

[ui]
# Width of the right-hand detail pane (hash / votes / commit message / files)
# in PERCENT of the window; the change list gets the rest.
# Values: 10–80 are sensible; 0 effectively hides the pane.
detail_width = 35

# Width of the diff view's left file list, in terminal COLUMNS.
# Values: integer ≥ ~20 (smaller truncates file paths harder).
diff_files_width = 60

# Width of the diff view's right comments pane, in terminal COLUMNS.
# Values: integer ≥ ~30 (comment text wraps to this width).
diff_comments_width = 50

# Pygments theme for diff syntax highlighting (theme backgrounds are stripped;
# only token colors are used, so any dark-friendly theme works).
# Values: "monokai" (default), "ansi_dark" (terminal palette), "dracula",
#         "github-dark", "one-dark", "gruvbox-dark", …
# syntax_theme = "monokai"

# CI-trigger picker ([t]) entries; each entry is ["<jenkins-job-name>", "<label>"].
# The job name is what gets posted as a "start: <name>" comment on the change
# (must match a job Gerrit/Jenkins knows); the label is what the picker shows.
#
# ci_jobs REPLACES the built-in list of ~50 jobs entirely:
# ci_jobs = [["test-gerrit", "Gerrit (cv)"], ["test-system-gui-pro", "System GUI (Pro)"]]
#
# extra_ci_jobs keeps the built-in list and prepends these at the top:
# extra_ci_jobs = [["my-special-job", "My special job"]]
#
# heavy_jobs is the set behind the picker's top "ALL N heavy tests" entry, which
# posts every "start:" line in ONE comment. Job names only, no labels:
# heavy_jobs = ["test-system-gui-pro", "test-system-gui-crawl"]
"""


def _load_config() -> dict:
    import tomllib

    try:
        with open(CONFIG_FILE, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        import sys

        print(f"gmine: ignoring bad config {CONFIG_FILE}: {e}", file=sys.stderr)
        return {}


CFG = _load_config()
_UI = CFG.get("ui", {})

CTX = int(os.environ.get("GMINE_DIFF_CONTEXT", CFG.get("diff_context", 10)))
HL_FULL_LIMIT = int(
    CFG.get("highlight_full_limit", 6000)
)  # files ≤ this: full-file syntax lex (correct); above: visible-lines only (fast)
COMMENT_MD_LIMIT = int(
    CFG.get("comment_md_limit", 1200)
)  # comments longer than this render as plain text (Markdown-parsing long CI logs blocks the UI)
COMMENT_MAX_LINES = int(
    CFG.get("comment_max_lines", 14)
)  # truncate long comments to this many lines (tall widgets are slow to lay out)
AUTORELOAD = int(os.environ.get("GMINE_AUTORELOAD", CFG.get("autoreload", 300)))
NOTIFY = (
    (os.environ["GMINE_NOTIFY"] != "0")
    if "GMINE_NOTIFY" in os.environ
    else bool(CFG.get("notifications", True))
)
LAZY_THROTTLE = int(CFG.get("lazy_throttle", 60))
PAGE_SIZE = int(CFG.get("page_size", 25))
HIST_MAX = int(CFG.get("search_history", 10))
# Review tab: snooze a change until its next patchset once I have given it +2 — the
# review is done, it only needs me again when new code lands. See _auto_snooze_plus2.
AUTO_SNOOZE_PLUS2 = bool(CFG.get("auto_snooze_plus2", True))
# Review tab: the same deal for a comment I publish — I have said my say, the ball is
# in the owner's court until they push. See _auto_snooze_commented.
AUTO_SNOOZE_COMMENT = bool(CFG.get("auto_snooze_comment", True))
AUTO_SNOOZE_VIEW = "review"
AGE_YELLOW = int(CFG.get("age_yellow_days", 3))
AGE_RED = int(CFG.get("age_red_days", 7))
DRAFTS_TTL = float(CFG.get("drafts_ttl", TTL_DEFAULTS["drafts_ttl"]))  # see "request budget"
CONFLICT_TTL = float(CFG.get("conflict_ttl", TTL_DEFAULTS["conflict_ttl"]))  # see "request budget"
UI_DETAIL_W = int(_UI.get("detail_width", 35))
UI_FILES_W = int(_UI.get("diff_files_width", 60))
UI_COMMENTS_W = int(_UI.get("diff_comments_width", 50))

CI_BOT = str(CFG.get("ci_bot", "jenkins"))
CI_TRIGGER = str(CFG.get("ci_trigger_format", "start: {job}"))
OWNER_LABEL = str(CFG.get("owner_label", "Ignore-Ownership"))
OWNER_REQUIREMENT = str(CFG.get("owner_requirement", "Code-Owners"))
OWNER_COLUMN = bool(CFG.get("owner_column", True))
MCV_LABEL = str(CFG.get("mcv_label", "Medium-Chain-Verified"))
# Offer to carry a merged original's review onto its cherry-picks (see
# pending_backport_votes). Never votes unasked — it only ever raises the question.
BACKPORT_AUTOVOTE = bool(CFG.get("backport_autovote", True))
BACKPORT_VOTE_LABELS = {"Code-Review": 2, OWNER_LABEL: 1}
MCV_COLUMN = bool(CFG.get("mcv_column", True))
# The submit requirement (not the votable label) that gates merge behind a
# medium-chain CI run; usually shares MCV_LABEL's name. See submit_gate().
MCV_REQUIREMENT = str(CFG.get("mcv_requirement", MCV_LABEL))
# Comment posted by [s] to run the gated medium-chain submit. Jenkins reacts to
# `gated-submit: medium-chain`, rebases the ancestor chain, runs composition +
# integration, votes Medium-Chain-Verified and auto-merges on green (-1 on red).
GATED_SUBMIT_KEYWORD = str(CFG.get("gated_submit_keyword", "medium-chain"))
GATED_SUBMIT_COMMENT = f"gated-submit: {GATED_SUBMIT_KEYWORD}"
# Substring identifying the Jenkins job the gated-submit comment kicks off, so the list
# can tell a triggered (in-flight) gated submit from one still waiting to be started.
# Must uniquely name the *outer* job that posts the authoritative SUCCESS/FAILURE gate
# result (`trigger-pre-submit-tests-medium-gated`) — NOT its inner
# `trigger-pre-submit-test-cascade-medium-gated` sub-job, which only posts "Build
# started" and no terminal, so watching it strands the status at " gating " forever.
# A broader "medium-gated" would match both jobs and, keyed by build number, pick the
# numerically larger (unrelated) build across the two — so keep the "tests-" prefix.
GATED_JOB_MATCH = str(CFG.get("gated_job_match", "tests-medium-gated"))
NOTIFY_ON = set(
    CFG.get(
        "notify_on",
        [
            "ci-fail",
            "ci-recovered",
            "test-done",
            "comments",
            "review",
            "cc",
            "attention",
            "merged",
            "abandoned",
        ],
    )
)
# Roll a reload's notifications up per kind once this many of one kind land at once —
# ten "New review" banners after a morning away is a wall, "10 new reviews" is news.
# 0 disables the rollup (one notification per change, as before). See _flush_notifications.
NOTIFY_BULK = int(CFG.get("notify_bulk", 3))
NOTIFY_BULK_LINES = int(CFG.get("notify_bulk_lines", 8))  # changes listed in a rollup's body
# How long a non-critical event waits for company before it is sent. A colleague adding
# you to a three-change chain rarely lands in one reload, so the per-reload rollup alone
# could never catch it — held this long, the three become one "3 new reviews". 0 = send
# on the reload they arrive (rollup within that tick only). Critical events never wait.
NOTIFY_BULK_WINDOW = float(CFG.get("notify_bulk_window", 150.0))
# {n} is the number of changes rolled up.
NOTIFY_BULK_TITLE = {
    "ci-fail": "{n} CI failures \u2717",
    "test-done": "{n} tests finished \u2713",
    "comments": "{n} changes with new comments \U0001f4ac",
    "review": "{n} new reviews",
    "cc": "{n} new CCs",
    "attention": "{n} changes want your attention \u2691",
    "ci-recovered": "{n} CI runs recovered \u2713",
    "merged": "{n} changes merged \u2713",
    "abandoned": "{n} changes abandoned",
    "watch": "{n} watches fired \u23f0",
}
NOTIFY_URGENCY = str(
    CFG.get("notify_urgency", "normal")
)  # critical = banner persists on screen; normal/low fade to the list
NOTIFY_TIMEOUT = int(
    CFG.get("notify_timeout", 0)
)  # ms; 0 = server default (keeps the entry in the notification list)
START_TAB = str(CFG.get("start_tab", ""))
DEFAULT_SEARCH = str(CFG.get("default_search", ""))
DESKTOP_ID = str(CFG.get("desktop_id", "gmine.desktop"))
_LABEL_ABBR[OWNER_LABEL] = "O"
_LABEL_ABBR[MCV_LABEL] = "MCV"
# Named [keys] sets for `key_preset`; [keys] entries still win over the preset. A
# comma list binds several keys ("j,down" keeps the arrow working).
KEY_PRESETS: dict[str, dict[str, str]] = {
    "default": {},
    "vim": {
        "list.cursor_down": "j,down",
        "list.cursor_up": "k,up",
        "list.to_top": "g,ctrl+shift+up",
        "list.to_bottom": "G,ctrl+shift+down",
        "list.page_down": "ctrl+d,pagedown",
        "list.page_up": "ctrl+u,pageup",
        "list.next_chain": "right_curly_bracket,ctrl+down",
        "list.prev_chain": "left_curly_bracket,ctrl+up",
        "list.prev_tab": "h,shift+left",
        "list.next_tab": "l,shift+right",
        "list.jenkins": "i",
        "list.history": "H",
        "list.open": "W",
    },
    # the Gerrit web UI's keys (polygerrit shortcuts-config.ts) where gmine has the action
    "gerrit": {
        "list.cursor_down": "j,down",
        "list.cursor_up": "k,up",
        "list.detail": "o,enter,d",
        "list.owner_plus": "plus",
        "list.page_down": "right_square_bracket,pagedown",
        "list.page_up": "left_square_bracket,pageup",
        "list.comment": "a",  # reply dialog
        "list.add_reviewer": "c",
        "list.submit": "S",
        "list.pin": "s",  # star
        "list.refresh": "R,ctrl+r",
        "list.rebase": "ctrl+b",
        "list.toggle_attention": "T,exclamation_mark",
        "list.toggle_select": "x,space",
        "list.abandon_restore": "X",
        "list.crash_group": "ctrl+x",
        "list.jenkins": "i",
        "diff.reply": "a",
        "diff.toggle_reviewed": "r",
        "diff.toggle_sxs": "m",
        "diff.edit_comment": "M",
    },
}
KEY_PRESET = str(CFG.get("key_preset", "default"))
KEYMAP = {
    **KEY_PRESETS.get(KEY_PRESET, {}),
    **{str(k): str(v) for k, v in CFG.get("keys", {}).items()},
}


def remap_keys(bindings: list, scope: str = "") -> list:
    """Apply [keys] overrides to a BINDINGS list. A scoped key ("diff.publish")
    beats a bare action name ("publish"), which applies in every scope."""
    if not KEYMAP:
        return bindings

    def key_for(b: Binding) -> str:
        act = b.action.split("(")[0]
        return KEYMAP.get(f"{scope}.{act}") or KEYMAP.get(act) or b.key

    return [
        Binding(key_for(b), b.action, b.description, show=b.show, priority=b.priority)
        for b in bindings
    ]


CACHE_FILE = os.path.expanduser("~/.cache/gmine/state.json")  # last reload, shown at startup
CRASH_LOG = os.path.expanduser("~/.cache/gmine/crash.log")  # unhandled-exception traces
SEARCH_HIST = os.path.expanduser("~/.cache/gmine/searches.json")  # recent ctrl+f queries
TRIAGE_FILE = os.path.expanduser("~/.cache/gmine/triage.json")  # pinned + snoozed changes
LAYOUT_FILE = os.path.expanduser("~/.cache/gmine/layout.json")  # pane widths you dragged
WATCH_FILE = os.path.expanduser("~/.cache/gmine/watches.json")  # armed event watches
EVENTS_FILE = os.path.expanduser("~/.cache/gmine/events.jsonl")  # what fired (the n log)
DND_FILE = os.path.expanduser("~/.cache/gmine/dnd.json")  # do-not-notify until
NET_LOG = os.path.expanduser("~/.cache/gmine/net.log")  # every Gerrit request (opt-in)
# Both logs are append-only and rotate at one previous generation (.1) — bounded disk,
# and the last few hours are always still there when you go looking.
NET_LOG_MAX = int(CFG.get("net_log_max", 2_000_000))
CRASH_LOG_MAX = 1_000_000
_FAULT_FH = None  # the crash log, kept open for faulthandler (see main)
NET_LOG_ON = bool(int(os.environ.get("GMINE_NETLOG", "0") or 0)) or bool(CFG.get("net_log", False))

# ------------------------------------------------------------ absence calendar
# Who is away today, from Personio's "time off" iCal export. ONE HTTP GET per TTL
# covers the whole company: nothing here scales per change, per row or per reviewer,
# so marking 25 rows costs exactly the same as marking one — and no Gerrit traffic
# at all, since Gerrit has no concept of absence (its account `status` is free-form
# and unset for nearly everyone here).
#
# The feed URL is a bearer secret — whoever holds it reads every employee's absences
# without authenticating — so it lives ONLY in ~/.config/gmine.toml. Never inline it
# here: this file is pushed to a git remote. Unset = feature silently off.
VACATION_URL = os.environ.get("GMINE_VACATION_URL", str(CFG.get("vacation_ical_url", "")))
ABSENCE_SECRET = "gmine-absence-ical"  # the cwz.credentials secret --configure stores


VACATION_CACHE = os.path.expanduser("~/.cache/gmine/absence.ics")
VACATION_TTL = float(CFG.get("vacation_ttl", 21600.0))  # 6h — a day's absences don't move


def two_cells(mark: str) -> str:
    """Pad a mark Rich measures as one cell, so every mark occupies exactly two.

    An absence mark sits directly in front of the reviewer name with no separator.
    🌴 gets away with that because East_Asian_Width=Wide makes it two cells to Rich
    and to the terminal alike. ⛱ (U+26F1) is Ambiguous: the terminal advances a
    single cell while the font paints the colour emoji across two, so its right half
    lands on the first letter of the name — and VS16 does not fix it, because the
    terminal ignores the qualifier and advances one cell anyway.

    So the marks default to Wide codepoints, and a narrow one set in gmine.toml gets
    a trailing space: somewhere for the glyph to spill that Rich also counts."""
    return mark if not mark or cell_len(mark) >= 2 else mark + " "


VACATION_MARK = two_cells(str(CFG.get("vacation_mark", "🌴")))
# A half day still means "here, but only partly" — an hourglass rather than a second
# holiday glyph, because what it actually tells you is that this one will take longer.
# Wide, so it cannot overdraw the name (see two_cells). Set it to VACATION_MARK to stop
# distinguishing them.
VACATION_HALF_MARK = two_cells(str(CFG.get("vacation_half_mark", "⏳")))
VACATION_ALIASES = {
    str(k).casefold(): ({str(v)} if isinstance(v, str) else {str(x) for x in v})
    for k, v in (CFG.get("vacation_aliases", {}) or {}).items()
}
# "[Time off] Jane Doe (½ last day)" — the tag says which calendar this is, the trailing
# (½ …) is a half-day annotation, not part of the name. It is captured, not discarded:
# it says WHICH end of the span is a half day ("½ first day", "½ last day", or both).
_ICAL_TIMEOFF = re.compile(r"^\[Time off\]\s*(.+?)(?:\s*\((½[^)]*)\))?$")
# "[Time off] Torsten Engler, Substitute: Lars Michelsen" — only the name before the
# comma is away. The substitute is the person *covering* the absence, so folding them in
# would mark the one reviewer guaranteed to be at work (and, since the derived key would
# span both names, leave the absent one unmarked).
_ICAL_SUBSTITUTE = re.compile(r",\s*Substitute:.*$")


_UMLAUT = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"}
)


def _deaccent(s: str) -> set[str]:
    """The ASCII spellings a name might have been registered under.

    Both rules are needed and neither subsumes the other: Personio's "Frans Fürst" is
    Gerrit's frans.fuerst (German ü→ue) while "Luka Račić" is luka.racic (accent
    dropped). "Andreas Bösl" is andreas.boesl *and* displays as "Andreas Boesl", so
    without this his row would carry no mark at all."""
    strip = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return {
        s,
        s.translate(_UMLAUT),
        strip,
        "".join(
            c
            for c in unicodedata.normalize("NFKD", s.translate(_UMLAUT))
            if not unicodedata.combining(c)
        ),
    }


def absence_keys(name: str) -> set[str]:
    """Match keys for a person, so a Personio display name meets a Gerrit account.

    Gerrit reviewers carry both a username and a display name and gmine renders
    whichever it has, so a name has to match either: "Jane Doe" also yields
    "jane.doe", the username convention here. Each spelling is emitted in every
    plausible ASCII form (see _deaccent).

    Multi-part names have no single convention — real accounts here spell
    "Alejandro Yunta Hernandez" as alejandro.yunta (first surname), "David Carreto
    Fidalgo" as david.carretofidalgo (surnames run together) and "Won Tek Hong" as
    wontek.hong (given names run together) — so all of those forms are emitted.
    Nicknames (Alex for Alexander, Jay for Dhananjay) cannot be derived from the name
    at all; VACATION_ALIASES is the escape hatch for those."""
    n = " ".join(name.split())
    if not n:
        return set()
    keys: set[str] = set()
    for variant in _deaccent(n):
        keys |= {variant, variant.casefold()}
        parts = variant.casefold().replace("-", " ").split()
        if len(parts) < 2:
            continue
        first, last, rest = parts[0], parts[-1], parts[1:]
        keys |= {
            f"{first}.{last}",  # first.last (also first.middle-dropped)
            f"{first}.{rest[0]}",  # first surname of a compound one
            f"{first}.{''.join(rest)}",  # all surnames run together
            f"{''.join(parts[:-1])}.{last}",
        }  # given names run together
    return keys | VACATION_ALIASES.get(n.casefold(), set())


def is_absent(away: dict[str, bool], *ids: str | None) -> bool:
    """True if any of an account's identifiers (username, display name) is away today.

    Case-folded both ways because Personio spells names and Gerrit spells usernames.
    `away` is the {key: is_half_day} mapping from NET.absent_today(); membership testing a
    dict checks its keys, so this reads the same as it did against a plain set."""
    return bool(away) and any(i and (i in away or i.casefold() in away) for i in ids)


def absence_mark(away: dict[str, bool], *ids: str | None) -> str:
    """The marker for an account: full-day 🌴, half-day ⛱, or "" when present.

    A full day anywhere wins over a half day, so someone with a half day on one
    booking and a full day on another still reads as simply away."""
    if not away:
        return ""
    hits = [away[k] for i in ids if i for k in (i, i.casefold()) if k in away]
    if not hits:
        return ""
    return VACATION_HALF_MARK if all(hits) else VACATION_MARK


def parse_absences(text: str, today: date) -> dict[str, bool]:
    """{match key: is_half_day} for everyone whose time off covers `today`.

    Only `[Time off]` events count. The feed also carries a Baden-Württemberg public
    holiday calendar whose events name the holiday, not a person ("1. Weihnachtstag")
    — folding those in would invent people and, worse, mark reviewers in other
    countries as away on a German-state holiday."""
    out: dict[str, float] = {}  # match key -> days off today (0.5 = half)
    # RFC 5545 folds any line past 75 octets by inserting CRLF + one space or tab, so
    # unfold before parsing. The margin is thin rather than theoretical: the longest
    # SUMMARY in this feed is 72 octets, and a name plus ", Substitute: <name>" plus a
    # "(½ first day, ½ last day)" annotation goes past 75. A folded SUMMARY would parse
    # as a truncated name that matches nobody, dropping that absence with no error.
    text = text.replace("\r\n", "\n").replace("\n ", "").replace("\n\t", "")
    for block in text.split("BEGIN:VEVENT")[1:]:
        fields = {}
        for line in block.split("\n"):
            key, _, val = line.partition(":")
            fields[key.split(";")[0]] = val.strip()
        summary = _ICAL_SUBSTITUTE.sub("", fields.get("SUMMARY", ""))
        m = _ICAL_TIMEOFF.match(summary)
        if not m:
            continue
        try:
            # All-day events use VALUE=DATE and an *exclusive* DTEND, so one day off is
            # 0205→0206; a partial day is VALUE=DATE-TIME on a single date. Taking the
            # first 8 chars of each and treating DTEND as exclusive handles both, except
            # that a same-day DATE-TIME pair would collapse to an empty range — hence
            # the max() below.
            start, end = fields["DTSTART"], fields["DTEND"]
            lo = date(int(start[:4]), int(start[4:6]), int(start[6:8]))
            hi = date(int(end[:4]), int(end[4:6]), int(end[6:8]))
        except (KeyError, ValueError):
            continue
        if not lo <= today < max(hi, lo + timedelta(days=1)):
            continue
        # A "(½ first day)" / "(½ last day)" annotation applies only to that END of the
        # span — the days in between are full. A DATE-TIME event (a value longer than
        # YYYYMMDD) is a few hours on one date, so it is always partial.
        ann = m.group(2) or ""
        half = len(start) > 8 or (
            (today == lo and "first day" in ann)
            or (today == max(hi - timedelta(days=1), lo) and "last day" in ann)
        )
        for key in absence_keys(m.group(1)):
            out[key] = out.get(key, 0.0) + (0.5 if half else 1.0)
    # Two half-day bookings on one date add up to a whole day off, and that really
    # happens: one person in the feed holds a "(½ first day)" and a "(½ last day)"
    # booking on the same single-day span, i.e. away all day. Summing the fractions and
    # calling only a sub-1.0 total partial gets that right, where AND-ing "is it a half
    # day" flags would have marked him half-present. Safe against double counting
    # because the feed has no duplicate events (623 events, no repeated UID and no
    # repeated start/end/summary triple).
    return {k: v < 1.0 for k, v in out.items()}


def net_stats_report(path: str | None = None) -> str:
    """Tally the request log: busiest endpoints, kinds, and requests per hour.

    Reads the file (plus its rotated .1) rather than the in-memory counters, so it
    works from another terminal while gmine is running."""
    path = path or NET_LOG
    lines: list[str] = []
    for p in (path + ".1", path):
        try:
            with open(p) as f:
                lines += f.read().splitlines()
        except OSError:
            continue
    if not lines:
        return (
            f"no request log at {path}\n"
            "enable it with `net_log = true` in ~/.config/gmine.toml, "
            "GMINE_NETLOG=1, or `gmine --net-log`"
        )
    kinds: dict[str, int] = {}
    paths: dict[str, list] = {}
    hours: dict[tuple[str, str], int] = {}  # (day, "HH:00") -> count
    days: dict[str, dict[str, int]] = {}
    for ln in lines:
        fields = ln.split()
        if len(fields) < 3:
            continue
        day = ""
        if len(fields[0]) == 10 and fields[0][4] == "-":  # dated line; logs written before
            day, fields = fields[0], fields[1:]  # the date was added carry a bare clock
            if len(fields) < 3:
                continue
        stamp, kind = fields[0], fields[1]
        if kind not in NET_KINDS:
            continue
        ms = float(fields[2][:-2]) if fields[2].endswith("ms") else 0.0
        target = " ".join(fields[3:]).split("  · ")[0]
        kinds[kind] = kinds.get(kind, 0) + 1
        ent = paths.setdefault(f"{kind} {_endpoint(target)}", [0, 0.0])
        ent[0] += 1
        ent[1] += ms
        label = day or "(undated)"
        per_day = days.setdefault(label, {})
        per_day[kind] = per_day.get(kind, 0) + 1
        hkey = (label, stamp[:2] + ":00")
        hours[hkey] = hours.get(hkey, 0) + 1
    total = sum(kinds.values())
    out = [
        f"{total} requests logged  ({', '.join(f'{k} {v}' for k, v in sorted(kinds.items()))})",
        "",
        "per day:",
    ]
    for day, ks in sorted(days.items()):
        out.append(
            f"  {day:<12} {sum(ks.values()):>6}   "
            f"{', '.join(f'{k} {v}' for k, v in sorted(ks.items()))}"
        )
    if "(undated)" in days:
        out.append("  (undated = written before gmine stamped the date; clock only)")
    out += ["", "busiest endpoints:"]
    for key, (n, ms) in sorted(paths.items(), key=lambda kv: -kv[1][0])[:20]:
        out.append(f"  {n:>6}  {ms / max(n, 1):>6.0f}ms avg  {key}")
    # Per-hour for the most recent day only. Summing 14:00 across every day in the
    # log into one bar is what made this section useless once the log spanned days.
    if days:
        last = max(days)  # dated days sort above "(undated)"
        rows = sorted((h, n) for (d, h), n in hours.items() if d == last)
        scale = max(1, sum(n for _, n in rows) // 240 or 1)
        out += ["", f"per hour ({last}):" if last != "(undated)" else "per hour:"]
        for h, n in rows:
            out.append(f"  {h}  {n:>6}  {'█' * min(60, n // scale)}")
    return "\n".join(out)


def load_triage() -> dict:
    try:
        with open(TRIAGE_FILE) as f:
            d = json.load(f)
            return {
                "pinned": set(d.get("pinned", [])),
                "snoozed": dict(d.get("snoozed", {})),
                "auto": dict(d.get("auto", {})),
            }
    except Exception:
        return {"pinned": set(), "snoozed": {}, "auto": {}}


def save_triage(triage: dict) -> None:
    try:
        os.makedirs(os.path.dirname(TRIAGE_FILE), exist_ok=True)
        with open(TRIAGE_FILE, "w") as f:
            json.dump(
                {
                    "pinned": sorted(triage["pinned"]),
                    "snoozed": triage["snoozed"],
                    "auto": triage.get("auto", {}),
                },
                f,
            )
    except Exception:
        pass


TRIAGE = load_triage()


def auto_snoozed() -> dict:
    """{change: patchset} the +2 rule has already acted on — tolerates a TRIAGE dict
    built by hand (probes, older triage.json) that has no "auto" key yet."""
    return TRIAGE.setdefault("auto", {})


# ── Watches · event log · do-not-notify ──────────────────────────────────────
# Three pieces of one idea: gmine's ambient notifications are a quiet background
# (a review arrives, CI goes red), and on top of them you can ARM a watch — "tell
# me when test-gerrit finishes on #123" — which is loud precisely because you asked
# for that one thing. Everything either layer fires lands in the event log, so the
# news survives a faded banner, a restart, or an afternoon of do-not-notify.
#
# Every watchable event is read from data the reload already fetched: CI job states
# from the change's own comments, WIP/submittable from o=SUBMITTABLE, votes from
# o=DETAILED_LABELS, patchsets from the list query. Arming a watch costs no Gerrit
# request, and a hundred armed watches cost no more than none.

EVENT_LOG_MAX = 300  # entries kept in ~/.cache/gmine/events.jsonl

# What can be armed with N. The value is the menu label; the sub-picker (if any) fills
# a watch's `param`. Keep the keys stable — they are persisted in watches.json.
WATCH_KINDS = {
    "job": "CI job finished",
    "job-fail": "CI job fails",
    "ci-all": "all CI jobs done",
    "wip": "leaves WIP (→ active)",
    "ready": "becomes submittable",
    "merged": "merged",
    "abandoned": "abandoned",
    "ps": "new patchset",
    "comment": "any new comment",
    "reply": "someone replies to me",
    "vote": "a vote lands",
}
# Menu structure for the N picker: (group label, [kind, ...]). A group with one kind
# arms straight away; "job"/"job-fail"/"vote" then ask for their parameter.
WATCH_MENU = [
    ("CI", ["job", "job-fail", "ci-all"]),
    ("State", ["wip", "ready", "merged", "abandoned"]),
    ("Activity", ["ps", "comment", "reply"]),
    ("Votes", ["vote"]),
]


def load_watches() -> list[dict]:
    try:
        with open(WATCH_FILE) as f:
            return [
                w
                for w in json.load(f)
                if isinstance(w, dict)
                and w.get("kind") in WATCH_KINDS
                and isinstance(w.get("num"), int)
            ]
    except Exception:
        return []


def save_watches() -> None:
    try:
        os.makedirs(os.path.dirname(WATCH_FILE), exist_ok=True)
        with open(WATCH_FILE, "w") as f:
            json.dump(WATCHES, f)
    except Exception:
        pass


WATCHES: list[dict] = load_watches()


def watch_label(w: dict) -> str:
    """One-line description of an armed watch, for the row tooltip and the N menu."""
    kind, param = w.get("kind", ""), w.get("param") or ""
    base = WATCH_KINDS.get(kind, kind)
    if kind in ("job", "job-fail") and param:
        base = f"{param} {'fails' if kind == 'job-fail' else 'finishes'}"
    elif kind == "vote" and param:
        label, _, sign = param.partition(":")
        how = {"any": "vote lands", "pos": "+2 lands", "neg": "goes negative"}.get(sign, sign)
        base = f"{label} {how}"
    return base


def watched(num: int) -> list[dict]:
    return [w for w in WATCHES if w.get("num") == num]


def arm_watch(num: int, kind: str, param: str = "", subject: str = "") -> bool:
    """Arm one watch. Returns False if this exact watch was already armed."""
    if any(
        w["num"] == num and w["kind"] == kind and (w.get("param") or "") == param for w in WATCHES
    ):
        return False
    WATCHES.append(
        {"num": num, "kind": kind, "param": param, "subject": subject, "at": time.time()}
    )
    save_watches()
    return True


def disarm_watches(num: int) -> int:
    """Drop every watch on a change (what a second N on a watched row does)."""
    before = len(WATCHES)
    WATCHES[:] = [w for w in WATCHES if w.get("num") != num]
    if len(WATCHES) != before:
        save_watches()
    return before - len(WATCHES)


# Labels a "vote lands" watch can be armed on.
WATCH_LABELS = ["Code-Review", "Verified", OWNER_LABEL, MCV_LABEL]


def watch_fires(w: dict, cur: dict, prev: dict) -> str:
    """The event line if this armed watch just fired, else "".

    `cur`/`prev` are the two notification snapshots — {"ci", "state", "votes", "ps",
    "unres", "reply", "status"} — so this is a pure function of what the reload
    already knows, and the tests can drive it without a Gerrit or an app.

    Everything here is edge-triggered against the previous reload: a watch fires on
    the *transition*, never on the standing value, or arming "becomes submittable" on
    an already-submittable change would fire on the very next tick.
    """
    num, kind = w.get("num"), w.get("kind", "")
    param = w.get("param") or ""
    jobs_now = cur["ci"].get(num, {})
    jobs_old = prev["ci"].get(num, {})

    if kind == "job":  # run -> any terminal state, for one job or any
        for job, st in jobs_now.items():
            if param and job != param:
                continue
            if st in ("ok", "fail") and jobs_old.get(job) == "run":
                return f"{job} {'✓ passed' if st == 'ok' else '✗ failed'}"
        return ""
    if kind == "job-fail":
        for job, st in jobs_now.items():
            if param and job != param:
                continue
            if st == "fail" and jobs_old.get(job) != "fail":
                return f"{job} ✗ failed"
        return ""
    if kind == "ci-all":  # the sweep is over: nothing left running
        if (
            jobs_now
            and not any(st == "run" for st in jobs_now.values())
            and any(st == "run" for st in jobs_old.values())
        ):
            bad = [j for j, st in jobs_now.items() if st == "fail"]
            return f"all CI done — {len(bad)} failed ✗" if bad else "all CI done ✓"
        return ""
    if kind == "wip":
        if prev["state"].get(num) == "WIP" and cur["state"].get(num, "WIP") != "WIP":
            return "left WIP — now active"
        return ""
    if kind == "ready":
        if cur["state"].get(num) == "ready" and prev["state"].get(num) != "ready":
            return "submittable ✓"
        return ""
    if kind in ("merged", "abandoned"):
        want = kind.upper()
        if cur["status"].get(num) == want and prev["status"].get(num) != want:
            return "merged ✓" if kind == "merged" else "abandoned"
        return ""
    if kind == "ps":
        now_ps, old_ps = cur["ps"].get(num), prev["ps"].get(num)
        if now_ps is not None and old_ps is not None and now_ps != old_ps:
            return f"new patchset PS{now_ps}"
        return ""
    if kind == "comment":
        now_u, old_u = cur["unres"].get(num), prev["unres"].get(num)
        if now_u is not None and old_u is not None and now_u > old_u:
            return f"new comment ({now_u} unresolved)"
        return ""
    if kind == "reply":
        if cur["reply"].get(num) and not prev["reply"].get(num):
            return "awaiting your reply ↩"
        return ""
    if kind == "vote":
        label, _, sign = param.partition(":")
        now_v, old_v = cur["votes"].get(num, {}).get(label), prev["votes"].get(num, {}).get(label)
        if now_v is None or old_v is None or now_v == old_v:
            return ""
        if sign == "neg" and now_v >= 0:
            return ""
        if sign == "pos" and now_v < 2:
            return ""
        return f"{label} {now_v:+d}"
    return ""


# ── the event log ────────────────────────────────────────────────────────────
EVENT_LOG: deque = deque(maxlen=EVENT_LOG_MAX)


def load_events() -> None:
    EVENT_LOG.clear()
    try:
        with open(EVENTS_FILE) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and "ts" in e:
                    EVENT_LOG.append(e)
    except Exception:
        pass


def save_events() -> None:
    try:
        os.makedirs(os.path.dirname(EVENTS_FILE), exist_ok=True)
        with open(EVENTS_FILE, "w") as f:
            f.writelines(json.dumps(e) + "\n" for e in EVENT_LOG)
    except Exception:
        pass


def log_event(
    kind: str, title: str, body: str = "", num: int | None = None, prio: bool = False
) -> dict:
    """Record something that happened. `prio` = an armed watch fired, which is what
    puts the ▌ marker on the row and the count on the tab until you look at it."""
    e = {
        "ts": time.time(),
        "kind": kind,
        "title": title,
        "body": body,
        "num": num,
        "prio": bool(prio),
        "seen": False,
    }
    EVENT_LOG.append(e)
    save_events()
    if e["prio"]:
        refresh_alerts()
    return e


load_events()


# Derived from the log rather than stored: one source of truth, and persisting the log
# persists the markers. Cached because _row asks per row and the log holds 300 entries.
_ALERTS: set = set()


def watched_nums() -> set:
    return {w["num"] for w in WATCHES}


def alerts() -> set:
    """Changes with a fired watch you haven't looked at yet (the ▌ marker)."""
    return _ALERTS


def refresh_alerts() -> set:
    global _ALERTS
    _ALERTS = {e["num"] for e in EVENT_LOG if e.get("prio") and not e.get("seen") and e.get("num")}
    return _ALERTS


def ack_alerts(num: int | None = None) -> bool:
    """Mark events seen — one change's (you opened it) or all of them (you read the log)."""
    hit = False
    for e in EVENT_LOG:
        if not e.get("seen") and (num is None or e.get("num") == num):
            e["seen"] = True
            hit = True
    if hit:
        save_events()
        refresh_alerts()
    return hit


# ── do-not-notify ────────────────────────────────────────────────────────────
# Deliberately NOT part of triage.json: that file is per-change (pins, snoozes) and
# this is a global mute. It is persisted rather than in-memory because "until I
# re-enable it" has to mean exactly that — a restart must not quietly un-mute you.
def load_dnd() -> float | None:
    """None = notifications on · 0 = muted until re-enabled · >0 = muted until epoch."""
    try:
        with open(DND_FILE) as f:
            v = json.load(f).get("until")
        return None if v is None else float(v)
    except Exception:
        return None


def save_dnd(until: float | None) -> None:
    try:
        os.makedirs(os.path.dirname(DND_FILE), exist_ok=True)
        with open(DND_FILE, "w") as f:
            json.dump({"until": until}, f)
    except Exception:
        pass


DND_UNTIL = load_dnd()


def dnd_active() -> bool:
    """True while ambient notifications are muted; expires a timed mute in passing."""
    global DND_UNTIL
    if DND_UNTIL is None:
        return False
    if DND_UNTIL and time.time() >= DND_UNTIL:
        DND_UNTIL = None
        save_dnd(None)
        return False
    return True


def set_dnd(until: float | None) -> None:
    global DND_UNTIL
    DND_UNTIL = until
    save_dnd(until)


refresh_alerts()


def dnd_label() -> str:
    """Footer chip: 🔕 (indefinite) or 🔕47m (timed). Empty when notifications are on."""
    if not dnd_active():
        return ""
    if not DND_UNTIL:
        return "🔕"
    left = max(0, int(DND_UNTIL - time.time()))
    return "🔕" + (f"{left // 3600}h" if left >= 3600 else f"{left // 60}m")


# Pane widths dragged with the mouse. Kept out of the config file on purpose: that one
# is yours, hand-written and commented, and a drag is not an edit you asked to make to
# it. The [ui] widths stay the defaults, this only overrides them — double-clicking a
# splitter drops the override and the config value is back in charge.
def load_layout() -> dict:
    try:
        with open(LAYOUT_FILE) as f:
            return {k: v for k, v in json.load(f).items() if isinstance(v, (int, float))}
    except Exception:
        return {}


def save_layout() -> None:
    try:
        os.makedirs(os.path.dirname(LAYOUT_FILE), exist_ok=True)
        with open(LAYOUT_FILE, "w") as f:
            json.dump(LAYOUT, f)
    except Exception:
        pass


LAYOUT = load_layout()


def log_crash(exc: BaseException) -> None:
    """Append an unhandled-exception traceback to the crash log (best-effort)."""
    try:
        os.makedirs(os.path.dirname(CRASH_LOG), exist_ok=True)
        rotate_log(CRASH_LOG, CRASH_LOG_MAX)
        with open(CRASH_LOG, "a") as f:
            f.write("\n===== {} =====\n".format(time.strftime("%Y-%m-%d %H:%M:%S")))
            f.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
    except Exception:
        pass


def log_exit(reason: str) -> None:
    """One breadcrumb line in the crash log for an exit that is NOT a traceback.

    The window closing takes the terminal (and anything printed to it) along, so an
    exit that bypasses log_crash — a hangup, a SystemExit raised mid-session, a quit
    binding, a native fault — used to leave no trace at all. One line per exit is
    cheap and tells "gmine crashed" apart from "gmine was closed"."""
    try:
        os.makedirs(os.path.dirname(CRASH_LOG), exist_ok=True)
        with open(CRASH_LOG, "a") as f:
            f.write("--- {} exit: {}\n".format(time.strftime("%Y-%m-%d %H:%M:%S"), reason))
    except Exception:
        pass


def load_search_history() -> list:
    try:
        with open(SEARCH_HIST) as f:
            return json.load(f)
    except Exception:
        return []


def save_search_history(q: str) -> None:
    hist = [q] + [h for h in load_search_history() if h != q]
    try:
        os.makedirs(os.path.dirname(SEARCH_HIST), exist_ok=True)
        with open(SEARCH_HIST, "w") as f:
            json.dump(hist[:HIST_MAX], f)
    except Exception:
        pass


# The gmine icon (PNG), embedded so a fresh install can materialize it next to
# the config file; notify_icon in the config overrides with any custom image.
_ICON_B64 = """\
iVBORw0KGgoAAAANSUhEUgAAAQAAAAEACAYAAABccqhmAAAABGdBTUEAALGPC/xhBQAAAAFzUkdCAdnJLH8AAAAgY0hSTQAA
eiYAAICEAAD6AAAAgOgAAHUwAADqYAAAOpgAABdwnLpRPAAAAAZiS0dEAA8AEgAVCWy/WwAAAAlwSFlzAAAuIwAALiMBeKU/
dgAAAAd0SU1FB+oGCgYrF2rYg5wAABcTSURBVHja7Z17eBRVnoa/U1XdSYckJIGIgiAYLiIqioAXxBuOKI4XUNthdWV0yIoK
ug4OOrKzKgir4w0EdARvs46jtKuig+giKOOIuogjwsjKJdyFQDQE0kk63V115o8kgpquTlenL1X1vc8TH3y6T1f3Oef31rmX
QBw2b97cXQjjVgGMBdADhDgGuV0AL0cNZV6fPn12uTEHRKwXtm/fXhyNNt4lgNsA+FhZiIMJQ+APQnju7dWrV43rBbBly8az
IfE/AEpZN4iL2Cchrywr6/eRW36w8tPg3zAeEu8x+IkLOUJAfLBly4ZbXdkC2Lp54y+lwPOsB4TDA/KmY3v3m+8aAVRUbDhL
QCwDkMPSJwQRYYgLe/Xps8LxAti+fXuxHm38GsARLHdCvmevUDzHOXlgUAMAXW/8bVuC39ANrF79JVavWoPKvVVobAyzihDb
kJPjxZFdSjF46MkYPHggFFWJl6QLjPBdAH7r2BbAzg0bukU0sRFAntkbv/h8HeY88Rx27dzNmkRsT/ceXTHp9vE4+ZQB8d4a
MqTSt3fv3judmA9KWBOT4gX/ksXLcc/dMxn8xDHs3LEbd095AO+8/X68t+YqkBOcmg9K8wo/8zv/7Geg6wZrDXEUhm5g9qwF
WLPmH3HayXKsYwUAk+W9um5g3tznGfzE0RJ44vFnYZjX8V6bNm0qc6oAYrJ61Rrs2P4NawlxNLt27sbqz9eavkdVMch1Avh8
9ZesHcQVrF61xvR1KeG+FkDl3irWDOIK9lV+G+cdssh1AmioC7FmEFdQV1cf7y05rhMAIcTZUACEUACEEDeiJZNYCMEcJLZB
SslMYAuAEEIBEEIoAEIoAEIIBUAIoQAIIS5BYxYkhlOmPjklRmwvAK5DsFfeUToUAAOX0qFInCQABjOxg0gojdbhICAhbcAw
dI0C4N2fuLT7UVsb7EIBEOJSGhpCJRRAOzLo1IG4yn85VJUOItlPOBzJpwDakZJOxZjx4O+w+N0ALhp1AWsYyWqklB4KIAUc
W9YTs+c+iIWvPY/BQ05hTSPZKgBBAaSQk085ES8tXIA/PPM4junZgzWOEDcJoIXzzh+OJUsDmDbjHnQu7cQSIsRNAgAATdNw
zdgxWPbBItw5ZRLy8zvYLmOFyMwfIbYXQAu+PB/KJ4zDsr++ifIJ4+DxeLI6+LIhEN3824nDBNBCcXER7pwyCYvfXYiLL7kA
iiJYAV3Q+iE2FUCbCtjC5/bs1QOz5jyIha+9gCGnDWLpUSQUR6YFYLUANm/egnVr11u65kkDB+DFP8/HvKcfRVnvXixF0i51
kgJII9u27sDVo6/HtdeMx4r3/2bpM0ZccA7+8s5CPPTINBzRpZSlSUg6BdAeZv189RpMKL8DYy69Fu8uWZbwtk1FUXD56FFY
uvwNTJ4yCQUF+SxVkpK6SgGkkPXrN+DfJ92Ny0b9Am++sQS6rieUPteXi/KbxuG9FW+i/KZx8Hq9LF1C7CKAFjZtrMBdd/4n
Ro4YjRf/+AoaG8MJpS8q6ojJUybhf5e/Dv8vxkBRuNmIENsIoIVdO3djxrRHcP7ZP8fcJ+YjGKxLKP1RXY/EtBn3IPD6Czj9
jCEsaULsJIAWvvu2GnNnz8eF512Bp+Y9i4MHaxNKf8KJx+OFPz1ly9WEhLheAC1UV+/H7MeewrnDLsHM6Y9i394qlh4hbhFA
C/X19fjvF17GBedejrvvvBc7tu9s/4tkw3paruUlFEBswuEwFi1aglEj/Xg1sKh9g9rtUCyuQcuKymaRo7oeiZtvuRFXXnUZ
S9IuYrEKj/W2iQDSYPri4iLcOP46jLthLOf7KQ8KI6MCSGPTzufz4brr/bjp5hs4qk8Sq5cUQpZ2AdryJZsPCLll4q/QqVNi
pzMHg3V4cu4zqK9vYGkT0q4CSPHdXwiBkReNwK/vvAU9jumeYAtQ4q0338HDDz2Bb6u+Y0mzRcA8sFML4MxhQzH5NxMx4IT+
Cadd/9XXmH7/w/ji72tZwoTYSQB9+pZh8p234tzzhyectqbmAJ6c+wxeejEAXTdYuoTYRQBdux2FCTffgKv8lye8gUfXdfz5
T6/iiVlPo7Y2yFIlxC4CSHZK79NPPsOM6Y9i08YKliYhdhGAz+fDr8r/FTeOvxZ5eXkJp9+1azcemvk43lu6gqVIiN0EMOys
0zDxtvKE04UaQnhmwYtY8PQLCZ8V0B4IOGM0WYLz4sQm6wBaWPH+3zB92sP4ZtceVwSpXUVGuVAA7cqWim2YOf1RrPzo/xjg
DpcL5eFQAVipFAcP1GLenAV46cVXEz4jkLhDHhRGhgWQiruxYRhY/Na7+P1/zcZ33+1nKZGk6x9FYZMuwNovv8KMaY9g7Zdf
sXQIcYsA9u2rwmMPz8Nbi95J+NkAhBCbCiAajeLll17D7MeeQl1dPUuEELsIINn+/ycrV2HGtEdQUbGNJUGyYqyAAkgTH674
GMvf+ytLgJAMkrFDQSORCHOfELcKgBDi4i5AVvYTeWrMD+BsDAXAwKUQKRIKgAFN0leeFIYDBZDNQV3YsQBXjL4kY9cPLFyE
UEOItdFCXaEsskAAdr9jd+7UCXdPvSNj11/y9nsUQArrHiURG8XtwU8oCQqAEEIBEEIoAEIIBcC+FeE4AAVACHEsXAoMoKrq
W0y9a3rGrh/k04wIBZA5amuDeOP1xRltPmayicp5cgqA/T72jykSCoABTdJXPhQGBcDApjAoCqcLgAFOUll/KIgMC4ABTigI
e8LNQIRdDbYASNZUVk1AzVGg5ihQPAoUlZW3PZBSImrEru5agQYpYrcUpCqVgAzkZuKrAzAAGH7h1ykAp5q4g4rO/YvQ5bjO
6DXkGHQ5thQFnfORk58DVVNbl4UET7tvR75U1v0k8mRzBhs9jZMA1KQ58OsB7AGwHsDKgAx8CGAngGq/8BsUgEPoduYROOmS
/ug5qAc6H9MZqta2npmmAwq7t+2HYfzwtqsCxiHDCgA5af5GuQBKAAwAcDWAIIDlAF4PyMA7fuGvogBszvBfD8ZJFw9ASbfi
mHf6WERV5p/LyAdwOYDzm1sEj/qFf1nGBMDBlSRK8mgffjZlOI4b3hc5HXKYISQRCgCMBHBCQAZ+D2C+X/gbrXwQdwMmJUBr
f8V98nHx1PNwwojjGfzEcvUDcDSABwDcHpCBPAogDcF7+J+lJlcHFefccgaOO6cfVA/b8CRpCgH8DsAvAzKguFYA6Qje9uDM
W07FgBH92zzQR0gbxwbuBTDCkQLI5oBOhO5ndcGgywbCk+thlSXtTSmAmQEZ6Gw7ATghuOOh5ioY+i+DkF+Sz6pKUjUmMABA
eVYKwOkBHo+e53RDt/5d2fQnqcQH4OcBGeiZEQG4Pchj5osm0OOUbig8opBVlKSaQc1/6REAgzw++V19OLJfF979STrIBTAk
IAM+24wBOJ28Uh9Kji5mRpB0cSGapgcpgGzA28GD/OIOzAiSLvo0twQogGxAy1HhzfMyI0i6KEAbl/lTAGlACAFFZVaT9Fa7
Nt2cmE9tC+Ck0iscISUOFIAdR/65g5EQh7YAGNyEOFgADHBCHC4AJwa5MADFAAyOAxIKwH13c0UCqk4BEIcJoCmIY5xKKQVk
82uWgt3ko5tePvT57S4n80u34Q2EuEYAwlqQiKYgjomEeYALaZre9Gkw8a7d9AGm8W82BcIn0RDbtE6ZBYRQAIQQCoAQQgEQ
QlwB9wKkgB/Pegg+wY84UwDJjnZnMr1MKIgTS8+AJy4QgGHI2DvdZPw4iBu+ZrOE8T5fwOQuLCFNEos430zG+XKiLT+eEEd0
AWQGb/Ay9l37x3PxP15TYH6DF6Zz+aJpIYHp9zr8epKrhogTBZDJ5bxxg5AQEhfOAhDCFkD20NKqkE3taEKIUwXA/f2EuLYL
wOAnxOEtAJmkBJJJn8lrtyU9IbYXgPliGCEU07RSGmb9A9P0UkrAJH3TLIGI+a1lnLSm313G+e4/Ss+VgMSRAoi3XMZ8v37y
a+nMD+2IfXUhJQxzNUEx++7x1JfGsQ0hJQpq6uELNtiuzSEVBQdL8tHos/bQFG8ogsLqWii6YavfLQCE8nJwsDgfMsNHxnMv
gKUSFKYHhjSfGJKeAowa6L3y/9Ht2eWAR7VVNoa7FOEft12Cb/ocZSl9p701OPHJd5Gzda+96k9UR+XVw7DmytMR8WoUQNYG
uVnzJXvuo/DWNyJ30ee2y2Jl5IlQI7rlhdOqbiB3ZxVyXl1lu9/uvWgQRBbUIy4EcgC2HW4UWfMhHANISc3LlkH+1u7mhkyu
TsXbA8F6SRwvALs24Qkh7SGAVG/3i9cESNV5AGwCEAqgDTfZ2JNlUgCGoZuEmIBiNs8PaZpeURQIkyEMaegwYg2yCAFFUU3D
19Cjpr/bLL0hJaRxKL35mgFC2h+Pnq7HgyfT1E5ipF1CmM63S7M+vpSAYn6gR9wjQUzkJSRPACCZJaJCb8v7OAtACLsAqcFS
D79lO7A0vw+n+sS+ZNL/eHSCrQHiSgGkpRtBCLGpABj4hNhXAEkdnS2S3u6TwvRxt/uY54mQWbZcmJBUtACkhIwVyDL+XHj8
EDFfByDjBGLMGBRxri2F+bWF+Vbjpn2IIqExB0JsJwDD0GMHkhBQW+bKWwkWKSWMaCR2jCkqVFUzv7YeO72ieWJPcUgJ3eza
Qnx/7dZaOYahQ4+EY6ZXVQ2K5vnBb0lpT8qutU83kv/uhk3XWGRJCzH1YwC27OcL25xXaCgKdp/cC41Lp8ZujWVr/HtUHDii
o2UJHCzJx5aJo6CN/5m9apeUqOlaDF1VHS4ADvKlPohUBTv6dsX2vl1t+f2TqSEHizpg3Vn9Xfe77dUCIK6qUPzdLhoDyOR2
HKvXPvTcgSS7cHFeY8UkjheAre4U7I4Q0t4CSPb+n8yTRdvWBogd+Mk+1ZTz/MTlAvj+6OuYSwFMpmikhFDM9yLFPXrbLL1h
AErrsy1SmqcVEJDSfDOV+XeXP0zP7cDEiQJQFNV0QYweDZsGkKqYz/PrJnvyVVWDEGrMu340GoaMypjjC5onx+TaBqIm6wQU
RYWmemK+rutR6PohARgUAMlSHLcdmH19QlwqAAY/IS4VAIOfkDSPAcQllYP88SbbU7lIgZMEhAJILgbac6FPa3f/VMY/GP+E
AkCSIZzq22gmFSCpAOJ8ATRtB459L1cU848/fKos0fSGlEBz+ta6/0qcLbhmU4wATLcim6cXABSo6mGPBxc8e5U4VgAx2+Xw
aLEf+ywNA1Gz/fyKBtVku6SuR2CY7AX3eHNiP55cSoQjjSZdCgUej9fkd0cRjcYWiKZ5frDGQaEASJbCmkkIBUDaGz4ahDi+
C0AoAcIWAIkrAkIoAEIIBUAIscUYgOYxHyKQJutdpJAIN8aeakPz8zNiocso9JaptlYm+sVh/22NcGPY9LsLk7SGlGg0++5x
0kciUQCHpgl1I8qaRuwngOKSjqaJo1Huc2/TGEAWPyVI13UcOHAAhm6tLHNzc5FfkG/LcgkGgwg1hKw1nRUFhR0LoWmacwVw
/IC+WLb0Q0awg6mvq8ey5cuwt3qvaaumVbFBYtgpw3Dq0FNtN+MhILBp4yasXL0y4VFaCYmSwhJcOupSFHYsdK4Azho+FPOf
ehGhUCMjxaEYhoHK/ZX4aM9Hlo4yHtQwyLa/PdQQwsd7P0bUQhdtSGSI6UpUu6CYLWktKuqIq6+5jFFCiENRdu3abfqGa68b
g8FDBjKnCHGiADZurDB/g6rg/gd+g5EXn8fcIsRpAtizZy/2Vu4zfZPH48Hk30zArDnTcO65ZyAvz8ecI8QBaADwxZp1GDny
/Ljn6h0/oB+OH9APAFBbG0QwWM8cbANGro5vsZcZQbJTADU1B7BxYwX69evd5oQFBfkosOn8b7qJaGEKgGRnF6DlH+vXb8Ce
PaykhLhSAACwdt1X2L+/hrlCiBsFoEd1fPHFWuzeU8mcIcRtAgCa1q1v3bINW7ZsRSQcZg4R4mBiLgWurt6P+voGdOlSipKS
EtMDOgkhDhNAS2tg//4aNDQ0wOP1IMebgxyvF5rH03zs9eHThhKSR9+0SgTcDkxsKIDDRRBqCCFYG0Q02nQktq7r3//78P+X
tMBPM7lYRXH34pR9voD15yIqipJUeiFEUumT3UVo9doCIunnSWb6t6dNACR7MQwDe3btQWVlpaUKXVdfh6pgFazW44odFfB9
5rNUmTWPhp69elreUhusDWLblm0IWxirEhDYvG0zDGltR191fTXWrlmLDh06JB74UqJzaWcc3ePojHetKQAHCGDHjh14bsVz
yFPyEk4flVHs1/dbvv4HWz/A6h2rLd39uhd2x9hOYy0LoC5YhxWfrsDG7zZauhPX6rWWBbAttA2vrHwFmkg8hEJGCP7T/eh6
dFcKgLSPBA6ED+CAeiDt1w4aQQSNoKW0pdHSpI9MjkQjqIykf9palzqqolUWCwxZc5aAIoDtDCFC3IkiBV5mNhDiUgFEo8pc
ANzWR4gbBTBjxn98IyHmMCsIcaEAACAS8T4IcL8qIa4UwH333VEDoYwBwON/CXGbAABg8uTbP4YQNzFLCHGhAABg4sRb/giB
8QC4DZAQtwkAAMrLy581pBwBiH3MHkJcJgAAGDdu3EcQogwS9wuggdlEiIsEAAB+vz94+ejR9+lS9BUQMwWwldlFiLOIuxdg
1KhRuwBMBTB1yZIlZRIYJCCOhRTFTZshW/aBNf+f4Hbgn1i2g1IEgAOsKcBuDyW1nQB+JIMKABXMtsR4KxQo00XqBCCEALxA
rpKbeABJibAetnyOg6qo8Kgea2LUFCC5LflQNAW5nlxLaaN61NKDQVtud17Na2kLdsgImbS904tgeKaeRZFA34iKDTIFuS2l
RGOoEY2N1pZw1B6sxSuLX8Gqfass1YbyoeU47czTLAlECAFfng8ejzWBRKNRNNQ3WNpZJ4TAZ6s+w7OfPIuoTFwCA4sG4vor
rre8ldnj9cDn8yV9KIkJvf3CH/dmze3AaSCspa6dKoRAri8Xub5cy5/h1byW0+bl5aFjx44ZaYprmoaCwgLLd/C8vLwm6Vn4
6l7Vi4LCAnQs6mjv7inDkxD3QgEQQgEQQigAQggFQAihAAghFAAhhAIghFAAhBAKgBBCARBCKABCiC3hZiDStJNPwtKmGDvv
x5eQTduBLTymL1ue7UcBkKTweDwY2Hcgyo4qs7QduLS01LbB37lTZ4w7dZylrcx5vjzL25gpAJI1+PJ8GH72cMtP6RWKsG0r
oHff3ijrXWbxhwOKolAAxN4IITL+jPpMoSiK60fBOAhICAVACKEACCEUACGEAiCEUACEEAqAEEIBEEIoAEIIBUAIoQAIIRQA
IYQCIIRQAOQwJLOAZGOdowAoAOI8GimA7CIKoJbZQNLEPgARCiB7CAHYxGwgaaKiuRVAAWQJBwEsZTaQNPE5gDoKIEvwC38D
gM+aWwKEpJIGAJ9KyAYKILv4e/MfIankSwBfXCOu4SBglrUCtgFY3GxoQlJ1918CYGtbE1AA6WUBgK/AaUHS/kgAXwN4zi/8
BgWQna2AbwHcA6CKuUHamWoA0/zC/00iiSiA9LMcwP0AgswK0o5N/5kA/pJoQgog/a0AA8ALAKajaXqQkGSoA/AggAV+4dcT
TSyYf5khIAM5AP4NwBQA3VgWxEKfvxLALABzmqeaQQHYTwQXAJgMYBiAAuYIaQP1AD4BMMsv/IuT+SAKIDskUArgYgBjAIwA
kM9cITH6+isAvA7gbb/w70n2AymA7JGAAqAEQHcAZze3CI4HcBSAPJaVK5v4Dc3N/K8BfNwc/NsBVFvp71MA9pGBiqYBWoVl
RBEAMAAYAsK4WlzNNSSEEEIIIYQQQghJmH8C4ND378Oo4IkAAAAASUVORK5CYII="""


def _ensure_icon(path: str) -> str:
    if not os.path.exists(path):
        try:
            import base64

            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(base64.b64decode(_ICON_B64))
        except Exception:
            pass
    return path


if CFG.get("notify_icon"):
    _NOTIFY_ICON = os.path.expanduser(str(CFG["notify_icon"]))
else:  # default: materialize the embedded icon next to the config
    _NOTIFY_ICON = _ensure_icon(os.path.join(os.path.dirname(CONFIG_FILE), "gmine.png"))


WINDOW_TITLE = str(CFG.get("window_title", "gmine"))  # for activate-window-by-title on click
_RAISE_CMD = (
    "gdbus call --session --dest org.gnome.Shell "
    "--object-path /de/lucaswerkmeister/ActivateWindowByTitle "
    "--method de.lucaswerkmeister.ActivateWindowByTitle.activateByTitle"
)


FOCUS_FILE = os.path.expanduser("~/.cache/gmine/focus")  # click target — gmine polls it


# ------------------------------------------------------------------ URL routing
# gmine is (optionally) the system's default browser, so every link on the desktop
# passes through it: Gerrit change links open in gmine, the rest go to the browser.
# [[routes]] inserts a middle tier — send a URL to the app that owns it instead
# (GitHub links to the GitHub PWA, meet.google.com to the Meet app, …). First
# match wins; `gmine --list-apps` prints the ids to put in the config.
ROUTES = [r for r in CFG.get("routes", []) if isinstance(r, dict)]
APP_DIRS = [os.path.expanduser("~/.local/share/applications")] + [
    os.path.join(d, "applications")
    for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")
    if d
]


def desktop_entry(path: str) -> dict:
    """Parse a .desktop file's [Desktop Entry] section into a plain dict."""
    out: dict[str, str] = {}
    try:
        with open(path) as f:
            section = ""
            for raw in f:
                line = raw.strip()
                if line.startswith("["):
                    section = line
                elif "=" in line and section == "[Desktop Entry]" and not line.startswith("#"):
                    k, _, v = line.partition("=")
                    out.setdefault(k.strip(), v.strip())
    except OSError:
        pass
    return out


def find_desktop(ident: str) -> str | None:
    """Path of an installed .desktop, by desktop id or by Chrome app id.

    Chrome installs a PWA as `chrome-<app id>-<profile>.desktop`, so the 32-char
    app id (what the user sees in chrome://apps and in --list-apps) is enough —
    no need to know which profile installed it."""
    names = [ident, f"{ident}.desktop"] if ident.endswith(".desktop") else [f"{ident}.desktop"]
    for d in APP_DIRS:
        for n in names:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return p
        try:  # chrome-<app id>-Profile_N.desktop
            hit = sorted(n for n in os.listdir(d) if n.startswith(f"chrome-{ident}-"))
        except OSError:
            continue
        if hit:
            return os.path.join(d, hit[0])
    return None


def desktop_command(path: str, url: str) -> list[str]:
    """A .desktop's Exec as an argv, field codes resolved for `url`.

    Chrome's PWA entries carry no %u (they hard-code --app-id), so the URL is
    appended — that's what makes Chrome open the link inside the app window
    instead of just raising it on its start page."""
    exec_line = desktop_entry(path).get("Exec", "")
    if not exec_line:
        return []
    argv, placed = [], False
    for tok in shlex.split(exec_line):
        if tok in ("%u", "%U", "%f", "%F"):
            argv.append(url)
            placed = True
        elif tok.startswith("%"):  # %i %c %k … — nothing useful to pass
            continue
        else:
            argv.append(tok)
    if not placed:
        argv.append(url)
    return argv


def raise_window(candidates: Iterable[str]) -> bool:
    """Focus an already-open window, trying each WM-class candidate in turn.

    True means one existed and was raised. Chrome PWAs need candidates because the
    class differs per session type: on Wayland it's the .desktop basename
    (`chrome-<app id>-Profile_N`), on X11 the StartupWMClass (`crx_<app id>`)."""
    if isinstance(candidates, str):
        candidates = [candidates]
    for wmclass in [c for c in candidates if c]:
        try:
            out = subprocess.run(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.gnome.Shell",
                    "--object-path",
                    "/de/lucaswerkmeister/ActivateWindowByTitle",
                    "--method",
                    "de.lucaswerkmeister.ActivateWindowByTitle.activateByWmClass",
                    wmclass,
                ],
                capture_output=True,
                text=True,
                timeout=5,
                stdin=subprocess.DEVNULL,
                check=False,
            ).stdout
        except Exception:
            return False
        if "true" in out:
            return True
    return False


def route_for(url: str) -> dict | None:
    """The first [[routes]] entry matching `url` (substring, or regex = true)."""
    for r in ROUTES:
        pat = str(r.get("match", ""))
        if not pat:
            continue
        try:
            hit = bool(re.search(pat, url)) if r.get("regex") else pat in url
        except re.error:  # a broken pattern must not break opening links
            hit = False
        if hit:
            return r
    return None


def route_command(route: dict, url: str) -> tuple[list[str], list[str]]:
    """(argv, wm-class candidates) for a route — `exec` wins, then `app_id`/`desktop`."""
    explicit = [str(route["wmclass"])] if route.get("wmclass") else []
    if route.get("exec"):
        argv = [url if t in ("%u", "%U", "{url}") else t for t in shlex.split(str(route["exec"]))]
        if url not in argv:
            argv.append(url)
        return argv, explicit
    ident = str(route.get("app_id") or route.get("desktop") or "")
    if not ident:
        return [], explicit
    path = find_desktop(ident)
    if not path:
        return [], explicit
    base = os.path.basename(path)[: -len(".desktop")]
    classes = [*explicit, base, desktop_entry(path).get("StartupWMClass", "")]
    if route.get("app_id"):
        classes.append(f"crx_{route['app_id']}")  # X11 name for a Chrome PWA
    argv = desktop_command(path, url)
    if route.get("capture"):
        # `chrome --app-id=<id> <url>` always opens a NEW app window — Chrome has no
        # command line for "navigate the window you already have". Dropping --app-id
        # hands the URL to Chrome itself in that profile, which routes it into the
        # already-open app window *if* the app has "Open supported links in this app"
        # enabled (chrome://apps). Without that setting it lands as a browser tab.
        argv = [t for t in argv if not t.startswith("--app-id=")]
    return argv, list(dict.fromkeys(c for c in classes if c))


ROUTER_SOCK = os.path.expanduser("~/.cache/gmine/route.sock")  # gmine -> extension bridge


async def router_navigate(url: str, scope: str, seconds: float = 2.0) -> bool:
    """Ask the browser extension to point an already-open app window at `url`.

    Chrome's command line can only ever *launch* (a new window); navigating a window
    that already exists needs to happen from inside the browser. `--install-app-router`
    sets up a small extension plus a native-messaging host that listens on
    ROUTER_SOCK; this is the client end. False = not installed, not running, or no
    matching app window — the caller then falls back to launching."""
    if not os.path.exists(ROUTER_SOCK):
        return False
    try:
        async with asyncio.timeout(seconds):
            reader, writer = await asyncio.open_unix_connection(ROUTER_SOCK)
            try:
                writer.write(json.dumps({"url": url, "scope": scope}).encode() + b"\n")
                await writer.drain()
                reply = json.loads((await reader.read(4096)).decode() or "{}")
            finally:
                writer.close()
    except Exception:
        return False
    ok = bool(reply.get("ok"))
    netlog(
        "route",
        url,
        note="navigated existing window" if ok else f"router: {reply.get('reason', 'no window')}",
    )
    return ok


# ---------------------------------------------------------------- CDP fallback
# Same goal as the extension (navigate a window that is already open), for a Chrome
# that policy won't let you load an extension into. Needs Chrome started with
# --remote-debugging-port; off unless `cdp_port` is set, because that port lets any
# local process drive the browser. `gmine --install-cdp-launcher` wires up the flag.
CDP_PORT = int(CFG.get("cdp_port", 0) or 0)


def _ws_recv(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


async def cdp_targets(port: int) -> list:
    """Chrome's open pages, via the debugging port's plain-HTTP target list."""
    try:
        return json.loads(await NET.fetch_text(f"http://127.0.0.1:{port}/json", seconds=1.5))
    except Exception:
        return []


async def cdp_navigate(url: str, scope: str, port: int) -> bool:
    """Point the already-open page whose URL is in `scope` at `url`, via CDP."""
    if not port:
        return False
    hit = next(
        (
            t
            for t in await cdp_targets(port)
            if t.get("type") == "page"
            and (t.get("url") or "").startswith(scope)
            and t.get("webSocketDebuggerUrl")
        ),
        None,
    )
    if hit is None:
        return False
    try:
        async with asyncio.timeout(4):
            # no Origin header: Chrome rejects cross-origin debugger handshakes
            async with (await NET.http()).ws_connect(
                hit["webSocketDebuggerUrl"], origin=None, autoping=False
            ) as ws:
                await ws.send_json({"id": 1, "method": "Page.navigate", "params": {"url": url}})
                await ws.send_json({"id": 2, "method": "Page.bringToFront"})
                for _ in range(8):  # events arrive interleaved; look for our reply
                    msg = await ws.receive_json()
                    if msg.get("id") == 1:
                        ok = "error" not in msg
                        netlog(
                            "route",
                            url,
                            note="cdp navigated existing window"
                            if ok
                            else f"cdp: {msg['error'].get('message', '?')}",
                        )
                        return ok
    except Exception:
        return False
    return False


def route_scope(route: dict, url: str) -> str:
    """URL prefix identifying the app's window — the route's `scope`, else the origin."""
    if route.get("scope"):
        return str(route["scope"])
    m = re.match(r"(https?://[^/]+)", url)
    return f"{m.group(1)}/" if m else url


async def route_open(url: str) -> bool:
    """Open `url` in the app its route names. False = no route (or a broken one),
    so the caller falls back to the normal browser.

    Preferred path is the browser extension (`--install-app-router`), which navigates
    the app window you already have. Without it — or with no such window open — the
    app is launched instead, after focusing any existing window so the link doesn't
    land behind it."""
    route = route_for(url)
    if route is None:
        return False
    if route.get("navigate", True):  # reuse the window that is already open:
        scope = route_scope(route, url)  # extension first, CDP if it isn't loaded
        if await router_navigate(url, scope):
            return True
        if await cdp_navigate(url, scope, int(route.get("cdp_port", CDP_PORT) or 0)):
            return True
    argv, classes = route_command(route, url)
    if not argv:
        return False
    await asyncio.to_thread(raise_window, classes)  # gdbus, up to its timeout
    try:
        subprocess.Popen(
            argv,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return False
    return True


def open_url(url: str) -> None:
    """Open a URL: its routed app if one matches, else the real browser (bypassing
    the gmine URL-router shim, so gmine's own links don't bounce back into gmine).
    Routing may ask Chrome's debugging port, so it runs in the background: a key
    press returns at once."""
    if url:
        in_background(aopen_url(url))


async def aopen_url(url: str) -> None:
    if await route_open(url):
        return
    os.environ["GMINE_NO_INTERCEPT"] = "1"  # the router shim checks this and passes through
    try:
        webbrowser.open(url)
    finally:
        os.environ.pop("GMINE_NO_INTERCEPT", None)


class Babysat:
    """The branches an otter `gerrit-babysit-*` workflow is currently watching.

    A red job on one of those changes is not the user's to chase: the babysitter
    rebases it, reruns the flaky jobs, hands the real failures to an agent and only
    writes when it is out of moves — so a CI popup here would be the same event a
    second time. Its own changes on any other branch have nobody watching them and
    keep notifying.

    Derived from `otter status` (13 ms) rather than configured, so the answer follows
    reality: install the 2.5.0 babysitter and 2.5.0 goes quiet, stop one and its
    alerts come straight back. An absent otter, a dormant workflow or a failing call
    all mean "nothing is babysat", which is the behaviour gmine had before.
    """

    TTL = 300
    ROW = re.compile(r"^gerrit-babysit-(?P<branch>[\w.-]+?)(?:@\S+)?\s+\S+\s+(?P<state>\w+)")

    def __init__(self) -> None:
        self._branches: set[str] = set()
        self._read_at = 0.0

    async def branches(self) -> set[str]:
        if self._branches and time.time() - self._read_at < self.TTL:
            return self._branches
        self._read_at = time.time()
        self._branches = await self._read()
        return self._branches

    @classmethod
    async def _read(cls) -> set[str]:
        if FAKE:
            return set()
        try:
            otter = await asyncio.create_subprocess_exec(
                "otter",
                "status",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            return set()
        try:
            async with asyncio.timeout(5):
                stdout, _ = await otter.communicate()
        except TimeoutError:
            return set()
        finally:
            if otter.returncode is None:
                otter.kill()
                await otter.wait()
        return {
            cls.branch(match.group("branch"))
            for line in stdout.decode(errors="replace").splitlines()
            if (match := cls.ROW.match(line.strip())) and match.group("state").lower() == "running"
        }

    @staticmethod
    def branch(suffix: str) -> str:
        """`gerrit-babysit-2-5-0` watches `2.5.0`: a workflow name cannot hold a dot."""
        return suffix.replace("-", ".") if suffix[:1].isdigit() else suffix


BABYSAT = Babysat()


def desktop_notify(
    title: str, body: str = "", urgency: str = "normal", num: int | None = None
) -> None:
    """Fire a libnotify desktop notification (best-effort, never waits). Clicking it
    raises the gmine window and (if num given) tells gmine to focus that change."""
    if not NOTIFY or FAKE:
        return
    # modest by default: normal urgency means the on-screen banner fades after a few
    # seconds but the notification stays in the notification list (critical would pin
    # the banner). We don't force an expire-timeout — a strict server treats that as
    # "close + drop from the list". Trailing space in the app-name dodges GNOME's
    # prefix-match against the live "gmine-tui" window (still displays as "gmine").
    # The caller's urgency wins, and NOTIFY_URGENCY is the floor: a config that asks for
    # "critical" pins everything, but an event gmine itself called critical (CI red, your
    # attention, an armed watch firing) must pin even under the default "normal". This
    # argument used to be accepted and dropped, so the priority tier only ever changed
    # *timing* — a CI failure still got the same fading banner as a new CC.
    rank = {"low": 0, "normal": 1, "critical": 2}
    level = max(rank.get(urgency, 1), rank.get(NOTIFY_URGENCY, 1))
    args = [
        "notify-send",
        "-a",
        "gmine ",
        "-u",
        {0: "low", 1: "normal", 2: "critical"}[level],
        "-A",
        "default=Open gmine",
    ]
    if NOTIFY_TIMEOUT > 0:
        args += ["-t", str(NOTIFY_TIMEOUT)]
    if os.path.exists(_NOTIFY_ICON):
        args += ["-i", _NOTIFY_ICON]
    args += [title, body]
    # detached shell: notify-send -A blocks until clicked/dismissed, then (only on click)
    # writes the change id for gmine to pick up + raises the window. Fire-and-forget.
    quoted = " ".join(shlex.quote(a) for a in args)
    # num is a change number, or the literal "log" — the catch-up rollup summarises
    # several changes, so it opens the event log rather than picking one of them
    target = ""
    if num is not None:
        try:
            target = str(int(num))
        except (TypeError, ValueError):
            target = str(num)
    focus = f"echo {shlex.quote(target)} > {shlex.quote(FOCUS_FILE)}; " if target else ""
    script = (
        f'a=$({quoted}); [ "$a" = default ] && '
        f"{{ {focus}{_RAISE_CMD} {shlex.quote(WINDOW_TITLE)}; }}"
    )
    try:
        subprocess.Popen(
            ["sh", "-c", script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


# Persistent Unity-LauncherEntry helper: the Ubuntu dock clears the count badge when
# the emitting D-Bus connection disconnects, so a long-lived process must hold it.
# Runs under the system python (which has the GObject bindings); fed counts via stdin.
_BADGE_HELPER = r"""
import sys
from gi.repository import Gio, GLib
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
APP = sys.argv[1] if len(sys.argv) > 1 else 'application://gmine.desktop'
def emit(n):
    v = GLib.Variant('(sa{sv})', (APP,
        {'count': GLib.Variant('x', n), 'count-visible': GLib.Variant('b', n > 0),
         'urgent': GLib.Variant('b', n > 0)}))
    bus.emit_signal(None, '/com/canonical/unity/launcherentry/gmine',
                    'com.canonical.Unity.LauncherEntry', 'Update', v)
for line in sys.stdin:
    try: emit(int(line.strip()))
    except ValueError: pass
"""
_BADGE_PROC = None


def set_badge(count: int) -> None:
    """Set/clear the gmine dock-icon count badge (Unity LauncherEntry), via a
    persistent helper so the badge survives (a transient emit gets cleared)."""
    global _BADGE_PROC
    if FAKE:
        return
    try:
        if _BADGE_PROC is None or _BADGE_PROC.poll() is not None:
            _BADGE_PROC = subprocess.Popen(
                ["/usr/bin/python3", "-c", _BADGE_HELPER, f"application://{DESKTOP_ID}"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        if _BADGE_PROC.stdin is not None:  # always: it is started with a pipe
            _BADGE_PROC.stdin.write(f"{count}\n")
            _BADGE_PROC.stdin.flush()
    except Exception:
        pass


async def file_diff(num: int, ps: int, path: str, base: int | None = None) -> list[tuple]:
    """Full-file diff entries: (kind, a_no, b_no, code). kind ∈ ctx/del/add/gap;
    gap = lines the server collapsed (shouldn't happen with context=ALL)."""
    if FAKE:
        return [
            ("ctx", 9, 9, "import os"),
            ("ctx", 10, 10, "def foo():"),
            ("del", 11, None, "    old line"),
            ("add", None, 11, "    new line"),
            ("ctx", 12, 12, "    return bar"),
            ("ctx", 13, 13, ""),
            ("ctx", 14, 14, "x = 1"),
        ]
    enc = urllib.parse.quote(path, safe="")
    q = f"changes/{num}/revisions/{ps}/files/{enc}/diff?context=ALL"
    if base is not None:  # diff against patchset <base> instead of the parent (interdiff)
        q += f"&base={base}"
    content = (await rest(q)).get("content", [])
    out: list[tuple] = []
    na = nb = 1
    for blk in content:
        if "a" in blk or "b" in blk:
            for ln in blk.get("a", []):
                out.append(("del", na, None, ln))
                na += 1
            for ln in blk.get("b", []):
                out.append(("add", None, nb, ln))
                nb += 1
        elif "ab" in blk:
            for ln in blk["ab"]:
                out.append(("ctx", na, nb, ln))
                na += 1
                nb += 1
        else:  # server-collapsed common lines
            n = blk.get("skip", 0)
            out.append(("gap", na, nb, n))
            na += n
            nb += n
    return out


def collapse_entries(entries: list, full: bool = False) -> tuple[list, list]:
    """Display lines [(kind, text)] + parallel (side, lineno) refs for highlighting.
    full=True shows the whole file; else CTX lines around each change + ⋮."""
    show = [False] * len(entries)
    for i, e in enumerate(entries):
        if e[0] in ("del", "add"):
            for j in range(max(0, i - CTX), min(len(entries), i + CTX + 1)):
                show[j] = True
        elif e[0] == "gap":
            show[i] = True
    lines: list = []
    refs: list = []
    hidden = 0

    def flush_hidden() -> None:
        """Close a collapsed run, saying how much it swallowed.

        A bare ⋮ is why a reviewer concluded an import was unused and said so on the
        change: the usage was 77 lines further down, outside the CTX window, and nothing
        on screen suggested there was more file — let alone which key shows it."""
        nonlocal hidden
        if hidden:
            lines.append(
                ("skip", f"⋮  {hidden} line{'s' if hidden != 1 else ''}  ·  f = full file")
            )
            refs.append(None)
            hidden = 0

    for i, (kind, a, b, code) in enumerate(entries):
        if kind == "gap":
            flush_hidden()
            n = code if isinstance(code, int) else 0
            lines.append(("skip", f"⋮  {n} line{'s' if n != 1 else ''} not sent by the server"))
            refs.append(None)
            continue
        if not full and not show[i]:
            hidden += 1
            continue
        flush_hidden()
        if kind == "del":
            lines.append(("del", f"-{a} {code}"))
            refs.append(("old", a))
        elif kind == "add":
            lines.append(("add", f"+{b} {code}"))
            refs.append(("new", b))
        else:
            lines.append(("ctx", f" {b} {code}"))
            refs.append(("new", b))
    flush_hidden()  # a file whose last change is followed by a long tail
    return lines, refs


def highlight_full(
    entries: list, path: str, keep: set | None = None
) -> tuple[dict[int, Text], dict[int, Text]]:
    """Highlight each side -> ({a_no: Text}, {b_no: Text}).
    keep=None lexes the whole file (full-file mode — state stays correct across
    collapsed regions); otherwise only the given (side, lineno) lines are lexed,
    which is what the collapsed diff actually shows (a handful of lines, not the
    whole 4000-line file — so it doesn't hog the GIL and block file navigation)."""
    # pass the code so the lexer can be disambiguated by content: many extensions
    # (.h/.hpp/.cc -> C/C++, .kt -> kotlin, …) don't resolve from the filename alone
    sample = "\n".join(e[3] for e in entries if e[0] != "gap" and len(e) > 3)
    try:
        lexer = Syntax.guess_lexer(path, code=sample or None)
    except Exception:
        lexer = "text"
    syn = Syntax("", lexer, theme=SYNTAX_THEME)

    def side(which: str, no_idx: int) -> dict:
        nos, codes = [], []
        for e in entries:
            if e[0] == "gap" or e[no_idx] is None:
                continue
            if which == "old" and e[0] == "add":
                continue
            if which == "new" and e[0] == "del":
                continue
            if keep is not None and (which, e[no_idx]) not in keep:
                continue
            nos.append(e[no_idx])
            codes.append(e[3])
        if not nos:
            return {}
        try:
            hl = syn.highlight("\n".join(codes)).split("\n")
            for t in hl:
                t.style = ""  # theme bg would fight our tints
                from rich.text import Span

                t.spans = [
                    Span(
                        sp.start,
                        sp.end,
                        Style(
                            color=sp.style.color,
                            bold=sp.style.bold,
                            italic=sp.style.italic,
                            underline=sp.style.underline,
                        )
                        if isinstance(sp.style, Style)
                        else sp.style,
                    )
                    for sp in t.spans
                ]
        except Exception:
            hl = [Text(c) for c in codes]
        return {n: (hl[j] if j < len(hl) else Text("")) for j, n in enumerate(nos)}

    return side("old", 1), side("new", 2)


_DIFF_GUTTER = re.compile(r"([ +-]\d+ )(.*)$")
_DIFF_TH = CFG.get("theme", {})
_ADD_BG = str(_DIFF_TH.get("add_bg", "#10311e"))  # subtle green/red line tints
_DEL_BG = str(_DIFF_TH.get("del_bg", "#311414"))
_ADD_WORD = str(_DIFF_TH.get("add_word", "#1f6b38"))  # brighter tints for changed words
_DEL_WORD = str(_DIFF_TH.get("del_word", "#6b1f1f"))


def word_ranges(a: str, b: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Char ranges that differ between two similar lines (token/word-level diff).
    Returns ([(s,e)…] in a, [(s,e)…] in b); empty if the lines are too dissimilar."""
    import difflib

    ta = re.findall(r"\w+|\s+|.", a)  # words, whitespace runs, or single symbols
    tb = re.findall(r"\w+|\s+|.", b)
    sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
    if sm.ratio() < 0.3:  # full rewrite -> emphasising everything is noise
        return [], []
    oa, p = [], 0
    for t in ta:
        oa.append(p)
        p += len(t)
    oa.append(p)
    ob, p = [], 0
    for t in tb:
        ob.append(p)
        p += len(t)
    ob.append(p)
    da, db = [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if i2 > i1:
            da.append((oa[i1], oa[i2]))
        if j2 > j1:
            db.append((ob[j1], ob[j2]))
    return da, db


SYNTAX_THEME = str(_UI.get("syntax_theme", "monokai"))


def assemble_diff_line(ln: tuple, code_hl: Text | None) -> Text:
    """One diff line: colored gutter + pre-highlighted code + add/del bg tint."""
    kind, text = ln
    if kind == "skip":
        return Text(text, style="dim")
    m = _DIFF_GUTTER.match(text)
    if not m:
        return Text(text, style={"add": "green", "del": "red"}.get(kind, ""))
    gutter, code = m.group(1), m.group(2)
    line = Text(gutter, style={"add": "green", "del": "red", "ctx": "grey50"}.get(kind, ""))
    if code:
        line.append_text(code_hl.copy() if code_hl is not None else Text(code))
    bg = {"add": _ADD_BG, "del": _DEL_BG}.get(kind)
    if bg:
        line.stylize(f"on {bg}")
    return line


def side_by_side(lines: list) -> list:
    """Convert unified [(kind,text)] to rows of (left, right) for a split view.
    left = old (del/ctx/skip), right = new (add/ctx/skip); changes are zipped."""
    from itertools import zip_longest

    rows: list = []
    dels: list = []
    adds: list = []

    def flush() -> None:
        rows.extend(zip_longest(dels, adds))
        dels.clear()
        adds.clear()

    for ln in lines:
        if ln[0] == "del":
            dels.append(ln)  # keep the original tuples: the highlight map
        elif ln[0] == "add":  # is keyed by their identity
            adds.append(ln)
        else:  # ctx / skip appear on both sides
            flush()
            rows.append((ln, ln))
    flush()
    return rows


def gerrit_url(num: int) -> str:
    return remote().change_url(num)


def changed_files(change: dict) -> list[dict]:
    return [
        f for f in change.get("currentPatchSet", {}).get("files", []) if f["file"] != "/COMMIT_MSG"
    ]


async def rest_file_list(num: int, target: int, base: int | None = None) -> list[str]:
    """Changed file paths for revision <target> (optionally vs patchset <base>)."""
    q = f"changes/{num}/revisions/{target}/files"
    if base is not None:
        q += f"?base={base}"
    data = await rest(q)
    return sorted(p for p in data if p not in ("/COMMIT_MSG", "/MERGE_LIST"))


def order_chains(changes: list[dict], hidden: set[int] | None = None) -> list[dict]:
    """Order changes so each relation chain forms one contiguous block, tip first, and
    tag every change with a box-drawing connector in `_chain`:

        ┌  the block's tip                │  stacked on the row below
        ├  branches off the base below    └  the block's base
        ' ' standalone                    ┆  stacked on an open parent outside this
                                             view (set further down, see annotate_open_deps)

    The layout comes from the topology alone, so it does NOT depend on the order Gerrit
    returned the changes in. That used to matter a lot: the old walk went tip-by-tip and
    claimed nodes into a shared `seen` set, so on a fork (two changes on one base)
    whichever tip was walked first took the base and the other rendered as a lone
    standalone dumped at the end of the list. Gerrit orders by last update, so which tip
    won — and which rows inherited the chain's gated State chip — flipped on every CI
    vote, comment or rebase, with the topology completely unchanged.

    Blocks keep the list's newest-first feel: each sits where its earliest member
    appeared in `changes`.

    `hidden` holds the numbers this view fetched but does not draw — the snoozed rows.
    Their neighbours must still be marked as part of a chain, see the dashed-connector
    block at the end.

    Also tags each change a gated submit would carry along with `_chain_gate` =
    (state, head_number); see effective_gate. Such a submit rebases and submits its
    change's ANCESTORS, so the gate propagates down the parent links only — never
    sideways onto a fork sibling, which that run does not touch."""
    bynum = {c["number"]: c for c in changes}
    pos = {c["number"]: i for i, c in enumerate(changes)}
    parent: dict[int, int | None] = {}
    for c in changes:
        deps = [d["number"] for d in c.get("dependsOn", []) if d["number"] in bynum]
        parent[c["number"]] = deps[0] if deps else None
    # Gerrit shouldn't hand us a dependency cycle, but one would hang the walk below —
    # cut a cycle member's parent link so it is simply treated as its own base.
    for n in list(parent):
        m, hops = parent.get(n), 0
        while m is not None and hops <= len(parent):
            if m == n:
                parent[n] = None
                break
            m, hops = parent.get(m), hops + 1
    kids: dict[int, list[int]] = {}
    for n, p in parent.items():
        if p is not None:
            kids.setdefault(p, []).append(n)

    depth: dict[int, int] = {}

    def sub_depth(n: int) -> int:
        if n not in depth:
            depth[n] = 1 + max((sub_depth(k) for k in kids.get(n, ())), default=0)
        return depth[n]

    forks: set[int] = set()

    def emit(n: int) -> list[int]:
        """`n`'s subtree, descendants first so every change sits above its base. The
        deepest child continues the main line; the rest are fork siblings, emitted
        directly above the base they share (deterministic: depth, then number)."""
        rows: list[int] = []
        for i, k in enumerate(sorted(kids.get(n, ()), key=lambda k: (-sub_depth(k), k))):
            sub = emit(k)
            if i:  # not the main line: k branches off n
                forks.add(sub[-1])  # emit() puts k itself last
            rows += sub
        rows.append(n)
        return rows

    blocks = [emit(n) for n, p in parent.items() if p is None]
    blocks.sort(key=lambda rows: min(pos[m] for m in rows))
    ordered, seen = [], set()
    for rows in blocks:
        last = len(rows) - 1
        for i, num in enumerate(rows):
            c = bynum[num]
            c["_chain"] = (
                " "
                if last == 0
                else "┌"
                if i == 0
                else "└"
                if i == last
                else "├"
                if num in forks
                else "│"
            )
            c["_chain_gate"] = None
            seen.add(num)
            ordered.append(c)
    for c in changes:  # safety net: nothing should be unreachable, but never drop a row
        if c["number"] not in seen:
            c["_chain"] = " "
            c["_chain_gate"] = None
            ordered.append(c)
    for c in changes:  # a gated run carries its change's ancestors, so stamp those
        gate = chain_gate(c)
        if not gate:
            continue
        m = parent.get(c["number"])
        while m is not None:
            have = (bynum[m].get("_chain_gate") or (None, None))[0]
            if _GATE_RANK.get(gate[0], 0) > _GATE_RANK.get(have, 0):
                bynum[m]["_chain_gate"] = gate
            m = parent.get(m)
    # A change can sit on a base that isn't in this view — e.g. the Review tab
    # shows only changes you review, so a change stacked on an open parent you
    # don't review looks standalone. Flag those with a dashed connector. Only
    # OPEN off-view parents count (`_open_deps`, resolved by annotate_open_deps);
    # a change rebased onto a since-merged base is on master, not a live chain.
    #
    # A snoozed member is the same situation from the other end: the data is here,
    # we just don't draw the row, so its neighbours end up looking standalone. They
    # dash too — and in BOTH directions (dependsOn and neededBy), because a hidden
    # member is a change we already hold, status included, so "is it still open" is
    # free to answer either way. `_open_deps` stays parents-only: answering it for
    # children would cost a query per reload, and gmine does not spend one on a
    # connector.
    hidden = hidden or set()
    for c in ordered:
        if c.get("_chain", " ") != " ":
            continue
        if c.get("_open_deps") or hidden.intersection(_chain_links(c)):
            c["_chain"] = "┆"
    return ordered


def chain_blocks(ordered: list[dict]) -> list[list[dict]]:
    """Split an order_chains() result back into its contiguous chain blocks.

    Every block ends on its base — '└' for a real chain, or the single ' '/'┆' row of a
    standalone — so that is the boundary. Used to move a whole chain as one unit."""
    blocks: list[list[dict]] = []
    cur: list[dict] = []
    for c in ordered:
        cur.append(c)
        if c.get("_chain", " ") in (" ", "┆", "└"):
            blocks.append(cur)
            cur = []
    if cur:  # unterminated (shouldn't happen) — don't drop rows
        blocks.append(cur)
    return blocks


def offview_parents(changes: list[dict]) -> set:
    """The dependsOn parents that are not themselves in `changes` — the numbers whose
    status decides whether this view draws a dashed ┆ up to them."""
    inview = {c["number"] for c in changes}
    return {
        d["number"]
        for c in changes
        for d in c.get("dependsOn", [])
        if d.get("number") not in inview
    }


async def open_status(nums: set) -> set:
    """Of `nums`, the ones that are still OPEN. One light REST call.

    Deliberately NOT gerrit_query: this needs exactly one field per change, and the ssh
    query is the heaviest call gmine makes — `--files --commit-message --comments
    --all-reviewers` all come back with it. net.log settles the cost argument: through a
    bad Gerrit minute those ssh queries took 19–28 s each while every REST call in the
    same seconds stayed under 1.2 s. A bare `changes/?q=` with no `o=` options answers
    this. A hiccup returns the empty set, which simply means no dashes this reload."""
    if FAKE or not nums:
        return set()
    q = " OR ".join(f"change:{n}" for n in sorted(nums))
    try:
        data = await rest(f"changes/?q={urllib.parse.quote(q)}&n=200")
    except Exception:
        return set()
    return {c["_number"] for c in data if c.get("status") not in ("MERGED", "ABANDONED")}


def apply_open_deps(changes: list[dict], open_off: set) -> bool:
    """Set each change's `_open_deps` from an already-resolved open set. Returns whether
    anything actually changed, so a caller can skip a re-render that would show the same
    rows. Merged/abandoned parents are dropped, so a change stacked on a landed base does
    not look like a live chain."""
    moved = False
    for c in changes:
        was = c.get("_open_deps") or []
        now = [d["number"] for d in c.get("dependsOn", []) if d.get("number") in open_off]
        if now != was:
            moved = True
        c["_open_deps"] = now
    return moved


async def annotate_open_deps(changes: list[dict]) -> None:
    """Resolve and apply `_open_deps` for ONE view (the single-view paths: opening a lazy
    tab, "load more"). The reload path does not use this — it collects every view's
    off-view parents and resolves them all in a single open_status() call instead of one
    per view, and does it *after* the rows have rendered rather than in front of them."""
    for c in changes:
        c["_open_deps"] = []
    if FAKE:
        return
    off = offview_parents(changes)
    if off:
        apply_open_deps(changes, await open_status(off))


# A release branch carries only cherry-picked work: a fix lands on master first and is
# backported down with `werk cherry-pick`, which keeps the commit message — and with it
# the Change-Id — verbatim. That preserved Change-Id is the whole linking mechanism here:
# same `id` on a lower branch = the same fix, and both halves (`id`, `branch`) are already
# in every `gerrit query` result, so marking and following a backport costs no request.
VERSION_BRANCH = re.compile(r"\d+(?:\.\d+)+")


@functools.cache  # called once per row PAIR while marking a family
def branch_rank(branch: str) -> tuple:
    """Sort key ranking branches by how close they are to where work is introduced:
    master above every release branch, newer releases above older ones, everything else
    (sandbox/*, feature branches) below the lot. MERGE_BRANCHES[0] is the edition branch
    under development — read at call time, it is defined further down the file."""
    if branch == "master" or branch == MERGE_BRANCHES[0]:
        return (2,)
    if VERSION_BRANCH.fullmatch(branch):
        return (1, *(int(part) for part in branch.split(".")))
    return (0,)


def backports_in(ch: dict, pool: list[dict]) -> list[dict]:
    """The cherry-picks of `ch` that are loaded in `pool`: the same work (see same_work)
    on a lower branch. The other half of family_origin — what puts ↴n on the change a 🍒
    points back to."""
    mine = branch_rank(ch.get("branch") or "")
    return [
        c
        for c in pool
        if c.get("number") != ch.get("number")
        and same_work(ch, c)
        and branch_rank(c.get("branch") or "") < mine
    ]


SANDBOX_TOPIC = re.compile(r"^sandbox/(?P<user>[^/]+)/(?P<base>[^/]+)/(?P<slug>.+)$")


def topic_key(ch: dict) -> tuple | None:
    """`(user, slug)` of a `gw` sandbox topic — the task, with the edition dropped."""
    m = SANDBOX_TOPIC.match(ch.get("topic") or "")
    return (m["user"], m["slug"]) if m else None


def same_work(a: dict, b: dict) -> bool:
    """Whether two changes are the same fix on different branches.

    The Change-Id is the exact tie: `werk cherry-pick` keeps the commit message, so a
    clean pick carries the original's. A pick that had to be ADAPTED does not — rewriting
    it for the older edition means a new commit and a new Change-Id ("Smaller than on
    master: 2.5.0 has neither the services page nor the teleported header widgets"), and
    on that evidence alone gmine cannot tell it from work invented on 2.5.0.

    `gw` names the branch `sandbox/<user>/<base>/<slug>` and `git gpr` pushes that as the
    topic, so the slug names the task and the base names the edition. Same user, same
    slug, different branch is therefore the same work — which is what catches the adapted
    picks the Change-Id misses. Both halves are already in the list query.
    """
    if a.get("id") and a.get("id") == b.get("id"):
        return True
    ka = topic_key(a)
    return ka is not None and ka == topic_key(b)


def family_origin(ch: dict, pool: list[dict]) -> dict | None:
    """The change `ch` was cherry-picked from, looked up in `pool` (every loaded row):
    the same work (see same_work) on the highest branch above this one. None when no
    relative is loaded, which is when following the link costs a query."""
    mine = branch_rank(ch.get("branch") or "")
    kin = [
        c
        for c in pool
        if c.get("number") != ch.get("number")
        and same_work(ch, c)
        and branch_rank(c.get("branch") or "") > mine
    ]
    return max(kin, key=lambda c: branch_rank(c.get("branch") or ""), default=None)


def my_label_vote(change: dict, me: str | None, label: str) -> int:
    """Your own vote on `label` on the current patchset, 0 if you haven't voted."""
    for a in change.get("currentPatchSet", {}).get("approvals", []):
        if a.get("type") == label and (a.get("by") or {}).get("username") == me:
            try:
                return int(a.get("value", 0))
            except (TypeError, ValueError):
                return 0
    return 0


def original_is_done(orig: dict, bynum: dict | None = None) -> bool:
    """Whether the change a pick came from is in, or on its way in: merged, or a gated
    submit already in flight. A gated run can still go red, and then the pick keeps a +2
    for an original that never landed — that is the trade for catching the family early,
    and it is why the offer names the state it saw.

    With `bynum` (every loaded row) a chain counts as a whole: the gated submit comment
    sits on the TIP only, and Gerrit's submit takes every ancestor along. Looking at the
    original alone, the parent of a gating tip read as "still in review", so a backported
    chain got the offer for its top pick only and the picks below it were left to vote by
    hand. The walk goes up `neededBy`, which rides the list query — free."""
    seen, todo = set(), [orig]
    while todo:
        c = todo.pop()
        if c.get("status") == "MERGED" or gated_run_state(c) in ("pending", "run"):
            return True
        seen.add(c.get("number"))
        if bynum is None:  # the original alone
            continue
        for d in c.get("neededBy") or ():
            kid = bynum.get(d.get("number"))
            if kid is not None and kid.get("number") not in seen:
                todo.append(kid)
    return False


def pending_backport_votes(pool: list[dict], me: str | None) -> list[tuple[dict, dict]]:
    """(pick, original) for each of your open cherry-picks whose original is in or on its
    way in, and that you have not voted on yet. The review happened on the original;
    re-reviewing per edition is a formality that leaves backports sitting for days.

    Deliberately **Change-Id only** — not same_work(). The topic tie is TASK-level: two
    changes on one sandbox branch share a slug, so it would pair a pick with a sibling
    that was never its original. That is good enough to draw a 🍒 beside and nowhere near
    good enough to cast a +2 with.
    """
    out, bynum = [], {c.get("number"): c for c in pool}
    for ch in pool:
        cid = ch.get("id")
        if not cid or ch.get("wip") or ch.get("status") not in (None, "NEW"):
            continue
        if not me or ch.get("owner", {}).get("username") != me:
            continue
        if my_label_vote(ch, me, "Code-Review") >= 2:
            continue
        rank = branch_rank(ch.get("branch") or "")
        kin = [
            c
            for c in pool
            if c.get("id") == cid
            and c.get("number") != ch.get("number")
            and branch_rank(c.get("branch") or "") > rank
        ]
        orig = max(kin, key=lambda c: branch_rank(c.get("branch") or ""), default=None)
        if orig is not None and original_is_done(orig, bynum):
            out.append((ch, orig))
    return out


def human_reviewers(change: dict, ccs: Iterable[str] = ()) -> list[dict]:
    """The people actually on the hook to review: everyone on the change except its own
    owner, the CI bot, and the CCs — a CC is kept informed, it does not vote."""
    owner_u = change.get("owner", {}).get("username")
    out = []
    for r in change.get("allReviewers", []):
        key = r.get("username") or r.get("name")
        if not key or key in (owner_u, CI_BOT):
            continue
        if r.get("username") in ccs or r.get("name") in ccs:
            continue
        out.append(r)
    return out


def needs_reviewer(ch: dict, ex: dict, me: str | None, pool: list[dict]) -> bool:
    """👤 — your own open change with nobody to review it and nothing that explains why.

    The three exemptions are the three reasons an empty reviewer list is fine:

    * **not yours** — staffing someone else's change is their job, and Review/CC are
      full of changes that are not yours;
    * **WIP** — you are not done, so nobody is waiting on you to pick a name;
    * **a 🍒** — the original carried the review, and asking for a second one on the
      pick is how a backport chain collects three redundant +2s.

    Free: `allReviewers` rides the list query, the CC list and the WIP state ride the
    extras call every view already makes.
    """
    if not me or ch.get("owner", {}).get("username") != me:
        return False
    if ch.get("status") not in (None, "NEW"):
        return False
    if ex.get("state") == "WIP":
        return False
    if human_reviewers(ch, ex.get("ccs", ()) or ()):
        return False
    return family_origin(ch, pool) is None


def _chain_links(c: dict) -> list[int]:
    """A change's directly-linked chain neighbours: parents (dependsOn) + children
    (neededBy). Both are returned by `gerrit query --dependencies`."""
    return [
        d["number"]
        for d in (list(c.get("dependsOn", [])) + list(c.get("neededBy", [])))
        if d.get("number") is not None
    ]


def chain_component(anchor: int, by_num: dict[int, dict]) -> set[int]:
    """Numbers reachable from `anchor` through dependsOn/neededBy edges, staying
    within the loaded set `by_num` (both directions). This is the on-screen relation
    chain a change belongs to — used to find what to expand or collapse."""
    seen: set[int] = set()
    stack = [anchor]
    while stack:
        m = stack.pop()
        if m in seen or m not in by_num:
            continue
        seen.add(m)
        for k in _chain_links(by_num[m]):
            if k in by_num and k not in seen:
                stack.append(k)
    return seen


async def expand_chain_members(
    seeds: list[dict], query_fn: Callable[[str], Awaitable[list[dict]]], cap: int = 40
) -> dict[int, dict]:
    """Transitively fetch the OPEN chain members linked to `seeds` (via dependsOn /
    neededBy, both directions) that aren't already among the seeds. `query_fn` is
    gerrit_query (or a stub in tests). Returns {number: change} of the newly found
    OPEN off-seed members, each tagged `_foreign=True`, bounded by `cap`. Merged /
    abandoned members are traversed through (so the chain stays connected) but never
    returned — a stack on a landed base isn't a live off-view member."""
    known = {c["number"] for c in seeds}
    fetched: dict[int, dict] = {}
    frontier = {k for c in seeds for k in _chain_links(c) if k not in known}
    while frontier and len(fetched) < cap:
        rows = await query_fn(" OR ".join(f"change:{x}" for x in sorted(frontier)))
        nxt: set[int] = set()
        for r in rows:
            num = r.get("number")
            if num is None or num in known:
                continue
            known.add(num)
            if r.get("status") in ("MERGED", "ABANDONED"):
                continue  # traverse-through only, don't reveal
            fetched[num] = {**r, "_foreign": True}
            nxt.update(k for k in _chain_links(r) if k not in known)
        frontier = nxt
    return fetched


async def fetch_comments(num: int, drafts: bool = True) -> dict[str, list]:
    """{file_path: [comment]} merging published comments and my drafts; each
    comment gets is_draft. Comments carry id, line, message, author, unresolved,
    in_reply_to, updated.

    `drafts=False` skips the second request — for callers that already know from
    NET.changes_with_drafts() that this change holds none of mine."""
    if FAKE:
        import copy

        return copy.deepcopy(_FAKE_COMMENTS)
    out: dict[str, list] = {}
    try:
        for path, items in (await rest(f"changes/{num}/comments")).items():
            out.setdefault(path, []).extend({**c, "is_draft": False} for c in items)
    except Exception:
        pass
    if not drafts:
        return out
    try:
        for path, items in (await rest(f"changes/{num}/drafts")).items():
            out.setdefault(path, []).extend({**c, "is_draft": True} for c in items)
    except Exception:
        pass
    return out


PATCHSET_LEVEL = "/PATCHSET_LEVEL"  # Gerrit magic path: change/patchset-level comments


def file_label(f: str) -> str:
    return {"/COMMIT_MSG": "Commit message", PATCHSET_LEVEL: "Patchset comments"}.get(f, f)


def build_threads(by_file: dict[str, list]) -> dict[str, list]:
    """Group each file's comments into threads (root + replies via in_reply_to),
    oldest-first within a thread, ordered by line. Returns {path: [[comment,…]]}."""
    result: dict[str, list] = {}
    for path, items in by_file.items():
        ids = {c["id"] for c in items}
        children: dict = {}
        for c in items:
            children.setdefault(c.get("in_reply_to"), []).append(c)

        def collect(c: dict, children: dict[str, list[dict]] = children) -> list[dict]:
            chain = [c]
            for ch in sorted(children.get(c["id"], []), key=lambda x: x.get("updated", "")):
                chain.extend(collect(ch, children))
            return chain

        roots = [c for c in items if not c.get("in_reply_to") or c["in_reply_to"] not in ids]
        result[path] = [collect(r) for r in sorted(roots, key=lambda x: x.get("line", 0))]
    return result


def thread_unresolved(thread: list) -> bool:
    """A thread is unresolved if its most recent comment is unresolved."""
    return bool(thread[-1].get("unresolved", False)) if thread else False


JIRA = str(CFG.get("jira_url", "https://jira.lan.tribe29.com/browse/"))
WERK = str(CFG.get("werk_url", "https://checkmk.com/werk/"))
CRASH = str(CFG.get("crash_url", "https://crash.checkmk.com/gui/crashreportgroupview/show/"))
TICKET = str(CFG.get("ticket_pattern", r"(?:CMK|SUP)-\d+"))
TICKET_RE = re.compile(rf"\b{TICKET}\b")
# 'Crash-Group-ID: 4644' commit trailer -> the crash server's group view. Only the id
# becomes the link (the trailer key stays plain text), hence the inner `cgid` group.
_CRASH_KEY = r"(?i:Crash-Group-ID)"
CRASH_RE = re.compile(rf"{_CRASH_KEY}\s*:\s*(\d+)\b")
_LINK = re.compile(
    "|".join(
        p
        for p in (
            rf"(?P<ticket>\b{TICKET}\b)",
            r"(?P<werk>\b[Ww]erk\s*#?\d{4,6}\b)" if WERK else "",
            rf"(?P<crash>{_CRASH_KEY}\s*:\s*(?P<cgid>\d+)\b)" if CRASH else "",
        )
        if p
    )
)


def _ref(m: re.Match) -> tuple[str, str, str]:
    """Split one _LINK match into (plain prefix, link text, url).

    The link text is always a suffix of the match — for the crash trailer only the
    group id links, so `Crash-Group-ID: ` comes back as the un-linked prefix."""
    g = m.groupdict()
    if g.get("cgid"):
        return m.group(0)[: m.start("cgid") - m.start()], g["cgid"], f"{CRASH}{g['cgid']}"
    if g.get("ticket"):  # CMK-/SUP- ticket
        return "", g["ticket"], f"{JIRA}{g['ticket']}"
    tok = m.group(0)  # Werk #NNNN
    number = re.search(r"[0-9]+", tok)
    return "", tok, f"{WERK}{number.group(0) if number else tok}"


def linkify(s: str) -> Text:
    """Make CMK-/SUP- tickets (-> Jira), 'Werk #NNNN' (-> checkmk.com/werk) and the
    Crash-Group-ID trailer (-> crash server) clickable via a Textual @click action
    (terminal-independent)."""
    t = Text()
    i = 0
    lead = re.match(r"\d{4,6}\b", s)  # bare werk id at the very start of the subject
    if lead:
        wid = lead.group(0)
        t.append(
            wid,
            Style(color="cyan", underline=True, meta={"@click": f"app.open_url('{WERK}{wid}')"}),
        )
        i = lead.end()
    for m in _LINK.finditer(s, i):
        pre, tok, url = _ref(m)
        t.append(s[i : m.start()] + pre)
        t.append(
            tok, Style(color="cyan", underline=True, meta={"@click": f"app.open_url('{url}')"})
        )
        i = m.end()
    t.append(s[i:])
    return t


def copy_options(change: dict) -> list:
    """Clipboard menu entries for a change: (label, value) pairs.

    Shared by the list view and the diff view so `y` offers the same commit hash and
    links on both screens."""
    opts: list = []
    rev = change.get("currentPatchSet", {}).get("revision")
    if rev:
        opts.append(("Commit hash", rev))
    opts.append(("Gerrit link", gerrit_url(change["number"])))
    msg = change.get("commitMessage") or change.get("subject", "")
    seen: set = set()
    for mt in TICKET_RE.finditer(msg):
        tk = mt.group(0)
        if tk not in seen:
            seen.add(tk)
            opts.append((f"Jira link · {tk}", JIRA + tk))
    if WERK:  # werk link(s): leading id + any "Werk #NNNN"
        werks = []
        lead = re.match(r"(\d{4,6})\b", msg)
        if lead:
            werks.append(lead.group(1))
        for mt in re.finditer(r"[Ww]erk\s*#?(\d{4,6})\b", msg):
            werks.append(mt.group(1))
        for w in dict.fromkeys(werks):  # dedupe, keep order
            opts.append((f"Werk link · {w}", WERK + w))
    if CRASH:  # crash group(s) from the Crash-Group-ID trailer
        for gid in dict.fromkeys(m.group(1) for m in CRASH_RE.finditer(msg)):
            opts.append((f"Crash group link · {gid}", CRASH + gid))
    jobs = ci_jobs(change)
    for job, info in jobs.items():
        opts.append((f"CI link · {job} ({info['state']})", info["url"]))
    cu = gated_cascade_url(change)  # cascade may live on an older patchset (post-rebase)
    if cu and not any(GATED_JOB_MATCH in job for job in jobs):
        opts.append((f"CI link · medium-chain ({gated_cascade_state(change)})", cu))
    return opts


def commit_md_source(msg: str) -> str:
    """Commit message with CMK-/SUP- tickets, Werk #NNNN and the Crash-Group-ID trailer
    turned into markdown links.
    Single line breaks become markdown hard breaks (trailing 2 spaces) so the commit's
    own wrapping is preserved — otherwise trailers (Change-Id, ticket refs) collapse
    onto one line."""

    def repl(m: re.Match[str]) -> str:
        pre, tok, url = _ref(m)
        return f"{pre}[{tok}]({url})"

    linked = _LINK.sub(repl, msg or "")
    if WERK:  # Checkmk convention: the subject starts with the bare werk id
        linked = re.sub(
            r"^(\d{4,6})\b", lambda m: f"[{m.group(1)}]({WERK}{m.group(1)})", linked, count=1
        )
    return "\n".join(ln if not ln.strip() else ln + "  " for ln in linked.split("\n"))


# ------------------------------------------------------------- Jira: moving tickets
# The one place gmine writes to a system other than Gerrit. Everything else Jira-side
# is a link ([J], linkify, the copy menu); this moves the ticket a submitted change
# names — always behind a per-ticket modal, never unattended.
#
# The REST base is derived from `jira_url` (the browse link) so one config key keeps
# describing the instance. Auth is the personal access token the login shell exports
# as JIRA_PAT; a launcher started outside that shell has no environment, hence
# `jira_token_cmd` as a fallback.
JIRA_CLOSE = bool(CFG.get("jira_close", False))
JIRA_API = str(CFG.get("jira_api_url", "")).rstrip("/") or re.sub(r"/browse/?$", "", JIRA)
# ticket_pattern also matches SUP- (customer support, owned by the supporter) and
# ACC-/CDP-; a merged dev change is not what closes those, so closing is opt-in per
# project prefix and defaults to CMK alone.
JIRA_CLOSE_PROJECTS = [str(x).upper() for x in CFG.get("jira_close_projects", ["CMK"])]
JIRA_CLOSE_STATUS = str(CFG.get("jira_close_status", "Closed"))
JIRA_CLOSE_RESOLUTION = str(CFG.get("jira_close_resolution", "Done"))
# The second offer next to closing: a change that is merged but still wants QA is moved
# here rather than resolved. No resolution is sent with it — the ticket stays open.
JIRA_ACCEPT_STATUS = str(CFG.get("jira_accept_status", "In Acceptance"))
# The comment that move posts. Same {url}/{num}/{subject} placeholders as
# jira_close_comment, plus {reporter}: the Jira mention of whoever filed the ticket
# ([~name] — Jira Server wiki markup), so the person who asked for it is told it is
# ready to try. In Acceptance means "merged, please verify", and the daily build is
# what that verification runs against, hence the wording.
JIRA_ACCEPT_COMMENT = str(
    CFG.get(
        "jira_accept_comment",
        "{reporter} this can be tested with the next daily build.\n\n"
        "Submitted in Gerrit: {url}\n{subject}",
    )
)
JIRA_CLOSE_COMMENT = str(CFG.get("jira_close_comment", "Submitted in Gerrit: {url}\n{subject}"))
JIRA_TOKEN_CMD = str(CFG.get("jira_token_cmd", ""))


def jira_tickets(msg: str) -> list[str]:
    """Closable ticket ids in a commit message, in order, deduped — the ones whose
    prefix is in jira_close_projects."""
    out: list[str] = []
    for m in TICKET_RE.finditer(msg or ""):
        tk = m.group(0).upper()
        if tk.split("-")[0] in JIRA_CLOSE_PROJECTS and tk not in out:
            out.append(tk)
    return out


def jira_comment(num: int, subject: str, template: str = "", reporter: str = "") -> str:
    """The comment left on the ticket. Placeholders are substituted by hand rather
    than with str.format: a commit subject containing braces would blow format up.

    `{reporter}` becomes a `[~name]` mention, or nothing at all when the ticket has no
    reporter — the trailing space goes with it, so the sentence still reads right."""
    mention = f"[~{reporter}]" if reporter else ""
    out = (
        (template or JIRA_CLOSE_COMMENT)
        .replace("{url}", gerrit_url(num))
        .replace("{num}", str(num))
        .replace("{subject}", subject or "")
    )
    return (
        out.replace("{reporter}", mention)
        if mention
        else out.replace("{reporter} ", "").replace("{reporter}", "")
    )


def jira_move_plan(action: str) -> tuple[str, str, str]:
    """(target status, resolution, comment template) for one answer of the modal.

    Pure, and the single place the two moves differ: In Acceptance carries no
    resolution (the ticket is not finished by it) and posts the comment that pings the
    reporter, while anything else is the plain resolve."""
    if action == "accept":
        return JIRA_ACCEPT_STATUS, "", JIRA_ACCEPT_COMMENT
    return JIRA_CLOSE_STATUS, JIRA_CLOSE_RESOLUTION, JIRA_CLOSE_COMMENT


async def jira_status(key: str) -> tuple[str, str, str]:
    """(status name, summary, reporter username) of one ticket — what the modal shows,
    how an already-closed ticket is skipped instead of asked about, and who the
    In-Acceptance comment mentions.

    The reporter rides along on the GET the modal already makes, so mentioning them
    costs no extra request. `name` is the Jira Server username `[~…]` wants; `key` is
    its older spelling, kept as the fallback."""

    status = await (await NET.jira()).status(key)
    return status.status, status.summary, status.reporter


async def jira_transition_issue(
    key: str, comment: str, status: str = "", resolution: str = ""
) -> None:
    """Move one ticket to `status` (default: jira_close_status), carrying the comment on
    the same transition (one request, and no half-done state where the comment lands but
    the transition doesn't).

    The transition is looked up by target status, never by id: ids are workflow-local
    (41 here) and would silently mean something else under another issue type's
    workflow. `resolution` is mandatory on Checkmk's close transition, so it is sent
    whenever the caller wants one *and* the transition declares the field — the
    In-Acceptance move passes none, since the ticket is not resolved by it."""
    target = status or JIRA_CLOSE_STATUS

    async def move() -> None:
        jira = await NET.jira()
        await jira.transition_to(key, target, comment=comment, resolution=resolution)

    try:
        await move()
    except LookupError:
        raise RuntimeError(f"no transition to '{target}' from its current status") from None


class ClickableMarkdown:
    """Rich Markdown whose links are also clickable inside the Textual app: it re-emits
    Markdown's segments, adding a Textual @click action to any segment carrying a link
    href. Markdown links normally rely on terminal OSC-8, which the app's mouse capture
    swallows; the @click meta makes them clickable with a plain click, terminal-independent
    — while keeping full markdown rendering."""

    def __init__(self, markup: str) -> None:
        self._md = Markdown(markup or "")

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> Iterator[Segment]:
        for seg in console.render(self._md, options):
            st = seg.style
            if st is not None and st.link:
                st = st + Style(meta={"@click": f"app.open_url({st.link!r})"})
                yield Segment(seg.text, st, seg.control)
            else:
                yield seg


_MENTION = re.compile(r"(?<![\w.`])@([\w.-]+@[\w.-]+\.\w+|[\w.-]+)")


def mention_md(msg: str) -> str:
    """Wrap @mentions in inline-code so they render highlighted in Markdown."""
    return _MENTION.sub(lambda m: f"`@{m.group(1)}`", msg or "")


# Rich Markdown only sets a clickable link style on explicit [text](url) syntax, NOT on
# bare URLs — but Gerrit comments almost always paste bare URLs. Wrapping them in <…>
# (CommonMark autolinks) makes Markdown render them as links, which ClickableMarkdown then
# makes clickable. The alternation protects code spans, existing links and existing
# autolinks so we never double-wrap or rewrite inside code. Note: a bare URL stops at the
# first ')' so a parenthesised "(see https://x)" doesn't swallow the closing paren —
# the rare URL that itself contains ')' is the trade-off, but Gerrit/crash URLs don't.
_LINKIFY = re.compile(
    r"(?P<fence>```.*?```|~~~.*?~~~)"  # fenced code block
    r"|(?P<code>`[^`]*`)"  # inline code span
    r"|(?P<auto><[^>\s]+>)"  # already an autolink / tag
    r"|(?P<mdlink>\]\([^)]*\))"  # target of an existing [text](url) link
    r"|(?P<url>https?://[^\s<>)\]}\"'`]+)",  # bare URL to wrap
    re.DOTALL,
)


def linkify_md(msg: str) -> str:
    """Wrap bare http(s) URLs in <…> so Markdown renders them as clickable links."""

    def repl(m: re.Match) -> str:
        if m.lastgroup != "url":
            return m.group(0)  # protected span — leave untouched
        url, trail = m.group("url"), ""
        while url and url[-1] in ".,;:!?":  # don't eat sentence punctuation
            url, trail = url[:-1], url[-1] + trail
        return f"<{url}>{trail}"

    return _LINKIFY.sub(repl, msg or "")


# --------------------------------------------------------------------------- widgets


def ell(s: str, n: int = 10) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def age_cell(ch: dict) -> Text:
    """Relative time since last update, reddening as it gets stale."""
    ts = ch.get("lastUpdated")
    if not ts:
        return Text("")
    d = max(0, int(time.time()) - int(ts))
    if d < 3600:
        s = f"{d // 60}m"
    elif d < 86400:
        s = f"{d // 3600}h"
    else:
        s = f"{d // 86400}d"
    style = (
        "dim"
        if d < 86400
        else ""
        if d < AGE_YELLOW * 86400
        else "yellow"
        if d < AGE_RED * 86400
        else "red"
    )
    return Text(s, style=style, justify="right")


def short_topic(topic: str) -> str:
    # sandbox/<user>/<base-branch>/<name> -> <name> (user+branch already shown)
    return re.sub(r"^sandbox/[^/]+/[^/]+/", "", topic or "")


# Chip backgrounds indexed by alt = (row_index % 2): even rows (0,2,..) get a
# subtly darker shade to match Textual's zebra (it darkens even rows); odd rows
# keep the base color. Kept gentle so the stripe is "a bit less".
_TH = CFG.get("theme", {})


def _chip(key: str, default: tuple) -> tuple:
    v = _TH.get(key)
    if isinstance(v, list) and len(v) == 2:
        return (str(v[0]), str(v[1]))
    if isinstance(v, str):
        return (v, v)
    return default


CHIP_POS = _chip("chip_pos", ("#1aa01a", "green"))
CHIP_NEG = _chip("chip_neg", ("#790000", "red"))
CHIP_ZERO = _chip("chip_zero", ("#3f3f3f", "grey37"))
CHIP_WIP = _chip("chip_wip", ("#797900", "yellow"))
CHIP_GATE = _chip("chip_gate", ("#1a95a5", "cyan"))  # ready but waiting on a medium-chain run


def vote_cell(val: int, alt: bool = False) -> Text:
    inner = "0" if val == 0 else f"{val:+d}"
    txt = f" {inner:>2} "
    if val > 0:
        return Text(txt, style=f"black on {CHIP_POS[alt]}")
    if val < 0:
        return Text(txt, style=f"white on {CHIP_NEG[alt]}")
    return Text(txt, style=f"white on {CHIP_ZERO[alt]}")


_CI_LABEL = {
    "test-gerrit": "cv",
    "test-gerrit-crash-reporting": "cv",
    "test-system-gui-pro": "e2e",
    "test-system-gui-crawl": "cwl",
    "test-system-gui-crawl-xss": "xss",
}
_CI_LABEL.update({str(k): str(v) for k, v in CFG.get("ci_labels", {}).items()})
_CI_GLYPH = {"ok": ("✓", "green"), "fail": ("✗", "red"), "run": ("●", "yellow")}
# Longest first: nearly every job is now `test-system-*`, so trimming only "test-"
# would collapse them all to the same "syst" chip.
_CI_TRIM = ("test-system-", "test-", "trigger-", "winagt-")


def ci_chip_label(job: str) -> str:
    """Short chip label for an unlisted CI job — trim the boilerplate prefix."""
    for pre in _CI_TRIM:
        if job.startswith(pre):
            job = job[len(pre) :]
            break
    return job[:4].rstrip("-") or "?"


def ci_chips(change: dict) -> Text:
    """One colored chip per CI job, e.g. 'cv✓ e2e●'."""
    t = Text()
    jobs = ci_jobs(change)
    for i, (job, info) in enumerate(jobs.items()):
        lbl = _CI_LABEL.get(job) or ("mc" if GATED_JOB_MATCH in job else ci_chip_label(job))
        glyph, color = _CI_GLYPH[info["state"]]
        if i:
            t.append(" ")
        t.append(f"{lbl}{glyph}", style=color)
    # The cascade rebases mid-run and posts nothing on the new patchset, so its chip is
    # missing from the per-patchset jobs above — add it from the cross-patchset state.
    cs = gated_cascade_state(change)
    if cs and not any(GATED_JOB_MATCH in j for j in jobs):
        glyph, color = _CI_GLYPH[cs]
        if t.plain:
            t.append(" ")
        t.append(f"mc{glyph}", style=color)
    return t


class InGmine(MessagePump):
    """For gmine's widgets and screens that call into the app: `self.gmine` is `self.app`
    typed as the GmineApp it is."""

    @property
    def gmine(self) -> GmineApp:
        return cast("GmineApp", self.app)


class ChangeTable(InGmine, DataTable):
    BINDINGS = remap_keys(
        scope="list",
        bindings=[
            Binding("down", "cursor_down", "Down", show=False),
            Binding("up", "cursor_up", "Up", show=False),
            Binding("space", "toggle_select", "Select"),
            Binding("shift+space", "select_range", "Select to here", show=False),
            Binding("U", "clear_select", "Unselect all", show=False),
            Binding("ctrl+down", "next_chain", "Next chain", show=False),
            Binding("ctrl+up", "prev_chain", "Prev chain", show=False),
            Binding("ctrl+shift+down", "to_bottom", "Bottom", show=False),
            Binding("ctrl+shift+up", "to_top", "Top", show=False),
            Binding("pagedown", "page_down", "Page down", show=False),
            Binding("pageup", "page_up", "Page up", show=False),
        ],
    )

    show_snoozed = False  # class-wide: reveal snoozed changes (toggled with Z)

    def __init__(
        self, query: str, show_owner: bool = False, reveal_snoozed: bool = False, **kw: object
    ) -> None:
        super().__init__(cursor_type="row", zebra_stripes=True, **kw)
        self.query = query
        self.show_owner = show_owner
        self.reveal_snoozed = reveal_snoozed  # this view always shows snoozed (e.g. Search)
        self.changes: list[dict] = []
        self.selected: set[int] = set()
        self._sel_anchor: int | None = None  # last row Space/Shift+Space acted on
        self.more = False  # show a "load more" sentinel row at the bottom

    def on_mount(self) -> None:
        self.cursor_foreground_priority = "renderable"  # keep cell colors on the cursor row
        heads = ["CR"]
        if OWNER_COLUMN:
            heads.append("O")
        if MCV_COLUMN:  # MCV sits right of the Owner column
            heads.append("MCV")
        heads.append("V")
        votehdr = "".join(s.center(4) for s in heads)
        cols = ["✓", "!", "", "State", "#", "CI", votehdr, "PS", "C", "Age"]
        if self.show_owner:  # review / cc tabs: who owns the change
            cols.append("Submitter")
        cols += ["Reviewers", "Repo", "Branch", "Topic", "Subject"]
        keys = self.add_columns(*cols)
        self._sel_col = keys[0]
        self._col_keys = list(keys)

    def _paint_sel(self, n: int) -> None:
        try:
            self.update_cell(
                str(n),
                self._sel_col,
                Text("✓", style="bold green") if n in self.selected else Text(" "),
            )
        except Exception:
            pass

    def action_toggle_select(self) -> None:
        ch = self.current_change()
        if not ch:
            return
        n = ch["number"]
        self.selected.discard(n) if n in self.selected else self.selected.add(n)
        self._paint_sel(n)
        self._sel_anchor = n

    def action_select_range(self) -> None:
        """Shift+Space — select every row from the last one Space touched to the cursor.

        It only ever adds (a range press can't silently drop rows you already marked),
        and it re-anchors on the cursor, so repeated presses walk the selection down the
        list. With no anchor yet — or one filtered out of this view — it degrades to a
        plain toggle rather than doing nothing.
        """
        ch = self.current_change()
        if not ch:
            return
        try:
            start = self.get_row_index(str(self._sel_anchor))
        except Exception:
            self.action_toggle_select()
            return
        lo, hi = sorted((start, self.cursor_row))
        for r in range(lo, hi + 1):
            try:
                key = self.coordinate_to_cell_key((r, 0)).row_key.value
            except Exception:
                continue
            if key == MORE_KEY:  # the "load more" sentinel is not a change
                continue
            self.selected.add(int(key))
            self._paint_sel(int(key))
        self._sel_anchor = ch["number"]

    def mark_pending(self, n: int) -> None:
        """Dim a row + show ⟳ while its targeted refresh is in flight."""
        try:
            self.get_row_index(str(n))
        except Exception:
            return
        for i, key in enumerate(self._col_keys):
            if i == 0:  # select column doubles as the indicator
                self.update_cell(str(n), key, Text("⟳", style="bold yellow"))
                continue
            cell = self.get_cell(str(n), key)
            if isinstance(cell, Text):
                c = cell.copy()
                c.stylize("dim")
                self.update_cell(str(n), key, c)

    def refresh_ages(self) -> None:
        """Re-render just the Age column for all rows (age drifts with wall-clock even
        when nothing else changed, so patched reloads must refresh it)."""
        try:
            col = next(k for k, c in self.columns.items() if str(c.label).strip() == "Age")
        except StopIteration:
            return
        for ch in self.changes:
            try:
                self.update_cell(str(ch["number"]), col, age_cell(ch))
            except Exception:
                pass

    def update_change(self, ch: dict, ex: dict) -> bool:
        """Patch one change's row in place (no full reload). False if not shown."""
        n = ch["number"]
        old = next((c for c in self.changes if c["number"] == n), None)
        if old is None:
            return False
        # Keep the drawn connector only when `ch` didn't come via order_chains (the
        # targeted refreshers hand over a raw query row). Forcing the old one
        # unconditionally, as this used to, pinned a stale chain shape onto the row
        # whenever the topology really had changed — a chain member merging is exactly
        # when it does.
        if "_chain" not in ch:
            ch = {**ch, "_chain": old.get("_chain", " ")}
        if "_chain_gate" not in ch:
            ch["_chain_gate"] = old.get("_chain_gate")
        self.changes[self.changes.index(old)] = ch
        try:
            idx = self.get_row_index(str(n))
        except Exception:
            return False
        cells = self._row(ch, {n: ex}, alt=bool(idx % 2))
        for key, cell in zip(self._col_keys, cells, strict=False):
            self.update_cell(str(n), key, cell)
        return True

    def action_clear_select(self) -> None:
        for n in list(self.selected):
            try:
                self.update_cell(str(n), self._sel_col, Text(" "))
            except Exception:
                pass
        self.selected.clear()
        self._sel_anchor = None

    def _me(self) -> str | None:
        """My Gerrit username, or None off-app. The app derives it from the remote once
        and caches it — no request, and nothing to re-resolve per row."""
        try:
            return self.gmine._my_username()
        except Exception:
            return None

    def _family_pool(self) -> list[dict]:
        """The rows the 🍒/↴n marks may link to: this view's, plus every other view's.

        Spanning the views is what keeps a pick marked once its original has MERGED —
        the original leaves the open tabs, but Closed (your merged changes) and
        Merged·<branch> still hold it, and both are restored from the cache at startup.
        Without this the mark blinked out at exactly the moment the backport became the
        only live half of the pair, which is when it matters most.

        Free: no request, no per-row state — just the lists the views already hold.
        """
        # one entry per change: the same change sits in several views at once (Mine and
        # Review), and counting it once per view would inflate ↴n — the same duplicate
        # that turned B's single target into a picker of copies
        pool = {c["number"]: c for c in self.changes}
        try:
            for _vid, tbl in self.gmine._each_table():
                for c in tbl.changes:
                    pool.setdefault(c["number"], c)
        except Exception:
            pass
        return list(pool.values())

    def _row(self, ch: dict, extras: dict[int, dict], alt: bool = False) -> list:
        n = ch["number"]
        ex = extras.get(n, {})
        conflict = ex.get("conflict", False)
        u = ex.get("unres", 0)
        res = ex.get("resolved", 0)
        # Of the unresolved threads, the ones I had the last word in are *mine* — I am
        # waiting on someone else, nothing here is new for me. They get their own dim
        # 💭 slot so a row full of my own open comments can't be misread as incoming
        # work. The split arrives with probe_replies(); until then everything counts as
        # theirs (today's behaviour), and the bulk `unres` stays authoritative so a
        # stale probe can never inflate the total.
        mine = min(ex.get("unres_mine", 0), u)
        theirs = u - mine
        comm = Text()  # fixed slots: 💬theirs 💭mine ✓resolved ✎draft
        comm.append(f"💬{theirs:<2}" if theirs else "    ", style="yellow")
        comm.append(f"💭{mine:<2}" if mine else "    ", style="dim cyan")
        comm.append(f"✓{res:<2}" if res else "   ", style="green")
        comm.append("✎" if ex.get("drafts") else " ", style="bold magenta")
        gstate = effective_gate(ch)  # own or chain-head's gated run state
        if ch.get("status") == "ABANDONED":
            scell = Text(" abandoned ", style=f"black on {CHIP_WIP[alt]}")
        elif ch.get("status") == "MERGED":
            scell = Text(" merged ", style=f"black on {CHIP_POS[alt]}")
        elif conflict:
            scell = Text(" conflict ", style=f"bold white on {CHIP_NEG[alt]}")
        elif gstate == "pending":  # triggered via comment, cascade not started yet
            scell = Text(" submitted ", style=f"bold black on {CHIP_WIP[alt]}")
        elif gstate == "run":  # cascade actually running, in flight
            scell = Text(" gating ", style=f"bold black on {CHIP_WIP[alt]}")
        elif gstate == "fail":  # medium-chain run went red — re-trigger
            scell = Text(" gate✗ ", style=f"bold white on {CHIP_NEG[alt]}")
        elif ex.get("state") == "WIP":
            scell = Text(" WIP ", style=f"black on {CHIP_WIP[alt]}")
        elif ex.get("needs_mcv"):  # ready except for the (untriggered) gate
            scell = Text(" gated ", style=f"bold black on {CHIP_GATE[alt]}")
        elif ex.get("state") == "ready":
            scell = Text(" ready ", style=f"black on {CHIP_POS[alt]}")
        else:
            scell = Text("")
        owner_u = ch.get("owner", {}).get("username", "?")
        owner = ex.get("owner")
        ocell = (
            vote_cell(1, alt)
            if owner == "ok"
            else vote_cell(0, alt)
            if owner == "no"
            else Text("    ")
        )
        if not OWNER_COLUMN:
            ocell = Text("")
        mcv_req = ex.get("mcv")  # requirement status; None/NOT_APPLICABLE => not MCV-gated
        if not MCV_COLUMN:
            mcell = Text("")
        elif mcv_req in (None, "NOT_APPLICABLE"):
            mcell = Text("    ")  # blank (aligned) when the change needs no medium chain
        else:
            mcell = vote_cell(tally(ch, MCV_LABEL), alt)  # shows 0 when required but unvoted
        votes = Text.assemble(
            vote_cell(tally(ch, "Code-Review"), alt),
            ocell,
            mcell,
            vote_cell(tally(ch, "Verified"), alt),
        )
        sel = Text("✓", style="bold green") if n in self.selected else Text(" ")
        pool = getattr(self, "_pool_memo", None)  # render_rows gathered it once
        if pool is None:
            pool = self._family_pool()  # the 🍒/↴n link, and what exempts 👤 below
        att = Text()
        if n in alerts():  # an armed watch fired here and you haven't looked
            att.append("▌", style="bold red")
        if n in watched_nums():
            att.append("⏰", style="bold magenta")
        if n in TRIAGE["pinned"]:
            att.append("📌", style="bold yellow")
        if str(n) in TRIAGE["snoozed"]:
            att.append("💤", style="dim")
        if ex.get("reply"):
            att.append("↩", style="bold cyan")
        if ex.get("attention"):
            att.append("!", style="bold red")
        if needs_reviewer(ch, ex, self._me(), pool):  # nobody to review it yet
            att.append("👤", style="bold yellow")
        if not att.plain:
            att = Text(" ")
        attn = ex.get("attn_users", ())
        ps = ch.get("currentPatchSet", {}).get("number", "")
        cells = [
            sel,
            att,
            Text(ch.get("_chain", " "), style="cyan bold"),
            scell,
            Text(str(n), style="bold"),
            ci_chips(ch),
            votes,
            Text(str(ps), style="cyan", justify="right"),
            comm,
            age_cell(ch),
        ]
        if self.show_owner:  # Submitter column (owner), with ! if in attention
            o_nm = ch.get("owner", {}).get("name") or owner_u
            subm = Text()
            if owner_u in attn or o_nm in attn:
                subm.append("!", style="bold red")
            subm.append(ell(owner_u, 14))
            cells.append(subm)
        werk = any(
            f.get("file", "").startswith(".werks/")
            for f in ch.get("currentPatchSet", {}).get("files", [])
        )
        snoozed = str(n) in TRIAGE["snoozed"]
        ticket = bool(TICKET_RE.search(ch.get("commitMessage") or ch.get("subject", "")))
        subject = ("🔧 " if werk else "") + ("🎫 " if ticket else "") + ch.get("subject", "")
        if ch.get("_foreign"):  # revealed off-view chain member (E)
            o_nm = ch.get("owner", {}).get("name") or ch.get("owner", {}).get("username", "?")
            subject = f"‹{o_nm}› " + subject
        branch = ch.get("branch", "")
        try:
            frozen = branch_locked(ch, self.gmine._locked_branches)
        except Exception:
            frozen = False
        bcell = (
            Text(f"🔒 {branch}", style=f"bold white on {CHIP_NEG[alt]}") if frozen else Text(branch)
        )
        # 🍒 / ↴n — the two ends of one cherry-pick link, and each is drawn only when
        # the OTHER end is on screen: same Change-Id, a branch above (🍒) or below (↴n).
        # A middle member wears both. "On a release branch" is not enough on its own —
        # work is authored directly on 2.5.0 too (a SaaS fix, a test), and cherrying
        # those said "backport" about changes that never were one.
        #
        # Read off the loaded rows (see _family_pool) rather than stamped onto the
        # change by the layout pass: `_row` also runs on the targeted-refresh path,
        # which rebuilds one row from a change fetched on its own, and a mark stamped
        # on by a reload vanishes there.
        if family_origin(ch, pool):
            bcell = Text.assemble(Text("🍒", style="bold red"), " ", bcell)
        picks = backports_in(ch, pool)
        if picks:
            bcell = Text.assemble(bcell, Text(f" ↴{len(picks)}", style="cyan"))
        cells += [
            reviewers_cell(ch, owner_u, attn, ex.get("ccs", ())),
            Text(ell(ch.get("project", ""))),
            bcell,
            Text(ell(short_topic(ch.get("topic", "")), 20), style="magenta"),
            Text(subject, style="dim" if snoozed else ""),
        ]
        if ch.get("status") == "ABANDONED":  # strike through, keep the chip crisp
            for c in cells:
                if c is not scell:
                    c.stylize("strike")
        if ch.get("_foreign"):  # dim the whole revealed foreign row
            for c in cells:
                if c is not scell:
                    c.stylize("dim")
        return cells

    # NB: not `ordered_rows` — DataTable already has a property by that name, and
    # shadowing it breaks the table's own row bookkeeping.
    def layout_rows(self, changes: list[dict]) -> list[dict]:
        """Exactly the row list `load` would render: snooze filter, chain order, pin float.

        `_apply` compares against this to decide patch-vs-rebuild, so the two must agree
        — comparing a bare order_chains() against the rendered rows meant any snoozed
        change made the membership differ and forced a full rebuild every reload."""
        kept = self._apply_triage(changes)
        shown = {c["number"] for c in kept}
        # what the snooze filter just took out: still a live chain member, just not a
        # drawn one, so order_chains dashes whoever it was stacked with
        hidden = {
            c["number"]
            for c in changes
            if c["number"] not in shown and c.get("status") not in ("MERGED", "ABANDONED")
        }
        ordered = order_chains(kept, hidden)
        if TRIAGE["pinned"]:
            # Float the pinned change's whole chain block, not the change alone: the
            # connectors describe the rows next to it, so tearing one member out of the
            # middle of a chain left it wearing a │ with nothing above or below it.
            blocks = chain_blocks(ordered)
            hit = [b for b in blocks if any(c["number"] in TRIAGE["pinned"] for c in b)]
            rest = [b for b in blocks if b not in hit]
            ordered = [c for b in hit + rest for c in b]
        return ordered

    def load(self, changes: list[dict], extras: dict[int, dict], flt: str = "") -> None:
        cur = self.current_change()  # keep the cursor on reload
        keep = cur["number"] if cur else None
        ordered = self.layout_rows(changes)
        self.changes = ordered
        self.render_rows(extras, flt)
        if keep is not None:
            try:
                self.move_cursor(row=self.get_row_index(str(keep)))
            except Exception:
                pass

    def _apply_triage(self, changes: list) -> list:
        # hide snoozed changes; auto-wake on update ("update:<lu>"/bare) or when a
        # timed snooze ("until:<epoch>") elapses. show_snoozed reveals them (💤).
        snz = TRIAGE["snoozed"]
        now = time.time()
        out = []
        for c in changes:
            key = str(c["number"])
            v = snz.get(key)
            if v is not None:
                woke = False
                if isinstance(v, str) and v.startswith("until:"):
                    woke = now >= float(v[6:] or 0)
                elif isinstance(v, str) and v.startswith("ps:"):
                    # wake on a NEW PATCHSET (real new code), not on CI/comment noise
                    cur = (c.get("currentPatchSet", {}) or {}).get("number")
                    woke = str(cur) != v[3:]
                else:
                    lu = v[7:] if isinstance(v, str) and v.startswith("update:") else v
                    woke = str(c.get("lastUpdated")) != str(lu)  # legacy update-snoozes
                if woke:
                    snz.pop(key, None)
                elif not (self.show_snoozed or getattr(self, "reveal_snoozed", False)):
                    continue
            out.append(c)
        return out

    def render_rows(self, extras: dict[int, dict], flt: str = "") -> None:
        self.clear()
        i = 0
        # the pool is the same for every row of one rebuild: gather it once (see _row)
        self._pool_memo = self._family_pool()
        try:
            for ch in self.changes:
                if (
                    flt
                    and flt not in ch.get("subject", "").lower()
                    and flt not in str(ch["number"])
                ):
                    continue
                self.add_row(*self._row(ch, extras, alt=bool(i % 2)), key=str(ch["number"]))
                i += 1
        finally:
            self._pool_memo = None
        if self.more and not flt:  # button-like "load more" row at the bottom
            ncols = len(self.columns)
            row = [Text("") for _ in range(ncols - 1)]
            row.append(Text(f"⬇  Load {PAGE_SIZE} more…", style="bold black on grey62"))
            self.add_row(*row, key=MORE_KEY)

    def action_cursor_up(self) -> None:
        # Up on the first row jumps back to the tab bar
        if self.cursor_row <= 0:
            self.gmine.focus_tabs()
        else:
            super().action_cursor_up()

    def action_cursor_down(self) -> None:
        # Down on the last row jumps to the tab bar (list only; the detail list uses default)
        if self.cursor_row >= self.row_count - 1:
            self.gmine.focus_tabs()
        else:
            super().action_cursor_down()

    def current_change(self) -> dict | None:
        if not self.row_count or self.cursor_row < 0:
            return None
        try:
            key = self.coordinate_to_cell_key((self.cursor_row, 0)).row_key.value
        except Exception:
            return None
        return next((c for c in self.changes if str(c["number"]) == key), None)

    def _chain_start_rows(self) -> list[int]:
        # rows that begin a relation chain (head '┌') or a standalone change (' ')
        starts = []
        bynum = {str(c["number"]): c for c in self.changes}
        for r in range(self.row_count):
            try:
                key = self.coordinate_to_cell_key((r, 0)).row_key.value
            except Exception:
                continue
            if bynum.get(key, {}).get("_chain", " ") in ("┌", " "):
                starts.append(r)
        return starts

    def action_next_chain(self) -> None:
        # top of the next chain, or the very bottom if there's no next chain
        nxt = next((r for r in self._chain_start_rows() if r > self.cursor_row), None)
        self.move_cursor(row=nxt if nxt is not None else self.row_count - 1)

    def action_prev_chain(self) -> None:
        # bottom of the previous chain (row above this chain's start), or the top if none
        starts = self._chain_start_rows()
        cur_start = max((r for r in starts if r <= self.cursor_row), default=0)
        self.move_cursor(row=cur_start - 1 if cur_start > 0 else 0)

    def action_to_top(self) -> None:
        if self.row_count:
            self.move_cursor(row=0)

    def action_to_bottom(self) -> None:
        if self.row_count:
            self.move_cursor(row=self.row_count - 1)

    def action_page_up(self) -> None:
        if self.row_count:
            self.move_cursor(row=max(0, self.cursor_row - 25))

    def action_page_down(self) -> None:
        if not self.row_count:
            return
        self.move_cursor(row=min(self.cursor_row + 25, self.row_count - 1))
        # if we hit the load-more row, fetch the next page automatically
        if self.more and self.cursor_row == self.row_count - 1:
            self.gmine.trigger_load_more(self.gmine._vid())


class DiffView(ScrollView):
    """Lazily-rendered diff pane: only visible lines are painted (vs one giant
    Static), so big diffs and cursor moves stay instant. Holds pre-assembled
    per-row Texts; the marked row is highlighted at render time, no repaint."""

    can_focus = True

    def __init__(self, **kw: object) -> None:
        super().__init__(**kw)
        self._lines: list = [Text("")]
        self._marked = None  # marked row index (into _lines), or None

    def set_lines(self, lines: list) -> None:
        self._lines = lines or [Text("")]
        w = max((t.cell_len for t in self._lines), default=1)
        self.virtual_size = Size(w, len(self._lines))
        self.refresh()

    def set_marked(self, row: int | None, scroll: bool = True) -> None:
        self._marked = row
        self.refresh()
        if scroll and row is not None:
            self.scroll_to(y=max(0, row - self.size.height // 2), animate=False)

    # -- text selection (click-drag to select/copy; render_line widgets must opt in) --
    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        text = "\n".join(t.plain for t in self._lines)
        return selection.extract(text), "\n"

    def selection_updated(self, selection: Selection | None) -> None:
        self.refresh()  # repaint the highlight while dragging

    def render_line(self, y: int) -> Strip:
        scroll_x, scroll_y = self.scroll_offset
        row = scroll_y + y
        if row < 0 or row >= len(self._lines):
            return Strip.blank(self.size.width)
        text = self._lines[row]
        sel = self.text_selection
        span = sel.get_span(row) if sel is not None else None
        if row == self._marked or span is not None:
            text = text.copy()
        if row == self._marked:  # full-width grey highlight
            text.pad_right(max(0, scroll_x + self.size.width - text.cell_len))
            text.stylize("on grey30 bold")
        if span is not None:  # overlay the selected span
            start, end = span
            text.stylize(
                self.screen.get_component_rich_style("screen--selection"),
                start,
                len(text.plain) if end == -1 else end,
            )
        opts = self.app.console.options.update_width(max(self.virtual_size.width, self.size.width))
        rendered = self.app.console.render_lines(text, opts, pad=True)
        strip = Strip(rendered[0]) if rendered else Strip.blank(self.size.width)
        strip = strip.crop(scroll_x, scroll_x + self.size.width)
        # bake (column,row) offset meta into each segment so the compositor can map a
        # click to a text offset and start a mouse selection (else mousedown does nothing)
        return strip.apply_offsets(scroll_x, row)


class SelectableStatic(Static):
    """A Static whose Rich content (e.g. a Group / Markdown) is still mouse-selectable
    and copyable. A Static rendering a Group bakes no per-segment offset meta, so the
    compositor can't start a selection and get_selection can't extract; we add the
    offsets (so a click maps to a text position) and extract from the rendered lines."""

    def render_line(self, y: int) -> Strip:
        strip = super().render_line(y)
        sel = self.text_selection  # paint the marked span (the base
        if sel is not None:  # render doesn't highlight a Group)
            span = sel.get_span(y)
            if span is not None:
                clen = strip.cell_length
                start, end = span
                end = clen if end == -1 else min(end, clen)
                if end > start:
                    style = self.screen.get_component_rich_style("screen--selection")
                    cuts = [start, end] if end >= clen else [start, end, clen]
                    parts = list(strip.divide(cuts))  # parts[1] == [start:end] (the span)
                    parts[1] = Strip(  # post_style so the sel bg wins
                        Segment.apply_style(parts[1]._segments, post_style=style),
                        parts[1].cell_length,
                    )
                    strip = Strip.join(parts)
        # bake (column,row) offsets so a mouse click maps to a text position and a
        # drag can start a selection (a Group renderable doesn't get these otherwise)
        return strip.apply_offsets(0, y)

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        try:
            renderable = self.render()
            renderable = getattr(renderable, "_renderable", renderable)  # unwrap RichVisual
            width = max(1, self.content_size.width or self.size.width)
            lines = self.app.console.render_lines(
                renderable, self.app.console.options.update_width(width), pad=False
            )
        except Exception:
            return None
        text = "\n".join("".join(seg.text for seg in line) for line in lines)
        return selection.extract(text), "\n"


def screen_safe[F: Callable[..., object]](fn: F) -> F:
    """No-op a screen callback that a worker, timer or post-refresh hook reached after
    the screen was dismissed: its widgets are gone, so every query_one raises NoMatches.
    Thread workers can't be cancelled mid-flight, so the callback can only be absorbed."""
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def awrap(*a: object, **kw: object) -> object:
            try:
                return await cast("Callable[..., Awaitable[object]]", fn)(*a, **kw)
            except NoMatches:
                return None

        return cast("F", awrap)

    @functools.wraps(fn)
    def wrap(*a: object, **kw: object) -> object:
        try:
            return fn(*a, **kw)
        except NoMatches:
            return None

    return cast("F", wrap)


class Splitter(Static):
    """A one-cell drag handle between two panes — drag it to resize the pane it owns.

    Textual has no splitter widget, and these panes are sized by CSS, so the handle just
    rewrites that one style while the mouse is down. It writes back in the unit the
    pane's config knob uses — % for the list view's detail pane, cells for the diff
    view's file/comment lists — so a dragged width and `[ui] detail_width = 35` stay the
    same kind of number, and the saved layout reads like the config it overrides.

    `grows` says which way the pane gets bigger: "left" when the pane sits left of the
    handle (drag right = wider), "right" for the mirror image. Double-click drops the
    saved width and hands the pane back to the config value.
    """

    ALLOW_SELECT = False  # a drag here resizes, it doesn't select text
    DEFAULT_CSS = """
    Splitter { width: 1; height: 1fr; background: $panel; color: $panel-lighten-2; }
    Splitter:hover { background: $accent 40%; }
    Splitter.-drag { background: $accent; }
    """
    GLYPH = "│"
    MIN_W = 8  # no pane may be dragged narrower than this
    KEEP = 20  # ...nor may it leave the rest of the row less than this

    def __init__(
        self,
        target: str,
        grows: str = "left",
        key: str = "",
        pct: bool = False,
        apply: str = "",
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.target = target  # selector of the pane this handle measures
        self.apply = apply or target  # ...and of every pane the new width is written to
        self.sign = 1 if grows == "left" else -1
        self.key = key  # layout.json key ("" = a width worth saving it isn't)
        self.pct = pct  # size in % of the row rather than in cells
        self._grab: tuple[int, int] | None = None  # (screen_x, pane width) at mouse-down

    def render_line(self, y: int) -> Strip:
        return Strip([Segment(self.GLYPH, self.rich_style)])

    def _pane(self) -> Widget | None:
        try:
            return self.screen.query_one(self.target)
        except Exception:
            return None

    def on_mount(self) -> None:
        if self.key in LAYOUT:
            self._write(LAYOUT[self.key])

    def _write(self, val: str) -> None:
        width = f"{val}%" if self.pct else int(val)
        for pane in self.screen.query(self.apply):
            pane.styles.width = width

    def on_mouse_down(self, event: events.MouseDown) -> None:
        pane = self._pane()
        if pane is None:
            return
        self._grab = (event.screen_x, pane.size.width)
        self.capture_mouse()
        self.add_class("-drag")
        event.stop()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._grab is None:
            return
        x0, w0 = self._grab
        self._resize(w0 + self.sign * (event.screen_x - x0))
        event.stop()

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._grab is None:
            return
        self._grab = None
        self.release_mouse()
        self.remove_class("-drag")
        save_layout()
        event.stop()

    def on_click(self, event: events.Click) -> None:
        # double-click = "forget what I dragged": the pane goes back to whatever the
        # CSS (i.e. the [ui] config) says, and the override leaves layout.json
        if getattr(event, "chain", 1) < 2:
            return
        for pane in self.screen.query(self.apply):
            pane.styles.width = None
        if LAYOUT.pop(self.key, None) is not None:
            save_layout()
        self.app.notify("pane width reset to the config default", timeout=2)
        event.stop()

    def _resize(self, cells: int) -> None:
        pane = self._pane()
        if pane is None:
            return
        parent = pane.parent
        row = (parent.size.width if isinstance(parent, Widget) else 0) or self.screen.size.width
        cells = max(self.MIN_W, min(cells, max(self.MIN_W, row - self.KEEP)))
        val = max(10, min(80, round(cells * 100 / max(1, row)))) if self.pct else cells
        self._write(val)
        if self.key:
            LAYOUT[self.key] = val


class DiffScreen(InGmine, ModalScreen):
    CSS = f"""
    DiffScreen #difftitle {{ height: 1; padding: 0 1; background: $panel; color: $text; }}
    DiffScreen #files {{ width: {UI_FILES_W}; }}
    DiffScreen #diffwrap {{ width: 1fr; padding: 0 1; }}
    DiffScreen #comments {{ width: {UI_COMMENTS_W}; }}
    DiffScreen #comments > ListItem {{ height: auto; padding: 0 1; border-bottom: solid $panel-darken-1; }}
    DiffScreen #comments Static {{ width: 1fr; }}
    DiffScreen #comments > ListItem.-highlight {{ background: $accent 30%; }}
    DiffScreen #comments:focus > ListItem.-highlight {{ background: $accent 60%; }}
    """
    BINDINGS = remap_keys(
        scope="diff",
        bindings=[
            Binding("escape", "dismiss", "Back"),
            Binding("tab", "switch", "Files/Diff/Comments"),
            Binding("c", "new_comment", "Comment line"),
            Binding("S", "suggest", "Suggest (selected code)"),
            Binding("r", "reply", "Reply"),
            Binding("t", "toggle_resolved", "Resolve/Reopen"),
            Binding("T", "resolve_all", "Resolve ALL threads"),
            Binding("p", "publish", "Publish drafts"),
            Binding("w", "withdraw", "Withdraw drafts"),
            Binding("b", "toggle_sxs", "Inline⇄Split"),
            Binding("f", "toggle_full", "Full file⇄Diff"),
            Binding("e", "toggle_expand_comments", "Expand/collapse long"),
            Binding("v", "vote", "Vote"),
            Binding("V", "toggle_reviewed", "File reviewed ✓"),
            Binding("m", "edit_comment", "Edit my draft"),
            Binding("n", "next_hunk", "Next hunk", show=False),
            Binding("slash", "find", "Find in diff", show=False),
            Binding("N", "prev_hunk", "Prev hunk", show=False),
            Binding("plus", "ps_next", "PS +"),
            Binding("minus", "ps_prev", "PS -"),
            Binding("P", "ps_compare", "Compare PS…"),
            Binding("ctrl+r", "recheck", "Re-check patchset"),
            Binding("enter", "enter", "Into diff / to line"),
            Binding("g", "open_file_web", "Open file@line in Gerrit"),
            Binding("y", "copy_menu", "Copy…"),
        ],
    )

    def __init__(self, change: dict) -> None:
        super().__init__()
        self.change = change
        self.num = change["number"]
        self.ps = change.get("currentPatchSet", {}).get("number")  # latest = patchset count
        self.target = self.ps  # patchset whose diff we view (1..ps)
        self.base = None  # base to diff against: None=parent, or a patchset number
        # Which patchset `self.change`'s embedded file list describes — load_files uses
        # that list as a shortcut instead of asking the server, and after `ctrl+r` learns
        # of a newer patchset the two are no longer the same number.
        self._files_ps = self.ps
        # /COMMIT_MSG is a Gerrit magic path; show it first as "Commit message"
        self.files = ["/COMMIT_MSG"] + [f["file"] for f in changed_files(change)]
        self.threads: dict[str, list] = {}
        self.reviewed: set = set()  # file paths I've marked reviewed (per revision)
        self._items: list = []  # threads currently shown in #comments
        self._comment_cache: dict = {}  # file -> built thread renderables (off-thread)
        self._expand_comments = False  # e: show long comments in full instead of truncated
        self._restore_comment_idx = 0  # thread to re-highlight after a rebuild (e)
        self._line_rows: dict[int, int] = {}  # new-file line -> diff display row
        self._diff_lines: list = []  # raw (kind, text) of the current file's diff
        self._rendered: list = []  # per-line highlighted Text, parallel to _diff_lines
        self._rows: list = []  # pre-assembled display rows (worker-built)
        self._row_nav: list = []  # nav line number per display row (or None)
        self._sxs = True  # side-by-side (split) view — default; b toggles to inline
        self._full = False  # f toggles full-file content vs collapsed diff
        self._entries: list = []  # full-file diff entries of cur_file
        self._entries_path = None
        self._sxs_pairs: list = []  # (left_text|None, right_text|None, new_line|None) per row
        self._nav_lines: list = []  # new-file line numbers you can comment on, in order
        self._cur = 0  # index into _nav_lines (the marked line)
        self._marked_line: int | None = None
        self._diff_timer = None
        self._rendered_path = None
        self._hl_cache: dict = {}  # (path, base, target, full) -> (old_hl, new_hl)
        self._find_q = ""
        self._find_i = -1
        self.cur_file = self.files[0] if self.files else None

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(
            Text(f"#{self.num}  {self.change.get('subject', '')}", style="bold"), id="difftitle"
        )
        with Horizontal():
            yield ListView(*[ListItem(Label(file_label(f))) for f in self.files], id="files")
            yield Splitter("#files", "left", key="diff_files_width", id="split-files")
            yield DiffView(id="diffwrap")
            yield Splitter("#comments", "right", key="diff_comments_width", id="split-comments")
            yield ListView(id="comments")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#files", ListView).focus()
        self._update_title()
        self.load_comments()

    @on(ListView.Highlighted, "#files")
    def show_diff(self, event: ListView.Highlighted) -> None:
        idx = event.list_view.index
        if idx is None or idx >= len(self.files):
            return
        self.cur_file = self.files[idx]
        # decouple navigation from rendering: arrowing the file list is instant;
        # the diff/comments render only once the cursor settles (big files won't block)
        if (timer := getattr(self, "_diff_timer", None)) is not None:
            timer.stop()
        self.query_one("#diffwrap", DiffView).set_lines([Text("  loading…", style="dim")])
        self._diff_timer = self.set_timer(0.1, self._render_current_file)

    def _render_current_file(self) -> None:
        self._diff_timer = None
        self.render_diff(self.cur_file)
        self.render_comments()

    # -- patchset selection (target vs base / interdiff) --------------------
    @screen_safe
    def _update_title(self) -> None:
        base = "parent" if self.base is None else f"PS{self.base}"
        title = Text(f"#{self.num}  {self.change.get('subject', '')}", style="bold")
        # `PS2/6` rather than a bare `PS2`: a lone number reads as authoritative, and a
        # diff view left open keeps the patchset it was opened with — reviewing PS2 of 6
        # means commenting on code the author has already replaced. Red when not latest.
        stale = bool(self.ps and self.target and self.target < self.ps)
        span = f"PS{self.target}" + (f"/{self.ps}" if self.ps and self.ps > 1 else "")
        title.append(f"    [{base} → {span}]", style="bold red" if stale else "yellow")
        real = [f for f in self.files if f != "/COMMIT_MSG"]
        if real:  # review progress (v marks files reviewed)
            done = sum(1 for f in real if f in self.reviewed)
            title.append(
                f"    ✓ {done}/{len(real)} reviewed",
                style="bold green" if done == len(real) else "dim",
            )
        self.query_one("#difftitle", Static).update(title)

    def _set_compare(self, base: int | None, target: int) -> None:
        self.base = base
        self.target = target
        self._update_title()
        self.load_files()  # file set + diffs depend on the (base, target) pair

    def note_change(self, ch: dict) -> bool:
        """Take fresh data for the change this diff shows, and say so if it moved on.

        The screen snapshots the patchset count at open time, and the periodic reload is
        suppressed while a modal (this screen) is on top — so a diff left open kept
        showing PS2 while the author pushed PS3–6, and review comments landed on code
        that had already been replaced. Nothing is re-rendered: a warning and a red
        `PS2/6` in the title are enough, and moving the content out from under an
        in-progress review (or a draft written against the old patchset) would be worse.

        Free at the call sites that already have fresh data; `ctrl+r` buys it on purpose.
        Returns True when the patchset really did advance."""
        ps = (ch.get("currentPatchSet") or {}).get("number")
        newer = bool(ps and self.ps and ps > self.ps)
        self.change = ch  # subject / reviewers may have moved too
        if newer:
            self.ps = ps
            self._files_ps = ps  # this row's file list describes the new patchset
            self._update_title()
            self.notify(
                f"#{self.num} is at PS{ps} — you are reading PS{self.target}. + / P to move.",
                severity="warning",
                timeout=10,
            )
        return newer

    @work
    async def action_recheck(self) -> None:
        """`ctrl+r`: ask once whether a newer patchset landed (one query, on purpose —
        the diff view makes no periodic requests of its own)."""
        if FAKE:
            self.notify(f"(fake) re-check #{self.num}")
            return
        try:
            rows = await gerrit_query(f"change:{self.num}")
        except Exception as e:
            self.notify(f"re-check failed: {e}", severity="error")
            return
        ch = next((r for r in rows if r.get("number") == self.num), None)
        if ch is None:
            self.notify("re-check: change not found", severity="error")
            return
        if not self.note_change(ch):
            self.notify(f"still PS{self.ps} — up to date", timeout=3)

    def action_ps_next(self) -> None:
        if self.ps and self.target < self.ps:
            self._set_compare(None, self.target + 1)

    def action_ps_prev(self) -> None:
        if self.target > 1:
            self._set_compare(None, self.target - 1)

    def action_ps_compare(self) -> None:
        if not self.ps or self.ps < 2:
            self.notify("only one patchset")
            return
        targets = [
            (f"PS{i}{'  (latest)' if i == self.ps else ''}", i) for i in range(self.ps, 0, -1)
        ]
        self.gmine.push_screen(PickScreen("Compare — TARGET patchset:", targets), self._pick_base)

    def _pick_base(self, target: int) -> None:
        if not target:
            return
        bases = [("parent", "PARENT")] + [(f"PS{i}", i) for i in range(target - 1, 0, -1)]
        self.gmine.push_screen(
            PickScreen(f"Base to diff PS{target} against:", bases),
            lambda b: (
                self._set_compare(None if b == "PARENT" else b, target) if b is not None else None
            ),
        )

    @work
    async def load_files(self) -> None:
        try:
            # the embedded list is only a shortcut for the patchset it describes —
            # comparing against self.ps instead served a stale file set the moment a
            # newer patchset was learned about (self.ps moves, the list doesn't)
            if FAKE or (self.base is None and self.target == self._files_ps):
                paths = [f["file"] for f in changed_files(self.change)]
            else:
                paths = await rest_file_list(self.num, self.target, self.base)
        except Exception as e:
            self.notify(f"files: {e}", severity="error")
            return
        await self._set_files(["/COMMIT_MSG", *paths])

    @screen_safe
    async def _set_files(self, files: list) -> None:
        self.files = files
        lv = self.query_one("#files", ListView)
        await lv.clear()  # async — must finish before re-adding (else duplicate rows)
        await lv.extend([ListItem(Label(file_label(f))) for f in files])
        self.cur_file = files[0] if files else None
        self._mark_commented_files()
        lv.index = 0  # fires show_diff -> render for the new (base, target)

    @screen_safe
    def _set_diff_lines(self, lines: list[Text]) -> None:
        self.query_one("#diffwrap", DiffView).set_lines(lines)

    @work(exclusive=True, group="render_diff")
    async def render_diff(self, path: str) -> None:
        if path == PATCHSET_LEVEL:
            self._entries, self._entries_path = [], path
            self._diff_lines, self._rendered, self._sxs_pairs = [], [], []
            self._line_rows, self._nav_lines, self._hunks = {}, [], []
            self._marked_line = None
            self._set_diff_lines(
                [
                    Text("Patchset-level comments — not attached to any file.", style="dim"),
                    Text("Use the comments pane (Tab) to read/reply.", style="dim"),
                ]
            )
            self._update_title()
            return
        try:
            entries = await file_diff(self.change["number"], self.target, path, self.base)
        except Exception as e:
            self._diff_lines = []
            self._rendered = []
            self._set_diff_lines([Text(f"error: {e}", style="red")])
            return
        self._entries, self._entries_path = entries, path
        lines, refs = collapse_entries(entries, self._full)
        # Lex the WHOLE file so context-dependent lexers (Vue <script>, C, …) highlight
        # correctly — restricting to the few visible lines mis-lexes code whose section
        # header was collapsed away (renders white). Only fall back to visible-lines-only
        # for very large files, where full lexing would hog the GIL and freeze file nav.
        hk = (path, self.base, self.target, self._full)  # cache: don't re-lex on re-visit/toggle
        if hk in self._hl_cache:
            old_hl, new_hl = self._hl_cache[hk]
        else:
            keep = (
                None
                if self._full or len(entries) <= HL_FULL_LIMIT
                else {r for r in refs if r is not None}
            )
            # lexing is CPU work: off the event loop, or the UI freezes meanwhile
            old_hl, new_hl = await asyncio.to_thread(highlight_full, entries, path, keep)
            self._hl_cache[hk] = (old_hl, new_hl)
        self._old_hl, self._new_hl = old_hl, new_hl
        hlmap = {}
        for ln_t, ref in zip(lines, refs, strict=True):
            if ref is not None:
                side, no = ref
                hlmap[id(ln_t)] = (old_hl if side == "old" else new_hl).get(no)
        line_rows: dict[int, int] = {}
        nav: list = []
        rendered: list = []
        pairs: list = []
        hunks: list = []
        in_change = False
        row = 2  # header line + blank line precede the diff body
        if self._sxs:
            for left, right in side_by_side(lines):
                lt = assemble_diff_line(left, hlmap.get(id(left))) if left else None
                rt = assemble_diff_line(right, hlmap.get(id(right))) if right else None
                if left and right and left[0] == "del" and right[0] == "add":
                    self._emphasize_words(lt, left[1], right[1], _DEL_WORD, which=0)
                    self._emphasize_words(rt, left[1], right[1], _ADD_WORD, which=1)
                ln = self._diff_line_num(*right) if right else None
                changed = (left and left[0] == "del") or (right and right[0] == "add")
                if changed and not in_change:
                    hunks.append(row)  # first row of a del/add block
                in_change = bool(changed)
                if ln is not None:
                    line_rows.setdefault(ln, row)
                    nav.append(ln)
                pairs.append((lt, rt, ln))
                row += 1
        else:
            for ln_t in lines:
                kind, text = ln_t
                if kind in ("add", "del") and not in_change:
                    hunks.append(row)
                in_change = kind in ("add", "del")
                n = self._diff_line_num(kind, text)
                if n is not None:
                    line_rows.setdefault(n, row)
                    nav.append(n)
                rendered.append(assemble_diff_line(ln_t, hlmap.get(id(ln_t))))
                row += 1
        # pre-assemble the final per-row Texts here, once: truncate/pad/
        # assemble is the expensive part and would otherwise run on every repaint
        if self._sxs:
            try:
                width = self.query_one("#diffwrap", DiffView).size.width
            except NoMatches:
                return  # screen dismissed mid-render

            colw = max(20, (width - 3) // 2)
            sep = Text(" │ ", style="grey37")
            rows, row_nav = [], []
            for lt, rt, ln in pairs:
                left = lt.copy() if lt else Text("")
                right = rt.copy() if rt else Text("")
                left.truncate(colw, pad=True)
                right.truncate(colw, pad=True)
                rows.append(Text.assemble(left, sep, right))
                row_nav.append(ln)
        else:
            rows = rendered
            row_nav = [self._diff_line_num(k, t) for k, t in lines]
        self._diff_lines = lines
        self._rendered = rendered
        self._sxs_pairs = pairs
        self._rows = rows
        self._row_nav = row_nav
        self._line_rows = line_rows
        self._nav_lines = nav
        self._hunks = hunks
        self._hunk_i = -1
        self._cur = 0
        self._marked_line = nav[0] if nav else None  # mark the first line of the new file
        self._rendered_path = path
        self._show_rows()

    def _goto_hunk(self, idx: int) -> None:
        if not getattr(self, "_hunks", None):
            return
        self._hunk_i = max(0, min(idx, len(self._hunks) - 1))
        row = self._hunks[self._hunk_i]
        # move the line cursor onto the hunk (first commentable line at/after its row)
        at = [(r, no) for no, r in self._line_rows.items() if r >= row]
        if at:
            self._mark_line(min(at)[1])  # marks + repaints + scrolls
        else:
            try:
                self.query_one("#diffwrap", DiffView).scroll_to(y=max(0, row - 3), animate=False)
            except Exception:
                pass
        self.notify(f"hunk {self._hunk_i + 1}/{len(self._hunks)}", timeout=1.5)

    def action_find(self) -> None:
        self.gmine.push_screen(
            InputScreen("Find in diff (empty = next match):", value=self._find_q),
            self._do_find,
        )

    def _do_find(self, q: str | None) -> None:
        new = bool(q and q.strip() != self._find_q)
        q = (q or self._find_q).strip()
        if not q:
            return
        self._find_q = q
        dv = self.query_one("#diffwrap", DiffView)
        matches = [i for i, t in enumerate(dv._lines) if q.lower() in t.plain.lower()]
        if not matches:
            self.notify(f"no match for {q!r}")
            return
        if new:  # start at the current viewport
            nxt = next((i for i in matches if i >= int(dv.scroll_offset.y)), matches[0])
        else:  # repeat -> step to the next match (wrap)
            nxt = next((i for i in matches if i > self._find_i), matches[0])
        self._find_i = nxt
        dv.scroll_to(y=max(0, nxt - 3), animate=False)
        self.notify(f"{q}: {matches.index(nxt) + 1}/{len(matches)}  (/ for next)", timeout=2)

    def action_next_hunk(self) -> None:
        self._goto_hunk(getattr(self, "_hunk_i", -1) + 1)

    def action_prev_hunk(self) -> None:
        self._goto_hunk(getattr(self, "_hunk_i", 0) - 1)

    @staticmethod
    def _diff_line_num(kind: str, text: str) -> int | None:
        if kind in ("add", "ctx"):
            mn = re.match(r"[ +](\d+) ", text)  # new-file line number is the leading int
            if mn:
                return int(mn.group(1))
        return None

    @staticmethod
    def _emphasize_words(line: Text, del_text: str, add_text: str, bg: str, which: int) -> None:
        """Brighten the chars that differ between a del/add pair (word-level diff).
        line is the assembled (gutter+code) Text; del/add_text are the raw entry codes."""
        if line is None:
            return
        md = _DIFF_GUTTER.match(line.plain)
        dm = _DIFF_GUTTER.match(del_text)
        am = _DIFF_GUTTER.match(add_text)
        if not (md and dm and am):
            return
        goff = len(md.group(1))  # code starts after the line-number gutter
        da, db = word_ranges(dm.group(2), am.group(2))  # compare code only, not gutters
        for s, e in da if which == 0 else db:
            line.stylize(f"on {bg}", goff + s, goff + e)

    @screen_safe
    def _show_rows(self) -> None:
        # push the worker-built rows into the lazy DiffView (header + blank + rows)
        if getattr(self, "_rendered_path", None) != self.cur_file:
            return
        header = Text(f"── {self.cur_file} ──", style="bold")
        dv = self.query_one("#diffwrap", DiffView)
        dv.set_lines([header, Text(""), *list(self._rows)])
        # if a comment thread is selected (it may have rendered before this diff did),
        # mark its line rather than the file's first line
        th = self._cur_thread()
        if th and th[0].get("line") in self._line_rows:
            self._mark_line(th[0]["line"])
        else:
            self._refresh_highlight()

    def action_toggle_full(self) -> None:
        self._full = not self._full
        self.notify("full file" if self._full else "diff view", timeout=1.5)
        self.render_diff(self.cur_file)

    def action_toggle_sxs(self) -> None:
        self._sxs = not self._sxs
        self.render_diff(self.cur_file)
        self.notify("side-by-side diff" if self._sxs else "unified diff")

    @on(ListView.Highlighted, "#comments")
    def jump_to_comment(self, event: ListView.Highlighted) -> None:
        self._jump_current_thread()

    def _jump_current_thread(self) -> None:
        th = self._cur_thread()  # selecting a comment marks its line in the diff
        if th and th[0].get("line") is not None:
            self._mark_line(th[0]["line"])
        else:
            self._refresh_highlight()

    def _refresh_highlight(self) -> None:
        """Mark + scroll to the current line — lazy, no full repaint."""
        if getattr(self, "_rendered_path", None) != self.cur_file:
            return  # a newer file was selected meanwhile
        try:
            dv = self.query_one("#diffwrap", DiffView)
        except Exception:
            return
        row = self._line_rows.get(self._marked_line) if self._marked_line is not None else None
        dv.set_marked(row)

    def _mark_line(self, line: int) -> None:
        self._marked_line = line
        if line in self._nav_lines:
            self._cur = self._nav_lines.index(line)
        self._refresh_highlight()

    def _nav_to(self, idx: int) -> None:
        if not self._nav_lines:
            return
        self._cur = max(0, min(idx, len(self._nav_lines) - 1))
        self._mark_line(self._nav_lines[self._cur])

    # -- comments -----------------------------------------------------------
    @work
    async def load_comments(self) -> None:
        try:
            threads = build_threads(await fetch_comments(self.num))
        except Exception as e:
            self.notify(f"comments: {e}", severity="error")
            return
        self._set_threads(threads)
        if not FAKE:
            try:  # files I've already marked reviewed on this revision
                self.reviewed = set(
                    await rest(f"changes/{self.num}/revisions/{self.target}/files/?reviewed")
                )
            except Exception:
                pass
        if threads.get(PATCHSET_LEVEL) and PATCHSET_LEVEL not in self.files:
            self._add_patchset_entry()
        self.render_comments()
        self._mark_commented_files()

    @screen_safe
    def _add_patchset_entry(self) -> None:
        # show change/patchset-level comments as a synthetic file at the very top
        self.files.insert(0, PATCHSET_LEVEL)
        lv = self.query_one("#files", ListView)
        lv.insert(0, [ListItem(Label(file_label(PATCHSET_LEVEL)))])

    @screen_safe
    def _mark_commented_files(self) -> None:
        self._update_title()  # reviewed-progress counter lives in the title
        items = list(self.query_one("#files", ListView).query(ListItem))
        for i, f in enumerate(self.files):
            if i >= len(items):
                break
            name = file_label(f)
            seen = "✓" if f in self.reviewed else " "
            ths = self.threads.get(f) or ()
            unres = sum(1 for th in ths if thread_unresolved(th))
            res = len(ths) - unres
            # unresolved (yellow 💬N) and resolved (green ✓N) counts side by side
            mark = Text()
            if unres:
                mark.append(f"💬{unres}", style="yellow")
            if res:
                if mark.cell_len:
                    mark.append(" ")
                mark.append(f"✓{res}", style="green")
            mark.pad_right(max(0, 8 - mark.cell_len))  # fixed width so file names align
            drafted = any(c.get("is_draft") for th in ths for c in th)
            try:
                lbl = Text()
                lbl.append(seen, style="bold green")
                lbl.append(" ")
                lbl.append_text(mark)
                lbl.append("✎ " if drafted else "  ", style="bold magenta")
                lbl.append(name, style="dim" if f in self.reviewed else "white")
                items[i].query_one(Label).update(lbl)
            except Exception:
                pass

    def action_edit_comment(self) -> None:
        th = self._cur_thread()
        if not th:
            self.notify("focus a comment thread first (Tab)", severity="warning")
            return
        draft = next((c for c in reversed(th) if c.get("is_draft")), None)
        if draft is None:  # published comments can't be edited in Gerrit
            self.notify("only your unpublished drafts (✎) can be edited", severity="warning")
            return
        self.gmine.push_screen(
            CommentScreen(
                "Edit draft:",
                value=draft.get("message", ""),
                unresolved=draft.get("unresolved", False),
            ),
            lambda r: self.update_draft(draft, r[0], r[1]) if r else None,
        )

    @work
    async def update_draft(self, draft: dict, msg: str, unresolved: bool | None = None) -> None:
        if unresolved is None:
            unresolved = draft.get("unresolved", False)
        try:
            if FAKE:
                for items in _FAKE_COMMENTS.values():
                    for c in items:
                        if c["id"] == draft["id"]:
                            c["message"] = msg
            else:
                ps = draft.get("patch_set", self.ps)
                body = {"path": self.cur_file, "message": msg, "unresolved": unresolved}
                if draft.get("line") is not None:
                    body["line"] = draft["line"]
                if draft.get("in_reply_to"):
                    body["in_reply_to"] = draft["in_reply_to"]
                await rest_put(f"changes/{self.num}/revisions/{ps}/drafts/{draft['id']}", body)
        except Exception as e:
            self.notify(f"edit failed: {e}", severity="error")
            return
        self.notify("draft updated · press p to publish")
        NET.drafts.invalidate()  # the ✎ set in the list views is now stale
        self._set_threads(build_threads(await fetch_comments(self.num)))
        self.render_comments()

    def action_vote(self) -> None:
        """Vote on the whole change from the diff view (same VoteScreen as the list).

        A cast vote or a submit is the end of reviewing this change, so it closes the
        diff and hands the outcome out through dismiss(): the refresh the caller already
        owes on close then covers it, where calling after_vote() here would spend a
        second one. A cancelled or failed vote leaves the diff exactly where it was."""
        self.gmine.push_screen(VoteScreen(self.change), lambda ok: self.dismiss(ok) if ok else None)

    def action_toggle_reviewed(self) -> None:
        f = self.cur_file
        if not f or f == "/COMMIT_MSG":
            return
        if f in self.reviewed:
            self.reviewed.discard(f)
        else:
            self.reviewed.add(f)
        self._mark_commented_files()
        self._push_reviewed(f, f in self.reviewed)

    @work
    async def _push_reviewed(self, path: str, state: bool) -> None:
        if FAKE:
            return
        enc = urllib.parse.quote(path, safe="")
        try:
            if state:
                await rest_put(f"changes/{self.num}/revisions/{self.target}/files/{enc}/reviewed")
            else:
                await rest_delete(
                    f"changes/{self.num}/revisions/{self.target}/files/{enc}/reviewed"
                )
        except Exception as e:
            self.notify(f"reviewed flag: {e}", severity="error")

    def action_toggle_expand_comments(self) -> None:
        """Toggle every long comment on this change between truncated and full text.

        Truncation is baked into the built renderables, so the per-file cache has to go;
        the rebuild is off-thread (_build_comments) and keeps the highlighted thread."""
        self._expand_comments = not self._expand_comments
        self._comment_cache.clear()
        try:
            self._restore_comment_idx = self.query_one("#comments", ListView).index or 0
        except Exception:
            self._restore_comment_idx = 0
        self.render_comments()
        self.notify(
            "long comments expanded" if self._expand_comments else "long comments collapsed",
            timeout=1.5,
        )

    def _set_threads(self, threads: dict) -> None:
        self.threads = threads
        self._comment_cache.clear()  # rendered comments are stale once threads change

    @screen_safe
    def render_comments(self) -> None:
        self._mark_commented_files()  # keep the file-list 💬/✎ markers in sync
        lv = self.query_one("#comments", ListView)
        lv.clear()
        file = self.cur_file
        self._items = self.threads.get(file, [])
        if not self._items:
            lv.append(ListItem(Static(Text("no comments on this file", style="dim"))))
            return
        cached = self._comment_cache.get(file)
        if cached is not None:  # already built -> mount instantly
            self._mount_comments(file, cached)
            return
        # parsing Markdown for every comment is slow (esp. patchset-level threads with
        # long CI-bot messages); build off the UI thread so navigation stays responsive
        lv.append(ListItem(Static(Text("  loading comments…", style="dim"))))
        self._build_comments(file, list(self._items))

    @work(exclusive=True, group="render_comments")
    async def _build_comments(self, file: str, items: list) -> None:
        # Markdown parsing is CPU work: off the event loop
        rends = await asyncio.to_thread(lambda: [self._render_thread(th) for th in items])
        self._mount_comments(file, rends)

    @screen_safe
    def _mount_comments(self, file: str, rends: list) -> None:
        self._comment_cache[file] = rends
        if self.cur_file != file:  # user already navigated away; cache suffices
            return
        lv = self.query_one("#comments", ListView)
        lv.clear()
        # mount in small batches: mounting many comment widgets at once blocks the UI
        # for seconds (esp. patchset-level CI threads). Yield between batches so file
        # navigation stays responsive while the comments fill in.
        self._mount_batch(file, rends, 0)

    @screen_safe
    def _mount_batch(self, file: str, rends: list, i: int, size: int = 6) -> None:
        if self.cur_file != file:  # navigated away mid-mount -> stop
            return
        chunk = rends[i : i + size]
        if not chunk:
            self.call_after_refresh(self._init_comment_selection)
            return
        self.query_one("#comments", ListView).extend(ListItem(Static(r)) for r in chunk)
        self.set_timer(0.02, lambda: self._mount_batch(file, rends, i + size, size))

    @screen_safe
    def _init_comment_selection(self) -> None:
        lv = self.query_one("#comments", ListView)
        if not list(lv.query(ListItem)):
            return

        @screen_safe
        def sel() -> None:  # mark item 0 active (ListView skips the watcher for default index 0)
            items = list(lv.query(ListItem))  # re-query: a later render may have replaced them
            if not items:
                return
            # normally thread 0; after an e-rebuild, the thread that was highlighted
            idx = min(max(self._restore_comment_idx, 0), len(items) - 1)
            self._restore_comment_idx = 0
            lv.index = idx
            for k, it in enumerate(items):
                it.highlighted = k == idx
            # ListView skips Highlighted for the default index 0, so jump explicitly
            self._jump_current_thread()

        self.set_timer(0.05, sel)

    def _render_thread(self, th: list) -> Group | Panel:
        unresolved = thread_unresolved(th)
        ln = th[0].get("line")
        loc = f"L{ln}" if ln else "patchset"  # patchset-level comments have no line
        if unresolved:
            header = Text(f"● {loc}  unresolved", style="bold yellow")
        else:
            header = Text(f"✓ {loc}  resolved", style="bold #d6f5d6")
        root_ps = th[0].get("patch_set")
        if root_ps and self.ps and root_ps < self.ps:  # whole thread is from an older PS
            header.append(f"   ⟲ from PS{root_ps}", style="yellow")
        if any(c.get("is_draft") for c in th):
            header.append("   ✎ draft (unpublished)", style="bold magenta")
        parts: list = [header]
        for c in th:
            who = c.get("author", {}).get("name", "me")
            draft = c.get("is_draft")
            ps = c.get("patch_set")
            base_style = "bold magenta" if draft else "bold cyan"
            label = Text(who, style=base_style)
            if draft:
                label.append(" ✎draft", style="bold magenta")
            if ps and self.ps and ps < self.ps:  # mark comments on an older patchset
                label.append(f" (PS{ps})", style="yellow")
            label.append(":", style=base_style)
            parts.append(label)
            msg = (c.get("message", "") or "").strip()
            # long messages (CI-bot logs etc.) render as plain, truncated text — both
            # Markdown-parsing and laying out tall widgets block navigating to the
            # patchset-level comments for seconds. e expands every long comment in
            # place (still plain text — parsing stays off); g opens it in Gerrit.
            if len(msg) > COMMENT_MD_LIMIT or msg.count("\n") > 20:
                lines = msg.splitlines()
                if not self._expand_comments and len(lines) > COMMENT_MAX_LINES:
                    extra = len(lines) - COMMENT_MAX_LINES
                    msg = (
                        "\n".join(lines[:COMMENT_MAX_LINES])
                        + f"\n… (+{extra} more lines — e expands)"
                    )
                parts.append(Text(msg))
            else:
                parts.append(
                    ClickableMarkdown(linkify_md(mention_md(msg)))
                )  # md + @mention highlight; bare URLs clickable
        group = Group(*parts)
        if not unresolved:  # tint the whole resolved thread green
            return Panel(group, style="on #1e3d24", box=box.SIMPLE, padding=(0, 1))
        return group

    def _cur_thread(self) -> list | None:
        idx = self.query_one("#comments", ListView).index
        if idx is None or idx >= len(self._items):
            return None
        return self._items[idx]

    def action_switch(self) -> None:
        panes = [
            self.query_one("#files", ListView),
            self.query_one("#diffwrap", DiffView),
            self.query_one("#comments", ListView),
        ]
        cur = next((i for i, w in enumerate(panes) if w.has_focus), -1)
        panes[(cur + 1) % len(panes)].focus()

    def on_key(self, event: events.Key) -> None:
        # In the diff pane, ↑/↓ move the marked line (which 'c' comments on)
        if event.key in ("up", "down") and self.query_one("#diffwrap", DiffView).has_focus:
            self._nav_to(self._cur + (1 if event.key == "down" else -1))
            event.stop()

    def action_reply(self) -> None:
        th = self._cur_thread()
        if not th:
            self.notify("focus a comment thread first (Tab)", severity="warning")
            return
        last = th[-1]
        author = last.get("author", {}).get("name", "thread")
        self.gmine.push_screen(
            CommentScreen(f"Reply to {author}:", unresolved=thread_unresolved(th)),
            lambda r: self.apply_draft(th[0].get("line"), last["id"], r[0], r[1]) if r else None,
        )

    def _selection_line(self) -> int | None:
        """First new-file line of the current mouse selection in the diff (or None) —
        so commenting/suggesting on selected code anchors to the selection, not the
        keyboard cursor."""
        try:
            dv = self.query_one("#diffwrap", DiffView)
        except Exception:
            return None
        selr = self.selections.get(dv)
        if selr is None or selr.start is None or selr.end is None:
            return None
        y0, y1 = sorted((selr.start.y, selr.end.y))
        for r in range(y0, y1 + 1):
            i = r - 2  # rows 0,1 = header + blank
            if 0 <= i < len(self._row_nav) and self._row_nav[i] is not None:
                return self._row_nav[i]
        return None

    def action_new_comment(self) -> None:
        line = self._selection_line() or self._marked_line  # prefer the mouse selection
        if line is None:
            self.notify(
                "no line to comment on — focus the diff (Tab) and use ↑/↓", severity="warning"
            )
            return
        self.gmine.push_screen(
            CommentScreen(f"New comment on line {line}:", unresolved=True),
            lambda r: self.apply_draft(line, None, r[0], r[1]) if r else None,
        )

    def action_suggest(self) -> None:
        # open a comment pre-filled with the selected lines as a ```suggestion block
        # (Gerrit renders it as an applyable suggested edit; edit it to propose a change).
        # Pull the CLEAN new-side source for the marked rows — not the rendered selection
        # (which carries gutters, line numbers and the side-by-side duplication).
        dv = self.query_one("#diffwrap", DiffView)
        selr = self.selections.get(dv)
        if selr is None:
            self.notify("select code in the diff first (drag with the mouse)", severity="warning")
            return
        if selr.start is None or selr.end is None:  # select-all
            y0, y1 = 0, len(dv._lines) - 1
        else:
            y0, y1 = sorted((selr.start.y, selr.end.y))
        nav = self._row_nav
        new_lines = [
            nav[r - 2]
            for r in range(y0, y1 + 1)  # rows 0,1 = header + blank
            if 0 <= r - 2 < len(nav) and nav[r - 2] is not None
        ]
        code_by_new = {
            e[2]: e[3]
            for e in self._entries
            if e[0] in ("ctx", "add") and len(e) > 3 and e[2] is not None
        }
        code = "\n".join(code_by_new[n] for n in new_lines if n in code_by_new)
        if not code.strip():
            self.notify("select code lines (the new/right side) to suggest", severity="warning")
            return
        line = new_lines[0]
        body = f"```suggestion\n{code}\n```\n"
        self.gmine.push_screen(
            CommentScreen(
                f"Suggestion on line {line} (edit the code, then send):",
                value=body,
                unresolved=True,
            ),
            lambda r: self.apply_draft(line, None, r[0], r[1]) if r else None,
        )

    def action_toggle_resolved(self) -> None:
        th = self._cur_thread()
        if not th:
            self.notify("focus a comment thread first (Tab)", severity="warning")
            return
        unresolved = thread_unresolved(th)
        self.apply_draft(
            th[0].get("line"),
            th[-1]["id"],
            "Reopening" if not unresolved else "Done",
            not unresolved,
        )

    def action_resolve_all(self) -> None:
        n = sum(1 for ths in self.threads.values() for th in ths if thread_unresolved(th))
        if not n:
            self.notify("no unresolved comments")
            return
        self.gmine.push_screen(
            ConfirmScreen(
                f"Mark all {n} unresolved thread(s) resolved? "
                "(creates draft 'Done' replies — press p to publish)"
            ),
            lambda ok: self.resolve_all() if ok else None,
        )

    @work
    async def resolve_all(self) -> None:
        try:
            done = 0
            for file, ths in list(self.threads.items()):
                for th in ths:
                    if not thread_unresolved(th):
                        continue
                    line = th[0].get("line")
                    last = th[-1]["id"]
                    if FAKE:
                        _FAKE_COMMENTS.setdefault(file, []).append(
                            {
                                "id": f"draft-resolve-{done}",
                                "line": line,
                                "in_reply_to": last,
                                "author": {"name": "me"},
                                "message": "Done",
                                "unresolved": False,
                                "updated": "2099",
                                "is_draft": True,
                            }
                        )
                    else:
                        body = {
                            "path": file,
                            "message": "Done",
                            "unresolved": False,
                            "in_reply_to": last,
                        }
                        if line is not None:
                            body["line"] = line
                        await rest_put(f"changes/{self.num}/revisions/current/drafts", body)
                    done += 1
        except Exception as e:
            self.notify(f"resolve-all failed: {e}", severity="error")
            return
        self.notify(f"marked {done} thread(s) resolved (draft) · press p to publish")
        NET.drafts.invalidate()
        self._set_threads(build_threads(await fetch_comments(self.num)))
        self.render_comments()
        self._mark_commented_files()

    @work
    async def apply_draft(
        self, line: int | None, in_reply_to: str, message: str, unresolved: bool
    ) -> None:
        try:
            if FAKE:
                _FAKE_COMMENTS.setdefault(self.cur_file, []).append(
                    {
                        "id": f"draft-{len(_FAKE_COMMENTS.get(self.cur_file, []))}",
                        "line": line,
                        "in_reply_to": in_reply_to,
                        "author": {"name": "me"},
                        "message": message,
                        "unresolved": unresolved,
                        "updated": "2099",
                        "is_draft": True,
                    }
                )
            else:
                body = {"path": self.cur_file, "message": message, "unresolved": unresolved}
                if in_reply_to is not None:
                    body["in_reply_to"] = in_reply_to  # omit -> new root comment
                if line is not None:
                    body["line"] = line
                await rest_put(f"changes/{self.num}/revisions/current/drafts", body)
        except Exception as e:
            self.notify(f"draft failed: {e}", severity="error")
            return
        self.notify("draft saved · press p to publish")
        NET.drafts.invalidate()
        self._set_threads(build_threads(await fetch_comments(self.num)))
        self.render_comments()
        self._mark_commented_files()

    @work
    async def publish(self) -> None:
        try:
            if FAKE:
                for items in _FAKE_COMMENTS.values():
                    for c in items:
                        c["is_draft"] = False
            else:
                await rest_post(
                    f"changes/{self.num}/revisions/current/review",
                    {"drafts": "PUBLISH_ALL_REVISIONS"},
                )
        except Exception as e:
            self.notify(f"publish failed: {e}", severity="error")
            return
        self.notify("drafts published ✓")
        self.gmine._auto_snooze_commented([self.num])
        NET.drafts.invalidate()
        self._set_threads(build_threads(await fetch_comments(self.num)))
        self.render_comments()

    def action_publish(self) -> None:
        self.publish()

    def action_withdraw(self) -> None:
        n = sum(1 for ths in self.threads.values() for th in ths for c in th if c.get("is_draft"))
        if not n:
            self.notify("no drafts to withdraw")
            return
        self.gmine.push_screen(
            ConfirmScreen(
                f"Withdraw (delete) all {n} unpublished draft(s)? This cannot be undone."
            ),
            lambda ok: self.withdraw_drafts() if ok else None,
        )

    @work
    async def withdraw_drafts(self) -> None:
        try:
            if FAKE:
                for path in list(_FAKE_COMMENTS):
                    _FAKE_COMMENTS[path] = [
                        c for c in _FAKE_COMMENTS[path] if not c.get("is_draft")
                    ]
            else:
                for items in (await rest(f"changes/{self.num}/drafts")).values():
                    for c in items:
                        ps = c.get("patch_set", self.ps)
                        await rest_delete(f"changes/{self.num}/revisions/{ps}/drafts/{c['id']}")
        except Exception as e:
            self.notify(f"withdraw failed: {e}", severity="error")
            return
        self.notify("all drafts withdrawn")
        NET.drafts.invalidate()
        self._set_threads(build_threads(await fetch_comments(self.num)))
        self.render_comments()

    def _goto_comment_line(self) -> None:
        th = self._cur_thread()
        if not th:
            return
        line = th[0].get("line")
        row = self._line_rows.get(line)
        if row is None:
            self.notify(f"line {line} isn't in the shown diff", severity="warning")
            return
        dw = self.query_one("#diffwrap", DiffView)
        dw.scroll_to(y=max(0, row - 3), animate=False)
        dw.focus()

    def action_copy_menu(self) -> None:
        """y — same clipboard menu as the list view, plus the selected file's path."""
        opts = copy_options(self.change)
        if self.cur_file and self.cur_file != "/COMMIT_MSG":
            opts.insert(0, ("File path", self.cur_file))
        self.gmine.push_screen(CopyScreen(opts), lambda v: self.gmine._do_copy(v) if v else None)

    def action_open_file_web(self) -> None:
        """g — open the current file in the Gerrit web UI, at the selected line."""
        if not self.cur_file or self.cur_file == "/COMMIT_MSG":
            return
        anchor = f"#{self._marked_line}" if self._marked_line else ""
        open_url(f"{gerrit_url(self.num)}/{self.target}/{self.cur_file}{anchor}")

    def _focus_diff(self) -> None:
        try:
            self.query_one("#diffwrap", DiffView).focus()
        except Exception:
            pass

    @on(ListView.Selected, "#comments")
    def _comment_selected(self, event: ListView.Selected) -> None:
        self._goto_comment_line()

    @on(ListView.Selected, "#files")
    def _file_selected(self, event: ListView.Selected) -> None:
        self._focus_diff()  # Enter on a file moves into the diff pane

    def action_enter(self) -> None:  # fallback when neither list is focused
        if self.query_one("#comments", ListView).has_focus:
            self._goto_comment_line()
        else:
            self._focus_diff()


# --------------------------------------------------------------------------- app

# What VoteScreen dismisses with when the change was submitted rather than voted on.
# Truthy like the vote path's True, so an `if ok:` caller behaves as before, but it
# tells app.after_vote to refresh the whole ancestor chain the submit landed.
SUBMITTED = "submitted"


def vote_desc(labels: dict) -> str:
    """One-line description of a labels dict — 'CR +2 MCV +1', abbreviated exactly like
    the list's vote columns. Used as the bulk [v]ote action's description."""

    def fmt(v: int) -> str:
        return "0" if v == 0 else f"{v:+d}"

    return " ".join(f"{_LABEL_ABBR.get(k, k)} {fmt(v)}" for k, v in labels.items())


# --------------------------------------------- optimistic repaint after a write
# Gerrit's secondary index lags the write. Every action worker fires its targeted
# refresh the moment the POST returns — measured at 0–1s in ~/.cache/gmine/net.log —
# and the query routinely answers from the *pre-write* index, so the row repaints the
# value it already had. The action looks swallowed: you vote again, then reach for
# Ctrl+R (net.log, 06:35: two identical Code-Review POSTs 4s apart, then a manual
# reload).
#
# The POST's 2xx already told us what landed, so paint it from that and let the
# refresh already in flight correct it if the server ever disagrees. Costs no extra
# request, which is the whole point — a re-query-until-fresh loop would add one per
# action to a budget that is already under scrutiny.
#
# All three return a *copy*; the refresh replaces the row wholesale either way.
def with_local_votes(change: dict, labels: dict, me: str) -> dict:
    """`change` with `me`'s `labels` merged into currentPatchSet.approvals.

    Values are stringified because that is what the ssh query returns ("1", "-2") and
    what votes_cell/my_vote int() back; `by.username` is what both match on."""
    if not labels or not me:
        return change
    ps = dict(change.get("currentPatchSet") or {})
    # drop my previous vote on each label being set — Gerrit replaces, it doesn't stack
    kept = [
        a
        for a in ps.get("approvals", [])
        if not (a.get("type") in labels and (a.get("by") or {}).get("username") == me)
    ]
    ps["approvals"] = kept + [
        {"type": t, "value": str(v), "by": {"username": me}} for t, v in labels.items()
    ]
    return {**change, "currentPatchSet": ps}


def with_local_gated_submit(change: dict, me: str) -> dict:
    """`change` carrying the `gated-submit:` trigger comment on its current patchset,
    so the row shows ' gating ' as soon as the comment is posted.

    Shaped exactly like a Gerrit comment, because gated_trigger_ps parses the
    'Patch Set N:' prefix back out of the message to decide which patchset it sits on."""
    cur = _cur_ps(change)
    if cur is None:
        return change
    cmt = {
        "reviewer": {"username": me} if me else {},
        "message": f"Patch Set {cur}:\n\n{GATED_SUBMIT_COMMENT}",
    }
    return {**change, "comments": [*list(change.get("comments") or []), cmt]}


def with_local_merged(change: dict) -> dict:
    """`change` marked MERGED, so _patch_changes drops it out of the open-only views.

    Gerrit's submit is synchronous — a 2xx means it landed, parents included — so this
    is the same answer the refresh brings, seconds earlier."""
    return {**change, "status": "MERGED"}


class VoteScreen(InGmine, ModalScreen):
    """Set Code-Review / Owner (Ignore-Ownership) / MCV (Medium-Chain-Verified) votes,
    or submit the change.

    Opened on a marked selection (`nums` longer than one) the same dialog becomes a bulk
    vote: it dismisses with the chosen labels instead of posting them itself, so the list
    can send them through `_bulk_review` — row-pending markers, per-change error
    reporting and one targeted refresh, exactly like [o]/[a]. Submitting stays
    single-change: [s] already classifies gates and parents across a selection, which
    this dialog cannot, so the button is only offered for one change."""

    CSS = """
    VoteScreen { align: center middle; }
    #votebox { width: 80; height: auto; border: thick $accent; background: $surface; padding: 1 2; }
    #votebox Horizontal { height: auto; align: center middle; margin-top: 1; }
    #votebox Button { margin: 0 1; min-width: 6; }
    """
    AUTO_FOCUS = "#send"
    BINDINGS = remap_keys(
        scope="vote",
        bindings=[
            Binding("escape", "dismiss", "Cancel"),
            Binding("left", "nav(-1)", "←", show=False),
            Binding("right", "nav(1)", "→", show=False),
            Binding("up", "switch_row(-1)", "Row", show=False),
            Binding("down", "switch_row(1)", "Row", show=False),
        ],
    )

    def __init__(self, change: dict, nums: list[int] | None = None) -> None:
        super().__init__()
        self.change = change
        # every change the vote lands on; `change` is only the one whose subject/labels
        # the dialog shows (the cursor's row when it is part of the selection)
        self.nums = list(nums) if nums else [change["number"]]
        self.bulk = len(self.nums) > 1
        self._confirm = False
        self.cr: int | None = None
        self.owner: int | None = None
        self.mcv: int | None = None
        self._row_sel = "cr"  # which row ←/→ adjusts (↑/↓ switches)

    # button id -> (value, selected-variant); unselected buttons are "default" (grey)
    CR_SEL = {
        "crm2": (-2, "error"),
        "crm1": (-1, "error"),
        "cr0": (0, "primary"),
        "crp1": (1, "success"),
        "crp2": (2, "success"),
    }
    OW_SEL = {"ow0": (0, "primary"), "owp1": (1, "success")}
    MCV_SEL = {
        "mcvm1": (-1, "error"),
        "mcv0": (0, "primary"),
        "mcvp1": (1, "success"),
        "mcvp2": (2, "success"),
    }
    ROWS = {
        "cr": ["crm2", "crm1", "cr0", "crp1", "crp2"],
        "ow": ["ow0", "owp1"],
        "mcv": ["mcvm1", "mcv0", "mcvp1", "mcvp2"],
    }
    # per-row plumbing: attribute name, button->(val,variant) map, index of the "0" button
    _ROW_META = {"cr": ("cr", CR_SEL, 2), "ow": ("owner", OW_SEL, 0), "mcv": ("mcv", MCV_SEL, 1)}

    def _avail_rows(self) -> list:
        rows = ["cr"]
        if OWNER_COLUMN:
            rows.append("ow")
        if MCV_COLUMN:
            rows.append("mcv")
        return rows

    def compose(self) -> ComposeResult:
        with Vertical(id="votebox"):
            if self.bulk:
                shown = " ".join(f"#{n}" for n in self.nums[:10])
                yield Label(
                    f"{len(self.nums)} selected changes  ·  "
                    + shown
                    + (" …" if len(self.nums) > 10 else "")
                )
            else:
                yield Label(f"#{self.change['number']}  ·  {self.change.get('subject', '')[:62]}")
            yield Label("▸ Code-Review", id="lbl-cr")
            with Horizontal():
                for lbl, bid in [
                    ("-2", "crm2"),
                    ("-1", "crm1"),
                    ("0", "cr0"),
                    ("+1", "crp1"),
                    ("+2", "crp2"),
                ]:
                    yield Button(lbl, id=bid, variant="default")
            if OWNER_COLUMN:
                yield Label("  Owner", id="lbl-ow")
                with Horizontal():
                    yield Button("0", id="ow0", variant="default")
                    yield Button("+1", id="owp1", variant="default")
            if MCV_COLUMN:
                yield Label("  Medium-Chain-Verified", id="lbl-mcv")
                with Horizontal():
                    for lbl, bid in [
                        ("-1", "mcvm1"),
                        ("0", "mcv0"),
                        ("+1", "mcvp1"),
                        ("+2", "mcvp2"),
                    ]:
                        yield Button(lbl, id=bid, variant="default")
            yield Static("", id="sel")
            hint = "←/→ pick vote · ↑/↓ switch row · Enter send · Esc cancel"
            if self.bulk:
                hint += "\nthe vote goes to every selected change · submit with [s]"
            yield Static(Text(hint, style="dim"))
            with Horizontal():
                yield Button(
                    "Send vote" + (f" ×{len(self.nums)}" if self.bulk else ""),
                    id="send",
                    variant="success",
                )
                if not self.bulk:
                    yield Button("Submit (merge)", id="submit", variant="warning")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self._refresh_sel()

    _ROW_TITLE = {"cr": "Code-Review", "ow": "Owner", "mcv": "Medium-Chain-Verified"}

    def action_switch_row(self, delta: int = 1) -> None:
        rows = self._avail_rows()
        if len(rows) < 2:
            return
        self._row_sel = rows[(rows.index(self._row_sel) + delta) % len(rows)]
        for r in rows:
            self.query_one(f"#lbl-{r}", Label).update(
                ("▸ " if self._row_sel == r else "  ") + self._ROW_TITLE[r]
            )

    def action_nav(self, delta: int) -> None:
        attr, sel, zero_idx = self._ROW_META[self._row_sel]
        ids = self.ROWS[self._row_sel]
        cur_val = getattr(self, attr)
        cur_idx = next((i for i, b in enumerate(ids) if sel[b][0] == cur_val), zero_idx)
        # the first arrow press lands on 0
        new_idx = cur_idx if cur_val is None else max(0, min(len(ids) - 1, cur_idx + delta))
        bid = ids[new_idx]
        setattr(self, attr, sel[bid][0])
        self._mark(sel, bid)
        self._refresh_sel()

    def _refresh_sel(self) -> None:
        def fmt(v: int) -> str:
            return "—" if v is None else ("0" if v == 0 else f"{v:+d}")

        parts = [f"CR {fmt(self.cr)}"]
        if OWNER_COLUMN:
            parts.append(f"Owner {fmt(self.owner)}")
        if MCV_COLUMN:
            parts.append(f"MCV {fmt(self.mcv)}")
        self.query_one("#sel", Static).update("Selected:  " + "   ".join(parts))

    def _mark(self, sel: dict, chosen: str) -> None:
        for bid, (_v, var) in sel.items():
            self.query_one(f"#{bid}", Button).variant = var if bid == chosen else "default"

    @on(Button.Pressed)
    def pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "cancel":
            self.dismiss(False)
        elif bid in self.CR_SEL:
            self.cr = self.CR_SEL[bid][0]
            self._mark(self.CR_SEL, bid)
            self._refresh_sel()
        elif bid in self.OW_SEL:
            self.owner = self.OW_SEL[bid][0]
            self._mark(self.OW_SEL, bid)
            self._refresh_sel()
        elif bid in self.MCV_SEL:
            self.mcv = self.MCV_SEL[bid][0]
            self._mark(self.MCV_SEL, bid)
            self._refresh_sel()
        elif bid == "send":
            labels: dict = {}
            if self.cr is not None:
                labels["Code-Review"] = self.cr
            if self.owner is not None:
                labels[OWNER_LABEL] = self.owner
            if self.mcv is not None:
                labels[MCV_LABEL] = self.mcv
            if not labels:
                self.notify("select a vote first")
            elif self.bulk:
                self.dismiss(labels)  # the list posts them via _bulk_review
            else:
                self.cast(labels)
        elif bid == "submit":
            if not self._confirm:  # two-press confirm before merging
                self._confirm = True
                event.button.label = "Confirm submit!"
                event.button.variant = "error"
            else:
                self.do_submit()

    @work
    async def cast(self, labels: dict) -> None:
        if FAKE:
            self.gmine.notify(f"(fake) {labels}")
            self.dismiss(True)
            return
        try:
            await rest_post(
                f"changes/{self.change['number']}/revisions/current/review", {"labels": labels}
            )
            self.gmine.notify(f"voted {labels} on #{self.change['number']}")
            # paint the vote before dismissing: after_vote's refresh fires ~1s from here
            # and the index is usually still behind it
            self.gmine.paint_local_votes([self.change["number"]], labels)
            self.dismiss(True)
        except Exception as e:
            self.gmine.notify(f"vote failed: {e}", severity="error")
            self.dismiss(False)

    @work
    async def do_submit(self) -> None:
        if FAKE:
            self.gmine.notify("(fake) submit")
            self.dismiss(SUBMITTED)
            return
        try:
            await rest_post(f"changes/{self.change['number']}/submit", {})
            self.gmine.notify(f"submitted #{self.change['number']}")
            # SUBMITTED (truthy, like the vote path's True) tells the caller to refresh
            # the whole ancestor chain — a submit lands the parents too
            self.dismiss(SUBMITTED)
        except Exception as e:
            self.gmine.notify(f"submit failed: {e}", severity="error")
            self.dismiss(False)


class ReviewerSuggester(Suggester):
    """Autocomplete reviewer usernames/emails via Gerrit suggest_reviewers."""

    def __init__(self, num: int) -> None:
        super().__init__(use_cache=True, case_sensitive=False)
        self.num = num

    async def get_suggestion(self, value: str) -> str | None:
        if len(value) < 2:
            return None

        async def query() -> str | None:
            try:
                data = await rest(
                    f"changes/{self.num}/suggest_reviewers?q={urllib.parse.quote(value)}&n=8"
                )
            except Exception:
                return None
            for item in data:
                acc = item.get("account") or {}
                for cand in (acc.get("username"), acc.get("email")):
                    if cand and cand.lower().startswith(value.lower()):
                        return cand
            return None

        return await query()


async def account_complete(part: str) -> str | None:
    """Resolve a name/username prefix to the account's email (or username)."""
    try:
        data = await rest(f"accounts/?q={urllib.parse.quote(part)}&n=8&o=DETAILS")
    except Exception:
        return None
    low = part.lower()
    for a in data:  # prefer an email that prefix-matches (ghost text)
        em = a.get("email")
        if em and em.lower().startswith(low):
            return em
    for a in data:  # else a username prefix-match -> its email
        if (a.get("username") or "").lower().startswith(low):
            return a.get("email") or a.get("username")
    return None


class MentionSuggester(Suggester):
    """Autocomplete '@<partial>' to '@<email>' in comments (Gerrit mention -> notifies)."""

    def __init__(self) -> None:
        super().__init__(use_cache=True, case_sensitive=False)

    async def get_suggestion(self, value: str) -> str | None:
        at = value.rfind("@")
        if at == -1:
            return None
        partial = value[at + 1 :]
        if len(partial) < 2 or " " in partial or "@" in partial:  # need a bare partial after @
            return None
        email = await account_complete(partial)
        return value[: at + 1] + email if email else None


class CommentScreen(ModalScreen):
    """Multiline comment editor; Ctrl+S sends, Tab completes @mentions."""

    AUTO_FOCUS = "#ctext"
    CSS = """
    CommentScreen { align: center middle; }
    #cmbox { width: 90; height: auto; border: thick $accent; background: $surface; padding: 1 2; }
    #ctext { height: 12; margin-top: 1; }
    #cmbox .hint { color: $text-muted; }
    """
    BINDINGS = remap_keys(
        scope="comment",
        bindings=[
            Binding("escape", "dismiss", "Cancel"),
            Binding("ctrl+s", "submit", "Send"),
            Binding("ctrl+j", "submit", "Send", show=False),
            Binding("ctrl+enter", "submit", "Send", show=False),
            Binding("ctrl+r", "toggle_resolved", "Resolved toggle"),
        ],
    )

    def __init__(
        self, prompt: str, value: str = "", unresolved: bool = True, resolvable: bool = True
    ) -> None:
        super().__init__()
        self.prompt = prompt
        self.value = value
        self.unresolved = unresolved
        self.resolvable = resolvable

    def compose(self) -> ComposeResult:
        with Vertical(id="cmbox"):
            yield Label(self.prompt)
            yield TextArea(self.value, id="ctext")
            if self.resolvable:
                yield Static(self._status(), id="cmstatus")
            yield Static(
                Text(
                    "@name+Tab mention · Ctrl+R resolved · Ctrl+S/Ctrl+Enter send · Esc cancel",
                    style="dim",
                ),
                classes="hint",
            )

    def _status(self) -> Text:
        return (
            Text("● will leave the thread UNRESOLVED", style="bold yellow")
            if self.unresolved
            else Text("✓ will mark the thread RESOLVED", style="bold green")
        )

    def action_toggle_resolved(self) -> None:
        if not self.resolvable:
            return
        self.unresolved = not self.unresolved
        self.query_one("#cmstatus", Static).update(self._status())

    def action_submit(self) -> None:
        txt = self.query_one("#ctext", TextArea).text.strip()
        self.dismiss((txt, self.unresolved) if txt else None)

    async def on_key(self, event: events.Key) -> None:
        if event.key in ("ctrl+enter", "ctrl+j"):  # Ctrl+Enter (foot=ctrl+enter, others=LF) -> send
            event.prevent_default()
            event.stop()
            self.action_submit()
            return
        if event.key != "tab":
            return
        ta = self.query_one("#ctext", TextArea)
        row, col = ta.cursor_location
        try:
            line = ta.document.get_line(row)[:col]
        except Exception:
            return
        mt = re.search(r"@([\w.-]{2,})$", str(line))
        if not mt:
            return
        event.prevent_default()
        event.stop()
        full = await account_complete(mt.group(1))  # quick lookup (sub-second)
        if full and full.lower() != mt.group(1).lower():
            ta.insert(full[len(mt.group(1)) :])


class QuerySuggester(Suggester):
    """Ghost-text completion for Gerrit query operators/values (last token)."""

    OPS = [
        "owner:",
        "reviewer:",
        "cc:",
        "assignee:",
        "-owner:",
        "-reviewer:",
        "-cc:",
        "status:",
        "is:",
        "-is:",
        "branch:",
        "project:",
        "repo:",
        "topic:",
        "intopic:",
        "file:",
        "path:",
        "message:",
        "label:",
        "hashtag:",
        "after:",
        "before:",
        "age:",
        "limit:",
        "star:",
        "has:",
    ]
    VALS = {
        "status:": ["open", "merged", "abandoned", "closed"],
        "is:": [
            "open",
            "closed",
            "merged",
            "abandoned",
            "wip",
            "mergeable",
            "submittable",
            "reviewer",
            "owner",
            "cc",
            "starred",
            "watched",
        ],
        "-is:": ["wip", "mergeable", "submittable", "reviewer", "owner", "cc"],
        "has:": ["draft", "star", "edit", "unresolved", "attention"],
    }
    SELF_OPS = ("owner:", "reviewer:", "cc:", "assignee:", "-owner:", "-reviewer:", "-cc:")

    def __init__(self) -> None:
        super().__init__(use_cache=True, case_sensitive=False)

    async def get_suggestion(self, value: str) -> str | None:
        if not value or value.endswith(" "):
            return None
        head, _, tok = value.rpartition(" ")
        prefix = f"{head} " if head else ""
        low = tok.lower()
        for op in self.SELF_OPS:  # owner:/reviewer:/cc:/assignee: values
            if low.startswith(op):
                part = tok[len(op) :]
                if not part:
                    return None  # just typed the operator
                if "self".startswith(part.lower()):
                    return prefix + op + "self"
                acct = await self._account(part)  # live account lookup
                return prefix + op + acct if acct else None
        for op, vals in self.VALS.items():  # status:/is:/has: values
            if low.startswith(op) and len(low) > len(op):
                part = low[len(op) :]
                for v in vals:
                    if v.startswith(part):
                        return prefix + op + v
        for op in self.OPS:  # operator completion
            if op != low and op.startswith(low):
                return prefix + op
        return None

    async def _account(self, part: str) -> str | None:
        if len(part) < 2:
            return None

        async def q() -> str | None:
            try:
                data = await rest(f"accounts/?q={urllib.parse.quote(part)}&n=8&o=DETAILS")
            except Exception:
                return None
            for a in data:
                for cand in (a.get("username"), a.get("email")):
                    if cand and cand.lower().startswith(part.lower()):
                        return cand
            return None

        return await q()


class InputScreen(ModalScreen):
    """One-line text prompt (e.g. reviewer username); returns the value or None."""

    AUTO_FOCUS = "#inp"
    CSS = """
    InputScreen { align: center middle; }
    #ibox { width: 72; height: auto; border: thick $accent; background: $surface; padding: 1 2; }
    #ibox Input { width: 1fr; height: 3; border: tall $accent; margin-top: 1; }
    #ibox .hint { color: $text-muted; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel")]

    def __init__(
        self, prompt: str, suggester: Suggester | None = None, hint: str = "", value: str = ""
    ) -> None:
        super().__init__()
        self.prompt = prompt
        self.suggester = suggester
        self.hint = hint
        self.value = value

    def compose(self) -> ComposeResult:
        with Vertical(id="ibox"):
            yield Label(self.prompt)
            yield Input(self.value, id="inp", suggester=self.suggester)
            if self.hint:
                yield Static(Text(self.hint, style="dim"), classes="hint")

    def on_mount(self) -> None:
        self.query_one("#inp", Input).focus()

    def on_key(self, event: events.Key) -> None:
        # Tab accepts the autocomplete ghost suggestion (like Right-arrow does)
        if event.key == "tab":
            inp = self.query_one("#inp", Input)
            if inp._suggestion and len(inp._suggestion) > len(inp.value):
                inp.value = inp._suggestion
                inp.cursor_position = len(inp.value)
                event.prevent_default()
                event.stop()

    @on(Input.Submitted, "#inp")
    def submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip() or None)


class LoadingScreen(InGmine, ModalScreen):
    """Blocking overlay with a spinner while a search runs (Esc to bail)."""

    CSS = """
    LoadingScreen { align: center middle; background: $background 50%; }
    LoadingScreen #lbox { width: auto; height: auto; padding: 1 4; border: thick $accent;
                          background: $surface; content-align: center middle; }
    LoadingScreen LoadingIndicator { width: auto; height: 1; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel")]

    def __init__(self, label: str = "Searching…") -> None:
        super().__init__()
        self._label = label

    def compose(self) -> ComposeResult:
        with Vertical(id="lbox"):
            yield Label(f"🔍 {self._label}")
            yield LoadingIndicator()

    def on_unmount(self) -> None:  # Esc or programmatic close -> drop the ref
        if getattr(self.app, "_search_modal", None) is self:
            self.gmine._search_modal = None


class ConfirmScreen(ModalScreen):
    """Yes/No confirmation; returns True/False."""

    CSS = """
    ConfirmScreen { align: center middle; }
    #cbox { width: 72; height: auto; border: thick $warning; background: $surface; padding: 1 2; }
    #cbox Horizontal { height: auto; align: center middle; margin-top: 1; }
    #cbox Button { margin: 0 1; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel"), Binding("y", "yes", "Yes")]

    def __init__(self, prompt: str) -> None:
        super().__init__()
        self.prompt = prompt

    def compose(self) -> ComposeResult:
        with Vertical(id="cbox"):
            yield Label(self.prompt)
            with Horizontal():
                yield Button("Yes", id="yes", variant="error")
                yield Button("No", id="no")

    @on(Button.Pressed)
    def pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_yes(self) -> None:
        self.dismiss(True)


class ChoiceScreen(ModalScreen):
    """A prompt with more than two answers: dismisses with the chosen button id, or None
    on Escape. ConfirmScreen is deliberately left alone — its callers thread a bool
    through `if ok else`, which cannot carry a third answer.

    Its one caller asks an *irreversible* question (a Jira move) from a modal that is
    pushed asynchronously — seconds after the keypress that submitted, once the status
    GET comes back. So the safe answer, not the common one, is the one a blind keystroke
    gets. Three things enforce that, each of which turned a cancel into a closed ticket
    (CMK-39101, closed 0.7 s after its modal appeared):

    * the LAST choice is focused on mount — callers put the harmless answer there, so
      the Enter that was meant for the list underneath does nothing;
    * Left/Right/Tab **clamp** at the ends instead of wrapping: one arrow past Cancel
      used to land back on the destructive first button, one Enter from closing it;
    * nothing is answered at all for ARM_AFTER seconds after mount, which covers the
      keystroke already on its way when the modal lands.

    The destructive choice stays first (leftmost, red) — it reads as the subject of the
    question; it just is not what the keyboard hands you."""

    # Long enough to swallow a keystroke aimed at the screen underneath, short enough
    # not to feel like the modal is ignoring you. The real close came in at ~0.7 s.
    ARM_AFTER = 1.0
    CSS = """
    ChoiceScreen { align: center middle; }
    #chbox { width: 72; height: auto; border: thick $warning; background: $surface; padding: 1 2; }
    #chbox Horizontal { height: auto; align: center middle; margin-top: 1; }
    #chbox Button { margin: 0 1; }
    """
    # Screen-local actions, and not the obvious "app.focus_next": GmineApp.check_action
    # switches off every app-namespaced action while a modal is up (the modal owns the
    # keyboard), which is also why Textual's built-in Tab binding — itself app.focus_next
    # — does nothing in gmine's modals. A binding whose action is disabled is silently a
    # no-op, so the arrows looked bound and were dead. These stay inside the screen.
    BINDINGS = [
        Binding("escape", "dismiss", "Cancel"),
        Binding("left", "prev", "Prev", show=False),
        Binding("right", "next", "Next", show=False),
        Binding("shift+tab", "prev", "Prev", show=False),
        Binding("tab", "next", "Next", show=False),
    ]

    def __init__(self, prompt: str, choices: list[tuple[str, str]]) -> None:
        super().__init__()
        self.prompt = prompt
        self.choices = choices
        self._armed = False

    def compose(self) -> ComposeResult:
        with Vertical(id="chbox"):
            yield Label(self.prompt)
            with Horizontal():
                for i, (cid, label) in enumerate(self.choices):
                    yield Button(
                        label,
                        id=cid,
                        variant="error"
                        if i == 0
                        else "primary"
                        if i == len(self.choices) - 1
                        else "default",
                    )

    def on_mount(self) -> None:
        if self.choices:
            self.query_one(f"#{self.choices[-1][0]}", Button).focus()
        if self.ARM_AFTER > 0:
            self.set_timer(self.ARM_AFTER, self._arm)
        else:  # a zero timer is a division by zero in Textual
            self._arm()

    def _arm(self) -> None:
        self._armed = True

    def _focus(self, i: int) -> None:
        """Focus choice `i`, clamped — deliberately NOT focus_next/focus_previous, whose
        wrap-around puts the destructive first button one keypress from the last one."""
        if self.choices:
            i = max(0, min(i, len(self.choices) - 1))
            self.query_one(f"#{self.choices[i][0]}", Button).focus()

    def _index(self) -> int:
        ids = [cid for cid, _ in self.choices]
        cur = getattr(self.focused, "id", None)
        return ids.index(cur) if cur in ids else len(ids) - 1

    def action_next(self) -> None:
        self._focus(self._index() + 1)

    def action_prev(self) -> None:
        self._focus(self._index() - 1)

    def action_dismiss(self, result: object = None) -> None:  # type: ignore[override]
        # Escape is harmless, but it still throws the question away — inside the arm
        # window that would be a stray key silently skipping a ticket, so it waits too.
        if self._armed:
            self.dismiss(result)

    @on(Button.Pressed)
    def pressed(self, event: Button.Pressed) -> None:
        if self._armed:
            self.dismiss(event.button.id)


# Sentinel job name for the combined entry; not a real Jenkins job.
HEAVY_ALL = "*heavy"

# Jobs the "all heavy tests" entry fires together: the expensive system/e2e runs
# that the per-change CV does not start by itself. Override with `heavy_jobs`.
HEAVY_JOBS = [
    "test-system-gui-pro",
    "test-system-gui-crawl",
    "test-system-gui-cloud",
    "test-system-gui-ultimate",
    "test-system-gui-crawl-xss",
    "test-plugins-siteless",
    "test-system-singlesite-ultimate",
]
if CFG.get("heavy_jobs"):
    HEAVY_JOBS = [str(j) for j in CFG["heavy_jobs"]]

# (job-name, friendly label) for `start: <job>` triggers — from the Gerrit dropdown.
CI_JOBS = [
    # --- curated favourites (kept at top for quick access) ---
    ("test-gerrit", "Gerrit (cv)"),
    ("test-system-gui-pro", "System GUI (Pro) - Full run"),
    ("test-system-gui-crawl", "System GUI crawl (Pro)"),
    ("test-unit-all", "All unit test"),
    # --- rest, in Gerrit dropdown order ---
    ("trigger-test-agent-plugin-unit", "Agent plugin Unit"),
    ("testbuild", "All Distro Packages"),
    ("build-cmk-distro-package", "Build Package (Pro Ubuntu-24.04)"),
    ("build-cmk-distro-package-ultimate", "Build Package (Ultimate Ubuntu-24.04)"),
    ("update-architecture-documentation", "Build and update architecture docs"),
    ("test-integration-docker", "Docker image integration"),
    ("test-github-actions", "GitHub Actions"),
    ("test-lint-repository", "Lint repository"),
    ("build-linux-agent-updater", "Linux Agent Updater"),
    ("trigger-pre-submit-test-cascade-medium", "Medium Chain"),
    ("test-plugins-siteless", "Plugins (siteless)"),
    ("test-system-redfish", "System (Redfish)"),
    ("test-system-gui-cloud", "System GUI (Cloud) - Limited run"),
    ("test-system-gui-ultimate", "System GUI (Ultimate) - Limited run"),
    ("test-system-gui-crawl-xss", "System GUI crawl XSS"),
    ("test-system-multisite-community", "System Multisite (Community)"),
    ("test-system-multisite-pro", "System Multisite (Pro)"),
    ("test-system-multisite-ultimatemt", "System Multisite (Ultimate multi-tenancy)"),
    ("test-system-multisite-ultimate", "System Multisite (Ultimate)"),
    ("test-system-plugins-piggyback", "System Plugins (piggyback)"),
    ("test-system-plugins", "System Plugins (site)"),
    ("test-system-relay", "System Relay"),
    ("test-system-singlesite-cloud", "System Singlesite (Cloud)"),
    ("test-system-singlesite-community", "System Singlesite (Community)"),
    ("test-system-singlesite-single-node", "System Singlesite (Pro non-root Docker)"),
    ("test-system-singlesite-pro", "System Singlesite (Pro)"),
    ("test-system-singlesite-ultimatemt", "System Singlesite (Ultimate with multi-tenancy)"),
    ("test-system-singlesite-ultimate", "System Singlesite (Ultimate)"),
    ("test-system-update-cloud", "System Update (Cloud)"),
    ("test-system-update-community-pro", "System Update (Community to Pro)"),
    ("test-system-update-community-ultimate", "System Update (Community to Ultimate)"),
    ("test-system-update-community", "System Update (Community)"),
    ("test-system-update-pro-ultimatemt", "System Update (Pro to Ultimate with multi-tenancy)"),
    ("test-system-update-pro-ultimate", "System Update (Pro to Ultimate)"),
    ("test-system-update-pro", "System Update (Pro)"),
    ("test-system-update", "System Update (Pro) all distros"),
    ("test-system-update-ultimatemt", "System Update (Ultimate multi-tenancy)"),
    ("test-system-update-ultimate", "System Update (Ultimate)"),
    ("test-system-mk-oracle", "System mk-oracle"),
    ("test-werks", "Werk tests"),
    ("winagt-build", "Windows Agent (Signing)"),
    ("winagt-build-linux", "Windows Agent Artifacts (Linux)"),
    ("winagt-build-cmk-agent-ctl", "Windows Agent Controller (Rust)"),
    ("winagt-test-integration", "Windows Agent Integration"),
    ("winagt-build-modules-linux", "Windows Agent Python Modules (Linux)"),
    ("winagt-test-mk-oracle", "Windows Agent Test mk-oracle"),
]
if CFG.get("ci_jobs"):  # full replacement from config
    CI_JOBS = [(str(a), str(b)) for a, b in CFG["ci_jobs"]]
for a, b in CFG.get("extra_ci_jobs", []):  # or just additions
    CI_JOBS.insert(0, (str(a), str(b)))
if HEAVY_JOBS:  # always offered, even after replacement
    CI_JOBS.insert(0, (HEAVY_ALL, f"ALL {len(HEAVY_JOBS)} heavy tests — one comment"))


def ci_trigger_body(job: str) -> tuple[list[str], str]:
    """The jobs a picker choice starts, and the single comment body that starts them.

    The HEAVY_ALL sentinel expands to HEAVY_JOBS, all `start:` lines in one comment,
    so a whole set costs one request instead of one per job.
    """
    jobs = list(HEAVY_JOBS) if job.strip() == HEAVY_ALL else [job.strip()]
    return jobs, "\n".join(CI_TRIGGER.format(job=j) for j in jobs)


class SearchPromptScreen(ModalScreen):
    """Gerrit query prompt with autocomplete + recent-query history."""

    AUTO_FOCUS = "#sq"
    CSS = """
    SearchPromptScreen { align: center middle; }
    #sqbox { width: 90; height: auto; max-height: 80%; border: thick $accent; background: $surface; padding: 1 2; }
    #sq { border: tall $accent; height: 3; }
    #recent { height: auto; max-height: 12; margin-top: 1; }
    #sqbox .hint { color: $text-muted; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel")]

    def __init__(self) -> None:
        super().__init__()
        self.history = load_search_history()

    def compose(self) -> ComposeResult:
        with Vertical(id="sqbox"):
            yield Label("Gerrit search query:")
            yield Input(DEFAULT_SEARCH, id="sq", suggester=QuerySuggester())
            yield Static(
                Text(
                    "owner: reviewer: -cc: status: is:wip branch: topic: file: "
                    'message:"…" · Tab completes · ↓ recent searches',
                    style="dim",
                ),
                classes="hint",
            )
            if self.history:
                yield ListView(*[ListItem(Label(q)) for q in self.history], id="recent")

    @on(Input.Submitted, "#sq")
    def _submit(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip() or None)

    @on(ListView.Selected, "#recent")
    def _pick_recent(self, event: ListView.Selected) -> None:
        idx = self.query_one("#recent", ListView).index
        if idx is not None and idx < len(self.history):
            self.dismiss(self.history[idx])

    def on_key(self, event: events.Key) -> None:
        if event.key == "tab":  # Tab accepts the ghost suggestion
            inp = self.query_one("#sq", Input)
            if inp.has_focus and inp._suggestion and len(inp._suggestion) > len(inp.value):
                inp.value = inp._suggestion
                inp.cursor_position = len(inp.value)
                event.prevent_default()
                event.stop()
        elif event.key == "down" and self.query_one("#sq", Input).has_focus and self.history:
            lv = self.query_one("#recent", ListView)
            lv.focus()
            items = list(lv.query(ListItem))
            if items:
                lv.index = 0
                for k, it in enumerate(items):
                    it.highlighted = k == 0
            event.stop()


class CISelectScreen(ModalScreen):
    """Filterable CI-job picker; returns the chosen job name (or None)."""

    AUTO_FOCUS = "#jobfilter"
    CSS = """
    CISelectScreen { align: center middle; }
    #cibox { width: 72; height: 80%; border: thick $accent; background: $surface; padding: 1 2; }
    #jobfilter { border: tall $accent; height: 3; }
    #jobs { height: 1fr; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel")]

    def __init__(self, jobs: list) -> None:
        super().__init__()
        self.jobs = jobs
        self._shown = list(jobs)

    def compose(self) -> ComposeResult:
        with Vertical(id="cibox"):
            yield Label("Start CI job — type to filter, ↓ into list, Enter to start:")
            yield Input(placeholder="filter…", id="jobfilter")
            yield ListView(id="jobs")

    def on_mount(self) -> None:
        self._populate(self.jobs)

    def _populate(self, jobs: list) -> None:
        self._shown = jobs
        lv = self.query_one("#jobs", ListView)
        lv.clear()
        for _name, label in jobs:
            lv.append(ListItem(Label(label)))

    @on(Input.Changed, "#jobfilter")
    def _filter(self, event: Input.Changed) -> None:
        q = event.value.lower()
        self._populate([j for j in self.jobs if q in j[1].lower() or q in j[0].lower()])

    @on(Input.Submitted, "#jobfilter")
    def _submit_top(self, event: Input.Submitted) -> None:
        if self._shown:
            self.dismiss(self._shown[0][0])  # start the top match

    @on(ListView.Selected, "#jobs")
    def _picked(self, event: ListView.Selected) -> None:
        idx = self.query_one("#jobs", ListView).index
        if idx is not None and idx < len(self._shown):
            self.dismiss(self._shown[idx][0])

    def on_key(self, event: events.Key) -> None:
        if event.key == "down" and self.query_one("#jobfilter", Input).has_focus:
            lv = self.query_one("#jobs", ListView)
            lv.focus()
            items = list(lv.query(ListItem))
            if items:
                lv.index = 0
                for k, it in enumerate(items):
                    it.highlighted = k == 0
            event.stop()


class CheckoutScreen(InGmine, ModalScreen):
    """Gerrit download/checkout commands; Enter or click an entry to copy it."""

    AUTO_FOCUS = "#cmds"
    CSS = """
    CheckoutScreen { align: center middle; }
    #cobox { width: 100; max-width: 96%; height: auto; max-height: 80%;
             border: thick $accent; background: $surface; padding: 1 2; }
    #cmds { height: auto; }
    #cmds > ListItem { height: auto; padding: 0 1; border-bottom: solid $panel-darken-1; }
    #cmds Static { width: 1fr; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Close")]

    def __init__(self, num: int, subject: str, commands: list) -> None:
        super().__init__()
        self.num = num
        self.subject = subject
        self.commands = commands  # list[(label, command)]

    def compose(self) -> ComposeResult:
        with Vertical(id="cobox"):
            yield Label(f"#{self.num}  {self.subject[:74]}   —   Enter / click to copy")
            yield ListView(
                *[ListItem(Static(self._fmt_cmd(lbl, cmd))) for lbl, cmd in self.commands],
                id="cmds",
            )

    @staticmethod
    def _fmt_cmd(label: str, cmd: str) -> Text:
        t = Text()
        t.append(f"{label}\n", style="bold cyan")
        t.append(cmd, style="green")
        return t

    @on(ListView.Selected, "#cmds")
    def picked(self, event: ListView.Selected) -> None:
        idx = self.query_one("#cmds", ListView).index
        if idx is not None and idx < len(self.commands):
            label, cmd = self.commands[idx]
            self.gmine.to_clipboard(cmd)
            self.gmine.notify(f"copied {label} command to clipboard")
            self.dismiss()


class ReviewerAttentionScreen(InGmine, ModalScreen):
    """Toggle a reviewer in/out of the change's attention set; Enter on a name flips it."""

    AUTO_FOCUS = "#revs"
    CSS = """
    ReviewerAttentionScreen { align: center middle; }
    #rabox { width: 60; height: auto; max-height: 80%; border: thick $accent;
             background: $surface; padding: 1 2; }
    #revs { height: auto; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Close")]

    def __init__(self, nums: list, reviewers: list) -> None:
        super().__init__()
        self.nums = nums
        # each reviewer: [user, display, in_attention_any, [nums-that-have-them]]
        self.reviewers = [list(r) for r in reviewers]

    def compose(self) -> ComposeResult:
        scope = f"#{self.nums[0]}" if len(self.nums) == 1 else f"{len(self.nums)} changes"
        with Vertical(id="rabox"):
            yield Label(f"{scope} — Enter toggles reviewer in/out of attention")
            yield ListView(*[ListItem(Static(self._fmt(r))) for r in self.reviewers], id="revs")

    def _fmt(self, r: list) -> Text:
        user, name, att, rnums = r
        t = Text()
        t.append("! " if att else "  ", style="bold red")
        t.append(name or user)
        if len(self.nums) > 1:
            t.append(f"  (×{len(rnums)})", style="dim")
        return t

    @on(ListView.Selected, "#revs")
    def picked(self, event: ListView.Selected) -> None:
        lv = self.query_one("#revs", ListView)
        idx = lv.index
        if idx is None or idx >= len(self.reviewers):
            return
        r = self.reviewers[idx]
        r[2] = not r[2]
        self.gmine._set_reviewer_attention(r[3], r[0], r[2])  # only changes that have them
        list(lv.query(ListItem))[idx].query_one(Static).update(self._fmt(r))
        self.gmine.notify(
            f"{'added' if r[2] else 'removed'} {r[1] or r[0]} "
            f"{'to' if r[2] else 'from'} attention on {len(r[3])} change(s)"
        )


class EditMessageScreen(ModalScreen):
    """Multiline editor for the commit message; Ctrl+S saves (new patchset)."""

    AUTO_FOCUS = "#msgedit"
    CSS = """
    EditMessageScreen { align: center middle; }
    #editbox { width: 100; height: 80%; border: thick $accent; background: $surface; padding: 1 2; }
    #msgedit { height: 1fr; margin-top: 1; }
    """
    BINDINGS = remap_keys(
        scope="editmsg",
        bindings=[
            Binding("escape", "dismiss", "Cancel"),
            Binding("ctrl+s", "save", "Save (new patchset)"),
        ],
    )

    def __init__(self, change: dict) -> None:
        super().__init__()
        self.change = change

    def compose(self) -> ComposeResult:
        with Vertical(id="editbox"):
            yield Label(
                Text(
                    f"Edit commit message — #{self.change['number']}  "
                    f"(Ctrl+S saves as a new patchset, Esc cancels)",
                    style="bold",
                )
            )
            yield TextArea(self.change.get("commitMessage") or "", id="msgedit")
        yield Footer()

    def action_save(self) -> None:
        msg = self.query_one("#msgedit", TextArea).text
        if "Change-Id:" not in msg:
            self.notify("the Change-Id footer must stay in the message", severity="error")
            return
        if msg.strip() == (self.change.get("commitMessage") or "").strip():
            self.dismiss(False)
            return
        self.save_message(msg)

    @work
    async def save_message(self, msg: str) -> None:
        if FAKE:
            self.app.notify("(fake) message updated")
            self.dismiss(True)
            return
        try:
            await rest_put(f"changes/{self.change['number']}/message", {"message": msg})
            self.app.notify(f"commit message updated on #{self.change['number']} (new PS)")
            self.dismiss(True)
        except Exception as e:
            self.app.notify(f"edit failed: {e}", severity="error")


_KEYNAMES = {
    "question_mark": "?",
    "slash": "/",
    "plus": "+",
    "minus": "-",
    "exclamation_mark": "!",
    "pagedown": "PgDn",
    "pageup": "PgUp",
    "escape": "Esc",
    "enter": "Enter",
    "space": "Space",
    "tab": "Tab",
    "right_square_bracket": "]",
    "left_square_bracket": "[",
    "right_curly_bracket": "}",
    "left_curly_bracket": "{",
}


def _pretty_key(key: str) -> str:
    if "," in key:
        return " ".join(_pretty_key(k) for k in key.split(","))
    parts = key.split("+")
    if parts[0] in ("ctrl", "shift") or len(parts) > 1:
        mods, base = parts[:-1], parts[-1]
        base = _KEYNAMES.get(base, base)
        return "+".join([m.capitalize() for m in mods] + [base])
    return _KEYNAMES.get(key, key)


class HelpScreen(ModalScreen):
    """Keybinding cheat sheet, generated from the live BINDINGS lists."""

    CSS = """
    HelpScreen { align: center middle; }
    #helpbox { width: 100; height: 85%; border: thick $accent; background: $surface; padding: 1 2; }
    #helpwrap { height: 1fr; }
    """
    BINDINGS = [
        Binding("escape", "dismiss", "Close"),
        Binding("question_mark", "dismiss", "Close", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="helpbox"):
            yield Label(Text("gmine — keys", style="bold"))
            with VerticalScroll(id="helpwrap"):
                yield Static(self._build())
        yield Footer()

    def _build(self) -> Group:
        sections = [
            ("Change list", list(type(self.app).BINDINGS) + list(ChangeTable.BINDINGS)),
            ("Diff view", DiffScreen.BINDINGS),
            ("Change log", HistoryScreen.BINDINGS),
        ]
        parts: list = []
        for title, bindings in sections:
            parts.append(Text(f"\n{title}", style="bold cyan"))
            parts.append(Text("─" * 40, style="dim"))
            for b in bindings:
                if not b.description:
                    continue
                row = Text()
                row.append(f"  {_pretty_key(b.key):>14}  ", style="bold yellow")
                row.append(b.description)
                parts.append(row)
        return Group(*parts)


_PS_RE = re.compile(r"[Pp]atch [Ss]et (\d+)")
_VOTE_RE = re.compile(
    rf"(Code-Review|Verified|{re.escape(OWNER_LABEL)}|{re.escape(MCV_LABEL)})([+-]\d+)"
)


class EventLogScreen(InGmine, ModalScreen):
    """What gmine has told you, and what it is still watching for — one editable list.

    Watched changes (⏰) come first, then the history of everything that fired, newest
    first. Both belong here because both are *markers on rows you may not be looking at*:
    a watch only draws its ⏰ on a row that is on screen, so one on another tab, on a
    snoozed row or on a change that has since closed counted in the footer and showed
    nowhere else ("I see the clock with 1 but no change is visible").

    Opening the list acknowledges the fired ones — the ▌ markers and ⚑ tab counts clear,
    which is what keeps them meaningful the next time one appears. `d` removes whatever
    is under the cursor: a watch is disarmed, an event is dropped from the history.
    """

    CSS = """
    EventLogScreen { align: center middle; }
    #evbox { width: 106; height: 85%; border: thick $accent; background: $surface; padding: 1 2; }
    #evlist { height: 1fr; margin-top: 1; }
    """
    AUTO_FOCUS = "#evlist"
    BINDINGS = [
        Binding("escape", "dismiss", "Close"),
        Binding("n", "dismiss", "Close", show=False),
        Binding("d", "delete", "Delete"),
        Binding("delete", "delete", "Delete", show=False),
        Binding("D", "clear_history", "Clear history"),
        Binding("enter", "goto", "Go to change"),
    ]

    ICON = {
        "watch": "⏰",
        "ci-fail": "✗",
        "ci-recovered": "✓",
        "test-done": "✓",
        "comments": "💬",
        "review": "👁",
        "cc": "👁",
        "attention": "⚑",
        "merged": "✓",
        "abandoned": "✖",
    }

    def compose(self) -> ComposeResult:
        with Vertical(id="evbox"):
            yield Label(Text("gmine — watches & events", style="bold"))
            yield ListView(*self._items(), id="evlist")
        yield Footer()

    @staticmethod
    def rows() -> list[tuple]:
        """("watch"|"event", record) in display order — the index the keys act on."""
        return [("watch", w) for w in WATCHES] + [("event", e) for e in reversed(EVENT_LOG)]

    @classmethod
    def _items(cls) -> list:
        rows = cls.rows()
        if not rows:
            return [
                ListItem(
                    Label(
                        Text(
                            "nothing watched and nothing fired yet — N on a change starts watching",
                            style="dim",
                        )
                    )
                )
            ]
        return [ListItem(Label(cls._line(kind, rec))) for kind, rec in rows]

    @classmethod
    def _line(cls, kind: str, rec: dict) -> Text:
        if kind == "watch":
            row = Text("⏰ watching ", style="magenta")
            row.append(f"#{rec['num']} ".ljust(9), style="bold")
            row.append(ell(watch_label(rec), 26).ljust(27), style="magenta")
            row.append(ell(rec.get("subject", ""), 38), style="dim")
            return row
        stamp = time.localtime(rec.get("ts", 0))
        icon = cls.ICON.get(rec.get("kind"), "·")
        row = Text(time.strftime("%a %H:%M  ", stamp), style="dim")
        row.append(f"{icon} ")
        # The titles carry their own glyph, because they are written for a desktop banner
        # that has no icon column ("CI failed ✗", "⏰ test-gerrit finishes"). This list
        # does have one, so strip it back off rather than print it twice.
        title = (rec.get("title") or "").strip()
        title = title.removeprefix(icon).removesuffix(icon).strip()
        # a watch that fired and has not been looked at is the one thing that earns
        # colour here; everything else is history
        fresh = rec.get("prio") and not rec.get("seen")
        row.append(ell(title, 28).ljust(29), style="bold yellow" if fresh else "")
        body = " · ".join(ln for ln in (rec.get("body") or "").splitlines() if ln)
        row.append(ell(body, 50), style="dim")
        return row

    def _current(self) -> tuple | None:
        rows = self.rows()
        if not rows:
            return None
        i = self.query_one("#evlist", ListView).index
        return rows[i] if i is not None and 0 <= i < len(rows) else None

    def _rebuild(self) -> None:
        lst = self.query_one("#evlist", ListView)
        keep = lst.index
        lst.clear()
        for item in self._items():
            lst.append(item)
        rows = self.rows()
        if rows and keep is not None:
            lst.index = min(keep, len(rows) - 1)
        try:
            self.gmine._reapply_current()  # drop the ⏰ / ▌ from the rows behind this
        except Exception:
            pass

    def on_mount(self) -> None:
        if ack_alerts():  # reading the list acknowledges what is in it
            try:
                self.gmine._reapply_current()
            except Exception:
                pass

    def action_delete(self) -> None:
        cur = self._current()
        if cur is None:
            return
        kind, rec = cur
        if kind == "watch":
            WATCHES.remove(rec)
            save_watches()
            self._notify(f"stopped watching #{rec['num']}: {watch_label(rec)}")
        else:
            try:
                EVENT_LOG.remove(rec)
            except ValueError:
                return
            save_events()
            refresh_alerts()
        self._rebuild()

    def action_clear_history(self) -> None:
        """Drop the fired events. Watches are left alone — each was asked for one at a
        time and is removed the same way, with `d`."""
        if not EVENT_LOG:
            return
        gone = len(EVENT_LOG)
        EVENT_LOG.clear()
        save_events()
        refresh_alerts()
        self._notify(f"cleared {gone} event(s) — still watching {len(WATCHES)} change(s)")
        self._rebuild()

    def action_goto(self) -> None:
        cur = self._current()
        if cur is not None and cur[1].get("num"):
            self.dismiss(cur[1]["num"])

    def _notify(self, msg: str) -> None:
        try:
            self.gmine.notify(msg)
        except Exception:
            pass


class HistoryScreen(ModalScreen):
    """Change log / timeline of a change (uploads, votes, comments, CI), newest first."""

    CSS = """
    HistoryScreen { align: center middle; }
    #histbox { width: 110; height: 85%; border: thick $accent; background: $surface; padding: 1 2; }
    #histwrap { height: 1fr; }
    """
    BINDINGS = remap_keys(
        scope="log",
        bindings=[
            Binding("escape", "dismiss", "Back"),
            Binding("j", "toggle_jenkins", "Jenkins msgs"),
        ],
    )

    def __init__(self, change: dict, threads: dict | None = None) -> None:
        super().__init__()
        self.change = change
        # {path: [thread]} of real review comments, or None until loaded. The ssh query
        # that builds the change rows passes --current-patch-set, so its `comments` array
        # carries change *messages* in full but almost no file-line comments — a change
        # with 21 review comments showed none of them here. Those live only in REST
        # (changes/N/comments, all patchsets), which is what this is.
        self.threads = threads
        self.show_jenkins = False  # jenkins noise hidden by default; j shows it dimmed

    def compose(self) -> ComposeResult:
        with Vertical(id="histbox"):
            yield Label(
                Text(
                    f"Change log — #{self.change['number']}  {self.change.get('subject', '')[:70]}",
                    style="bold",
                )
            )
            yield Label(Text("[j] show/hide jenkins · [Esc] close", style="dim"))
            with VerticalScroll(id="histwrap"):
                yield Static(id="histbody")
        yield Footer()

    def on_mount(self) -> None:
        self._render_log()
        if self.threads is None:  # not already fetched for the detail pane
            self._load_comments()

    @work
    async def _load_comments(self) -> None:
        """The one request this screen can cost: only when the detail pane hasn't
        already fetched this change's comments (it caches them per change)."""
        num = self.change["number"]
        try:
            drafts = FAKE or num in await NET.changes_with_drafts()
            threads = build_threads(await fetch_comments(num, drafts))
        except Exception:
            threads = {}
        self.threads = threads
        try:
            self._render_log()
        except Exception:
            pass

    def action_toggle_jenkins(self) -> None:
        self.show_jenkins = not self.show_jenkins
        self._render_log()

    def _render_log(self) -> None:
        try:
            body = self.query_one("#histbody", Static)
        except NoMatches:  # dismissed before the worker came back
            return
        body.update(self._build_log())

    def _events(self) -> list[tuple]:
        """Every timeline entry as (ts, tiebreak, kind, ps, payload), newest first.

        Change messages come from the ssh query, review comments from REST; the two
        spell time differently, so both are normalised to epoch seconds to interleave."""
        raw = list(self.change.get("comments") or [])
        # entries carrying "file" are the ssh query's stunted inline comments — same
        # comments REST returns, but without a timestamp and only for the current
        # patchset. Prefer REST and drop them; fall back to them if REST gave nothing.
        msgs = [cm for cm in raw if "file" not in cm]
        ssh_inline = [cm for cm in raw if "file" in cm]
        events: list[tuple] = []
        ps = 0
        for i, cm in enumerate(msgs):
            mt = _PS_RE.search(cm.get("message", "")[:40])
            if mt:  # uploads/prefixes set it; otherwise carry forward
                ps = int(mt.group(1))
            events.append((int(cm.get("timestamp") or 0), i, "msg", ps, cm))
        if self.threads:
            for path, threads in self.threads.items():
                if path == PATCHSET_LEVEL:
                    continue  # already in the timeline as a change message
                for th in threads:
                    for c in th:
                        events.append(
                            (
                                int(gerrit_time(c["updated"]).timestamp()),
                                0,
                                "comment",
                                c.get("patch_set") or 0,
                                (path, c),
                            )
                        )
        elif ssh_inline:
            for cm in ssh_inline:
                events.append((0, 0, "ssh_comment", ps, cm))
        events.sort(key=lambda e: (e[0], e[1]), reverse=True)
        return events

    def _build_log(self) -> Group:
        parts: list = []
        last_ps = None
        pending = self.threads is None
        for ts, _, kind, ps, payload in self._events():
            if kind in ("comment", "ssh_comment"):
                # deliberately no PS section header here: comments interleave by time, so
                # one on an older patchset lands between two newer messages and would
                # flip the header back and forth. The patchset is tagged on the comment
                # itself instead (⟲PS<n>), as the detail pane does.
                parts.append(self._render_inline(kind, ps, payload, ts))
                parts.append(Text(""))
                continue
            cm = payload
            who = cm.get("reviewer", {}).get("username") or cm.get("reviewer", {}).get("name", "?")
            is_jenkins = who == CI_BOT
            if is_jenkins and not self.show_jenkins:
                continue
            if ps != last_ps:
                parts.append(Text(f"── PS{ps or '?'} " + "─" * 60, style="cyan dim"))
                last_ps = ps
            when = ""
            if cm.get("timestamp"):
                when = time.strftime("%d.%m %H:%M", time.localtime(int(cm["timestamp"])))
            head = Text()
            head.append(f"{when}  ", style="dim")
            head.append(who, style="dim" if is_jenkins else "bold cyan")
            first = (cm.get("message", "") or "").split("\n", 1)[0]
            for lab, val in _VOTE_RE.findall(first):
                v = int(val)
                head.append(
                    f"  {_LABEL_ABBR.get(lab, lab)} {v:+d}",
                    style="bold green" if v > 0 else "bold red",
                )
            parts.append(head)
            body = (cm.get("message", "") or "").strip()
            if body.startswith("Patch Set"):  # drop the whole prefix line (votes shown as chips)
                body = body.split("\n", 1)[1].strip() if "\n" in body else ""
            if body:
                if is_jenkins:
                    parts.append(Text("  " + body.replace("\n", "\n  "), style="dim"))
                else:
                    parts.append(ClickableMarkdown(linkify_md(mention_md(body))))
            parts.append(Text(""))
        if pending:
            parts.append(Text("loading review comments…", style="dim"))
        if not parts:
            parts = [Text("no messages", style="dim")]
        return Group(*parts)

    def _render_inline(self, kind: str, ps: int, payload: dict | tuple, ts: int) -> Group:
        """One file-line review comment, with the code location the ssh query drops."""
        if kind == "ssh_comment":  # REST unavailable: whatever the ssh query gave us
            cm = cast("dict", payload)
            loc = cm.get("file", "?")
            line = cm.get("line")
            who = (cm.get("reviewer") or {}).get("name") or (cm.get("reviewer") or {}).get(
                "username", "?"
            )
            msg = (cm.get("message") or "").strip()
            resolved_mark, style = "", "bold cyan"
        else:
            path, c = payload
            loc, line = path, c.get("line")
            who = (c.get("author") or {}).get("name", "me")
            msg = (c.get("message") or "").strip()
            if c.get("is_draft"):
                resolved_mark, style = "✎ draft ", "bold magenta"
            elif c.get("unresolved"):
                resolved_mark, style = "● unresolved ", "bold yellow"
            else:
                resolved_mark, style = "✓ ", "bold #d6f5d6"
        head = Text("  ")
        head.append(
            f"{time.strftime('%d.%m %H:%M', time.localtime(ts))}  " if ts else "", style="dim"
        )
        head.append(resolved_mark, style=style)
        head.append(f"{file_label(loc)}{f':{line}' if line else ''}", style="bold")
        head.append(f"  {who}", style="bold cyan")
        cur = (self.change.get("currentPatchSet") or {}).get("number")
        try:
            older = ps and cur and int(ps) < int(cur)
        except (TypeError, ValueError):
            older = False
        if older:
            head.append(f"  ⟲PS{ps}", style="yellow")
        out = [head]
        if msg:
            body = ell(msg, 2000).replace("\n", "\n    ")
            out.append(Text("    " + body))
        return Group(*out)


class CopyScreen(ModalScreen):
    """Pick what to copy to the clipboard; returns the chosen value (or None)."""

    AUTO_FOCUS = "#copyopts"
    CSS = """
    CopyScreen { align: center middle; }
    #copybox { width: 90; height: auto; max-height: 80%; border: thick $accent; background: $surface; padding: 1 2; }
    #copyopts { height: auto; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel")]

    def __init__(self, options: list) -> None:  # list[(label, value)]
        super().__init__()
        self.options = options

    def compose(self) -> ComposeResult:
        with Vertical(id="copybox"):
            yield Label("Copy to clipboard:")
            yield ListView(
                *[ListItem(Label(f"{lbl}   [dim]{ell(val, 50)}[/]")) for lbl, val in self.options],
                id="copyopts",
            )

    @on(ListView.Selected, "#copyopts")
    def _picked(self, event: ListView.Selected) -> None:
        idx = self.query_one("#copyopts", ListView).index
        self.dismiss(self.options[idx][1] if idx is not None and idx < len(self.options) else None)


class PickScreen(ModalScreen):
    """Generic list picker; returns the chosen value (or None on cancel)."""

    AUTO_FOCUS = "#pick"
    CSS = """
    PickScreen { align: center middle; }
    #pickbox { width: 60; height: auto; max-height: 80%; border: thick $accent; background: $surface; padding: 1 2; }
    /* max-height, not just auto: an auto-height ListView keeps its full content height
       inside the clamped box, which CLIPS the overflow and leaves max_scroll_y at 0 —
       the tail options become unreachable by keyboard or mouse. Capping it makes the
       ListView scroll instead, while a 2-option picker still renders compact. */
    #pick { height: auto; max-height: 100%; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel")]

    def __init__(self, title: str, options: list) -> None:  # options: list[(label, value)]
        super().__init__()
        self._title = title
        self.options = options

    def compose(self) -> ComposeResult:
        with Vertical(id="pickbox"):
            yield Label(self._title)
            yield ListView(*[ListItem(Label(lbl)) for lbl, _ in self.options], id="pick")

    @on(ListView.Selected, "#pick")
    def _picked(self, event: ListView.Selected) -> None:
        idx = self.query_one("#pick", ListView).index
        self.dismiss(self.options[idx][1] if idx is not None and idx < len(self.options) else None)


VIEWS = [
    ("mine", "Mine", "status:open owner:self", False),
    ("review", "Review", "status:open reviewer:self NOT owner:self NOT cc:self", True),
    ("cc", "CC", "status:open cc:self NOT owner:self", True),
    ("closed", "Closed", "owner:self status:closed", False),
    ("merged", "Merged", "", True),  # query is dynamic per edition branch (see _merged_branch)
    ("search", "Search", "", True),  # query is dynamic (ctrl+f), set in app._search_query
]
PAGED = {
    "closed": PAGE_SIZE,
    "merged": PAGE_SIZE,
    "search": PAGE_SIZE,
}  # paged views ("load more" step)
LAZY = {"closed", "merged", "search"}  # loaded only when the tab is opened
REVEAL_SNOOZED = {"search"}  # views that always show snoozed rows (ChangeTable
# reveal_snoozed) — they still need conflict probes
if CFG.get("tabs"):  # [[tabs]] replaces the defaults entirely
    VIEWS = [
        (
            str(t["id"]),
            str(t.get("title", str(t["id"]).title())),
            str(t.get("query", "")),
            bool(t.get("show_owner", False)),
        )
        for t in CFG["tabs"]
    ]
    PAGED = {str(t["id"]): PAGE_SIZE for t in CFG["tabs"] if t.get("paged")}
    LAZY = {str(t["id"]) for t in CFG["tabs"] if t.get("lazy")}
MERGE_BRANCHES = [str(b) for b in CFG.get("merge_branches", ["master", "2.5.0", "2.4.0"])]
MORE_KEY = "__more__"  # row key for the load-more sentinel
NAV_KEYS = {
    "up",
    "down",
    "pageup",
    "pagedown",
    "home",
    "end",
    "ctrl+up",
    "ctrl+down",
    "ctrl+shift+up",
    "ctrl+shift+down",
}  # list-navigation keys
NAV_QUIET = 1.2  # s of nav stillness before a deferred reload rebuilds the list


class GmineApp(App):
    CSS = f"""
    TabbedContent {{ height: 1fr; }}
    TabbedContent ContentSwitcher {{ height: 1fr; }}
    TabbedContent TabPane {{ height: 1fr; padding: 0; }}
    TabbedContent TabPane > Horizontal {{ height: 1fr; }}
    ChangeTable {{ width: 1fr; height: 1fr; }}
    .detail {{ width: {UI_DETAIL_W}%; }}
    .hashbar {{ height: auto; padding: 0 1; color: $accent; background: $panel-darken-1; }}
    .det-hdr {{ max-height: 55%; padding: 0 1; border-bottom: solid $panel; }}
    #legend {{ height: 1; padding: 0 1; background: $panel-darken-1; }}
    #lockbar {{ display: none; height: 1; padding: 0 1; }}
    #lockbar.on {{ display: block; }}
    #filter {{ display: none; border: tall $accent; height: 3; }}
    #filter.on {{ display: block; }}
    DataTable > .datatable--cursor {{ background: $primary 20%; text-style: bold; }}
    Tabs Tab.attn {{ color: $warning; text-style: bold; }}
    Tabs Tab.attn.-active {{ color: $warning; }}
    Tabs Tab.alert {{ color: $error; text-style: bold; }}
    Tabs Tab.alert.-active {{ color: $error; }}
    """
    BINDINGS = remap_keys(
        scope="list",
        bindings=[
            Binding("ctrl+r", "refresh", "Reload"),
            Binding("r", "reply_patchset", "Respond (patchset)", show=False),
            Binding("enter", "detail", "Diff", show=False),
            Binding("g", "open", "Gerrit"),
            Binding("j", "jenkins", "Jenkins"),
            Binding("J", "jira", "Jira"),
            Binding("M", "move_jira", "Move Jira ticket", show=False),
            Binding("X", "crash_group", "Crash group"),
            Binding("d", "detail", "Diff"),
            Binding("h", "history", "Change log"),
            Binding("m", "edit_message", "Edit msg", show=False),
            Binding("v", "vote", "Vote"),
            Binding("o", "owner_plus", "Owner+1"),
            Binding("ctrl+o", "owner_clear", "Owner vote remove"),
            Binding("a", "add_reviewer", "Reviewer"),
            Binding("O", "suggest_owners", "Suggest owners", show=False),
            Binding("D", "remove_reviewer", "Remove reviewer/CC", show=False),
            Binding("p", "publish_drafts", "Publish ✎", show=False),
            Binding("s", "submit", "Submit"),
            Binding("t", "trigger_ci", "Trigger CI"),
            Binding("R", "rebase", "Rebase (parent / branch head)", show=False),
            Binding("w", "wip", "WIP toggle", show=False),
            Binding("y", "copy_menu", "Copy…"),
            Binding("c", "comment", "Comment"),
            Binding("C", "checkout", "Checkout cmds", show=False),
            Binding("exclamation_mark", "toggle_attention", "Attention±"),
            Binding("A", "reviewer_attention", "Rev attention"),
            Binding("x", "abandon_restore", "Abandon/Restore"),
            Binding("P", "pin", "Pin/unpin", show=False),
            Binding("z", "snooze", "Snooze (pick: update/1h/4h/tomorrow/week)", show=False),
            Binding("Z", "toggle_snoozed", "Show/hide snoozed", show=False),
            Binding("N", "arm_watch", "Notify me when…"),
            Binding("n", "event_log", "Events", show=False),
            Binding("ctrl+n", "dnd", "Do not notify", show=False),
            Binding("E", "expand_chain", "Expand/collapse off-view chain", show=False),
            Binding("number_sign", "goto", "Go to #", show=False),
            Binding("B", "goto_family", "Go to a 🍒 / its original", show=False),
            Binding("ctrl+f", "gerrit_search", "Search Gerrit"),
            Binding("b", "cycle_merged_branch", "Branch", show=False),
            Binding("shift+left", "prev_tab", "Prev tab"),
            Binding("shift+right", "next_tab", "Next tab"),
            Binding("slash", "search", "Filter"),
            Binding("escape", "close_search", "", show=False),
            Binding("question_mark", "help", "Help", show=False),
            Binding("f1", "help", "Help", show=False),
            Binding("ctrl+shift+c", "copy_selection", "Copy marked text", show=False),
            Binding("ctrl+q", "force_quit", "Quit", priority=True),
        ],
    )

    def to_clipboard(self, text: str) -> str:
        """Put text on the system clipboard. Prefer a real clipboard tool (reliable on
        Wayland/X11); fall back to the terminal's OSC-52 (needs terminal support)."""
        import shutil

        for tool in (
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--input", "--clipboard"],
        ):
            if shutil.which(tool[0]):
                try:
                    subprocess.run(tool, input=text.encode(), timeout=5, check=False)
                    return tool[0]
                except Exception:
                    pass
        try:
            self.copy_to_clipboard(text)  # OSC 52
            return "terminal"
        except Exception:
            return ""

    def action_copy_selection(self) -> None:
        # copy the current mouse-marked text (diff, commit message, any selectable
        # widget) to the system clipboard — works on every screen incl. the diff modal
        sel = self.screen.get_selected_text()
        if not sel:
            self.notify("no text selected", severity="warning", timeout=1.5)
            return
        if self.to_clipboard(sel):
            self.notify(f"copied {len(sel)} chars", timeout=1.5)
        else:
            self.notify("copy failed — install wl-clipboard", severity="error")

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent():
            for vid, title, query, owner in VIEWS:
                with TabPane(title, id=vid):
                    with Horizontal():
                        yield ChangeTable(
                            query,
                            show_owner=owner,
                            id=f"tbl-{vid}",
                            reveal_snoozed=(vid in REVEAL_SNOOZED),
                        )
                        # one handle per tab, all writing the same key: drag the detail
                        # pane on any tab and every tab follows
                        yield Splitter(
                            f"#detpane-{vid}",
                            "right",
                            key="detail_width",
                            pct=True,
                            apply=".detail",
                            id=f"split-{vid}",
                        )
                        with Vertical(classes="detail", id=f"detpane-{vid}"):
                            yield Static(id=f"hash-{vid}", classes="hashbar")
                            with VerticalScroll(classes="det-hdr"):
                                yield SelectableStatic(id=f"hdr-{vid}")
                            with VerticalScroll(id=f"det-{vid}"):
                                yield Static(id=f"detb-{vid}")
        legend = Static(id="legend")
        legend.update(
            Text.assemble(
                ("!", "bold red"),
                " attention   ",
                ("┌│└", "cyan"),
                " chain ",
                ("├", "cyan"),
                " fork ",
                ("┆", "cyan"),
                " off-view chain   CI ",
                ("✓", "green"),
                " ok ",
                ("✗", "red"),
                " fail ",
                ("●", "yellow"),
                " running",
                "   💬 unresolved ",
                ("💭 mine", "dim cyan"),
                "   ",
                ("✎", "bold magenta"),
                " drafts   🔧 werk   votes (CR O V) ",
                (" +1 ", "black on green"),
                " ",
                (" 0 ", "white on grey37"),
                " ",
                (" -1 ", "white on red"),
            )
        )
        yield legend
        yield Static(id="lockbar")  # shown only when a branch you work on is frozen
        yield Input(placeholder="filter subject/number… (Esc to close)", id="filter")
        yield Footer()

    def _handle_exception(self, error: Exception) -> None:
        # Textual's default handler tears the app down and prints the traceback to
        # stderr *after* the terminal is restored, so it scrolls past unread. Persist
        # it first — `cat ~/.cache/gmine/crash.log` then always has the full trace.
        log_crash(error)
        super()._handle_exception(error)

    def __init__(self, *args: object, **kw: object) -> None:
        super().__init__(*args, **kw)
        # The notification path's own state. Here rather than in on_mount because the
        # reload runs in a worker: _flush_notifications can be reached before on_mount
        # has finished assigning, and an unmounted GmineApp (tests, probes) has to be
        # able to take a flush at all.
        self._notif_prev: dict | None = None  # snapshot for desktop-notification diffing
        self._notif_buf: list[tuple] = []  # (arrived, event) held for NOTIFY_BULK_WINDOW
        self._dnd_held: list[tuple] = []  # ambient events do-not-notify swallowed
        self._alerts_dirty = False  # a watch fired: the rows need repainting
        self._reload_lock = asyncio.Lock()  # one refresh_all at a time (see there)
        self._reloading = False  # a manual reload is in flight (subtitle)
        self._stale_tabs: set[str] = set()  # hidden tabs whose rebuild waits for a visit
        self._filter_timer = None  # debounce for the / filter

    def on_mount(self) -> None:
        self.title = "gmine"
        NET.prompt = self.prompt_credentials  # a missing Jira token is asked for in here
        self.det_entries: list[tuple] = []
        self._det_timer = None  # debounce for detail rendering
        self._lazy_ts: dict[str, float] = {}  # last lazy-tab reload (focus throttle)
        self._model: dict[str, list] = {}  # latest changes per view (cache source)
        self._offline = False
        self._unres: dict[str, dict[int, dict]] = {}
        # threads per change and file (detail preview: the patchset-level ones)
        self._detail_threads: dict[int, dict[str, list]] = {}
        self._detail_owners: dict[
            int, dict
        ] = {}  # {num: {"ps": n, "owners": [...]}} — code owners per change
        self._own_timer = None  # settle delay before the owner fan-out
        # probe memo: skip the per-change REST probes when nothing can have changed
        self._reply_probe: dict[int, tuple[str, dict]] = {}  # num -> (lastUpdated, verdict)
        self._conflict_probe: dict[
            int, tuple[str, float, bool]
        ] = {}  # num -> (revision, ts, conflict)
        self._limit: dict[str, int] = dict(PAGED)  # current fetch limit per paged view
        self._search_query = ""  # Search tab query (ctrl+f)
        self._merged_branch = MERGE_BRANCHES[0]  # Merged tab edition branch (b toggles)
        self._locked_branches: set[str] = set()  # branches frozen for submit (Gerrit access)
        self._search_modal = None  # blocking "Searching…" overlay, while in flight
        self._nav_ts = 0.0  # last user list-navigation keypress
        self._pending_rebuild: dict[str, tuple] = {}  # reloads deferred while navigating
        self._bp_declined: set[int] = set()  # backport-vote offers you said no to
        self._landed: dict[int, dict] = {}  # merged by a targeted refresh (see _patch_changes)
        # per-view foreign chain members revealed with `E` (off-view, I'm not
        # reviewer/cc): {vid: {num: {"change": dict, "ex": extras}}}. Re-merged into
        # each view on every _apply so they survive background reloads.
        self._expanded: dict[str, dict[int, dict]] = {}
        self._last = time.time()
        self._load_cache()  # instant view from the last run
        if START_TAB in {v for v, *_ in VIEWS}:
            self.query_one(TabbedContent).active = START_TAB
        self.refresh_all()
        self.set_interval(1.0, self._tick)
        if AUTORELOAD > 0:
            self.set_interval(AUTORELOAD, self._auto_reload)
        if NET_LOG_ON:  # one stats line a minute -> the log doubles as a time series
            self.set_interval(60.0, self._log_net_stats)
        self.call_after_refresh(lambda: self.active_table().focus())

    def _update_badge(self) -> None:
        # dock badge mirrors the *visible* attention count (changes that are your turn),
        # so it matches the ! markers: only your working tabs (mine/review/cc), and not
        # snoozed/hidden changes. Independent of notifications; falls as you address them.
        expected = {vid for vid, *_ in VIEWS if vid not in LAZY}
        attn = {
            num
            for vid in expected
            for num, ex in self._unres.get(vid, {}).items()
            if ex.get("attention") and str(num) not in TRIAGE["snoozed"]
        }
        # plus the watches that fired and haven't been looked at — those you asked for
        # by name, so they count even on a change that is snoozed or in a lazy tab
        set_badge(len(attn | alerts()))

    def _rerender_locked_tables(self) -> None:
        # the lock set changed: rows whose change data didn't change won't otherwise
        # repaint, so reload the open tables to refresh the branch-column lock marker
        for vid, tbl in self._each_table():
            if vid not in LAZY and vid in self._model:
                tbl.load(self._model[vid], self._unres.get(vid, {}))

    def _update_lockbar(self) -> None:
        # bottom banner naming the frozen branches that matter to you: the active edition
        # branches + any branch your loaded changes target (not the ~100 permanent release locks)
        try:
            bar = self.query_one("#lockbar", Static)
        except Exception:
            return
        # only the locked project's branches: another repo's 2.4.0 is not frozen
        shown = {
            ch.get("branch")
            for chs in self._model.values()
            for ch in chs
            if branch_locked(ch, self._locked_branches)
        }
        relevant = sorted(self._locked_branches & (shown | set(MERGE_BRANCHES)))
        bar.set_class(bool(relevant), "on")
        bar.update(
            Text(f"🔒 submit frozen on: {', '.join(relevant)}", style="bold white on red")
            if relevant
            else ""
        )

    def notify(self, message: str, *, markup: bool = False, **kwargs: object) -> None:
        """Notifications are plain text by default (markup=False).

        gmine never uses content markup in toasts, and error toasts routinely carry an
        exception string containing '[' — a subprocess.TimeoutExpired str() embeds the
        whole ssh command list, e.g. a `gerrit query ['ssh', '-p', ...]` timeout.
        Textual parses notify messages as console markup by DEFAULT, so an unescaped
        '[' raises MarkupError *inside the toast's render*, i.e. during the layout
        pass: it crashes the whole app rather than showing a harmless toast, and leaves
        things like the search spinner stuck forever. This is not hypothetical — it
        crashed gmine four times before the default was flipped here.

        Opt back into markup explicitly if a caller ever needs it.
        """
        super().notify(message, markup=markup, **kwargs)

    async def prompt_credentials(
        self, service: str, token_hint: str, store_default: bool
    ) -> None | tuple[tuple[str, str], bool]:
        """A CredentialPrompt on a dialog. For Jira, whose token has no user, it asks for
        the token alone."""
        dialog = CredentialsDialog(service, token_hint, store_default, token_only=service == "Jira")
        return await self.push_screen_wait(dialog)

    def on_unmount(self) -> None:
        set_badge(0)  # don't leave a stale badge after quitting

    def _mark_refreshed(self) -> None:
        self._last = time.time()
        self._tick()

    def _tick(self) -> None:
        # the periodic timer can still fire while the app is tearing down, when the last
        # screen has already been popped — and `self.screen` raises ScreenStackError on an
        # empty stack. Nothing below has anything to update at that point.
        if not self.screen_stack:
            return
        self._check_focus_request()
        # a timed do-not-notify expiring is itself the trigger for the catch-up: waiting
        # for the next reload would sit on it for a whole poll interval
        if self._dnd_held and not dnd_active():
            self._send_catchup()
        if self._alerts_dirty and not isinstance(self.screen, ModalScreen):
            self._alerts_dirty = False
            self._reapply_current()  # paint the ▌ / ⚑ a watch just earned
        # wake timed snoozes the moment they elapse (don't wait for the next reload) so
        # the per-tab 💤 indicator + badge update promptly
        if not isinstance(self.screen, ModalScreen):
            now_t = time.time()
            elapsed = [
                k
                for k, v in TRIAGE["snoozed"].items()
                if isinstance(v, str) and v.startswith("until:") and now_t >= float(v[6:] or 0)
            ]
            if elapsed:
                for k in elapsed:
                    TRIAGE["snoozed"].pop(k, None)
                save_triage(TRIAGE)
                self._reapply_current()
        # query() never raises (unlike query_one): a modal screen can be on top,
        # in which case the tables aren't in scope — just skip the loading check.
        tables = list(self.query(ChangeTable))
        if tables and (self._reloading or any(t.loading for t in tables)):
            self.sub_title = getattr(self, "_cache_note", None) or "loading…"
            return
        self._cache_note = None
        if getattr(self, "_offline", False):
            self.sub_title = "⚠ offline — data from " + time.strftime(
                "%H:%M", time.localtime(getattr(self, "_last", 0))
            )
            return
        d = int(time.time() - getattr(self, "_last", time.time()))
        base = (
            f"updated {d}s ago"
            if d < 60
            else f"updated {d // 60}m ago"
            if d < 3600
            else f"updated {d // 3600}h ago"
        )
        self.sub_title = base + self._status_suffix()

    def _status_suffix(self) -> str:
        bits = []
        if TRIAGE["pinned"]:
            bits.append(f"📌{len(TRIAGE['pinned'])}")
        if TRIAGE["snoozed"]:
            bits.append(
                f"💤{len(TRIAGE['snoozed'])}" + ("(shown)" if ChangeTable.show_snoozed else "")
            )
        if WATCHES:
            bits.append(f"⏰{len(WATCHES)}")
        if dnd_label():
            bits.append(dnd_label())
        flt = self.query("#filter").results(Input)
        if (box_ := next(flt, None)) and box_.has_class("on") and box_.value:
            bits.append(f"/{box_.value}")
        if NET_LOG_ON:  # measuring traffic: show the live request rate
            r = net_rates()
            bits.append(f"⇅{r['5m']}/5m ({r['total']})")
        return ("   ·   " + "  ".join(bits)) if bits else ""

    def _log_net_stats(self) -> None:
        r = net_rates()
        netlog("stats", "requests", note=" · ".join(f"{k} {v}" for k, v in r.items()))

    def _check_focus_request(self) -> None:
        # a clicked notification wrote a change id here -> jump to it
        try:
            with open(FOCUS_FILE) as f:
                n = f.read().strip()
            os.remove(FOCUS_FILE)
        except Exception:
            return
        if isinstance(self.screen, ModalScreen):
            return
        if n == "log":  # the catch-up rollup: show what you missed
            self.action_event_log()
        elif n.isdigit():
            self._goto_change(n)

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        # while a modal (input/confirm/vote/diff) is open, let it own the keyboard —
        # except the global force-quit (ctrl+q), which must work everywhere, and open_url:
        # clickable links in a modal (comment URLs, werk/jira refs in the diff) fire
        # `app.open_url` via @click meta, which also routes through check_action; it's a
        # mouse-only browser-open with no bearing on keyboard ownership, so never block it.
        if isinstance(self.screen, ModalScreen):
            return action in ("force_quit", "open_url")
        return True

    def action_force_quit(self) -> None:
        log_exit("ctrl+q")
        self.exit()

    def on_key(self, event: events.Key) -> None:
        # remember when the user is actively navigating the list, so a background
        # reload won't rebuild the table (and eat keypresses) mid-navigation
        if isinstance(self.focused, ChangeTable) and event.key in NAV_KEYS:
            self._nav_ts = time.time()
        # From the tab bar: Down enters the list at the first row, Up at the last
        if event.key in ("down", "up") and isinstance(self.focused, Tabs):
            tbl = self.active_table()
            tbl.focus()
            if tbl.row_count:
                tbl.move_cursor(row=0 if event.key == "down" else tbl.row_count - 1)
            event.stop()

    def focus_tabs(self) -> None:
        tabs = self.query(Tabs)
        if tabs:
            tabs.first().focus()

    # -- data ---------------------------------------------------------------
    def _vid(self) -> str:
        return self.query_one(TabbedContent).active

    def active_table(self) -> ChangeTable:
        return self.query_one(f"#tbl-{self._vid()}", ChangeTable)

    def _set_loading(self, state: bool) -> None:
        # Textual's `loading` DISABLES the widget (no focus, no keys) under its spinner.
        # A table already showing rows (the startup cache, the previous reload) stays
        # live instead: the reload patches it in place, and the subtitle says loading…
        # — Ctrl+R used to lock every list for the whole ssh round-trip.
        self._reloading = state
        for vid, *_ in VIEWS:
            if vid in LAZY:  # lazy tabs spin only on their own reload
                continue
            tbl = self.query_one(f"#tbl-{vid}", ChangeTable)
            tbl.loading = state and not tbl.row_count
        if state:
            self.sub_title = getattr(self, "_cache_note", None) or "loading…"

    def _route_wip(self, vid: str, changes: list, unres: dict) -> list:
        """Route the WIP changes pulled in by the is:wip attention:self clause (see
        _view_query) to the correct tab by role. Gerrit surfaces those drafts via the
        attention set, which carries no reviewer-vs-CC distinction, so decide per row:
        a change where I'm a CC belongs on the cc tab, otherwise on review. Non-WIP rows
        are already scoped by the reviewer:/cc: clause and pass through untouched."""
        if vid not in ("review", "cc"):
            return changes
        me = remote().user
        kept = []
        for c in changes:
            ex = unres.get(c["number"], {})
            if ex.get("state") == "WIP":
                am_cc = me in ex.get("ccs", set())
                if (vid == "cc") != am_cc:  # cc tab keeps my-CC drafts; review the rest
                    continue
            kept.append(c)
        return kept

    def _view_query(self, vid: str) -> str:
        if vid == "search":
            q = self._search_query
        elif vid == "merged":
            q = f"status:merged branch:{self._merged_branch}"
        else:
            q = next(query for v, _t, query, _o in VIEWS if v == vid)
            if vid in ("review", "cc") and "attention:self" not in q:
                # Gerrit's reviewer:/cc: predicates never match work-in-progress changes,
                # so a WIP draft I'm on stays invisible here until the owner marks it ready.
                # Their escape hatch is the attention set: is:wip attention:self *does* match.
                # Pull those in; _route_wip sorts each by role (my-CC -> cc, else -> review).
                q = f"({q}) OR (is:wip attention:self NOT owner:self)"
        if not q:  # nothing to search yet (empty Search tab)
            return ""
        if vid in PAGED:  # paged views fetch up to the current limit
            q += f" limit:{self._limit.get(vid, PAGED[vid])}"
        return q

    def _merge_expanded(self, vid: str, changes: list, unres: dict) -> tuple[list, dict]:
        """Fold this view's revealed foreign chain members (from `E`) into its changes
        and extras. Drops any that have since entered the real query (I got added as a
        reviewer), or gone merged/abandoned. Returns fresh (changes, unres) — the caller
        keeps `self._model[vid]` pointing at the pure query results."""
        exp = self._expanded.get(vid)
        if not exp:
            return changes, unres
        present = {c["number"] for c in changes}
        merged = list(changes)
        unres = dict(unres)
        for num, rec in list(exp.items()):
            if num in present or rec["change"].get("status") in ("MERGED", "ABANDONED"):
                exp.pop(num, None)  # now in-view or landed -> stop revealing it
                continue
            merged.append(rec["change"])
            unres[num] = rec["ex"]
        if not exp:
            self._expanded.pop(vid, None)
        return merged, unres

    async def _refresh_expanded_members(self, vid: str) -> dict[int, dict]:
        """Re-fetch this view's revealed foreign chain members (from `E`) so their
        votes / CI / state don't go stale across reloads. Returns {num: {"change",
        "ex"}} for the members re-fetched (status updated so _merge_expanded can prune
        landed ones), or {} if nothing is expanded. Runs in the refresh worker;
        a network hiccup returns {} (keep last-known)."""
        exp = self._expanded.get(vid)
        if not exp:
            return {}
        nums = list(exp)
        q = " OR ".join(f"change:{n}" for n in nums)
        try:
            rows = await gerrit_query(q)
            ex = await extras_map(q, conflicts=False)
        except Exception:
            return {}
        by = {r["number"]: r for r in rows}
        fresh: dict[int, dict] = {}
        for num in nums:
            r = by.get(num)
            if r is not None:  # updated status prunes landed members
                fresh[num] = {"change": {**r, "_foreign": True}, "ex": ex.get(num, {})}
        return fresh

    def _apply_expanded_refresh(self, vid: str, fresh: dict[int, dict]) -> None:
        """Fold freshly re-fetched foreign members back into self._expanded — updating
        only members still tracked (so a concurrent `E` isn't clobbered)."""
        exp = self._expanded.get(vid)
        if not exp:
            return
        for num, rec in fresh.items():
            if num in exp:
                exp[num] = rec

    def _auto_snooze_plus2(self, vid: str, changes: list) -> None:
        """Review tab: once I have given +2, snooze the change until its next patchset.

        Same state a manual z → "Until next patchset" writes (`ps:<n>`), so waking it
        (z), revealing it (Z) and the merged/abandoned reconcile all work unchanged.
        Costs nothing: my vote rides in on the ssh query's currentPatchSet.approvals.

        The (change, patchset) pair is recorded in TRIAGE["auto"], and that record is
        what makes the rule leave you alone — wake one by hand and it stays awake,
        because the rule re-arms only when a new patchset lands (which drops my +2
        anyway). A change snoozed some other way is skipped, not overwritten.
        """
        if not AUTO_SNOOZE_PLUS2 or vid != AUTO_SNOOZE_VIEW:
            return
        me = self._my_username()
        if not me:
            return
        auto, snz = auto_snoozed(), TRIAGE["snoozed"]
        hit = []
        for c in changes:
            num = str(c["number"])
            ps = str((c.get("currentPatchSet") or {}).get("number"))
            if auto.get(num) == ps or num in snz:  # already decided, or hidden anyway
                continue
            if my_cr_vote(c, me) >= 2:
                snz[num] = f"ps:{ps}"
                auto[num] = ps
                hit.append(num)
        if hit:
            save_triage(TRIAGE)
            self.notify(f"+2 → snoozed {len(hit)} change(s) until the next patchset", timeout=3)

    def _auto_snooze_refreshed(self, changes: list) -> None:
        """Run the +2 rule over a targeted refresh's results, for the rows the review
        view actually holds.

        The rule is about finishing *someone else's* review, so it stays scoped to that
        one view exactly as it is in `_apply`: a +2 arriving on a change sitting on the
        Mine tab is somebody approving my work, and hiding that would be backwards."""
        tables = self.query(f"#tbl-{AUTO_SNOOZE_VIEW}")
        if not tables:
            return
        in_view = {c["number"] for c in tables.first(ChangeTable).changes}
        mine = [c for c in changes if c["number"] in in_view]
        if mine:
            self._auto_snooze_plus2(AUTO_SNOOZE_VIEW, mine)

    def _auto_snooze_commented(self, nums: list[int]) -> None:
        """Review tab: once I have published a comment on a change, snooze it until its
        next patchset — I have said my say, and it only needs me again when the owner
        pushes. The counterpart of the +2 rule for the reviews that end in words rather
        than a vote (a question, a "please fix this", an answer in a thread).

        Writes exactly the state a manual z → "Until next patchset" writes (`ps:<n>`),
        so waking it (z), revealing it (Z) and the merged/abandoned reconcile all work
        unchanged. Costs no request: the patchset number rides in on the review row
        gmine already holds.

        Membership in the review query's own result set (`_model`, not the table, which
        also carries revealed foreign rows) is what "review tab only" means here —
        commenting on my own change must not hide it from Mine.

        Unlike the +2 rule this fires on an action rather than on every reload, so it
        needs no TRIAGE["auto"] record to leave a hand-woken change alone: nothing
        re-runs it until I publish again, and then hiding it again is what I asked for.
        A change snoozed some other way (1h, tomorrow) is skipped, not overwritten.
        """
        if not AUTO_SNOOZE_COMMENT:
            return
        by = {c["number"]: c for c in self._model.get(AUTO_SNOOZE_VIEW) or []}
        snz = TRIAGE["snoozed"]
        hit = []
        for n in nums:
            ch = by.get(n)
            if ch is None or str(n) in snz:  # not a change I review, or hidden anyway
                continue
            ps = str((ch.get("currentPatchSet") or {}).get("number"))
            snz[str(n)] = f"ps:{ps}"
            hit.append(n)
        if not hit:
            return
        save_triage(TRIAGE)
        self.notify(f"commented → snoozed {len(hit)} change(s) until the next patchset", timeout=3)
        self._reapply_current()  # the row goes now, not at the next reload

    def _apply(
        self,
        vid: str,
        changes: list[dict],
        unres: dict[int, dict],
        patch: bool = False,
        old_extras: dict | None = None,
        visible_only: bool = False,
    ) -> None:
        self._model[vid] = changes  # latest data per view (cache source)
        self._auto_snooze_plus2(vid, changes)  # before the rows are laid out (_apply_triage)
        self._update_lockbar()  # this view's branches may add/remove a lock
        tbl = self.query_one(f"#tbl-{vid}", ChangeTable)
        # there may be more to load when a paged view filled its current limit (pure
        # query count — revealed foreign rows below mustn't inflate it)
        tbl.more = vid in PAGED and len(changes) >= self._limit.get(vid, 0)
        changes, unres = self._merge_expanded(vid, changes, unres)  # revealed foreign rows
        if patch and old_extras is not None and not tbl.more and tbl.row_count:
            ordered = tbl.layout_rows(list(changes))
            if [c["number"] for c in ordered] == [c["number"] for c in tbl.changes]:
                # same membership + order: patch only the rows whose data changed.
                # `_chain` is part of that comparison — it used to be stripped out, which
                # was tolerable only while connectors churned on every reload anyway; now
                # they're stable, a changed connector is real news and must be repainted.
                old_by = {c["number"]: c for c in tbl.changes}
                for ch in ordered:
                    n = ch["number"]
                    if ch != old_by[n] or unres.get(n, {}) != old_extras.get(n, {}):
                        tbl.update_change(ch, unres.get(n, {}))
                tbl.refresh_ages()  # ages drift even on unchanged rows
                tbl.loading = False
                self._tab_label(vid, changes, unres)
                return
        # Membership/order changed -> a full rebuild (clear + re-add). If the user is
        # actively navigating this list, defer it: rebuilding now would reset the scroll
        # and swallow their up/down keypresses. Re-applies as soon as they pause.
        if patch and tbl.has_focus and time.time() - self._nav_ts < NAV_QUIET:
            self._pending_rebuild[vid] = (changes, unres)
            self.set_timer(NAV_QUIET, lambda: self._flush_rebuild(vid))
            return
        self._pending_rebuild.pop(vid, None)
        if visible_only and vid != self._vid():
            # a triage change (pin, snooze, Z) re-applied every tab: rebuilding the hidden
            # ones is ~2 ms a row you can't see. The label (counts, 💤) updates now; the
            # rows are rebuilt from the model when the tab is next opened.
            self._stale_tabs.add(vid)
            self._tab_label(vid, changes, unres)
            return
        self._stale_tabs.discard(vid)
        tbl.load(changes, unres)
        tbl.loading = False
        self._tab_label(vid, changes, unres)

    def _flush_rebuild(self, vid: str) -> None:
        if vid not in self._pending_rebuild:
            return  # already applied by a later reload
        if time.time() - self._nav_ts < NAV_QUIET:  # still navigating -> wait a bit more
            self.set_timer(NAV_QUIET, lambda: self._flush_rebuild(vid))
            return
        changes, unres = self._pending_rebuild.pop(vid)
        tbl = self.query_one(f"#tbl-{vid}", ChangeTable)
        tbl.load(changes, unres)
        tbl.loading = False
        self._tab_label(vid, changes, unres)

    def _tab_label(self, vid: str, changes: list[dict], unres: dict[int, dict]) -> None:
        title = next(t for v, t, *_ in VIEWS if v == vid)
        if vid == "merged":  # show the edition branch in the tab label
            title = f"Merged·{self._merged_branch}"
        snz = sum(1 for c in changes if str(c["number"]) in TRIAGE["snoozed"])
        # snoozed rows are visible (counted) when this view reveals them (Search, or Z);
        # otherwise they're hidden. The count tracks the visible rows either way; 💤<n>
        # always reports how many are snoozed in this tab (in sync with the window badge).
        try:
            tbl = self.query_one(f"#tbl-{vid}", ChangeTable)
            revealed = tbl.reveal_snoozed or ChangeTable.show_snoozed
        except Exception:
            revealed = False
        visible = (
            changes
            if revealed
            else [c for c in changes if str(c["number"]) not in TRIAGE["snoozed"]]
        )
        att = sum(1 for c in visible if unres.get(c["number"], {}).get("attention"))
        count = f"!{att}/{len(visible)}" if att else f"{len(visible)}"
        if snz:  # how many are snoozed in this tab
            count += f" 💤{snz}"
        # counted over `changes`, not `visible`: an armed watch fires through a snooze,
        # so hiding its ⚑ behind the snooze filter would lose the one thing you asked for
        alert = sum(1 for c in changes if c["number"] in alerts())
        if alert:
            count += f" ⚑{alert}"
        tab = self.query_one(TabbedContent).get_tab(vid)
        # colour the tab when a change here needs you: red for a fired watch you have
        # not looked at yet (you asked for that one by name), yellow for attention
        style = "bold red" if alert else "bold yellow" if att else None
        tab.label = Text(f"{title} ({count})", style=style) if style else f"{title} ({count})"
        tab.set_class(bool(alert), "alert")
        tab.set_class(bool(att) and not alert, "attn")

    @work
    async def refresh_all(self, silent: bool = False) -> None:
        # One reload at a time: nothing else stops a Ctrl+R (or the next auto-reload
        # tick, after a slow ssh minute) from running a second full fan-out alongside
        # the first — double the requests, and two sets of _apply rebuilds. A
        # background tick simply yields to the running reload; a manual one queues
        # behind it, so it still reloads fresh.
        if silent and self._reload_lock.locked():
            netlog("reload", "skipped", note="previous reload still running")
            return
        try:
            async with self._reload_lock:
                await self._refresh_all(silent)
        finally:
            if not silent:  # never leave the tables disabled on an error
                try:
                    self._set_loading(False)
                except RuntimeError:  # app already shut down
                    pass

    async def _refresh_all(self, silent: bool) -> None:
        if not silent:  # silent = periodic background reload, no spinner
            self._set_loading(True)
        await NET.refresh_absences()  # warm the vacation memo before the rows render
        r = net_rates()
        netlog(
            "reload",
            "background" if silent else "manual",
            note="so far: " + " · ".join(f"{k} {v}" for k, v in r.items()),
        )
        jobs = [(vid, self._view_query(vid)) for vid, *_ in VIEWS if vid not in LAZY]
        jobs = [(vid, q) for vid, q in jobs if q]

        # One REST request carrying every view's query (repeated `q=`) instead of one
        # per view. Fetched before the ssh fan-out because each view needs its slice:
        # that trades ~one round-trip of latency for five fewer requests per reload.
        # An empty result means the batch failed -> each view falls back on its own.
        batched = await extras_maps([q for _, q in jobs])

        async def fetch(
            vid: str, query: str
        ) -> tuple[str, list[dict] | None, dict | None, dict | None, Exception | None]:
            try:
                changes = await gerrit_query(query)
                slice_ = batched.get(query)
                # copy per view: two views can carry the same query, and the batch
                # deduped it to one shared dict that each view then patches (conflict
                # carry-over, async probe results) independently
                unres = (
                    {n: dict(ex) for n, ex in slice_.items()}
                    if slice_ is not None
                    else await extras_map(query, conflicts=False)
                )
                changes = self._route_wip(vid, changes, unres)  # WIP drafts -> right tab
                for c in changes:  # dashed ┆ filled in after the fan-out, in
                    c["_open_deps"] = []  # one call for every view (see _annotate_deps)
                fresh_exp = await self._refresh_expanded_members(vid)  # re-fetch revealed rows
                # conflicts probed asynchronously afterwards (don't block the list)
                return vid, changes, unres, fresh_exp, None
            except Exception as e:
                return vid, None, None, None, e

        collected: dict[str, list] = {}
        if jobs:
            for next_done in asyncio.as_completed([fetch(vid, q) for vid, q in jobs]):
                vid, changes, unres, fresh_exp, err = await next_done
                if err is not None or changes is None or unres is None:
                    if not silent:
                        self.notify(f"{vid}: {err}", severity="error")
                    continue
                old_ex = dict(self._unres.get(vid, {}))
                carry_probe_state(old_ex, unres)  # keep probed markers until re-probed
                self._unres[vid] = unres
                collected[vid] = changes
                if fresh_exp:  # refresh revealed foreign rows before applying
                    self._apply_expanded_refresh(vid, fresh_exp)
                self._apply(vid, changes, unres, silent, old_ex)
                self.probe_conflicts(vid, list(unres), _revisions(changes))
                waiting = [n for n, ex in unres.items() if ex.get("unres")]
                self.probe_replies(vid, waiting, _stamps(changes))
        prev_locked = self._locked_branches
        # manual refresh (Ctrl+R) bypasses the access-map TTL; background reloads don't
        self._locked_branches = await NET.locked_branches(force=not silent)
        self._update_lockbar()
        if self._locked_branches != prev_locked:  # a branch (un)froze -> repaint the
            self._render_detail()  # detail banner and the
            self._rerender_locked_tables()  # branch-column locks
        await self._annotate_deps(collected)  # dashed ┆ — one call for all views
        await self._check_notifications(collected)  # off-UI-thread (notify-send subprocess)
        self._offer_backport_votes()
        self._save_cache(collected)
        await self._reconcile_snoozes(collected)  # drop snoozes for merged/abandoned changes
        self._offline = bool(jobs) and not collected  # every view failed -> probably no VPN
        if collected:
            self._mark_refreshed()

    def _offer_backport_votes(self, fresh: Iterable[dict] = ()) -> None:
        """Ask whether to carry a merged original's review onto its picks.

        Main thread. Runs after every reload AND every targeted refresh or local repaint
        (_patch_changes): with only the reload behind it, the offer waited out a whole
        autoreload interval after you pressed `s` on the original. The pool is every row
        any tab holds (the same one the 🍒 reads), plus `fresh` and the changes a
        targeted refresh saw merge — a merged original leaves the open tabs at exactly
        that moment, and Closed is lazy, so without them the one row that makes the pick
        pending was never in the pool until a restart restored Closed from the cache.

        It obeys the rules that modal learned the hard
        way (see ChoiceScreen): Cancel goes LAST because that is what gets focus, and the
        screen ignores everything for a second after it lands. It also stands down
        whenever another screen is up — a diff, a vote dialog, the Jira ask — and simply
        tries again on the next reload rather than stealing the keyboard.

        A declined offer is remembered for the session: this runs on every reload, and a
        question you already answered must not come back every 60 seconds. Voting by hand
        with `v`/`o` clears it the honest way, by making the pick no longer pending.
        """
        if not BACKPORT_AUTOVOTE or FAKE:
            return
        pool = list({**self._bynum(), **self._landed, **{c["number"]: c for c in fresh}}.values())
        pend = [
            (p, o)
            for p, o in pending_backport_votes(pool, self._my_username())
            if p["number"] not in self._bp_declined
        ]
        if not pend or len(self.screen_stack) > 1:
            return
        lines = "\n".join(
            f"  #{p['number']} {p.get('branch', ''):7} ← #{o['number']} "
            f"{'merged' if o.get('status') == 'MERGED' else 'gated submit'}"
            f"  {ell(p.get('subject', ''), 40)}"
            for p, o in pend[:8]
        )
        more = f"\n  … and {len(pend) - 8} more" if len(pend) > 8 else ""
        nums = [p["number"] for p, _ in pend]
        labels = "  ".join(f"{k}{v:+d}" for k, v in BACKPORT_VOTE_LABELS.items())
        prompt = (
            f"Carry the original's review onto {len(nums)} cherry-pick(s)?\n{lines}{more}\n{labels}"
        )
        self.push_screen(
            ChoiceScreen(prompt, [("vote", f"Vote {len(nums)}"), ("cancel", "Cancel")]),
            lambda ans, ns=nums: self._do_backport_votes(ns, ans),
        )

    def _do_backport_votes(self, nums: list[int], answer: str | None) -> None:
        # answered either way -> don't ask again this session. On "vote" that also covers
        # the gap before the +2 is painted, when a repaint would otherwise re-raise it.
        self._bp_declined.update(nums)
        if answer != "vote":  # Escape, Cancel, or the modal dismissed
            return
        self._bulk_review(nums, dict(BACKPORT_VOTE_LABELS), "backport review")

    async def _annotate_deps(self, collected: dict) -> None:
        """Fill every view's dashed-┆ parents in ONE request, after the rows have rendered.

        This used to be one heavy ssh query *per view*, run inside that view's fetch —
        so a view's rows could not appear until a query that wanted a single field per
        change had come back with every file, comment and reviewer attached. Three views,
        three such queries: 0.8 s each on a good minute and 19–28 s each on a bad one,
        all of it in front of the list. Now the rows render as soon as their own query
        lands and the dashes follow a few hundred ms later, for one request instead of
        three. Views whose dashes did not actually change are not re-rendered."""
        off: set = set()
        for changes in collected.values():
            off |= offview_parents(changes)
        if FAKE or not off:
            return
        open_off = await open_status(off)
        for vid, changes in collected.items():
            if apply_open_deps(changes, open_off):
                self._apply(vid, changes, self._unres.get(vid, {}), True)

    async def _reconcile_snoozes(self, collected: dict) -> None:
        # Snoozes for changes that have since merged/abandoned can never wake —
        # a ps:/update: snooze waits for a new patchset that will never arrive,
        # and the change is gone from every open-only tab — so they inflate the
        # 💤 badge while showing in no tab (header counted len(snoozed), tabs only
        # count snoozes present in their loaded rows). Drop the provably-terminal
        # ones. An open change merely outside the current query window isn't
        # confirmed terminal, so it's left snoozed. The mutation is _drop_snoozes.
        if FAKE or not collected or not TRIAGE["snoozed"]:
            return
        loaded = {str(c["number"]) for chs in collected.values() for c in chs}
        orphans = [k for k in TRIAGE["snoozed"] if k not in loaded]
        if not orphans:
            return
        try:
            rows = await gerrit_query(" OR ".join(f"change:{k}" for k in orphans))
        except Exception:
            return
        terminal = {str(o["number"]) for o in rows if o.get("status") in ("MERGED", "ABANDONED")}
        dead = [k for k in orphans if k in terminal]
        if dead:
            self._drop_snoozes(dead)

    def _drop_snoozes(self, dead: list) -> None:
        # a merged/abandoned change never gets another patchset, so its +2 auto-snooze
        # record can never re-arm either — drop it with the snooze itself
        auto = auto_snoozed()
        pruned = [k for k in dead if auto.pop(k, None) is not None]
        gone = [k for k in dead if TRIAGE["snoozed"].pop(k, None) is not None]
        if gone or pruned:
            save_triage(TRIAGE)
            self._tick()  # refresh the 💤 badge promptly

    @work
    async def probe_replies(self, vid: str, nums: list[int], stamps: dict | None = None) -> None:
        """Async: classify each change's unresolved threads — awaiting my reply (↩) and
        how many are my own open comments (💭). Only changes with unresolved comments
        are probed, and one fetch answers both.

        `stamps` = {num: lastUpdated} from the list query. A comment can't have
        arrived without moving lastUpdated, so an unchanged stamp replays the cached
        verdict instead of re-fetching the change's whole comment set."""
        if FAKE or not nums:
            return
        me = await NET.my_account_id()
        if not me:
            return
        stamps = stamps or {}
        res: dict[int, dict] = {}
        todo: list[int] = []
        for n in nums:
            lu, hit = str(stamps.get(n, "")), self._reply_probe.get(n)
            if lu and hit and hit[0] == lu:
                res[n] = hit[1]  # untouched since the last probe
            else:
                todo.append(n)
        netlog("probe", f"replies {vid}", note=f"{len(todo)} probed · {len(nums) - len(todo)} memo")
        if todo:

            async def probe(n: int) -> tuple[int, dict | None]:
                return await probe_reply(n, me)

            for n, r in await gather_bounded(probe, todo):
                if r is not None:
                    res[n] = r
                    self._reply_probe[n] = (str(stamps.get(n, "")), r)
        self._apply_replies(vid, res)

    def _apply_replies(self, vid: str, res: dict) -> None:
        tables = self.query(f"#tbl-{vid}")
        tbl = tables.first(ChangeTable) if tables else None
        ex_map = self._unres.get(vid, {})
        for n, r in res.items():
            ex = ex_map.get(n)
            if ex is None or (ex.get("reply"), ex.get("unres_mine")) == (r["reply"], r["mine"]):
                continue
            ex["reply"], ex["unres_mine"] = r["reply"], r["mine"]
            if tbl is not None:
                ch = next((c for c in tbl.changes if c["number"] == n), None)
                if ch:
                    tbl.update_change(ch, ex)

    @work
    async def probe_conflicts(self, vid: str, nums: list[int], revs: dict | None = None) -> None:
        """Async mergeable probes; patches only rows whose conflict state changed.

        One request per change per reload was gmine's single largest source of REST
        traffic. Mergeability only goes stale two ways: a new patchset (caught by the
        revision key, re-probed at once) or the target branch moving underneath —
        invisible from here, so an unchanged revision is re-probed on the slow
        CONFLICT_TTL cadence instead of every reload. Rows this view is hiding
        (snoozed) aren't probed at all: nothing would display the answer.

        `revs` = {num: currentPatchSet.revision} from the list query."""
        if FAKE or not nums:
            return
        revs, now = revs or {}, time.time()
        res: dict[int, dict] = {}
        todo: list[int] = []
        hidden = (
            TRIAGE["snoozed"] if not (ChangeTable.show_snoozed or vid in REVEAL_SNOOZED) else {}
        )
        for n in nums:
            if str(n) in hidden:
                continue
            rev, hit = str(revs.get(n, "")), self._conflict_probe.get(n)
            if hit and rev and hit[0] == rev and now - hit[1] < CONFLICT_TTL:
                res[n] = hit[2]
            else:
                todo.append(n)
        netlog(
            "probe",
            f"conflicts {vid}",
            note=f"{len(todo)} probed · "
            f"{len(res)} memo · {len(nums) - len(todo) - len(res)} hidden",
        )
        for n, conflict in await gather_bounded(probe_conflict, todo):
            if conflict is not None:
                res[n] = conflict
                self._conflict_probe[n] = (str(revs.get(n, "")), now, conflict)
        self._apply_conflicts(vid, res)

    def _apply_conflicts(self, vid: str, res: dict) -> None:
        tables = self.query(f"#tbl-{vid}")
        tbl = tables.first(ChangeTable) if tables else None
        ex_map = self._unres.get(vid, {})
        for n, conflict in res.items():
            ex = ex_map.get(n)
            if ex is None or ex.get("conflict") == conflict:
                continue
            ex["conflict"] = conflict
            if tbl is not None:
                ch = next((c for c in tbl.changes if c["number"] == n), None)
                if ch:
                    tbl.update_change(ch, ex)

    @work
    async def refresh_changes(self, nums: list[int]) -> None:
        """Targeted refresh: re-fetch only these changes and patch their rows in
        place — no full reload, cursor/scroll untouched. Rows that come back
        merged/abandoned leave the open-only views right here (see _patch_changes),
        so nothing has to wait for the next full reload."""
        if not nums:
            return
        self._mark_pending(nums)  # dim + ⟳ until data lands
        query = " OR ".join(f"change:{n}" for n in nums)
        try:
            changes, extras = await gerrit_query(query), await extras_map(query)
        except Exception as e:
            self.notify(f"refresh: {e}", severity="error")
            self._restore_rows(nums)  # un-dim from the model
            return
        self._patch_changes(changes, extras)

    def _bynum(self) -> dict[int, dict]:
        """Every change any tab holds, plus the chain members `E` revealed, by number."""
        bynum = {c["number"]: c for chs in list(self._model.values()) for c in chs}
        for exp in list(self._expanded.values()):
            for n, rec in exp.items():
                bynum.setdefault(n, rec["change"])
        return bynum

    def submit_chain(self, num: int) -> list[int]:
        """`num` and every loaded ancestor of it — exactly the rows Gerrit's submit takes
        along ("+parents"), which in the list sit *below* `num` in its chain block, since
        chains are drawn tip first.

        Fork siblings and children are deliberately left out: a submit doesn't touch
        them. The walk follows `dependsOn` (the same links order_chains lays out) across
        every loaded view plus the members `E` revealed, and stops at the first ancestor
        no tab holds — there would be no row to update for it anyway."""
        bynum = self._bynum()
        out, seen, cur = [num], {num}, num
        while True:
            deps = (bynum.get(cur) or {}).get("dependsOn") or ()
            nxt = next(
                (d["number"] for d in deps if d["number"] in bynum and d["number"] not in seen),
                None,
            )
            if nxt is None:
                return out
            out.append(nxt)
            seen.add(nxt)
            cur = nxt

    def after_vote(self, num: int, ok: bool | str | None) -> None:
        """Refresh what a VoteScreen actually did: a submit lands the whole ancestor
        chain, a plain vote only touches the one change."""
        if ok:
            self.refresh_changes(self.submit_chain(num) if ok == SUBMITTED else [num])

    def _extras_for(self, nums: Iterable[int]) -> dict:
        """The extras (💬 counts, attention, conflict…) the rows already hold, by number.

        _patch_changes writes whatever extras it is handed straight into self._unres, so
        painting with an empty dict would blank the comment counts off every row it
        touches. A local repaint changes no extras, so it hands the current ones back."""
        out: dict = {}
        for per_view in self._unres.values():
            for n, ex in per_view.items():
                if n in set(nums):
                    out.setdefault(n, ex)
        return out

    def paint_local(self, patched: list) -> None:
        """Repaint these locally-patched change dicts now, with no request.

        Main thread only (it touches widgets); the action workers reach it through
        call_from_thread, like every other UI hop they make."""
        if patched:
            self._patch_changes(patched, self._extras_for([c["number"] for c in patched]))

    def paint_local_votes(self, nums: list, labels: dict) -> None:
        """Show my just-cast `labels` on these rows before the refresh confirms them."""
        me, bynum = self._my_username(), self._bynum()
        if not me:
            return
        self.paint_local([with_local_votes(ch, labels, me) for n in nums if (ch := bynum.get(n))])

    def paint_local_gated(self, nums: list) -> None:
        """Show ' gating ' on these rows the moment the gated-submit comment is in."""
        me, bynum = self._my_username(), self._bynum()
        self.paint_local([with_local_gated_submit(ch, me) for n in nums if (ch := bynum.get(n))])

    def paint_local_merged(self, nums: list) -> None:
        """Drop these rows out of the open-only views right after a successful submit."""
        bynum = self._bynum()
        self.paint_local([with_local_merged(ch) for n in nums if (ch := bynum.get(n))])

    def _each_table(self) -> Iterator[tuple[str, ChangeTable]]:
        # Memoized: the tables are composed once and never replaced, but a query() walks
        # and selector-matches the whole DOM — and _row reaches this through
        # _family_pool, so an uncached lookup made one 80-row rebuild cost ~700 ms of
        # frozen UI (93% of it in textual.css.match). Re-resolved only if a cached
        # table ever detaches, and memoized only once every view's table exists.
        cache = getattr(self, "_tables", None)
        if cache is None or not all(t.is_attached for t in cache.values()):
            cache = {}
            for vid, *_ in VIEWS:
                tables = self.query(f"#tbl-{vid}")
                if tables:
                    cache[vid] = tables.first(ChangeTable)
            self._tables = cache if len(cache) == len(VIEWS) else None
        yield from cache.items()

    def begin_action(self, nums: list[int]) -> None:
        """Dim these rows with ⟳ *now* — before the request goes out.

        The marker used to appear only once the refresh that follows a request started,
        so a slow round-trip looked like a swallowed keypress. Every action worker marks
        its rows first (bulk included) and the targeted refresh at the end repaints them;
        the paths that can finish without one call `end_action` / `fail_action` instead,
        because nothing else would clear the ⟳ — a reload only patches rows whose data
        changed, and a failed action changed none."""
        self._mark_pending(list(nums))

    def end_action(self, nums: list[int]) -> None:
        """Un-dim rows whose action finished with nothing left to refetch."""
        self._restore_rows(list(nums))

    def fail_action(self, nums: list[int], msg: str) -> None:
        """Report a failed action and un-dim the rows it had marked."""
        self.notify(msg, severity="error")
        self._restore_rows(list(nums))

    def _mark_pending(self, nums: list[int]) -> None:
        for _vid, tbl in self._each_table():
            for n in nums:
                tbl.mark_pending(n)

    def _restore_rows(self, nums: list[int]) -> None:
        # repaint from the existing model (clears the pending dim after a failure)
        for vid, tbl in self._each_table():
            for n in nums:
                ch = next((c for c in tbl.changes if c["number"] == n), None)
                if ch:
                    tbl.update_change(ch, self._unres.get(vid, {}).get(n, {}))

    def _note_diff_change(self, changes: list) -> None:
        """Hand an open diff view any fresh row for the change it shows — free, since the
        caller already has the data. It only ever gets called when something else went to
        Gerrit anyway (an action's targeted refresh), because the periodic reload is
        suppressed under a modal; `ctrl+r` in the diff view is the deliberate check."""
        scr = next((s for s in reversed(self.screen_stack) if isinstance(s, DiffScreen)), None)
        if scr is None:
            return
        for ch in changes:
            if ch.get("number") == scr.num:
                scr.note_change(ch)
                return

    def _open_only(self, vid: str) -> bool:
        """True when this view can only ever hold open changes, so one that just landed
        has to leave it. The Closed/Merged tabs — and a `Ctrl+F` search for a specific
        change — must keep showing it instead. (The review/cc `OR (is:wip …)` arm carries
        no status: term, but a merged change can't be WIP either.)"""
        return any(t in self._view_query(vid) for t in ("status:open", "is:open"))

    def _drop_rows(self, vid: str, nums: list[int]) -> None:
        """Take landed rows out of one view and re-apply it locally — no network.

        Re-applying beats deleting the rows one by one: a member leaving mid-chain
        changes the connector of every row around it, and only order_chains knows the
        new shape. The cursor follows to the first survivor below what went, so
        submitting a chain leaves you where the list continues rather than at the top."""
        tbl = self.query_one(f"#tbl-{vid}", ChangeTable)
        cur = tbl.current_change()
        follow = None
        if cur and cur["number"] in nums:
            i = tbl.changes.index(cur)
            below = [c["number"] for c in tbl.changes[i + 1 :] if c["number"] not in nums]
            above = [c["number"] for c in tbl.changes[:i] if c["number"] not in nums]
            follow = below[0] if below else above[-1] if above else None
        self._model[vid] = [c for c in self._model.get(vid, []) if c["number"] not in nums]
        for n in nums:
            self._unres.get(vid, {}).pop(n, None)
            (self._expanded.get(vid) or {}).pop(n, None)
        self._apply(vid, self._model.get(vid, []), self._unres.get(vid, {}))
        if follow is not None:
            try:
                tbl.move_cursor(row=tbl.get_row_index(str(follow)))
            except Exception:
                pass

    def _patch_changes(self, changes: list, extras: dict) -> None:
        """Apply a targeted refresh's results: patch the rows that are still open, and
        drop the ones that have landed — or that a snooze now hides — out of the views
        that can't show them.

        Dropping here is what lets a submit skip the full reload it used to trigger: the
        change and the parents it took with it merge, and their rows go rather than
        sitting on as stale open rows until the next reload. Snoozes ride along for the
        same reason: voting +2 with `v` arms the auto-snooze rule on this path, and
        `_apply` — the only other place the rule runs — is a whole background reload
        away, so without this the change you just finished reviewing sits there until
        the next tick."""
        # refresh_changes rebuilt these extras from the list query, which knows nothing
        # the async probes found out — and unlike every full-reload path, nothing
        # re-probes afterwards. Without the carry a targeted refresh drops ↩ and turns
        # each 💭 (an unresolved thread I had the last word in) back into a 💬 "new for
        # me", and it stayed wrong until the next full reload. Mergeability is excluded:
        # this path probes it fresh, so carrying would undo the new verdict.
        carry_probe_state(self._extras_for([c["number"] for c in changes]), extras, conflict=False)
        landed = {c["number"] for c in changes if c.get("status") in ("MERGED", "ABANDONED")}
        self._auto_snooze_refreshed(changes)
        for vid, tbl in self._each_table():
            drop = set(landed) if landed and self._open_only(vid) else set()
            # _apply_triage is the one place that decides hide-vs-wake (and wakes a
            # `ps:` snooze whose patchset moved), so ask it rather than re-deriving the
            # rules here. It reads this table's own show_snoozed/reveal_snoozed, so a
            # view that reveals snoozed rows (Search, or Z) drops nothing.
            shown = {c["number"] for c in tbl._apply_triage(list(changes))}
            drop |= {c["number"] for c in changes} - shown
            gone = [n for n in drop if any(c["number"] == n for c in tbl.changes)]
            hit = False
            for ch in changes:
                if ch["number"] in gone:  # about to leave — don't paint it first
                    continue
                ex = extras.get(ch["number"], {})
                if tbl.update_change(ch, ex):
                    self._unres.setdefault(vid, {})[ch["number"]] = ex
                    hit = True
            if gone:
                self._drop_rows(vid, gone)  # re-applies the view (incl. its tab label)
            elif hit:  # attention may have flipped -> recount the (!x/y) label.
                # use the full model (incl. snoozed), not tbl.changes (visible only), or
                # the 💤 count drops to 0 here and the indicator briefly vanishes
                self._tab_label(vid, self._model.get(vid, tbl.changes), self._unres.get(vid, {}))
        self._update_badge()  # attention may have changed -> resync the dock badge
        self._render_detail()  # detail pane may show one of the patched changes
        self._note_diff_change(changes)  # an open diff view may be on a stale patchset
        self._landed.update({c["number"]: c for c in changes if c.get("status") == "MERGED"})
        self._offer_backport_votes(changes)  # a submit/gated-submit may have just done it

    def _save_cache(self, collected: dict) -> None:
        """Persist the latest models (all tabs incl. lazy) for instant startup."""
        if FAKE or not (collected or self._model):
            return
        try:
            os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
            model = dict(self._model)
            unres = {
                vid: {
                    str(n): {**ex, "attn_users": sorted(ex.get("attn_users", []))}
                    for n, ex in self._unres.get(vid, {}).items()
                }
                for vid in model
            }
            with open(CACHE_FILE, "w") as f:
                json.dump(
                    {
                        "ts": time.time(),
                        "changes": model,
                        "unres": unres,
                        "merged_branch": self._merged_branch,
                        "search_query": self._search_query,
                    },
                    f,
                    default=list,
                )
        except Exception:
            pass

    def _load_cache(self) -> None:
        if FAKE:
            return
        try:
            with open(CACHE_FILE) as f:
                data = json.load(f)
        except Exception:
            return
        if data.get("merged_branch") in MERGE_BRANCHES:
            self._merged_branch = data["merged_branch"]
        self._search_query = data.get("search_query", "") or ""
        vids = {v for v, *_ in VIEWS}
        for vid, changes in data.get("changes", {}).items():
            if vid not in vids:
                continue
            unres = {int(k): v for k, v in data.get("unres", {}).get(vid, {}).items()}
            for ex in unres.values():
                if isinstance(ex.get("attn_users"), list):
                    ex["attn_users"] = set(ex["attn_users"])
            self._unres[vid] = unres
            try:
                self._apply(vid, changes, unres)  # lazy tabs render cached too;
            except Exception:  # first open still reloads (no _lazy_ts)
                pass
        if data.get("ts"):
            self._cache_note = (
                "cached " + time.strftime("%H:%M", time.localtime(data["ts"])) + " · loading…"
            )
            self.sub_title = self._cache_note

    def _my_username(self) -> str | None:
        if not hasattr(self, "_me_username"):
            try:
                self._me_username = remote().user
            except Exception:
                self._me_username = None
        return self._me_username

    async def _check_notifications(self, collected: dict) -> None:
        """Diff against the previous reload and fire everything that just happened.

        Two layers, deliberately different in loudness:

        * **Armed watches** (N) — you asked for exactly this event on exactly this
          change, so they fire critical and unconditionally: a snoozed row does not
          silence one, and neither does do-not-notify. They are one-shot, so the watch
          disarms itself as it fires and the question stops being asked.
        * **Ambient** — CI, comments, reviews, CCs, attention. The quiet background:
          it skips snoozed changes (their row is hidden, so their news should be too)
          and is held while do-not-notify is on, returning as one catch-up rollup.

        Everything both layers fire is written to the event log, so the news outlives a
        faded banner. Each notification also bumps the dock badge (cleared on focus).
        """
        # a partial reload (some view's query failed) must NOT reset the baseline, or the
        # next success re-fires everything as "new". Only diff/snapshot on a full reload.
        expected = {vid for vid, *_ in VIEWS if vid not in LAZY}
        if not expected.issubset(collected):
            return
        cur_ci = {
            ch["number"]: {job: info["state"] for job, info in ci_jobs(ch).items()}
            for ch in collected.get("mine", [])
        }
        babysat_branches = await BABYSAT.branches()
        babysat = {
            ch["number"] for ch in collected.get("mine", []) if ch.get("branch") in babysat_branches
        }
        subj = {ch["number"]: ch.get("subject", "") for v in collected.values() for ch in v}
        cur_review = {ch["number"] for ch in collected.get("review", [])}
        cur_cc = {ch["number"] for ch in collected.get("cc", [])}
        cur_attn = {
            ch["number"]
            for vid, changes in collected.items()
            for ch in changes
            if self._unres.get(vid, {}).get(ch["number"], {}).get("attention")
        }
        # patchset numbers of review/cc changes -> suppress notifications that are just
        # a colleague uploading a new patchset (re-adds you to attention, shifts comments).
        # Kept to those two views on purpose: widening it would also start swallowing the
        # comment notifications on my OWN changes every time I upload.
        cur_ps_sup = {
            ch["number"]: ch.get("currentPatchSet", {}).get("number")
            for vid in ("review", "cc")
            for ch in collected.get(vid, [])
        }
        cur_unres = {}  # unresolved-comment count over all tracked changes
        last_author = {}  # newest non-CI change-message author per change
        # snapshots the armed watches diff against — every one of them read from data
        # this reload already carried, so a watch costs no Gerrit request to keep.
        cur_ps, cur_state, cur_reply, cur_votes = {}, {}, {}, {}
        for vid, changes in collected.items():
            ex = self._unres.get(vid, {})
            for ch in changes:
                num = ch["number"]
                cur_unres[num] = ex.get(num, {}).get("unres", 0)
                cur_state[num] = ex.get(num, {}).get("state", "")
                cur_reply[num] = bool(ex.get(num, {}).get("reply"))
                cur_ps[num] = ch.get("currentPatchSet", {}).get("number")
                cur_votes[num] = {lbl: tally(ch, lbl) for lbl in WATCH_LABELS}
                msgs = [
                    m
                    for m in ch.get("comments", [])
                    if (m.get("reviewer", {}) or {}).get("username") != CI_BOT
                ]
                if msgs:
                    newest = max(msgs, key=lambda m: m.get("timestamp", 0))
                    last_author[num] = (newest.get("reviewer", {}) or {}).get("username")
        prev = self._notif_prev
        # A change of yours that has left the open tabs has closed — and *which way* is
        # the one thing no reload already knows. Asking costs a query, so it is asked
        # only on the reload where a number actually disappeared, for exactly those
        # numbers: nothing in steady state, one small query on the day something merges.
        # (Riding the batched extras request instead looked free and was not: with
        # `n=200` and the full `o=` option set, `status:closed` returns up to 200 heavy
        # ChangeInfos ahead of the ssh fan-out, and the whole reload waits on it.)
        cur_mine = {ch["number"] for ch in collected.get("mine", [])}
        closed = {}
        if prev is not None:
            gone = set(prev.get("mine", ())) - cur_mine
            if gone:
                closed = await self._resolve_closed(gone)
        cur_status = {num: info.get("status", "") for num, info in closed.items()}

        ps_bumped = {
            n
            for n, p in cur_ps_sup.items()
            if prev and n in prev.get("ps_sup", {}) and p != prev["ps_sup"][n]
        }
        snap = {
            "ci": cur_ci,
            "state": cur_state,
            "votes": cur_votes,
            "ps": cur_ps,
            "unres": cur_unres,
            "reply": cur_reply,
            "status": cur_status,
            "mine": cur_mine,
        }

        # ── armed watches ───────────────────────────────────────────────────────
        if prev is not None and WATCHES:
            fired = []
            for w in list(WATCHES):
                line = watch_fires(w, snap, prev)
                if line:
                    fired.append((w, line))
                    WATCHES.remove(w)  # one-shot: the question has been answered
            # a watch on a change that has since closed can never fire — drop it with
            # the ones that just did, or it sits armed forever on a dead change
            dead = [
                w
                for w in WATCHES
                if cur_status.get(w["num"]) in ("MERGED", "ABANDONED")
                and w["kind"] not in ("merged", "abandoned")
            ]
            for w in dead:
                WATCHES.remove(w)
            if fired or dead:
                save_watches()
            if fired:
                # the rows were drawn by _apply before this ran, so the ▌ would otherwise
                # not show until the *next* reload — a whole autoreload interval after the
                # banner. _tick picks this up within the second, on the UI thread.
                self._alerts_dirty = True
            for w, line in fired:
                num = w["num"]
                title = f"⏰ {watch_label(w)}"
                body = f"#{num} {line}\n{subj.get(num) or w.get('subject', '')}"
                log_event("watch", title, body, num=num, prio=True)
                desktop_notify(title, body, "critical", num)  # past snooze and past DND

        # ── ambient ─────────────────────────────────────────────────────────────
        pending: list[tuple] = []  # (kind, title, body, urgency, num, rollup line)

        def notify(
            kind: str,
            title: str,
            body: str,
            urgency: str = "normal",
            num: int | None = None,
            line: str = "",
        ) -> None:
            # a snoozed change is hidden from the list; hiding it from the banners is
            # the same decision. Its snooze still auto-wakes on the next patchset, and
            # an armed watch on it never reaches here — that one always gets through.
            if num is not None and str(num) in TRIAGE["snoozed"]:
                return
            log_event(kind, title, body, num=num)
            pending.append(
                (kind, title, body, urgency, num, line or f"#{num} {ell(subj.get(num, ''), 60)}")
            )

        if prev is not None:  # skip the first load (baseline only)
            prev_ci = prev["ci"]
            for num, jobs in cur_ci.items():
                if num in babysat:
                    continue
                for job, st in jobs.items():
                    old = prev_ci.get(num, {}).get(job)
                    if st == "fail" and old != "fail" and "ci-fail" in NOTIFY_ON:
                        notify(
                            "ci-fail",
                            "CI failed ✗",
                            f"#{num} {job}\n{subj.get(num, '')}",
                            "critical",
                            num,
                            line=f"#{num} {job}",
                        )  # the job is the news here
                    elif st == "ok" and old == "fail" and "ci-recovered" in NOTIFY_ON:
                        # closes the loop the ci-fail popup opened. test-done can't do
                        # it: that one only watches run->ok, so a retrigger that goes
                        # green after a red run told you nothing at all.
                        notify(
                            "ci-recovered",
                            "CI recovered ✓",
                            f"#{num} {job}\n{subj.get(num, '')}",
                            num=num,
                            line=f"#{num} {job}",
                        )
                    elif (
                        st == "ok"
                        and old == "run"
                        and _CI_LABEL.get(job) != "cv"
                        and "test-done" in NOTIFY_ON
                    ):
                        notify(
                            "test-done",
                            "Test finished ✓",
                            f"#{num} {job}\n{subj.get(num, '')}",
                            num=num,
                            line=f"#{num} {job}",
                        )
            prev_unres = prev["unres"]
            me = self._my_username()
            for num, u in cur_unres.items():
                if (
                    u > prev_unres.get(num, u)  # more unresolved than before -> new comments
                    and num not in ps_bumped
                    and last_author.get(num) != me  # ...but not my own comment
                    and "comments" in NOTIFY_ON
                ):
                    notify(
                        "comments",
                        "New comments 💬",
                        f"#{num} ({u} unresolved)\n{subj.get(num, '')}",
                        num=num,
                    )
            if "review" in NOTIFY_ON:
                for num in sorted(cur_review - prev["review"]):
                    notify("review", "New review", f"#{num} {subj.get(num, '')}", num=num)
            if "cc" in NOTIFY_ON:
                for num in sorted(cur_cc - prev["cc"]):
                    notify("cc", "New CC", f"#{num} {subj.get(num, '')}", num=num)
            if "attention" in NOTIFY_ON:  # you were added to the attention set = your turn
                for num in sorted(cur_attn - prev.get("attn", set())):
                    if num in ps_bumped:  # attention from a new patchset on review/cc
                        continue
                    notify(
                        "attention",
                        "Your attention ⚑",
                        f"#{num} {subj.get(num, '')}",
                        "critical",
                        num,
                    )
            # a change of yours reaching its end. It simply vanishes from the Mine tab
            # otherwise — the one outcome you actually waited for, delivered silently.
            prev_status = prev.get("status", {})
            for num, st in cur_status.items():
                if prev_status.get(num) == st:
                    continue
                kind = {"MERGED": "merged", "ABANDONED": "abandoned"}.get(st)
                if kind and kind in NOTIFY_ON:
                    line = subj.get(num) or closed.get(num, {}).get("subject", "")
                    notify(
                        kind,
                        "Merged ✓" if kind == "merged" else "Abandoned",
                        f"#{num} {line}",
                        num=num,
                        line=f"#{num} {ell(line, 60)}",
                    )
        self._flush_notifications(pending)
        self._notif_prev = {
            **snap,
            "review": cur_review,
            "cc": cur_cc,
            "attn": cur_attn,
            "ps_sup": cur_ps_sup,
        }
        self._update_badge()  # badge = visible attention (not snoozed/lazy)

    async def _resolve_closed(self, nums: set) -> dict:
        """{num: {"status", "subject"}} for changes that just left the open tabs.

        One ssh query for the whole set, and only when the set is non-empty. A change
        can leave `status:open owner:self` by merging or being abandoned; anything the
        query does not answer for is simply left out rather than guessed at."""
        if FAKE or not nums:
            return {}
        # REST, not gerrit_query: this wants two fields (status, subject) and the ssh
        # query is the heaviest call gmine makes — it drags every file, the whole commit
        # message, all reviewers and all comments back with it. net.log is unambiguous
        # about the cost: during a bad Gerrit minute the ssh queries took 19–28 s while
        # every REST call in the same seconds stayed under 1.2 s. A bare `changes/?q=`
        # with no `o=` options carries status and subject already.
        q = " OR ".join(f"change:{n}" for n in sorted(nums))
        try:
            data = await rest(f"changes/?q={urllib.parse.quote(q)}&n=25")
        except Exception:
            return {}
        return {
            c["_number"]: {"status": c.get("status", ""), "subject": c.get("subject", "")}
            for c in data
            if c.get("_number") in nums and c.get("status") in ("MERGED", "ABANDONED")
        }

    def _flush_notifications(self, pending: list[tuple]) -> None:
        """Hold this reload's events for company, and send whatever has waited long enough.

        The rollup below can only group what one reload brought, and that is not how
        reviews actually arrive: a colleague adding you to a three-change chain shows up
        over two or three ticks, so three "New review" banners landed a minute apart with
        nothing to roll them up. Non-critical events wait NOTIFY_BULK_WINDOW for company
        and go out together on the first reload past it — three become one "3 new
        reviews". A kind is timed from its own oldest held event, so a quiet kind is not
        dragged out by a busy one.

        Critical events (CI failed, your attention) never wait: they are the ones worth
        interrupting for. They still roll up, but only within the reload they arrive in.

        While do-not-notify is on, nothing here reaches the desktop at all — the events
        are held (already in the event log, already on the rows) and come back as one
        "while you were quiet" rollup the moment notifications go back on. Armed watches
        never pass through here: they are sent direct, DND or not.

        The buffer lives in memory, so quitting gmine drops whatever is still held —
        the news is in the list either way, this only decides whether it also banners.
        """
        if dnd_active():
            self._dnd_held.extend(pending)
            return
        if self._dnd_held:  # DND has just ended: settle up first
            self._send_catchup()
        now = time.time()
        if NOTIFY_BULK_WINDOW <= 0:
            self._send_rollups(pending)
            return
        self._send_rollups([p for p in pending if p[3] == "critical"])
        self._notif_buf.extend((now, p) for p in pending if p[3] != "critical")
        oldest: dict[str, float] = {}
        for t, p in self._notif_buf:
            oldest[p[0]] = min(oldest.get(p[0], t), t)
        due = {k for k, t in oldest.items() if now - t >= NOTIFY_BULK_WINDOW}
        if not due:
            return
        held, self._notif_buf = (
            self._notif_buf,
            [(t, p) for t, p in self._notif_buf if p[0] not in due],
        )
        self._send_rollups([p for _t, p in held if p[0] in due])

    def _send_catchup(self) -> None:
        """One "while you were quiet" banner for everything DND swallowed.

        Counts per kind rather than listing changes: after an hour away the useful
        question is which *kinds* of thing happened, and the detail is one click away —
        this banner opens the event log (n) instead of jumping to a single change.
        """
        held, self._dnd_held = self._dnd_held, []
        if not held:
            return
        counts: dict[str, int] = {}
        for kind, *_ in held:
            counts[kind] = counts.get(kind, 0) + 1
        lines = [
            NOTIFY_BULK_TITLE.get(k, "{n} × " + k).format(n=n)
            for k, n in sorted(counts.items(), key=lambda kv: -kv[1])
        ]
        body = "\n".join(lines[:NOTIFY_BULK_LINES])
        if len(lines) > NOTIFY_BULK_LINES:
            body += f"\n…and {len(lines) - NOTIFY_BULK_LINES} more"
        desktop_notify("gmine — while you were quiet", body, "normal", "log")

    @staticmethod
    def _send_rollups(pending: list[tuple]) -> None:
        """Send one notification per change — or, once a single reload brings
        NOTIFY_BULK of the same kind, one rolled-up notification for that kind.

        Per kind, never across kinds: "12 new" tells you nothing about whether to look
        now, while "10 new reviews" and "2 CI failures ✗" are two different decisions.
        A kind under the threshold still gets its own notifications, so the common case
        (one review arrives) is untouched.

        A rollup opens the first change it lists — the one at the top of its body, so
        what the click lands on is the one the notification is already showing. The
        set differences above are sorted for that: iterated raw, "first" was whatever
        order the set happened to yield, and the click and the body disagreed.
        Urgency is the loudest of what it swallowed, so a critical event can't be
        muted by arriving in company.
        """
        by_kind: dict[str, list[tuple]] = {}
        for kind, *rest in pending:
            by_kind.setdefault(kind, []).append(rest)
        for kind, items in by_kind.items():
            if not NOTIFY_BULK or len(items) < NOTIFY_BULK:
                for title, body, urgency, num, _line in items:
                    desktop_notify(title, body, urgency, num)
                continue
            lines = [line for *_, line in items]
            body = "\n".join(lines[:NOTIFY_BULK_LINES])
            if len(lines) > NOTIFY_BULK_LINES:
                body += f"\n…and {len(lines) - NOTIFY_BULK_LINES} more"
            urgency = "critical" if any(u == "critical" for _t, _b, u, *_ in items) else items[0][2]
            title = NOTIFY_BULK_TITLE.get(kind, "{n} changes").format(n=len(items))
            desktop_notify(title, body, urgency, items[0][3])  # [3] = num, first listed

    def _auto_reload(self) -> None:
        # periodic background reload; skip while a modal owns the screen (its
        # widgets aren't the tables, and reloading under it would be jarring)
        if not isinstance(self.screen, ModalScreen):
            self.refresh_all(silent=True)

    # -- detail pane --------------------------------------------------------
    @on(DataTable.RowHighlighted)
    def update_detail(self) -> None:
        # detached from navigation: debounce so holding ↑/↓ moves the cursor freely;
        # the detail renders once the cursor rests, and skipped rows never render.
        if (timer := getattr(self, "_det_timer", None)) is not None:
            timer.stop()
        self._det_timer = self.set_timer(0.12, self._render_detail)

    def _queue_owner_fetch(self, num: int, ps: int | None, files: list) -> None:
        """Defer the code-owner fan-out until the cursor really settles.

        One fetch is up to OWNER_FILE_CAP requests (one per file), so hanging it off
        the 0.12s render debounce meant walking a list spent hundreds of requests on
        changes the eye never stopped at. Nothing is cached until the fetch actually
        runs, so a change scrolled past simply re-queues when you come back to it."""
        if self._own_timer is not None:
            self._own_timer.stop()
        self._own_timer = self.set_timer(
            OWNER_PREFETCH_DELAY, lambda: self._load_detail_owners(num, ps, files)
        )

    def _render_detail(self) -> None:
        self._det_timer = None
        try:
            screen = self.screen
        except Exception:
            return
        if isinstance(screen, ModalScreen):
            return  # a modal owns the screen; its widgets aren't the list/detail
        try:
            self._render_detail_body()
        except Exception as e:
            log_crash(e)
            self._det_sig = None  # sig may have been set mid-render; force a retry
            self.notify(
                f"detail render crashed: {type(e).__name__}: {e}"
                "  (traceback in ~/.cache/gmine/crash.log)",
                severity="error",
                timeout=10,
            )

    def _render_detail_body(self) -> None:
        vid = self._vid()
        ch = self.active_table().current_change()
        hdr = self.query_one(f"#hdr-{vid}", Static)
        body_w = self.query_one(f"#detb-{vid}", Static)
        hashbar = self.query_one(f"#hash-{vid}", Static)
        if not ch:
            hdr.update("")
            body_w.update("")
            hashbar.update("")
            self._det_sig = None
            return
        hsh = ch.get("currentPatchSet", {}).get("revision", "")
        hashbar.update(f"[@click=app.copy_hash('{hsh}')]{hsh}[/]" if hsh else "")
        body = Text()
        if branch_locked(ch, self._locked_branches):  # frozen branch -> can't submit
            body.append(
                f"🔒 branch '{ch['branch']}' is locked — submit frozen\n", style="bold white on red"
            )
        body.append(
            f"#{ch['number']}  {ch.get('project', '')} [{ch.get('branch', '')}]\n", style="dim"
        )
        votes = votes_text(ch)
        if votes is not None:
            body.append("\nVotes:\n", style="bold")
            body.append_text(votes)
        if OWNER_COLUMN:  # code-owners plugin in use: mark owners among reviewers/CCs
            cnum = ch["number"]
            cur_ps = ch.get("currentPatchSet", {}).get("number")
            co = self._detail_owners.get(cnum)
            if co is None or co.get("ps") != cur_ps:  # not loaded, or patchset changed -> refetch
                self._queue_owner_fetch(cnum, cur_ps, [f["file"] for f in changed_files(ch)])
                co = {"ps": cur_ps, "owners": None}
            owners = co.get("owners")
            if owners is None:
                body.append("\nCode owners: ", style="bold")
                body.append("loading…\n", style="dim")
            elif owners:
                owner_u = ch.get("owner", {}).get("username", "")
                # folded on both sides: compass and Gerrit spell umlauts differently,
                # and an unfolded compare marks those owners "not added" while they
                # sit on the change as reviewers
                cc_keys = fold_keys(self._unres.get(vid, {}).get(cnum, {}).get("ccs") or ())
                rev_keys: set = set()
                for r in ch.get("allReviewers", []):
                    for k in (r.get("username"), r.get("name")):
                        if k and k not in (owner_u, CI_BOT):
                            rev_keys |= name_keys(k)
                rank = {"reviewer": 0, "CC": 1, "not added": 2}
                style = {"reviewer": "green", "CC": "yellow", "not added": "red"}
                rows = []
                for o in owners:
                    keys = fold_keys(o["keys"])
                    role = (
                        "CC" if keys & cc_keys else "reviewer" if keys & rev_keys else "not added"
                    )
                    rows.append((rank[role], o["name"], role))
                rows.sort(key=lambda r: (r[0], r[1].lower()))
                away = NET.absent_today()
                body.append("\nCode owners:\n", style="bold")
                for _, nm, role in rows[:12]:
                    mark = absence_mark(away, nm)
                    body.append(f"  ⊙ {mark}{nm}  ", style="bold")
                    body.append(f"({role})\n", style=style[role])
                if len(rows) > 12:
                    body.append(f"  …+{len(rows) - 12} more\n", style="dim")
        msg = ch.get("commitMessage") or ch.get("subject", "")
        # ClickableMarkdown: full markdown rendering, but link segments also get a Textual
        # @click action so they're clickable under the app's mouse capture (plain Markdown
        # links rely on terminal OSC-8, which mouse capture swallows)
        hdr.update(Group(body, ClickableMarkdown(commit_md_source(msg))))
        files = changed_files(ch)
        jobs = ci_jobs(ch)
        num = ch["number"]
        ex = self._unres.get(vid, {}).get(num, {})
        has_comments = (ex.get("unres", 0) + ex.get("resolved", 0)) > 0
        ps_threads = self._ps_threads(num)  # None = not loaded yet
        sig = (
            vid,
            num,
            ch.get("currentPatchSet", {}).get("number"),
            len(files),
            tuple(sorted((j, i["state"]) for j, i in jobs.items())),
            ps_threads is not None,
        )
        if sig == getattr(self, "_det_sig", None):
            return
        self._det_sig = sig
        # one Static with clickable spans — a ListView here cost ~300ms of widget
        # churn per render and blocked navigation
        t = Text()
        t.append(
            "↗ Open change in Gerrit\n",
            Style(
                color="cyan",
                underline=True,
                meta={"@click": f"app.open_url('{gerrit_url(ch['number'])}')"},
            ),
        )
        for job, info in jobs.items():
            mark, color = {"ok": ("✓", "green"), "fail": ("✗", "red"), "run": ("●", "yellow")}[
                info["state"]
            ]
            t.append(
                f"{mark}  CI: {job}\n",
                Style(color=color, meta={"@click": f"app.open_url('{info['url']}')"}),
            )
        for f in files[:40]:  # cap: huge changes render via the diff view
            t.append(f"{f['type'][0]}  {f['file']}\n", Style(meta={"@click": "app.detail"}))
        if len(files) > 40:
            t.append(f"…  +{len(files) - 40} more files (d opens the diff)\n", style="dim")
        # patchset-level comments preview (loaded async per change; r to respond)
        if ps_threads is None and has_comments:
            t.append("\n💬 loading patchset comments…\n", style="dim")
            self._load_detail_comments(num)
        elif ps_threads:
            unres = sum(1 for th in ps_threads if thread_unresolved(th))
            t.append("\nPatchset comments  ", style="bold")
            if unres:
                t.append(f"●{unres} ", style="bold yellow")
            if len(ps_threads) - unres:
                t.append(f"✓{len(ps_threads) - unres}", style="green")
            t.append("  (r to respond)\n", style="dim")
            cur_ps = ch.get("currentPatchSet", {}).get("number")
            for th in ps_threads:
                u = thread_unresolved(th)
                mark, color = ("●", "yellow") if u else ("✓", "green")
                last = th[-1]
                who = (last.get("author", {}) or {}).get("name", "")
                ps = th[0].get("patch_set")  # patchset-level comments live on a
                tag = f" ⟲PS{ps}" if ps and cur_ps and ps < cur_ps else ""  # specific PS;
                t.append(f"{mark} {who}{tag}: ", style=f"bold {color}")  # tag bubbled-up ones
                t.append(ell(" ".join((last.get("message", "") or "").split()), 100) + "\n")
        body_w.update(t)

    @work
    async def _load_detail_comments(self, num: int) -> None:
        try:
            # the preview only shows published threads; skip the drafts request unless
            # has:draft (already cached for the ✎ column) says this change has mine
            drafts = FAKE or num in await NET.changes_with_drafts()
            # Keep ALL paths, not just PATCHSET_LEVEL: the change log needs the file-line
            # threads too, and this one request is the only place they're fetched. Storing
            # the whole dict means opening [h] on the selected row costs no extra request.
            threads = build_threads(await fetch_comments(num, drafts))
        except Exception:
            threads = {}
        self._detail_threads[num] = threads
        self._render_detail()

    def _ps_threads(self, num: int) -> list | None:
        """Patchset-level threads for a change; None while the fetch is still in flight."""
        all_th = self._detail_threads.get(num)
        return None if all_th is None else all_th.get(PATCHSET_LEVEL, [])

    @work
    async def _load_detail_owners(self, num: int, ps: int | None, files: list) -> None:
        try:
            owners = await fetch_detail_owners(num, files, ps)
        except Exception:
            owners = []
        self._detail_owners[num] = {"ps": ps, "owners": owners}
        self._render_detail()

    # -- actions ------------------------------------------------------------
    def action_refresh(self) -> None:
        self.refresh_all()

    def _switch_tab(self, delta: int) -> None:
        ids = [vid for vid, *_ in VIEWS]
        tc = self.query_one(TabbedContent)
        tc.active = ids[(ids.index(tc.active) + delta) % len(ids)]
        self.call_after_refresh(lambda: self.active_table().focus())

    def action_prev_tab(self) -> None:
        self._switch_tab(-1)

    def action_next_tab(self) -> None:
        self._switch_tab(1)

    def action_open(self) -> None:
        ch = self.active_table().current_change()
        if ch:
            open_url(gerrit_url(ch["number"]))

    def action_copy_hash(self, hsh: str) -> None:
        self.to_clipboard(hsh)
        self.notify(f"copied commit {hsh[:12]}…")

    def action_open_url(self, url: str) -> None:
        open_url(url)

    def action_reply_patchset(self) -> None:
        # respond to the selected change's patchset-level comments from the overview:
        # reply to the latest unresolved patchset thread, else post a new patchset comment
        ch = self.active_table().current_change()
        if not ch:
            return
        num = ch["number"]
        target = None
        for th in self._ps_threads(num) or []:
            if thread_unresolved(th):
                target = th
        reply_to = target[-1]["id"] if target else None
        if target:
            who = (target[-1].get("author", {}) or {}).get("name", "")
            prompt = f"Reply to {who} on #{num} (patchset):"
        else:
            prompt = f"Patchset-level comment on #{num}:"
        self.push_screen(
            CommentScreen(prompt, unresolved=bool(target)),
            lambda r: self._post_patchset_comment(num, reply_to, r[0], r[1]) if r else None,
        )

    @work
    async def _post_patchset_comment(
        self, num: int, reply_to: str | None, text: str, unresolved: bool
    ) -> None:
        if FAKE:
            self.notify(f"(fake) responded on #{num}")
            return
        self.begin_action([num])
        try:
            c = {"message": text, "unresolved": unresolved}
            if reply_to:
                c["in_reply_to"] = reply_to
            await rest_post(
                f"changes/{num}/revisions/current/review", {"comments": {PATCHSET_LEVEL: [c]}}
            )
        except Exception as e:
            self.fail_action([num], f"reply failed: {e}")
            return
        self.notify(f"responded on #{num} ✓")
        self._auto_snooze_commented([num])
        self._detail_threads.pop(num, None)  # invalidate -> preview reloads
        self.refresh_changes([num])
        self._render_detail()

    def action_checkout(self) -> None:
        ch = self.active_table().current_change()
        if ch:
            self._load_checkout(ch["number"], ch.get("subject", ""))

    @work
    async def _load_checkout(self, num: int, subject: str) -> None:
        if FAKE:
            base = f"ssh://review.lan.tribe29.com:29418/check_mk refs/changes/00/{num}/1"
            cmds = [
                ("Checkout", f"git fetch {base} && git checkout FETCH_HEAD"),
                ("Cherry Pick", f"git fetch {base} && git cherry-pick FETCH_HEAD"),
                ("Pull", f"git pull {base}"),
            ]
        else:
            try:
                rev = await rest(f"changes/{num}/revisions/current?o=DOWNLOAD_COMMANDS")
            except Exception as e:
                self.notify(f"checkout: {e}", severity="error")
                return
            fetch = rev.get("fetch", {})
            scheme = fetch.get("ssh") or (next(iter(fetch.values()), {}) if fetch else {})
            cmds = list((scheme.get("commands") or {}).items())
        if not cmds:
            self.notify("no download commands available")
            return
        self.push_screen(CheckoutScreen(num, subject, cmds))

    def action_copy_menu(self) -> None:
        ch = self.active_table().current_change()
        if not ch:
            return
        self.push_screen(CopyScreen(copy_options(ch)), lambda v: self._do_copy(v) if v else None)

    def _do_copy(self, value: str) -> None:
        self.to_clipboard(value)
        self.notify(f"copied to clipboard:\n{ell(value, 60)}")

    def action_jenkins(self) -> None:
        ch = self.active_table().current_change()
        if not ch:
            return
        jobs = ci_jobs(ch)
        opts = [(f"{job}  [{info['state']}]", info["url"]) for job, info in jobs.items()]
        cu = gated_cascade_url(ch)  # cascade may live on an older patchset (post-rebase)
        if cu and not any(GATED_JOB_MATCH in job for job in jobs):
            opts.append((f"medium-chain  [{gated_cascade_state(ch)}]", cu))
        if not opts:
            self.notify("no jenkins build")
            return
        if len(opts) == 1:  # single job → open straight away
            open_url(opts[0][1])
            return
        self.push_screen(
            PickScreen("Open CI build in browser:", opts),
            lambda url: open_url(url) if url else None,
        )

    def action_jira(self) -> None:
        ch = self.active_table().current_change()
        if not ch:
            return
        msg = ch.get("commitMessage") or ch.get("subject", "")
        seen: set = set()
        tickets = [
            m.group(0)
            for m in TICKET_RE.finditer(msg)
            if not (m.group(0) in seen or seen.add(m.group(0)))
        ]
        if not tickets:
            self.notify("no Jira ticket in commit message")
            return
        if len(tickets) == 1:
            open_url(JIRA + tickets[0])
            return
        self.push_screen(
            PickScreen("Open Jira ticket:", [(tk, JIRA + tk) for tk in tickets]),
            lambda url: open_url(url) if url else None,
        )

    def action_move_jira(self) -> None:
        """[M] — ask where to move the ticket(s) of the marked changes, on demand.

        The same modal the submit paths offer, asked because you asked. The automatic
        offer is a single moment: Cancel ends it, and so does any key that reaches the
        modal before you have read it, with no way back to the question short of
        submitting something else. It also covers the ticket whose change landed from
        somewhere other than gmine. `jira_close` gates the *unprompted* offer, so it does
        not gate this one — pressing the key is the prompt."""
        nums = self._targets()
        if nums:
            self.offer_jira_close(nums, forced=True)

    def offer_jira_close(self, nums: list[int], forced: bool = False) -> None:
        """Ask, per closable ticket the just-submitted changes name, where to move it.

        Every submit path lands here, the medium-chain gated one included: that change
        merges minutes later on green, but "this ticket is done" is decided when [s] is
        pressed, so the question belongs there — not behind a merge watcher that would
        have to survive a gmine restart to ever get asked.

        `forced` is [M] asking by hand: it skips the `jira_close` gate and says so when
        the commit message names nothing closable, rather than doing nothing visible."""
        if not (JIRA_CLOSE or forced):
            return
        bynum = self._bynum()
        seen: set[str] = set()
        targets: list[tuple[str, int, str]] = []
        for n in nums:
            ch = bynum.get(n) or {}
            subject = str(ch.get("subject", ""))
            # the whole message, not just the subject: Checkmk puts the ticket in a
            # trailer as often as in the subject line
            for tk in jira_tickets(ch.get("commitMessage") or subject):
                if tk not in seen:
                    seen.add(tk)
                    targets.append((tk, n, subject))
        if targets:
            self._jira_ask(targets, 0)
        elif forced:
            self.notify(
                f"no {'/'.join(JIRA_CLOSE_PROJECTS)} ticket in the commit "
                f"message of {', '.join(f'#{n}' for n in nums)}",
                severity="warning",
            )

    @work
    async def _jira_ask(self, targets: list, i: int) -> None:
        """One ticket's Resolve / In Acceptance / Cancel, then the next — Textual shows
        one modal at a time, and a chain submit can carry several tickets.

        The status GET runs here, in the worker, so the prompt can name the status
        the ticket is actually in and an already-closed one is skipped silently instead of
        asked about. A Jira that is unreachable (no VPN, no token) costs one warning per
        ticket and nothing else — the submit itself has already happened."""
        if i >= len(targets):
            return
        tk, num, subject = targets[i]
        if FAKE:
            status, summary, reporter = "Progress", f"(fake) {tk}", "fake.reporter"
        else:
            try:
                status, summary, reporter = await jira_status(tk)
            except Exception as e:
                self.notify(f"{tk}: {e}", severity="warning")
                self._jira_ask(targets, i + 1)
                return
        if status.casefold() == JIRA_CLOSE_STATUS.casefold():
            self.notify(f"{tk} is already {status}")
            self._jira_ask(targets, i + 1)
            return
        # who the In-Acceptance move would ping, before you press it
        ping = f" (pings {reporter})" if reporter else ""
        prompt = (
            f"Move {tk} in Jira?\n{ell(summary, 64)}\n"
            f"{status or '?'} → {JIRA_CLOSE_STATUS} / {JIRA_CLOSE_RESOLUTION}"
            f" or {JIRA_ACCEPT_STATUS}{ping}, commenting #{num}"
        )
        # Cancel goes last, which is what ChoiceScreen focuses: this modal arrives on its
        # own schedule (after the submit, after the status GET), so Enter must not be the
        # answer that writes to Jira. In Acceptance is for the ones QA still wants.
        choices = [("resolve", "Resolve"), ("accept", JIRA_ACCEPT_STATUS), ("cancel", "Cancel")]
        # the callback starts the next step directly
        self.push_screen(
            ChoiceScreen(prompt, choices),
            lambda choice: (
                self._jira_do(tk, num, subject, targets, i, choice, reporter)
                if choice in ("resolve", "accept")
                else self._jira_ask(targets, i + 1)
            ),
        )

    @work
    async def _jira_do(
        self,
        tk: str,
        num: int,
        subject: str,
        targets: list,
        i: int,
        action: str = "resolve",
        reporter: str = "",
    ) -> None:
        """Move the ticket where the modal chose, then on to the next one. Only the
        resolve action carries a resolution — In Acceptance leaves the ticket open and
        mentions the reporter instead, so they know it is theirs to verify."""
        status, resolution, template = jira_move_plan(action)
        where = f"{status} / {resolution}" if resolution else status
        if FAKE:
            self.notify(f"(fake) {tk} → {where}")
        else:
            try:
                await jira_transition_issue(
                    tk, jira_comment(num, subject, template, reporter), status, resolution
                )
            except Exception as e:
                self.notify(f"{tk}: move failed: {e}", severity="error")
            else:
                self.notify(f"{tk} → {where}")
        self._jira_ask(targets, i + 1)

    def action_crash_group(self) -> None:
        ch = self.active_table().current_change()
        if not ch or not CRASH:
            return
        msg = ch.get("commitMessage") or ch.get("subject", "")
        gids = list(dict.fromkeys(m.group(1) for m in CRASH_RE.finditer(msg)))
        if not gids:
            self.notify("no Crash-Group-ID in commit message")
            return
        if len(gids) == 1:
            open_url(CRASH + gids[0])
            return
        self.push_screen(
            PickScreen("Open crash group:", [(g, CRASH + g) for g in gids]),
            lambda url: open_url(url) if url else None,
        )

    def action_detail(self) -> None:
        ch = self.active_table().current_change()
        if ch:
            if ch["number"] in alerts():  # you came to look: the ▌ has done its job
                ack_alerts(ch["number"])
            # reload on close so comments/votes made in the diff show up. A vote cast
            # in there closes the screen and dismisses with its outcome, so this is also
            # the after_vote of that vote: a submit lands the whole ancestor chain.
            self.push_screen(
                DiffScreen(ch),
                lambda ok, _n=ch["number"]: self.refresh_changes(
                    self.submit_chain(_n) if ok == SUBMITTED else [_n]
                ),
            )

    def action_history(self) -> None:
        ch = self.active_table().current_change()
        if ch:
            # hand over the detail pane's already-fetched comments when there are any,
            # so the common case (log of the row you're on) adds no request at all
            self.push_screen(HistoryScreen(ch, self._detail_threads.get(ch["number"])))

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_edit_message(self) -> None:
        ch = self.active_table().current_change()
        if ch:
            self.push_screen(
                EditMessageScreen(ch),
                lambda ok: self.refresh_changes([ch["number"]]) if ok else None,
            )

    @on(DataTable.RowSelected)
    def open_diff_on_enter(self, event: DataTable.RowSelected) -> None:
        # the list's DataTable consumes Enter (select_cursor -> RowSelected),
        # so open the diff view from here rather than a screen-level binding
        if event.row_key.value == MORE_KEY:
            self.trigger_load_more(self._vid())
        else:
            self.action_detail()

    def trigger_load_more(self, vid: str) -> None:
        tbl = self.query_one(f"#tbl-{vid}", ChangeTable)
        if not tbl.more:
            return
        try:  # spinner on the row while fetching
            last_col = list(tbl.columns.keys())[-1]
            tbl.update_cell(MORE_KEY, last_col, Text("⏳  Loading…", style="bold yellow"))
        except Exception:
            pass
        self.load_more(vid)

    def action_gerrit_search(self) -> None:
        self.push_screen(SearchPromptScreen(), lambda q: self._do_search(q) if q else None)

    def _do_search(self, q: str) -> None:
        save_search_history(q)
        self._search_query = q
        self._limit["search"] = PAGED["search"]
        self._lazy_ts["search"] = 0  # new query -> bypass the activation throttle
        if self._search_modal is None:  # blocking spinner until results land
            self._search_modal = LoadingScreen()
            self.push_screen(self._search_modal)
        tc = self.query_one(TabbedContent)
        if tc.active == "search":
            self._reload_view("search")  # already on the tab -> reload directly
        else:
            tc.active = "search"  # switch to Search; activation reloads (throttle cleared)

    def _end_search_loading(self) -> None:
        m = self._search_modal  # on_unmount clears the ref
        if m is not None:
            try:
                m.dismiss()
            except Exception:
                pass
            self.call_after_refresh(lambda: self._focus_if_active("search"))

    def action_cycle_merged_branch(self) -> None:
        if self._vid() != "merged":
            return
        self.push_screen(
            PickScreen("Show merged changes for branch:", [(b, b) for b in MERGE_BRANCHES]),
            self._set_merged_branch,
        )

    def _set_merged_branch(self, branch: str | None) -> None:
        if not branch:
            return
        self._merged_branch = branch
        self._limit["merged"] = PAGED["merged"]
        self._reload_view("merged")

    @on(TabbedContent.TabActivated)
    def _on_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        # lazy tabs (re)load when opened — after the pane has been laid out;
        # skip if the tab was loaded less than 60s ago (explicit actions still reload)
        vid = self._vid()
        if not self.query(f"#tbl-{vid}"):
            return
        if vid in self._stale_tabs and vid in self._model:  # deferred triage rebuild
            self._apply(vid, self._model[vid], self._unres.get(vid, {}))
        if (vid in ("closed", "merged") or (vid == "search" and self._search_query)) and (
            time.time() - getattr(self, "_lazy_ts", {}).get(vid, 0) >= LAZY_THROTTLE
        ):
            self._reload_view(vid)

    @work
    async def _reload_view(self, vid: str) -> None:
        try:
            query = self._view_query(vid)
            tbl = self.query_one(f"#tbl-{vid}", ChangeTable)
            had_rows = tbl.row_count > 0  # already showing cached/old rows?
            if not had_rows:
                tbl.loading = True
            if not query:
                self._apply(vid, [], {})
                tbl.loading = False
                return
            try:
                # conflicts=False: don't block the open on per-change mergeable probes
                # (and merged/abandoned changes can't conflict anyway)
                changes, unres = await gerrit_query(query), await extras_map(query, conflicts=False)
                if vid == "search":  # search may hold open changes -> resolve
                    await annotate_open_deps(changes)  # off-view parents for ┆
            except Exception as e:
                self.notify(f"{vid}: {e}", severity="error")
                tbl.loading = False
                return
            old_ex = dict(self._unres.get(vid, {}))
            carry_probe_state(old_ex, unres)
            self._unres[vid] = unres
            self._lazy_ts[vid] = time.time()  # throttle re-loads on tab focus
            # patch in place when rows are already shown (no spinner/flicker on reopen)
            self._apply(vid, changes, unres, had_rows, old_ex)
            if not had_rows:
                tbl.loading = False
            if vid == "search":  # open changes: probe conflicts/reply async
                self.probe_conflicts(vid, list(unres), _revisions(changes))
                self.probe_replies(
                    vid, [n for n, ex in unres.items() if ex.get("unres")], _stamps(changes)
                )
            self._focus_if_active(vid)
        finally:
            if vid == "search":  # always drop the blocking spinner
                self._end_search_loading()

    def _focus_if_active(self, vid: str) -> None:
        # focus the loaded table ONLY if its tab is still the active one — focusing a
        # hidden pane's table would yank the active tab back (closed/merged ping-pong)
        if self._vid() == vid and not isinstance(self.screen, ModalScreen):
            self.query_one(f"#tbl-{vid}", ChangeTable).focus()

    @work
    async def load_more(self, vid: str) -> None:
        if vid not in PAGED:
            return
        self._limit[vid] = self._limit.get(vid, PAGED[vid]) + PAGED[vid]
        tbl = self.query_one(f"#tbl-{vid}", ChangeTable)
        anchor = tbl.changes[-1]["number"] if tbl.changes else None
        query = self._view_query(vid)
        try:
            # conflicts=False like _reload_view: pressing "load more" on Closed/Merged
            # otherwise fired a synchronous mergeable probe for every row in the grown
            # page (25 -> 50 -> 75 changes that can no longer conflict). Search can hold
            # open changes, so it probes below — through probe_conflicts, which memoizes
            # by revision and skips hidden rows.
            changes, unres = await gerrit_query(query), await extras_map(query, conflicts=False)
            if vid == "search":
                await annotate_open_deps(changes)  # off-view parents for ┆
        except Exception as e:
            self.notify(f"{vid}: {e}", severity="error")
            return
        carry_probe_state(dict(self._unres.get(vid, {})), unres)
        self._unres[vid] = unres
        self._apply(vid, changes, unres)
        if vid == "search":
            self.probe_conflicts(vid, list(unres), _revisions(changes))
            self.probe_replies(
                vid, [n for n, ex in unres.items() if ex.get("unres")], _stamps(changes)
            )
        if anchor is not None:  # keep the view where it was (not jump to top)
            self._cursor_to(vid, anchor)

    def _cursor_to(self, vid: str, num: int) -> None:
        tbl = self.query_one(f"#tbl-{vid}", ChangeTable)
        try:
            tbl.move_cursor(row=tbl.get_row_index(str(num)))
        except Exception:
            pass

    def action_vote(self) -> None:
        """Vote on the marked selection (like [o]/[a]/[s]), else the cursor's change.

        One target keeps the full dialog — submit included — and posts from there. A
        selection sends the chosen labels through _bulk_review instead, so the rows show
        ⟳ while the votes go out and a failure is reported per change. The dialog reads
        the cursor's change when it is part of the selection, else the first marked one,
        so the header always describes a change being voted on."""
        tbl = self.active_table()
        nums = self._targets()
        if not nums:
            return
        cur = tbl.current_change()
        src = (
            cur
            if cur and cur["number"] in set(nums)
            else next((c for c in tbl.changes if c["number"] == nums[0]), None)
        )
        if src is None:
            return
        if len(nums) == 1:
            self.push_screen(VoteScreen(src), lambda ok, _n=nums[0]: self.after_vote(_n, ok))
            return
        self.push_screen(
            VoteScreen(src, nums),
            lambda labels: self._bulk_review(nums, labels, vote_desc(labels)) if labels else None,
        )

    def _targets(self) -> list[int]:
        """Selected change numbers, or the cursor's change if nothing is selected."""
        t = self.active_table()
        if t.selected:
            return sorted(t.selected)
        ch = t.current_change()
        return [ch["number"]] if ch else []

    def _clear_sel(self) -> None:
        self.active_table().selected.clear()

    def action_owner_plus(self) -> None:
        if not OWNER_COLUMN:
            self.notify("owner votes disabled (owner_column = false)")
            return
        nums = self._targets()
        if nums:
            self._bulk_review(nums, {OWNER_LABEL: 1}, "Owner +1")

    def action_owner_clear(self) -> None:
        """Take the Owner +1 back off the selected change(s) — Gerrit drops the
        approval when the label is posted as 0, so this costs the same one request
        per change as `o` does."""
        if not OWNER_COLUMN:
            self.notify("owner votes disabled (owner_column = false)")
            return
        nums = self._targets()
        if nums:
            self._bulk_review(nums, {OWNER_LABEL: 0}, "Owner vote removed")

    def action_comment(self) -> None:
        ch = self.active_table().current_change()
        if not ch:
            return
        self.push_screen(
            CommentScreen(f"Comment on #{ch['number']}:"),
            lambda r: self._post_comment(ch["number"], r[0], r[1]) if r else None,
        )

    @work
    async def _post_comment(self, num: int, msg: str, unresolved: bool = True) -> None:
        if FAKE:
            self.notify(
                f"(fake) commented on #{num} ({'unresolved' if unresolved else 'resolved'})"
            )
            return
        self.begin_action([num])
        try:
            # patchset-level comment so it carries a resolved/unresolved state
            await rest_post(
                f"changes/{num}/revisions/current/review",
                {"comments": {"/PATCHSET_LEVEL": [{"message": msg, "unresolved": unresolved}]}},
            )
            self.notify(f"commented on #{num}")
            self._auto_snooze_commented([num])
            self.refresh_changes([num])
        except Exception as e:
            self.fail_action([num], f"comment failed: {e}")

    def action_publish_drafts(self) -> None:
        ex = self._unres.get(self._vid(), {})
        nums = [n for n in self._targets() if ex.get(n, {}).get("drafts")]
        if not nums:
            self.notify("no unpublished drafts (✎) here")
            return
        self._publish_drafts(nums)

    @work
    async def _publish_drafts(self, nums: list[int]) -> None:
        if FAKE:
            self.notify(f"(fake) published drafts ×{len(nums)}")
            return
        self.begin_action(nums)
        done = []
        for n in nums:
            try:
                await rest_post(
                    f"changes/{n}/revisions/current/review", {"drafts": "PUBLISH_ALL_REVISIONS"}
                )
                done.append(n)
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        self.notify(f"published drafts on {len(done)}/{len(nums)} change(s)")
        self._auto_snooze_commented(done)
        self._clear_sel()
        # clear ✎ immediately (optimistic); gerrit's has:draft index lags a moment,
        # so an instant refetch would just repaint the stale flag
        self._clear_drafts_flag(nums)
        await asyncio.sleep(1.5)
        NET.drafts.invalidate()  # re-ask has:draft (after the index lag, not before)
        self.refresh_changes(nums)

    def _clear_drafts_flag(self, nums: list[int]) -> None:
        for vid, tbl in self._each_table():
            for n in nums:
                ex = self._unres.get(vid, {}).get(n)
                ch = next((c for c in tbl.changes if c["number"] == n), None)
                if ex is not None and ch is not None:
                    ex["drafts"] = False
                    tbl.update_change(ch, ex)

    def action_toggle_attention(self) -> None:
        nums = self._targets()
        if not nums:
            return
        ex = self._unres.get(self._vid(), {})
        state = {n: bool(ex.get(n, {}).get("attention")) for n in nums}
        self._toggle_attention(nums, state)

    def action_reviewer_attention(self) -> None:
        nums = self._targets()
        if not nums:
            return
        tbl = self.active_table()
        ex_map = self._unres.get(self._vid(), {})
        changes = [c for c in tbl.changes if c["number"] in nums]
        revs: dict[str, list] = {}  # key -> [user_or_name, display, in_attn_any, [nums]]
        for c in changes:
            attn = ex_map.get(c["number"], {}).get("attn_users", set())
            for r in c.get("allReviewers", []):
                u, nm = r.get("username"), r.get("name")
                key = u or nm
                if not key or key == CI_BOT:
                    continue
                ent = revs.setdefault(key, [u or nm, nm or u, False, []])
                ent[3].append(c["number"])
                if u in attn or nm in attn:
                    ent[2] = True
        if not revs:
            self.notify("no reviewers on the selected change(s)")
            return
        self.push_screen(
            ReviewerAttentionScreen(nums, list(revs.values())),
            lambda _=None: (self._clear_sel(), self.refresh_changes(nums)),
        )

    @work
    async def _set_reviewer_attention(self, nums: list[int], user: str, add: bool) -> None:
        if FAKE:
            self.notify(f"(fake) {'add' if add else 'rm'} attn {user} ×{len(nums)}")
            return
        self.begin_action(nums)
        ok = 0
        for num in nums:
            try:
                if add:
                    await rest_post(f"changes/{num}/attention", {"user": user, "reason": "gmine"})
                else:
                    await rest_post(f"changes/{num}/attention/{user}/delete", {"reason": "gmine"})
                ok += 1
            except Exception as e:
                self.notify(f"#{num}: {e}", severity="error")
        self.notify(
            f"{'added' if add else 'removed'} {user} attention on {ok}/{len(nums)} change(s)"
        )
        self.end_action(nums)  # attention isn't in the list query — nothing to refetch

    @work
    async def _toggle_attention(self, nums: list[int], state: dict) -> None:
        if FAKE:
            self.notify(f"(fake) toggle attention ×{len(nums)}")
            return
        self.begin_action(nums)
        ok = 0
        for n in nums:
            try:
                if state.get(n):  # currently in my attention set -> remove me
                    await rest_post(f"changes/{n}/attention/self/delete", {"reason": "gmine"})
                else:  # not in it -> add me
                    await rest_post(f"changes/{n}/attention", {"user": "self", "reason": "gmine"})
                ok += 1
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        self.notify(f"attention toggled on {ok}/{len(nums)} change(s)")
        self._clear_sel()
        self.refresh_changes(nums)

    def action_add_reviewer(self) -> None:
        nums = self._targets()
        if not nums:
            return
        self.push_screen(
            InputScreen(
                f"Add to {len(nums)} change(s) — username/email:", ReviewerSuggester(nums[0])
            ),
            lambda user: self._pick_reviewer_state(nums, user) if user else None,
        )

    def action_suggest_owners(self) -> None:
        """Suggest code owners and add the pick as reviewer/CC on the selected change(s).

        Scoped like [a] add: the marked selection if there is one, else the cursor's
        change. The *candidate list* comes from one change only — the ×file ranking is
        only meaningful within a single change's file set — and that change is the
        cursor's when it is part of the selection, else the first marked row, so the
        suggestions always come from a change being acted on.

        A candidate already on *some* of the marked changes is still offered, and the
        add is scoped to just the ones missing them (mirrors [D] remove-reviewer);
        someone already on all of them drops out."""
        nums = self._targets()
        tbl = self.active_table()
        if not nums:
            return
        by_num = {c["number"]: c for c in tbl.changes if c["number"] in nums}
        cur = tbl.current_change()
        src = cur if cur and cur["number"] in by_num else by_num.get(nums[0])
        if not src:
            return
        files = [f["file"] for f in changed_files(src)]
        if not files:
            self.notify("no files to find owners for")
            return
        # who is already a reviewer/CC of (or owns) each target change — free, the list
        # query already carries allReviewers. Names as well as usernames (compass
        # identifies its candidates by display name), folded so the umlaut spellings
        # match — see name_keys.
        present = {}
        for n, c in by_num.items():
            keys = set()
            for r in (*c.get("allReviewers", []), c.get("owner", {})):
                keys |= {r.get("username"), r.get("email"), r.get("name")}
            present[n] = fold_keys(keys)
        self.notify("finding code owners…")
        self.suggest_owners(
            src["number"], files, present, (src.get("currentPatchSet") or {}).get("number")
        )

    @work
    async def suggest_owners(
        self, num: int, files: list, present: dict, ps: int | None = None
    ) -> None:
        counts = await owner_candidates(num, ps, files)
        # a candidate survives only where some target change lacks them; the add is
        # then scoped to exactly those changes
        ranked = sorted(
            (
                (u, nm, c, [n for n in present if not name_keys(u) & present[n]])
                for u, (nm, c) in counts.items()
            ),
            key=lambda t: -t[2],
        )
        ranked = [r for r in ranked if r[3]]
        if not ranked:
            self.notify("no code-owner suggestions (or all are already reviewers)")
            return
        multi = len(present) > 1
        # away today gets the same leading 🌴/⛱ as the list's reviewer cell — picking a
        # code owner is exactly the moment that matters, and it's free (one cached feed)
        away = await NET.refresh_absences()
        opts = []
        for u, nm, c, ns in ranked:
            label = f"{absence_mark(away, u, nm)}{nm}  (×{c} file{'s' if c != 1 else ''})"
            if multi:
                label += f" → {len(ns)} change{'s' if len(ns) != 1 else ''}"
            opts.append((label, u))
        scope = {u: sorted(ns) for u, _, _, ns in ranked}
        self._owner_picker(num, opts, scope, len(present))

    def _owner_picker(self, num: int, opts: list, scope: dict, total: int = 1) -> None:
        title = (
            "Add code owner as reviewer/CC:"
            if total == 1
            else f"Add code owner (from #{num}) to {total} selected changes:"
        )
        self.push_screen(
            PickScreen(title, opts),
            lambda u: self._pick_reviewer_state(scope.get(u, [num]), u) if u else None,
        )

    def _pick_reviewer_state(self, nums: list[int], user: str) -> None:
        self.push_screen(
            PickScreen(f"Add {user} as:", [("Reviewer", "REVIEWER"), ("CC", "CC")]),
            lambda state: self._bulk_add_reviewer(nums, user, state) if state else None,
        )

    def action_remove_reviewer(self) -> None:
        """Pick a reviewer/CC off the selected change(s) and delete them from it.

        Scoped like [a] add: the marked selection if there is one, else the cursor's
        change. Each candidate is labelled reviewer-vs-CC (from the extras' `ccs` set,
        the only place that distinction exists — `allReviewers` mixes both), so you can
        tell what you're dropping. Removing someone present on a subset of the marked
        changes only touches those changes."""
        nums = self._targets()
        if not nums:
            return
        tbl = self.active_table()
        ex_map = self._unres.get(self._vid(), {})
        people: dict[str, list] = {}  # key -> [user, display, is_cc_anywhere, [nums]]
        for c in (c for c in tbl.changes if c["number"] in nums):
            owner_u = c.get("owner", {}).get("username", "")
            ccs = ex_map.get(c["number"], {}).get("ccs", ())
            for r in c.get("allReviewers", []):
                u, nm = r.get("username") or r.get("email"), r.get("name")
                key = u or nm
                if not key or key in (owner_u, CI_BOT):
                    continue
                ent = people.setdefault(key, [u or nm, nm or u, False, []])
                ent[3].append(c["number"])
                if u in ccs or nm in ccs:
                    ent[2] = True
        if not people:
            self.notify("no reviewers/CCs to remove")
            return
        multi = len(nums) > 1
        opts = []
        for user, disp, is_cc, ns in sorted(people.values(), key=lambda e: str(e[1]).lower()):
            label = f"{disp}  ({user}) — {'CC' if is_cc else 'reviewer'}"
            if multi:
                label += f"  ×{len(ns)}"
            opts.append((label, user))
        scope = {e[0]: e[3] for e in people.values()}
        where = f"#{nums[0]}" if not multi else f"{len(nums)} changes"
        self.push_screen(
            PickScreen(f"Remove from {where} (reviewer or CC):", opts),
            lambda u: self._confirm_remove(scope.get(u, nums), u) if u else None,
        )

    def _confirm_remove(self, nums: list[int], user: str) -> None:
        where = f"#{nums[0]}" if len(nums) == 1 else f"{len(nums)} changes"
        self.push_screen(
            ConfirmScreen(f"Remove {user} from {where}? (their votes are removed too)"),
            lambda ok: self._remove_reviewer(nums, user) if ok else None,
        )

    @work
    async def _remove_reviewer(self, nums: list[int], user: str) -> None:
        if FAKE:
            self.notify(f"(fake) removed {user} from {len(nums)} change(s)")
            return
        self.begin_action(nums)
        ok = 0
        for num in nums:
            try:
                await rest_delete(f"changes/{num}/reviewers/{urllib.parse.quote(user)}")
                ok += 1
            except Exception as e:
                self.notify(f"#{num}: {e}", severity="error")
        self.notify(f"removed {user} from {ok}/{len(nums)} change(s)")
        self._clear_sel()
        self.refresh_changes(nums)

    def _submit_targets(self, nums: list[int]) -> list[int]:
        """`nums` minus every change another target's submit already lands.

        A submit takes its parents with it, so marking a whole chain and pressing [s]
        should be one submit of the tip, not one per member: the ancestors are covered,
        and asking Gerrit for them separately is a wasted request at best and a
        confusing 409 (already merged) at worst."""
        covered = {a for n in nums for a in self.submit_chain(n)[1:]}
        return [n for n in nums if n not in covered]

    def _submit_groups(self, by_num: dict) -> tuple[list, list, list, list]:
        """Split submit targets into (triggered, gated, blocked, ready) — the same four
        cases a single [s] distinguishes, so a selection behaves like pressing [s] on
        each row in turn."""
        ex_map = self._unres.get(self._vid(), {})
        triggered, gated, blocked, ready = [], [], [], []
        for n in self._submit_targets(list(by_num)):
            ch, ex = by_num[n], ex_map.get(n, {})
            if effective_gate(ch) in ("pending", "run"):  # already triggered
                triggered.append(n)
            # Medium-chain-gated changes can't be submitted directly: the merge happens
            # once a `gated-submit: medium-chain` run votes MCV green.
            elif ex.get("needs_mcv"):
                gated.append(n)
            elif ex.get("mcv") == "UNSATISFIED":  # MCV blocked, but so are other gates
                blocked.append(n)
            else:
                ready.append(n)
        return triggered, gated, blocked, ready

    def action_submit(self) -> None:
        """Submit the marked selection (like [a]/[D]/[O]), else the cursor's change.

        Every target is classified exactly as a lone [s] classifies one, and a mixed
        selection then does each group's right thing behind a single confirm: submit the
        ready ones, post `gated-submit:` on the MCV-gated ones, and report what was
        skipped rather than firing a doomed request at it."""
        tbl = self.active_table()
        by_num = {c["number"]: c for c in tbl.changes if c["number"] in self._targets()}
        if not by_num:
            return
        triggered, gated, blocked, ready = self._submit_groups(by_num)
        if len(triggered) + len(gated) + len(blocked) + len(ready) == 1:
            self._submit_one(by_num, triggered, gated, blocked, ready)
            return
        skipped = ([f"{len(triggered)} already gating"] if triggered else []) + (
            [f"{len(blocked)} blocked by other gates"] if blocked else []
        )
        if not ready and not gated:
            self.notify("nothing to submit — " + ", ".join(skipped), severity="warning")
            return
        locked = [n for n in ready if branch_locked(by_num[n], self._locked_branches)]
        lines = []
        if ready:
            lines.append(
                f"Submit {len(ready)} change(s) and their parents? "
                + " ".join(f"#{n}" for n in ready)
            )
        if gated:
            lines.append(
                f"Post '{GATED_SUBMIT_COMMENT}' on {len(gated)}: "
                + " ".join(f"#{n}" for n in gated)
            )
        if locked:
            lines.append(f"🔒 {len(locked)} on a frozen branch — Gerrit will reject those")
        if skipped:
            lines.append("skipping " + ", ".join(skipped))
        self.push_screen(
            ConfirmScreen("\n".join(lines)),
            lambda ok: self._bulk_submit(ready, gated) if ok else None,
        )

    def _submit_one(
        self, by_num: dict, triggered: list, gated: list, blocked: list, ready: list
    ) -> None:
        """The single-change [s] flow — one target, so it can say exactly what's wrong."""
        n = (triggered + gated + blocked + ready)[0]
        ch = by_num[n]
        if triggered:
            head = (ch.get("_chain_gate") or (None, None))[1]
            via = (
                f" on chain head #{head}"
                if head and gated_run_state(ch) not in ("pending", "run")
                else ""
            )
            self.notify(f"#{n}: medium-chain gated submit already triggered{via} — merges on green")
            return
        if gated:
            prompt = (
                f"Run medium-chain gated submit on #{n}?\n"
                f"Posts '{GATED_SUBMIT_COMMENT}' — Gerrit rebases the chain, runs "
                "composition + integration, and auto-merges on green (-1 on red)."
            )
            self.push_screen(
                ConfirmScreen(prompt), lambda ok: self._gated_submit(n) if ok else None
            )
            return
        if blocked:
            self.notify(
                f"#{n} isn't mergeable yet — gates other than medium-chain are still unsatisfied",
                severity="warning",
            )
            return
        if branch_locked(ch, self._locked_branches):  # frozen branch: warn before trying
            prompt = (
                f"🔒 Branch '{ch['branch']}' is locked (frozen) — submitting #{n} "
                "will be rejected by Gerrit. Try anyway?"
            )
        else:
            prompt = f"Submit #{n} and its parents?"
        self.push_screen(ConfirmScreen(prompt), lambda ok: self._submit(n) if ok else None)

    @work
    async def _bulk_submit(self, ready: list[int], gated: list[int]) -> None:
        """Submit each ready change, post `gated-submit:` on each gated one, then patch
        every chain that moved in ONE targeted refresh.

        Sequential on purpose: a submit lands its ancestors, so a later target can turn
        out to be merged already — that comes back as an error on that change alone and
        the rest still go. Failures are reported per change; the refresh at the end
        covers whatever actually landed either way.

        Every row involved is marked pending before the first request, so a selection
        doesn't sit there looking untouched while the submits work through it."""
        if FAKE:
            self.notify(f"(fake) submit ×{len(ready)} · gated ×{len(gated)}")
            self.offer_jira_close([a for n in ready + gated for a in self.submit_chain(n)])
            return
        # every row that is about to move shows ⟳ before the first request goes out —
        # on a selection the submits run one after another, so without this the rows
        # further down look untouched for seconds
        marked = list(dict.fromkeys([a for n in ready for a in self.submit_chain(n)] + gated))
        self.begin_action(marked)
        ok = 0
        landed: list[int] = []  # only what really went in gets its ticket offered
        for n in ready:
            try:
                await rest_post(f"changes/{n}/submit", {})
                ok += 1
                landed += self.submit_chain(n)
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        posted, gated_ok = 0, []
        for n in gated:
            try:
                await rest_post(
                    f"changes/{n}/revisions/current/review", {"message": GATED_SUBMIT_COMMENT}
                )
                posted += 1
                gated_ok.append(n)
                landed += self.submit_chain(n)  # the gated run carries the parents too
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        done = ([f"submitted {ok}/{len(ready)} (+parents)"] if ready else []) + (
            [f"gated-submit on {posted}/{len(gated)}"] if gated else []
        )
        self.notify(" · ".join(done) or "nothing submitted")
        self.paint_local_merged(landed)
        self.paint_local_gated(gated_ok)
        self._clear_sel()
        # one refresh over every marked row — the same single query whatever its length,
        # and it repaints the ⟳ off the ones that didn't move as well
        if ok or posted:
            self.refresh_changes(marked)
        else:  # everything failed — nothing else would clear the ⟳
            self.end_action(marked)
        if landed:
            self.offer_jira_close(landed)

    @work
    async def _gated_submit(self, num: int) -> None:
        # The gated run rebases and lands the whole ancestor chain, not just #num, so the
        # ticket question covers every change it carries — the same targets a direct
        # submit offers. Asking only about the tip left the parents' tickets open, which
        # is the half of a chain nobody remembers to go back to.
        chain = self.submit_chain(num)
        if FAKE:
            self.notify(f"(fake) {GATED_SUBMIT_COMMENT} on #{num}")
            self.offer_jira_close(chain)
            return
        self.begin_action([num])
        try:
            await rest_post(
                f"changes/{num}/revisions/current/review", {"message": GATED_SUBMIT_COMMENT}
            )
            self.notify(
                f"posted '{GATED_SUBMIT_COMMENT}' on #{num} — Gerrit will test and "
                "auto-merge on green"
            )
            self.paint_local_gated([num])
            self.refresh_changes([num])
            self.offer_jira_close(chain)
        except Exception as e:
            self.fail_action([num], f"gated-submit failed: {e}")

    def action_rebase(self) -> None:
        """Rebase the cursor's change, asking what to land it on.

        Two targets, because they mean different things: onto the *parent* keeps the
        chain intact and only picks up a newer parent patchset, while onto the branch
        head (master, 2.5.0, …) breaks the dependency on the parent change entirely —
        Gerrit does the latter when `base` is the empty string. Parent stays the
        default, so Enter on the picker behaves like the old confirm did."""
        ch = self.active_table().current_change()
        if not ch:
            return
        branch = ch.get("branch") or "branch"
        # values are "parent"/"head", not None/"", so a cancelled picker (which
        # dismisses with None) can't read as a silent pick of the default.
        opts = [
            ("Parent tip (keep the chain)", "parent"),
            (f"Head of {branch} (drop the parent)", "head"),
        ]
        self.push_screen(
            PickScreen(f"Rebase #{ch['number']} onto:", opts),
            lambda mode, _n=ch["number"], _b=branch: self._rebase(_n, mode, _b) if mode else None,
        )

    @work
    async def _rebase(self, num: int, mode: str = "parent", branch: str = "") -> None:
        onto = f"head of {branch}" if mode == "head" else "parent tip"
        if FAKE:
            self.notify(f"(fake) rebase #{num} onto {onto}")
            return
        self.begin_action([num])
        try:
            # `base: ""` is Gerrit's "rebase straight onto the destination branch";
            # omitting base entirely keeps the parent, so the two paths differ only here.
            await rest_post(f"changes/{num}/rebase", {"base": ""} if mode == "head" else {})
            self.notify(f"rebased #{num} onto {onto} (new patchset)")
            self.refresh_changes([num])
        except Exception as e:
            msg = str(e)
            if "409" in msg:  # already up to date or needs a manual (conflict) rebase
                msg = "rebase not possible: already up to date or has conflicts (rebase locally)"
            self.fail_action([num], msg)

    def action_wip(self) -> None:
        """Toggle WIP⇄ready on the marked selection, else the cursor's change.

        Every target flips its own way, like [!] attention: a mixed selection makes the
        WIP ones ready and the ready ones WIP, rather than forcing one direction onto
        rows whose state you can't see while the dialog-less action runs."""
        nums = self._targets()
        if not nums:
            return
        ex = self._unres.get(self._vid(), {})
        wip = {n: ex.get(n, {}).get("state") == "WIP" for n in nums}
        if len(nums) == 1:
            self._set_wip(nums[0], not wip[nums[0]])
            return
        self._bulk_wip({n: not w for n, w in wip.items()})

    @work
    async def _set_wip(self, num: int, to_wip: bool) -> None:
        if FAKE:
            self.notify(f"(fake) {'wip' if to_wip else 'ready'} #{num}")
            return
        self.begin_action([num])
        try:
            await rest_post(f"changes/{num}/{'wip' if to_wip else 'ready'}", {})
            self.notify(f"#{num} marked {'WIP' if to_wip else 'ready for review'}")
            self.refresh_changes([num])
        except Exception as e:
            self.fail_action([num], f"wip toggle failed: {e}")

    @work
    async def _bulk_wip(self, states: dict) -> None:
        """Flip each target to its own new WIP state ({num: to_wip}) — see action_wip."""
        nums = list(states)
        to_wip = sum(1 for v in states.values() if v)
        if FAKE:
            self.notify(f"(fake) wip ×{to_wip} · ready ×{len(nums) - to_wip}")
            return
        self.begin_action(nums)
        ok = 0
        for n, wip in states.items():
            try:
                await rest_post(f"changes/{n}/{'wip' if wip else 'ready'}", {})
                ok += 1
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        self.notify(f"WIP toggled on {ok}/{len(nums)} change(s)")
        self._clear_sel()
        self.refresh_changes(nums)

    def action_goto(self) -> None:
        self.push_screen(
            InputScreen("Go to change #:"), lambda v: self._goto_change(v) if v else None
        )

    def _goto_change(self, v: str) -> None:
        v = v.strip().lstrip("#")
        if not v.isdigit():
            self.notify("enter a numeric change id")
            return
        n = int(v)
        for vid, *_ in VIEWS:
            tbls = self.query(f"#tbl-{vid}")
            if not tbls or not any(c["number"] == n for c in tbls.first(ChangeTable).changes):
                continue
            self.query_one(TabbedContent).active = vid

            def go(v: str = vid, num: int = n) -> None:
                tbl = self.query_one(f"#tbl-{v}", ChangeTable)
                try:
                    tbl.move_cursor(row=tbl.get_row_index(str(num)))
                except Exception:
                    pass
                tbl.focus()

            self.call_after_refresh(go)
            return
        self.notify(f"#{n} not loaded — searching…")
        self._do_search(f"change:{n}")

    def action_goto_family(self) -> None:
        """`B` — move between a change and its cherry-picks, in either direction.

        From a 🍒 row: the change it was picked from. From a ↴n row: the pick(s) below
        it. A middle member of a family offers both ends. One target moves the cursor —
        or switches tab first, since this hands the number to _goto_change and inherits
        all of its cases. Several open a picker, ordered by branch, newest first.

        Nothing loaded at all: one query, `change:<Change-Id>`, which lands the whole
        family in Search — and it answers the question either way round, "where did this
        come from" and "was this ever picked down". On your keypress, never on a reload.
        """
        ch = self.active_table().current_change()
        if not ch:
            return
        # one entry per change: the same change sits in several views (Mine and Review,
        # or every view at once under GMINE_FAKE), and counting it twice would turn a
        # single target into a picker of duplicates
        pool = list(
            {c["number"]: c for _v, tbl in self._each_table() for c in tbl.changes}.values()
        )
        origin = family_origin(ch, pool)
        targets = ([origin] if origin else []) + backports_in(ch, pool)
        if len(targets) == 1:
            self._goto_change(str(targets[0]["number"]))
            return
        if targets:
            targets.sort(key=lambda c: branch_rank(c.get("branch") or ""), reverse=True)
            opts = [
                (
                    f"{c.get('branch', ''):<7} #{c['number']}  {ell(c.get('subject', ''), 44)}",
                    str(c["number"]),
                )
                for c in targets
            ]
            self.push_screen(
                PickScreen("Cherry-pick family — go to:", opts),
                lambda v: self._goto_change(v) if v else None,
            )
            return
        cid = ch.get("id")
        if not cid:
            self.notify("no Change-Id on this change — nothing to follow")
            return
        self.notify("no family loaded — searching its Change-Id…")
        self._do_search(f"change:{cid}")

    def action_pin(self) -> None:
        nums = self._targets()
        for n in nums:
            TRIAGE["pinned"].discard(n) if n in TRIAGE["pinned"] else TRIAGE["pinned"].add(n)
        if nums:
            save_triage(TRIAGE)
            self._clear_sel()
            self._reapply_current()

    def action_snooze(self) -> None:
        nums = self._targets()
        if not nums:
            return
        if all(str(n) in TRIAGE["snoozed"] for n in nums):  # all snoozed -> wake them
            for n in nums:
                TRIAGE["snoozed"].pop(str(n), None)
            save_triage(TRIAGE)
            self.notify(f"woke {len(nums)} change(s)")
            self._clear_sel()
            self._reapply_current()
            return
        opts = [
            ("Until next patchset", "update"),
            ("1 hour", "1h"),
            ("4 hours", "4h"),
            ("Tomorrow 09:00", "tom"),
            ("Next week", "1w"),
        ]
        self.push_screen(
            PickScreen(f"Snooze {len(nums)} change(s) until:", opts),
            lambda v: self._do_snooze(nums, v) if v else None,
        )

    def _do_snooze(self, nums: list, choice: str) -> None:
        import datetime

        now = time.time()
        until = None
        if choice == "1h":
            until = now + 3600
        elif choice == "4h":
            until = now + 4 * 3600
        elif choice == "1w":
            until = now + 7 * 86400
        elif choice == "tom":
            d = datetime.datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
            if d.timestamp() <= now:
                d += datetime.timedelta(days=1)
            until = d.timestamp()
        tbl = self.active_table()
        for n in nums:
            if until is not None:
                TRIAGE["snoozed"][str(n)] = f"until:{int(until)}"
            else:  # "until next patchset": store the current PS, wake when it changes
                ch = next((c for c in tbl.changes if c["number"] == n), None)
                ps = (ch.get("currentPatchSet", {}) or {}).get("number") if ch else None
                TRIAGE["snoozed"][str(n)] = f"ps:{ps}"
        save_triage(TRIAGE)
        label = {
            "update": "next patchset",
            "1h": "1h",
            "4h": "4h",
            "tom": "tomorrow 09:00",
            "1w": "next week",
        }[choice]
        self.notify(f"snoozed {len(nums)} change(s) until {label}")
        self._clear_sel()
        self._reapply_current()

    def _reapply_current(self) -> None:
        # re-render every loaded tab (not just the active one) so each tab's count and
        # 💤 indicator + the dock badge update immediately after a triage change
        for vid in list(self._model):
            self._apply(vid, self._model[vid], self._unres.get(vid, {}), visible_only=True)
        self._update_badge()

    def action_arm_watch(self) -> None:
        """N — arm a one-shot watch on the change under the cursor.

        Two steps at most: the event, then its parameter (which job, which label). A
        second N on a watched change disarms it, so the key is its own undo. A watch that
        has fired is already gone, so on a change still carrying its ▌ N acknowledges
        that instead of offering a new watch."""
        nums = self._targets()
        if not nums:
            return
        num = nums[0]
        if watched(num):
            gone = disarm_watches(num)
            ack_alerts(num)
            self.notify(f"stopped watching #{num} ({gone} watch(es))")
            self._clear_sel()
            self._reapply_current()
            return
        if num in alerts():
            ack_alerts(num)
            self.notify(f"acknowledged #{num}")
            self._clear_sel()
            self._reapply_current()
            return
        opts = [(f"{group:<9}{WATCH_KINDS[k]}", k) for group, kinds in WATCH_MENU for k in kinds]
        self.push_screen(
            PickScreen(f"Notify me when #{num} …", opts),
            lambda k: self._watch_params(num, k) if k else None,
        )

    def _watch_params(self, num: int, kind: str) -> None:
        """Second step of the N picker, for the events that take a parameter."""
        ch = next((c for c in self.active_table().changes if c["number"] == num), None)
        subject = (ch or {}).get("subject", "")
        if kind in ("job", "job-fail"):
            # the change's own live jobs, running ones included — that is the whole
            # point of "tell me when this test finishes"
            mark = {"ok": "✓", "fail": "✗", "run": "⟳"}
            opts = [
                (f"{mark.get(i.get('state'), '·')} {j}", j)
                for j, i in sorted(ci_jobs(ch or {}).items())
            ]
            opts.append(("── any job", ""))
            self.push_screen(
                PickScreen(f"Which job on #{num}?", opts),
                lambda j: self._arm(num, kind, j, subject) if j is not None else None,
            )
            return
        if kind == "vote":
            opts = []
            for lbl in WATCH_LABELS:
                opts += [
                    (f"{lbl}  any", f"{lbl}:any"),
                    (f"{lbl}  +2 or better", f"{lbl}:pos"),
                    (f"{lbl}  negative", f"{lbl}:neg"),
                ]
            self.push_screen(
                PickScreen(f"Which vote on #{num}?", opts),
                lambda p: self._arm(num, kind, p, subject) if p else None,
            )
            return
        self._arm(num, kind, "", subject)

    def _watch_hint(self, num: int, kind: str) -> str:
        """Why a watch may never fire, given where the change stands right now.

        Every watch is edge-triggered — it waits for a *transition*, not a state — so
        arming "leaves WIP" on a change that is not WIP is a watch that sits there
        forever. Worth saying at the moment it is armed rather than leaving it to be
        discovered as silence."""
        ex = next(
            (self._unres[vid][num] for vid in self._unres if num in self._unres.get(vid, {})), {}
        )
        state = ex.get("state", "")
        if kind == "wip" and state != "WIP":
            return "it is not WIP right now, so this waits for it to become WIP first"
        if kind == "ready" and state == "ready":
            return "it is already submittable, so this waits for the next time it becomes so"
        return ""

    def _arm(self, num: int, kind: str, param: str, subject: str) -> None:
        w = {"num": num, "kind": kind, "param": param or ""}
        if not arm_watch(num, kind, param or "", subject):
            self.notify(f"already watching #{num}: {watch_label(w)}", severity="warning")
        elif hint := self._watch_hint(num, kind):
            self.notify(
                f"⏰ watching #{num}: {watch_label(w)} — but {hint}", severity="warning", timeout=8
            )
        else:
            self.notify(f"⏰ watching #{num}: {watch_label(w)}")
        self._clear_sel()
        self._reapply_current()

    def action_event_log(self) -> None:
        """n — watches and events in one list; Enter jumps to the change it names."""
        self.push_screen(EventLogScreen(), lambda num: self._goto_change(str(num)) if num else None)

    def action_dnd(self) -> None:
        """ctrl+n — mute the AMBIENT notifications, timed or until you turn them back on.

        Armed watches are deliberately out of scope: you asked for those by name, and
        "quiet for an hour" is not the same decision as "stop telling me the one thing
        I asked you to watch for"."""
        if dnd_active():
            set_dnd(None)
            self.notify("🔔 notifications back on")
            if self._dnd_held:
                self._send_catchup()
            self._tick()
            return
        opts = [
            ("1 hour", "1h"),
            ("4 hours", "4h"),
            ("Tomorrow 09:00", "tom"),
            ("Until I re-enable them", "off"),
        ]
        self.push_screen(
            PickScreen("Do not notify:", opts), lambda v: self._do_dnd(v) if v else None
        )

    def _do_dnd(self, choice: str) -> None:
        import datetime

        now = time.time()
        if choice == "off":
            until = 0  # 0 = indefinite: falsy, but not None
        elif choice == "1h":
            until = now + 3600
        elif choice == "4h":
            until = now + 4 * 3600
        else:
            d = datetime.datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
            if d.timestamp() <= now:
                d += datetime.timedelta(days=1)
            until = d.timestamp()
        set_dnd(until)
        label = {
            "off": "until you re-enable them",
            "1h": "for 1h",
            "4h": "for 4h",
            "tom": "until tomorrow 09:00",
        }[choice]
        self.notify(f"🔕 ambient notifications off {label} — watches still fire")
        self._tick()

    def action_toggle_snoozed(self) -> None:
        ChangeTable.show_snoozed = not ChangeTable.show_snoozed
        self.notify(
            "showing snoozed 💤 (z to wake)" if ChangeTable.show_snoozed else "hiding snoozed"
        )
        for vid in list(self._model):  # re-apply every loaded tab (hidden: on visit)
            self._apply(vid, self._model[vid], self._unres.get(vid, {}), visible_only=True)

    def action_expand_chain(self) -> None:
        """Reveal (or hide) the off-view members of the chain under the cursor — the
        stacked changes I'm not owner/reviewer/cc on, so the tab's query never returned
        them. Toggles: press again on the same chain to collapse it."""
        tbl = self.active_table()
        ch = tbl.current_change()
        if not ch:
            self.notify("no change selected", severity="warning")
            return
        if FAKE:
            self.notify("chain expand needs Gerrit (not in FAKE mode)", severity="warning")
            return
        vid = self._vid()
        exp = self._expanded.get(vid, {})
        loaded = {c["number"]: c for c in tbl.changes}
        comp = chain_component(ch["number"], loaded)  # this chain across on-screen rows
        revealed = [m for m in comp if m in exp]
        if revealed:  # already expanded -> collapse
            for m in revealed:
                exp.pop(m, None)
            if not exp:
                self._expanded.pop(vid, None)
            self._apply(vid, self._model.get(vid, []), self._unres.get(vid, {}))
            self.notify(f"chain collapsed ({len(revealed)} hidden)")
            return
        self.notify("expanding chain…")
        seeds = [loaded[m] for m in comp]
        self._expand_worker(vid, seeds)

    @work
    async def _expand_worker(self, vid: str, seeds: list[dict]) -> None:
        try:
            found = await expand_chain_members(seeds, gerrit_query)
        except Exception as e:
            self.notify(f"expand failed: {e}", severity="error")
            return
        if not found:
            self.notify("chain already fully in view")
            return
        try:  # extras so the rows show CI/votes/state
            ex = await extras_map(" OR ".join(f"change:{n}" for n in found), conflicts=False)
        except Exception:
            ex = {}
        exp = self._expanded.setdefault(vid, {})
        for num, r in found.items():
            exp[num] = {"change": r, "ex": ex.get(num, {})}
        self._reapply_expanded(vid, len(found))

    def _reapply_expanded(self, vid: str, added: int) -> None:
        self._apply(vid, self._model.get(vid, []), self._unres.get(vid, {}))
        self.notify(f"chain expanded (+{added} off-view)")

    def action_abandon_restore(self) -> None:
        """Abandon / restore the marked selection, else the cursor's change.

        Split by status like [s] splits by gate — an already-abandoned target is
        restored, every other one abandoned — so a mixed selection does each group's
        right thing behind a single confirm. A lone restore still goes straight through
        (it's how [x] has always worked); anything that abandons asks first."""
        tbl = self.active_table()
        nums = set(self._targets())
        by_num = {c["number"]: c for c in tbl.changes if c["number"] in nums}
        if not by_num:
            return
        restore = [n for n, c in by_num.items() if c.get("status") == "ABANDONED"]
        abandon = [n for n in by_num if n not in set(restore)]
        if len(by_num) == 1:
            n = next(iter(by_num))
            if restore:
                self._abandon_restore(n, "restore")
            else:
                self.push_screen(
                    ConfirmScreen(f"Abandon #{n}?"),
                    lambda ok: self._abandon_restore(n, "abandon") if ok else None,
                )
            return
        lines = []
        if abandon:
            lines.append(
                f"Abandon {len(abandon)} change(s)?  " + " ".join(f"#{n}" for n in abandon)
            )
        if restore:
            lines.append(
                f"Restore {len(restore)} abandoned:  " + " ".join(f"#{n}" for n in restore)
            )
        self.push_screen(
            ConfirmScreen("\n".join(lines)),
            lambda ok: self._bulk_abandon_restore(abandon, restore) if ok else None,
        )

    @work
    async def _abandon_restore(self, num: int, action: str) -> None:
        verb = {"abandon": "abandoned", "restore": "restored"}[action]
        if FAKE:
            self.notify(f"(fake) {verb} #{num}")
            return
        self.begin_action([num])
        try:
            await rest_post(f"changes/{num}/{action}", {})
            self.notify(f"{verb} #{num}")
            self.refresh_all()
        except Exception as e:
            self.fail_action([num], f"{action} failed: {e}")

    @work
    async def _bulk_abandon_restore(self, abandon: list[int], restore: list[int]) -> None:
        """Abandon and/or restore every target, then reload once.

        A status flip moves rows between the open tabs and Closed, which a targeted patch
        can't express — so this ends in refresh_all, exactly like the single-change
        path."""
        verbs = {"abandon": "abandoned", "restore": "restored"}
        if FAKE:
            self.notify(f"(fake) abandoned ×{len(abandon)} · restored ×{len(restore)}")
            return
        nums = list(abandon) + list(restore)
        self.begin_action(nums)
        done = {"abandon": 0, "restore": 0}
        for action, group in (("abandon", abandon), ("restore", restore)):
            for n in group:
                try:
                    await rest_post(f"changes/{n}/{action}", {})
                    done[action] += 1
                except Exception as e:
                    self.notify(f"#{n}: {e}", severity="error")
        parts = [f"{verbs[k]} {v}" for k, v in done.items() if v]
        msg = (
            " · ".join(parts) + f" of {len(nums)} change(s)"
            if parts
            else "nothing was abandoned or restored"
        )
        self.notify(msg)
        self._clear_sel()
        self.refresh_all()

    def action_trigger_ci(self) -> None:
        nums = self._targets()
        if not nums:
            return
        self.push_screen(
            CISelectScreen(CI_JOBS), lambda job: self._trigger_ci(nums, job) if job else None
        )

    @work
    async def _trigger_ci(self, nums: list[int], job: str) -> None:
        jobs, msg = ci_trigger_body(job)
        what = f"{len(jobs)} heavy jobs" if len(jobs) > 1 else f"'{jobs[0]}'"
        if FAKE:
            self.notify(f"(fake) {msg!r} ×{len(nums)}")
            return
        self.begin_action(nums)
        ok = 0
        for n in nums:
            try:
                await rest_post(f"changes/{n}/revisions/current/review", {"message": msg})
                ok += 1
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        self.notify(f"started {what} on {ok}/{len(nums)} change(s)")
        self._clear_sel()
        self.refresh_changes(nums)

    @work
    async def _bulk_review(self, nums: list[int], labels: dict, desc: str) -> None:
        if FAKE:
            self.notify(f"(fake) {desc} ×{len(nums)}")
            return
        self.begin_action(nums)
        ok, done = 0, []
        for n in nums:
            try:
                await rest_post(f"changes/{n}/revisions/current/review", {"labels": labels})
                ok += 1
                done.append(n)
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        self.paint_local_votes(done, labels)
        self.notify(f"{desc} on {ok}/{len(nums)} change(s)")
        self._clear_sel()
        self.refresh_changes(nums)

    @work
    async def _bulk_add_reviewer(self, nums: list[int], user: str, state: str = "REVIEWER") -> None:
        role = "CC" if state == "CC" else "reviewer"
        if FAKE:
            self.notify(f"(fake) +{user} as {role} ×{len(nums)}")
            return
        self.begin_action(nums)
        ok = 0
        key = await account_key(user, nums[0])  # compass suggestions arrive as display names
        for n in nums:
            try:
                await rest_post(f"changes/{n}/reviewers", {"reviewer": key, "state": state})
                ok += 1
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        self.notify(f"added {user} as {role} to {ok}/{len(nums)} change(s)")
        self._clear_sel()
        self.refresh_changes(nums)

    @work
    async def _submit(self, num: int) -> None:
        if FAKE:
            self.notify(f"(fake) submit #{num}")
            self.offer_jira_close(self.submit_chain(num))
            return
        # only the chain that just landed, not a full reload of every tab: the rows below
        # this one in its block are the parents the submit takes along, and _patch_changes
        # drops whichever of them come back merged. Marked pending up front, so the whole
        # chain shows it is working while the submit runs.
        chain = self.submit_chain(num)
        self.begin_action(chain)
        try:
            await rest_post(f"changes/{num}/submit", {})
            self.notify(f"submitted #{num} (+parents)")
            self.paint_local_merged(chain)
            self.refresh_changes(chain)
            self.offer_jira_close(chain)
        except Exception as e:
            self.fail_action(chain, f"submit failed: {e}")

    def action_search(self) -> None:
        inp = self.query_one("#filter", Input)
        inp.add_class("on")
        inp.focus()

    def action_close_search(self) -> None:
        inp = self.query_one("#filter", Input)
        if inp.has_class("on"):
            inp.value = ""
            inp.remove_class("on")
            self.active_table().focus()

    FILTER_DEBOUNCE = 0.12  # s — one rebuild per typing burst, not one per key

    @on(Input.Changed, "#filter")
    def filter_rows(self, event: Input.Changed) -> None:
        if self._filter_timer is not None:
            self._filter_timer.stop()
        value = event.value.lower()
        self._filter_timer = self.set_timer(self.FILTER_DEBOUNCE, lambda: self._apply_filter(value))

    def _apply_filter(self, value: str) -> None:
        self._filter_timer = None
        vid = self._vid()
        self.query_one(f"#tbl-{vid}", ChangeTable).render_rows(self._unres.get(vid, {}), value)


_FAKE_CHANGES = [
    {
        "number": 138557,
        "subject": "feat(gui): drop main iframe",
        "project": "check_mk",
        "branch": "master",
        "owner": {"username": "benjamin.knapp"},
        "id": "Iabc",
        "commitMessage": "feat(gui): drop main iframe\n\nLong body explaining the change.\n\nCMK-12345\nChange-Id: Iabc",
        "allReviewers": [
            {"username": "benjamin.knapp", "name": "Benjamin Knapp"},
            {"username": "jenkins", "name": "Jenkins"},
            {"username": "logan.connolly", "name": "Logan Connolly"},
        ],
        # PS3 addressed Logan's comments, so Gerrit dropped his PS2 +2 — the sample's
        # carried-over-vote case: the Reviewers column chips it dim as ⟲+2.
        "currentPatchSet": {
            "number": 3,
            "approvals": [
                {
                    "type": "Medium-Chain-Verified",
                    "value": "1",
                    "by": {"username": "jenkins", "name": "Jenkins"},
                },
                {
                    "type": "Verified",
                    "value": "1",
                    "by": {"username": "jenkins", "name": "Jenkins"},
                },
            ],
            "files": [{"file": "cmk/gui/main.py", "type": "MODIFIED"}],
        },
        "comments": [
            {
                "reviewer": {"username": "logan.connolly", "name": "Logan Connolly"},
                "message": "Patch Set 2: Code-Review+2\n\nlgtm once the nit is fixed",
            },
            {
                "reviewer": {"username": "jenkins"},
                "message": "Patch Set 3: Verified+1\n\nhttps://ci/job/test-gerrit/100/ : SUCCESS",
            },
        ],
    },
    {
        "number": 141418,
        "subject": "test(gui_e2e): match old-site URL",
        "project": "check_mk",
        "branch": "master",
        "owner": {"username": "benjamin.knapp"},
        "id": "Idef",
        "dependsOn": [{"number": 138557}],
        "currentPatchSet": {
            "number": 5,
            "approvals": [{"type": "Verified", "value": "1"}],
            "files": [{"file": "tests/foo.py", "type": "MODIFIED"}],
        },
        "comments": [
            {
                "reviewer": {"username": "jenkins"},
                "message": "Patch Set 5: Verified+1\n\nhttps://ci/job/test-gerrit/200/ : SUCCESS",
            },
            {
                "reviewer": {"username": "jenkins"},
                "message": "Patch Set 5:\n\nBuild Started https://ci/job/test-system-gui-pro/32/",
            },
        ],
    },
    # the backport of 138557: cherry-picked to 2.5.0, so it carries the same Change-Id —
    # the sample's 🍒 row, and what `B` jumps from (see family_origin/backports_in).
    {
        "number": 141902,
        "subject": "feat(gui): drop main iframe",
        "project": "check_mk",
        "branch": "2.5.0",
        "owner": {"username": "benjamin.knapp"},
        "id": "Iabc",
        "commitMessage": "feat(gui): drop main iframe\n\nLong body explaining the change.\n\n"
        "CMK-12345\nChange-Id: Iabc",
        "currentPatchSet": {
            "number": 1,
            "approvals": [{"type": "Verified", "value": "1"}],
            "files": [{"file": "cmk/gui/main.py", "type": "MODIFIED"}],
        },
    },
]

_FAKE_COMMENTS = {
    "cmk/gui/main.py": [
        {
            "id": "c1",
            "line": 12,
            "author": {"name": "Logan Connolly"},
            "message": "Why did you drop this guard?",
            "unresolved": True,
            "updated": "2026-06-01 10:00:00.000000000",
            "is_draft": False,
        },
        {
            "id": "c2",
            "line": 12,
            "in_reply_to": "c1",
            "author": {"name": "Benjamin Knapp"},
            "message": "It's handled upstream now.",
            "unresolved": True,
            "updated": "2026-06-01 11:00:00.000000000",
            "is_draft": False,
        },
        {
            "id": "c3",
            "line": 40,
            "author": {"name": "Logan Connolly"},
            "message": "nit: rename to `render`.",
            "unresolved": False,
            "updated": "2026-06-01 10:05:00.000000000",
            "is_draft": False,
        },
    ],
}


def _change_id_from_url(url: str) -> int | None:
    for pat in (r"/\+/(\d+)", r"/c/(\d+)\b", r"/(\d+)(?:[/?#]|$)"):
        m = re.search(pat, url)
        if m:
            return int(m.group(1))
    return None


async def handle_open(url: str) -> bool:
    """Route an incoming link. Gerrit change links focus gmine itself (raise + focus
    file, or launch it); anything a [[routes]] entry claims goes to that app. False
    means neither applies, so the caller's browser handles it."""
    if FAKE or not url:
        return False
    if not _focus_gerrit_change(url):
        return await route_open(url)
    return True


def _focus_gerrit_change(url: str) -> bool:
    """True if url is a Gerrit change link and gmine was told to show it."""
    host = CFG.get("gerrit_host") or ""
    if not host:
        try:
            host = remote().host
        except Exception:
            return False
    if host not in url:
        return False
    num = _change_id_from_url(url)
    if not num:
        return False
    try:
        os.makedirs(os.path.dirname(FOCUS_FILE), exist_ok=True)
        with open(FOCUS_FILE, "w") as f:
            f.write(str(num))
    except Exception:
        pass
    running = False
    try:
        out = subprocess.run(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell",
                "--object-path",
                "/de/lucaswerkmeister/ActivateWindowByTitle",
                "--method",
                "de.lucaswerkmeister.ActivateWindowByTitle.activateByTitle",
                WINDOW_TITLE,
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
        running = "true" in out
    except Exception:
        pass
    if not running:  # not open yet -> launch it (reads the focus file)
        desk = os.path.expanduser(f"~/.local/share/applications/{DESKTOP_ID}")
        try:
            if os.path.exists(desk):
                subprocess.Popen(
                    ["gio", "launch", desk],
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                subprocess.Popen(gmine_cmd(), start_new_session=True)
        except Exception:
            pass
    return True


ROUTER_DIR = os.path.expanduser("~/.local/share/gmine/app-router")
ROUTER_HOST_NAME = "com.gmine.router"

_ROUTER_BACKGROUND_JS = """\
// gmine app router (generated by `gmine --install-app-router`).
// Chrome's command line can only launch a new window; navigating a window that
// already exists has to happen in here. The native host holds one long-lived port
// and forwards {url, scope} asks from gmine's unix socket; we point the matching
// app window at the URL and focus it.
const HOST = "%(host)s";
let port = null;

async function navigate(msg) {
  const scope = msg.scope || "";
  const tabs = await chrome.tabs.query({ windowType: "app" });
  const hit = tabs.find((t) => t.url && t.url.startsWith(scope));
  if (!hit) return { ok: false, reason: "no app window in scope" };
  await chrome.tabs.update(hit.id, { url: msg.url, active: true });
  await chrome.windows.update(hit.windowId, { focused: true, drawAttention: true });
  return { ok: true };
}

function connect() {
  port = chrome.runtime.connectNative(HOST);
  port.onMessage.addListener((msg) => {
    // the host pings every 20s: replying keeps this service worker alive, which is
    // what makes the port survive between links
    if (msg.type === "ping") { port.postMessage({ type: "pong" }); return; }
    if (msg.type !== "navigate") return;
    navigate(msg).then((r) => port.postMessage(r),
                       (e) => port.postMessage({ ok: false, reason: String(e) }));
  });
  port.onDisconnect.addListener(() => { port = null; setTimeout(connect, 2000); });
}

connect();
chrome.runtime.onStartup.addListener(() => { if (!port) connect(); });
chrome.runtime.onInstalled.addListener(() => { if (!port) connect(); });
"""

_ROUTER_HOST_PY = '''\
#!/usr/bin/env python3
"""gmine app router host (generated by `gmine --install-app-router`).

Chrome starts this when the extension connects. It bridges two protocols: a unix
socket that gmine writes {"url", "scope"} to, and Chrome's native-messaging stdio
framing. One request is in flight at a time — link clicks are not a hot path."""
import json
import os
import queue
import socket
import struct
import sys
import threading

SOCK = os.path.expanduser("%(sock)s")
replies: "queue.Queue" = queue.Queue(maxsize=1)
lock = threading.Lock()


def send(obj):
    data = json.dumps(obj).encode()
    sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
    sys.stdout.buffer.flush()


def ask(payload, timeout=5.0):
    """One navigate round-trip to the extension."""
    with lock:
        while not replies.empty():          # drop a stale reply from a timed-out ask
            replies.get_nowait()
        send({"type": "navigate", **payload})
        try:
            return replies.get(timeout=timeout)
        except queue.Empty:
            return {"ok": False, "reason": "extension did not answer"}


def serve():
    os.makedirs(os.path.dirname(SOCK), exist_ok=True)
    try:
        os.unlink(SOCK)                     # stale socket from a previous host
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK)
    os.chmod(SOCK, 0o600)
    srv.listen(8)
    while True:
        conn, _ = srv.accept()
        with conn:
            try:
                req = json.loads(conn.recv(65536).decode() or "{}")
                reply = ask(req) if req.get("url") else {"ok": False, "reason": "no url"}
            except Exception as e:          # noqa: BLE001 — never take the host down
                reply = {"ok": False, "reason": str(e)}
            try:
                conn.sendall(json.dumps(reply).encode() + b"\\n")
            except OSError:
                pass


def keepalive():
    import time
    while True:
        time.sleep(20)
        with lock:
            send({"type": "ping"})


threading.Thread(target=serve, daemon=True).start()
threading.Thread(target=keepalive, daemon=True).start()

while True:                                 # main loop: Chrome -> host
    head = sys.stdin.buffer.read(4)
    if len(head) < 4:                       # Chrome closed the port: we are done
        break
    body = sys.stdin.buffer.read(struct.unpack("<I", head)[0])
    try:
        msg = json.loads(body or b"null")
    except ValueError:
        continue
    if isinstance(msg, dict) and msg.get("type") == "pong":
        continue
    try:
        replies.put_nowait(msg)
    except queue.Full:
        pass
try:
    os.unlink(SOCK)
except OSError:
    pass
'''


def chrome_extension_id(pubkey_der: bytes) -> str:
    """Chrome derives an unpacked extension's id from its public key: the first 16
    bytes of sha256(DER), hex, digits mapped 0-f -> a-p. Pinning the key in the
    manifest means the id is known before the extension is ever loaded — so the
    native-messaging manifest can name it up front."""
    import hashlib

    digest = hashlib.sha256(pubkey_der).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def install_app_router() -> None:
    """Generate the routing extension + native host so [[routes]] can navigate an
    app window that is already open instead of launching another one."""
    import base64

    os.makedirs(ROUTER_DIR, exist_ok=True)
    key = os.path.join(ROUTER_DIR, "key.pem")
    if not os.path.exists(key):
        with open(key, "wb") as f:
            f.write(
                subprocess.run(
                    ["openssl", "genrsa", "2048"], capture_output=True, check=True
                ).stdout
            )
        os.chmod(key, 0o600)
    der = subprocess.run(
        ["openssl", "rsa", "-in", key, "-pubout", "-outform", "DER"],
        capture_output=True,
        check=True,
    ).stdout
    ext_id = chrome_extension_id(der)

    with open(os.path.join(ROUTER_DIR, "manifest.json"), "w") as f:
        json.dump(
            {
                "manifest_version": 3,
                "name": "gmine app router",
                "version": "1.0",
                "description": "Points an already-open Chrome app window at a link "
                "routed by gmine.",
                "key": base64.b64encode(der).decode(),
                "permissions": ["tabs", "nativeMessaging"],
                "background": {"service_worker": "background.js"},
            },
            f,
            indent=2,
        )
    with open(os.path.join(ROUTER_DIR, "background.js"), "w") as f:
        f.write(_ROUTER_BACKGROUND_JS % {"host": ROUTER_HOST_NAME})
    host = os.path.join(ROUTER_DIR, "route-host")
    with open(host, "w") as f:
        f.write(_ROUTER_HOST_PY % {"sock": ROUTER_SOCK.replace(os.path.expanduser("~"), "~")})
    os.chmod(host, 0o755)

    wrote = []
    for base in ("~/.config/google-chrome", "~/.config/chromium", "~/.config/google-chrome-beta"):
        d = os.path.expanduser(os.path.join(base, "NativeMessagingHosts"))
        if not os.path.isdir(os.path.dirname(d)):
            continue
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{ROUTER_HOST_NAME}.json"), "w") as f:
            json.dump(
                {
                    "name": ROUTER_HOST_NAME,
                    "description": "gmine app router",
                    "path": host,
                    "type": "stdio",
                    "allowed_origins": [f"chrome-extension://{ext_id}/"],
                },
                f,
                indent=2,
            )
        wrote.append(os.path.join(d, f"{ROUTER_HOST_NAME}.json"))

    print(f"extension:   {ROUTER_DIR}")
    for w in wrote:
        print(f"native host: {w}")
    print(f"extension id: {ext_id}  (pinned by the key — stable across reloads)")
    print()
    print("load it once:")
    print("  1. chrome://extensions  ->  enable Developer mode")
    print(f"  2. 'Load unpacked'  ->  {ROUTER_DIR}")
    print("  3. reload it after this command if it was already loaded")
    print()
    print("then routed links navigate the app window you already have; gmine falls")
    print("back to launching the app when it isn't running. `navigate = false` on a")
    print("route opts out.")


_CDP_MANAGED_FLAGS = re.compile(r"\s+--(?:remote-debugging-port|user-data-dir)=\S+")


def _desktop_with_flags(src: str, dst: str, flags: list) -> bool:
    """Write `src` to `dst` with `flags` on every Exec line. False = nothing changed.

    Any flag this function manages is stripped first, so re-running with a different
    port or data dir replaces the old one instead of stacking a second copy."""
    out, changed = [], False
    joined = " ".join(flags)
    with open(src) as f:
        for line in f:
            if line.startswith("Exec="):
                stripped = _CDP_MANAGED_FLAGS.sub("", line.rstrip("\n"))
                head, _, rest = stripped.partition(" ")  # after the binary, before %U
                new = f"{head} {joined} {rest}".rstrip() if rest else f"{head} {joined}"
                changed = changed or new != line.rstrip("\n")
                out.append(new + "\n")
            else:
                out.append(line)
    if not changed and src == dst:
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "w") as f:
        f.writelines(out)
    return changed


def patch_chrome_launchers(flags: list, quiet: bool = False) -> str:
    """Put `flags` on every entry that can start Chrome — the browser launcher (copied
    into ~/.local/share/applications), the autostart entries, and the installed apps.

    Chrome is a singleton: whichever of them starts first fixes the flags for every
    window that follows, so clicking the GitHub app on a cold desktop has to set them
    up just as much as the browser icon does. Originals are kept as .gmine-bak."""
    import glob
    import shutil

    src = next(
        (
            p
            for p in (os.path.join(d, "google-chrome.desktop") for d in APP_DIRS[1:])
            if os.path.exists(p)
        ),
        None,
    )
    if src is None:
        print("google-chrome.desktop not found in", APP_DIRS[1:])
        raise SystemExit(1)
    dst = os.path.expanduser("~/.local/share/applications/google-chrome.desktop")
    _desktop_with_flags(src, dst, flags)
    if not quiet:
        print(f"launcher:  {dst}")
    for pat, label in (
        ("~/.config/autostart/chrome*.desktop", "autostart"),
        ("~/.local/share/applications/chrome-*.desktop", "app"),
    ):
        for p in sorted(glob.glob(os.path.expanduser(pat))):
            if not os.path.exists(p + ".gmine-bak"):  # keep the original once, for undo
                shutil.copy2(p, p + ".gmine-bak")
            if _desktop_with_flags(p, p, flags) and not quiet:
                print(f"{label}: {p}")
    desktop_tool(["update-desktop-database", os.path.dirname(dst)])
    return dst


def _chrome_running() -> bool:
    return (
        subprocess.run(
            ["pgrep", "-f", "/opt/google/chrome/chrome "],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def install_cdp_launcher(port: int = 9222) -> None:
    """Add --remote-debugging-port to how Chrome starts, so the CDP route mode has a
    port to talk to. See install_cdp_profile for why that alone isn't enough."""
    patch_chrome_launchers([f"--remote-debugging-port={port}"])
    print()
    print("⚠  while Chrome runs with this port open, ANY process on this machine can")
    print("   drive the browser through it — read cookies, open pages, act as you.")
    print("   Undo: delete the launcher copy above and restore the .gmine-bak files.")
    print()
    print("Chrome is a singleton, so the flag only takes hold on a COLD start:")
    print("  1. quit Chrome entirely (every window, including app windows)")
    print("  2. pgrep -af 'google-chrome|/opt/google/chrome/chrome ' must be empty")
    print("  3. start it from the launcher")
    print(f"  4. curl -s http://127.0.0.1:{port}/json/version   should answer")
    print(f"then set cdp_port = {port} in ~/.config/gmine.toml")
    print()
    print("If step 4 stays silent, Chrome is refusing the port because the profile is")
    print("in the default directory (Chrome 136+): `gmine --install-cdp-profile` moves")
    print("it out of the way, apps and logins included.")


CHROME_DATA_DIR = os.path.expanduser("~/.config/google-chrome")


def install_cdp_profile(target: str = "~/.config/google-chrome-cdp", port: int = 9222) -> None:
    """Relocate Chrome's user data so DevTools debugging is allowed at all.

    Chrome 136+ ignores --remote-debugging-port whenever the profile lives in the
    default user data dir ("DevTools remote debugging requires a non-default data
    directory") — a cookie-theft mitigation. Starting Chrome with a fresh
    --user-data-dir satisfies it but throws away every login and installed app.

    Moving the existing directory keeps all of that: profiles, cookies, installed
    PWAs, extensions and history are files inside it, so a rename carries them over
    whole. Nothing is copied and nothing is deleted, and the launchers are pointed at
    the new path in the same pass — otherwise a launch without the flag would quietly
    start a blank profile at the old location."""
    dst = os.path.expanduser(target)
    if _chrome_running():
        print("Chrome is still running — quit every window (app windows too) first.")
        raise SystemExit(1)
    if os.path.exists(dst) and os.path.exists(CHROME_DATA_DIR):
        print(f"both {CHROME_DATA_DIR} and {dst} exist — refusing to merge two profiles.")
        print("Remove or rename whichever one you don't want, then re-run.")
        raise SystemExit(1)
    if not os.path.exists(dst):
        if not os.path.isdir(CHROME_DATA_DIR):
            print(f"{CHROME_DATA_DIR} not found — nothing to move.")
            raise SystemExit(1)
        os.rename(CHROME_DATA_DIR, dst)  # same filesystem: instant, nothing copied
        print(f"moved {CHROME_DATA_DIR}  ->  {dst}")
    else:
        print(f"already relocated: {dst}")
    patch_chrome_launchers([f"--user-data-dir={dst}", f"--remote-debugging-port={port}"])
    print()
    print("⚠  while Chrome runs with this port open, ANY process on this machine can")
    print("   drive the browser through it — read cookies, open pages, act as you.")
    print()
    print("start Chrome from the launcher (not from a shell — a bare `google-chrome`")
    print("has no --user-data-dir and would open an empty profile), then:")
    print(f"  curl -s http://127.0.0.1:{port}/json/version   should answer")
    print()
    print("undo: quit Chrome, restore the *.gmine-bak launchers, delete")
    print("      ~/.local/share/applications/google-chrome.desktop, then")
    print(f"      mv {dst} {CHROME_DATA_DIR}")


def list_apps() -> str:
    """Installed apps with the id to put in a [[routes]] entry — Chrome PWAs first
    (their 32-char app id is what `app_id =` wants), then everything else."""
    apps, seen = [], set()
    for d in APP_DIRS:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if not n.endswith(".desktop") or n in seen:
                continue
            seen.add(n)
            e = desktop_entry(os.path.join(d, n))
            if e.get("NoDisplay", "").lower() == "true" or not e.get("Name"):
                continue
            m = re.match(r"chrome-([a-p]{32})-", n)
            apps.append(
                (
                    0 if m else 1,
                    e["Name"],
                    m.group(1) if m else n[: -len(".desktop")],
                    e.get("StartupWMClass", ""),
                )
            )
    out = [f"{'app_id / desktop id':<40} {'name':<28} wm class", "-" * 90]
    for _, name, ident, wmclass in sorted(apps):
        out.append(f"{ident:<40} {name:<28} {wmclass}")
    out += [
        "",
        "route a URL to one of these:",
        "",
        "  [[routes]]",
        '  match = "github.com"',
        '  app_id = "<id from the first column>"',
    ]
    return "\n".join(out)


def desktop_tool(argv: list[str]) -> bool:
    """Run an optional desktop helper (update-desktop-database, xdg-settings, ...);
    False when it is not installed — a minimal system or container has none of them."""
    try:
        return subprocess.run(argv, capture_output=True, check=False).returncode == 0
    except OSError:
        return False


def gmine_cmd(warn: bool = False) -> list[str]:
    """The command that starts this gmine again, for the launchers it writes: the
    installed `gmine` on $PATH (pipx / uv tool keep that path across upgrades), else
    the entry point it was started through, else this file on the current interpreter
    (a checkout). With `warn`, say when that path may not last: `uvx` runs gmine from
    a throw-away environment in uv's cache, and a launcher pointing there breaks once
    the cache is cleaned."""
    import shutil
    import sys

    if installed := shutil.which("gmine"):
        return [installed]
    if os.path.basename(sys.argv[0]) == "gmine" and os.access(sys.argv[0], os.X_OK):
        cmd = [os.path.abspath(sys.argv[0])]
    else:
        cmd = [sys.executable, os.path.abspath(__file__)]
    if warn:
        print(
            f"warning: gmine is not installed, so the launcher runs {shlex.join(cmd)},\n"
            "         which can disappear (with uvx: when uv cleans its cache).\n"
            "         Install it first: pipx install cmk-werk-zeug"
        )
    return cmd


def install_url_handler() -> None:
    """Make gmine the default browser via a router that sends Gerrit change links to
    gmine and everything else to Chrome (same window)."""

    shim = os.path.expanduser("~/.local/share/gmine/gerrit-open")
    desktop_id = "gmine-url.desktop"
    desk = os.path.expanduser(f"~/.local/share/applications/{desktop_id}")
    try:
        prev = subprocess.run(
            ["xdg-settings", "get", "default-web-browser"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:  # no xdg-utils
        prev = ""
    if prev and prev != desktop_id:  # remember the real browser for --uninstall + fallback
        try:
            with open(os.path.expanduser("~/.cache/gmine/prev-browser"), "w") as f:
                f.write(prev)
        except Exception:
            pass
    wmclass = str(CFG.get("browser_wmclass", "google-chrome"))  # for window focus
    prevfile = os.path.expanduser("~/.cache/gmine/prev-browser")
    os.makedirs(os.path.dirname(shim), exist_ok=True)
    with open(shim, "w") as f:
        f.write(f"""#!/bin/sh
# gmine Gerrit-link router (generated by `gmine --install-url-handler`).
# Gerrit *change* links -> gmine; everything else -> the previous default browser,
# launched via its .desktop (so it reuses the existing window as a TAB, not a bare
# exec that Chrome treats as a new launch) + focus that window.
url="$1"
prev=$(cat {prevfile} 2>/dev/null || echo google-chrome.desktop); prev=${{prev%.desktop}}
raise='gdbus call --session --dest org.gnome.Shell --object-path /de/lucaswerkmeister/ActivateWindowByTitle --method de.lucaswerkmeister.ActivateWindowByTitle.activateByWmClass'
browse() {{
    gtk-launch "$prev" "$@" >/dev/null 2>&1
    $raise {shlex.quote(wmclass)} >/dev/null 2>&1
    exit 0
}}
# links opened by gmine itself pass straight through to the browser (no re-routing)
[ -n "$GMINE_NO_INTERCEPT" ] && browse "$@"
if [ -n "$url" ] && {shlex.join(gmine_cmd(warn=True))} --open "$url" 2>/dev/null; then
    exit 0
fi
browse "$@"
""")
    os.chmod(shim, 0o755)
    os.makedirs(os.path.dirname(desk), exist_ok=True)
    with open(desk, "w") as f:
        f.write(f"""[Desktop Entry]
Type=Application
Name=gmine Gerrit router
GenericName=Web Browser
Comment=Open Gerrit change links in gmine, everything else in the browser
Exec={shim} %u
Terminal=false
Categories=Network;WebBrowser;
MimeType=x-scheme-handler/http;x-scheme-handler/https;text/html;text/xml;application/xhtml+xml;
""")
    desktop_tool(["update-desktop-database", os.path.dirname(desk)])
    if not desktop_tool(["xdg-settings", "set", "default-web-browser", desktop_id]):
        print("warning: xdg-settings failed or is missing (xdg-utils); set the default")
        print(f"         browser to {desktop_id} by hand")
    for mt in ("x-scheme-handler/http", "x-scheme-handler/https", "text/html"):
        desktop_tool(["xdg-mime", "default", desktop_id, mt])
    print(f"installed {shim}")
    print(f"installed {desk}")
    print(f"default web browser -> {desktop_id}  (was: {prev or 'unknown'})")
    print("Gerrit change links now open in gmine; other links -> previous default browser.")
    print("undo:  gmine --uninstall-url-handler")


def uninstall_url_handler() -> None:
    prev = "google-chrome.desktop"
    try:
        with open(os.path.expanduser("~/.cache/gmine/prev-browser")) as f:
            prev = f.read().strip() or prev
    except Exception:
        pass
    desktop_tool(["xdg-settings", "set", "default-web-browser", prev])
    for mt in ("x-scheme-handler/http", "x-scheme-handler/https", "text/html"):
        desktop_tool(["xdg-mime", "default", prev, mt])
    print(f"default web browser restored -> {prev}")


def install_desktop(autostart: bool = False, force: bool = False) -> None:
    """Generate the .desktop launcher (and optionally autostart) so notifications,
    dock badge and app-grid entry work. Driven by desktop_id / notify_icon config."""
    import shutil

    cmd = shlex.join(gmine_cmd(warn=True))
    stem = DESKTOP_ID.removesuffix(".desktop")
    app_id = f"{stem}-tui"  # must differ from the notify app-name ("gmine ")
    icon = _NOTIFY_ICON if os.path.exists(_NOTIFY_ICON) else "utilities-terminal"
    if shutil.which("foot"):
        term = f"foot --app-id={app_id} --maximized --title={stem}"
        wmclass = app_id
    elif shutil.which("gnome-terminal"):
        term = f"gnome-terminal --title={stem} --"
        wmclass = stem
        print(
            "note: gnome-terminal windows belong to gnome-terminal-server — the dock "
            "badge/window grouping may not attach; install 'foot' for full integration."
        )
    else:
        print("error: no supported terminal found (install 'foot' or 'gnome-terminal')")
        raise SystemExit(1)
    run = (
        f'{term} bash -c "{cmd} || '
        # drain typeahead first: a key already in flight (you were voting) used
        # to answer the prompt instantly and close the window on the traceback
        "{ echo; echo gmine exited - see ~/.cache/gmine/crash.log; "
        'read -t 0.5 -s -n 100000 _; echo press Enter to close; read -r _; }"'
    )

    def write(path: str, extra: str) -> bool:
        if os.path.exists(path) and not force:
            print(f"SKIP {path} exists — re-run with --force to overwrite")
            return False
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(f"""[Desktop Entry]
Type=Application
Version=1.0
Name={stem}
Comment=Gerrit changes TUI
Exec={run}
Icon={icon}
Terminal=false
Categories=Development;RevisionControl;
StartupNotify=true
StartupWMClass={wmclass}
{extra}""")
        print(f"wrote {path}")
        return True

    launcher = os.path.expanduser(f"~/.local/share/applications/{DESKTOP_ID}")
    write(launcher, "")
    if autostart:
        auto = os.path.expanduser(f"~/.config/autostart/{DESKTOP_ID}")
        auto_run = run.replace('bash -c "', 'bash -c "sleep 8; ', 1)
        if os.path.exists(auto) and not force:
            print(f"SKIP {auto} exists — re-run with --force to overwrite")
        else:
            os.makedirs(os.path.dirname(auto), exist_ok=True)
            with open(auto, "w") as f:
                f.write(f"""[Desktop Entry]
Type=Application
Version=1.0
Name={stem}
Comment=Open {stem} (Gerrit TUI) at login
Exec={auto_run}
Icon={icon}
Terminal=false
X-GNOME-Autostart-enabled=true
StartupNotify=false
StartupWMClass={wmclass}
""")
            print(f"wrote {auto}")
    try:
        subprocess.run(
            ["update-desktop-database", os.path.expanduser("~/.local/share/applications")],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except Exception:
        pass
    print(f"""
next steps:
  pin to the Ubuntu dock (badge + icon):
    gsettings set org.gnome.shell favorite-apps \
      "$(gsettings get org.gnome.shell favorite-apps | sed "s/]$/, '{DESKTOP_ID}']/")"
  desktop notifications need notify-send (apt install libnotify-bin);
  the dock badge needs python3-gi (preinstalled on Ubuntu) and Ubuntu's dock.""")


# -------------------------------------------------------------------- --configure
def new_config_text() -> str:
    """A new config: the documented sample with every setting commented out, since
    active copies of the defaults would pin them and later default changes never
    reach that user."""
    return "".join(
        ln if not ln.strip() or ln.lstrip().startswith("#") else f"# {ln}"
        for ln in CONFIG_SAMPLE.splitlines(keepends=True)
    )


def config_update(text: str, settings: dict) -> str:
    """@text (TOML) with the top-level @settings set; comments and tables kept."""
    import tomlkit

    doc = tomlkit.parse(text)
    for key, value in settings.items():
        doc[key] = value
    return doc.as_string()


async def configure(args: argparse.Namespace) -> int:
    """Interactive setup: Gerrit connection and token, Jira token, absence calendar,
    key preset, desktop integration. Settings go to CONFIG_FILE; tokens and the feed
    URL go through cwz.credentials (keyring), found and asked for by the same helpers
    as at startup. Costs one ssh query and one REST call."""
    import getpass
    import shutil

    def ask(prompt: str, default: str = "") -> str:
        return input(f"  {prompt}" + (f" [{default}]" if default else "") + ": ").strip() or default

    def yes(prompt: str, default: bool) -> bool:
        a = input(f"  {prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        return a.startswith("y") if a else default

    def keep(what: str, store: Callable[..., None], *args: object, **kwargs: object) -> None:
        try:
            store(*args, **kwargs)
            print(f"  ✓ {what} stored in the keyring")
        except CredentialsError as exc:
            print(f"  ✗ {what} not stored: {exc}")

    exists = os.path.exists(CONFIG_FILE)
    text = open(CONFIG_FILE).read() if exists else new_config_text()
    settings: dict = {}
    print(f"gmine setup: settings go to {CONFIG_FILE}, tokens to the desktop keyring.")
    print("Enter keeps the value in [brackets]; run it again any time to change something.")

    print("\n1/5 Gerrit connection")
    r = remote()
    print(f"  {r.user}@{r.host}:{r.port} project {r.project or '-'}")
    if not yes("use this?", True):
        settings = {
            "gerrit_host": ask("host", r.host),
            "gerrit_user": ask("user", r.user),
            "gerrit_port": int(ask("ssh port", str(r.port))),
            "gerrit_project": ask("project", r.project),
        }
        CFG.update(settings)
        typed = argparse.Namespace(**{**vars(args), "gerrit_url": None, "project_name": None})
        NET.remote = r = await find_remote(typed)
    try:
        await ssh_query(r, "limit:1", options=())
        print("  ✓ ssh works")
    except Exception as exc:
        print(f"  ✗ ssh failed: {exc}")
        print(f"    add your public key at {r.https_url}/settings/#SSHKeys")

    print("\n2/5 Gerrit HTTP token (diffs, comments, votes)")
    if creds := await alookup_credentials(hostname=r.host, env_vars=gerrit_env_vars(args)):
        print(f"  ✓ found (--gerrit-*-var, ~/.netrc or the keyring) for {r.host}")
    else:  # the startup lookup, asking in the terminal and keeping the answer
        asked = argparse.Namespace(
            **{**vars(args), "gerrit_url": r.https_url, "store_credentials": "yes"}
        )
        _url, *found = await asyncio.to_thread(select_credentials, asked)
        creds = (found[0], found[1])
    NET.gerrit_credentials = creds
    try:
        me = await (await NET.gerrit()).current_account()
        print(f"  ✓ REST works, you are {me.name or me.username}")
    except Exception as exc:
        print(f"  ✗ REST failed ({exc}); without it gmine shows no diffs or comments")

    print("\n3/5 Jira token (moving tickets on submit)")
    command = JIRA_TOKEN_CMD or None
    shell_pat = os.environ.get("JIRA_PAT", "").strip()
    found_pat = await alookup_token(JIRA_API, token_command=command)
    if found_pat and found_pat != shell_pat:
        print("  ✓ found (jira_token_cmd, ~/.netrc or the keyring)")
    elif shell_pat:
        # a gmine started from the launcher or at login has no terminal environment
        print("  $JIRA_PAT is set here, but gmine started from the launcher won't see it")
        if yes("store it in the keyring too?", True):
            keep("Jira token", store_token, JIRA_API, shell_pat)
    elif yes("add a Jira token now?", False):
        await asyncio.to_thread(select_token, JIRA_API, token_command=command, store=True)

    print("\n4/5 Absence calendar (🌴 on reviewers who are out)")
    if await NET.vacation_url():
        print("  ✓ set (vacation_ical_url, $GMINE_VACATION_URL or the keyring)")
    elif url := getpass.getpass(
        "  paste the iCal link (Personio: Settings → Calendar → iCal link, absences;"
        " anyone holding it reads everyone's absences, so it stays hidden; Enter skips): "
    ).strip():
        keep("iCal link", store_secret, ABSENCE_SECRET, url, label="gmine absence calendar")

    print("\n5/5 Key preset (? in gmine lists the keys)")
    names = sorted(KEY_PRESETS, key=lambda n: n != "default")
    print("  default: gmine's own · vim: j/k g/G ctrl+d/u h/l · gerrit: the web UI's keys")
    choice = ask(" / ".join(names), KEY_PRESET if KEY_PRESET in KEY_PRESETS else "default")
    while choice not in KEY_PRESETS:
        choice = ask(f"one of {', '.join(names)}", "default")
    settings["key_preset"] = choice

    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    with open(CONFIG_FILE, "w") as f:
        f.write(config_update(text, settings))
    print(f"\n✓ wrote {CONFIG_FILE}" + ("" if exists else " (the documented sample, commented)"))

    if shutil.which("foot") or shutil.which("gnome-terminal"):
        if yes("\nAdd a launcher, autostart and dock entry (notifications, badge)?", True):
            install_desktop(autostart=True)
        if yes("Open Gerrit change links in gmine (makes it the default browser)?", False):
            install_url_handler()
    print("\nDone. Start it with: gmine")
    return 0


def run_app(factory: Callable[[], App] | None = None) -> None:
    """Run the TUI, persisting any crash to CRASH_LOG before it leaves the process.

    Catches BaseException, not Exception. Textual's own handler and GmineApp's
    `_handle_exception` already cover everything inside the Exception tree, but an
    asyncio.CancelledError (BaseException since 3.8) — or anything else outside that
    tree — escapes `run()` untouched: Python's default hook prints the traceback and
    exits, leaving crash.log empty. That is the "it crashed and left no trace" case,
    and after the terminal window is gone the traceback is unrecoverable.

    KeyboardInterrupt and SystemExit are re-raised unlogged: those are ordinary quits,
    and recording them would bury real crashes in noise. `factory` exists so the test
    can drive this without starting a real terminal app.
    """
    try:
        app = (factory or GmineApp)()
        app.run()
    except (KeyboardInterrupt, SystemExit) as exc:
        tb = traceback.extract_tb(exc.__traceback__)
        where = f" at {tb[-1].name}:{tb[-1].lineno}" if tb else ""
        log_exit(f"{type(exc).__name__}({exc}){where}")
        raise
    except BaseException as exc:
        log_crash(exc)
        raise
    log_exit(f"normal (return_code={getattr(app, 'return_code', None)})")


def absolute_dir(value: str) -> str:
    """argparse type for a directory given as an absolute path or ~/...: a relative one
    would quietly land under whatever the current directory happens to be."""
    if not os.path.isabs(os.path.expanduser(value)):
        raise argparse.ArgumentTypeError(f"{value!r}: give an absolute path or one under ~")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """gmine's command line. Without an action option it starts the TUI; an unknown
    option, two actions at once, or a modifier without its action is an error
    (argparse), not a silent start."""
    head, _, rest = (__doc__ or "").partition("\n\n")
    parser = argparse.ArgumentParser(
        prog="gmine",
        description=head,
        epilog=rest,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # --gerrit-url / --project-name / --branch / --gerrit-*-var / --store-credentials, as
    # in the package's other Gerrit tools; unset, gmine's config and checkout decide
    apply_common_gerrit_cli_args(parser)
    # the config's keys are the defaults; without either, find_remote asks the checkout
    parser.set_defaults(
        gerrit_url=CFG.get("gerrit_url") or None,
        project_name=CFG.get("gerrit_project") or None,
        branch=None,
    )
    setup = parser.add_argument_group("setup and desktop integration (each runs and exits)")
    actions = setup.add_mutually_exclusive_group()  # one at a time: each runs and exits
    actions.add_argument(
        "--configure",
        action="store_true",
        help="walk through connection, tokens (kept in the keyring), keys and desktop",
    )
    actions.add_argument(
        "--config-sample", action="store_true", help="print a documented gmine.toml"
    )
    actions.add_argument(
        "--install-desktop", action="store_true", help="write the launcher .desktop file"
    )
    setup.add_argument(
        "--autostart", action="store_true", help="with --install-desktop: start at login too"
    )
    setup.add_argument(
        "--force", action="store_true", help="with --install-desktop: overwrite existing files"
    )
    actions.add_argument(
        "--install-url-handler",
        action="store_true",
        help="make gmine the default browser: Gerrit change links open in gmine",
    )
    actions.add_argument(
        "--uninstall-url-handler", action="store_true", help="undo --install-url-handler"
    )
    actions.add_argument("--open", metavar="URL", help="focus a Gerrit change link in gmine")
    actions.add_argument("--list-apps", action="store_true", help="ids for [[routes]] entries")
    actions.add_argument(
        "--install-app-router",
        action="store_true",
        help="Chrome extension that navigates an open app window",
    )
    actions.add_argument(
        "--install-cdp-launcher",
        nargs="?",
        const=9222,
        type=int,
        metavar="PORT",
        help="the same for a Chrome that blocks extensions (default port 9222)",
    )
    actions.add_argument(
        "--install-cdp-profile",
        nargs="?",
        const="~/.config/google-chrome-cdp",
        type=absolute_dir,
        metavar="DIR",
        help="move Chrome's data to DIR (absolute or ~/...) so its debugging port works"
        " (Chrome 136+)",
    )
    diag = parser.add_argument_group("request budget")
    diag.add_argument("--net-log", action="store_true", help="log every Gerrit request")
    actions.add_argument(
        "--net-stats", action="store_true", help="tally the request log (works while gmine runs)"
    )
    args = parser.parse_args(argv)
    if (args.autostart or args.force) and not args.install_desktop:
        parser.error("--autostart and --force go with --install-desktop")
    return args


def apply_connection_args(args: argparse.Namespace) -> None:
    """The command line's connection options: the Gerrit connection (find_remote), the
    environment source for its credentials, --branch leading the Merged tab."""
    NET.remote = asyncio.run(find_remote(args))
    NET.gerrit_env_vars = gerrit_env_vars(args)
    if args.branch:
        if args.branch in MERGE_BRANCHES:
            MERGE_BRANCHES.remove(args.branch)
        MERGE_BRANCHES.insert(0, args.branch)


def main() -> None:
    global NET_LOG_ON, _FAULT_FH
    args = parse_args()
    apply_connection_args(args)
    if args.list_apps:
        print(list_apps())
        raise SystemExit(0)
    if args.install_app_router:
        install_app_router()
        raise SystemExit(0)
    if args.install_cdp_launcher is not None:
        install_cdp_launcher(args.install_cdp_launcher)
        raise SystemExit(0)
    if args.install_cdp_profile is not None:
        install_cdp_profile(args.install_cdp_profile)
        raise SystemExit(0)
    if args.net_stats:
        print(net_stats_report())
        raise SystemExit(0)
    if args.net_log:
        NET_LOG_ON = True
    if args.open is not None:
        raise SystemExit(0 if asyncio.run(NET.closing(handle_open(args.open))) else 1)
    if args.configure:
        raise SystemExit(asyncio.run(NET.closing(configure(args))))
    if args.config_sample:
        print(CONFIG_SAMPLE, end="")
        raise SystemExit(0)
    if args.install_url_handler:
        install_url_handler()
        raise SystemExit(0)
    if args.uninstall_url_handler:
        uninstall_url_handler()
        raise SystemExit(0)
    if args.install_desktop:
        install_desktop(args.autostart, args.force)
        raise SystemExit(0)

    # gmine is a full-screen TUI: it needs an interactive terminal. Without one,
    # Textual's Linux input reader selects on stdin, which at EOF is *always*
    # reported readable — so it spins read()==EOF at 100% CPU forever (seen when
    # the launching terminal is closed but the process is orphaned). Bail early.
    if not sys.stdin.isatty():
        raise SystemExit("gmine needs an interactive terminal (stdin is not a tty)")
    if not FAKE:  # the other tools' lookup; asks once, before the TUI owns the terminal
        args.gerrit_url = remote().https_url
        _url, *creds = select_credentials(args)
        NET.gerrit_credentials = (creds[0], creds[1])

    # Closing the terminal sends SIGHUP. Python's default would terminate us, but
    # Textual installs its own handlers and can leave the orphaned process (and its
    # spinning input thread) alive — so force a hard exit on hangup.
    import signal

    def _hangup(*_: object) -> None:
        log_exit("SIGHUP (terminal window closed)")
        os._exit(0)

    signal.signal(signal.SIGHUP, _hangup)

    def _term(*_: object) -> None:  # log, then die exactly as before
        log_exit("SIGTERM")
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)

    signal.signal(signal.SIGTERM, _term)
    # native faults (segfault/abort in a C extension) bypass every Python handler
    import faulthandler

    try:
        os.makedirs(os.path.dirname(CRASH_LOG), exist_ok=True)
        _FAULT_FH = open(CRASH_LOG, "a")  # kept open for the process lifetime
        faulthandler.enable(file=_FAULT_FH, all_threads=True)
    except OSError:
        pass

    run_app()


if __name__ == "__main__":
    main()
