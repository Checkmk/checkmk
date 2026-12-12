# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="arg-type"
# mypy: disable-error-code="assignment"
# mypy: disable-error-code="dict-item"
# mypy: disable-error-code="misc"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="operator"
# mypy: disable-error-code="type-arg"

"""What gmine reads out of Gerrit's change data: votes, CI, gated submits, extras, probes, code owners, chains, backports, comments."""

from __future__ import annotations

import asyncio
import functools
import json
import re
import time
import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING

import aiohttp
from cmk_dev_lib.gerrit.remote import ssh_query
from rich.text import Text

from ._absences import absence_mark, UMLAUT
from ._config import (
    ARCH_WATCH_LEDGER,
    BACKPORT_VOTE_LABELS,
    CI_BOT,
    FAKE,
    GATED_JOB_MATCH,
    GATED_SUBMIT_COMMENT,
    LABEL_ABBR,
    MCV_LABEL,
    MCV_REQUIREMENT,
    MERGE_BRANCHES,
    OWNER_REQUIREMENT,
    REVIEW_BOTS,
    REVIEWER_ALIASES,
)
from ._net import gather_bounded, gerrit, NET, remote
from ._netlog import netlog
from ._sample import EXTRAS_FAKE, FAKE_CHANGES, FAKE_COMMENTS

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Sequence

    from cmk_dev_lib.gerrit.client import CodeOwner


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


class QueryTimeoutError(RuntimeError):
    """The ssh query took longer than `ssh_timeout`; its process is already killed."""


async def gerrit_query(query: str, *, timeout: float | None = None) -> list[dict]:
    """`gerrit query` over ssh (cmk_dev_lib.gerrit.remote.ssh_query), timed into the request
    log. A failure raises: [] would look like an empty reload and reset the
    notification baselines. Past `timeout` (opt-in, the reload passes `ssh_timeout`) it
    raises QueryTimeoutError, so a reload stops waiting on a slow ssh minute and keeps
    the tab's last rows instead; without it only ssh_query's hard limit applies."""
    if FAKE:
        return FAKE_CHANGES
    t0 = time.perf_counter()
    try:
        async with asyncio.timeout(timeout or None):
            changes = await ssh_query(remote(), query)
    except TimeoutError:
        netlog("ssh", query, (time.perf_counter() - t0) * 1000, "✗ timeout")
        raise QueryTimeoutError(f"ssh query timed out after {timeout:g}s") from None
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
            except TypeError, ValueError:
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
        lab = LABEL_ABBR.get(a.get("type"), a.get("type", "?"))
        try:
            val = int(a.get("value", 0))
        except TypeError, ValueError:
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
            except aiohttp.ClientError, TimeoutError:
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
    return [{"name": who, "keys": {who} | alias_keys(who)} for who in compass_owner_counts(paths)]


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
    return {k for k in (low, low.translate(UMLAUT), plain) if k}


def fold_keys(keys: Iterable[str]) -> set[str]:
    """`name_keys` over a whole set of names/usernames, ignoring the empty ones."""
    return {k2 for k in keys if k for k2 in name_keys(k)}


def reviewer_alias(name: str) -> str | None:
    """The Gerrit username/email `[reviewer_aliases]` maps a compass name to."""
    return REVIEWER_ALIASES.get(" ".join(name.casefold().split()))


def alias_keys(name: str) -> set[str]:
    """The keys of the account an alias maps the name to, none without one.

    An email alias also yields its local part, the username convention here, so it
    meets a reviewer set that carries usernames and names but no emails."""
    alias = reviewer_alias(name)
    return fold_keys({alias, alias.split("@")[0]}) if alias else set()


def person_keys(name: str) -> set[str]:
    """`name_keys` plus `alias_keys`."""
    return name_keys(name) | alias_keys(name)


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
    return (plain + other + [t.casefold().translate(UMLAUT) for t in other])[:2]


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
    against the next one. A `[reviewer_aliases]` entry answers without a request: it
    is the way out for someone Gerrit names differently ("Andi" for "Andreas")."""
    if alias := reviewer_alias(name):
        return alias
    if " " not in name or num is None:
        return name
    if name in _ACCOUNT_BY_NAME:
        return _ACCOUNT_BY_NAME[name]
    want = name_keys(name)
    for token in lookup_tokens(name):
        try:
            hits = await (await gerrit()).suggest_reviewers(num, token, limit=20)
        except Exception:
            return name
        for h in hits:
            acc = h.get("account") or {}
            key = acc.get("username") or acc.get("email")
            if key and name_keys(acc.get("name") or "") & want:
                _ACCOUNT_BY_NAME[name] = key
                return key
    return name


async def fetch_detail_owners(num: int, files: list, ps: int | None = None) -> list:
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


@functools.cache
def _label_token(label: str) -> re.Pattern:
    """`Code-Review+2` / `-Code-Review` (a removal) in a change message header."""
    return re.compile(rf"(?:^|\s)(-?){re.escape(label)}(?:([+-]\d+))?(?=\s|$)")


def stale_cr_votes(change: dict) -> dict[str, tuple[int, int]]:
    return stale_votes(change, "Code-Review")


def stale_votes(change: dict, label: str) -> dict[str, tuple[int, int]]:
    """Latest `label` vote per reviewer from *older* patchsets: {key: (value, ps)}.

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
    cur = cur_ps(change)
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
        tok = _label_token(label).search(m.group(2))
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
        except TypeError, ValueError:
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
    except TypeError, ValueError:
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


def stale_parents(change: dict) -> list[int]:
    """The parents this change sits on an outdated patchset of: Gerrit refuses to submit
    it until it is rebased, although `submittable` and `mergeable` both say yes."""
    return [d["number"] for d in change.get("dependsOn", []) if d.get("isCurrentPatchSet") is False]


def cur_ps(change: dict) -> int | None:
    try:
        return int(change.get("currentPatchSet", {}).get("number"))
    except TypeError, ValueError:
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
    cur, tps = cur_ps(change), gated_trigger_ps(change)
    return tps is not None and (cur is None or tps == cur)


GOGOOTTER_ASK = "@gogootter"
# the arch-watch otter workflow (~/otter-workflows/lib/arch_watch.py) reviews any open
# master change on your own top-level comment carrying this, and ignores asks older
# than a day
ARCH_WATCH_ASK = "@arch-watch"
ARCH_WATCH_WINDOW = 24 * 3600
_ARCH_WATCH_SEEN: dict = {"at": 0.0, "mtime": None, "ledger": {}}
# gogootter-mine's own rule (~/otter-workflows/lib/gogootter.py): it answers under the
# owner's login with one of these, and drops an ask left unanswered for two hours
GOGOOTTER_ANSWERS = ("gogootter has pushed", "gogootter looked at")
GOGOOTTER_WINDOW = 2 * 3600


def latest_ask(change: dict, token: str, by: str | None) -> tuple[float, str] | None:
    """(time, instructions) of the latest change message carrying @token that @by posted
    on the current patchset, or None: what an otter workflow was asked to do."""
    if not by:
        return None
    cur = cur_ps(change)
    found = None
    for c in change.get("comments", []):
        msg = c.get("message", "")
        at = msg.lower().find(token)
        mp = re.match(r"Patch Set (\d+):", msg)
        if c.get("reviewer", {}).get("username") != by or at < 0 or not mp:
            continue
        ts = float(c.get("timestamp", 0))
        if int(mp.group(1)) == cur and (found is None or ts >= found[0]):
            found = (ts, " ".join(msg[at + len(token) :].split()))
    return found


def gogootter_ask(change: dict, now: float | None = None) -> str | None:
    """`"pending"` if the owner's own `@gogootter` sits unanswered on the current
    patchset, `"stale"` once it is older than gogootter's window (it won't run any
    more), else None. Read from the change messages the ssh query already returns."""
    ask = latest_ask(change, GOGOOTTER_ASK, change.get("owner", {}).get("username"))
    if ask is None:
        return None
    cur = cur_ps(change)
    answers = [
        float(c.get("timestamp", 0))
        for c in change.get("comments", [])
        if any(a in c.get("message", "") for a in GOGOOTTER_ANSWERS)
        and (mp := re.match(r"Patch Set (\d+):", c.get("message", "")))
        and int(mp.group(1)) == cur
    ]
    if answers and max(answers) >= ask[0]:
        return None
    # no timestamp (sample data): nothing to age it by
    if ask[0] and (now or time.time()) - ask[0] > GOGOOTTER_WINDOW:
        return "stale"
    return "pending"


def arch_watch_ledger() -> dict:
    """arch-watch's ledger, re-read when it changed (a stat every few seconds at most,
    so a table rebuild can ask once per row); {} where arch-watch isn't installed."""
    seen = _ARCH_WATCH_SEEN
    now = time.time()
    if now - seen["at"] < 5:
        return seen["ledger"]
    seen["at"] = now
    try:
        path = Path(ARCH_WATCH_LEDGER)
        mtime = path.stat().st_mtime
        if mtime != seen["mtime"]:
            ledger = json.loads(path.read_text())
            seen["ledger"], seen["mtime"] = ledger if isinstance(ledger, dict) else {}, mtime
    except OSError, ValueError:
        seen["ledger"], seen["mtime"] = {}, None
    return seen["ledger"]


def arch_watch_ask(
    change: dict, me: str | None, ledger: dict, now: float | None = None
) -> str | None:
    """`"pending"` while your latest `@arch-watch` on the current patchset waits for
    arch-watch (not taken yet, or taken and its review still open), `"stale"` once an
    untaken ask is older than arch-watch's window, else None. Unlike gogootter it posts
    no answer on the change: its ledger says what it took (`asks`: change → the ask's
    time) and what is still open (`requests`)."""
    ask = latest_ask(change, ARCH_WATCH_ASK, me)
    if ask is None:
        return None
    num = str(change.get("number"))
    taken, requests = ledger.get("asks"), ledger.get("requests")
    try:
        taken_at = float(taken.get(num, -1)) if isinstance(taken, dict) else -1.0
    except TypeError, ValueError:  # an entry in a format we don't know: not taken
        taken_at = -1.0
    if taken_at >= ask[0]:
        return "pending" if isinstance(requests, dict) and num in requests else None
    # no timestamp (sample data): nothing to age it by
    if ask[0] and (now or time.time()) - ask[0] > ARCH_WATCH_WINDOW:
        return "stale"
    return "pending"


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
    cur, tps = cur_ps(change), gated_trigger_ps(change)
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


EXTRAS_OPTIONS = ("SUBMITTABLE", "SUBMIT_REQUIREMENTS", "DETAILED_ACCOUNTS", "DETAILED_LABELS")
EXTRAS_LIMIT = 200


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
        sets = await (await gerrit()).query_each(qs, options=EXTRAS_OPTIONS, limit=EXTRAS_LIMIT)
    except Exception:
        return {}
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
        data = await (await gerrit()).query(query, options=EXTRAS_OPTIONS, limit=EXTRAS_LIMIT)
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


def revisions(changes: list[dict]) -> dict[int, str]:
    """{number: current revision} — the probe-cache key for mergeability."""
    return {
        c["number"]: (c.get("currentPatchSet") or {}).get("revision", "")
        for c in changes
        if c.get("number") is not None
    }


def stamps(changes: list[dict]) -> dict[int, str]:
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
        ex["werk_outdated"] = prev.get("werk_outdated")
        open_threads = bool(ex.get("unres"))
        ex["reply"] = open_threads and prev.get("reply", False)
        ex["unres_mine"] = prev.get("unres_mine", 0) if open_threads else 0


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
        by_file = await (await gerrit()).comments(n)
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
        return n, not await (await gerrit()).mergeable(n)
    except Exception:
        return n, None


_WERK_SUBJECT = re.compile(r"(\d{5})\b")  # a werk commit starts with its bare werk id
_WERK_VERSION = re.compile(r"^version\s*\|\s*(\S+)", re.MULTILINE)
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:([bp])(\d+))?$")


def werk_id(change: dict) -> str | None:
    """The werk id a change's subject starts with (`22809 FIX …`), else None — the
    convention that ties a commit to its `.werks/<id>.md`."""
    found = _WERK_SUBJECT.match(change.get("subject") or "")
    return found.group(1) if found else None


def werk_file_version(text: str) -> str | None:
    """The `version` a werk file names (its `version | 2.4.0p39` table row)."""
    found = _WERK_VERSION.search(text)
    return found.group(1) if found else None


def version_key(version: str) -> tuple[int, int, int, int, int] | None:
    """A sortable key for a Checkmk version: betas before the release, the release
    before its patch releases. None for anything else (daily builds, typos)."""
    found = _VERSION.match(version)
    if not found:
        return None
    major, minor, sub, kind, num = found.groups()
    rank = {"b": 0, None: 1, "p": 2}[kind]
    return int(major), int(minor), int(sub), rank, int(num or 0)


def werk_outdated(werk_version: str | None, branch_version: str | None) -> bool:
    """A werk names a version older than its branch is at now — it was released
    meanwhile, so the werk has to move to the branch's current version."""
    werk, branch = version_key(werk_version or ""), version_key(branch_version or "")
    return werk is not None and branch is not None and werk < branch


async def probe_werk(change: dict) -> tuple[int, str | None]:
    """(n, the version its werk file names at the current patchset) — "" when the
    change carries no such werk file, None when the probe failed (ask again later)."""
    n, wid = change["number"], werk_id(change)
    rev = (change.get("currentPatchSet") or {}).get("revision", "")
    if not wid or not rev:
        return n, ""
    try:
        text = await (await gerrit()).commit_file_content(
            f".werks/{wid}.md", change.get("project") or remote().project, rev
        )
    except FileNotFoundError:
        return n, ""
    except Exception:
        return n, None
    return n, werk_file_version(text) or ""


def gerrit_url(num: int, project: str | None = None) -> str:
    """The change's web page; pass the change's own project, gmine lists other
    repositories' changes too."""
    return remote().change_url(num, project)


def changed_files(change: dict) -> list[dict]:
    return [
        f for f in change.get("currentPatchSet", {}).get("files", []) if f["file"] != "/COMMIT_MSG"
    ]


async def rest_file_list(num: int, target: int, base: int | None = None) -> list[str]:
    """Changed file paths for revision <target> (optionally vs patchset <base>)."""
    data = await (await gerrit()).files(num, revision=target, base=base)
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
        data = await (await gerrit()).query(q, limit=200)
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
        and same_work(ch, c, pool)
        and branch_rank(c.get("branch") or "") < mine
    ]


SANDBOX_TOPIC = re.compile(r"^sandbox/(?P<user>[^/]+)/(?P<base>[^/]+)/(?P<slug>.+)$")


def topic_key(ch: dict) -> tuple | None:
    """`(user, slug)` of a `gw` sandbox topic — the task, with the edition dropped."""
    m = SANDBOX_TOPIC.match(ch.get("topic") or "")
    return (m["user"], m["slug"]) if m else None


def same_work(a: dict, b: dict, pool: Sequence[dict] = ()) -> bool:
    """Whether two changes are the same fix on different branches.

    The Change-Id is the exact tie: `werk cherry-pick` keeps the commit message, so a
    clean pick carries the original's. A pick that had to be ADAPTED does not — rewriting
    it for the older edition means a new commit and a new Change-Id ("Smaller than on
    master: 2.5.0 has neither the services page nor the teleported header widgets"), and
    on that evidence alone gmine cannot tell it from work invented on 2.5.0.

    `gw` names the branch `sandbox/<user>/<base>/<slug>` and `git gpr` pushes that as the
    topic, so the slug names the task and the base names the edition. But the topic is
    TASK-level: every change of a backported chain, and every abandoned earlier attempt,
    shares it — tying on it alone gave each master change of a two-change chain ↴ for
    the whole 2.5.0/2.4.0 topic (#157456: ↴6 for one real pick). So the topic tie also
    needs the same subject, which an adapted pick keeps, and it only pairs changes the
    Change-Id leaves unpaired: a change that has a live (not abandoned) Change-Id relative
    on the other's branch in `pool` already has its counterpart there. An abandoned change
    never ties by topic — it is a dropped attempt, and its abandoned Change-Id relatives
    would otherwise pair it with every live change of the task. Both halves are in the
    list query.
    """
    if a.get("id") and a.get("id") == b.get("id"):
        return True
    if "ABANDONED" in (a.get("status"), b.get("status")):
        return False
    ka = topic_key(a)
    if ka is None or ka != topic_key(b) or a.get("subject") != b.get("subject"):
        return False
    return not _picked_on(a, b.get("branch"), pool) and not _picked_on(b, a.get("branch"), pool)


def _picked_on(ch: dict, branch: str | None, pool: Sequence[dict]) -> bool:
    """Whether `ch` has a relative by Change-Id on `branch` among `pool` that is not
    abandoned."""
    cid = ch.get("id")
    return bool(cid) and any(
        c.get("id") == cid
        and c.get("number") != ch.get("number")
        and c.get("branch") == branch
        and c.get("status") != "ABANDONED"
        for c in pool
    )


def family_origin(ch: dict, pool: list[dict]) -> dict | None:
    """The change `ch` was cherry-picked from, looked up in `pool` (every loaded row):
    the same work (see same_work) on the highest branch above this one. None when no
    relative is loaded, which is when following the link costs a query."""
    mine = branch_rank(ch.get("branch") or "")
    kin = [
        c
        for c in pool
        if c.get("number") != ch.get("number")
        and same_work(ch, c, pool)
        and branch_rank(c.get("branch") or "") > mine
    ]
    return max(kin, key=lambda c: branch_rank(c.get("branch") or ""), default=None)


def my_label_vote(change: dict, me: str | None, label: str) -> int:
    """Your own vote on `label` on the current patchset, 0 if you haven't voted."""
    for a in change.get("currentPatchSet", {}).get("approvals", []):
        if a.get("type") == label and (a.get("by") or {}).get("username") == me:
            try:
                return int(a.get("value", 0))
            except TypeError, ValueError:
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


# ── 🚀 submit when submittable ───────────────────────────────────────────────
# Everything an auto-submit decides on is read from the rows and extras a reload
# already carries, so an armed 🚀 costs no request until it fires.

# Patchset kinds that change no code. Any other kind (REWORK) disarms the 🚀 instead
# of getting a re-vote, unless revote_rework is set: nobody has reviewed that code.
QUIET_PS_KINDS = frozenset(
    {
        "TRIVIAL_REBASE",
        "TRIVIAL_REBASE_WITH_MESSAGE_UPDATE",
        "MERGE_FIRST_PARENT_UPDATE",
        "NO_CODE_CHANGE",
        "NO_CHANGE",
    }
)


def picks_of(ch: dict, pool: Iterable[dict], me: str | None) -> list[dict]:
    """Your open cherry-picks of `ch`: same Change-Id on a lower branch. Change-Id only,
    for the reason pending_backport_votes gives — a 🚀 votes and merges on this."""
    cid, rank = ch.get("id"), branch_rank(ch.get("branch") or "")
    if not cid or not me:
        return []
    return [
        c
        for c in pool
        if c.get("id") == cid
        and c.get("number") != ch.get("number")
        and c.get("status") in (None, "NEW")
        and (c.get("owner") or {}).get("username") == me
        and branch_rank(c.get("branch") or "") < rank
    ]


def revotes_due(ch: dict, me: str | None) -> dict[str, int]:
    """The carried-review votes (BACKPORT_VOTE_LABELS) an earlier patchset had and the
    current one lost: {label: value}. Anyone's earlier vote counts — yours re-cast on
    the previous patchset included, which is what carries them across a series of
    babysitter rebases. A label with a negative vote on the current patchset, or a
    reviewer whose latest vote on an older one is negative, is left alone: casting
    over someone's objection is not carrying a review, and Gerrit does not copy a -1
    onto a new patchset."""
    if not me:
        return {}
    due = {}
    for label, want in BACKPORT_VOTE_LABELS.items():
        if tally(ch, label) >= want or tally(ch, label) < 0:
            continue
        stale = stale_votes(ch, label).values()
        if any(v < 0 for v, _ps in stale):
            continue
        if any(v >= want for v, _ps in stale):
            due[label] = want
    return due


def _negative_votes(ch: dict) -> list[str]:
    out = []
    for a in ch.get("currentPatchSet", {}).get("approvals", []):
        by = (a.get("by") or {}).get("username")
        try:
            val = int(a.get("value", 0))
        except TypeError, ValueError:
            continue
        if val < 0 and by != CI_BOT and by not in REVIEW_BOTS:
            out.append(f"{a.get('type')} {val:+d} by {(a.get('by') or {}).get('name') or by}")
    return out


def submit_blockers(
    ch: dict, ex: dict, me: str | None, locked: set[str], probed: str | None
) -> list[str]:
    """Why this one change is not ready to go in unattended — [] when it is.

    `ex` is its extras, `probed` the `lastUpdated` stamp the reply probe classified its
    threads at (None: never). The chain-level gates (every ancestor loaded, a pick's
    original merged, the gate-12 second look) are the caller's: they need the pool."""
    n = ch.get("number")
    why: list[str] = []
    if not me or (ch.get("owner") or {}).get("username") != me:
        why.append(f"#{n} is not yours")
    if ch.get("wip") or ex.get("state") == "WIP":
        why.append(f"#{n} is WIP")
    if not (ex.get("state") == "ready" or ex.get("needs_mcv")):
        why.append(f"#{n} not submittable")
    why += [f"#{n} {v}" for v in _negative_votes(ch)]
    unres = int(ex.get("unres") or 0)
    if unres:
        if probed is None or probed != str(ch.get("lastUpdated", "")):
            why.append(f"#{n} comment check pending")
        elif left := unres - min(int(ex.get("unres_mine") or 0), unres):
            why.append(f"#{n} {left} unresolved")  # the ones you had the last word in don't count
    if ex.get("drafts"):
        why.append(f"#{n} has your unpublished drafts")
    if ex.get("conflict"):
        why.append(f"#{n} merge conflict")
    if branch_locked(ch, locked):
        why.append(f"#{n} branch {ch.get('branch')} is frozen")
    jobs = ci_jobs(ch)
    if any(j["state"] == "run" for j in jobs.values()):
        why.append(f"#{n} CI running")
    elif bad := [j for j, i in jobs.items() if i["state"] == "fail"]:
        why.append(f"#{n} CI failed ({', '.join(bad)})")
    for d in ch.get("dependsOn") or ():
        if d.get("isCurrentPatchSet") is False:
            why.append(f"#{n} not on #{d.get('number')}'s current patchset")
    return why


def human_reviewers(change: dict, ccs: Iterable[str] = ()) -> list[dict]:
    """The people actually on the hook to review: everyone on the change except its own
    owner, the CI bot, the review bots, and the CCs — a CC is kept informed, it does not
    vote, and a review bot (reviewmk) adds itself to every change, so it staffs none."""
    owner_u = change.get("owner", {}).get("username")
    out = []
    for r in change.get("allReviewers", []):
        key = r.get("username") or r.get("name")
        if not key or key in (owner_u, CI_BOT) or key in REVIEW_BOTS:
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


def rebase_chain_order(anchor: int, by_num: dict[int, dict]) -> list[tuple[int, int | None]]:
    """The open chain `anchor` belongs to, parents first, as (change, parent) pairs.

    The walk climbs `dependsOn` to the bottom-most open change, then descends
    breadth-first to every loaded change whose current patchset depends on the parent
    (on any of its patchsets), so every change comes after the parent it is rebased
    onto — forks included. The children come from the children's own `dependsOn`, not
    from the parent's `neededBy`: Gerrit lists only children of the parent's *current*
    patchset there, so a child left on an older one — exactly the chain that needs a
    rebase — was missing, and the chain ended at its parent. Stays within the loaded
    set, and stops at merged or abandoned changes.

    The bottom change's parent is None (it goes onto the branch head) only when all
    its `dependsOn` are loaded; otherwise it is an unloaded one, whose status is
    unknown, so the bottom is rebased onto it and its dependency is never dropped."""

    def is_open(n: int) -> bool:
        return n in by_num and by_num[n].get("status") not in ("MERGED", "ABANDONED")

    if not is_open(anchor):
        return []
    root, seen = anchor, {anchor}
    while True:
        deps = by_num[root].get("dependsOn") or ()
        up = next(
            (d["number"] for d in deps if is_open(d["number"]) and d["number"] not in seen), None
        )
        if up is None:
            break
        root = up
        seen.add(root)
    unloaded = (
        d["number"] for d in by_num[root].get("dependsOn") or () if d["number"] not in by_num
    )
    order: list[tuple[int, int | None]] = [(root, next(unloaded, None))]
    children: dict[int, list[int]] = {}
    for n, change in by_num.items():
        for d in change.get("dependsOn") or ():
            children.setdefault(d["number"], []).append(n)
    done = {root}
    i = 0
    while i < len(order):
        parent = order[i][0]
        i += 1
        for child in sorted(children.get(parent, ())):
            if child in done or not is_open(child):
                continue
            order.append((child, parent))
            done.add(child)
    return order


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

        return copy.deepcopy(FAKE_COMMENTS)
    out: dict[str, list] = {}
    try:
        for path, items in (await (await gerrit()).comments(num)).items():
            out.setdefault(path, []).extend({**c, "is_draft": False} for c in items)
    except Exception:
        pass
    if not drafts:
        return out
    try:
        for path, items in (await (await gerrit()).drafts(num)).items():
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


# --------------------------------------------------------------------------- widgets


def ell(s: str, n: int = 10) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"
