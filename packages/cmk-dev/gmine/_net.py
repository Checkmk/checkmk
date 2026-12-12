# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="type-arg"

"""gmine's connections: the Gerrit remote, the Net object with its shared clients and the answers kept between reloads, `gerrit query` over ssh."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import math
import os
import re
import time
import urllib.parse
from datetime import date
from pathlib import Path
from typing import Any, Literal, TYPE_CHECKING

import aiohttp
from cmk_dev_lib.credentials.credentials import alookup_credentials, CredentialPrompt, lookup_secret
from cmk_dev_lib.gerrit.client import DEFAULT_GERRIT_URL, GerritClient
from cmk_dev_lib.gerrit.remote import GerritRemote
from cmk_dev_lib.jira.client import alookup_token, aselect_token, JiraClient
from gmine._memo import TtlMemo

from ._absences import absence_keys, parse_absences
from ._config import (
    ABSENCE_SECRET,
    BRANCH_VERSION_TTL,
    CFG,
    COMPASS_CACHE,
    COMPASS_TTL,
    COMPASS_URL,
    DRAFTS_TTL,
    FAKE,
    JIRA_API,
    JIRA_TOKEN_CMD,
    LOCKED_TTL,
    VACATION_CACHE,
    VACATION_TTL,
    VACATION_URL,
)
from ._netlog import netlog
from ._sample import FAKE_LOCKED

if TYPE_CHECKING:
    import argparse
    from collections.abc import Awaitable, Callable, Coroutine, Iterable
    from types import SimpleNamespace

    import yarl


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
        self.branch_versions: dict[str, TtlMemo[str | None]] = {}  # see branch_version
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
        return {c["_number"] for c in await (await gerrit()).query("has:draft", limit=100)}

    async def locked_branches(self, force: bool = False) -> set[str]:
        """Branch names whose `submit` is BLOCKed in the project's Gerrit access rules —
        i.e. locked for submit (release branches, or an active branch frozen during a
        release). Heuristic: a BLOCK rule on the exact branch ref; group membership isn't
        resolved (a freeze blocks broadly), so any exact-ref submit BLOCK counts as locked.

        Kept for LOCKED_TTL: the access map is a fat payload that used to be re-fetched
        on every background reload. `force` (manual refresh) bypasses the memo; offline
        or without access, nothing is locked."""
        if FAKE:
            return set(FAKE_LOCKED)
        try:
            return await self.locked.get(force=force)
        except Exception:
            return set()

    async def _locked(self) -> set[str]:
        local = (await (await gerrit()).project_access(remote().project)).get("local", {})
        out = set()
        for ref, info in local.items():
            if not ref.startswith("refs/heads/") or "*" in ref:  # exact branch refs only
                continue
            rules = info.get("permissions", {}).get("submit", {}).get("rules", {})
            if any(r.get("action") == "BLOCK" for r in rules.values()):
                out.add(ref[len("refs/heads/") :])
        return out

    async def branch_version(self, branch: str) -> str | None:
        """`VERSION` from `defines.make` at the head of @branch — the version a werk on
        that branch has to name (see probe_werks). One request per branch, kept for
        BRANCH_VERSION_TTL: it only moves when a release is cut. None when it can't be
        read (no such file, offline)."""
        if FAKE:
            return None
        memo = self.branch_versions.get(branch)
        if memo is None:
            memo = self.branch_versions[branch] = TtlMemo(
                lambda: self._branch_version(branch),
                lambda: BRANCH_VERSION_TTL,
                on_hit=_hit_logger(f"branches/{branch}/files/defines.make"),
            )
        try:
            return await memo.get()
        except Exception:
            return None

    async def _branch_version(self, branch: str) -> str | None:
        text = await (await gerrit()).repo_file_content(
            "defines.make", remote().project, branch, cached=False
        )
        found = re.search(r"^VERSION\s*:=\s*(\S+)", text, re.MULTILINE)
        return found.group(1) if found else None

    def compass_registry(self) -> list:
        """The compass component list as last loaded (memo, else the file cache even when
        stale, else []). Never touches the network: `NET.refresh_compass()` does, and the
        workers that need owners await it first."""
        if (kept := self.compass.peek()) is not None:
            return kept
        try:
            with open(COMPASS_CACHE) as f:
                return json.load(f)
        except OSError, ValueError:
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
        except OSError, ValueError:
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


async def gerrit() -> GerritClient:
    """The shared Gerrit client (see Net.gerrit)."""
    return await NET.gerrit()


ChangeAction = Literal["abandon", "restore"]


async def change_action(num: int, action: ChangeAction) -> None:
    """`abandon` or `restore` change @num."""
    client = await gerrit()
    await (client.abandon if action == "abandon" else client.restore)(num)
