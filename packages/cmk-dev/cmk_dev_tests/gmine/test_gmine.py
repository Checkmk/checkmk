# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="arg-type"
# mypy: disable-error-code="attr-defined"
# mypy: disable-error-code="comparison-overlap"
# mypy: disable-error-code="dict-item"
# mypy: disable-error-code="explicit-override"
# mypy: disable-error-code="func-returns-value"
# mypy: disable-error-code="index"
# mypy: disable-error-code="misc"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="no-untyped-call"
# mypy: disable-error-code="no-untyped-def"
# mypy: disable-error-code="operator"
# mypy: disable-error-code="redundant-expr"
# mypy: disable-error-code="type-arg"
# mypy: disable-error-code="unreachable"
# mypy: disable-error-code="unused-awaitable"
# mypy: disable-error-code="var-annotated"

"""Tests for gmine — run with `bazel test //packages/cmk-dev:gmine_unit`.

Pure-function tests need no app; interaction tests drive the real TUI headlessly via
Textual's run_test pilot under GMINE_FAKE=1 (built-in sample data, no network).
Each interaction test owns its own event loop via asyncio.run (no async plugin needed).
"""

import asyncio
import base64
import copy
import inspect
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import types
import urllib.parse
from collections.abc import Iterator

os.environ["GMINE_FAKE"] = "1"
# Never the user's config either: it is read at import (a key_preset would change every
# binding the tests press), and the icon is written next to it.
import tempfile

os.environ["GMINE_CONFIG"] = os.path.join(tempfile.mkdtemp(prefix="gmine-test-cfg-"), "gmine.toml")

import gmine
import pytest
from cmk_dev_lib.gerrit.client import CodeOwner, GerritClient
from gmine import (
    _absences as absences,
)
from gmine import (
    _app as app,
)
from gmine import (
    _changes as changes,
)
from gmine import (
    _cli as cli,
)
from gmine import (
    _config as config,
)
from gmine import (
    _configure as configure_module,
)
from gmine import (
    _desktop as desktop,
)
from gmine import (
    _diff as diff,
)
from gmine import (
    _jira as jira,
)
from gmine import (
    _net as net,
)
from gmine import (
    _netlog as netlog,
)
from gmine import (
    _render as render,
)
from gmine import (
    _sample as sample,
)
from gmine import (
    _screens as screens,
)
from gmine import (
    _state as state,
)
from gmine import (
    _widgets as widgets,
)
from gmine import (
    _workspaces as workspaces_mod,
)
from rich.text import Text
from textual.color import Color
from textual.style import Style as TStyle


class _Gmine:
    """gmine as one namespace, the way the tests see it: reading `gm.X` finds X in the
    module that defines it, and setting it (monkeypatch.setattr included) rebinds X in
    every gmine module that binds it — each one imported its own reference, and the
    code reads its module's."""

    # no __dict__: pytest's monkeypatch (since 9.2) would take the old value from it, find
    # nothing and undo with a delattr
    __slots__ = ()

    MODULES = (config, netlog, sample, absences, net, changes, state, desktop, jira, diff,
               render, widgets, workspaces_mod, screens, app, configure_module, cli)  # fmt: skip

    def __getattr__(self, name):
        if name.startswith("__"):  # __dict__ would be the package's
            raise AttributeError(name)
        for module in self.MODULES:
            if name in vars(module):
                return vars(module)[name]
        return getattr(gmine, name)

    def __setattr__(self, name, value):
        bound = [m for m in self.MODULES if name in vars(m)]
        if not bound:
            raise AttributeError(f"no gmine module binds {name}")
        # only for one object under one name: a module with its own thing under that name
        # would be overwritten everywhere, and undo would restore the wrong value
        assert len({id(vars(m)[name]) for m in bound}) == 1, f"{name} differs between modules"
        for module in bound:
            setattr(module, name, value)


gm = _Gmine()

# Isolation: never touch the user's real ~/.cache/gmine state. Redirect every writable
# state file to a temp dir and start from a clean triage — otherwise the suite (and the
# pre-commit hook) would overwrite the user's snoozes/pins/cache.
import tempfile  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="gmine-test-")
for _name in (
    "CACHE_FILE",
    "CRASH_LOG",
    "SEARCH_HIST",
    "TRIAGE_FILE",
    "FOCUS_FILE",
    "NET_LOG",
    "VACATION_CACHE",
    "LAYOUT_FILE",
    "WATCH_FILE",
    "EVENTS_FILE",
    "DND_FILE",
    "ARCH_WATCH_LEDGER",
    "OTTER_GATES",
    "OTTER_LOCKS",
    "OTTER_MARKS",
    "WORKSPACE_FILE",
    "WORKSPACE_STATE_DIR",
    "WORKSPACE_SETTINGS",
    "WORKSPACE_TERMINAL_LOG",
):
    setattr(gm, _name, os.path.join(_TMP, os.path.basename(getattr(gm, _name))))
# loaded from the real cache at import, like the watches below
gm.ASSIGNED.clear()
gm.LIVE.clear()
gm.TRIAGE = {"pinned": set(), "snoozed": {}}
# The Gerrit connection is fixed too: main() finds it from the origin remote of
# $CMK_REPO (~/git/checkmk), which exists on a developer box but not in CI — the tests
# must not depend on the machine they run on.
_TEST_REMOTE = gm.GerritRemote(user="test.user", host="review.lan.tribe29.com", port=29418,
                                project="check_mk")  # fmt: skip
gm.NET.remote = _TEST_REMOTE
# Nor the user's real keyring: with no feed configured gmine asks it for the one
# --configure stored, and a test would then fetch the real absence feed.
gm.lookup_secret = lambda name: None
# The watch/event/do-not-notify state was loaded from the REAL cache at import (above),
# before those three paths were redirected — so clear it too, or a watch the user has
# armed for real would show up in the tests and, worse, be saved back over.
gm.WATCHES = []
gm.EVENT_LOG.clear()
gm.DND_UNTIL = None
gm._ALERTS = set()
gm.LAYOUT = {}  # never let a width the user dragged size the test app's panes
# gmine imports the user's real config, so [[routes]] and cdp_port are live at import.
# Left alone, a route test would drive the actual browser (it did — route_open found
# the running Chrome over CDP and navigated a real app window). Neutralise all three;
# tests that exercise routing set them explicitly via monkeypatch.
gm.ROUTES = []
gm.CDP_PORT = 0
gm.ROUTER_SOCK = os.path.join(_TMP, "route.sock")
# ChoiceScreen ignores input for its first second so a keystroke meant for the list
# cannot answer a Jira move. Tests that aren't about that would just sleep through it;
# they wait for `_armed` instead (helper below), which a 0 s timer grants on the next
# tick. test_the_jira_modal_ignores_input_until_it_is_armed puts the real value back.
gm.ChoiceScreen.ARM_AFTER = 0


# --------------------------------------------------------------------------- helpers
def _as_coro(fake):
    """A coroutine function around a plain fake: the function it replaces is async."""
    import inspect

    async def call(*a, **k):
        result = fake(*a, **k)
        return await result if inspect.isawaitable(result) else result

    return call


class _PathGerrit(GerritClient):
    """A GerritClient whose requests go to path fakes instead of the network: get(path),
    post(path, body), put(path, body), delete(path), with the path as the REST API spells
    it after /a/ (query included), so a test asserts on the endpoint a typed call used."""

    def __init__(self, **fakes):
        super().__init__("https://gerrit.example.com", "u", "t")
        self.fakes = fakes

    async def _call(self, verb, request, params=None, *body):
        path = request.removeprefix("a/")
        if query := self._query_pairs(params):
            sep = "&" if "?" in path else "?"
            path += sep + "&".join(f"{k}={urllib.parse.quote(v, safe=':/@')}" for k, v in query)
        if (fake := self.fakes.get(verb)) is None:
            raise AssertionError(f"unexpected {verb.upper()} {path}")
        answer = fake(path, *body)
        return await answer if inspect.isawaitable(answer) else answer

    async def get(self, request, params=None):
        return await self._call("get", request, params)

    async def post(self, request, params=None, body=None):
        return await self._call("post", request, params, body or {})

    async def put(self, request, body=None):
        return await self._call("put", request, None, body)

    async def delete(self, request):
        await self._call("delete", request)


def _fake_gerrit(monkeypatch, **fakes):
    """Answer this test's Gerrit requests with @fakes (see _PathGerrit), on top of any
    the test installed before."""
    if isinstance(gm.NET._gerrit, _PathGerrit):
        gm.NET._gerrit.fakes.update(fakes)
    else:
        monkeypatch.setattr(gm.NET, "_gerrit", _PathGerrit(**fakes))


def run(coro_fn):
    """Run an async test body that takes the pilot, against the real app.

    The body is followed by a wait on the app's own workers. Without it a reload worker
    outlives its test and keeps running against module-global state — `_auto_snooze_plus2`
    writes into TRIAGE — so it could land in the MIDDLE of the next test, after that
    test's own `wait_for_complete()` had already returned. Waiting per-app is what makes
    the order tests run in stop deciding their outcome; a test's own wait cannot, because
    the offending worker belongs to a previous app instance.
    """

    async def main():
        app = gm.GmineApp()
        async with app.run_test(size=(200, 50)) as pilot:
            await pilot.pause()
            await pilot.pause()
            try:
                await coro_fn(app, pilot)
            finally:
                try:
                    await app.workers.wait_for_complete()
                except Exception:
                    pass

    asyncio.run(main())


@pytest.fixture(autouse=True)
def _fresh_clients(monkeypatch):
    # an aiohttp session belongs to the event loop it was made on, and every test
    # (and every pilot app) runs its own
    monkeypatch.setattr(gm, "NET", gm.Net(_TEST_REMOTE))


@pytest.fixture(autouse=True)
def _reset_shared_module_state():
    """Put the process-global mutables back between tests.

    `run()` does not wait for the app's reload worker, so a test can finish while its
    worker is still going — and `_auto_snooze_plus2` writes straight into TRIAGE. When
    that landed after monkeypatch had already restored TRIAGE, the write hit the real
    dict and left the *next* test's change snoozed, which sends it down a different
    code path entirely. That made whole-suite outcomes depend on which tests happened
    to share an xdist worker: the pair (test_snoozing_a_chain_member_dashes_what_is_left,
    test_targeted_refresh_keeps_my_own_unresolved_threads_mine) failed together and
    passed apart, on unmodified code.
    """
    yield
    TRIAGE = gm.TRIAGE
    TRIAGE.get("snoozed", {}).clear()
    TRIAGE.get("pinned", set()).clear()
    TRIAGE.get("auto", {}).clear()
    gm.ChangeTable.show_snoozed = False


async def armed_choice(pilot, app):
    """Wait for the ChoiceScreen to be up AND past its input deadzone."""
    return await wait_until(
        pilot, lambda: isinstance(app.screen, gm.ChoiceScreen) and app.screen._armed
    )


async def wait_until(pilot, cond, tries=200):
    """Pause until cond() holds. Fixed pause counts are a coin flip for anything that
    crosses a worker thread — under `pytest -n auto` the machine is busy enough that a
    push_screen scheduled from a thread lands later than a handful of pauses.

    Pauses alone only yield the event loop, and a *starved* worker thread can sit
    through hundreds of them in a few ms of wall-clock — which is how a full parallel
    run failed waits that pass on their own. So after the first few tries the wait also
    sleeps, buying the thread real time. Costs nothing when cond() is already true."""
    for i in range(tries):
        if cond():
            return True
        await pilot.pause()
        if i >= 10:
            await asyncio.sleep(0.01)
    return cond()


async def open_change(app, pilot, num=138557):
    t = app.query_one("#tbl-mine", gm.ChangeTable)
    t.focus()
    for r in range(t.row_count):
        t.move_cursor(row=r)
        await pilot.pause()
        if t.current_change()["number"] == num:
            break
    await pilot.press("d")
    for _ in range(8):
        await pilot.pause()
    return app.screen


def col(table, label):
    return next(k for k, c in table.columns.items() if str(c.label).strip() == label)


# --------------------------------------------------------------------------- pure helpers
@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://review.lan.tribe29.com/c/check_mk/+/141700", 141700),
        ("https://review.lan.tribe29.com/c/check_mk/+/141700/3/cmk/x.py", 141700),
        ("https://review.lan.tribe29.com/141700", 141700),
        ("https://review.lan.tribe29.com/c/141700", 141700),
        ("https://example.com/nope", None),
    ],
)
def test_change_id_from_url(url, expected):
    assert gm._change_id_from_url(url) == expected


def test_age_cell_units_and_colour():
    now = int(time.time())
    assert gm.age_cell({"lastUpdated": now - 90 * 60}).plain == "1h"
    assert gm.age_cell({"lastUpdated": now - 5 * 60}).plain == "5m"
    assert gm.age_cell({"lastUpdated": now - 2 * 86400}).plain == "2d"
    assert "dim" in str(gm.age_cell({"lastUpdated": now - 3600}).style)
    assert str(gm.age_cell({"lastUpdated": now - 5 * 86400}).style) == "yellow"
    assert str(gm.age_cell({"lastUpdated": now - 9 * 86400}).style) == "red"
    assert gm.age_cell({}).plain == ""


def test_word_ranges_token_level():
    da, db = gm.word_ranges("a = compute(red, 42)", "a = compute(blue, 42)")
    a, b = "a = compute(red, 42)", "a = compute(blue, 42)"
    assert [a[s:e] for s, e in da] == ["red"]
    assert [b[s:e] for s, e in db] == ["blue"]
    # too dissimilar -> no emphasis (full rewrite)
    assert gm.word_ranges("totally different", "x = 1") == ([], [])


def test_commit_md_links_and_hardbreaks():
    out = gm.commit_md_source("19978 thing\n\nbody\n\nSUP-29437\nChange-Id: I1")
    assert "werk/19978" in out  # leading werk id linked
    assert "browse/SUP-29437" in out  # jira ticket linked
    assert out.split("\n")[0].endswith("  ")  # hard break (trailing 2 spaces)
    # a mid-message number is NOT treated as a werk id
    assert gm.commit_md_source("fix 12345 thing").count("werk/") == 0


def test_crash_group_trailer_links_only_the_id():
    msg = "fix thing\n\nCrash-Group-ID: 4644\nChange-Id: I1"
    out = gm.commit_md_source(msg)
    # only the id is the link — the trailer key stays plain text
    assert f"Crash-Group-ID: [4644]({gm.CRASH}4644)" in out
    assert "[Crash-Group-ID" not in out
    # same split in the Text-based linkify: the id carries the @click, the key does not
    t = gm.linkify("Crash-Group-ID: 4644")
    linked = [t.plain[sp.start : sp.end] for sp in t.spans if (sp.style.meta or {}).get("@click")]
    assert linked == ["4644"]
    assert f"{gm.CRASH}4644" in str(t.spans[0].style.meta["@click"])
    # a crash id must not be mistaken for a werk id, and vice versa
    assert "werk/" not in out


def test_clickable_markdown_links_get_click_action():
    # full markdown rendering is kept, but link segments also carry a Textual @click
    # action (so they're clickable under the app's mouse capture, not just OSC-8)
    from rich.console import Console

    cm = gm.ClickableMarkdown(gm.commit_md_source("19978 thing\n\nSUP-29437\nChange-Id: I1"))
    console = Console(width=80)
    actions = []
    for seg in cm.__rich_console__(console, console.options):
        st = seg.style
        meta = getattr(st, "meta", None) if st is not None else None
        if meta and meta.get("@click"):
            actions.append(meta["@click"])
    blob = " ".join(actions)
    assert "open_url" in blob and "werk/19978" in blob and "browse/SUP-29437" in blob


def test_mention_md_wraps_only_mentions():
    assert gm.mention_md("lgtm @logan.connolly@example.com") == "lgtm `@logan.connolly@example.com`"


def test_linkify_md_wraps_bare_urls_only():
    # bare URLs get wrapped in <…> (CommonMark autolink) so Markdown renders them clickable
    assert (
        gm.linkify_md("see https://crash.checkmk.com/g/42")
        == "see <https://crash.checkmk.com/g/42>"
    )
    # trailing sentence punctuation stays outside the link
    assert gm.linkify_md("done: https://x.io/p.") == "done: <https://x.io/p>."
    # a closing paren in prose isn't swallowed into the URL
    assert gm.linkify_md("(ref https://x.io/p)") == "(ref <https://x.io/p>)"
    # already-linked / autolinked / code-span URLs are left untouched (no double-wrap)
    assert gm.linkify_md("[t](https://x.io/p)") == "[t](https://x.io/p)"
    assert gm.linkify_md("<https://x.io/p>") == "<https://x.io/p>"
    assert gm.linkify_md("use `curl https://x.io/p`") == "use `curl https://x.io/p`"
    assert gm.mention_md("mail noreply@example.com") == "mail noreply@example.com"  # not a mention


def test_thread_unresolved():
    assert gm.thread_unresolved([{"unresolved": True}]) is True
    assert gm.thread_unresolved([{"unresolved": True}, {"unresolved": False}]) is False
    assert gm.thread_unresolved([]) is False


def test_order_chains_connects_in_view_members():
    # 3 stacked changes all present -> head/middle/base connectors, head-first order.
    changes = [
        {"number": 1, "dependsOn": [{"number": 2}]},
        {"number": 2, "dependsOn": [{"number": 3}]},
        {"number": 3},
    ]
    ordered = gm.order_chains(changes)
    assert [c["number"] for c in ordered] == [1, 2, 3]
    assert [c["_chain"] for c in ordered] == ["┌", "│", "└"]


def test_order_chains_standalone_change_has_no_connector():
    ordered = gm.order_chains([{"number": 7}])
    assert ordered[0]["_chain"] == " "


def test_order_chains_marks_a_fork_sibling():
    # Two changes on ONE base is a fork. The old walk went tip-by-tip claiming nodes into
    # a shared `seen` set, so the first tip took the base and the second rendered as a
    # lone standalone dumped at the END of the list, detached from the base it sits on.
    # Now the whole chain is one contiguous block and the sibling gets ├.
    changes = [
        {"number": 1},  # base
        {"number": 2, "dependsOn": [{"number": 1}]},  # main line, deeper
        {"number": 4, "dependsOn": [{"number": 2}]},
        {"number": 3, "dependsOn": [{"number": 1}]},  # forks off the base
    ]
    ordered = gm.order_chains(changes)
    assert [c["number"] for c in ordered] == [4, 2, 3, 1]
    assert [c["_chain"] for c in ordered] == ["┌", "│", "├", "└"]
    # and it is ONE block, so nothing can drift away from its base
    assert [[c["number"] for c in b] for b in gm.chain_blocks(ordered)] == [[4, 2, 3, 1]]


def test_order_chains_is_independent_of_input_order():
    # THE regression test for "the overview looks weird, data mixed up in the commits".
    # Gerrit returns changes newest-updated-first, so the input order shifts on every CI
    # vote, comment or rebase. The rendering must not: it used to flip between two
    # completely different layouts for this one fixed topology.
    import itertools

    topo = {1: (), 2: (1,), 3: (1,), 4: (2,)}  # 1 <- 2 <- 4 , 1 <- 3
    seen = set()
    for perm in itertools.permutations(topo):
        changes = [{"number": n, "dependsOn": [{"number": d} for d in topo[n]]} for n in perm]
        ordered = gm.order_chains(changes)
        seen.add(tuple((c["_chain"], c["number"]) for c in ordered))
    assert len(seen) == 1, f"{len(seen)} layouts for one topology: {seen}"
    assert seen.pop() == (("┌", 4), ("│", 2), ("├", 3), ("└", 1))


def test_order_chains_keeps_blocks_in_newest_first_order():
    # blocks are laid out by their earliest member, so the list keeps Gerrit's
    # newest-first feel even though each block's internals are topology-only
    changes = [
        {"number": 50},  # newest, standalone
        {"number": 40, "dependsOn": [{"number": 30}]},  # a chain, older
        {"number": 30},
        {"number": 20},  # oldest, standalone
    ]
    assert [c["number"] for c in gm.order_chains(changes)] == [50, 40, 30, 20]


def _branch_cell(ch: dict, view: list[dict] | None = None) -> str:
    # the Branch column sits 3 from the right: … Repo | Branch | Topic | Subject
    t = gm.ChangeTable("q")
    t.changes = view if view is not None else [ch]
    return t._row(ch, {})[-3].plain


def test_branch_rank_orders_master_above_newer_above_older_releases():
    ranks = [gm.branch_rank(b) for b in ("master", "2.5.0", "2.4.0", "sandbox/bk/master/x")]
    assert ranks == sorted(ranks, reverse=True)


def test_topic_key_drops_the_edition_from_a_sandbox_topic():
    assert gm.topic_key({"topic": "sandbox/bk/master/crash-group-3805"}) == (
        "bk",
        "crash-group-3805",
    )
    assert gm.topic_key({"topic": "sandbox/bk/2.5.0/crash-group-3805"}) == (
        "bk",
        "crash-group-3805",
    )
    assert gm.topic_key({"topic": "some-other-topic"}) is None
    assert gm.topic_key({}) is None


def test_same_work_ties_an_adapted_pick_by_its_sandbox_topic():
    # a pick rewritten for the older edition is a new commit with a NEW Change-Id — the
    # real case: #155773 on master and #155774 on 2.5.0, same task branch, same subject,
    # Change-Ids Id66ca… and I6137…
    master = {
        "number": 155773,
        "branch": "master",
        "id": "Id66ca",
        "subject": "SaaS switcher in the page menu",
        "topic": "sandbox/benjaminknapp/master/saas-switcher-in-page-menu",
    }
    pick = {
        "number": 155774,
        "branch": "2.5.0",
        "id": "I6137",
        "subject": "SaaS switcher in the page menu",
        "topic": "sandbox/benjaminknapp/2.5.0/saas-switcher-in-page-menu",
    }
    assert gm.same_work(pick, master)
    assert gm.family_origin(pick, [master, pick])["number"] == 155773
    assert [c["number"] for c in gm.backports_in(master, [master, pick])] == [155774]


def test_same_work_keeps_unrelated_sandbox_tasks_apart():
    a = {"number": 1, "branch": "master", "id": "Ia", "topic": "sandbox/bk/master/task-one"}
    b = {"number": 2, "branch": "2.5.0", "id": "Ib", "topic": "sandbox/bk/2.5.0/task-two"}
    c = {"number": 3, "branch": "2.5.0", "id": "Ic", "topic": ""}
    assert not gm.same_work(a, b)
    assert not gm.same_work(a, c)


def test_backports_in_counts_only_the_real_picks_of_a_backported_chain():
    # the real case, #157456: a two-change chain on master, picked to 2.5.0 by Change-Id,
    # plus an earlier, abandoned attempt of the same task on every edition — all on one
    # sandbox topic. The topic tie used to pair 157456 with all six lower changes.
    def row(num: int, branch: str, cid: str, subject: str, status: str = "NEW") -> dict:
        topic = f"sandbox/benjaminknapp/{branch}/crash-group-4741"
        return {
            "number": num,
            "branch": branch,
            "id": cid,
            "subject": subject,
            "topic": topic,
            "status": status,
        }

    test, fix, old_fix = "Add xfail test", "22541 FIX survive", "22516 FIX skip"
    pool = [
        row(157456, "master", "I315", test),
        row(157457, "master", "I3cc", fix),
        row(157458, "2.5.0", "I315", test),
        row(157459, "2.5.0", "I3cc", fix),
        row(156947, "master", "I2f3", test, "ABANDONED"),
        row(157028, "2.5.0", "I2f3", test, "ABANDONED"),
        row(157038, "2.4.0", "I2f3", test, "ABANDONED"),
        row(156953, "master", "I895", old_fix, "ABANDONED"),
        row(157029, "2.5.0", "I895", old_fix, "ABANDONED"),
        row(157039, "2.4.0", "I895", old_fix, "ABANDONED"),
    ]
    by = {c["number"]: c for c in pool}
    assert [c["number"] for c in gm.backports_in(by[157456], pool)] == [157458]
    assert [c["number"] for c in gm.backports_in(by[157457], pool)] == [157459]
    assert gm.family_origin(by[157458], pool)["number"] == 157456
    assert gm.family_origin(by[157459], pool)["number"] == 157457
    assert [c["number"] for c in gm.backports_in(by[156947], pool)] == [157028, 157038]


def test_an_adapted_pick_after_an_abandoned_clean_pick_is_still_paired():
    # werk cherry-pick to 2.5.0 conflicted and was abandoned (same Change-Id), then an
    # adapted pick was pushed (new Change-Id, same topic and subject)
    def row(num: int, branch: str, cid: str, status: str = "NEW") -> dict:
        return {
            "number": num,
            "branch": branch,
            "id": cid,
            "subject": "fix it",
            "topic": f"sandbox/bk/{branch}/task",
            "status": status,
        }

    pool = [row(1, "master", "Ia"), row(2, "2.5.0", "Ia", "ABANDONED"), row(3, "2.5.0", "Ib")]
    by = {c["number"]: c for c in pool}
    assert [c["number"] for c in gm.backports_in(by[1], pool)] == [2, 3]
    assert gm.family_origin(by[3], pool)["number"] == 1


def test_same_work_needs_the_same_subject_for_a_topic_tie():
    a = {
        "number": 1,
        "branch": "master",
        "id": "Ia",
        "subject": "one",
        "topic": "sandbox/bk/master/task",
    }
    b = {
        "number": 2,
        "branch": "2.5.0",
        "id": "Ib",
        "subject": "two",
        "topic": "sandbox/bk/2.5.0/task",
    }
    assert not gm.same_work(a, b)
    assert gm.same_work(a, {**b, "subject": "one"})


def test_same_work_still_ties_a_clean_pick_by_change_id():
    # no topic at all, carried Change-Id — the werk cherry-pick case
    a = {"number": 1, "branch": "master", "id": "Iaaa"}
    b = {"number": 2, "branch": "2.5.0", "id": "Iaaa"}
    assert gm.same_work(a, b)


def test_family_origin_picks_the_highest_branch_with_the_same_change_id():
    # werk cherry-pick keeps the commit message, so a backport carries the original's
    # Change-Id — that is what ties the family together, at no extra request
    pool = [
        {"number": 1, "branch": "master", "id": "Iaaa"},
        {"number": 2, "branch": "2.5.0", "id": "Iaaa"},
        {"number": 3, "branch": "2.4.0", "id": "Iaaa"},
        {"number": 4, "branch": "2.5.0", "id": "Ibbb"},
    ]
    assert gm.family_origin(pool[2], pool)["number"] == 1  # 2.4.0 -> master, not 2.5.0
    assert gm.family_origin(pool[1], pool)["number"] == 1
    assert gm.family_origin(pool[0], pool) is None  # master is the original
    assert gm.family_origin(pool[3], pool) is None  # its original isn't loaded


def test_family_origin_falls_back_to_the_highest_loaded_branch():
    pool = [
        {"number": 2, "branch": "2.5.0", "id": "Iaaa"},
        {"number": 3, "branch": "2.4.0", "id": "Iaaa"},
    ]
    assert gm.family_origin(pool[1], pool)["number"] == 2


def test_family_origin_ignores_changes_without_a_change_id():
    pool = [{"number": 1, "branch": "master"}, {"number": 2, "branch": "2.5.0"}]
    assert gm.family_origin(pool[1], pool) is None


def test_backports_in_finds_the_loaded_picks_of_a_change():
    pool = [
        {"number": 1, "branch": "master", "id": "Iaaa"},
        {"number": 2, "branch": "2.5.0", "id": "Iaaa"},
        {"number": 3, "branch": "2.4.0", "id": "Iaaa"},
        {"number": 4, "branch": "2.5.0", "id": "Ibbb"},
    ]
    assert [c["number"] for c in gm.backports_in(pool[0], pool)] == [2, 3]
    assert [c["number"] for c in gm.backports_in(pool[1], pool)] == [3]  # 2.5.0 -> 2.4.0
    assert gm.backports_in(pool[2], pool) == []  # nothing below
    assert gm.backports_in(pool[3], pool) == []  # different family


def test_row_marks_the_original_with_the_number_of_picks_on_screen():
    view = [
        {"number": 1, "branch": "master", "id": "Iaaa", "subject": "fix"},
        {"number": 2, "branch": "2.5.0", "id": "Iaaa", "subject": "fix"},
        {"number": 3, "branch": "2.4.0", "id": "Iaaa", "subject": "fix"},
    ]
    assert _branch_cell(view[0], view) == "master \u21b42"
    # a middle member wears both ends of the link
    assert _branch_cell(view[1], view) == "\U0001f352 2.5.0 \u21b41"
    assert _branch_cell(view[2], view) == "\U0001f352 2.4.0"


def test_row_keeps_the_origin_mark_when_a_single_row_is_repainted():
    view = [
        {"number": 1, "branch": "master", "id": "Iaaa", "subject": "fix"},
        {"number": 2, "branch": "2.5.0", "id": "Iaaa", "subject": "fix"},
    ]
    fresh = {"number": 1, "branch": "master", "id": "Iaaa", "subject": "fix"}
    assert _branch_cell(fresh, view) == "master \u21b41"


def test_row_leaves_an_original_alone_when_no_pick_is_loaded():
    view = [
        {"number": 1, "branch": "master", "id": "Iaaa", "subject": "fix"},
        {"number": 9, "branch": "2.5.0", "id": "Izzz", "subject": "other"},
    ]
    assert _branch_cell(view[0], view) == "master"


def test_row_cherries_a_pick_whose_original_is_on_screen():
    view = [
        {"number": 1, "branch": "master", "id": "Iaaa", "subject": "fix"},
        {"number": 2, "branch": "2.5.0", "id": "Iaaa", "subject": "fix"},
    ]
    assert _branch_cell(view[1], view) == "\U0001f352 2.5.0"
    assert _branch_cell(view[0], view) == "master \u21b41"


def test_row_does_not_cherry_work_authored_on_a_release_branch():
    # a SaaS fix or a test written straight onto 2.5.0 is not a backport, and saying it
    # is sent `B` off to spend a search for a family that does not exist
    view = [
        {
            "number": 1,
            "branch": "master",
            "id": "Iaaa",
            "subject": "fix",
            "topic": "sandbox/bk/master/some-fix",
        },
        {
            "number": 2,
            "branch": "2.5.0",
            "id": "Izzz",
            "subject": "saas only",
            "topic": "sandbox/bk/2.5.0/saas-only",
        },
    ]
    assert _branch_cell(view[1], view) == "2.5.0"


def test_row_does_not_cherry_a_pick_whose_original_is_not_loaded():
    view = [
        {"number": 2, "branch": "2.5.0", "id": "Iaaa", "subject": "fix"},
        {"number": 3, "branch": "2.5.0", "id": "Ibbb", "subject": "other"},
    ]
    assert _branch_cell(view[0], view) == "2.5.0"


def test_row_keeps_the_cherry_when_a_single_row_is_repainted():
    # the targeted-refresh path rebuilds one row from a freshly fetched change dict with
    # no layout pass in front of it — the mark must not depend on anything a reload sets
    view = [
        {"number": 1, "branch": "master", "id": "Iaaa", "subject": "fix"},
        {"number": 2, "branch": "2.5.0", "id": "Iaaa", "subject": "fix"},
    ]
    fresh = {"number": 2, "branch": "2.5.0", "id": "Iaaa", "subject": "fix"}  # from Gerrit
    assert _branch_cell(fresh, view) == "\U0001f352 2.5.0"


def test_row_is_unmarked_in_a_branch_scoped_view():
    # Merged·2.5.0 holds one branch, so no row has a relative above or below it there —
    # the marks fall away on their own, with no special case for it
    view = [
        {"number": 2, "branch": "2.5.0", "id": "Iaaa", "subject": "a"},
        {"number": 3, "branch": "2.5.0", "id": "Ibbb", "subject": "b"},
    ]
    assert _branch_cell(view[0], view) == "2.5.0"


def test_row_cherries_a_pick_whose_original_has_merged_into_another_tab():
    # the original leaves the open tabs when it merges, but Closed/Merged still hold it —
    # the mark must not blink out exactly when the pick is the only live half
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        mine = app.query_one("#tbl-mine", gm.ChangeTable)
        closed = app.query_one("#tbl-closed", gm.ChangeTable)
        mine.load(
            [
                {
                    "number": 2,
                    "branch": "2.5.0",
                    "id": "Iaaa",
                    "subject": "fix",
                    "owner": {"username": "benjamin.knapp"},
                }
            ],
            {},
        )
        closed.load(
            [
                {
                    "number": 1,
                    "branch": "master",
                    "id": "Iaaa",
                    "subject": "fix",
                    "status": "MERGED",
                    "owner": {"username": "benjamin.knapp"},
                }
            ],
            {},
        )
        await pilot.pause()
        assert mine._row(mine.changes[0], {})[-3].plain == "\U0001f352 2.5.0"
        # and the merged original counts its pick, from the other tab
        assert closed._row(closed.changes[0], {})[-3].plain == "master \u21b41"

    run(body)


def test_family_pool_counts_a_change_in_two_views_once():
    # the same change is in Mine and Review at once; ↴n must not count it twice
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        pick = {
            "number": 2,
            "branch": "2.5.0",
            "id": "Iaaa",
            "subject": "fix",
            "owner": {"username": "benjamin.knapp"},
        }
        orig = {
            "number": 1,
            "branch": "master",
            "id": "Iaaa",
            "subject": "fix",
            "owner": {"username": "benjamin.knapp"},
        }
        app.query_one("#tbl-mine", gm.ChangeTable).load([orig, dict(pick)], {})
        app.query_one("#tbl-review", gm.ChangeTable).load([dict(pick)], {})
        await pilot.pause()
        mine = app.query_one("#tbl-mine", gm.ChangeTable)
        assert mine._row(mine.changes[0], {})[-3].plain == "master \u21b41"

    run(body)


def test_a_rebuild_gathers_the_family_pool_once():
    # regression: _row gathered the pool per row, and each gather selector-matched the
    # whole DOM — an 80-row rebuild froze the UI for ~700 ms
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        calls = []
        real = gm.ChangeTable._family_pool

        def counting(self):
            calls.append(1)
            return real(self)

        gm.ChangeTable._family_pool = counting
        try:
            tbl = app.query_one("#tbl-mine", gm.ChangeTable)
            rows = [{"number": 100 + i, "subject": f"s{i}", "branch": "master"} for i in range(20)]
            tbl.load(rows, {})
        finally:
            gm.ChangeTable._family_pool = real
        assert len(calls) == 1
        assert tbl.row_count == 20

    run(body)


def test_each_table_is_memoized():
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        first = dict(app._each_table())
        assert set(first) == {v for v, *_ in gm.VIEWS}
        assert app._tables is not None
        assert dict(app._each_table()) == first

    run(body)


def test_a_manual_reload_keeps_a_populated_table_navigable():
    # Textual's `loading` disables the widget: a table with rows must stay usable while
    # Ctrl+R is in flight; only an empty one gets the spinner
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        full = app.query_one("#tbl-mine", gm.ChangeTable)
        empty = app.query_one("#tbl-review", gm.ChangeTable)
        full.load([{"number": 1, "subject": "a", "branch": "master"}], {})
        empty.load([], {})
        app._set_loading(True)
        assert full.loading is False and full.focusable
        assert empty.loading is True
        assert app._reloading
        app._tick()
        assert "loading" in app.sub_title
        app._set_loading(False)
        assert not app._reloading and empty.loading is False

    run(body)


def test_a_background_reload_yields_to_a_running_one():
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        ran = []
        app._refresh_all = _as_coro(lambda silent: ran.append(silent))
        await app._reload_lock.acquire()
        try:
            app.refresh_all(silent=True)
            await app.workers.wait_for_complete()
        finally:
            app._reload_lock.release()
        assert ran == []
        app.refresh_all(silent=True)
        await app.workers.wait_for_complete()
        assert ran == [True]

    run(body)


def test_an_unreachable_gerrit_marks_the_subtitle_and_retries_sooner(monkeypatch):
    monkeypatch.setattr(gm, "AUTORELOAD", 300)

    async def unreachable(query, *, timeout=None):
        raise OSError("ssh: Could not resolve hostname")

    async def body(app, pilot):
        await app.workers.wait_for_complete()
        said = []
        app.notify = lambda msg, **k: said.append(msg)
        assert not app.sub_title.startswith("⚠")
        app._last = time.mktime(time.localtime()[:3] + (0, 0, 1, 0, 0, -1))  # earlier today
        since = time.strftime("%H:%M", time.localtime(app._last))
        monkeypatch.setattr(gm, "gerrit_query", unreachable)

        cancelled = []

        async def hanging(queries, conflicts=False):  # REST waits out its timeout offline
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        real_extras = gm.extras_maps
        monkeypatch.setattr(gm, "extras_maps", hanging)
        async with asyncio.timeout(5):  # told by the ssh queries, not after the REST batch
            await app._refresh_all(silent=False)  # a manual reload: one notice, not one a tab
        await asyncio.sleep(0)
        assert cancelled  # the batch does not run on in the background
        assert app._offline_retry is not None
        app._set_loading(False)
        app._tick()
        assert app.sub_title == f"⚠ offline — showing data from {since}, retrying"
        title = app.format_title("gmine", app.sub_title)
        start = len("gmine — ")
        # "⚠ offline" in yellow, parsed as Textual does: it drops a colour name it does not
        # know silently
        yellow = [
            (sp.start, sp.end)
            for sp in title.spans
            if TStyle.parse(str(sp.style)).foreground == Color(255, 255, 0)
        ]
        assert yellow == [(start, start + len("⚠ offline"))]
        app.refresh_all(silent=True)  # still offline: said once
        await app.workers.wait_for_complete()
        # one notice, with the reason: not only VPN can stop every view
        assert said == [
            f"Gerrit unreachable (ssh: Could not resolve hostname), showing data from {since}"
        ]
        app._last -= 86400
        assert "data from " + time.strftime("%a", time.localtime(app._last)) in app._data_note()
        app.push_screen(gm.ConfirmScreen("Release m1?"))  # a reload can end under a modal
        await pilot.pause()
        monkeypatch.setattr(gm, "gerrit_query", _as_coro(lambda q, **k: []))
        monkeypatch.setattr(gm, "extras_maps", real_extras)
        await app._refresh_all(silent=True)
        assert not app._offline and app._offline_retry is None
        assert said[-1] == "Gerrit is back"
        app.pop_screen()
        app._tick()
        assert app.sub_title.startswith("updated")

    run(body)


def test_the_offline_notice_names_a_timeout_and_a_bare_error(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        said = []
        app.notify = lambda msg, **k: said.append(msg)

        async def timed_out(query, *, timeout=None):
            raise gm.QueryTimeoutError("ssh query timed out after 15s")

        monkeypatch.setattr(gm, "gerrit_query", timed_out)
        await app._refresh_all(silent=False)
        assert said[-1].startswith("Gerrit unreachable (ssh query timed out after 15s), ")

        async def bare(query, *, timeout=None):
            raise ConnectionResetError

        monkeypatch.setattr(gm, "gerrit_query", bare)
        await app._refresh_all(silent=False)  # an error without text must not end the app
        assert said[-1].startswith("Gerrit unreachable (ConnectionResetError), ")

    run(body)


def test_a_view_failing_beside_working_ones_is_reported_and_not_offline(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        said = []
        app.notify = lambda msg, **k: said.append(msg)
        bad = app._view_query("mine")

        async def one_fails(query, *, timeout=None):
            if query == bad:
                raise OSError("bad query")
            return []

        monkeypatch.setattr(gm, "gerrit_query", one_fails)
        await app._refresh_all(silent=False)
        assert "mine: bad query" in said and not app._offline

    run(body)


def test_the_cache_names_the_time_its_data_is_from(monkeypatch, tmp_path):
    cache = tmp_path / "state.json"
    monkeypatch.setattr(gm, "CACHE_FILE", str(cache))

    async def body(app, pilot):
        await app.workers.wait_for_complete()  # the startup reload saves its own cache
        monkeypatch.setattr(gm, "FAKE", False)  # after it: the reload stays on sample data
        cache.write_text(json.dumps({"ts": 1764144720.0, "changes": {}}))
        app._load_cache()
        assert app._last == 1764144720.0

    run(body)


def test_repeated_manual_reloads_queue_only_once_behind_a_running_one():
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        ran = []
        app._refresh_all = _as_coro(lambda silent: ran.append(silent))
        await app._reload_lock.acquire()
        try:
            for _ in range(3):
                app.refresh_all()
                await pilot.pause()
        finally:
            app._reload_lock.release()
        await app.workers.wait_for_complete()
        assert ran == [False]
        app.refresh_all()
        await app.workers.wait_for_complete()
        assert ran == [False, False]

    run(body)


def test_a_reload_keeps_the_cherry_on_the_row():
    # regression: the mark used to be stamped onto the change dict by the layout pass, so
    # the patch path — which repaints a row from a freshly fetched dict — dropped it
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()

        def branch_cell():
            return t.get_row("141902")[-3].plain

        assert "\U0001f352" in branch_cell()
        app._apply("mine", [dict(c) for c in gm.FAKE_CHANGES], {}, patch=True, old_extras={})
        await pilot.pause()
        assert "\U0001f352" in branch_cell()

    run(body)


def test_b_jumps_from_a_backport_to_the_change_it_was_picked_from():
    # the sample's 141902 is the 2.5.0 pick of 138557 (same Change-Id), both in Mine
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        t.move_cursor(row=t.get_row_index("141902"))
        await pilot.press("B")
        for _ in range(4):
            await pilot.pause()
        assert app.active_table().current_change()["number"] == 138557

    run(body)


def test_b_searches_the_change_id_when_the_original_is_not_loaded(monkeypatch):
    # one query, on an explicit keypress — and `change:<Change-Id>` brings the whole
    # family back, the merged original included
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        captured = []
        monkeypatch.setattr(type(app), "_do_search", lambda self, q: captured.append(q))
        monkeypatch.setattr(type(app), "notify", lambda self, *a, **k: None)
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.load(
            [
                {
                    "number": 77,
                    "branch": "2.4.0",
                    "id": "Izzz",
                    "subject": "lone backport",
                    "owner": {"username": "benjamin.knapp"},
                }
            ],
            {},
        )
        t.focus()
        await pilot.pause()
        app.action_goto_family()
        await pilot.pause()
        assert captured == ["change:Izzz"]

    run(body)


def test_b_jumps_from_an_original_down_to_its_only_pick():
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        t.move_cursor(row=t.get_row_index("138557"))
        await pilot.press("B")
        for _ in range(4):
            await pilot.pause()
        assert app.active_table().current_change()["number"] == 141902

    run(body)


def test_b_offers_a_picker_when_the_family_has_more_than_one_target():
    # a middle member: picked from master, picked down to 2.4.0 — both ends on offer,
    # highest branch first
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.load(
            [
                {
                    "number": 1,
                    "branch": "master",
                    "id": "Iaaa",
                    "subject": "fix",
                    "owner": {"username": "benjamin.knapp"},
                },
                {
                    "number": 2,
                    "branch": "2.5.0",
                    "id": "Iaaa",
                    "subject": "fix",
                    "owner": {"username": "benjamin.knapp"},
                },
                {
                    "number": 3,
                    "branch": "2.4.0",
                    "id": "Iaaa",
                    "subject": "fix",
                    "owner": {"username": "benjamin.knapp"},
                },
            ],
            {},
        )
        t.focus()
        await pilot.pause()
        t.move_cursor(row=t.get_row_index("2"))
        app.action_goto_family()
        await wait_until(pilot, lambda: type(app.screen).__name__ == "PickScreen")
        labels = [lab for lab, _v in app.screen.options]
        assert [v for _lab, v in app.screen.options] == ["1", "3"]
        assert labels[0].startswith("master") and labels[1].startswith("2.4.0")
        app.screen.dismiss("3")
        for _ in range(4):
            await pilot.pause()
        assert app.active_table().current_change()["number"] == 3

    run(body)


def _att_cell(ch: dict, view=None, ex=None, me="benjamin.knapp") -> str:
    # the marker column (▌ ⏰ 📌 💤 ↩ ! 👤) is the second cell
    t = gm.ChangeTable("q")
    t.changes = view if view is not None else [ch]
    t._me = lambda: me
    return t._row(ch, ex or {})[1].plain


def _mine(**kw):
    ch = {
        "number": 1,
        "branch": "2.4.0",
        "subject": "fix",
        "status": "NEW",
        "owner": {"username": "benjamin.knapp"},
        "allReviewers": [{"username": "jenkins", "name": "Jenkins"}],
    }
    ch.update(kw)
    return ch


def test_human_reviewers_ignores_the_owner_the_ci_bot_and_ccs():
    ch = _mine(
        allReviewers=[
            {"username": "jenkins"},
            {"username": "benjamin.knapp"},
            {"username": "logan.connolly"},
        ]
    )
    assert [r["username"] for r in gm.human_reviewers(ch)] == ["logan.connolly"]
    assert gm.human_reviewers(ch, ("logan.connolly",)) == []  # only CC'd: not a reviewer


def test_needs_reviewer_flags_your_own_unstaffed_change():
    assert gm.needs_reviewer(_mine(), {}, "benjamin.knapp", []) is True


def test_needs_reviewer_is_quiet_once_somebody_is_on_it():
    ch = _mine(allReviewers=[{"username": "jenkins"}, {"username": "logan.connolly"}])
    assert gm.needs_reviewer(ch, {}, "benjamin.knapp", []) is False


def test_needs_reviewer_still_flags_a_change_only_a_review_bot_is_on():
    # reviewmk adds itself to every change; that is not somebody reviewing it
    ch = _mine(
        allReviewers=[{"username": "jenkins"}, {"username": "reviewmk"}, {"name": "reviewmk"}]
    )
    assert gm.needs_reviewer(ch, {}, "benjamin.knapp", []) is True
    ch["allReviewers"].append({"username": "logan.connolly"})
    assert gm.needs_reviewer(ch, {}, "benjamin.knapp", []) is False


def test_needs_reviewer_is_quiet_for_wip_someone_elses_change_and_a_closed_one():
    assert gm.needs_reviewer(_mine(), {"state": "WIP"}, "benjamin.knapp", []) is False
    assert (
        gm.needs_reviewer(_mine(owner={"username": "someone.else"}), {}, "benjamin.knapp", [])
        is False
    )
    assert gm.needs_reviewer(_mine(status="MERGED"), {}, "benjamin.knapp", []) is False
    assert gm.needs_reviewer(_mine(), {}, None, []) is False  # username unknown


def test_needs_reviewer_is_quiet_for_a_cherry_pick():
    # the original carried the review; asking again per edition collects redundant +2s
    pick = _mine(number=2, branch="2.5.0", id="Iaaa")
    orig = {"number": 1, "branch": "master", "id": "Iaaa", "owner": {"username": "benjamin.knapp"}}
    assert gm.needs_reviewer(pick, {}, "benjamin.knapp", [orig, pick]) is False
    assert gm.needs_reviewer(pick, {}, "benjamin.knapp", [pick]) is True  # original not loaded


def test_row_marks_an_unstaffed_change_with_a_person():
    assert "👤" in _att_cell(_mine())
    assert "👤" not in _att_cell(
        _mine(allReviewers=[{"username": "jenkins"}, {"username": "logan.connolly"}])
    )


def test_row_person_marker_needs_the_app_to_know_who_you_are():
    # a table with no app behind it must not claim every change is unstaffed
    assert "👤" not in _att_cell(_mine(), me=None)


def _pick_pair(orig_status="MERGED", pick_vote=None, **pick_kw):
    orig = {
        "number": 1,
        "branch": "master",
        "id": "Iaaa",
        "status": orig_status,
        "owner": {"username": "benjamin.knapp"},
        "subject": "fix",
    }
    pick = {
        "number": 2,
        "branch": "2.5.0",
        "id": "Iaaa",
        "status": "NEW",
        "owner": {"username": "benjamin.knapp"},
        "subject": "fix",
        "currentPatchSet": {"number": 1, "approvals": list(pick_vote or [])},
    }
    pick.update(pick_kw)
    return orig, pick


def test_pending_backport_votes_finds_a_pick_of_a_merged_original():
    orig, pick = _pick_pair()
    assert [
        (p["number"], o["number"])
        for p, o in gm.pending_backport_votes([orig, pick], "benjamin.knapp")
    ] == [(2, 1)]


def test_pending_backport_votes_skips_an_original_still_in_review():
    orig, pick = _pick_pair(orig_status="NEW")
    assert gm.pending_backport_votes([orig, pick], "benjamin.knapp") == []


def test_pending_backport_votes_skips_wip_foreign_and_already_voted_picks():
    orig, pick = _pick_pair(wip=True)
    assert gm.pending_backport_votes([orig, pick], "benjamin.knapp") == []
    orig, pick = _pick_pair(owner={"username": "someone.else"})
    assert gm.pending_backport_votes([orig, pick], "benjamin.knapp") == []
    orig, pick = _pick_pair(
        pick_vote=[{"type": "Code-Review", "value": "2", "by": {"username": "benjamin.knapp"}}]
    )
    assert gm.pending_backport_votes([orig, pick], "benjamin.knapp") == []


def test_pending_backport_votes_ignores_a_topic_only_tie():
    # same_work() pairs these for the 🍒, but a task slug is not evidence that THIS change
    # was reviewed — a +2 needs the Change-Id
    orig = {
        "number": 1,
        "branch": "master",
        "id": "Id66ca",
        "status": "MERGED",
        "topic": "sandbox/benjaminknapp/master/task",
        "owner": {"username": "benjamin.knapp"},
    }
    pick = {
        "number": 2,
        "branch": "2.5.0",
        "id": "I6137",
        "status": "NEW",
        "topic": "sandbox/benjaminknapp/2.5.0/task",
        "owner": {"username": "benjamin.knapp"},
    }
    assert gm.family_origin(pick, [orig, pick])["number"] == 1  # marked with a 🍒
    assert gm.pending_backport_votes([orig, pick], "benjamin.knapp") == []  # but not voted


def test_original_is_done_covers_merged_and_a_gated_submit_in_flight(monkeypatch):
    assert gm.original_is_done({"status": "MERGED"}) is True
    assert gm.original_is_done({"status": "NEW"}) is False
    monkeypatch.setattr(gm, "gated_run_state", lambda c: "run")
    assert gm.original_is_done({"status": "NEW"}) is True
    monkeypatch.setattr(gm, "gated_run_state", lambda c: "fail")
    assert gm.original_is_done({"status": "NEW"}) is False


def test_pending_backport_votes_covers_the_parents_of_a_gating_tip(monkeypatch):
    # #155803 <- #155804 on master, both picked to 2.5.0: the gated-submit comment sits on
    # the tip only, but the submit lands the parent too, so both picks are pending
    base = {"status": "NEW", "owner": {"username": "benjamin.knapp"}}
    par = {**base, "number": 1, "branch": "master", "id": "Ipar", "neededBy": [{"number": 2}]}
    tip = {**base, "number": 2, "branch": "master", "id": "Itip", "dependsOn": [{"number": 1}]}
    ppar = {**base, "number": 3, "branch": "2.5.0", "id": "Ipar", "neededBy": [{"number": 4}]}
    ptip = {**base, "number": 4, "branch": "2.5.0", "id": "Itip", "dependsOn": [{"number": 3}]}
    monkeypatch.setattr(gm, "gated_run_state", lambda c: "pending" if c is tip else None)
    pool = [par, tip, ppar, ptip]
    assert sorted(
        (p["number"], o["number"]) for p, o in gm.pending_backport_votes(pool, "benjamin.knapp")
    ) == [(3, 1), (4, 2)]
    # a gating PARENT does not carry its child: the submit takes ancestors, never children
    monkeypatch.setattr(gm, "gated_run_state", lambda c: "pending" if c is par else None)
    assert [
        (p["number"], o["number"]) for p, o in gm.pending_backport_votes(pool, "benjamin.knapp")
    ] == [(3, 1)]


def test_backport_vote_offer_votes_on_yes_and_stays_quiet_after_a_no():
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        orig, pick = _pick_pair()
        voted = []
        app._bulk_review = lambda nums, labels, desc: voted.append((nums, labels))
        app._do_backport_votes([pick["number"]], "vote")
        assert voted == [([2], {"Code-Review": 2, gm.OWNER_LABEL: 1})]
        # a declined offer is not raised again in this session
        app._do_backport_votes([pick["number"]], "cancel")
        assert 2 in app._bp_declined

    run(body)


def _capture_offer(app, monkeypatch):
    monkeypatch.setattr(gm, "FAKE", False)  # the offer stands down on sample data
    app._my_username = lambda: "benjamin.knapp"
    pushed = []
    app.push_screen = lambda scr, cb=None: pushed.append(scr)
    return pushed


def test_backport_offer_fires_on_the_targeted_refresh_that_sees_the_merge(monkeypatch):
    # submitting the original runs a targeted refresh, not a reload — the offer used to
    # wait out the whole autoreload interval, and then missed the merged original anyway
    # because it had left every open tab
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        orig, pick = _pick_pair(orig_status="NEW")
        app._model["mine"] = [orig, pick]
        pushed = _capture_offer(app, monkeypatch)
        app._patch_changes([{**orig, "status": "MERGED"}], {})
        assert len(pushed) == 1 and "#2" in pushed[0].prompt
        # the merged original has left Mine, but a later pass still knows it
        app._model["mine"] = [pick]
        app._bp_declined.clear()
        pushed.clear()
        app._offer_backport_votes()
        assert len(pushed) == 1

    run(body)


def test_backport_offer_sees_an_original_only_in_a_lazy_tab(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        orig, pick = _pick_pair()
        app._model["mine"], app._model["closed"] = [pick], [orig]  # Closed from the cache
        pushed = _capture_offer(app, monkeypatch)
        app._offer_backport_votes()
        assert len(pushed) == 1
        app._do_backport_votes([2], "cancel")
        pushed.clear()
        app._offer_backport_votes()
        assert pushed == []  # answered -> not raised again

    run(body)


def test_order_chains_survives_a_dependency_cycle():
    # Gerrit shouldn't produce one, but a cycle used to be handled by a safety net that
    # dropped the members to standalone; the walk must not hang and must keep every row
    changes = [
        {"number": 1, "dependsOn": [{"number": 2}]},
        {"number": 2, "dependsOn": [{"number": 1}]},
    ]
    ordered = gm.order_chains(changes)
    assert sorted(c["number"] for c in ordered) == [1, 2]
    assert all("_chain" in c and "_chain_gate" in c for c in ordered)


def test_chain_blocks_splits_on_the_base():
    ordered = [
        {"number": 4, "_chain": "┌"},
        {"number": 3, "_chain": "│"},
        {"number": 2, "_chain": "└"},  # base ends the block
        {"number": 1, "_chain": " "},  # standalone is its own block
        {"number": 9, "_chain": "┆"},
    ]  # so is an off-view-parent row
    assert [[c["number"] for c in b] for b in gm.chain_blocks(ordered)] == [[4, 3, 2], [1], [9]]


def test_order_chains_dashes_open_off_view_parent():
    # Review tab: you review a change stacked on an OPEN parent you don't review, so
    # the parent is absent from the set. annotate_open_deps recorded it in _open_deps.
    c = {"number": 143791, "dependsOn": [{"number": 143555}], "_open_deps": [143555]}
    assert gm.order_chains([c])[0]["_chain"] == "┆"


def test_order_chains_no_dash_for_merged_off_view_parent():
    # Same shape but the parent already merged, so annotate_open_deps left _open_deps
    # empty — a change rebased onto a landed base is on master, not a live chain.
    c = {"number": 144855, "dependsOn": [{"number": 144849}], "_open_deps": []}
    assert gm.order_chains([c])[0]["_chain"] == " "


def test_order_chains_dashes_the_neighbours_of_a_snoozed_member():
    # a snoozed member is data we have and don't draw — both the change stacked ON it
    # and the one it is stacked on must still say "part of a chain"
    tip = {"number": 3, "dependsOn": [{"number": 2}], "neededBy": []}
    base = {"number": 1, "dependsOn": [], "neededBy": [{"number": 2}]}
    by = {c["number"]: c for c in gm.order_chains([tip, base], hidden={2})}
    assert by[3]["_chain"] == "┆"  # its parent is the snoozed one
    assert by[1]["_chain"] == "┆"  # its child is
    # nothing hidden: two unrelated standalone rows, as before
    by = {c["number"]: c for c in gm.order_chains([dict(tip), dict(base)])}
    assert [by[3]["_chain"], by[1]["_chain"]] == [" ", " "]


def test_order_chains_leaves_a_drawn_chain_alone_when_a_stranger_is_hidden():
    # the dash is for a MISSING neighbour: a drawn connector must never be overwritten,
    # and an unrelated snoozed change must not dash anybody
    chain = [{"number": 2, "dependsOn": [{"number": 1}]}, {"number": 1, "dependsOn": []}]
    by = {c["number"]: c for c in gm.order_chains(chain, hidden={99})}
    assert [by[2]["_chain"], by[1]["_chain"]] == ["┌", "└"]


def test_snoozing_a_chain_member_dashes_what_is_left(monkeypatch):
    # the bug as reported: snooze the middle of a chain and the rows that stay behind
    # looked standalone, with nothing saying the chain went on past them
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "auto": {}})
    monkeypatch.setattr(gm.ChangeTable, "show_snoozed", False)
    changes = [
        {
            "number": 3,
            "dependsOn": [{"number": 2}],
            "neededBy": [],
            "currentPatchSet": {"number": 1},
        },
        {
            "number": 2,
            "dependsOn": [{"number": 1}],
            "neededBy": [{"number": 3}],
            "currentPatchSet": {"number": 1},
        },
        {
            "number": 1,
            "dependsOn": [],
            "neededBy": [{"number": 2}],
            "currentPatchSet": {"number": 1},
        },
    ]

    async def body(app, pilot):
        tbl = app.query_one("#tbl-mine", gm.ChangeTable)
        assert [c["_chain"] for c in tbl.layout_rows(changes)] == ["┌", "│", "└"]
        gm.TRIAGE["snoozed"]["2"] = "ps:1"
        rows = tbl.layout_rows(changes)
        assert [c["number"] for c in rows] == [3, 1]
        assert [c["_chain"] for c in rows] == ["┆", "┆"]
        # Z reveals the snoozed row, so the chain is whole again and drawn as one
        monkeypatch.setattr(gm.ChangeTable, "show_snoozed", True)
        assert [c["_chain"] for c in tbl.layout_rows(changes)] == ["┌", "│", "└"]

    run(body)


def test_a_snoozed_merged_member_does_not_dash(monkeypatch):
    # a landed base is master, not a live chain — same rule the off-view dash follows
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"2": "ps:1"}, "auto": {}})
    monkeypatch.setattr(gm.ChangeTable, "show_snoozed", False)
    changes = [
        {
            "number": 3,
            "dependsOn": [{"number": 2}],
            "neededBy": [],
            "currentPatchSet": {"number": 1},
        },
        {
            "number": 2,
            "status": "MERGED",
            "dependsOn": [],
            "neededBy": [{"number": 3}],
            "currentPatchSet": {"number": 1},
        },
    ]

    async def body(app, pilot):
        tbl = app.query_one("#tbl-mine", gm.ChangeTable)
        assert [c["_chain"] for c in tbl.layout_rows(changes)] == [" "]

    run(body)


def test_annotate_open_deps_marks_only_open_off_view(monkeypatch):
    monkeypatch.setattr(gm, "FAKE", False)
    changes = [
        {"number": 1, "dependsOn": [{"number": 2}]},  # 2 off-view, still open -> ┆
        {"number": 3, "dependsOn": [{"number": 4}]},  # 4 off-view, merged -> no ┆
        {"number": 5, "dependsOn": [{"number": 1}]},  # 1 in-view -> solid chain, not off
    ]
    # Only the off-view numbers (2, 4) should be batch-queried for status — and over
    # REST, not the ssh query: this wants one field per change and gerrit_query would
    # drag every file, comment and reviewer back to answer it.
    seen = {}

    def fake_rest(path):
        seen["q"] = path
        return [{"_number": 2, "status": "NEW"}, {"_number": 4, "status": "MERGED"}]

    _fake_gerrit(monkeypatch, get=_as_coro(fake_rest))
    monkeypatch.setattr(gm, "gerrit_query", _as_coro(_never_called))
    asyncio.run(gm.annotate_open_deps(changes))
    # only the off-view parents (2, 4) are status-queried; the in-view parent 1 isn't.
    assert "change:2" in seen["q"] and "change:4" in seen["q"], seen["q"]
    assert "change:1" not in seen["q"], seen["q"]
    assert changes[0]["_open_deps"] == [2]  # open off-view parent -> recorded
    assert changes[1]["_open_deps"] == []  # merged parent -> dropped
    assert changes[2]["_open_deps"] == []  # in-view parent -> not an off-view dep


def test_annotate_open_deps_noop_without_off_view_deps(monkeypatch):
    monkeypatch.setattr(gm, "FAKE", False)
    called = []
    _fake_gerrit(monkeypatch, get=_as_coro(lambda p: called.append(p) or []))
    monkeypatch.setattr(gm, "gerrit_query", _as_coro(_never_called))
    # 1<->2 fully in view: no off-view parent -> no status query fired.
    changes = [{"number": 1, "dependsOn": [{"number": 2}]}, {"number": 2}]
    asyncio.run(gm.annotate_open_deps(changes))
    assert called == []
    assert all(c["_open_deps"] == [] for c in changes)


def _never_called(*a, **k):
    raise AssertionError("the heavy ssh query must not be used to read a status")


def test_one_reload_resolves_every_views_dashes_in_a_single_call(monkeypatch):
    # the regression this guards: one heavy ssh query per view, run *inside* that view's
    # fetch, so the rows could not render until it came back (19-28s on a bad minute)
    monkeypatch.setattr(gm, "FAKE", False)
    calls = []
    _fake_gerrit(
        monkeypatch,
        get=_as_coro(
            lambda p: (
                calls.append(p)
                or [{"_number": 900, "status": "NEW"}, {"_number": 901, "status": "MERGED"}]
            )
        ),
    )
    monkeypatch.setattr(gm, "gerrit_query", _as_coro(_never_called))

    # Driven against a stub rather than a GmineApp: _annotate_deps touches three
    # attributes and no UI, and *constructing* a Textual App — even without running it —
    # leaves process-global state behind that breaks whichever test comes next.
    class Stub:
        _unres: dict = {}

        def __init__(self):
            self.applied: list = []

        def _apply(self, vid, *a, **k):
            self.applied.append(vid)

        # it runs in the reload worker and hops to the UI thread to re-render; called
        # directly here, that hop is a plain call
        def call_from_thread(self, fn, *a, **k):
            return fn(*a, **k)

    app = Stub()
    collected = {
        "mine": [{"number": 1, "dependsOn": [{"number": 900}], "_open_deps": []}],
        "review": [{"number": 2, "dependsOn": [{"number": 901}], "_open_deps": []}],
        "cc": [{"number": 3, "_open_deps": []}],
    }
    asyncio.run(gm.GmineApp._annotate_deps(app, collected))
    assert len(calls) == 1, calls  # ONE request for all three views
    assert "change:900" in calls[0] and "change:901" in calls[0]
    assert collected["mine"][0]["_open_deps"] == [900]  # open parent -> dashed
    assert collected["review"][0]["_open_deps"] == []  # merged parent -> dropped
    assert app.applied == ["mine"], app.applied  # only the changed view re-renders


# --------------------------------------------------------------------------- chain expand (E)
def test_chain_component_spans_both_directions():
    # dependsOn (parents) and neededBy (children) are both chain edges.
    by = {
        1: {"number": 1, "neededBy": [{"number": 2}]},
        2: {"number": 2, "dependsOn": [{"number": 1}], "neededBy": [{"number": 3}]},
        3: {"number": 3, "dependsOn": [{"number": 2}]},
        9: {"number": 9},  # unrelated standalone
    }
    assert gm.chain_component(2, by) == {1, 2, 3}
    assert gm.chain_component(9, by) == {9}


def test_chain_component_ignores_links_outside_loaded_set():
    # a parent that isn't loaded is off-view; the component stays within `by_num`.
    by = {5: {"number": 5, "dependsOn": [{"number": 4}]}}
    assert gm.chain_component(5, by) == {5}


def _stack(*links, merged=(), off=()):
    """{number: change} for parent→child @links; @off children have moved off their
    parent (still in its neededBy, no longer depending on it)."""
    by: dict[int, dict] = {}
    for parent, child in links:
        for n in (parent, child):
            by.setdefault(n, {"number": n, "status": "NEW", "dependsOn": [], "neededBy": []})
        by[parent]["neededBy"].append({"number": child})
        if child not in off:
            by[child]["dependsOn"].append({"number": parent})
    for n in merged:
        by[n]["status"] = "MERGED"
    return by


def test_rebase_chain_order_starts_at_the_bottom_whatever_the_anchor():
    by = _stack((1, 2), (2, 3), (3, 4))
    for anchor in (1, 3, 4):
        assert gm.rebase_chain_order(anchor, by) == [(1, None), (2, 1), (3, 2), (4, 3)]


def test_rebase_chain_order_puts_every_fork_after_its_parent():
    by = _stack((1, 2), (2, 3), (2, 4), (4, 5))
    assert gm.rebase_chain_order(5, by) == [(1, None), (2, 1), (3, 2), (4, 2), (5, 4)]


def test_rebase_chain_order_stops_at_landed_and_moved_off_changes():
    by = _stack((1, 2), (2, 3), (3, 4), merged=(1,), off=(4,))
    assert gm.rebase_chain_order(3, by) == [(2, None), (3, 2)]
    assert gm.rebase_chain_order(1, by) == []


def test_rebase_chain_order_follows_a_child_left_on_an_older_parent_patchset():
    # 160496 PS2 / 160497 on PS1 of it: Gerrit's neededBy of the parent is empty then
    by = _stack((1, 2), (2, 3))
    for change in by.values():
        change["neededBy"] = None
    by[3]["dependsOn"][0]["isCurrentPatchSet"] = False
    for anchor in (1, 2, 3):
        assert gm.rebase_chain_order(anchor, by) == [(1, None), (2, 1), (3, 2)]


def test_rebase_chain_order_keeps_the_bottom_on_an_unloaded_parent():
    by = _stack((1, 2), (2, 3))
    by[1]["dependsOn"].append({"number": 99})
    assert gm.rebase_chain_order(3, by) == [(1, 99), (2, 1), (3, 2)]


def test_expand_chain_members_fetches_open_transitively():
    seed = {"number": 100, "dependsOn": [{"number": 101}]}

    def q(query):  # 101 open, stacked on 102 which is merged
        if "change:101" in query:
            return [{"number": 101, "status": "NEW", "dependsOn": [{"number": 102}]}]
        if "change:102" in query:
            return [{"number": 102, "status": "MERGED"}]
        return []

    found = asyncio.run(gm.expand_chain_members([seed], _as_coro(q)))
    assert set(found) == {101}  # merged 102 traversed-through, not revealed
    assert found[101]["_foreign"] is True


def test_expand_chain_members_skips_seeds_and_terminal():
    seed = {"number": 200, "neededBy": [{"number": 201}, {"number": 200}]}
    abandoned = _as_coro(lambda q: [{"number": 201, "status": "ABANDONED"}])
    assert asyncio.run(gm.expand_chain_members([seed], abandoned)) == {}


def test_expand_chain_members_respects_cap():
    # an unbounded open chain (each member needs the next) is stopped by the cap.
    def q(query):
        n = int(query.split("change:")[1])
        return [{"number": n, "status": "NEW", "neededBy": [{"number": n + 1}]}]

    found = asyncio.run(
        gm.expand_chain_members([{"number": 0, "neededBy": [{"number": 1}]}], _as_coro(q), cap=3)
    )
    assert set(found) == {1, 2, 3}


def test_log_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "CRASH_LOG", str(tmp_path / "crash.log"))
    try:
        raise ValueError("boom")
    except Exception as e:
        gm.log_crash(e)
    out = open(gm.CRASH_LOG).read()
    assert "ValueError: boom" in out and "=====" in out


def test_an_auto_watch_armed_before_chains_keeps_working(monkeypatch):
    # watches armed by an older gmine store "ps" as the change's own patchset number,
    # not {change: patchset}; reading it crashed every reload
    monkeypatch.setattr(gm, "save_watches", lambda: None)
    a = gm.GmineApp()
    me = {"username": "me"}
    other = {"username": "other"}
    bynum = {
        6: {"number": 6, "currentPatchSet": {"number": 2, "uploader": other}},
        7: {"number": 7, "currentPatchSet": {"number": 3, "uploader": me}},
    }
    monkeypatch.setattr(a, "submit_chain", lambda num: [6, 7])
    w = {"num": 7, "kind": "auto", "ps": 3}
    assert a._foreign_patchset(w, bynum, "me") == ""
    assert w["ps"] == {"6": 2, "7": 3}
    bynum[7]["currentPatchSet"] = {"number": 4, "uploader": {"username": "other"}}
    assert "uploaded by other" in a._foreign_patchset(w, bynum, "me")


def test_log_crash_keeps_a_failed_workers_traceback(tmp_path, monkeypatch):
    # WorkerFailed is raised without a traceback; the line that broke is in .error
    from textual.worker import WorkerFailed

    monkeypatch.setattr(gm, "CRASH_LOG", str(tmp_path / "crash.log"))

    def broken_worker():
        return (1).get("x")

    try:
        broken_worker()
    except AttributeError as e:
        gm.log_crash(WorkerFailed(e))
    out = open(gm.CRASH_LOG).read()
    assert "WorkerFailed" in out and "in broken_worker" in out


def test_handle_exception_persists_then_delegates(tmp_path, monkeypatch):
    # An exception in Textual's message pump reaches App._handle_exception, which
    # tears the app down and prints the trace to stderr *after* the terminal is
    # restored -> it scrolls past unread. GmineApp overrides it to log_crash first,
    # then delegate, so the trace is always recoverable from crash.log.
    monkeypatch.setattr(gm, "CRASH_LOG", str(tmp_path / "crash.log"))
    delegated = []
    monkeypatch.setattr(gm.App, "_handle_exception", lambda self, e: delegated.append(e))
    gm.GmineApp()._handle_exception(RuntimeError("pump boom"))
    assert delegated and isinstance(delegated[0], RuntimeError)  # still delegated to super()
    assert "RuntimeError: pump boom" in open(gm.CRASH_LOG).read()  # and persisted first


# ------------------------------------------- optimistic repaint after a write
# Gerrit's index lags the write, so the targeted refresh that follows an action
# answers from the pre-write index and repaints the old value — the action looks
# swallowed. These paint the known-good result from the POST's own 2xx instead.
def test_with_local_votes_replaces_my_previous_vote():
    ch = {
        "number": 1,
        "currentPatchSet": {
            "number": 2,
            "approvals": [
                {"type": "Code-Review", "value": "1", "by": {"username": "me"}},
                {"type": "Verified", "value": "1", "by": {"username": "jenkins"}},
            ],
        },
    }
    out = gm.with_local_votes(ch, {"Code-Review": 2}, "me")
    aps = out["currentPatchSet"]["approvals"]
    mine = [a for a in aps if (a.get("by") or {}).get("username") == "me"]
    assert len(mine) == 1 and mine[0] == {
        "type": "Code-Review",
        "value": "2",
        "by": {"username": "me"},
    }
    # somebody else's vote on another label is untouched
    assert {"type": "Verified", "value": "1", "by": {"username": "jenkins"}} in aps
    # and the original dict is not mutated — the refresh replaces the row wholesale
    assert ch["currentPatchSet"]["approvals"][0]["value"] == "1"


def test_with_local_votes_leaves_other_reviewers_alone():
    ch = {
        "number": 1,
        "currentPatchSet": {
            "number": 2,
            "approvals": [
                {"type": "Code-Review", "value": "2", "by": {"username": "logan.connolly"}}
            ],
        },
    }
    out = gm.with_local_votes(ch, {"Code-Review": -1}, "me")
    by = {(a["by"]["username"], a["value"]) for a in out["currentPatchSet"]["approvals"]}
    assert ("logan.connolly", "2") in by and ("me", "-1") in by


def test_with_local_votes_is_a_noop_without_identity():
    ch = {"number": 1, "currentPatchSet": {"number": 2, "approvals": []}}
    assert gm.with_local_votes(ch, {"Code-Review": 2}, "") is ch
    assert gm.with_local_votes(ch, {}, "me") is ch


def test_with_local_gated_submit_makes_the_row_gating():
    # gated_trigger_ps parses 'Patch Set N:' back out of the message, so the synthetic
    # comment has to carry that prefix or the chip never appears.
    ch = {"number": 1, "currentPatchSet": {"number": 4}, "comments": []}
    out = gm.with_local_gated_submit(ch, "me")
    assert gm.gated_trigger_ps(out) == 4
    assert gm.gated_triggered(out)
    assert ch["comments"] == []  # original untouched


def test_with_local_merged_drops_out_of_open_views():
    ch = {"number": 1, "status": "NEW"}
    assert gm.with_local_merged(ch)["status"] == "MERGED"
    assert ch["status"] == "NEW"


def test_paint_local_votes_updates_the_row_without_a_request(monkeypatch):
    # The whole point: no Gerrit call. refresh_changes is stubbed out so a leak would
    # show up as a failed assertion rather than as traffic.
    calls = []
    monkeypatch.setattr(gm.GmineApp, "refresh_changes", lambda self, nums: calls.append(nums))

    async def body(app, pilot):
        monkeypatch.setattr(app, "_my_username", lambda: "benjamin.knapp")
        num = gm.FAKE_CHANGES[0]["number"]
        # +1, not +2: a +2 would (correctly) arm the auto-snooze rule and take the row
        # off the review tab, which is a different behaviour with its own tests
        app.paint_local_votes([num], {"Code-Review": 1})
        await pilot.pause()
        # read the row the table actually renders: _patch_changes patches tbl.changes
        # (what is on screen), not the _model snapshot behind _bynum
        ch = next(c for _vid, tbl in app._each_table() for c in tbl.changes if c["number"] == num)
        mine = [
            a
            for a in ch["currentPatchSet"]["approvals"]
            if (a.get("by") or {}).get("username") == "benjamin.knapp"
        ]
        assert mine == [{"type": "Code-Review", "value": "1", "by": {"username": "benjamin.knapp"}}]
        assert calls == []  # painted locally, nothing re-fetched

    run(body)


def test_paint_local_keeps_the_comment_counts(monkeypatch):
    # _patch_changes writes whatever extras it is handed into self._unres, so painting
    # with an empty dict would blank 💬/✓ off every row it touches.
    async def body(app, pilot):
        monkeypatch.setattr(app, "_my_username", lambda: "benjamin.knapp")
        num = gm.FAKE_CHANGES[0]["number"]
        vid = next(v for v, *_ in gm.VIEWS if num in app._unres.get(v, {}))
        before = dict(app._unres[vid][num])
        app.paint_local_votes([num], {"Code-Review": 1})  # +1: no auto-snooze in the way
        await pilot.pause()
        assert app._unres[vid][num] == before

    run(body)


def test_targeted_refresh_keeps_my_own_unresolved_threads_mine(monkeypatch):
    # A targeted refresh (vote, reply, submit) rebuilds the extras from the list query,
    # which cannot know who had the last word in a thread. Nothing re-probes on that
    # path, so without carry_probe_state every 💭 flipped back to a 💬 "new for me" and
    # stayed wrong until the next full reload ("reloading a row turns a mine comment
    # into a their comment icon").
    async def body(app, pilot):
        # let startup settle first: a reload landing mid-test replaces _unres[vid]
        # wholesale, which drops the state this test is about to write into it.
        await app.workers.wait_for_complete()
        num = gm.FAKE_CHANGES[0]["number"]
        vid = next(v for v, *_ in gm.VIEWS if num in app._unres.get(v, {}))
        # every view that holds this change, not just the first one in VIEWS order:
        # _extras_for scans self._unres and takes whichever view got there first, and
        # under GMINE_FAKE every view's query returns the same changes. Which view wins
        # is the order the reload workers finished in, so seeding only `vid` made the
        # carry read a different view's untouched extras — the suite's long-standing
        # "targeted refresh drops my 💭" flake, which is this test, not the code.
        for per_view in app._unres.values():
            if num in per_view:
                per_view[num].update(unres=2, unres_mine=2, reply=True)
        ch = next(c for _v, tbl in app._each_table() for c in tbl.changes if c["number"] == num)
        # exactly what extras_map() hands back: the bulk counts, probed fields at default
        fresh = {num: {"unres": 2, "unres_mine": 0, "reply": False, "conflict": True}}
        app._patch_changes([ch], fresh)
        # read the result WITHOUT yielding first: _patch_changes is synchronous, while a
        # pause here hands the loop to whatever reload is still queued — and _apply
        # replaces _unres[vid] wholesale, which is the state this test just wrote. That
        # pause was the whole flake; it surfaced whenever startup got slower (another
        # sample change, another background probe) and looked exactly like a carry bug.
        ex = app._unres[vid][num]
        assert (ex["unres_mine"], ex["reply"]) == (2, True)  # carried, not reset
        assert ex["conflict"] is True  # probed fresh on this path — must not carry
        cell = next(
            tbl for _v, tbl in app._each_table() if any(c["number"] == num for c in tbl.changes)
        )._row(ch, fresh)[8]
        assert "💬" not in cell.plain and "💭2" in cell.plain

    run(body)


def test_submit_paints_the_chain_merged_before_the_refetch(monkeypatch):
    # The row must stop looking open the moment the submit's 2xx is in — the refresh
    # that follows would otherwise repaint it open again from the lagging index.
    async def body(app, pilot):
        painted = []
        monkeypatch.setattr(gm, "FAKE", False)
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b: None))
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(type(app), "refresh_changes", lambda self, nums: None)
        monkeypatch.setattr(type(app), "offer_jira_close", lambda self, nums: None)
        monkeypatch.setattr(type(app), "paint_local", lambda self, patched: painted.extend(patched))
        app._model = {"mine": [{"number": 5, "dependsOn": [{"number": 4}]}, {"number": 4}]}
        app._expanded = {}
        app._submit(5)
        await app.workers.wait_for_complete()
        assert {c["number"] for c in painted} == {5, 4}  # the parent lands too
        assert all(c["status"] == "MERGED" for c in painted)

    run(body)


def test_gated_submit_paints_the_gating_chip_before_the_refetch(monkeypatch):
    async def body(app, pilot):
        painted = []
        monkeypatch.setattr(gm, "FAKE", False)
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b: None))
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(type(app), "refresh_changes", lambda self, nums: None)
        monkeypatch.setattr(type(app), "offer_jira_close", lambda self, nums: None)
        monkeypatch.setattr(type(app), "paint_local", lambda self, patched: painted.extend(patched))
        app._model = {"mine": [{"number": 5, "currentPatchSet": {"number": 2}, "comments": []}]}
        app._expanded = {}
        app._gated_submit(5)
        await app.workers.wait_for_complete()
        assert [c["number"] for c in painted] == [5]
        assert gm.gated_triggered(painted[0])  # the row now reads " gating "

    run(body)


def test_gated_submit_hands_off_the_whole_open_chain(monkeypatch):
    # an otter babysitter or gogootter pushing into the chain mid-run would knock the
    # gated run over: parent and child both go hands off, a merged ancestor does not
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "hands_off": {1}})
    saved = []
    monkeypatch.setattr(gm, "save_triage", lambda t: saved.append(set(t["hands_off"])))

    async def body(app, pilot):
        monkeypatch.setattr(gm, "FAKE", False)
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b: None))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(type(app), "paint_local", lambda self, patched: None)
        monkeypatch.setattr(type(app), "refresh_changes", lambda self, nums: None)
        monkeypatch.setattr(type(app), "offer_jira_close", lambda self, nums: None)
        app._model = {
            "mine": [
                {"number": 6, "status": "NEW", "dependsOn": [{"number": 5}]},
                {
                    "number": 5,
                    "status": "NEW",
                    "dependsOn": [{"number": 4}],
                    "neededBy": [{"number": 6}],
                },
                {"number": 4, "status": "NEW", "dependsOn": [{"number": 3}]},
                {"number": 3, "status": "MERGED", "neededBy": [{"number": 4}]},
                {"number": 9, "status": "NEW"},
            ]
        }
        app._expanded = {}
        app._gated_submit(5)
        await app.workers.wait_for_complete()
        assert saved == [{1, 4, 5, 6}]
        # the run doesn't carry the child: remembered, to lift it once 5 merges
        assert gm.TRIAGE["gated_off"] == {"5": [6]}

    run(body)


def test_direct_submit_leaves_automation_alone(monkeypatch):
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "hands_off": set()})
    saved = []
    monkeypatch.setattr(gm, "save_triage", lambda t: saved.append(set(t["hands_off"])))

    async def body(app, pilot):
        monkeypatch.setattr(gm, "FAKE", False)
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b=None: None))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(type(app), "paint_local", lambda self, patched: None)
        monkeypatch.setattr(type(app), "refresh_changes", lambda self, nums: None)
        monkeypatch.setattr(type(app), "offer_jira_close", lambda self, nums: None)
        app._model = {"mine": [{"number": 5, "status": "NEW"}, {"number": 9, "status": "NEW"}]}
        app._expanded = {}
        app._submit(5)
        app._bulk_submit([9], [])
        await app.workers.wait_for_complete()
        assert saved == []
        assert gm.TRIAGE["hands_off"] == set()

    run(body)


def test_run_app_logs_base_exception(tmp_path, monkeypatch):
    # A BaseException that is not an Exception (asyncio.CancelledError is the real
    # one) escapes App.run() past every in-app handler: Python's default hook prints
    # the traceback and exits, and crash.log stays empty — "it crashed but there is
    # no trace", which is undiagnosable once the terminal window is closed.
    monkeypatch.setattr(gm, "CRASH_LOG", str(tmp_path / "crash.log"))

    class Boom:
        def run(self):
            raise asyncio.CancelledError("cancelled mid-run")

    with pytest.raises(BaseException):
        gm.run_app(Boom)
    assert "CancelledError" in open(gm.CRASH_LOG).read()


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_run_app_does_not_log_ordinary_quits(exc, tmp_path, monkeypatch):
    # Ctrl-C and an explicit exit are how the app normally ends; logging them would
    # bury real crashes under noise.
    monkeypatch.setattr(gm, "CRASH_LOG", str(tmp_path / "crash.log"))

    class Quit:
        def run(self):
            raise exc()

    with pytest.raises(exc):
        gm.run_app(Quit)
    # no traceback — just the one-line exit breadcrumb that tells a quit from a crash
    lines = open(gm.CRASH_LOG).read().splitlines()
    assert len(lines) == 1 and " exit: " + exc.__name__ in lines[0]
    assert "Traceback" not in lines[0]


def test_run_app_leaves_a_breadcrumb_on_a_normal_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "CRASH_LOG", str(tmp_path / "crash.log"))

    class Done:
        return_code = 0

        def run(self):
            pass

    gm.run_app(Done)
    assert "exit: normal (return_code=0)" in open(gm.CRASH_LOG).read()


def test_detail_render_crash_is_non_fatal(tmp_path, monkeypatch):
    # A bug while rendering the detail pane must not kill the whole app: it is logged
    # to crash.log, the sig is reset so the next render retries, and the session lives.
    monkeypatch.setattr(gm, "CRASH_LOG", str(tmp_path / "crash.log"))

    async def body(app, pilot):
        def boom():
            raise RuntimeError("detail kaboom")

        monkeypatch.setattr(app, "_render_detail_body", boom)
        app._det_sig = ("stale",)
        app._render_detail()  # must return normally, not propagate
        await pilot.pause()
        assert app._det_sig is None  # forced re-render next time
        assert "RuntimeError: detail kaboom" in open(gm.CRASH_LOG).read()

    run(body)


def test_notify_defaults_to_markup_off(monkeypatch):
    # GmineApp.notify must flip Textual's markup default to False. A message like a
    # subprocess.TimeoutExpired str() embeds the ssh command list ['ssh', '-p', ...];
    # with markup on those [...] parse as content markup and the toast render raises
    # MarkupError during layout, killing the app.
    captured = {}
    monkeypatch.setattr(
        gm.App, "notify", lambda self, message, **kw: captured.update(message=message, **kw)
    )
    gm.GmineApp().notify("search: Command '['ssh', '-p']' timed out after 40 seconds")
    assert captured["markup"] is False
    assert captured["message"] == "search: Command '['ssh', '-p']' timed out after 40 seconds"


def test_notify_with_bracketed_text_survives_render():
    # End-to-end: pushing the real crash message through a rendered toast must not
    # raise. Reproduces the 2026-07-07 crash (MarkupError from a 40s query timeout).
    async def body(app, pilot):
        app.notify(
            "search: Command '['ssh', '-p', '29418', 'x@review.lan.tribe29.com', "
            "'gerrit', 'query']' timed out after 40 seconds",
            severity="error",
        )
        await pilot.pause()
        await pilot.pause()  # force the toast to render + lay out
        assert app.is_running  # survived the layout pass (markup off -> no crash)

    run(body)


def test_update_title_survives_dismissed_screen():
    # The diff title is refreshed from load_files(), which can run in a @work worker
    # after the DiffScreen was dismissed -> query_one('#difftitle') raises NoMatches.
    # It must be swallowed, not propagate and kill the worker (crash 2026-07-07 14:09).
    scr = gm.DiffScreen.__new__(gm.DiffScreen)
    scr.base, scr.target, scr.ps, scr.num = None, 2, 2, 138557
    scr.change = {"subject": "x"}
    scr.files = ["/COMMIT_MSG", "a.py"]
    scr.reviewed = set()

    def boom(*a, **k):
        raise gm.NoMatches("difftitle gone")

    scr.query_one = boom
    scr._update_title()  # must return normally, not raise


def _title_of(target: int, ps: int):
    """The diff title as (plain text, styles) for a target/latest patchset pair."""
    scr = gm.DiffScreen.__new__(gm.DiffScreen)
    scr.base, scr.target, scr.ps, scr.num = None, target, ps, 150408
    scr.change = {"subject": "x"}
    scr.files = ["/COMMIT_MSG", "a.py"]
    scr.reviewed = set()
    got: dict[str, Text] = {}
    scr.query_one = lambda *a, **k: type(
        "S", (), {"update": lambda _s, t: got.setdefault("t", t)}
    )()
    scr._update_title()
    t = got["t"]
    return t.plain, [str(sp.style) for sp in t.spans]


def test_title_shows_which_patchset_of_how_many():
    # a lone "PS2" reads as authoritative: reviewing PS2 of 6 means commenting on code
    # the author already replaced (#150408 — the reviewer was told "are you looking at a
    # different commit?"). The span is red as long as you are not on the latest.
    plain, styles = _title_of(target=2, ps=6)
    assert "[parent → PS2/6]" in plain
    assert any("red" in s for s in styles)

    plain, styles = _title_of(target=6, ps=6)
    assert "[parent → PS6/6]" in plain
    assert not any("red" in s for s in styles)

    plain, _ = _title_of(target=1, ps=1)  # single patchset: no /n noise
    assert "[parent → PS1]" in plain


def _bare_diff_screen(ps: int = 2):
    scr = gm.DiffScreen.__new__(gm.DiffScreen)
    scr.base, scr.target, scr.ps, scr.num = None, ps, ps, 150408
    scr._files_ps = ps
    scr.change = {
        "number": 150408,
        "subject": "x",
        "currentPatchSet": {"number": ps, "files": [{"file": "a.py"}]},
    }
    scr.files = ["/COMMIT_MSG", "a.py"]
    scr.reviewed = set()
    scr.notes = []
    scr.notify = lambda m, **k: scr.notes.append(str(m))
    scr.query_one = lambda *a, **k: type("S", (), {"update": lambda _s, t: None})()
    return scr


def test_note_change_warns_about_a_newer_patchset_without_moving_the_view():
    # the periodic reload is suppressed while a modal (the diff view) is on top, so a
    # diff left open kept showing the patchset it opened with — #150408 was reviewed at
    # PS2 while the author pushed PS3-6, and the comments landed on replaced code
    scr = _bare_diff_screen(ps=2)
    fresh = {
        "number": 150408,
        "subject": "x",
        "currentPatchSet": {"number": 6, "files": [{"file": "b.py"}]},
    }

    assert scr.note_change(fresh) is True
    assert scr.ps == 6 and scr._files_ps == 6
    assert scr.target == 2  # the view does NOT move on its own
    assert scr.files == ["/COMMIT_MSG", "a.py"]  # nor does the file list under the cursor
    assert any("PS6" in n and "PS2" in n for n in scr.notes)

    scr.notes.clear()
    assert scr.note_change(fresh) is False  # same patchset again: no second warning
    assert scr.notes == []


def _patch_screen_app(monkeypatch):
    """`app` is a read-only property on a Textual screen — patch it on the class."""
    app = type("A", (), {"call_from_thread": lambda _s, fn, *a, **k: fn(*a, **k)})()
    monkeypatch.setattr(gm.DiffScreen, "app", property(lambda self: app))
    return app


def test_file_list_shortcut_follows_the_list_it_describes(monkeypatch):
    # load_files reuses the change's embedded file list instead of asking the server,
    # but only for the patchset that list actually describes: comparing against self.ps
    # served the OLD file set as soon as a newer patchset was learned about
    scr = _bare_diff_screen(ps=2)
    got, server = [], []
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(
        gm,
        "rest_file_list",
        _as_coro(lambda num, target, base: server.append((num, target, base)) or ["b.py"]),
    )
    _patch_screen_app(monkeypatch)
    scr._set_files = _as_coro(lambda files: got.append(files))

    asyncio.run(gm.DiffScreen.load_files.__wrapped__(scr))  # target 2 == _files_ps 2
    assert server == [] and got == [["/COMMIT_MSG", "a.py"]]  # embedded list, no request

    got.clear()
    scr.note_change(
        {
            "number": 150408,
            "subject": "x",
            "currentPatchSet": {"number": 6, "files": [{"file": "b.py"}]},
        }
    )
    scr.target = 2  # still reading PS2 of 6
    asyncio.run(gm.DiffScreen.load_files.__wrapped__(scr))
    assert server == [(150408, 2, None)]  # PS2's real file set, from Gerrit
    assert got == [["/COMMIT_MSG", "b.py"]]


def test_collapsed_runs_say_how_much_they_hide():
    # a bare ⋮ is why a reviewer called an import dead on #150408: the import moved
    # modules, so the usage 77 lines below is NOT a changed line and falls outside the
    # ±CTX window — and nothing on screen said there was more file, or which key shows it
    entries = (
        [("ctx", i, i, f"line {i}") for i in range(1, 27)]
        + [("add", None, 27, "  RequestedLimit,")]
        + [("ctx", i, i, f"line {i}") for i in range(28, 231)]
    )

    lines, refs = gm.collapse_entries(entries, full=False)
    assert len(lines) == len(refs)
    skips = [t for k, t in lines if k == "skip"]
    assert len(skips) == 2  # one before, one after the window
    assert skips[0].startswith("⋮  16 lines") and "f = full file" in skips[0]
    assert skips[1].startswith("⋮  193 lines")  # the tail is closed, not dropped
    assert not any("line 104" in t for _k, t in lines)

    lines, _ = gm.collapse_entries(entries, full=True)
    assert any("line 104" in t for _k, t in lines)  # f shows it
    assert not any(k == "skip" for k, _t in lines)


def test_a_server_collapsed_gap_reports_its_own_size():
    # context=ALL should mean no gaps, but if one arrives it must not look like a
    # client-side collapse the f key can open
    lines, _ = gm.collapse_entries(
        [("ctx", 1, 1, "a"), ("gap", 2, 2, 40), ("ctx", 42, 42, "b")], full=True
    )
    assert any(k == "skip" and "40 lines not sent by the server" in t for k, t in lines)


def test_recheck_reports_when_the_patchset_has_not_moved(monkeypatch):
    scr = _bare_diff_screen(ps=2)
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm, "gerrit_query", _as_coro(lambda q: [dict(scr.change)]))
    _patch_screen_app(monkeypatch)

    asyncio.run(gm.DiffScreen.action_recheck.__wrapped__(scr))  # the undecorated worker body

    assert any("up to date" in n for n in scr.notes)
    assert scr.ps == 2


def test_gerrit_query_rows_are_the_json_gmine_keeps(monkeypatch):
    # ssh_query validates the rows into models; the rest of gmine (rows, state.json)
    # works on the JSON, so gerrit_query hands that on, spelled as the server did
    from cmk_dev_lib.gerrit.remote import QueryChange

    row = {"number": 7, "project": "p", "branch": "master", "id": "I7", "subject": "s",
           "status": "NEW", "owner": {"username": "me"}, "lastUpdated": 5,
           "currentPatchSet": {"number": 2, "revision": "r", "approvals": []},
           "commitMessage": "m"}  # fmt: skip
    monkeypatch.setattr(gm, "FAKE", False)

    async def query(remote, q):
        return [QueryChange.model_validate(row)]

    monkeypatch.setattr(gm, "ssh_query", query)
    rows = asyncio.run(gm.gerrit_query("change:7"))
    assert rows == [row] and rows[0]["currentPatchSet"]["number"] == 2


def test_gerrit_query_raises_on_failure(monkeypatch):
    # a network failure must RAISE, not return [] (which would look like an empty
    # reload and reset the notification baseline -> refire-everything on recovery)
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(
        gm, "remote", lambda: gm.GerritRemote(user="x", host="h", port=1, project="p")
    )

    async def refused(remote, query):
        from cmk_dev_lib.gerrit.remote import GerritQueryError

        raise GerritQueryError("gerrit query failed (255): Connection refused")

    logged = []
    monkeypatch.setattr(gm, "ssh_query", refused)
    monkeypatch.setattr(gm, "netlog", lambda kind, what, ms=0.0, note="": logged.append(note))
    with pytest.raises(RuntimeError, match="Connection refused"):
        asyncio.run(gm.gerrit_query("status:open"))
    assert logged == ["✗ GerritQueryError"]


def test_gerrit_query_gives_up_after_ssh_timeout(monkeypatch):
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(
        gm, "remote", lambda: gm.GerritRemote(user="x", host="h", port=1, project="p")
    )

    async def slow(remote, query):
        await asyncio.sleep(5)

    logged = []
    monkeypatch.setattr(gm, "ssh_query", slow)
    monkeypatch.setattr(gm, "netlog", lambda kind, what, ms=0.0, note="": logged.append(note))
    with pytest.raises(gm.QueryTimeoutError, match=r"0\.05s"):
        asyncio.run(gm.gerrit_query("status:open", timeout=0.05))
    assert logged == ["✗ timeout"]


def test_a_timed_out_view_keeps_its_rows_marked_stale(monkeypatch):
    from textual.widgets import TabbedContent

    async def body(app, pilot):
        await app.workers.wait_for_complete()
        before = [c["number"] for c in app._model["mine"]]
        real = gm.gerrit_query

        async def mine_times_out(query, *, timeout=None):
            assert timeout == gm.SSH_TIMEOUT
            if query == app._view_query("mine"):
                raise gm.QueryTimeoutError("ssh query timed out after 15s")
            return await real(query, timeout=timeout)

        monkeypatch.setattr(gm, "gerrit_query", mine_times_out)
        app.refresh_all(silent=True)
        await app.workers.wait_for_complete()
        tab = app.query_one(TabbedContent).get_tab("mine")
        assert "⏳" in str(tab.label)
        assert [c["number"] for c in app._model["mine"]] == before
        monkeypatch.setattr(gm, "gerrit_query", real)
        app.refresh_all(silent=True)
        await app.workers.wait_for_complete()
        assert "⏳" not in str(tab.label)

    run(body)


def test_a_timed_out_row_refresh_marks_the_row_stale_until_fresh_data(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        tbl = app.query_one("#tbl-mine", gm.ChangeTable)
        n = tbl.changes[0]["number"]
        real = gm.gerrit_query

        async def times_out(query, *, timeout=None):
            assert timeout == gm.SSH_TIMEOUT
            raise gm.QueryTimeoutError("ssh query timed out after 15s")

        monkeypatch.setattr(gm, "gerrit_query", times_out)
        app.refresh_changes([n])
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert str(tbl.get_cell(str(n), tbl._col_keys[0])) == "⏳"
        tbl.render_rows(app._unres.get("mine", {}))
        tbl.update_change(tbl.changes[0], {})
        tbl.selected.add(n)
        tbl._paint_sel(n)
        tbl.selected.discard(n)
        tbl._paint_sel(n)
        assert str(tbl.get_cell(str(n), tbl._col_keys[0])) == "⏳"
        monkeypatch.setattr(gm, "gerrit_query", real)
        app.refresh_all(silent=True)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert n not in app._stale_rows
        assert str(tbl.get_cell(str(n), tbl._col_keys[0])) != "⏳"

    run(body)


def test_a_reply_mark_does_not_outlive_the_last_open_thread():
    old = {7: {"reply": True, "unres_mine": 2}, 8: {"reply": True, "unres_mine": 1}}
    fresh = {7: {"unres": 0}, 8: {"unres": 3}}
    gm.carry_probe_state(old, fresh)
    assert (fresh[7]["reply"], fresh[7]["unres_mine"]) == (False, 0)
    assert (fresh[8]["reply"], fresh[8]["unres_mine"]) == (True, 1)


def test_highlight_only_visible_lines():
    # collapsed diff must highlight only the displayed lines, not the whole file
    # (full-file lexing of a big file hogs the GIL and freezes file navigation)
    entries = []
    for i in range(1, 2001):
        code = f"x_{i} = f({i})"
        if i == 1000:
            entries.append(("del", i, None, code))
            entries.append(("add", None, i, code.replace("f(", "g(")))
        else:
            entries.append(("ctx", i, i, code))
    lines, refs = gm.collapse_entries(entries, full=False)
    keep = {r for r in refs if r is not None}
    old_hl, new_hl = gm.highlight_full(entries, "x.py", keep)
    # only the kept lines are lexed -> dicts are small, not ~2000 entries
    assert len(new_hl) <= len(keep) + 2
    assert len(new_hl) < 100
    # a displayed line is still highlighted; an off-screen line is not
    shown = next(no for side, no in keep if side == "new")
    assert new_hl.get(shown) is not None
    assert new_hl.get(1) is None  # line 1 is collapsed away
    # full=True still lexes everything
    of, nf = gm.highlight_full(entries, "x.py", None)
    assert len(nf) > 1500


def test_highlight_resolves_ambiguous_lexers():
    # filename alone guesses \'default\' for .h/.hpp/.cc (and won\'t pick kotlin);
    # passing the code disambiguates -> real C/C++/Rust highlighting
    def colored(path, code):
        ents = [("ctx", i + 1, i + 1, ln) for i, ln in enumerate(code.split("\n"))]
        _, new = gm.highlight_full(ents, path, None)
        return sum(
            1
            for t in new.values()
            for sp in t.spans
            if not isinstance(sp.style, str) and getattr(sp.style, "color", None)
        )

    assert colored("x.h", "#include <stdio.h>\nint add(int a, int b);") > 1
    assert colored("x.hpp", "class Foo {\npublic:\n  int bar() const;\n};") > 1
    assert colored("x.cc", "void f() { return; }") > 1
    assert colored("x.rs", "fn main() {\n    let x: i32 = 1;\n}") > 1


def test_highlight_full_file_for_context_lexers():
    # a change deep in a Vue <script> (whose <script> tag is collapsed away) must still
    # highlight as code when the whole file is lexed (keep=None), not white
    src = ["<template>", "  <div/>", "</template>", "", '<script lang="ts">']
    src += [f"const v{i} = ref({i})" for i in range(40)] + ["</script>"]
    ents = [("ctx", i + 1, i + 1, ln) for i, ln in enumerate(src)]
    _, new = gm.highlight_full(ents, "x.vue", None)  # full-file lex
    deep = new.get(30)  # a JS line far below <script>
    assert deep is not None
    assert (
        sum(
            1
            for sp in deep.spans
            if not isinstance(sp.style, str) and getattr(sp.style, "color", None)
        )
        > 1
    )


def test_gmine_cmd_prefers_the_installed_command(tmp_path, monkeypatch, capsys):
    # launchers must survive upgrades, so they call the installed `gmine` on $PATH, not
    # the module file inside a (tool) venv that the next install replaces
    import shutil

    exe = tmp_path / "gmine"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setattr(gm.sys, "argv", [str(exe), "--install-desktop"])
    monkeypatch.setattr(shutil, "which", lambda name: "/home/u/.local/bin/gmine")
    assert gm.gmine_cmd(warn=True) == ["/home/u/.local/bin/gmine"]
    assert capsys.readouterr().out == ""  # installed: nothing to warn about
    # not installed (uvx): the entry point it ran from, with a warning for launchers
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert gm.gmine_cmd() == [str(exe)] and capsys.readouterr().out == ""
    assert gm.gmine_cmd(warn=True) == [str(exe)]
    assert "gmine is not installed" in capsys.readouterr().out
    monkeypatch.setattr(gm.sys, "argv", ["/some/pytest"])  # a checkout: python + file
    assert gm.gmine_cmd() == [gm.sys.executable, "-m", "gmine"]


def test_install_desktop_launches_the_gmine_command(tmp_path, monkeypatch, capsys):
    exe = tmp_path / "bin" / "gmine"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gm.sys, "argv", [str(exe), "--install-desktop"])
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/foot" if name == "foot" else None)
    monkeypatch.setattr(gm.subprocess, "run", lambda *a, **k: None)
    gm.install_desktop(autostart=True)
    for d in ("local/share/applications", "config/autostart"):
        text = (tmp_path / f".{d}" / gm.DESKTOP_ID).read_text()
        (exec_line,) = [ln for ln in text.splitlines() if ln.startswith("Exec=")]
        # foot is started by `gmine --window`, which knows the last zoom
        assert exec_line in (f"Exec={exe} --window", f'Exec=bash -c "sleep 8; exec {exe} --window"')


@pytest.mark.parametrize(
    ("written", "size", "spec"),
    [
        ("monospace:size=8", 9.5, "monospace:size=9.5"),
        ("monospace", 9, "monospace:size=9"),  # no size: foot's default is the base
        ("Iosevka:weight=bold:size=10", 12, "Iosevka:weight=bold:size=12"),
        ("Iosevka:size=10,Noto Color Emoji:size=8", 12, "Iosevka:size=12,Noto Color Emoji:size=9.6"),
        ("Iosevka:size=10,Noto Color Emoji", 12, "Iosevka:size=12,Noto Color Emoji"),
    ],
)  # fmt: skip
def test_the_font_keeps_its_options_and_fallbacks(monkeypatch, written, size, spec):
    # only the sizes change: other fontconfig options and fallbacks stay as written
    monkeypatch.setattr(gm, "TERMINAL_FONT", written)
    assert gm.font_spec(size) == spec


def test_a_saved_zoom_counts_while_the_config_names_its_size(monkeypatch):
    # a zoom from 10 is kept while terminal_font says 10; changing the config resets it
    monkeypatch.setattr(gm, "LAYOUT", {"font_size": 11.5, "font_size_from": 10.0})
    monkeypatch.setattr(gm, "TERMINAL_FONT", "Iosevka:size=10")
    assert gm.window_size() == 11.5
    monkeypatch.setattr(gm, "TERMINAL_FONT", "Iosevka:size=9")
    assert gm.window_size() == 9.0


def test_the_window_starts_foot_with_the_options_gmine_got(monkeypatch):
    # the launcher's foot, at the remembered size; the gmine inside gets the other
    # options and hears which size it was started at
    started = {}
    monkeypatch.setattr(gm.os, "environ", {})
    monkeypatch.setattr(gm, "TERMINAL_FONT", "Iosevka:size=10")
    monkeypatch.setattr(gm, "LAYOUT", {"font_size": 11.5, "font_size_from": 10.0})
    monkeypatch.setattr(gm, "gmine_cmd", lambda warn=False: ["/bin/gmine"])
    monkeypatch.setattr(gm.os, "execvp", lambda f, argv: started.update(argv=argv))
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/foot")
    gm.launch_window(["--net-log"])
    argv = started["argv"]
    assert argv[:5] == [
        "foot", "--app-id=gmine-tui", "--maximized", "--title=gmine", "--font=Iosevka:size=11.5"
    ]  # fmt: skip
    assert argv[-1].startswith("/bin/gmine --net-log || ")  # held open after a crash
    assert gm.os.environ[gm.FONT_SIZE_ENV] == "11.5"


def test_the_window_without_foot_says_so(monkeypatch):
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(gm.os, "execvp", lambda *a: pytest.fail("exec without foot"))
    with pytest.raises(SystemExit, match="needs foot"):
        gm.launch_window()


def test_a_zoom_is_remembered_from_the_cell_size(monkeypatch):
    # foot doesn't report its font size; a zoom scales the cell, in 0.5-point steps
    saved = []
    monkeypatch.setattr(gm, "LAYOUT", {})
    monkeypatch.setattr(gm, "TERMINAL_FONT", "monospace:size=8")
    monkeypatch.setattr(gm, "save_layout", lambda: saved.append(dict(gm.LAYOUT)))
    zoom = gm.ZoomMemo(8.0, (9.0, 18.0))
    assert zoom.update((9.0, 18.0)) is None  # a plain resize: same cell
    assert zoom.update((9.5, 19.0)) == 8.5  # one Ctrl+Plus
    assert zoom.update((10.0, 20.0)) == 9.0  # and another
    assert saved[-1] == {"font_size": 9.0, "font_size_from": 8.0}
    assert zoom.update(None) is None  # a terminal without pixel sizes: nothing to learn
    assert gm.ZoomMemo(8.0, None).update((10.0, 20.0)) is None


def test_another_monitor_is_not_a_zoom(monkeypatch):
    # a 2x monitor doubles the cell without any zoom: the size stays, the reference moves
    monkeypatch.setattr(gm, "LAYOUT", {})
    monkeypatch.setattr(gm, "save_layout", lambda: None)
    zoom = gm.ZoomMemo(8.0, (9.0, 18.0))
    assert zoom.update((18.0, 36.0)) is None and "font_size" not in gm.LAYOUT
    assert zoom.update((19.0, 38.0)) == 8.5  # a zoom there still counts


def test_key_presets_only_name_actions_of_their_scope():
    # a typo'd action in a preset would silently do nothing
    scopes = {
        "list": gm.GmineApp.BINDINGS + gm.ChangeTable.BINDINGS,
        "diff": gm.DiffScreen.BINDINGS,
        "log": gm.HistoryScreen.BINDINGS,
        "vote": gm.VoteScreen.BINDINGS,
        "comment": gm.CommentScreen.BINDINGS,
        "editmsg": gm.EditMessageScreen.BINDINGS,
    }
    for name, preset in gm.KEY_PRESETS.items():
        for target in preset:
            scope, _, action = target.rpartition(".")
            assert scope in scopes, f"{name}: {target} needs a scope"
            actions = {b.action.split("(")[0] for b in scopes[scope]}
            assert action in actions, f"{name}: no action {action!r} in {scope}"


def test_vim_preset_keeps_the_default_keys_and_frees_the_letters_it_takes(monkeypatch):
    monkeypatch.setattr(gm, "KEYMAP", dict(gm.KEY_PRESETS["vim"]))
    table = {b.action: b.key for b in gm.remap_keys(gm.ChangeTable.BINDINGS, "list")}
    assert table["cursor_down"] == "j,down" and table["to_top"] == "g,ctrl+shift+up"
    app = {b.action: b.key for b in gm.remap_keys(gm.GmineApp.BINDINGS, "list")}
    assert (app["jenkins"], app["history"], app["open"]) == ("i", "H", "W")
    assert gm._pretty_key("right_curly_bracket,ctrl+down") == "} Ctrl+down"


@pytest.mark.parametrize("preset", sorted(gm.KEY_PRESETS))
def test_key_presets_bind_no_key_to_two_actions(preset, monkeypatch):
    monkeypatch.setattr(gm, "KEYMAP", dict(gm.KEY_PRESETS[preset]))
    for scope, lists in {
        "list": (gm.ChangeTable.BINDINGS, gm.GmineApp.BINDINGS),
        "diff": (gm.DiffScreen.BINDINGS,),
    }.items():
        owner: dict[str, str] = {}
        for bindings in lists:
            for b in gm.remap_keys(bindings, scope):
                for k in b.key.split(","):
                    assert owner.setdefault(k, b.action) == b.action, (
                        f"{preset}/{scope}: {k} is {owner[k]} and {b.action}"
                    )


def test_vim_preset_j_moves_the_cursor(monkeypatch):
    monkeypatch.setattr(gm, "open_url", lambda url: None)  # j is Jenkins without the preset
    monkeypatch.setattr(gm, "KEYMAP", dict(gm.KEY_PRESETS["vim"]))
    for cls in (gm.ChangeTable, gm.GmineApp):  # Textual merges BINDINGS at class creation
        monkeypatch.setattr(cls, "BINDINGS", gm.remap_keys(cls.BINDINGS, "list"))
        monkeypatch.setattr(cls, "_merged_bindings", cls._merge_bindings())

    async def body(app, pilot):
        t = app.active_table()
        t.focus()
        t.move_cursor(row=0)
        await pilot.press("j")
        await pilot.pause()
        assert t.cursor_row == 1
        await pilot.press("k")
        await pilot.pause()
        assert t.cursor_row == 0

    run(body)


def test_locked_branches_parses_submit_block(monkeypatch):
    # a branch is "locked" when its exact ref has a submit BLOCK rule; ALLOW or a
    # wildcard pattern does not count
    gm.NET.locked.invalidate()
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(
        gm, "remote", lambda: gm.GerritRemote(user="u", host="h", port=1, project="check_mk")
    )
    _fake_gerrit(
        monkeypatch,
        get=_as_coro(
            lambda path: {
                "local": {
                    "refs/heads/master": {
                        "permissions": {"submit": {"rules": {"g": {"action": "BLOCK"}}}}
                    },
                    "refs/heads/2.3.0": {
                        "permissions": {"submit": {"rules": {"g": {"action": "ALLOW"}}}}
                    },
                    "refs/heads/release/*": {
                        "permissions": {"submit": {"rules": {"g": {"action": "BLOCK"}}}}
                    },
                }
            }
        ),
    )
    assert asyncio.run(gm.NET.locked_branches()) == {"master"}


# --------------------------------------------------------------- request budget
# Every one of these guards a cache that exists purely to keep gmine off the
# network; a regression here is invisible in the UI but multiplies REST traffic.
def test_locked_branches_cached(monkeypatch):
    # the access map is re-read at most once per LOCKED_TTL; force= bypasses it
    calls = []
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(
        gm, "remote", lambda: gm.GerritRemote(user="u", host="h", port=1, project="p")
    )
    _fake_gerrit(monkeypatch, get=_as_coro(lambda path: calls.append(path) or {"local": {}}))
    gm.NET.locked.invalidate()
    try:
        asyncio.run(gm.NET.locked_branches())
        asyncio.run(gm.NET.locked_branches())
        assert len(calls) == 1  # second answer came from the cache
        asyncio.run(gm.NET.locked_branches(force=True))  # manual Ctrl+R re-reads
        assert len(calls) == 2
    finally:
        gm.NET.locked.invalidate()


def test_changes_with_drafts_cached_and_invalidated(monkeypatch):
    calls = []
    _fake_gerrit(monkeypatch, get=_as_coro(lambda path: calls.append(path) or [{"_number": 7}]))
    gm.NET.drafts.invalidate()
    try:
        assert asyncio.run(gm.NET.changes_with_drafts()) == {7}
        assert asyncio.run(gm.NET.changes_with_drafts()) == {7}
        assert len(calls) == 1  # within DRAFTS_TTL: no second query
        gm.NET.drafts.invalidate()  # a draft was written -> re-ask
        assert asyncio.run(gm.NET.changes_with_drafts()) == {7}
        assert len(calls) == 2

        def boom(path):
            raise RuntimeError("offline")

        _fake_gerrit(monkeypatch, get=_as_coro(boom))
        assert asyncio.run(gm.NET.changes_with_drafts(force=True)) == {
            7
        }  # keep last-known on failure
    finally:
        gm.NET.drafts.invalidate()


def test_changes_with_drafts_dedupes_concurrent_reloads(monkeypatch):
    # the views reload in parallel: without a lock all three miss the cold cache at
    # once and the global has:draft query runs three times per reload (measured)
    calls = []

    async def slow_rest(path):
        calls.append(path)
        await asyncio.sleep(0.05)  # long enough for the others to pile in
        return [{"_number": 7}]

    async def three_reloads():
        return await asyncio.gather(*(gm.NET.changes_with_drafts() for _ in range(3)))

    _fake_gerrit(monkeypatch, get=slow_rest)
    gm.NET.drafts.invalidate()
    try:
        assert asyncio.run(three_reloads()) == [{7}, {7}, {7}]
        assert len(calls) == 1  # one query, three callers served
    finally:
        gm.NET.drafts.invalidate()


def test_changes_with_drafts_expires_after_ttl(monkeypatch):
    # the ✎ set is cached for drafts_ttl; past it the query runs again (drafts made
    # outside gmine — web UI, automation — are the only way it can go stale)
    calls = []
    _fake_gerrit(monkeypatch, get=_as_coro(lambda path: calls.append(path) or [{"_number": 7}]))
    monkeypatch.setattr(gm, "DRAFTS_TTL", 120.0)
    gm.NET.drafts.invalidate()
    try:
        assert asyncio.run(gm.NET.changes_with_drafts()) == {7}
        assert len(calls) == 1
        # pretend the cached answer was written just inside, then just outside, the TTL
        stamp, key, nums = gm.NET.drafts._value
        gm.NET.drafts._value = (stamp - 119.0, key, nums)
        assert asyncio.run(gm.NET.changes_with_drafts()) == {7}
        assert len(calls) == 1  # still fresh
        gm.NET.drafts._value = (stamp - 121.0, key, nums)
        assert asyncio.run(gm.NET.changes_with_drafts()) == {7}
        assert len(calls) == 2  # expired -> re-asked
    finally:
        gm.NET.drafts.invalidate()


def test_config_sample_lines_are_uncommentable():
    # the sample is a template people uncomment. A line that isn't valid TOML on its
    # own is a trap: _load_config discards the WHOLE file on a parse error, so one bad
    # example silently reverts every other key to its default. (ticket_pattern was
    # exactly this — "(?:CMK|SUP)-\d+" is an illegal escape in a TOML basic string.)
    import re
    import tomllib

    bad = []
    for line in gm.CONFIG_SAMPLE.splitlines():
        m = re.match(r"^#\s*((?:[A-Za-z_][\w-]*|\"[^\"]+\")\s*=.*)$", line)
        if not m:
            continue
        try:
            tomllib.loads(m.group(1))
        except tomllib.TOMLDecodeError as e:
            bad.append(f"{m.group(1)!r}: {e}")
    assert not bad, "commented sample lines that fail to parse:\n" + "\n".join(bad)


def test_ttl_defaults_match_config_sample():
    # the sample config IS the documentation of the defaults; drift silently
    # misreports the request budget to anyone tuning it
    # (against TTL_DEFAULTS, not the live constants — the user's own config may
    # legitimately override those at import)
    import tomllib

    sample = tomllib.loads(gm.CONFIG_SAMPLE)
    for key, default in gm.TTL_DEFAULTS.items():
        assert sample[key] == default, f"{key}: sample says {sample[key]}, code {default}"
    assert sample["ssh_timeout"] == gm.SSH_TIMEOUT_DEFAULT


def test_extras_map_reuses_draft_query(monkeypatch):
    # has:draft is a global question — asking it once per view per reload was waste
    seen = []

    def fake_rest(path):
        seen.append(path)
        if "has:draft" in path:
            return [{"_number": 42}]
        return [
            {
                "_number": 42,
                "submit_requirements": [],
                "unresolved_comment_count": 0,
                "total_comment_count": 0,
            }
        ]

    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm.NET, "my_account_id", _as_coro(lambda: "1"))
    _fake_gerrit(monkeypatch, get=_as_coro(fake_rest))
    gm.NET.drafts.invalidate()
    try:
        a = asyncio.run(gm.extras_map("owner:self", conflicts=False))
        b = asyncio.run(gm.extras_map("reviewer:self", conflicts=False))
        assert a[42]["drafts"] and b[42]["drafts"]
        assert sum("has:draft" in p for p in seen) == 1
    finally:
        gm.NET.drafts.invalidate()


def test_fetch_comments_can_skip_drafts(monkeypatch):
    paths = []
    monkeypatch.setattr(gm, "FAKE", False)
    _fake_gerrit(monkeypatch, get=_as_coro(lambda p: paths.append(p) or {"f.py": [{"id": "1"}]}))
    asyncio.run(gm.fetch_comments(9, drafts=False))
    assert paths == ["changes/9/comments"]  # no drafts round-trip
    asyncio.run(gm.fetch_comments(9))
    assert paths[-1] == "changes/9/drafts"


def test_code_owners_cache_shared_and_capped(monkeypatch):
    # Gerrit's per-path resolution is now only the fallback for `O` (used where
    # compass has no answer at all) — see the owner_candidates tests below. The
    # detail pane no longer feeds this cache either.
    calls = []

    class Client:
        async def code_owners(self, path, *, project, branch, change, revision, limit):
            calls.append(f"changes/{change}/revisions/{revision}/code_owners/{path}?limit={limit}")
            if path == "broken.py":
                raise gm.aiohttp.ClientError("500")
            owner = {"account": {"_account_id": 1, "username": "u", "name": "U"}}
            return [CodeOwner.model_validate(owner)]

    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm.NET, "gerrit", _as_coro(Client))
    gm._OWNERS_CACHE.clear()
    try:
        cos = asyncio.run(gm.code_owners_for_paths(5, 2, ["a.py", "b.py"]))
        assert len(calls) == 2 and cos[0].account.name == "U"
        assert calls[0] == f"changes/5/revisions/2/code_owners/a.py?limit={gm.OWNER_LIMIT}"
        asyncio.run(gm.code_owners_for_paths(5, 2, ["a.py", "b.py"]))
        assert len(calls) == 2  # served entirely from the cache
        asyncio.run(gm.code_owners_for_paths(5, 3, ["a.py"]))  # new patchset -> refetch
        assert len(calls) == 3
        calls.clear()
        asyncio.run(gm.code_owners_for_paths(6, 1, [f"f{i}.py" for i in range(80)]))
        assert len(calls) == gm.OWNER_FILE_CAP  # fan-out stays capped
        # every owner of a path must come back, not the first handful: the limit is a
        # query param on a request the path already makes, so a generous one is free
        assert gm.OWNER_LIMIT >= 50
        assert all(f"limit={gm.OWNER_LIMIT}" in c for c in calls)
        calls.clear()
        asyncio.run(gm.code_owners_for_paths(7, 1, ["broken.py"]))
        asyncio.run(gm.code_owners_for_paths(7, 1, ["broken.py"]))
        assert len(calls) == 2  # a failure is asked again, not cached as "no owners"
    finally:
        gm._OWNERS_CACHE.clear()


def test_owner_fetch_waits_for_the_cursor_to_settle(monkeypatch):
    # rendering the detail must not fire the (up to OWNER_FILE_CAP requests) owner
    # fan-out straight away — only once the cursor has rested
    async def body(app, pilot):
        loaded = []
        monkeypatch.setattr(
            type(app), "_load_detail_owners", lambda self, num, ps, files: loaded.append(num)
        )
        app._detail_owners.clear()
        monkeypatch.setattr(gm, "OWNER_PREFETCH_DELAY", 2.0)  # long: must not fire here
        app._det_sig = None
        app._render_detail()
        await pilot.pause()
        assert loaded == [] and app._own_timer is not None  # deferred, not fired
        monkeypatch.setattr(gm, "OWNER_PREFETCH_DELAY", 0.05)  # re-queue, short delay
        app._det_sig = None
        app._render_detail()
        for _ in range(40):
            if loaded:
                break
            await asyncio.sleep(0.05)
            await pilot.pause()
        assert loaded  # cursor settled -> fetched

    run(body)


def test_detail_owners_come_from_compass_not_gerrit(monkeypatch, tmp_path):
    # the marker used to cost one REST call per changed file (27 in one second on a
    # 27-file change); compass answers it with no Gerrit traffic
    rest_calls = []
    registry = [
        {"name": "Plugins", "leads": ["Broad Lead"], "members": [], "codePaths": ["cmk/plugins"]},
        {
            "name": "Plugins: Synology",
            "leads": ["Syn Owner"],
            "members": ["Syn Member"],
            "codePaths": ["cmk/plugins/synology"],
        },
    ]
    cache = tmp_path / "compass.json"
    cache.write_text(json.dumps(registry))
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm, "COMPASS_CACHE", str(cache))
    gm.NET.compass.invalidate()
    _fake_gerrit(monkeypatch, get=_as_coro(lambda p: rest_calls.append(p) or {}))

    owners = asyncio.run(gm.fetch_detail_owners(1, ["cmk/plugins/synology/agent_based/x.py"], 2))

    assert rest_calls == []  # no Gerrit traffic
    # longest codePath wins: the Synology component, not the broad Plugins bucket
    assert sorted(o["name"] for o in owners) == ["Syn Member", "Syn Owner"]
    # display names are enough: the reviewer/CC sets carry each account's name too
    assert owners[0]["keys"] == {owners[0]["name"]}
    assert gm.compass_owners(["no/such/path.py"]) == []  # no false attribution


def _compass(monkeypatch, tmp_path, registry):
    cache = tmp_path / "compass.json"
    cache.write_text(json.dumps(registry))
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm, "COMPASS_CACHE", str(cache))
    gm.NET.compass.invalidate()


def test_owner_candidates_come_from_compass_not_the_target_branch(monkeypatch, tmp_path):
    # [O] used to ask Gerrit per file, which resolves the OWNERS files of the change's
    # *target branch*: on a 2.5.0 change that offered a different set of people than the
    # detail pane listed, and on the older stable branches — which carry no OWNERS files
    # at all — it could only ever say "no suggestions". Both lists now read compass,
    # which is branch-free and master-current, so they agree.
    _compass(
        monkeypatch,
        tmp_path,
        [
            {
                "name": "Plugins",
                "leads": ["Broad Lead"],
                "members": [],
                "codePaths": ["cmk/plugins"],
            },
            {
                "name": "Plugins: Synology",
                "leads": ["Syn Owner"],
                "members": ["Syn Member"],
                "codePaths": ["cmk/plugins/synology"],
            },
        ],
    )
    gerrit = []
    monkeypatch.setattr(
        gm, "code_owners_for_paths", _as_coro(lambda num, ps, files: gerrit.append(files) or [])
    )

    files = ["cmk/plugins/synology/a.py", "cmk/plugins/synology/b.py", "cmk/plugins/x.py"]
    cand = asyncio.run(gm.owner_candidates(9, 1, files))

    assert gerrit == []  # no per-file Gerrit fan-out
    # keyed by display name (all compass has) and ranked by how many files each owns
    assert cand == {
        "Syn Owner": ["Syn Owner", 2],
        "Syn Member": ["Syn Member", 2],
        "Broad Lead": ["Broad Lead", 1],
    }
    # exactly the people the detail pane shows for the same files
    assert set(cand) == {o["name"] for o in asyncio.run(gm.fetch_detail_owners(9, files, 1))}


def test_owner_candidates_fall_back_to_gerrit_without_compass(monkeypatch, tmp_path):
    # a non-checkmk Gerrit (or compass unreachable with no cache) has no component
    # registry — [O] must still work there, off Gerrit's own OWNERS resolution
    _compass(monkeypatch, tmp_path, [])
    monkeypatch.setattr(
        gm,
        "code_owners_for_paths",
        _as_coro(
            lambda num, ps, files: [
                CodeOwner.model_validate(
                    {"account": {"_account_id": 1, "username": "u1", "name": "One"}}
                )
                for _ in files
            ]
        ),
    )

    assert asyncio.run(gm.owner_candidates(9, 1, ["a.py", "b.py"])) == {"u1": ["One", 2]}


def test_name_keys_bridge_the_umlaut_spellings():
    # compass says "Sebastian Grömcke", the Gerrit account is named "Sebastian
    # Groemcke" and its email transliterates as well — an unfolded compare loses that
    # person entirely (never marked as a reviewer, never resolvable to an account)
    assert gm.name_keys("Sebastian Grömcke") & gm.name_keys("Sebastian Groemcke")
    assert gm.name_keys("Andreas Bösl") & gm.name_keys("Andreas Bösl")  # both accented
    assert gm.name_keys("Andreas Bösl") & gm.name_keys("Andreas Bosl")  # stripped
    assert not gm.name_keys("Syn Owner") & gm.name_keys("Other Person")
    assert gm.name_keys("syn.owner") == {"syn.owner"}  # usernames pass through
    assert gm.fold_keys({"Sebastian Grömcke", None, ""}) >= {"sebastian groemcke"}


def test_lookup_tokens_avoid_the_query_forms_that_find_nothing(monkeypatch):
    # suggest_reviewers prefix-matches per token: the whole "First Last" string finds
    # nothing, and an accented token finds nothing when Gerrit spells the account in
    # ASCII ("Grömcke" -> 0 hits, "Sebastian" -> the account)
    assert gm.lookup_tokens("Sebastian Grömcke")[0] == "Sebastian"
    assert gm.lookup_tokens("Jörg Herbel")[0] == "Herbel"  # longest ASCII first
    assert gm.lookup_tokens("Max Müller") == ["Max", "Müller"]
    # accented throughout: the transliteration is the last resort, and it stays at
    # two queries however many tokens the name has
    assert gm.lookup_tokens("Jörg Bösl Grömcke") == ["Grömcke", "Jörg"]
    assert len(gm.lookup_tokens("Ä Ö Ü Bösl")) == 2


def test_account_key_resolves_a_display_name_once(monkeypatch):
    # compass names can't be posted to `reviewers` as-is; usernames/emails must not
    # pay for a lookup they don't need
    calls = []
    monkeypatch.setattr(gm, "FAKE", False)
    _fake_gerrit(
        monkeypatch,
        get=_as_coro(
            lambda p: (
                calls.append(p)
                or [
                    {"account": {"username": "seb.k", "name": "Sebastian Kirchmeyer"}},
                    {"account": {"username": "sebastian.groemcke", "name": "Sebastian Groemcke"}},
                ]
            )
        ),
    )
    gm._ACCOUNT_BY_NAME.clear()
    try:
        assert asyncio.run(gm.account_key("syn.owner", 9)) == "syn.owner"  # already an id
        assert asyncio.run(gm.account_key("a@b.com", 9)) == "a@b.com"
        assert calls == []
        # the umlaut spelling resolves, and the near-miss on the same first name is
        # not mistaken for it
        assert asyncio.run(gm.account_key("Sebastian Grömcke", 9)) == "sebastian.groemcke"
        assert (
            asyncio.run(gm.account_key("Sebastian Grömcke", 9)) == "sebastian.groemcke"
        )  # memoized
        assert len(calls) == 1
        assert calls[0].startswith("changes/9/suggest_reviewers?q=Sebastian")
        # unknown -> hand the name to Gerrit, and don't memoize the miss: the next
        # change may be able to resolve it. Both tokens are tried, then it gives up.
        calls.clear()
        assert asyncio.run(gm.account_key("Nobody Known", 9)) == "Nobody Known"
        assert len(calls) == 2
        assert asyncio.run(gm.account_key("Nobody Known", 9)) == "Nobody Known"
        assert len(calls) == 4
    finally:
        gm._ACCOUNT_BY_NAME.clear()


def test_a_reviewer_alias_resolves_a_name_gerrit_spells_differently(monkeypatch):
    # compass says "Andreas Umbreit", Gerrit's account is named "Andi Umbreit": the
    # name lookup can't match, so the alias answers, without a request
    calls = []
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm, "REVIEWER_ALIASES", {"andreas umbreit": "andreas.umbreit@example.com"})
    _fake_gerrit(monkeypatch, get=_as_coro(lambda p: calls.append(p) or []))
    gm._ACCOUNT_BY_NAME.clear()
    try:
        assert asyncio.run(gm.account_key("Andreas  UMBREIT", 9)) == "andreas.umbreit@example.com"
        assert calls == []
    finally:
        gm._ACCOUNT_BY_NAME.clear()
    # and the detail pane / [O] see him on a change that carries his username only
    assert "andreas.umbreit" in gm.person_keys("Andreas Umbreit")
    assert gm.person_keys("Someone Else") == gm.name_keys("Someone Else")


def test_compass_survives_a_failed_fetch(monkeypatch, tmp_path):
    # VPN down: a stale cache still beats blanking every owner marker
    cache = tmp_path / "compass.json"
    cache.write_text(json.dumps([{"name": "X", "leads": ["L"], "members": [], "codePaths": ["a"]}]))
    old = time.time() - gm.COMPASS_TTL - 60
    os.utime(cache, (old, old))  # force the refetch path
    monkeypatch.setattr(gm, "COMPASS_CACHE", str(cache))
    gm.NET.compass.invalidate()

    async def unreachable(url, seconds=20):
        raise OSError("no route")

    monkeypatch.setattr(gm.NET, "fetch_text", unreachable)
    assert [e["name"] for e in gm.NET.compass_registry()] == ["X"]

    gm.NET.compass.invalidate()
    cache.unlink()  # nothing cached either
    assert gm.NET.compass_registry() == []


def test_extras_maps_batches_every_view_into_one_request(monkeypatch):
    # Gerrit answers repeated `q=` with one result set per query, in order — six views'
    # extras used to be six requests
    paths = []

    def fake_rest(path):
        paths.append(path)
        if "has:draft" in path:
            return []
        return [
            [
                {
                    "_number": 1,
                    "status": "NEW",
                    "submit_requirements": [],
                    "unresolved_comment_count": 1,
                    "total_comment_count": 3,
                }
            ],
            [
                {
                    "_number": 2,
                    "status": "MERGED",
                    "submit_requirements": [],
                    "unresolved_comment_count": 0,
                    "total_comment_count": 0,
                }
            ],
        ]

    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm.NET, "my_account_id", _as_coro(lambda: "1"))
    _fake_gerrit(monkeypatch, get=_as_coro(fake_rest))
    gm.NET.drafts.invalidate()
    try:
        maps = asyncio.run(gm.extras_maps(["owner:self", "reviewer:self"]))
    finally:
        gm.NET.drafts.invalidate()

    listing = [p for p in paths if "has:draft" not in p]
    assert len(listing) == 1  # one round-trip for both views
    assert listing[0].count("q=") == 2
    assert set(maps) == {"owner:self", "reviewer:self"}
    assert list(maps["owner:self"]) == [1] and list(maps["reviewer:self"]) == [2]
    assert maps["owner:self"][1]["unres"] == 1 and maps["owner:self"][1]["resolved"] == 2


def test_extras_maps_signals_failure_so_views_fall_back(monkeypatch):
    # one shared request means one failure would otherwise blank every view at once
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm.NET, "my_account_id", _as_coro(lambda: "1"))

    def boom(path):
        raise RuntimeError("offline")

    _fake_gerrit(monkeypatch, get=_as_coro(boom))
    assert asyncio.run(gm.extras_maps(["owner:self", "reviewer:self"])) == {}
    assert asyncio.run(gm.extras_maps([])) == {}


def test_extras_maps_handles_single_query_flat_response(monkeypatch):
    # with exactly one `q=` Gerrit answers with a flat list, not a list of lists
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm.NET, "my_account_id", _as_coro(lambda: "1"))
    _fake_gerrit(
        monkeypatch,
        get=_as_coro(
            lambda p: (
                []
                if "has:draft" in p
                else [
                    {
                        "_number": 7,
                        "status": "NEW",
                        "submit_requirements": [],
                        "unresolved_comment_count": 0,
                        "total_comment_count": 0,
                    }
                ]
            )
        ),
    )
    gm.NET.drafts.invalidate()
    try:
        maps = asyncio.run(gm.extras_maps(["owner:self"]))
    finally:
        gm.NET.drafts.invalidate()
    assert list(maps["owner:self"]) == [7]


def test_extras_map_probes_conflicts_only_for_open_changes(monkeypatch):
    # a merged/abandoned change can never conflict, and this is the one conflict path
    # with no memo in front of it — probing it was a wasted request per row, which is
    # what made a Closed/Merged page cost far more than the web UI's single call
    probed = []

    def fake_rest(path):
        if "has:draft" in path:
            return []
        return [
            {
                "_number": 1,
                "status": "NEW",
                "submit_requirements": [],
                "unresolved_comment_count": 0,
                "total_comment_count": 0,
            },
            {
                "_number": 2,
                "status": "MERGED",
                "submit_requirements": [],
                "unresolved_comment_count": 0,
                "total_comment_count": 0,
            },
            {
                "_number": 3,
                "status": "ABANDONED",
                "submit_requirements": [],
                "unresolved_comment_count": 0,
                "total_comment_count": 0,
            },
        ]

    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm.NET, "my_account_id", _as_coro(lambda: "1"))
    _fake_gerrit(monkeypatch, get=_as_coro(fake_rest))
    monkeypatch.setattr(gm, "probe_conflict", _as_coro(lambda n: (probed.append(n), (n, False))[1]))
    gm.NET.drafts.invalidate()
    try:
        ex = asyncio.run(gm.extras_map("status:merged", conflicts=True))
    finally:
        gm.NET.drafts.invalidate()

    assert probed == [1]  # only the open one
    assert ex[2]["conflict"] is False and ex[3]["conflict"] is False


def test_load_more_defers_conflict_probes(monkeypatch):
    # "load more" on Closed/Merged used to re-probe mergeable for the whole grown page
    async def body(app, pilot):
        monkeypatch.setattr(gm, "FAKE", False)
        seen = {}
        monkeypatch.setattr(gm, "gerrit_query", _as_coro(lambda q: []))
        monkeypatch.setattr(
            gm,
            "extras_map",
            _as_coro(lambda q, conflicts=True: seen.setdefault("conflicts", conflicts) or {}),
        )
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        app.load_more("merged")
        await app.workers.wait_for_complete()
        assert seen["conflicts"] is False  # probed async (and only for Search)

    run(body)


def test_probe_conflicts_memoizes_by_revision(monkeypatch):
    # mergeable is only re-probed when the patchset changed (or CONFLICT_TTL elapsed)
    async def body(app, pilot):
        probed = []
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(
            gm, "probe_conflict", _as_coro(lambda n: (probed.append(n), (n, False))[1])
        )
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        app._conflict_probe.clear()
        revs = {1: "aaa", 2: "bbb"}
        app.probe_conflicts("mine", [1, 2], revs)
        await app.workers.wait_for_complete()
        assert sorted(probed) == [1, 2]
        probed.clear()
        app.probe_conflicts("mine", [1, 2], revs)  # unchanged -> memo hit
        await app.workers.wait_for_complete()
        assert probed == []
        app.probe_conflicts("mine", [1, 2], {1: "aaa", 2: "ccc"})  # new PS on #2
        await app.workers.wait_for_complete()
        assert probed == [2]

    run(body)


def test_probe_conflicts_reprobes_after_ttl(monkeypatch):
    # an unchanged patchset still goes stale when the target branch moves underneath,
    # which is invisible from here — so the memo expires on the conflict_ttl cadence
    async def body(app, pilot):
        probed = []
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(gm, "CONFLICT_TTL", 900.0)
        monkeypatch.setattr(
            gm, "probe_conflict", _as_coro(lambda n: (probed.append(n), (n, False))[1])
        )
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        app._conflict_probe.clear()
        revs = {1: "aaa"}
        app.probe_conflicts("mine", [1], revs)
        await app.workers.wait_for_complete()
        assert probed == [1]
        probed.clear()
        # age the memo to just inside, then just outside, the TTL
        rev, ts, conflict = app._conflict_probe[1]
        app._conflict_probe[1] = (rev, ts - 899.0, conflict)
        app.probe_conflicts("mine", [1], revs)
        await app.workers.wait_for_complete()
        assert probed == []  # still fresh: served from the memo
        app._conflict_probe[1] = (rev, ts - 901.0, conflict)
        app.probe_conflicts("mine", [1], revs)
        await app.workers.wait_for_complete()
        assert probed == [1]  # expired -> re-probed

    run(body)


def test_probe_conflicts_skips_hidden_snoozed(monkeypatch):
    # a snoozed row isn't displayed anywhere, so probing its mergeability is waste —
    # unless the view reveals snoozed changes (Search) or Z is on
    async def body(app, pilot):
        probed = []
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"1": "ps:1"}})
        monkeypatch.setattr(
            gm, "probe_conflict", _as_coro(lambda n: (probed.append(n), (n, False))[1])
        )
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        app._conflict_probe.clear()
        app.probe_conflicts("mine", [1, 2], {1: "a", 2: "b"})
        await app.workers.wait_for_complete()
        assert probed == [2]
        probed.clear()
        app._conflict_probe.clear()
        app.probe_conflicts("search", [1, 2], {1: "a", 2: "b"})  # Search reveals them
        await app.workers.wait_for_complete()
        assert sorted(probed) == [1, 2]

    run(body)


def test_probe_replies_memoizes_by_last_updated(monkeypatch):
    # no comment can arrive without moving lastUpdated -> unchanged stamp, no refetch
    async def body(app, pilot):
        probed = []
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(gm.NET, "my_account_id", _as_coro(lambda: "1000"))
        monkeypatch.setattr(
            gm,
            "probe_reply",
            _as_coro(lambda n, me: (probed.append(n), (n, {"reply": True, "mine": 0}))[1]),
        )
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        app._reply_probe.clear()
        app.probe_replies("mine", [3], {3: "111"})
        await app.workers.wait_for_complete()
        assert probed == [3]
        probed.clear()
        app.probe_replies("mine", [3], {3: "111"})
        await app.workers.wait_for_complete()
        assert probed == []  # untouched change: cached verdict
        app.probe_replies("mine", [3], {3: "222"})  # something happened -> re-probe
        await app.workers.wait_for_complete()
        assert probed == [3]

    run(body)


# ------------------------------------------------------------------ URL routing
def _fake_app(tmp_path, app_id="mjoklplbddabcmpepnokjaffbmgbkkgg", name="GitHub"):
    """A Chrome-PWA-shaped .desktop (no %u in Exec, crx_ StartupWMClass)."""
    d = tmp_path / "applications"
    d.mkdir(exist_ok=True)
    (d / f"chrome-{app_id}-Profile_5.desktop").write_text(
        "[Desktop Entry]\nType=Application\n"
        f"Name={name}\n"
        f'Exec=/opt/google/chrome/google-chrome "--profile-directory=Profile 5" --app-id={app_id}\n'
        f"StartupWMClass=crx_{app_id}\n"
    )
    return str(d)


def test_route_for_matches_in_order(monkeypatch):
    monkeypatch.setattr(
        gm,
        "ROUTES",
        [
            {"match": "github.com", "app_id": "gh"},
            {"match": r"jira\.[a-z.]+/browse", "regex": True, "app_id": "jira"},
            {"match": "!(bad regex", "regex": True, "app_id": "never"},  # must not raise
        ],
    )
    assert gm.route_for("https://github.com/x/y")["app_id"] == "gh"
    assert gm.route_for("https://jira.lan.example.com/browse/CMK-1")["app_id"] == "jira"
    assert gm.route_for("https://example.com") is None


def test_route_command_resolves_chrome_app(tmp_path, monkeypatch):
    # a Chrome app id is enough: it yields the launch command, the URL (as the launch
    # URL flag, since Chrome drops a bare URL next to --app-id and shows the start
    # page) and every WM class the raise should try
    monkeypatch.setattr(gm, "APP_DIRS", [_fake_app(tmp_path)])
    url = "https://github.com/Checkmk/checkmk/pull/1"
    argv, classes = gm.route_command({"app_id": "mjoklplbddabcmpepnokjaffbmgbkkgg"}, url)
    assert argv[0].endswith("google-chrome")
    assert "--app-id=mjoklplbddabcmpepnokjaffbmgbkkgg" in argv
    assert argv[-1] == f"--app-launch-url-for-shortcuts-menu-item={url}"
    assert url not in argv
    assert "--profile-directory=Profile 5" in argv  # quoted arg stays one token
    # Wayland reports the .desktop basename, X11 the crx_ class — try both, no dupes
    assert classes == [
        "chrome-mjoklplbddabcmpepnokjaffbmgbkkgg-Profile_5",
        "crx_mjoklplbddabcmpepnokjaffbmgbkkgg",
    ]


def test_route_capture_drops_app_id(tmp_path, monkeypatch):
    # capture = true: let Chrome route the URL (into an already-open app window when
    # the app captures links) instead of forcing a brand-new app window
    monkeypatch.setattr(gm, "APP_DIRS", [_fake_app(tmp_path)])
    argv, _ = gm.route_command(
        {"app_id": "mjoklplbddabcmpepnokjaffbmgbkkgg", "capture": True}, "https://github.com/x"
    )
    assert not any(a.startswith("--app-id=") for a in argv)
    assert argv[-1] == "https://github.com/x"


def test_route_command_exec_and_unknown_app(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "APP_DIRS", [str(tmp_path / "empty")])
    argv, _ = gm.route_command({"exec": "firefox -P work %u"}, "https://x.test/1")
    assert argv == ["firefox", "-P", "work", "https://x.test/1"]
    argv, _ = gm.route_command({"exec": "firefox"}, "https://x.test/1")
    assert argv == ["firefox", "https://x.test/1"]  # no %u -> appended
    assert gm.route_command({"app_id": "nope"}, "https://x.test/1")[0] == []  # not installed


def test_route_open_raises_then_launches(tmp_path, monkeypatch):
    # an already-open window is focused before the launch, so the link lands in the
    # window you already have rather than behind it
    calls = []
    monkeypatch.setattr(gm, "APP_DIRS", [_fake_app(tmp_path)])
    monkeypatch.setattr(
        gm, "ROUTES", [{"match": "github.com", "app_id": "mjoklplbddabcmpepnokjaffbmgbkkgg"}]
    )
    monkeypatch.setattr(gm, "raise_window", lambda c: calls.append(("raise", tuple(c))) or True)
    monkeypatch.setattr(
        gm.subprocess, "Popen", lambda argv, **kw: calls.append(("launch", argv[-1]))
    )
    assert asyncio.run(gm.route_open("https://github.com/x/y")) is True
    assert [c[0] for c in calls] == ["raise", "launch"]
    assert calls[1][1] == "--app-launch-url-for-shortcuts-menu-item=https://github.com/x/y"
    assert asyncio.run(gm.route_open("https://elsewhere.test/")) is False  # unrouted -> browser


def test_handle_open_routes_non_gerrit_links(monkeypatch):
    # Gerrit change links still win; everything else gets offered to the routes
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm, "_focus_gerrit_change", lambda url: "gerrit.test/c/" in url)
    routed = []
    monkeypatch.setattr(gm, "route_open", _as_coro(lambda url: routed.append(url) or True))
    assert asyncio.run(gm.handle_open("https://gerrit.test/c/proj/+/123")) is True
    assert routed == []  # gmine took it
    assert asyncio.run(gm.handle_open("https://github.com/x")) is True
    assert routed == ["https://github.com/x"]


def _fake_cdp(monkeypatch, targets, sent, reply=None):
    """Stand-in Chrome pages: one websocket per target that records the CDP commands
    and answers them — the display-mode probe with the target's `app` (default True),
    Page.navigate with `reply`. Returns `navigate(url, scope)`, which runs
    cdp_navigate against them."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def page(request):
        t = targets[int(request.match_info["i"])]
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for raw in ws:
            msg = raw.json()
            sent.append(msg)
            if msg["method"] == "Runtime.evaluate":
                answer = {"id": msg["id"], "result": {"result": {"value": t.get("app", True)}}}
            elif msg["method"] == "Page.navigate" and reply is not None:
                answer = reply
            else:
                answer = {"id": msg["id"], "result": {}}
            await ws.send_json(answer)
        return ws

    async def navigate(url, scope):
        app = web.Application()
        app.router.add_get("/devtools/page/{i}", page)
        async with TestServer(app) as server:
            for i, t in enumerate(targets):
                t["webSocketDebuggerUrl"] = str(server.make_url(f"/devtools/page/{i}")).replace(
                    "http", "ws", 1
                )
            return await gm.cdp_navigate(url, scope, server.port)

    monkeypatch.setattr(gm, "cdp_targets", _as_coro(lambda p: targets))
    return navigate


def test_cdp_navigate_sends_page_navigate(monkeypatch):
    sent = []
    navigate = _fake_cdp(monkeypatch, [{"type": "page", "url": "https://github.com/old"}], sent)
    assert asyncio.run(navigate("https://github.com/new", "https://github.com/")) is True
    nav = next(m for m in sent if m["method"] == "Page.navigate")
    assert nav["params"]["url"] == "https://github.com/new"


def test_cdp_navigate_skips_a_browser_tab_for_the_app_window(monkeypatch):
    sent = []
    tab = {"type": "page", "url": "https://jira.test/browse/A-1", "app": False}
    app_window = {"type": "page", "url": "https://jira.test/board"}
    navigate = _fake_cdp(monkeypatch, [tab, app_window], sent)
    assert asyncio.run(navigate("https://jira.test/browse/B-2", "https://jira.test/")) is True
    assert [m["method"] for m in sent] == [
        "Runtime.evaluate",  # the tab: probed, left alone
        "Runtime.evaluate",
        "Page.navigate",
        "Page.bringToFront",
    ]


def test_cdp_navigate_leaves_browser_tabs_alone(monkeypatch):
    sent = []
    tab = {"type": "page", "url": "https://jira.test/browse/A-1", "app": False}
    navigate = _fake_cdp(monkeypatch, [tab], sent)
    assert asyncio.run(navigate("https://jira.test/browse/B-2", "https://jira.test/")) is False
    assert all(m["method"] != "Page.navigate" for m in sent)  # the app gets launched instead


def test_cdp_navigate_needs_a_matching_page(monkeypatch):
    monkeypatch.setattr(
        gm,
        "cdp_targets",
        _as_coro(
            lambda p: [
                {"type": "page", "url": "https://gitlab.com/x", "webSocketDebuggerUrl": "ws://h/1"},
                {
                    "type": "service_worker",
                    "url": "https://github.com/sw.js",
                    "webSocketDebuggerUrl": "ws://h/2",
                },
            ]
        ),
    )
    assert (
        asyncio.run(gm.cdp_navigate("https://github.com/new", "https://github.com/", 9222)) is False
    )
    assert (
        asyncio.run(gm.cdp_navigate("https://github.com/new", "https://github.com/", 0)) is False
    )  # off


def test_cdp_navigate_reports_a_command_error(monkeypatch):
    sent = []
    navigate = _fake_cdp(
        monkeypatch,
        [{"type": "page", "url": "https://github.com/old"}],
        sent,
        reply={"id": 1, "error": {"message": "Cannot navigate"}},
    )
    assert asyncio.run(navigate("https://github.com/new", "https://github.com/")) is False


def test_route_open_falls_back_extension_then_cdp(tmp_path, monkeypatch):
    tried, launched = [], []
    monkeypatch.setattr(gm, "APP_DIRS", [_fake_app(tmp_path)])
    monkeypatch.setattr(gm, "raise_window", lambda c: True)
    monkeypatch.setattr(gm, "CDP_PORT", 9222)
    monkeypatch.setattr(
        gm, "ROUTES", [{"match": "github.com", "app_id": "mjoklplbddabcmpepnokjaffbmgbkkgg"}]
    )
    monkeypatch.setattr(gm.subprocess, "Popen", lambda argv, **kw: launched.append(argv[-1]))
    monkeypatch.setattr(
        gm, "router_navigate", _as_coro(lambda url, scope: tried.append("ext") or False)
    )
    monkeypatch.setattr(
        gm, "cdp_navigate", _as_coro(lambda url, scope, port: tried.append(f"cdp:{port}") or True)
    )
    assert asyncio.run(gm.route_open("https://github.com/x")) is True
    assert tried == ["ext", "cdp:9222"] and launched == []  # CDP reused the window
    tried.clear()
    monkeypatch.setattr(gm, "cdp_navigate", _as_coro(lambda url, scope, port: False))
    assert asyncio.run(gm.route_open("https://github.com/x")) is True
    assert launched == [
        "--app-launch-url-for-shortcuts-menu-item=https://github.com/x"
    ]  # neither -> launch


def test_desktop_with_flags_is_idempotent_and_replaces(tmp_path):
    src = tmp_path / "google-chrome.desktop"
    src.write_text(
        "[Desktop Entry]\nName=Chrome\n"
        "Exec=/usr/bin/google-chrome-stable %U\n"
        "Exec=/usr/bin/google-chrome-stable\n"
    )
    dst = tmp_path / "out.desktop"
    assert gm._desktop_with_flags(str(src), str(dst), ["--remote-debugging-port=9222"]) is True
    lines = [ln for ln in dst.read_text().splitlines() if ln.startswith("Exec=")]
    # flags go after the binary, before %U, on every Exec variant
    assert lines == [
        "Exec=/usr/bin/google-chrome-stable --remote-debugging-port=9222 %U",
        "Exec=/usr/bin/google-chrome-stable --remote-debugging-port=9222",
    ]
    # re-running over an already-patched file changes nothing (entries are edited in place)
    assert gm._desktop_with_flags(str(dst), str(dst), ["--remote-debugging-port=9222"]) is False
    # a managed flag is replaced, never stacked — same flag twice would be a mess
    assert gm._desktop_with_flags(
        str(dst), str(dst), ["--user-data-dir=/tmp/p", "--remote-debugging-port=9333"]
    )
    execs = [ln for ln in dst.read_text().splitlines() if ln.startswith("Exec=")]
    assert execs[0] == (
        "Exec=/usr/bin/google-chrome-stable --user-data-dir=/tmp/p --remote-debugging-port=9333 %U"
    )
    assert "9222" not in dst.read_text()


def test_install_cdp_profile_moves_the_whole_data_dir(tmp_path, monkeypatch, capsys):
    # the point of moving (not creating) the data dir: logins, cookies and installed
    # apps are files inside it, so a rename carries the working profile along
    sysdir = tmp_path / "sys"
    sysdir.mkdir()
    (sysdir / "google-chrome.desktop").write_text(
        "[Desktop Entry]\nExec=/usr/bin/google-chrome-stable %U\n"
    )
    home = tmp_path / "home"
    data = home / ".config/google-chrome"
    (data / "Profile 5").mkdir(parents=True)
    (data / "Profile 5" / "Cookies").write_text("session")
    app = home / ".local/share/applications/chrome-abc-Profile_5.desktop"
    app.parent.mkdir(parents=True)
    app.write_text("[Desktop Entry]\nExec=/opt/google/chrome/google-chrome --app-id=abc\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(gm, "APP_DIRS", ["ignored", str(sysdir)])
    monkeypatch.setattr(gm, "CHROME_DATA_DIR", str(data))
    monkeypatch.setattr(gm, "_chrome_running", lambda: False)
    target = home / ".config/google-chrome-cdp"
    gm.install_cdp_profile(str(target), 9222)
    assert (target / "Profile 5" / "Cookies").read_text() == "session"  # profile came along
    assert not data.exists()
    for f in (app, home / ".local/share/applications/google-chrome.desktop"):
        assert f"--user-data-dir={target}" in f.read_text(), f
        assert "--remote-debugging-port=9222" in f.read_text(), f
    gm.install_cdp_profile(str(target), 9222)  # second run: already relocated
    assert "already relocated" in capsys.readouterr().out


def test_install_cdp_profile_refuses_unsafe_moves(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".config/google-chrome").mkdir(parents=True)
    (home / ".config/google-chrome-cdp").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(gm, "CHROME_DATA_DIR", str(home / ".config/google-chrome"))
    monkeypatch.setattr(gm, "_chrome_running", lambda: True)
    with pytest.raises(SystemExit):  # never move a live profile
        gm.install_cdp_profile(str(home / ".config/google-chrome-cdp"))
    monkeypatch.setattr(gm, "_chrome_running", lambda: False)
    with pytest.raises(SystemExit):  # never merge two profiles
        gm.install_cdp_profile(str(home / ".config/google-chrome-cdp"))
    assert (home / ".config/google-chrome").exists()  # and never lose the original


def test_install_cdp_launcher_covers_autostart_and_apps(tmp_path, monkeypatch, capsys):
    # every entry that can start Chrome first has to carry the flag, or a cold
    # desktop comes up without the port
    sysdir = tmp_path / "sys"
    sysdir.mkdir()
    (sysdir / "google-chrome.desktop").write_text(
        "[Desktop Entry]\nExec=/usr/bin/google-chrome-stable %U\n"
    )
    home = tmp_path / "home"
    for rel in (
        ".config/autostart/chrome.desktop",
        ".config/autostart/chrome-abc-Profile_5.desktop",
        ".local/share/applications/chrome-abc-Profile_5.desktop",
    ):
        p = home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("[Desktop Entry]\nExec=/opt/google/chrome/google-chrome --app-id=abc\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(gm, "APP_DIRS", ["ignored", str(sysdir)])
    gm.install_cdp_launcher(9333)
    flag = "--remote-debugging-port=9333"
    assert flag in (home / ".local/share/applications/google-chrome.desktop").read_text()
    for rel in (
        ".config/autostart/chrome.desktop",
        ".config/autostart/chrome-abc-Profile_5.desktop",
        ".local/share/applications/chrome-abc-Profile_5.desktop",
    ):
        assert flag in (home / rel).read_text(), rel
        assert flag not in (home / (rel + ".gmine-bak")).read_text()  # undo copy is clean
    gm.install_cdp_launcher(9333)  # idempotent: no double flag
    assert (home / ".config/autostart/chrome.desktop").read_text().count(flag) == 1


def test_chrome_extension_id_is_stable_and_well_formed():
    # Chrome derives the id from sha256(public key DER): 32 chars, hex digits mapped
    # 0-f -> a-p. Pinning the key is what lets the native host name the id up front.
    a = gm.chrome_extension_id(b"some-der-bytes")
    assert len(a) == 32 and set(a) <= set("abcdefghijklmnop")
    assert a == gm.chrome_extension_id(b"some-der-bytes")  # deterministic
    assert a != gm.chrome_extension_id(b"other-der-bytes")


def test_route_scope_defaults_to_origin():
    assert gm.route_scope({}, "https://github.com/Checkmk/checkmk/pull/1") == "https://github.com/"
    assert (
        gm.route_scope({"scope": "https://github.com/Checkmk/"}, "https://github.com/x")
        == "https://github.com/Checkmk/"
    )


def _router_server(tmp_path, reply, seen):
    """A stand-in for the native host: one request, one JSON reply."""
    import socket as _s

    sock = str(tmp_path / "route.sock")
    srv = _s.socket(_s.AF_UNIX, _s.SOCK_STREAM)
    srv.bind(sock)
    srv.listen(1)

    def serve():
        conn, _ = srv.accept()
        with conn:
            seen.append(json.loads(conn.recv(65536).decode()))
            conn.sendall(json.dumps(reply).encode() + b"\n")
        srv.close()

    threading.Thread(target=serve, daemon=True).start()
    return sock


def test_router_navigate_round_trip(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(gm, "ROUTER_SOCK", _router_server(tmp_path, {"ok": True}, seen))
    assert asyncio.run(gm.router_navigate("https://github.com/x", "https://github.com/")) is True
    assert seen == [{"url": "https://github.com/x", "scope": "https://github.com/"}]
    # the extension answering "no window in scope" reads as False, so the caller launches
    second = tmp_path / "b"
    second.mkdir()
    monkeypatch.setattr(
        gm, "ROUTER_SOCK", _router_server(second, {"ok": False, "reason": "no app window"}, [])
    )
    assert asyncio.run(gm.router_navigate("https://github.com/x", "https://github.com/")) is False


def test_router_navigate_absent_or_dead(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "ROUTER_SOCK", str(tmp_path / "missing.sock"))
    assert asyncio.run(gm.router_navigate("https://github.com/x", "https://github.com/")) is False
    dead = tmp_path / "stale.sock"  # a leftover socket file with nothing behind it
    dead.write_text("")
    monkeypatch.setattr(gm, "ROUTER_SOCK", str(dead))
    assert asyncio.run(gm.router_navigate("https://github.com/x", "https://github.com/")) is False


def test_route_open_prefers_the_router(tmp_path, monkeypatch):
    # the extension navigates the open window; nothing is launched. When it can't
    # (or the route opts out with navigate = false) we fall back to launching.
    launched = []
    monkeypatch.setattr(gm, "APP_DIRS", [_fake_app(tmp_path)])
    monkeypatch.setattr(gm, "raise_window", lambda c: True)
    monkeypatch.setattr(gm.subprocess, "Popen", lambda argv, **kw: launched.append(argv[-1]))
    monkeypatch.setattr(
        gm, "ROUTES", [{"match": "github.com", "app_id": "mjoklplbddabcmpepnokjaffbmgbkkgg"}]
    )
    monkeypatch.setattr(gm, "router_navigate", _as_coro(lambda url, scope: True))
    assert asyncio.run(gm.route_open("https://github.com/x")) is True
    assert launched == []  # window reused, no new one
    monkeypatch.setattr(gm, "router_navigate", _as_coro(lambda url, scope: False))
    assert asyncio.run(gm.route_open("https://github.com/x")) is True
    assert launched == [
        "--app-launch-url-for-shortcuts-menu-item=https://github.com/x"
    ]  # not running -> launch
    monkeypatch.setattr(
        gm,
        "ROUTES",
        [{"match": "github.com", "navigate": False, "app_id": "mjoklplbddabcmpepnokjaffbmgbkkgg"}],
    )
    monkeypatch.setattr(
        gm,
        "router_navigate",
        _as_coro(lambda url, scope: pytest.fail("navigate = false must not ask")),
    )
    assert asyncio.run(gm.route_open("https://github.com/y")) is True


def test_install_app_router_writes_extension(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gm, "ROUTER_DIR", str(tmp_path / "app-router"))
    monkeypatch.setattr(gm, "ROUTER_SOCK", str(tmp_path / "route.sock"))
    monkeypatch.setenv("HOME", str(tmp_path))  # keep NativeMessagingHosts in tmp
    gm.install_app_router()
    d = tmp_path / "app-router"
    manifest = json.loads((d / "manifest.json").read_text())
    assert manifest["manifest_version"] == 3 and manifest["key"]
    assert set(manifest["permissions"]) == {"tabs", "nativeMessaging"}
    assert "connectNative" in (d / "background.js").read_text()
    assert os.access(d / "route-host", os.X_OK)
    compile((d / "route-host").read_text(), "route-host", "exec")  # host is valid python
    out = capsys.readouterr().out
    assert "chrome://extensions" in out and "extension id:" in out


def test_netlog_counts_requests_not_annotations(monkeypatch):
    # rates must count real round-trips only — hit/probe/reload lines are commentary
    monkeypatch.setattr(gm, "NET_LOG_ON", False)
    gm._NET_EVENTS.clear()
    gm._NET_TOTALS.clear()
    gm._NET_PATHS.clear()
    gm.netlog("GET", "changes/138557/revisions/current/mergeable", 12.0)
    gm.netlog("ssh", "status:open owner:self", 800.0)
    gm.netlog("hit", "changes/?q=has:draft", note="cached")
    gm.netlog("probe", "conflicts mine", note="0 probed · 30 memo")
    r = gm.net_rates()
    assert r["total"] == 2 and r["1m"] == 2 and r["5m"] == 2
    # change numbers collapse so one endpoint doesn't shard into hundreds of rows
    assert "changes/N/revisions/current/mergeable" in gm._NET_PATHS


def test_netlog_writes_and_rotates(tmp_path, monkeypatch):
    log = tmp_path / "net.log"
    monkeypatch.setattr(gm, "NET_LOG", str(log))
    monkeypatch.setattr(gm, "NET_LOG_ON", True)
    monkeypatch.setattr(gm, "NET_LOG_MAX", 200)  # tiny, so rotation is reachable
    monkeypatch.setattr(gm, "_NET_WRITES", 0)
    gm.netlog("GET", "changes/1/detail", 5.0, "note")
    assert "GET" in log.read_text() and "changes/1/detail" in log.read_text()
    log.write_text("x" * 300)  # over the limit
    monkeypatch.setattr(gm, "_NET_WRITES", 0)  # next write re-checks the size
    gm.netlog("GET", "changes/2/detail", 5.0)
    assert (tmp_path / "net.log.1").read_text() == "x" * 300  # one generation kept
    assert "changes/2/detail" in log.read_text() and "x" * 300 not in log.read_text()


def test_net_stats_report(tmp_path):
    log = tmp_path / "net.log"
    log.write_text(
        "08:01:02 GET          12ms  changes/1234567/revisions/current/mergeable\n"
        "08:01:03 GET          20ms  changes/7654321/revisions/current/mergeable\n"
        "08:01:04 hit                changes/?q=has:draft  · cached\n"
        "09:02:00 ssh         800ms  status:open owner:self\n"
    )
    out = gm.net_stats_report(str(log))
    assert "3 requests logged" in out  # the hit line isn't a request
    assert "changes/N/revisions/current/mergeable" in out
    assert "08:00" in out and "09:00" in out  # per-hour history
    assert "no request log" in gm.net_stats_report(str(tmp_path / "missing.log"))


def test_netlog_writes_the_date(tmp_path, monkeypatch):
    # the log outlives the day it was written on: without a date, "how many requests
    # yesterday" can only be guessed at from where the clock jumps backwards
    log = tmp_path / "net.log"
    monkeypatch.setattr(gm, "NET_LOG", str(log))
    monkeypatch.setattr(gm, "NET_LOG_ON", True)
    monkeypatch.setattr(gm, "_NET_WRITES", 0)
    gm.netlog("GET", "changes/1/detail", 5.0)
    stamp = log.read_text().split()[0]
    assert stamp == time.strftime("%Y-%m-%d")
    assert log.read_text().split()[1].count(":") == 2  # clock still follows it


def test_net_stats_report_splits_days(tmp_path):
    log = tmp_path / "net.log"
    log.write_text(
        "2026-07-28 08:01:02 GET          12ms  changes/1234567/revisions/current/mergeable\n"
        "2026-07-28 09:01:03 GET          20ms  changes/7654321/revisions/current/mergeable\n"
        "2026-07-28 09:01:04 hit                changes/?q=has:draft  · cached\n"
        "2026-07-29 09:02:00 ssh         800ms  status:open owner:self\n"
        "2026-07-29 10:02:00 ssh         900ms  status:open owner:self\n"
    )
    out = gm.net_stats_report(str(log))
    assert "5 requests logged" not in out and "4 requests logged" in out  # hit isn't one
    assert "2026-07-28        2   GET 2" in out
    assert "2026-07-29        2   ssh 2" in out
    # per-hour covers the most recent day only, so bars from different days can't
    # land in one row: 09:00 is present (from the 29th), the 28th's 08:00 is not
    hourly = out.split("per hour")[1]
    assert "09:00" in hourly and "10:00" in hourly
    assert "08:00" not in hourly
    assert "(2026-07-29)" in out


def test_net_stats_report_tolerates_undated_lines(tmp_path):
    # logs written before gmine stamped the date must still tally, labelled as such
    log = tmp_path / "net.log"
    log.write_text(
        "08:01:02 GET          12ms  changes/1234567/detail\n"
        "2026-07-29 09:02:00 ssh         800ms  status:open owner:self\n"
    )
    out = gm.net_stats_report(str(log))
    assert "2 requests logged" in out
    assert "(undated)" in out and "2026-07-29" in out
    assert "written before gmine stamped the date" in out


def test_a_lock_only_applies_to_the_project_it_was_read_from():
    # the access map is check_mk's, so another repo's 2.4.0 is not frozen by it
    locked = {"2.4.0"}
    assert gm.branch_locked({"project": "check_mk", "branch": "2.4.0"}, locked)
    assert not gm.branch_locked({"project": "cmk-frontend", "branch": "2.4.0"}, locked)
    assert not gm.branch_locked({"project": "check_mk", "branch": "master"}, locked)
    assert gm.branch_locked({"branch": "2.4.0"}, locked)  # no project: the locked one


def test_other_repos_do_not_raise_the_lockbar():
    async def body(app, pilot):
        bar = app.query_one("#lockbar", gm.Static)
        app._model = {"mine": [{"number": 1, "project": "cmk-frontend", "branch": "release/9.9.9"}]}
        app._locked_branches = {"release/9.9.9"}
        app._update_lockbar()
        await pilot.pause()
        assert not bar.has_class("on")
        app._model["mine"][0]["project"] = "check_mk"
        app._update_lockbar()
        await pilot.pause()
        assert bar.has_class("on")

    run(body)


def test_branch_column_marks_frozen():
    # the branch column gets a 🔒 + red background when that branch is frozen,
    # and the marker is removed when it reopens (rows repaint on lock-set change)
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        bcol = next(k for k, c in t.columns.items() if str(c.label).strip().lower() == "branch")
        rk = t.coordinate_to_cell_key((0, 0)).row_key
        br = t.current_change().get("branch")
        assert "🔒" not in t.get_cell(rk, bcol).plain  # normal: no lock
        app._locked_branches = {br}
        app._rerender_locked_tables()
        await pilot.pause()
        cell = t.get_cell(rk, bcol)
        assert "🔒" in cell.plain
        assert any(s in str(cell.style) for s in ("on red", "#790000"))  # zebra red bg
        app._locked_branches = set()  # reopened
        app._rerender_locked_tables()
        await pilot.pause()
        assert "🔒" not in t.get_cell(rk, bcol).plain

    run(body)


def test_merged_state_green_chip():
    # a merged change shows a green " merged " State chip (zebra shade)
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        ch = {
            "number": 555,
            "subject": "m",
            "project": "check_mk",
            "branch": "master",
            "status": "MERGED",
            "owner": {"username": "x"},
            "currentPatchSet": {"number": 1, "approvals": [], "files": []},
        }
        t.load([ch], {})
        await pilot.pause()
        cells = [t.get_cell_at((0, c)) for c in range(len(t.columns))]
        mc = next((c for c in cells if hasattr(c, "plain") and "merged" in c.plain), None)
        assert mc is not None and any(s in str(mc.style) for s in ("green", "#1aa01a"))

    run(body)


def test_expanded_foreign_row_is_dim_with_owner_tag():
    # a revealed off-view chain member (E) renders dim with the owner tagged in the
    # subject; my own row in the same chain stays normal, and the chain connects.
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        mine = {
            "number": 800,
            "subject": "wire baz",
            "project": "check_mk",
            "branch": "master",
            "owner": {"username": "me"},
            "dependsOn": [{"number": 801}],
            "currentPatchSet": {"number": 1, "approvals": [], "files": []},
        }
        foreign = {
            "number": 801,
            "subject": "refactor bar",
            "project": "check_mk",
            "branch": "master",
            "_foreign": True,
            "owner": {"name": "Alice Smith", "username": "alice"},
            "currentPatchSet": {"number": 2, "approvals": [], "files": []},
        }
        t.load([mine, foreign], {})
        await pilot.pause()
        frow = t.get_row_index("801")
        fcells = [t.get_cell_at((frow, c)) for c in range(len(t.columns))]
        subj = next(c for c in fcells if hasattr(c, "plain") and "refactor bar" in c.plain)
        assert "‹Alice Smith›" in subj.plain  # owner tag
        assert any(getattr(s, "style", None) == "dim" for s in subj.spans)  # dimmed
        # my own row is not dimmed
        mrow = t.get_row_index("800")
        mcells = [t.get_cell_at((mrow, c)) for c in range(len(t.columns))]
        msubj = next(c for c in mcells if hasattr(c, "plain") and "wire baz" in c.plain)
        assert not any(getattr(s, "style", None) == "dim" for s in msubj.spans)
        # chain reconnected: mine is head ┌, foreign is base └ (order_chains)
        assert [c["_chain"] for c in t.changes] == ["┌", "└"]

    run(body)


def test_merge_expanded_injects_open_and_prunes_stale():
    async def body(app, pilot):
        vid = "mine"
        base = [{"number": 10, "subject": "a"}]
        app._expanded[vid] = {
            11: {"change": {"number": 11, "status": "NEW", "_foreign": True}, "ex": {"unres": 2}},
            12: {"change": {"number": 12, "status": "MERGED", "_foreign": True}, "ex": {}},
        }
        merged, unres = app._merge_expanded(vid, base, {10: {}})
        assert {c["number"] for c in merged} == {10, 11}  # open injected, merged pruned
        assert unres[11] == {"unres": 2}
        assert 12 not in app._expanded[vid]  # stale terminal row dropped
        # a foreign that has since entered the real query is dropped (no dup row)
        app._expanded[vid] = {11: {"change": {"number": 11, "_foreign": True}, "ex": {}}}
        merged2, _ = app._merge_expanded(vid, base + [{"number": 11}], {})
        assert [c["number"] for c in merged2].count(11) == 1
        assert vid not in app._expanded  # emptied -> key removed

    run(body)


def test_expanded_members_refetched_so_votes_dont_go_stale():
    # the reload worker re-fetches revealed foreign rows; stale cached votes/extras are
    # replaced, and _apply_expanded_refresh folds them back into only tracked members.
    async def body(app, pilot):
        vid = "mine"
        app._expanded[vid] = {
            50: {
                "change": {
                    "number": 50,
                    "status": "NEW",
                    "_foreign": True,
                    "currentPatchSet": {"approvals": []},
                },
                "ex": {"unres": 0},
            }
        }
        orig_q, orig_e = gm.gerrit_query, gm.extras_map
        gm.gerrit_query = _as_coro(
            lambda q: [
                {
                    "number": 50,
                    "status": "NEW",
                    "currentPatchSet": {"approvals": [{"type": "Code-Review", "value": "2"}]},
                }
            ]
        )
        gm.extras_map = _as_coro(lambda q, conflicts=True: {50: {"unres": 3}})
        try:
            fresh = await app._refresh_expanded_members(vid)
        finally:
            gm.gerrit_query, gm.extras_map = orig_q, orig_e
        assert fresh[50]["change"]["_foreign"] is True
        assert fresh[50]["change"]["currentPatchSet"]["approvals"][0]["value"] == "2"
        assert fresh[50]["ex"] == {"unres": 3}
        app._apply_expanded_refresh(vid, fresh)
        assert app._expanded[vid][50]["ex"] == {"unres": 3}  # tracked member updated
        app._apply_expanded_refresh(vid, {999: {"change": {}, "ex": {}}})
        assert 999 not in app._expanded[vid]  # untracked not re-added

    run(body)


def test_refresh_expanded_members_noop_without_expansion():
    # no revealed rows -> no wasted Gerrit query on every reload.
    async def body(app, pilot):
        called = []
        orig = gm.gerrit_query
        gm.gerrit_query = _as_coro(lambda q: called.append(q) or [])
        try:
            assert await app._refresh_expanded_members("mine") == {}
        finally:
            gm.gerrit_query = _as_coro(orig)
        assert called == []

    run(body)


def test_expand_chain_is_noop_in_fake_mode():
    # E needs live Gerrit; in FAKE it warns and adds nothing (never touches triage).
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        t.move_cursor(row=0)
        await pilot.pause()
        before = t.row_count
        await pilot.press("E")
        await pilot.pause()
        assert t.row_count == before
        assert not app._expanded

    run(body)


def test_search_shows_loading_modal():
    # a search pushes a blocking "Searching…" overlay that clears when results land
    async def body(app, pilot):
        app._do_search("status:open")
        assert app._search_modal is not None  # overlay pushed
        assert isinstance(app.screen, gm.LoadingScreen)
        for _ in range(30):
            await pilot.pause(0.02)
        assert app._search_modal is None  # cleared on completion
        assert not isinstance(app.screen, gm.LoadingScreen)
        assert app.query_one("#tbl-search", gm.ChangeTable).row_count > 0

    run(body)


def test_search_switches_tab_and_reloads_despite_throttle():
    # a new search must switch to the Search tab and refetch even if the tab was loaded
    # recently (otherwise clicking a link / second search shows stale results)
    import time as _t

    from textual.widgets import TabbedContent

    async def body(app, pilot):
        app._lazy_ts["search"] = _t.time()  # pretend it just loaded
        app._do_search("status:open")
        for _ in range(25):
            await pilot.pause(0.02)
        assert app.query_one(TabbedContent).active == "search"
        assert app._search_query == "status:open"
        assert app.query_one("#tbl-search", gm.ChangeTable).row_count > 0

    run(body)


def test_lockbar_lists_relevant_locked_branches():
    # the bottom banner appears only when an active/shown branch is frozen, and names it
    async def body(app, pilot):
        bar = app.query_one("#lockbar", gm.Static)
        assert not bar.has_class("on")  # hidden by default
        shown = {ch.get("branch") for chs in app._model.values() for ch in chs}
        assert shown
        app._locked_branches = set(shown)  # freeze a branch we have changes on
        app._update_lockbar()
        await pilot.pause()
        assert bar.has_class("on")
        # a permanent release lock we don't work on must NOT show
        app._locked_branches = {"release/2.3.0p42"}
        app._update_lockbar()
        await pilot.pause()
        assert not bar.has_class("on")

    run(body)


def _rich_text(visual):
    from rich.console import Console

    con = Console(width=100)
    with con.capture() as cap:
        con.print(visual._renderable)
    return cap.get()


def test_lock_banner_and_submit_guard():
    # a change on a locked branch shows the detail banner and the submit confirm warns
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        br = t.current_change().get("branch")
        app._locked_branches = {br}
        app._render_detail()
        await pilot.pause()
        hdr = app.query_one(f"#hdr-{app._vid()}", gm.Static)
        assert "is locked" in _rich_text(hdr.render())  # banner present
        app.action_submit()
        await pilot.pause()
        assert type(app.screen).__name__ == "ConfirmScreen"
        assert "locked" in app.screen.prompt  # submit guarded
        # branch reopens -> re-rendering the detail must remove the banner
        app.screen.dismiss(False)
        await pilot.pause()
        app._locked_branches = set()
        app._render_detail()
        await pilot.pause()
        assert "is locked" not in _rich_text(hdr.render())  # banner gone after reopen
        app.action_submit()
        await pilot.pause()
        assert "locked" not in app.screen.prompt  # normal confirm again

    run(body)


def test_submit_gate_classifies_requirements():
    # MCV is the only unsatisfied gate -> route [s] to the gated medium-chain submit
    assert gm.submit_gate(
        {
            "Verified": "SATISFIED",
            "Code-Review": "SATISFIED",
            "Code-Owners": "SATISFIED",
            "Medium-Chain-Verified": "UNSATISFIED",
        }
    ) == ("UNSATISFIED", True)
    # MCV already green -> plain submit
    assert gm.submit_gate({"Verified": "SATISFIED", "Medium-Chain-Verified": "SATISFIED"}) == (
        "SATISFIED",
        False,
    )
    # MCV unsatisfied but another gate also blocks -> not a gated-submit candidate
    assert gm.submit_gate(
        {"Code-Review": "UNSATISFIED", "Medium-Chain-Verified": "UNSATISFIED"}
    ) == ("UNSATISFIED", False)
    # no MCV requirement at all (e.g. stable branch) -> plain submit
    assert gm.submit_gate({"Verified": "SATISFIED", "Code-Review": "SATISFIED"}) == (None, False)


def test_row_shows_gated_chip():
    # a change blocked only on the medium-chain gate gets a distinct "gated" state chip
    t = gm.ChangeTable("q")
    ch = {
        "number": 999,
        "branch": "master",
        "subject": "x",
        "owner": {"username": "u"},
        "currentPatchSet": {"number": 1},
    }
    cells = t._row(ch, {999: {"needs_mcv": True}})
    text = " ".join(c.plain for c in cells if hasattr(c, "plain"))
    assert "gated" in text
    # without the flag it's not shown
    plain = t._row(ch, {999: {}})
    assert "gated" not in " ".join(c.plain for c in plain if hasattr(c, "plain"))


def test_mcv_cell_blank_when_not_gated():
    # MCV vote column: blank when the change isn't medium-chain-gated, shown otherwise
    t = gm.ChangeTable("q")
    ch = {
        "number": 999,
        "branch": "master",
        "subject": "x",
        "owner": {"username": "u"},
        "currentPatchSet": {
            "number": 1,
            "approvals": [{"type": "Medium-Chain-Verified", "value": "2"}],
        },
    }
    votes_gated = t._row(ch, {999: {"mcv": "SATISFIED"}})[6].plain
    votes_plain = t._row(ch, {999: {"mcv": None}})[6].plain
    assert "+2" in votes_gated  # vote shown when the change is MCV-gated
    assert "+2" not in votes_plain  # blanked when no medium chain is required


def _cascade_change(num, ps, tail):
    # a change carrying the CI-bot trail of a medium-chain gated run on patchset `ps`
    url = (
        "https://ci.lan/job/checkmk/job/master/job/cv/job/trigger-pre-submit-tests-medium-gated/9/"
    )
    return {
        "number": num,
        "branch": "master",
        "subject": "x",
        "owner": {"username": "u"},
        "currentPatchSet": {"number": ps},
        "comments": [
            {
                "reviewer": {"username": "jenkins"},
                "message": f"Patch Set {ps}:\n\n{tail.format(url=url)}",
            }
        ],
    }


def test_gated_cascade_state_by_build():
    # the cross-patchset cascade parser, keyed on build number
    assert gm.gated_cascade_state(_cascade_change(1, 1, "Build started: {url}")) == "run"
    assert gm.gated_cascade_state(_cascade_change(1, 1, "{url} : SUCCESS")) == "ok"
    assert gm.gated_cascade_state(_cascade_change(1, 1, "{url} : FAILURE")) == "fail"
    assert gm.gated_cascade_state(_cascade_change(1, 1, "{url} : ABORTED (skipped)")) == "fail"
    assert (
        gm.gated_cascade_state({"number": 1, "currentPatchSet": {"number": 1}, "comments": []})
        is None
    )


def test_gated_run_state_detects_cascade():
    assert gm.gated_run_state(_cascade_change(1, 1, "Build started: {url}")) == "run"
    assert gm.gated_run_state(_cascade_change(1, 1, "{url} : FAILURE")) == "fail"
    # no cascade trail -> not triggered
    assert (
        gm.gated_run_state({"number": 1, "currentPatchSet": {"number": 1}, "comments": []}) is None
    )


def test_gated_run_state_cascade_survives_rebase():
    # the real bug: cascade build 321 started on PS8, chain rebased to PS9 where the cascade
    # posts nothing (only cv). Tracked by build number it's still running on PS9.
    casc = (
        "https://ci.lan/job/checkmk/job/master/job/cv/job/"
        "trigger-pre-submit-tests-medium-gated/321/"
    )
    ch = {
        "number": 1,
        "currentPatchSet": {"number": 9},
        "branch": "master",
        "subject": "x",
        "owner": {"username": "u"},
        "comments": [
            {
                "reviewer": {"username": "benjamin.knapp"},
                "message": f"Patch Set 8:\n\n{gm.GATED_SUBMIT_COMMENT}",
            },
            {
                "reviewer": {"username": "jenkins"},
                "message": f"Patch Set 8:\n\nBuild started: {casc}",
            },
            {
                "reviewer": {"username": "jenkins"},
                "message": "Patch Set 9:\n\nVerified+1 Build Successful\n\n"
                "https://ci.lan/job/x/job/test-gerrit/9/ : SUCCESS",
            },
        ],
    }
    assert gm.gated_cascade_state(ch) == "run"
    assert gm.gated_run_state(ch) == "run"
    # surfaced in the CI column even though the cascade isn't on the current patchset
    assert "mc●" in gm.ci_chips(ch).plain
    # ...and the row reads as gating, not "gated"
    text = " ".join(
        c.plain
        for c in gm.ChangeTable("q")._row(ch, {1: {"needs_mcv": True}})
        if hasattr(c, "plain")
    )
    assert "gating" in text and "gated " not in text


def test_gated_run_state_ignores_inner_cascade_subjob():
    # regression (change 147825): the gated run now has TWO jobs — the outer
    # `trigger-pre-submit-tests-medium-gated` wrapper that posts the authoritative
    # SUCCESS/FAILURE, and an inner `trigger-pre-submit-test-cascade-medium-gated`
    # sub-job that only posts "Build started" and never a terminal. The wrapper FAILED
    # (stranded on PS2 after a PS3 was cut), but the inner sub-job is stuck at "run".
    # GATED_JOB_MATCH must key off the wrapper, not the inner sub-job — else the status
    # stays " gating " forever instead of reading " gate✗ ".
    base = "https://ci.lan.tribe29.com/job/checkmk/job/master/job/cv/job"
    wrapper = f"{base}/trigger-pre-submit-tests-medium-gated/29/"
    inner = f"{base}/trigger-pre-submit-test-cascade-medium-gated/481/"
    ch = {
        "number": 147825,
        "branch": "master",
        "subject": "x",
        "owner": {"username": "u"},
        "currentPatchSet": {
            "number": 3,
            "approvals": [{"type": "Medium-Chain-Verified", "value": "-1"}],
        },
        "comments": [
            {
                "reviewer": {"username": "benjamin.knapp"},
                "message": f"Patch Set 2:\n\n{gm.GATED_SUBMIT_COMMENT}",
            },
            {
                "reviewer": {"username": "jenkins"},
                "message": f"Patch Set 2:\n\nBuild started: {wrapper}",
            },
            {
                "reviewer": {"username": "jenkins"},
                "message": f"Patch Set 2:\n\nBuild started: {inner}",
            },
            {
                "reviewer": {"username": "jenkins"},
                "message": f"Patch Set 2:\n\nBuild Failed \n\n{wrapper} : FAILURE (skipped)",
            },
        ],
    }
    # the wrapper's terminal FAILURE wins; the inner sub-job's stranded "run" is ignored
    assert gm.gated_cascade_state(ch) == "fail"
    assert gm.gated_run_state(ch) == "fail"
    text = " ".join(
        c.plain
        for c in gm.ChangeTable("q")._row(ch, {147825: {"needs_mcv": True}})
        if hasattr(c, "plain")
    )
    assert "gate✗" in text and "gating" not in text


# -------------------------------------------------------------------- change log (h)
def _hist_change():
    return {
        "number": 1,
        "subject": "x",
        "currentPatchSet": {"number": 3},
        "comments": [
            {
                "reviewer": {"username": "someone"},
                "timestamp": 1000,
                "message": "Uploaded patch set 1.",
            },
            {
                "reviewer": {"username": "someone"},
                "timestamp": 3000,
                "message": "Patch Set 2:\n\na patchset-level remark",
            },
            # the ssh query's stunted inline comment: no timestamp, current PS only
            {
                "reviewer": {"name": "Logan"},
                "file": "cmk/gui/main.py",
                "line": 42,
                "message": "ssh-supplied inline",
            },
        ],
    }


def _hist_text(screen):
    # _build_log nests Groups (each inline comment is one), so flatten recursively
    def flat(node):
        if hasattr(node, "renderables"):
            for r in node.renderables:
                yield from flat(r)
        elif hasattr(node, "plain"):
            yield node.plain
        elif hasattr(node, "_md"):  # ClickableMarkdown wraps a rich Markdown
            yield str(node._md.markup)
        else:
            yield str(node)

    return "\n".join(flat(screen._build_log()))


def test_change_log_merges_real_inline_comments_with_file_and_line():
    # the report this fixes: the ssh query passes --current-patch-set, so file-line
    # review comments barely reach the change log (a change with 21 comments showed 0).
    # With REST threads supplied, they appear WITH their code location and patchset.
    threads = {
        gm.PATCHSET_LEVEL: [
            [{"id": "p", "author": {"name": "Ann"}, "message": "ps level", "patch_set": 2}]
        ],
        "cmk/gui/main.py": [
            [
                {
                    "id": "a",
                    "author": {"name": "Logan"},
                    "line": 42,
                    "message": "rename this",
                    "unresolved": True,
                    "patch_set": 1,
                    "updated": "2026-07-23 09:00:00.000",
                },
                {
                    "id": "b",
                    "author": {"name": "Ben"},
                    "line": 42,
                    "message": "done",
                    "unresolved": False,
                    "patch_set": 2,
                    "updated": "2026-07-23 10:00:00.000",
                },
            ]
        ],
    }
    s = gm.HistoryScreen(_hist_change(), threads)
    txt = _hist_text(s)
    assert "rename this" in txt and "done" in txt  # the actual review conversation
    assert "cmk/gui/main.py:42" in txt  # ...with the code location
    assert "unresolved" in txt  # ...and its resolved state
    # the PS is tagged on the comment, not as a section header: comments interleave by
    # time, so an older-PS one lands mid-stream and a header would flip back and forth
    assert "⟲PS1" in txt  # change is on PS3
    # a patchset-level comment is ALREADY a change message — don't render it twice
    assert txt.count("ps level") == 0
    # REST supplied the real comments, so the ssh stub is dropped rather than duplicated
    assert "ssh-supplied inline" not in txt


def test_change_log_falls_back_to_ssh_inline_when_rest_unavailable():
    # offline / REST failure: better to show the stunted ssh comment than nothing
    s = gm.HistoryScreen(_hist_change(), {})
    txt = _hist_text(s)
    assert "ssh-supplied inline" in txt
    assert "cmk/gui/main.py:42" in txt


def test_change_log_orders_newest_first_across_both_sources():
    threads = {
        "f.py": [
            [
                {
                    "id": "a",
                    "author": {"name": "Logan"},
                    "line": 1,
                    "message": "INLINE_LATEST",
                    "patch_set": 3,
                    "updated": "2026-07-23 10:00:00.000",
                }
            ]
        ]
    }
    ch = _hist_change()
    # the inline comment's epoch is far later than the messages' 1000/3000 stamps
    s = gm.HistoryScreen(ch, threads)
    txt = _hist_text(s)
    assert txt.index("INLINE_LATEST") < txt.index("a patchset-level remark")
    assert txt.index("a patchset-level remark") < txt.index("Uploaded patch set 1.")


def test_rest_ts_parses_gerrit_timestamps():
    # Gerrit REST stamps are UTC — parsing them as local time would shift every inline
    # comment by the offset and mis-order the merged change log
    assert gm.gerrit_time("1970-01-01 00:00:01.000000000").timestamp() == 1
    assert (
        gm.gerrit_time("2026-07-23 09:00:00.000000000").timestamp()
        == gm.gerrit_time("2026-07-23 08:00:00.000000000").timestamp() + 3600
    )
    with pytest.raises(ValueError):  # garbage is an error, not the start of time
        gm.gerrit_time("garbage")


def test_the_connection_comes_from_the_url_the_config_or_the_checkout(monkeypatch, tmp_path):
    # --gerrit-url / gerrit_url keep scheme, port and path; gerrit_host names a host; the
    # checkout's origin is next and the package's default Gerrit last
    def found(cfg, *argv):
        monkeypatch.setattr(gm, "CFG", cfg)
        return asyncio.run(gm.find_remote(gm.parse_args(list(argv))))

    monkeypatch.delenv("CMK_REPO", raising=False)
    r = found({"gerrit_host": "g.example.com", "gerrit_project": "p"})
    assert r.change_url(3) == "https://g.example.com/c/p/+/3"
    r = found({"gerrit_url": "http://g:8080/r"}, "--project-name", "q")
    assert (r.host, r.change_url(3)) == ("g", "http://g:8080/r/c/q/+/3")
    r = found({"repo": str(tmp_path)})  # no checkout there
    assert r.https_url == gm.DEFAULT_GERRIT_URL


# ------------------------------------------------------------------ absence calendar
# Shapes taken verbatim from the real Personio feed: all-day events with an exclusive
# DTEND, half-day annotations in the SUMMARY, same-day DATE-TIME partial absences, and
# a Baden-Württemberg public-holiday calendar mixed into the same file.
_ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260803
DTEND;VALUE=DATE:20260804
SUMMARY:[Time off] Jane Doe
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260810
DTEND;VALUE=DATE:20260815
SUMMARY:[Time off] Klaus Mueller (½ last day)
END:VEVENT
BEGIN:VEVENT
DTSTART;TZID=Europe/Berlin;VALUE=DATE-TIME:20260805T130000
DTEND;TZID=Europe/Berlin;VALUE=DATE-TIME:20260805T170000
SUMMARY:[Time off] Half Dayer
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260803
DTEND;VALUE=DATE:20260804
SUMMARY:[Public holidays / Baden-Württemberg] 1. Weihnachtstag
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260803
DTEND;VALUE=DATE:20260804
SUMMARY:[Time off] Torsten Engler, Substitute: Lars Michelsen
END:VEVENT
END:VCALENDAR
"""
from datetime import date as _date  # noqa: E402


def test_absence_dtend_is_exclusive():
    # a one-day absence is DTSTART 0803 / DTEND 0804 — it must cover the 3rd, not the 4th
    assert "Jane Doe" in gm.parse_absences(_ICS, _date(2026, 8, 3))
    assert "Jane Doe" not in gm.parse_absences(_ICS, _date(2026, 8, 4))
    assert "Jane Doe" not in gm.parse_absences(_ICS, _date(2026, 8, 2))


def test_absence_spans_and_half_day_suffix():
    # 0810→0815 covers the 10th through the 14th; the "(½ last day)" annotation is not
    # part of the name and must not leak into the match keys
    for day in (10, 14):
        assert "Klaus Mueller" in gm.parse_absences(_ICS, _date(2026, 8, day))
    assert "Klaus Mueller" not in gm.parse_absences(_ICS, _date(2026, 8, 15))
    assert not any("½" in k for k in gm.parse_absences(_ICS, _date(2026, 8, 10)))


def test_absence_same_day_datetime_event_counts():
    # a partial day is a DATE-TIME pair on one date; naive exclusive-end arithmetic
    # would make that an empty range and silently drop it
    assert "Half Dayer" in gm.parse_absences(_ICS, _date(2026, 8, 5))


def test_absence_ignores_public_holiday_calendar():
    # the holiday events name a holiday, not a person — folding them in would invent
    # people and mark reviewers in other countries as away on a German-state holiday
    keys = gm.parse_absences(_ICS, _date(2026, 8, 3))
    assert not any("Weihnachtstag" in k for k in keys)


def test_absence_substitute_is_not_marked_absent():
    # "[Time off] Torsten Engler, Substitute: Lars Michelsen": Torsten is away, Lars is
    # covering for him. Marking the substitute would flag the one person guaranteed to
    # be at work; swallowing the whole string would derive "torsten.michelsen" and so
    # mark neither of them.
    keys = gm.parse_absences(_ICS, _date(2026, 8, 3))
    assert gm.is_absent(keys, "torsten.engler", "Torsten Engler")
    assert not gm.is_absent(keys, "lars.michelsen", "Lars Michelsen")
    assert "torsten.michelsen" not in keys


def test_absence_half_day_gets_its_own_marker():
    # "(½ last day)" on a 0810→0815 span means the 14th is a half day and the 10th–13th
    # are full — the annotation applies to that END of the span, not the whole booking
    keys10 = gm.parse_absences(_ICS, _date(2026, 8, 10))
    keys14 = gm.parse_absences(_ICS, _date(2026, 8, 14))
    assert gm.absence_mark(keys10, "klaus.mueller") == gm.VACATION_MARK
    assert gm.absence_mark(keys14, "klaus.mueller") == gm.VACATION_HALF_MARK
    # a same-day DATE-TIME booking is a few hours, so always partial
    assert (
        gm.absence_mark(gm.parse_absences(_ICS, _date(2026, 8, 5)), "half.dayer")
        == gm.VACATION_HALF_MARK
    )
    # a plain all-day absence stays a full-day mark, and present people get nothing
    assert (
        gm.absence_mark(gm.parse_absences(_ICS, _date(2026, 8, 3)), "jane.doe") == gm.VACATION_MARK
    )
    assert gm.absence_mark(keys10, "nobody.here") == ""


def test_absence_marks_are_two_cells_wide_so_the_name_starts_clear():
    # An absence mark butts straight against the reviewer name. ⛱ (U+26F1) is
    # East_Asian_Width=Ambiguous, so the terminal advanced one cell while the font
    # painted the emoji across two and the right half landed on the name's first
    # letter. VS16 did not help — the terminal ignores it. Only Wide codepoints do.
    import unicodedata

    from rich.cells import cell_len

    for mark in (gm.VACATION_MARK, gm.VACATION_HALF_MARK):
        assert cell_len(mark) == 2
        assert unicodedata.east_asian_width(mark[0]) == "W", mark
    # a narrow mark set in gmine.toml is padded instead of left to overdraw
    assert gm.two_cells("\u26f1") == "\u26f1 "
    assert gm.two_cells("\u00bd") == "\u00bd "
    assert gm.two_cells("\U0001f334") == "\U0001f334"  # already Wide, untouched
    assert gm.two_cells("") == ""  # marks disabled, no stray gap


def test_absence_unfolds_rfc5545_continuation_lines():
    # iCal folds any line past 75 octets by inserting CRLF + one space. The real feed's
    # longest SUMMARY is 72, so a name + ", Substitute: <name>" + a "(½ …)" annotation
    # crosses it. Folded and unfolded forms must parse identically — otherwise the name
    # is silently truncated and matches nobody.
    folded = (
        "BEGIN:VCALENDAR\r\n"
        "BEGIN:VEVENT\r\n"
        "DTSTART;VALUE=DATE:20260803\r\n"
        "DTEND;VALUE=DATE:20260804\r\n"
        "SUMMARY:[Time off] Bartholomew Fitzwilliam, Substitute: Hojja\r\n t Afsharan\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    keys = gm.parse_absences(folded, _date(2026, 8, 3))
    assert gm.is_absent(keys, "bartholomew.fitzwilliam")
    # the substitute is still not marked, and no truncated name leaked in
    assert not gm.is_absent(keys, "hojjat.afsharan")
    assert not any(k == "hojja" for k in keys)
    # a tab continuation folds the same way
    keys_tab = gm.parse_absences(
        folded.replace("\r\n t Afsharan", "\r\n\tt Afsharan"), _date(2026, 8, 3)
    )
    assert gm.is_absent(keys_tab, "bartholomew.fitzwilliam")


def test_absence_two_half_bookings_make_a_full_day():
    # a real case from the feed: the same person holds a "(½ first day)" and a
    # "(½ last day)" booking on the same single-day span — two half days, so they are
    # away all day. AND-ing "is this a half day?" flags would call that half-present.
    ics = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260803
DTEND;VALUE=DATE:20260804
SUMMARY:[Time off] Hojjat Afsharan (½ first day)
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260803
DTEND;VALUE=DATE:20260804
SUMMARY:[Time off] Hojjat Afsharan (½ last day)
END:VEVENT
END:VCALENDAR
"""
    keys = gm.parse_absences(ics, _date(2026, 8, 3))
    assert gm.absence_mark(keys, "hojjat.afsharan") == gm.VACATION_MARK
    # either booking on its own is still only a half day
    for drop in ("(½ first day)", "(½ last day)"):
        keep = [b for b in ics.split("BEGIN:VEVENT") if drop not in b]
        one = gm.parse_absences("BEGIN:VEVENT".join(keep), _date(2026, 8, 3))
        assert gm.absence_mark(one, "hojjat.afsharan") == gm.VACATION_HALF_MARK


def test_absence_full_day_beats_half_day():
    # two bookings on the same date, one half and one full: the person is simply away
    ics = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260803
DTEND;VALUE=DATE:20260804
SUMMARY:[Time off] Jane Doe (½ last day)
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20260803
DTEND;VALUE=DATE:20260804
SUMMARY:[Time off] Jane Doe
END:VEVENT
END:VCALENDAR
"""
    assert (
        gm.absence_mark(gm.parse_absences(ics, _date(2026, 8, 3)), "jane.doe") == gm.VACATION_MARK
    )


def test_absence_keys_derive_username_from_display_name():
    keys = gm.absence_keys("Jane Q. Doe")
    assert "jane.doe" in keys  # first.last, middle names ignored
    assert "Jane Q. Doe" in keys
    assert gm.absence_keys("  ") == set()


def test_absence_keys_cover_ascii_spellings_of_accented_names():
    # verified against real accounts in the checkmk git history: German umlauts expand
    # (Fürst -> fuerst) while other accents are simply dropped (Račić -> racic), and
    # Gerrit may hold the ASCII form as the *display name* too, not just the username
    assert "frans.fuerst" in gm.absence_keys("Frans Fürst")
    assert "luka.racic" in gm.absence_keys("Luka Račić")
    boesl = gm.absence_keys("Andreas Bösl")
    assert "andreas.boesl" in boesl
    assert "andreas boesl" in boesl  # ASCII display name, case-folded
    # the original spelling still matches, for accounts that kept it
    assert "andreas.bösl" in boesl


def test_is_absent_matches_username_or_display_name():
    away = gm.absence_keys("Jane Doe")
    assert gm.is_absent(away, "jane.doe", None)
    assert gm.is_absent(away, None, "Jane Doe")
    assert gm.is_absent(away, "Jane.Doe")  # case-insensitive
    assert not gm.is_absent(away, "john.roe", "John Roe")
    assert not gm.is_absent(set(), "jane.doe")  # feature off -> never marks


def test_vacation_aliases_map_nicknames_to_gerrit_accounts(monkeypatch):
    # Nicknames cannot be derived from a name — Personio's "Jay Shah" is Gerrit's
    # dhananjay.shah — so [vacation_aliases] in the config is the only way to reach
    # them. A string value and a list of them both work.
    monkeypatch.setattr(
        gm,
        "VACATION_ALIASES",
        {"jay shah": {"dhananjay.shah"}, "alexander zurhake": {"alex.zurhake", "a.zurhake"}},
    )
    assert "dhananjay.shah" in gm.absence_keys("Jay Shah")
    assert {"alex.zurhake", "a.zurhake"} <= gm.absence_keys("Alexander Zurhake")
    # the alias is additive, not a replacement — derived keys still work
    assert "jay.shah" in gm.absence_keys("Jay Shah")
    # and it reaches through a real parse, not just the key helper
    ics = _ICS.replace("[Time off] Jane Doe", "[Time off] Jay Shah")
    assert gm.is_absent(gm.parse_absences(ics, _date(2026, 8, 3)), "dhananjay.shah")


def test_vacation_aliases_empty_map_derives_only(monkeypatch):
    # with no aliases configured, only the rule-derived spellings appear — a nickname
    # is unreachable, which is exactly why the config knob exists
    monkeypatch.setattr(gm, "VACATION_ALIASES", {})
    keys = gm.absence_keys("Jay Shah")
    assert "jay.shah" in keys
    assert "dhananjay.shah" not in keys


def test_absent_today_is_off_without_a_configured_feed(monkeypatch):
    # no URL configured must mean no marks and no network, not a crash
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm, "VACATION_URL", "")
    gm.NET.absences.invalidate()
    assert gm.NET.absent_today() == {}


def test_absent_today_never_waits_on_the_ui_thread(monkeypatch):
    # a memo miss from row rendering must not block on the feed: it answers from the
    # last memo at once and refreshes in the background
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm, "VACATION_URL", "https://example.invalid/feed.ics")
    gm.NET.absences.invalidate()
    monkeypatch.setattr(gm.os.path, "getmtime", lambda p: 0.0)  # file cache is stale

    async def scenario():
        gate, fetched = asyncio.Event(), asyncio.Event()

        async def slow_fetch(url, seconds=20):
            await gate.wait()
            fetched.set()
            raise OSError("offline")

        monkeypatch.setattr(gm.NET, "fetch_text", slow_fetch)
        t0 = time.monotonic()
        assert gm.NET.absent_today() == {}
        assert time.monotonic() - t0 < 0.5
        gate.set()
        async with asyncio.timeout(5):
            await fetched.wait()  # the refresh did run, in the background
        await asyncio.gather(*gm._BACKGROUND)  # let it settle before monkeypatch restores

    asyncio.run(scenario())
    assert gm.NET.absent_today() == {}  # outside a loop: answers, starts nothing


def test_reviewers_cell_marks_the_absent_reviewer():
    # FAKE mode reports Logan Connolly away, so the fake change's two reviewers give
    # one marked and one unmarked name in the same cell
    ch = {
        "allReviewers": [
            {"username": "logan.connolly", "name": "Logan Connolly"},
            {"username": "someone.else", "name": "Someone Else"},
        ],
        "currentPatchSet": {"number": 1, "approvals": []},
    }
    plain = gm.reviewers_cell(ch, owner_u="benjamin.knapp").plain
    # the marker leads the name, which ell() still truncates to 12 chars as before
    assert gm.VACATION_MARK + gm.ell("logan.connolly", 12) in plain
    assert gm.VACATION_MARK + "someone.else" not in plain
    assert "someone.else" in plain


def _stale_vote_change(**over):
    """Change whose reviewer +2'd PS3 and got reset by PS4, plus the usual CI noise."""
    ch = {
        "allReviewers": [{"username": "logan.connolly", "name": "Logan Connolly"}],
        "currentPatchSet": {"number": 4, "approvals": []},
        "comments": [
            {
                "reviewer": {"username": "jenkins", "name": "Jenkins"},
                "message": "Patch Set 3: Verified+1\n\nhttps://ci/job/test-gerrit/1/ : SUCCESS",
            },
            {
                "reviewer": {"username": "logan.connolly", "name": "Logan Connolly"},
                "message": "Patch Set 3: Code-Review+2\n\nlgtm once the nit is fixed",
            },
        ],
    }
    ch.update(over)
    return ch


def test_stale_cr_vote_survives_the_next_patchset():
    # the whole point: "+2 with comments" means "+2 once implemented", so implementing
    # them (a new patchset, which makes Gerrit drop the vote) must not hide the +2
    v = gm.stale_cr_votes(_stale_vote_change())
    assert v["logan.connolly"] == (2, 3)
    assert v["Logan Connolly"] == (2, 3)  # either identity resolves


def test_stale_cr_vote_chips_dim_with_a_carry_marker():
    plain = gm.reviewers_cell(_stale_vote_change(), owner_u="benjamin.knapp").plain
    assert "⟲+2" in plain and "+2" in plain
    # a *current* vote wins and renders as the plain chip, never the carried-over one
    fresh = _stale_vote_change(
        currentPatchSet={
            "number": 4,
            "approvals": [
                {"type": "Code-Review", "value": "1", "by": {"username": "logan.connolly"}}
            ],
        }
    )
    assert gm.reviewers_cell(fresh, owner_u="benjamin.knapp").plain.endswith("+1")
    assert "⟲" not in gm.reviewers_cell(fresh, owner_u="benjamin.knapp").plain


def test_stale_cr_vote_is_buried_by_a_later_removal_or_downgrade():
    removed = _stale_vote_change()
    removed["comments"].append(
        {"reviewer": {"username": "logan.connolly"}, "message": "Patch Set 3: -Code-Review"}
    )
    assert gm.stale_cr_votes(removed) == {}
    down = _stale_vote_change()
    down["comments"].append(
        {
            "reviewer": {"username": "logan.connolly", "name": "Logan Connolly"},
            "message": "Patch Set 3: Code-Review-1\n\nactually, no",
        }
    )
    assert down and gm.stale_cr_votes(down)["logan.connolly"] == (-1, 3)


def test_stale_cr_votes_ignores_prose_and_the_current_patchset():
    # "Code-Review+2" in a comment body is text, not a vote; and a vote on the current
    # patchset is already in `approvals`, so re-reporting it would double-chip the row
    prose = _stale_vote_change(
        comments=[
            {
                "reviewer": {"username": "logan.connolly"},
                "message": "Patch Set 3:\n\nplease get a Code-Review+2 from the owner",
            },
            {
                "reviewer": {"username": "logan.connolly"},
                "message": "Patch Set 4: Code-Review+2\n\non the current one",
            },
        ]
    )
    assert gm.stale_cr_votes(prose) == {}


def test_votes_text_carries_the_older_vote_into_the_detail_pane():
    ch = _stale_vote_change(
        currentPatchSet={
            "number": 4,
            "approvals": [
                {"type": "Verified", "value": "1", "by": {"username": "jenkins", "name": "Jenkins"}}
            ],
        }
    )
    plain = gm.votes_text(ch).plain
    assert "Logan Connolly" in plain and "CR +2 ⟲PS3" in plain
    assert plain.count("Logan Connolly") == 1  # not listed twice alongside a fresh vote


def test_ci_chip_label_distinguishes_test_system_jobs():
    # Gerrit renamed almost every job to `test-system-*`; trimming only "test-" would
    # collapse them all to a single indistinguishable "syst" chip.
    assert gm.ci_chip_label("test-system-singlesite-pro") == "sing"
    assert gm.ci_chip_label("test-system-multisite-pro") == "mult"
    assert gm.ci_chip_label("test-system-update-pro") == "upda"
    assert gm.ci_chip_label("test-system-gui-pro") == "gui"  # trailing dash stripped
    assert gm.ci_chip_label("test-werks") == "werk"
    assert gm.ci_chip_label("winagt-build-linux") == "buil"
    assert gm.ci_chip_label("test-system-") == "?"  # never empty


def _chip(job):
    return gm.CI_LABEL.get(job) or gm.ci_chip_label(job)


def test_gui_crawlers_have_their_own_chips():
    assert _chip("test-system-gui-crawl") == "cwl"
    assert _chip("test-system-gui-crawl-xss") == "xss"


def test_gui_job_chips_are_distinguishable():
    # Every test-system-gui-* name trims to a bare "gui", so without explicit
    # labels these chips are indistinguishable in the list. Guards a regression
    # where dropping a CI_LABEL entry silently collapses two jobs onto one chip.
    jobs = [
        "test-system-gui-pro",
        "test-system-gui-crawl",
        "test-system-gui-crawl-xss",
    ]
    chips = [_chip(j) for j in jobs]
    assert len(set(chips)) == len(chips), chips


def test_ci_jobs_picker_entries_are_unique():
    names = [j for j, _ in gm.CI_JOBS]
    assert len(names) == len(set(names))  # no dupes after the rename
    assert all(n and not n.startswith("start:") for n in names)  # bare job names only


def test_heavy_entry_is_first_and_counts_its_jobs():
    name, label = gm.CI_JOBS[0]
    assert name == gm.HEAVY_ALL
    assert str(len(gm.HEAVY_JOBS)) in label  # label states how many fire
    # the sentinel must not collide with a real job the picker also offers
    assert gm.HEAVY_ALL not in gm.HEAVY_JOBS
    assert [j for j, _ in gm.CI_JOBS].count(gm.HEAVY_ALL) == 1


def test_ci_trigger_body_single_job_unchanged():
    jobs, msg = gm.ci_trigger_body("test-system-gui-pro")
    assert jobs == ["test-system-gui-pro"]
    assert msg == "start: test-system-gui-pro"  # still exactly one line


def test_ci_trigger_body_heavy_is_one_comment_with_every_job():
    jobs, msg = gm.ci_trigger_body(gm.HEAVY_ALL)
    assert jobs == gm.HEAVY_JOBS
    lines = msg.split("\n")
    assert len(lines) == len(gm.HEAVY_JOBS)  # one start: line per job...
    assert all(ln.startswith("start: ") for ln in lines)  # ...and nothing else
    assert lines == [f"start: {j}" for j in gm.HEAVY_JOBS]  # order preserved


def test_ci_trigger_body_heavy_covers_the_weblate_sync_set():
    # The set actually triggered for the 2.5 Weblate sync (Gerrit 150355) plus
    # singlesite-ultimate for broader reach. Guards against silent drift.
    assert set(gm.HEAVY_JOBS) >= {
        "test-system-gui-pro",
        "test-system-gui-crawl",
        "test-system-gui-cloud",
        "test-system-gui-ultimate",
        "test-system-gui-crawl-xss",
        "test-plugins-siteless",
    }


def test_ci_trigger_body_respects_custom_trigger_format(monkeypatch):
    monkeypatch.setattr(gm, "CI_TRIGGER", "please run {job}")
    monkeypatch.setattr(gm, "HEAVY_JOBS", ["a", "b"])
    _jobs, msg = gm.ci_trigger_body(gm.HEAVY_ALL)
    assert msg == "please run a\nplease run b"


def _triggered_change(cur, comment_ps):
    return {
        "number": 1,
        "branch": "master",
        "subject": "x",
        "owner": {"username": "u"},
        "currentPatchSet": {"number": cur},
        "comments": [
            {
                "reviewer": {"username": "benjamin.knapp"},
                "message": f"Patch Set {comment_ps}:\n\n{gm.GATED_SUBMIT_COMMENT}",
            }
        ],
    }


def test_gated_run_state_pending_before_ci_starts():
    # the ~40s gap: comment posted, cascade not yet started -> pending (not run)
    assert gm.gated_run_state(_triggered_change(8, 8)) == "pending"
    # a trigger on a pre-rebase patchset doesn't count for the current one
    assert gm.gated_run_state(_triggered_change(8, 7)) is None
    # gate voted down -> fail
    downvoted = {
        "number": 1,
        "currentPatchSet": {
            "number": 8,
            "approvals": [{"type": "Medium-Chain-Verified", "value": "-1"}],
        },
        "comments": [],
    }
    assert gm.gated_run_state(downvoted) == "fail"


def test_row_shows_submitted_chip_while_pending():
    # triggered via comment but cascade not started -> a yellow "submitted" chip
    t = gm.ChangeTable("q")
    text = " ".join(
        c.plain for c in t._row(_triggered_change(8, 8), {1: {}}) if hasattr(c, "plain")
    )
    assert "submitted" in text


def test_gated_run_state_tracks_rebase_cv():
    # the cascade rebases PS7 -> PS8, then runs cv on PS8 where there's no trigger comment;
    # while that CI churns the change must still read as in-flight (run), not "gated"
    cv = "https://ci.lan/job/checkmk/job/master/job/cv/job/test-gerrit/9/"
    trig = {
        "reviewer": {"username": "benjamin.knapp"},
        "message": f"Patch Set 7:\n\n{gm.GATED_SUBMIT_COMMENT}",
    }
    running = {
        "number": 1,
        "currentPatchSet": {"number": 8},
        "comments": [
            trig,
            {"reviewer": {"username": "jenkins"}, "message": f"Patch Set 8:\n\nBuild Started {cv}"},
        ],
    }
    assert gm.gated_run_state(running) == "run"
    # cv finished, nothing churning -> needs a re-trigger on the new patchset
    done = {
        "number": 1,
        "currentPatchSet": {"number": 8},
        "comments": [
            trig,
            {
                "reviewer": {"username": "jenkins"},
                "message": f"Patch Set 8:\n\nBuild Successful\n\n{cv} : SUCCESS",
            },
        ],
    }
    assert gm.gated_run_state(done) is None


def test_row_shows_gating_chip_once_triggered():
    # a triggered (in-flight) gated run shows "gating" even if MCV isn't UNSATISFIED
    # anymore (e.g. a +1 landed / was removed) — the marker keys off the CI run, not the vote
    t = gm.ChangeTable("q")
    ch = _cascade_change(999, 1, "Build started: {url}")
    text = " ".join(c.plain for c in t._row(ch, {999: {}}) if hasattr(c, "plain"))
    assert "gating" in text
    failed = _cascade_change(999, 1, "{url} : FAILURE")
    assert "gate✗" in " ".join(c.plain for c in t._row(failed, {999: {}}) if hasattr(c, "plain"))


def _gated_chain(head_tail):
    # head (#1) carrying the gated-run trail `head_tail`, stacked on #2 -> #3
    head = _cascade_change(1, 1, head_tail)
    head["dependsOn"] = [{"number": 2}]
    return [
        head,
        {
            "number": 2,
            "branch": "master",
            "subject": "x",
            "owner": {"username": "u"},
            "currentPatchSet": {"number": 1},
            "dependsOn": [{"number": 3}],
        },
        {
            "number": 3,
            "branch": "master",
            "subject": "x",
            "owner": {"username": "u"},
            "currentPatchSet": {"number": 1},
        },
    ]


def test_order_chains_propagates_head_gate_to_members():
    # the gated submit on the head rebases + submits the whole ancestor chain, so the
    # members inherit the head's in-flight state (with the head's number, for messages)
    ordered = gm.order_chains(_gated_chain("Build started: {url}"))
    assert [c["_chain_gate"] for c in ordered] == [None, ("run", 1), ("run", 1)]
    # same for the pre-cascade "submitted" phase
    ordered = gm.order_chains(_gated_chain(gm.GATED_SUBMIT_COMMENT))
    assert [c["_chain_gate"] for c in ordered] == [None, ("pending", 1), ("pending", 1)]
    # a head that isn't in the gated flow propagates nothing
    ordered = gm.order_chains(_gated_chain("{url} : FAILURE"))
    assert [c["_chain_gate"] for c in ordered] == [None, None, None]


def test_order_chains_gate_does_not_leak_onto_a_fork_sibling():
    # A gated submit rebases and submits its change's ANCESTORS. A fork sibling is not an
    # ancestor — that run does not carry it — so it must not wear the head's State chip.
    chain = _gated_chain("Build started: {url}")  # #1 gated, on #2, on #3
    sibling = {
        "number": 4,
        "branch": "master",
        "subject": "x",
        "owner": {"username": "u"},
        "currentPatchSet": {"number": 1},
        "dependsOn": [{"number": 3}],
    }
    by = {c["number"]: c for c in gm.order_chains([*chain, sibling])}
    assert by[2]["_chain_gate"] == ("run", 1)  # ancestors of the gated change
    assert by[3]["_chain_gate"] == ("run", 1)
    assert by[1]["_chain_gate"] is None  # the gated change uses its own state
    assert by[4]["_chain_gate"] is None  # the sibling is untouched by the run
    assert by[4]["_chain"] == "├"


def test_order_chains_merged_head_propagates_no_gate():
    # a landed head is out of the flow — its ancestors landed with it
    chain = _gated_chain("Build started: {url}")
    chain[0]["status"] = "MERGED"
    assert [c["_chain_gate"] for c in gm.order_chains(chain)] == [None, None, None]


def test_effective_gate_prefers_the_more_advanced_state():
    plain = {"number": 2, "currentPatchSet": {"number": 1}, "comments": []}
    assert gm.effective_gate(plain) is None
    assert gm.effective_gate({**plain, "_chain_gate": ("run", 1)}) == "run"
    # an inherited run overrides the member's own stale fail from an earlier attempt
    failed = _cascade_change(2, 1, "{url} : FAILURE")
    assert gm.effective_gate({**failed, "_chain_gate": ("run", 1)}) == "run"
    # ...but a member already running isn't downgraded to the head's "submitted"
    running = _cascade_change(2, 1, "Build started: {url}")
    assert gm.effective_gate({**running, "_chain_gate": ("pending", 1)}) == "run"


def test_row_marks_whole_chain_gating():
    # every row of a chain whose head is gating shows the chip, not just the head
    t = gm.ChangeTable("q")
    for ch in gm.order_chains(_gated_chain("Build started: {url}")):
        text = " ".join(
            c.plain for c in t._row(ch, {ch["number"]: {"needs_mcv": True}}) if hasattr(c, "plain")
        )
        assert "gating" in text, ch["number"]
    for ch in gm.order_chains(_gated_chain(gm.GATED_SUBMIT_COMMENT)):
        text = " ".join(c.plain for c in t._row(ch, {ch["number"]: {}}) if hasattr(c, "plain"))
        assert "submitted" in text, ch["number"]


def test_row_keeps_member_conflict_over_inherited_gate():
    # a conflicting member still reads "conflict" — that's why the run will fail
    t = gm.ChangeTable("q")
    member = gm.order_chains(_gated_chain("Build started: {url}"))[1]
    text = " ".join(c.plain for c in t._row(member, {2: {"conflict": True}}) if hasattr(c, "plain"))
    assert "conflict" in text and "gating" not in text


def test_action_submit_blocks_double_trigger():
    # [s] on a change whose gated run is already in flight warns instead of re-firing it
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        ch = t.current_change()
        orig = ch.get("comments")  # FAKE_CHANGES is shared: restore it
        ch["comments"] = list(orig or []) + [
            {
                "reviewer": {"username": "jenkins"},
                "message": f"Patch Set {ch['currentPatchSet']['number']}:\n\n"
                "Build started: https://ci.lan/job/x/job/"
                "trigger-pre-submit-tests-medium-gated/9/",
            }
        ]
        n = ch["number"]
        app._unres.setdefault(app._vid(), {})[n] = {"mcv": "UNSATISFIED", "needs_mcv": True}
        before = type(app.screen).__name__
        try:
            app.action_submit()
            await pilot.pause()
            assert type(app.screen).__name__ == before  # no ConfirmScreen — guarded
        finally:
            if orig is None:
                ch.pop("comments", None)
            else:
                ch["comments"] = orig

    run(body)


def test_action_submit_blocks_when_chain_head_is_gating():
    # [s] on a chain member: the head's run already carries it, so don't fire a second one
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        ch = t.current_change()  # FAKE_CHANGES is shared
        n = ch["number"]
        ch["_chain_gate"] = ("run", 999999)
        app._unres.setdefault(app._vid(), {})[n] = {"mcv": "UNSATISFIED", "needs_mcv": True}
        before = type(app.screen).__name__
        try:
            app.action_submit()
            await pilot.pause()
            assert type(app.screen).__name__ == before  # no ConfirmScreen — guarded
        finally:
            ch.pop("_chain_gate", None)

    run(body)


def _inject_rebased_cascade(ch, casc):
    # a change whose current PS has cv, plus a cascade started on the previous PS
    ps = ch["currentPatchSet"]["number"]
    orig = ch.get("comments")
    ch["comments"] = list(orig or []) + [
        {
            "reviewer": {"username": "jenkins"},
            "message": f"Patch Set {ps - 1}:\n\nBuild started: {casc}",
        },
        {
            "reviewer": {"username": "jenkins"},
            "message": f"Patch Set {ps}:\n\nBuild Started https://ci.lan/job/x/job/test-gerrit/9/",
        },
    ]
    return orig


def test_jenkins_open_lists_rebased_cascade():
    # [j] open-CI list includes the medium-chain cascade even when it's on an older PS
    casc = "https://ci.lan/job/x/job/trigger-pre-submit-tests-medium-gated/321/"

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        ch = t.current_change()
        orig = _inject_rebased_cascade(ch, casc)
        try:
            app.action_jenkins()
            await pilot.pause()
            assert type(app.screen).__name__ == "PickScreen"
            assert casc in [v for _, v in app.screen.options]
        finally:
            if orig is None:
                ch.pop("comments", None)
            else:
                ch["comments"] = orig

    run(body)


def test_crash_group_key_and_copy_menu():
    # [X] opens the crash group straight away; [y] offers it as a copyable link
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        ch = t.current_change()
        orig = ch.get("commitMessage")
        ch["commitMessage"] = "fix thing\n\nCrash-Group-ID: 4644\nChange-Id: I1"
        opened: list = []
        real_open = gm.open_url
        gm.open_url = opened.append
        try:
            await pilot.press("X")
            await pilot.pause()
            assert opened == [gm.CRASH + "4644"]
            app.action_copy_menu()
            await pilot.pause()
            assert type(app.screen).__name__ == "CopyScreen"
            assert gm.CRASH + "4644" in [v for _, v in app.screen.options]
        finally:
            gm.open_url = real_open
            if orig is None:
                ch.pop("commitMessage", None)
            else:
                ch["commitMessage"] = orig

    run(body)


def test_copy_menu_lists_rebased_cascade():
    # [y] copy menu includes the medium-chain cascade URL too
    casc = "https://ci.lan/job/x/job/trigger-pre-submit-tests-medium-gated/321/"

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        ch = t.current_change()
        orig = _inject_rebased_cascade(ch, casc)
        try:
            app.action_copy_menu()
            await pilot.pause()
            assert type(app.screen).__name__ == "CopyScreen"
            assert casc in [v for _, v in app.screen.options]
        finally:
            if orig is None:
                ch.pop("comments", None)
            else:
                ch["comments"] = orig

    run(body)


def test_action_submit_runs_gated_when_needs_mcv():
    # [s] on an MCV-gated change offers to post the gated-submit comment, not POST submit
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        n = t.current_change()["number"]
        app._unres.setdefault(app._vid(), {})[n] = {"mcv": "UNSATISFIED", "needs_mcv": True}
        app.action_submit()
        await pilot.pause()
        assert type(app.screen).__name__ == "ConfirmScreen"
        assert "gated-submit: medium-chain" in app.screen.prompt

    run(body)


def test_action_submit_warns_when_other_gates_block():
    # MCV unsatisfied but not the only blocker -> warn, don't push a submit confirm
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        n = t.current_change()["number"]
        app._unres.setdefault(app._vid(), {})[n] = {"mcv": "UNSATISFIED", "needs_mcv": False}
        before = type(app.screen).__name__
        app.action_submit()
        await pilot.pause()
        assert type(app.screen).__name__ == before  # no ConfirmScreen pushed

    run(body)


def test_long_comment_renders_plain_not_markdown():
    # long comments (CI-bot logs) render as plain Text, not Markdown — parsing big
    # messages is what blocked navigating to patchset-level comments for seconds.
    # Short comments render via ClickableMarkdown (md rendering + clickable links).
    scr = gm.DiffScreen.__new__(gm.DiffScreen)
    scr.ps = 1
    scr._expand_comments = False

    def md_count(group):
        return sum(
            1 for r in getattr(group, "renderables", []) if isinstance(r, gm.ClickableMarkdown)
        )

    long_msg = "\n".join(f"log line {i}" for i in range(40))  # > 20 lines -> plain
    g = scr._render_thread(
        [{"author": {"name": "ci"}, "message": long_msg, "unresolved": True, "patch_set": 1}]
    )
    assert md_count(g) == 0
    short = scr._render_thread(
        [
            {
                "author": {"name": "x"},
                "message": "fix `foo` SUP-1",
                "unresolved": True,
                "patch_set": 1,
            }
        ]
    )
    assert md_count(short) == 1


def _thread_plain(scr, message):
    from rich.console import Console

    g = scr._render_thread(
        [{"author": {"name": "ci"}, "message": message, "unresolved": True, "patch_set": 1}]
    )
    console = Console(width=100)
    return "".join(seg.text for seg in console.render(g, console.options))


def test_expand_comments_toggles_truncation():
    # long comments are truncated to COMMENT_MAX_LINES so tall widgets don't block the
    # UI; `e` (action_toggle_expand_comments) shows them in full instead — one flag for
    # every thread on the change, no per-comment state.
    scr = gm.DiffScreen.__new__(gm.DiffScreen)
    scr.ps = 1
    long_msg = "\n".join(f"log line {i}" for i in range(40))

    scr._expand_comments = False
    collapsed = _thread_plain(scr, long_msg)
    assert "more lines" in collapsed and "log line 39" not in collapsed

    scr._expand_comments = True
    full = _thread_plain(scr, long_msg)
    assert "log line 39" in full and "more lines" not in full


def test_diff_expand_key_flips_flag_and_drops_cache():
    # the key is wired on DiffScreen and must invalidate the per-file renderable cache —
    # truncation is baked into the built widgets, so a stale cache would show the old form
    async def body(app, pilot):
        scr = await open_change(app, pilot)
        assert scr._expand_comments is False
        scr._comment_cache["some/file.py"] = ["stale renderable"]
        await pilot.press("e")
        for _ in range(4):
            await pilot.pause()
        assert scr._expand_comments is True
        assert "some/file.py" not in scr._comment_cache
        await pilot.press("e")
        for _ in range(4):
            await pilot.pause()
        assert scr._expand_comments is False

    run(body)


def _thread_click_actions(scr, message):
    from rich.console import Console

    g = scr._render_thread(
        [{"author": {"name": "x"}, "message": message, "unresolved": True, "patch_set": 1}]
    )
    console = Console(width=80)
    actions = []
    for seg in console.render(g, console.options):
        st = seg.style
        meta = getattr(st, "meta", None) if st is not None else None
        if meta and meta.get("@click"):
            actions.append(meta["@click"])
    return " ".join(actions)


def test_open_url_action_survives_modal_check_action():
    # clickable links inside a modal (comment URLs, werk/jira refs in the diff) fire
    # `app.open_url` via @click meta, which routes through App.check_action just like a
    # key binding. The modal guard suppresses app bindings so the modal owns the keyboard
    # — but it must NOT suppress open_url, or links in the diff/comments silently die.
    async def body(app, pilot):
        app.action_detail()  # push DiffScreen (a ModalScreen)
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, gm.ModalScreen)
        assert app.check_action("open_url", ()) is True  # links stay live
        assert app.check_action("refresh", ()) is False  # other app bindings suppressed
        assert app.check_action("force_quit", ()) is True  # quit still global

    run(body)


def test_comment_links_get_click_action():
    # comment links render clickable: the link segment carries a Textual @click=open_url
    # action (not just OSC-8, which the app's mouse capture eats). Both explicit markdown
    # links AND — the common Gerrit case — bare pasted URLs must work.
    scr = gm.DiffScreen.__new__(gm.DiffScreen)
    scr.ps = 1
    md_url = "https://forum.checkmk.com/t/some-topic/12345"
    md = _thread_click_actions(scr, f"see [the thread]({md_url}) for context")
    assert "open_url" in md and md_url in md
    bare_url = "https://crash.checkmk.com/group/show/9981"
    bare = _thread_click_actions(scr, f"reproduced, see {bare_url} for the trace")
    assert "open_url" in bare and bare_url in bare


def test_list_shows_resolved_comment_count():
    # the change list shows unresolved (💬N) AND resolved (✓N) comment counts
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        n = t.current_change()["number"]
        t.load(t.changes, {n: {"unres": 1, "resolved": 2}})
        await pilot.pause()
        ccol = next(k for k, c in t.columns.items() if str(c.label).strip() == "C")
        cell = t.get_cell(str(n), ccol)
        assert "💬1" in cell.plain and "✓2" in cell.plain

    run(body)


# --------------------------------------------------------------------------- suggesters
def test_query_suggester():
    qs = gm.QuerySuggester()
    assert asyncio.run(qs.get_suggestion("stat")) == "status:"
    assert asyncio.run(qs.get_suggestion("status:me")) == "status:merged"
    assert asyncio.run(qs.get_suggestion("owner:self -rev")) == "owner:self -reviewer:"
    assert asyncio.run(qs.get_suggestion("is:w")) == "is:wip"


def test_mention_suggester_local():
    ms = gm.MentionSuggester()
    # no @ -> nothing; trailing space -> nothing
    assert asyncio.run(ms.get_suggestion("no mention here")) is None
    assert (
        asyncio.run(ms.get_suggestion("@a")) in (None,) or True
    )  # network-dependent, just no crash


def test_elapsed_timed_snooze_wakes_on_tick(monkeypatch):
    # a timed snooze that has elapsed is woken by the 1s tick (no full reload needed),
    # clearing it from TRIAGE and refreshing the tabs/badge
    import time as _t

    from textual.widgets import TabbedContent

    async def body(app, pilot):
        gm.TRIAGE["snoozed"].clear()
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        n = t.current_change()["number"]
        gm.TRIAGE["snoozed"][str(n)] = f"until:{int(_t.time()) - 1}"  # already elapsed
        app._tick()
        await pilot.pause()
        assert str(n) not in gm.TRIAGE["snoozed"]  # woken
        assert "💤" not in str(app.query_one(TabbedContent).get_tab("mine").label)
        gm.TRIAGE["snoozed"].clear()

    run(body)


def test_submit_chain_walks_parents_only():
    # a submit lands the change and its ANCESTORS ("+parents") — the rows below it in
    # its chain block. Children and fork siblings are untouched and must not be pulled
    # into the refresh.
    async def body(app, pilot):
        app._model = {
            "mine": [
                {"number": 5, "dependsOn": [{"number": 4}]},  # child of the submitted one
                {"number": 4, "dependsOn": [{"number": 3}]},
                {"number": 9, "dependsOn": [{"number": 3}]},  # fork sibling off the same base
                {"number": 3, "dependsOn": [{"number": 2}]},
                {"number": 2},
            ]
        }
        app._expanded = {}
        assert app.submit_chain(4) == [4, 3, 2]
        assert app.submit_chain(2) == [2]  # a base has no parents
        # an ancestor no tab holds ends the walk — there'd be no row to patch anyway
        app._model = {"mine": [{"number": 7, "dependsOn": [{"number": 6}]}]}
        assert app.submit_chain(7) == [7]
        # a dependency cycle must not spin forever
        app._model = {
            "mine": [
                {"number": 1, "dependsOn": [{"number": 2}]},
                {"number": 2, "dependsOn": [{"number": 1}]},
            ]
        }
        assert app.submit_chain(1) == [1, 2]

    run(body)


def test_submit_chain_stops_at_a_merged_or_abandoned_parent():
    # A merged change's dependsOn is the commit before it on the branch, so with the
    # Merged tab loaded the walk ran down the branch history: submitting one change
    # offered to close the tickets of 25 long-merged changes of other people.
    async def body(app, pilot):
        app._model = {
            "mine": [
                {"number": 5, "status": "NEW", "dependsOn": [{"number": 4}]},
                {"number": 4, "status": "NEW", "dependsOn": [{"number": 3}]},
            ],
            "merged": [
                {"number": 3, "status": "MERGED", "dependsOn": [{"number": 2}]},
                {"number": 2, "status": "MERGED"},
            ],
        }
        app._expanded = {}
        assert app.submit_chain(5) == [5, 4]
        app._model["merged"][0]["status"] = "ABANDONED"
        assert app.submit_chain(5) == [5, 4]

    run(body)


def test_bulk_submit_offers_the_parents_a_reload_already_shows_merged(monkeypatch):
    # The chains are walked before the first submit: a reload landing between two
    # submits shows the parents merged, and a walk made then would drop their tickets.
    async def body(app, pilot):
        offered = []
        monkeypatch.setattr(gm, "FAKE", False)

        def submit_and_reload(path, body):
            for c in app._model["mine"]:
                c["status"] = "MERGED"

        _fake_gerrit(monkeypatch, post=_as_coro(submit_and_reload))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(type(app), "refresh_changes", lambda self, nums: None)
        monkeypatch.setattr(type(app), "paint_local", lambda self, patched: None)
        monkeypatch.setattr(type(app), "offer_jira_close", lambda self, nums: offered.extend(nums))
        app._model = {
            "mine": [
                {"number": 5, "status": "NEW", "dependsOn": [{"number": 4}]},
                {"number": 4, "status": "NEW"},
            ]
        }
        app._expanded = {}
        app._bulk_submit([5], [])
        await app.workers.wait_for_complete()
        assert offered == [5, 4]

    run(body)


def test_open_only_views_are_the_ones_a_landed_row_leaves():
    async def body(app, pilot):
        assert app._open_only("mine")
        assert app._open_only("review")  # the OR (is:wip …) arm is open too
        assert not app._open_only("closed")
        assert not app._open_only("merged")
        app._search_query = "change:150555"  # a search for one change keeps it
        assert not app._open_only("search")
        app._search_query = "status:open owner:self"
        assert app._open_only("search")

    run(body)


def test_landed_rows_leave_the_list_without_a_full_reload():
    # submitting used to trigger refresh_all purely so the merged rows would disappear.
    # A targeted refresh now drops them itself, and the cursor follows to the first
    # survivor below rather than snapping back to the top.
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        t.move_cursor(row=0)
        await pilot.pause()
        gone = t.changes[0]["number"]
        below = t.changes[1]["number"]
        before = t.row_count

        app._patch_changes([{**t.changes[0], "status": "MERGED"}], {})
        await pilot.pause()

        assert t.row_count == before - 1
        assert gone not in [c["number"] for c in t.changes]
        assert gone not in [c["number"] for c in app._model["mine"]]
        assert gone not in app._unres.get("mine", {})
        assert t.current_change()["number"] == below  # cursor followed downward

    run(body)


def test_still_open_rows_are_patched_not_dropped():
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        n = t.changes[0]["number"]
        before = t.row_count
        app._patch_changes([{**t.changes[0], "subject": "patched in place"}], {})
        await pilot.pause()
        assert t.row_count == before
        assert next(c for c in t.changes if c["number"] == n)["subject"] == "patched in place"

    run(body)


def test_submit_refreshes_the_chain_instead_of_everything(monkeypatch):
    async def body(app, pilot):
        # these assert about requests/refreshes, not the optimistic repaint;
        # their call_from_thread stub runs inline on the worker thread, where the
        # repaint's detail render has no event loop to set its prefetch timer on
        monkeypatch.setattr(type(app), "paint_local", lambda self, patched: None)
        posts, targeted, full = [], [], []
        monkeypatch.setattr(gm, "FAKE", False)
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b: posts.append(p)))
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(
            type(app), "refresh_changes", lambda self, nums: targeted.append(list(nums))
        )
        monkeypatch.setattr(type(app), "refresh_all", lambda self, *a, **k: full.append(True))
        app._model = {"mine": [{"number": 5, "dependsOn": [{"number": 4}]}, {"number": 4}]}
        app._expanded = {}
        app._submit(5)
        await app.workers.wait_for_complete()
        assert posts == ["changes/5/submit"]
        assert targeted == [[5, 4]] and full == []  # the chain, not a full reload

    run(body)


def test_vote_screen_submit_refreshes_the_chain_but_a_vote_does_not(monkeypatch):
    # VoteScreen can vote OR submit; only the submit lands the parents too, so it
    # dismisses with SUBMITTED and the caller widens the refresh
    async def body(app, pilot):
        seen = []
        monkeypatch.setattr(
            type(app), "refresh_changes", lambda self, nums: seen.append(list(nums))
        )
        app._model = {"mine": [{"number": 5, "dependsOn": [{"number": 4}]}, {"number": 4}]}
        app._expanded = {}
        app.after_vote(5, gm.SUBMITTED)
        app.after_vote(5, True)
        app.after_vote(5, False)
        assert seen == [[5, 4], [5]]

    run(body)


def test_submit_targets_drop_ancestors_of_other_targets():
    # marking a whole chain and pressing [s] must be ONE submit of the tip: the
    # ancestors ride along, and asking Gerrit for them separately 409s
    async def body(app, pilot):
        app._model = {
            "mine": [
                {"number": 5, "dependsOn": [{"number": 4}]},
                {"number": 4, "dependsOn": [{"number": 3}]},
                {"number": 3},
                {"number": 9},
            ]
        }
        app._expanded = {}
        assert app._submit_targets([5, 4, 3, 9]) == [5, 9]
        assert app._submit_targets([4, 9]) == [4, 9]  # 5 unmarked -> 4 is a real target

    run(body)


def test_shift_space_selects_every_row_between_the_anchor_and_the_cursor():
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        t.move_cursor(row=0)
        await pilot.pause()
        await pilot.press("space")
        t.move_cursor(row=t.row_count - 1)
        await pilot.pause()
        await pilot.press("shift+space")
        keys = [t.coordinate_to_cell_key((r, 0)).row_key.value for r in range(t.row_count)]
        assert t.selected == {int(k) for k in keys}
        assert all(str(t.get_cell(k, t._sel_col)) == "\u2713" for k in keys)
        # re-anchored on the cursor, so a second range press walks on from here
        assert t._sel_anchor == t.current_change()["number"]
        t.action_clear_select()
        assert t.selected == set() and t._sel_anchor is None

    run(body)


def test_shift_space_without_an_anchor_just_toggles_the_cursor_row():
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        t.move_cursor(row=0)
        await pilot.pause()
        await pilot.press("shift+space")
        assert t.selected == {t.current_change()["number"]}
        t.action_clear_select()

    run(body)


def test_shift_space_only_adds_and_keeps_rows_marked_outside_the_range():
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        # the sample tabs hold 2 rows; a range that leaves rows out needs a few more
        t.load(
            [
                {
                    "number": 900000 + i,
                    "subject": f"row {i}",
                    "project": "check_mk",
                    "branch": "master",
                    "owner": {"username": "benjamin.knapp"},
                    "currentPatchSet": {"number": 1},
                    "lastUpdated": 0,
                }
                for i in range(5)
            ],
            {},
        )
        t.focus()
        last = t.row_count - 1
        assert last >= 3
        t.move_cursor(row=last)
        await pilot.pause()
        await pilot.press("space")  # marked, but outside the range below
        t.move_cursor(row=1)
        await pilot.pause()
        await pilot.press("space")  # anchor
        t.move_cursor(row=0)
        await pilot.pause()
        await pilot.press("shift+space")  # upwards range: rows 1 -> 0
        keys = [t.coordinate_to_cell_key((r, 0)).row_key.value for r in range(t.row_count)]
        assert t.selected == {int(keys[0]), int(keys[1]), int(keys[last])}
        t.action_clear_select()

    run(body)


def test_bulk_submit_confirms_once_for_the_selection(monkeypatch):
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        a, b = t.changes[0]["number"], t.changes[1]["number"]
        # the sample's two rows are a chain (submitting the tip would cover the base);
        # the parent walk reads _model, so drop the link there to get two real targets
        app._model = {"mine": [{"number": a}, {"number": b}]}
        app._expanded = {}
        vid = app._vid()
        app._unres.setdefault(vid, {})[a] = {}
        app._unres[vid][b] = {}
        t.selected = {a, b}
        called = []
        monkeypatch.setattr(
            type(app),
            "_bulk_submit",
            lambda self, ready, gated: called.append((sorted(ready), gated)),
        )
        app.action_submit()
        await pilot.pause()
        assert type(app.screen).__name__ == "ConfirmScreen"
        assert f"#{a}" in app.screen.prompt and f"#{b}" in app.screen.prompt
        app.screen.dismiss(True)
        await pilot.pause()
        assert called == [(sorted([a, b]), [])]
        t.selected.clear()

    run(body)


def test_bulk_submit_posts_each_and_refreshes_every_chain_once(monkeypatch):
    async def body(app, pilot):
        # these assert about requests/refreshes, not the optimistic repaint;
        # their call_from_thread stub runs inline on the worker thread, where the
        # repaint's detail render has no event loop to set its prefetch timer on
        monkeypatch.setattr(type(app), "paint_local", lambda self, patched: None)
        posts, refreshed = [], []
        monkeypatch.setattr(gm, "FAKE", False)
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b=None: posts.append(p)))
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(
            type(app), "refresh_changes", lambda self, nums: refreshed.append(list(nums))
        )
        app._model = {
            "mine": [
                {"number": 5, "dependsOn": [{"number": 4}]},
                {"number": 4},
                {"number": 8},
                {"number": 9},
            ]
        }
        app._expanded = {}
        app._bulk_submit([5, 8], [9])
        await app.workers.wait_for_complete()
        assert posts == [
            "changes/5/submit",
            "changes/8/submit",
            "changes/9/revisions/current/review",
        ]
        # one refresh covering every chain that moved — 5's parent 4 rides along
        assert refreshed == [[5, 4, 8, 9]]

    run(body)


def test_bulk_submit_says_so_when_every_target_is_blocked(monkeypatch):
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        a, b = t.changes[0]["number"], t.changes[1]["number"]
        app._model = {"mine": [{"number": a}, {"number": b}]}  # two targets, not a chain
        app._expanded = {}
        vid = app._vid()
        blocked = {"mcv": "UNSATISFIED", "needs_mcv": False}
        app._unres.setdefault(vid, {})[a] = dict(blocked)
        app._unres[vid][b] = dict(blocked)
        t.selected = {a, b}
        notes = []
        monkeypatch.setattr(app, "notify", lambda m, **k: notes.append(m))
        before = type(app.screen).__name__
        app.action_submit()
        await pilot.pause()
        assert type(app.screen).__name__ == before  # no confirm for a doomed submit
        assert any("nothing to submit" in n for n in notes)
        t.selected.clear()

    run(body)


def test_mark_pending_puts_the_spinner_on_the_row():
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        n = t.changes[0]["number"]
        app._mark_pending([n])
        await pilot.pause()
        assert str(t.get_cell(str(n), t._col_keys[0])) == "⟳"
        app._restore_rows([n])
        await pilot.pause()
        assert str(t.get_cell(str(n), t._col_keys[0])) != "⟳"

    run(body)


def test_an_action_marks_its_row_pending_before_the_request(monkeypatch):
    # the ⟳ used to appear only once the refresh AFTER the request started, so a slow
    # round-trip read as a swallowed keypress
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        n = t.changes[0]["number"]
        order = []
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a, **k: fn(*a, **k))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(type(app), "refresh_changes", lambda self, nums: None)
        monkeypatch.setattr(
            type(app), "_mark_pending", lambda self, nums: order.append(("mark", list(nums)))
        )
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b=None: order.append(("post", p))))
        app._set_wip(n, True)
        await app.workers.wait_for_complete()
        assert order[0] == ("mark", [n])  # dimmed first, then the POST
        assert order[1][0] == "post"

    run(body)


def test_a_failed_action_undims_its_row(monkeypatch):
    # nothing else would: a reload only repaints rows whose data changed, and a failed
    # action changed none — the row would keep spinning forever
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        n = t.changes[0]["number"]
        restored, notes = [], []
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a, **k: fn(*a, **k))
        monkeypatch.setattr(app, "notify", lambda m, **k: notes.append(str(m)))
        monkeypatch.setattr(type(app), "_mark_pending", lambda self, nums: None)
        monkeypatch.setattr(
            type(app), "_restore_rows", lambda self, nums: restored.append(list(nums))
        )

        def boom(path, body=None):
            raise RuntimeError("boom")

        _fake_gerrit(monkeypatch, post=_as_coro(boom))
        app._set_wip(n, True)
        await app.workers.wait_for_complete()
        assert restored == [[n]]
        assert any("boom" in m for m in notes)

    run(body)


def test_attention_undims_when_there_is_nothing_to_refetch(monkeypatch):
    # [A] doesn't refresh (attention isn't in the list query), so it has to clear its
    # own marker rather than leaving the rows dimmed
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        n = t.changes[0]["number"]
        marked, restored = [], []
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a, **k: fn(*a, **k))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b=None: None))
        monkeypatch.setattr(
            type(app), "_mark_pending", lambda self, nums: marked.append(list(nums))
        )
        monkeypatch.setattr(
            type(app), "_restore_rows", lambda self, nums: restored.append(list(nums))
        )
        app._set_reviewer_attention([n], "logan.connolly", True)
        await app.workers.wait_for_complete()
        assert marked == [[n]] and restored == [[n]]

    run(body)


def test_bulk_submit_marks_every_row_before_the_first_post(monkeypatch):
    # a selection submits sequentially, so without an up-front mark the rows further
    # down look untouched for seconds
    async def body(app, pilot):
        # these assert about requests/refreshes, not the optimistic repaint;
        # their call_from_thread stub runs inline on the worker thread, where the
        # repaint's detail render has no event loop to set its prefetch timer on
        monkeypatch.setattr(type(app), "paint_local", lambda self, patched: None)
        order = []
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a, **k: fn(*a, **k))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(type(app), "refresh_changes", lambda self, nums: None)
        monkeypatch.setattr(
            type(app), "_mark_pending", lambda self, nums: order.append(("mark", list(nums)))
        )
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b=None: order.append(("post", p))))
        app._model = {
            "mine": [
                {"number": 5, "dependsOn": [{"number": 4}]},
                {"number": 4},
                {"number": 8},
                {"number": 9},
            ]
        }
        app._expanded = {}
        app._bulk_submit([5, 8], [9])
        await app.workers.wait_for_complete()
        # the whole set — both chains and the gated one — before any request
        assert order[0] == ("mark", [5, 4, 8, 9])
        assert [p for kind, p in order[1:] if kind == "post"] == [
            "changes/5/submit",
            "changes/8/submit",
            "changes/9/revisions/current/review",
        ]

    run(body)


def test_tab_snooze_indicator_survives_patch():
    # a targeted patch (action / async conflict-reply probe) must NOT wipe the 💤 count:
    # it was passing the visible (snoozed-excluded) list to _tab_label -> 💤 vanished
    from textual.widgets import TabbedContent

    async def body(app, pilot):
        gm.TRIAGE["snoozed"].clear()
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        n = t.current_change()["number"]
        app._do_snooze([n], "1h")
        await pilot.pause()
        tab = app.query_one(TabbedContent).get_tab("mine")
        assert "💤" in str(tab.label)
        ch = next(c for c in app._model["mine"] if c["number"] == n)
        app._patch_changes([ch], {n: app._unres.get("mine", {}).get(n, {})})
        await pilot.pause()
        assert "💤" in str(tab.label)  # indicator must persist
        gm.TRIAGE["snoozed"].clear()

    run(body)


def test_tab_label_shows_snoozed_count(monkeypatch):
    # the tab counter shows visible count + 💤<n> snoozed (hidden) changes
    from textual.widgets import TabbedContent

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        nums = [c["number"] for c in t.changes]
        assert len(nums) >= 1
        tab = app.query_one(TabbedContent).get_tab("mine")
        gm.TRIAGE["snoozed"].clear()
        app._tab_label("mine", app._model["mine"], app._unres.get("mine", {}))
        assert "💤" not in str(tab.label)
        gm.TRIAGE["snoozed"][str(nums[0])] = "update:1"  # snooze one
        app._tab_label("mine", app._model["mine"], app._unres.get("mine", {}))
        await pilot.pause()
        lbl = str(tab.label)
        assert "💤1" in lbl  # snoozed count shown
        gm.TRIAGE["snoozed"].clear()

    run(body)


def test_a_fired_watch_turns_its_tab_red_until_acknowledged():
    from textual.widgets import TabbedContent

    async def body(app, pilot):
        _watch_state()
        try:
            num = app._model["mine"][0]["number"]
            tab = app.query_one(TabbedContent).get_tab("mine")
            gm.log_event("watch", "⏰ all CI jobs done", num=num, prio=True)
            app._tab_label("mine", app._model["mine"], app._unres.get("mine", {}))
            assert tab.has_class("alert") and not tab.has_class("attn")
            gm.ack_alerts(num)
            app._tab_label("mine", app._model["mine"], app._unres.get("mine", {}))
            assert not tab.has_class("alert")
        finally:
            _watch_state()

    run(body)


# --------------------------------------------------------------------------- triage
def test_apply_triage_snooze_and_wake(monkeypatch):
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"5": "100"}})
    t = gm.ChangeTable.__new__(gm.ChangeTable)
    t.show_snoozed = False
    same = [{"number": 5, "lastUpdated": 100}]  # unchanged -> hidden
    assert t._apply_triage(same) == []
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"5": "100"}})
    bumped = [{"number": 5, "lastUpdated": 200}]  # updated -> auto-woken + shown
    assert t._apply_triage(bumped) == bumped
    assert "5" not in gm.TRIAGE["snoozed"]


def test_snooze_relative_and_update(monkeypatch):
    import time as _t

    t = gm.ChangeTable.__new__(gm.ChangeTable)
    t.show_snoozed = False
    now = _t.time()
    monkeypatch.setattr(
        gm, "TRIAGE", {"pinned": set(), "snoozed": {"7": f"until:{int(now + 3600)}"}}
    )
    assert t._apply_triage([{"number": 7, "lastUpdated": 1}]) == []  # timed, still snoozed
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"7": f"until:{int(now - 5)}"}})
    assert t._apply_triage([{"number": 7, "lastUpdated": 1}]) == [
        {"number": 7, "lastUpdated": 1}
    ]  # elapsed
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"7": "update:100"}})
    assert t._apply_triage([{"number": 7, "lastUpdated": 100}]) == []  # update, unchanged
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"7": "update:100"}})
    assert t._apply_triage([{"number": 7, "lastUpdated": 200}]) == [
        {"number": 7, "lastUpdated": 200}
    ]


def test_reconcile_drops_terminal_snoozes():
    # The header 💤 badge counted every snoozed key, but tabs only count snoozes whose
    # change is loaded. Snoozes for merged/abandoned changes are gone from every open-only
    # tab and can never wake (no new patchset will ever arrive) -> they showed in the badge
    # but in no tab. A reload reconciles them away; an open change merely outside the query
    # window (not confirmed terminal) stays snoozed.
    async def body(app, pilot):
        gm.TRIAGE["snoozed"].clear()
        gm.TRIAGE["snoozed"].update(
            {
                "900": "ps:1",  # orphan, merged    -> drop
                "901": "ps:1",  # orphan, abandoned -> drop
                "902": "ps:1",  # orphan, still open -> keep
                "903": "ps:1",
            }
        )  # loaded in a tab    -> keep
        collected = {"mine": [{"number": 903}]}
        statuses = {900: "MERGED", 901: "ABANDONED", 902: "NEW"}
        orig_q, orig_fake, orig_cft = gm.gerrit_query, gm.FAKE, app.call_from_thread
        gm.gerrit_query = _as_coro(
            lambda q: [{"number": n, "status": s} for n, s in statuses.items()]
        )
        gm.FAKE = False
        app.call_from_thread = lambda fn, *a: fn(*a)  # run the UI-thread hop inline
        try:
            await app._reconcile_triage(collected)
            await pilot.pause()
        finally:
            gm.gerrit_query, gm.FAKE, app.call_from_thread = orig_q, orig_fake, orig_cft
        assert "900" not in gm.TRIAGE["snoozed"]  # merged orphan dropped
        assert "901" not in gm.TRIAGE["snoozed"]  # abandoned orphan dropped
        assert "902" in gm.TRIAGE["snoozed"]  # open orphan kept
        assert "903" in gm.TRIAGE["snoozed"]  # loaded change never queried, kept
        gm.TRIAGE["snoozed"].clear()

    run(body)


def test_reconcile_drops_pins_and_hands_off_of_closed_changes():
    # the header counted every pin and hands-off mark, also those of changes merged
    # or abandoned long ago, so 📌 and 🚫🤖 matched nothing in the tabs; an abandoned
    # change can be restored, so its hands-off opt-out from automation stays
    async def body(app, pilot):
        gm.TRIAGE["pinned"] = {"900", "901", "902"}
        gm.TRIAGE["hands_off"] = {900, 901, 902, 903}
        statuses = {900: "MERGED", 901: "ABANDONED", 902: "NEW"}
        orig_q, orig_fake = gm.gerrit_query, gm.FAKE
        asked = []

        def query(q):
            asked.append(q)
            return [{"number": n, "status": s} for n, s in statuses.items()]

        gm.gerrit_query = _as_coro(query)
        gm.FAKE = False
        try:
            await app._reconcile_triage({"mine": [{"number": 903}]})
            await pilot.pause()
        finally:
            gm.gerrit_query, gm.FAKE = orig_q, orig_fake
        assert asked == ["change:900 OR change:901 OR change:902"]  # one query, loaded skipped
        assert gm.TRIAGE["pinned"] == {"902"}  # open orphan kept
        assert gm.TRIAGE["hands_off"] == {901, 902, 903}
        gm.TRIAGE["pinned"], gm.TRIAGE["hands_off"] = set(), set()

    run(body)


def test_reconcile_lifts_the_marks_a_merged_gated_submit_put_on_its_children():
    # the gated run doesn't carry the children and fork siblings it marked hands off,
    # so nothing else would ever free them once it merged
    async def body(app, pilot):
        gm.TRIAGE["hands_off"] = {900, 950, 951, 960}
        gm.TRIAGE["gated_off"] = {"900": [950, 951], "901": [960]}
        orig_q, orig_fake = gm.gerrit_query, gm.FAKE
        gm.gerrit_query = _as_coro(
            lambda q: [{"number": 900, "status": "MERGED"}, {"number": 901, "status": "NEW"}]
        )
        gm.FAKE = False
        try:
            await app._reconcile_triage({"mine": [{"number": 950}, {"number": 951}]})
            await pilot.pause()
        finally:
            gm.gerrit_query, gm.FAKE = orig_q, orig_fake
        assert gm.TRIAGE["hands_off"] == {960}
        assert gm.TRIAGE["gated_off"] == {"901": [960]}
        gm.TRIAGE["hands_off"], gm.TRIAGE["gated_off"] = set(), {}

    run(body)


def test_automation_locks_skip_expired_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_LOCKS", str(tmp_path))
    soon, gone = time.time() + 600, time.time() - 1
    (tmp_path / "gogootter-mine.json").write_text(
        json.dumps({"changes": {"7": {"reason": "on its chain", "expires": soon}}})
    )
    (tmp_path / "arch-watch.json").write_text(
        json.dumps({"changes": {"8": {"reason": "review pending", "expires": gone}}})
    )
    assert gm.automation_locks() == {7: [("gogootter-mine", "on its chain")]}


def test_automation_locks_skip_malformed_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_LOCKS", str(tmp_path))
    soon = time.time() + 600
    (tmp_path / "gogootter-mine.json").write_text(
        json.dumps(
            {
                "changes": {
                    "7": {"reason": "on its chain", "expires": soon},
                    "8": "not a dict",
                    "9": {"expires": None},
                    "ten": {"expires": soon},
                }
            }
        )
    )
    (tmp_path / "arch-watch.json").write_text(json.dumps({"changes": []}))
    (tmp_path / "gerrit-babysit-master.json").write_text(json.dumps([1, 2]))
    assert gm.automation_locks() == {7: [("gogootter-mine", "on its chain")]}


def test_a_running_workflow_marks_the_row_and_the_detail_pane(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_LOCKS", str(tmp_path))

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        n = t.current_change()["number"]
        assert gm.RUNNING_MARK not in t.get_cell(str(n), col(t, "!")).plain
        (tmp_path / "gerrit-babysit-master.json").write_text(
            json.dumps(
                {
                    "changes": {
                        str(n): {"reason": "working on its chain", "expires": time.time() + 600}
                    }
                }
            )
        )
        await wait_until(pilot, lambda: gm.RUNNING_MARK in t.get_cell(str(n), col(t, "!")).plain)
        hdr = app.query_one(f"#hdr-{app._vid()}", gm.Static)
        assert "gerrit-babysit-master: working on its chain" in _rich_text(hdr.render())

    run(body)


def test_an_expired_lock_unmarks_the_row_without_a_file_change(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_LOCKS", str(tmp_path))

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        n = t.current_change()["number"]
        (tmp_path / "gogootter-mine.json").write_text(
            json.dumps({"changes": {str(n): {"expires": time.time() + 2}}})
        )
        mark = lambda: gm.RUNNING_MARK in t.get_cell(str(n), col(t, "!")).plain
        assert await wait_until(pilot, mark, tries=500)
        assert await wait_until(pilot, lambda: not mark(), tries=500)

    run(body)


def test_reconcile_keeps_snoozes_when_query_fails():
    # a network hiccup during reconciliation must never drop snoozes
    async def body(app, pilot):
        gm.TRIAGE["snoozed"].clear()
        gm.TRIAGE["snoozed"]["900"] = "ps:1"
        orig_q, orig_fake = gm.gerrit_query, gm.FAKE

        def boom(q):
            raise RuntimeError("network down")

        gm.gerrit_query = _as_coro(boom)
        gm.FAKE = False
        try:
            await app._reconcile_triage({"mine": [{"number": 903}]})
            await pilot.pause()
        finally:
            gm.gerrit_query, gm.FAKE = orig_q, orig_fake
        assert "900" in gm.TRIAGE["snoozed"]  # untouched on failure
        gm.TRIAGE["snoozed"].clear()

    run(body)


def test_search_view_reveals_snoozed(monkeypatch):
    # the Search view always shows snoozed changes (reveal_snoozed); mine/review/cc hide them
    ch = {"number": 5, "lastUpdated": 1, "currentPatchSet": {"number": 1}}
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"5": "ps:1"}})
    search = gm.ChangeTable.__new__(gm.ChangeTable)
    search.show_snoozed = False
    search.reveal_snoozed = True
    assert search._apply_triage([ch]) == [ch]  # shown in Search
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"5": "ps:1"}})
    normal = gm.ChangeTable.__new__(gm.ChangeTable)
    normal.show_snoozed = False
    normal.reveal_snoozed = False
    assert normal._apply_triage([ch]) == []  # hidden elsewhere


def test_snooze_until_next_patchset(monkeypatch):
    # "until next patchset" snoozes survive CI/comment noise (lastUpdated bumps) and
    # wake only when the patchset number changes
    t = gm.ChangeTable.__new__(gm.ChangeTable)
    t.show_snoozed = False

    def ch(ps, lu):
        return {"number": 8, "lastUpdated": lu, "currentPatchSet": {"number": ps}}

    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"8": "ps:3"}})
    assert t._apply_triage([ch(3, 100)]) == []  # same PS -> hidden
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"8": "ps:3"}})
    assert t._apply_triage([ch(3, 999)]) == []  # CI bumped lastUpdated, same PS -> still hidden
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {"8": "ps:3"}})
    assert t._apply_triage([ch(4, 100)]) == [ch(4, 100)]  # new patchset -> woken
    assert "8" not in gm.TRIAGE["snoozed"]


def _plus2_app(monkeypatch, me="benjamin.knapp"):
    """A bare GmineApp stub for the +2 rule — no pilot needed, it only touches TRIAGE."""
    app = gm.GmineApp.__new__(gm.GmineApp)
    app._me_username = me
    app._model = {}
    app.notify = lambda *a, **k: None
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "auto": {}})
    monkeypatch.setattr(gm, "save_triage", lambda t: None)
    return app


def _ch_plus2(num=8, ps=3, who="benjamin.knapp", value="2"):
    return {
        "number": num,
        "currentPatchSet": {
            "number": ps,
            "approvals": [{"type": "Code-Review", "value": value, "by": {"username": who}}],
        },
    }


def test_my_cr_vote_reads_current_patchset_approvals():
    # my own +2 comes from the ssh query's approvals — no extra request for the rule
    me = "benjamin.knapp"
    assert gm.my_cr_vote(_ch_plus2(), me) == 2
    assert gm.my_cr_vote(_ch_plus2(value="1"), me) == 1
    assert gm.my_cr_vote(_ch_plus2(who="logan.connolly"), me) == 0  # someone else's +2
    assert gm.my_cr_vote({"currentPatchSet": {"number": 3}}, me) == 0
    assert gm.my_cr_vote(_ch_plus2(), "") == 0  # unknown identity
    # email fallback: some approvals carry no username
    by_mail = {
        "number": 8,
        "currentPatchSet": {
            "number": 3,
            "approvals": [
                {"type": "Code-Review", "value": "2", "by": {"email": "benjamin.knapp@example.com"}}
            ],
        },
    }
    assert gm.my_cr_vote(by_mail, me) == 2


def test_plus2_auto_snoozes_review_tab_only(monkeypatch):
    # +2 on the Review tab -> snoozed until the next patchset; the same change on any
    # other tab is left alone (it's my own change there, not a review I finished)
    app = _plus2_app(monkeypatch)
    app._auto_snooze_plus2("review", [_ch_plus2()])
    assert gm.TRIAGE["snoozed"] == {"8": "ps:3"}
    assert gm.TRIAGE["auto"] == {"8": "3"}

    app = _plus2_app(monkeypatch)
    app._auto_snooze_plus2("mine", [_ch_plus2()])
    assert gm.TRIAGE["snoozed"] == {}


def test_plus2_only_fires_at_plus2(monkeypatch):
    app = _plus2_app(monkeypatch)
    app._auto_snooze_plus2(
        "review",
        [
            _ch_plus2(value="1"),
            _ch_plus2(num=9, value="-1"),
            _ch_plus2(num=10, who="logan.connolly"),
        ],
    )
    assert gm.TRIAGE["snoozed"] == {}


def test_plus2_respects_a_manual_wake(monkeypatch):
    # waking an auto-snoozed change (z) must stick: the rule re-arms only on a new
    # patchset, otherwise the next reload would hide it again on every tick
    app = _plus2_app(monkeypatch)
    app._auto_snooze_plus2("review", [_ch_plus2()])
    gm.TRIAGE["snoozed"].pop("8")  # what action_snooze's wake does
    app._auto_snooze_plus2("review", [_ch_plus2()])
    assert gm.TRIAGE["snoozed"] == {}  # stays awake at this patchset

    app._auto_snooze_plus2("review", [_ch_plus2(ps=4)])  # new patchset -> re-arms
    assert gm.TRIAGE["snoozed"] == {"8": "ps:4"}


def test_plus2_leaves_another_snooze_alone(monkeypatch):
    # a change I snoozed for an hour keeps that snooze; the rule doesn't overwrite it
    app = _plus2_app(monkeypatch)
    gm.TRIAGE["snoozed"]["8"] = "until:99999999999"
    app._auto_snooze_plus2("review", [_ch_plus2()])
    assert gm.TRIAGE["snoozed"] == {"8": "until:99999999999"}
    assert gm.TRIAGE["auto"] == {}


def _review_row(app, num=8, ps=3, approvals=None):
    """Put one change on the review tab and return its table."""
    ch = {
        "number": num,
        "subject": "under review",
        "project": "check_mk",
        "branch": "master",
        "owner": {"username": "logan.connolly"},
        "currentPatchSet": {"number": ps, "approvals": approvals or []},
    }
    app._apply("review", [dict(ch)], {})
    return app.query_one("#tbl-review", gm.ChangeTable), ch


def _plus2_of(ch, who="benjamin.knapp"):
    return {
        **ch,
        "currentPatchSet": {
            **ch["currentPatchSet"],
            "approvals": [{"type": "Code-Review", "value": "2", "by": {"username": who}}],
        },
    }


def test_plus2_hides_the_row_on_the_refresh_that_carries_it(monkeypatch):
    # Voting +2 with `v` goes through _patch_changes, not _apply, and _apply was the
    # only place the rule ran — so the change you had just finished reviewing sat on
    # the tab until the next background reload.
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "auto": {}})
    monkeypatch.setattr(gm, "save_triage", lambda t: None)
    monkeypatch.setattr(gm.ChangeTable, "show_snoozed", False)

    async def body(app, pilot):
        app._me_username = "benjamin.knapp"
        tbl, ch = _review_row(app)
        assert tbl.row_count == 1
        app._patch_changes([_plus2_of(ch)], {})
        await pilot.pause()
        assert gm.TRIAGE["snoozed"] == {"8": "ps:3"}
        assert tbl.row_count == 0  # and the row is gone right away

    run(body)


def test_plus2_row_stays_while_snoozed_are_shown(monkeypatch):
    # Z reveals snoozed rows; the rule still records the snooze, but nothing is dropped.
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "auto": {}})
    monkeypatch.setattr(gm, "save_triage", lambda t: None)
    monkeypatch.setattr(gm.ChangeTable, "show_snoozed", True)

    async def body(app, pilot):
        app._me_username = "benjamin.knapp"
        tbl, ch = _review_row(app)
        app._patch_changes([_plus2_of(ch)], {})
        await pilot.pause()
        assert gm.TRIAGE["snoozed"] == {"8": "ps:3"}
        assert tbl.row_count == 1  # revealed, so it stays put

    run(body)


def test_refresh_does_not_auto_snooze_outside_the_review_tab(monkeypatch):
    # a +2 on a change that isn't on the review tab is somebody approving my work
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "auto": {}})
    monkeypatch.setattr(gm, "save_triage", lambda t: None)
    monkeypatch.setattr(gm.ChangeTable, "show_snoozed", False)

    async def body(app, pilot):
        app._me_username = "benjamin.knapp"
        ch = {
            "number": 8,
            "subject": "my own change",
            "project": "check_mk",
            "branch": "master",
            "owner": {"username": "benjamin.knapp"},
            "currentPatchSet": {"number": 3, "approvals": []},
        }
        app._apply("mine", [dict(ch)], {})
        tbl = app.query_one("#tbl-mine", gm.ChangeTable)
        app._patch_changes([_plus2_of(ch)], {})
        await pilot.pause()
        assert gm.TRIAGE["snoozed"] == {}
        assert tbl.row_count == 1

    run(body)


def test_refresh_wakes_a_ps_snooze_whose_patchset_moved(monkeypatch):
    # _patch_changes asks _apply_triage, so the wake half of the rule works here too:
    # a new patchset on an auto-snoozed change brings the row back rather than hiding it
    monkeypatch.setattr(
        gm, "TRIAGE", {"pinned": set(), "snoozed": {"8": "ps:3"}, "auto": {"8": "3"}}
    )
    monkeypatch.setattr(gm, "save_triage", lambda t: None)
    monkeypatch.setattr(gm.ChangeTable, "show_snoozed", True)  # so the row is there to patch

    async def body(app, pilot):
        app._me_username = "benjamin.knapp"
        tbl, ch = _review_row(app)
        assert tbl.row_count == 1
        app._patch_changes([{**ch, "currentPatchSet": {"number": 4, "approvals": []}}], {})
        await pilot.pause()
        assert "8" not in gm.TRIAGE["snoozed"]  # woken, not hidden
        assert tbl.row_count == 1

    run(body)


def test_plus2_rule_can_be_switched_off(monkeypatch):
    app = _plus2_app(monkeypatch)
    monkeypatch.setattr(gm, "AUTO_SNOOZE_PLUS2", False)
    app._auto_snooze_plus2("review", [_ch_plus2()])
    assert gm.TRIAGE["snoozed"] == {}


def test_triage_roundtrip_keeps_auto_records(tmp_path, monkeypatch):
    # the record survives a restart — otherwise every launch would re-snooze a change
    # the user had woken by hand
    f = tmp_path / "triage.json"
    monkeypatch.setattr(gm, "TRIAGE_FILE", str(f))
    gm.save_triage({"pinned": {1}, "snoozed": {"8": "ps:3"}, "auto": {"8": "3"}})
    assert gm.load_triage() == {
        "pinned": {1},
        "snoozed": {"8": "ps:3"},
        "auto": {"8": "3"},
        "hands_off": set(),
        "gated_off": {},
    }
    # a triage.json written before this feature has no "auto" key at all
    f.write_text(json.dumps({"pinned": [], "snoozed": {"8": "ps:3"}}))
    assert gm.load_triage()["auto"] == {}


def test_triage_roundtrip_keeps_hands_off_as_a_list(tmp_path, monkeypatch):
    # the otter babysitters and gogootter read "hands_off" straight from the file
    f = tmp_path / "triage.json"
    monkeypatch.setattr(gm, "TRIAGE_FILE", str(f))
    gm.save_triage({"pinned": set(), "snoozed": {}, "hands_off": {9, 3}})
    assert json.loads(f.read_text())["hands_off"] == [3, 9]
    assert gm.load_triage()["hands_off"] == {3, 9}


def test_hands_off_toggles_marks_and_saves(monkeypatch):
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}})
    saved = []
    monkeypatch.setattr(gm, "save_triage", lambda t: saved.append(set(t["hands_off"])))

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        n = t.current_change()["number"]
        await pilot.press("L")
        await pilot.pause()
        assert saved[-1] == {n}
        assert gm.HANDS_OFF_MARK in t.get_cell(str(n), col(t, "!")).plain
        await pilot.press("L")
        await pilot.pause()
        assert saved[-1] == set()
        assert gm.HANDS_OFF_MARK not in t.get_cell(str(n), col(t, "!")).plain

    run(body)


def test_gates_roundtrip_keeps_other_consumers(tmp_path, monkeypatch):
    # the otter polls read gates.json; a consumer the modal does not show must survive
    f = tmp_path / "gates.json"
    f.write_text(json.dumps({"other-workflow": ["x"]}))
    monkeypatch.setattr(gm, "OTTER_GATES", str(f))
    gm.save_gates({"gogootter-mine": ["arch-watch"], "gerrit-babysit": []})
    assert json.loads(f.read_text()) == {"gogootter-mine": ["arch-watch"], "other-workflow": ["x"]}
    assert gm.load_gates()["gogootter-mine"] == ["arch-watch"]


def test_save_gates_never_overwrites_what_it_cannot_parse(tmp_path, monkeypatch):
    f = tmp_path / "gates.json"
    f.write_text("{")
    monkeypatch.setattr(gm, "OTTER_GATES", str(f))
    with pytest.raises(ValueError):
        gm.save_gates({"gogootter-mine": ["arch-watch"]})
    assert f.read_text() == "{"
    assert list(tmp_path.iterdir()) == [f]


def test_mark_producers_reads_each_label(tmp_path, monkeypatch):
    (tmp_path / "arch-watch.json").write_text(json.dumps({"label": "Architecture review"}))
    (tmp_path / "broken.json").write_text("{")
    monkeypatch.setattr(gm, "OTTER_MARKS", str(tmp_path))
    assert gm.mark_producers() == {"arch-watch": "Architecture review", "broken": "broken"}


def test_the_gates_modal_saves_what_is_ticked(tmp_path, monkeypatch):
    marks = tmp_path / "marks"
    marks.mkdir()
    (marks / "arch-watch.json").write_text(json.dumps({"label": "Architecture review"}))
    gates = tmp_path / "gates.json"
    gates.write_text(json.dumps({"gogootter-mine": ["arch-watch"]}))
    monkeypatch.setattr(gm, "OTTER_MARKS", str(marks))
    monkeypatch.setattr(gm, "OTTER_GATES", str(gates))

    async def body(app, pilot):
        await pilot.press("ctrl+g")
        await wait_until(pilot, lambda: type(app.screen).__name__ == "GatesScreen")
        listing = app.screen.query_one("#gates", gm.SelectionList)
        assert listing.selected == ["gogootter-mine\tarch-watch"]
        listing.select("gerrit-babysit\tarch-watch")
        listing.deselect("gogootter-mine\tarch-watch")
        await pilot.press("s")
        await pilot.pause()
        assert json.loads(gates.read_text()) == {"gerrit-babysit": ["arch-watch"]}

    run(body)


def test_the_gates_modal_offers_no_consumer_its_own_marks(tmp_path, monkeypatch):
    marks = tmp_path / "marks"
    marks.mkdir()
    for name in ("arch-watch", "gogootter-mine"):
        (marks / f"{name}.json").write_text(json.dumps({"label": name}))
    monkeypatch.setattr(gm, "OTTER_MARKS", str(marks))
    monkeypatch.setattr(gm, "OTTER_GATES", str(tmp_path / "gates.json"))

    async def body(app, pilot):
        await pilot.press("ctrl+g")
        await wait_until(pilot, lambda: type(app.screen).__name__ == "GatesScreen")
        listing = app.screen.query_one("#gates", gm.SelectionList)
        values = [listing.get_option_at_index(i).value for i in range(listing.option_count)]
        assert "gogootter-mine\tgogootter-mine" not in values
        assert "gerrit-babysit\tgogootter-mine" in values

    run(body)


def test_the_gates_modal_needs_a_producer(monkeypatch, tmp_path):
    monkeypatch.setattr(gm, "OTTER_MARKS", str(tmp_path / "none"))
    monkeypatch.setattr(gm, "OTTER_GATES", str(tmp_path / "gates.json"))

    async def body(app, pilot):
        before = type(app.screen).__name__
        await pilot.press("ctrl+g")
        await pilot.pause()
        assert type(app.screen).__name__ == before
        assert not (tmp_path / "gates.json").exists()

    run(body)


def _write_marks(directory, revision, verdict="findings", scope=None):
    directory.mkdir(exist_ok=True)
    (directory / "arch-watch.json").write_text(
        json.dumps(
            {
                "label": "Architecture review",
                "scope": scope or {"project": "check_mk", "branch": "master", "wip": False},
                "marks": {revision: [{"verdict": verdict, "at": time.time() - 120}]}
                if revision
                else {},
            }
        )
    )


def test_revision_marks_and_gate_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_MARKS", str(tmp_path / "marks"))
    monkeypatch.setattr(gm, "OTTER_GATES", str(tmp_path / "gates.json"))
    _write_marks(tmp_path / "marks", "abc")
    (tmp_path / "gates.json").write_text(json.dumps({"gogootter-mine": ["arch-watch"]}))
    assert [(n, m["verdict"]) for n, _, m in gm.revision_marks("abc")] == [
        ("arch-watch", "findings")
    ]
    assert gm.gate_waits("abc", "check_mk", "master", False) == {}
    # unmarked and in scope: held back; another branch is outside arch-watch's scope
    assert gm.gate_waits("def", "check_mk", "master", False) == {"gogootter-mine": ["arch-watch"]}
    assert gm.gate_waits("def", "check_mk", "2.5.0", False) == {}


def test_the_detail_pane_shows_marks_and_waiting_gates(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_MARKS", str(tmp_path / "marks"))
    monkeypatch.setattr(gm, "OTTER_GATES", str(tmp_path / "gates.json"))
    (tmp_path / "gates.json").write_text(json.dumps({"gerrit-babysit": ["arch-watch"]}))

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        ch = t.current_change()
        monkeypatch.setattr(app, "_me_username", (ch.get("owner") or {}).get("username"))
        rev = "f00dfeed"  # the sample changes carry no revision
        monkeypatch.setitem(ch.setdefault("currentPatchSet", {}), "revision", rev)
        scope = {"project": ch.get("project"), "branch": ch.get("branch")}
        hdr = app.query_one(f"#hdr-{app._vid()}", gm.Static)
        _write_marks(tmp_path / "marks", None, scope=scope)
        app._render_detail()
        await pilot.pause()
        assert "babysitters: wait for arch-watch" in _rich_text(hdr.render())
        _write_marks(tmp_path / "marks", rev, scope=scope)
        os.utime(tmp_path / "marks" / "arch-watch.json", (time.time() + 5, time.time() + 5))
        app._render_detail()
        await pilot.pause()
        text = re.sub(r"\x1b\[[0-9;]*m", "", _rich_text(hdr.render()))
        assert "✓ Architecture review: findings  2m ago" in text
        assert "wait for" not in text
        # gogootter's own mark: the findings it worked through, with the tally
        (tmp_path / "marks" / "gogootter-mine.json").write_text(
            json.dumps(
                {
                    "label": "gogootter",
                    "scope": {},
                    "marks": {rev: [{"verdict": "findings addressed", "fixed": 7, "disputed": 1}]},
                }
            )
        )
        app._render_detail()
        await pilot.pause()
        text = re.sub(r"\x1b\[[0-9;]*m", "", _rich_text(hdr.render()))
        assert "✓ gogootter: findings addressed (7 fixed, 1 disputed)" in text
        # marks are written by other tools: one that is no mark, or a bad age, is skipped
        (tmp_path / "marks" / "gogootter-mine.json").write_text(
            json.dumps(
                {"label": "gogootter", "marks": {rev: ["junk", {"at": "soon", "verdict": "x"}]}}
            )
        )
        os.utime(tmp_path / "marks" / "gogootter-mine.json", (time.time() + 9, time.time() + 9))
        app._render_detail()
        await pilot.pause()
        text = re.sub(r"\x1b\[[0-9;]*m", "", _rich_text(hdr.render()))
        assert "✓ gogootter: x\n" in text

    run(body)


def test_the_detail_pane_shows_the_open_otter_asks(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_MARKS", str(tmp_path / "marks"))
    monkeypatch.setattr(gm, "OTTER_GATES", str(tmp_path / "gates.json"))
    monkeypatch.setattr(gm, "ARCH_WATCH_LEDGER", str(tmp_path / "ledger.json"))
    monkeypatch.setattr(gm, "_ARCH_WATCH_SEEN", {"at": 0.0, "mtime": None, "ledger": {}})

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        ch = t.current_change()
        me = (ch.get("owner") or {}).get("username")
        monkeypatch.setattr(app, "_me_username", me)
        ps = ch["currentPatchSet"]["number"]
        hdr = app.query_one(f"#hdr-{app._vid()}", gm.Static)

        def ask(msg, ago):
            return {
                "reviewer": {"username": me},
                "message": f"Patch Set {ps}:\n\n{msg}",
                "timestamp": time.time() - ago,
            }

        monkeypatch.setitem(
            ch, "comments", [ask("@gogootter fix the test", 120), ask("@arch-watch", 2 * 86400)]
        )
        app._render_detail()
        await pilot.pause()
        text = re.sub(r"\x1b\[[0-9;]*m", "", _rich_text(hdr.render()))
        assert "🦦 @gogootter fix the test  pending  2m ago" in text
        assert "📐 @arch-watch (everything)  expired, never picked up  2d ago" in text
        # answered: gone from the pane
        ch["comments"].append(ask("gogootter looked at it", 60))
        app._render_detail()
        await pilot.pause()
        assert "@gogootter" not in _rich_text(hdr.render())

    run(body)


def test_plus2_rule_is_wired_into_apply(monkeypatch):
    # the rule has to run inside _apply, before the rows are laid out — a +2'd change
    # must be gone from the Review table on the very reload that carries the vote
    async def body(app, pilot):
        monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "auto": {}})
        monkeypatch.setattr(gm, "save_triage", lambda t: None)
        app._me_username = "benjamin.knapp"
        changes = [dict(c) for c in gm.FAKE_CHANGES]
        n = changes[0]["number"]
        changes[0]["currentPatchSet"] = dict(changes[0]["currentPatchSet"])
        changes[0]["currentPatchSet"]["approvals"] = [
            {"type": "Code-Review", "value": "2", "by": {"username": "benjamin.knapp"}}
        ]
        app._apply("review", changes, {})
        await pilot.pause()
        tbl = app.query_one("#tbl-review", gm.ChangeTable)
        assert n not in [c["number"] for c in tbl.changes]
        assert gm.TRIAGE["snoozed"][str(n)].startswith("ps:")

    run(body)


# ------------------------------------------- comment auto-snooze (the +2 rule's twin)
def _commented_app(monkeypatch, review=((8, 3),)):
    """A bare GmineApp stub for the comment rule — review tab membership comes from
    _model, and nothing else it touches needs a running app."""
    app = gm.GmineApp.__new__(gm.GmineApp)
    app._model = {"review": [{"number": n, "currentPatchSet": {"number": ps}} for n, ps in review]}
    app.notify = lambda *a, **k: None
    app._reapply_current = lambda: None
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "auto": {}})
    monkeypatch.setattr(gm, "save_triage", lambda t: None)
    return app


def test_comment_auto_snoozes_review_tab_only(monkeypatch):
    # a published comment finishes a review just as a +2 does: nothing more to do until
    # the owner pushes. Scoped to the review query's own result set — commenting on my
    # own change (Mine) must not hide it from me.
    app = _commented_app(monkeypatch)
    app._auto_snooze_commented([8])
    assert gm.TRIAGE["snoozed"] == {"8": "ps:3"}

    app = _commented_app(monkeypatch)
    app._model["mine"] = [{"number": 9, "currentPatchSet": {"number": 2}}]
    app._auto_snooze_commented([9])
    assert gm.TRIAGE["snoozed"] == {}


def test_comment_snooze_re_arms_after_a_manual_wake(monkeypatch):
    # unlike the +2 rule this needs no TRIAGE["auto"] record: it fires on an action, not
    # on every reload, so commenting again after waking the row hides it again — which
    # is exactly what the second comment asked for
    app = _commented_app(monkeypatch)
    app._auto_snooze_commented([8])
    gm.TRIAGE["snoozed"].pop("8")  # z wakes it to look once more
    app._auto_snooze_commented([8])
    assert gm.TRIAGE["snoozed"] == {"8": "ps:3"}
    assert gm.TRIAGE["auto"] == {}  # the +2 rule's record is untouched


def test_comment_snooze_leaves_another_snooze_alone(monkeypatch):
    app = _commented_app(monkeypatch)
    gm.TRIAGE["snoozed"]["8"] = "until:99999999999"
    app._auto_snooze_commented([8])
    assert gm.TRIAGE["snoozed"] == {"8": "until:99999999999"}


def test_comment_snooze_can_be_switched_off(monkeypatch):
    app = _commented_app(monkeypatch)
    monkeypatch.setattr(gm, "AUTO_SNOOZE_COMMENT", False)
    app._auto_snooze_commented([8])
    assert gm.TRIAGE["snoozed"] == {}


def _publisher(monkeypatch, fail=()):
    """Stub standing in for the app inside the comment/publish workers."""
    stub = type("P", (), {})()
    stub.app = stub
    stub.snoozed = []
    stub.posted = []
    stub.call_from_thread = lambda fn, *a, **k: fn(*a, **k)
    stub.notify = lambda *a, **k: None
    stub.begin_action = lambda nums: None
    stub.fail_action = lambda nums, msg: None
    stub.end_action = lambda nums: None
    stub.refresh_changes = lambda nums: None
    stub._clear_sel = lambda: None
    stub._clear_drafts_flag = lambda nums: None
    stub._render_detail = lambda: None
    stub._detail_threads = {}
    stub._auto_snooze_commented = lambda nums: stub.snoozed.extend(nums)
    stub._post_ask = lambda *a: gm.GmineApp._post_ask(stub, *a)
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm.NET.drafts, "invalidate", lambda: None)
    monkeypatch.setattr(gm.time, "sleep", lambda s: None)  # the has:draft index wait

    def post(path, body):
        num = int(path.split("/")[1])
        if num in fail:
            raise RuntimeError("nope")
        stub.posted.append(num)

    _fake_gerrit(monkeypatch, post=_as_coro(post))
    return stub


def test_every_publish_path_arms_the_comment_snooze(monkeypatch):
    # all four ways to publish words on a change go through the rule — a comment typed
    # in the list, a reply to a patchset thread, and drafts published from either place
    stub = _publisher(monkeypatch)
    asyncio.run(gm.GmineApp._post_comment.__wrapped__(stub, 8, "please rename this"))
    assert stub.snoozed == [8]

    stub = _publisher(monkeypatch)
    asyncio.run(gm.GmineApp._post_patchset_comment.__wrapped__(stub, 8, None, "answered", False))
    assert stub.snoozed == [8]

    stub = _publisher(monkeypatch)
    asyncio.run(gm.GmineApp._publish_drafts.__wrapped__(stub, [8, 9]))
    assert stub.snoozed == [8, 9]

    stub = _publisher(monkeypatch)
    scr = gm.DiffScreen.__new__(gm.DiffScreen)
    scr.num = 8
    scr._set_threads = lambda th: None
    scr.render_comments = lambda: None
    monkeypatch.setattr(gm.DiffScreen, "app", property(lambda self: stub))
    monkeypatch.setattr(gm, "fetch_comments", _as_coro(lambda num: {}))
    asyncio.run(gm.DiffScreen.publish.__wrapped__(scr))
    assert stub.snoozed == [8]


def test_a_failed_publish_does_not_snooze(monkeypatch):
    # nothing was said, so nothing is finished — the row has to stay on the tab
    stub = _publisher(monkeypatch, fail=(9,))
    asyncio.run(gm.GmineApp._publish_drafts.__wrapped__(stub, [8, 9]))
    assert stub.posted == [8] and stub.snoozed == [8]

    stub = _publisher(monkeypatch, fail=(8,))
    asyncio.run(gm.GmineApp._post_comment.__wrapped__(stub, 8, "boom"))
    assert stub.snoozed == []


def test_probe_reply(monkeypatch):
    # NB: my_account_id() hands probe_reply a *str*, which is what the real caller does
    me = "1000"

    # Gerrit returns author._account_id as an int, my_account_id() as a str — the
    # mismatch that made ↩ and 💭 silently dead, so the fakes use the real shapes.
    mine, theirs = int(me), 2000

    def comments(my_last, resolved=False):
        return {
            "f.py": [
                {
                    "id": "a",
                    "author": {"_account_id": mine if not my_last else theirs},
                    "message": "q",
                    "unresolved": not resolved,
                    "updated": "1",
                },
                {
                    "id": "b",
                    "in_reply_to": "a",
                    "author": {"_account_id": theirs if not my_last else mine},
                    "message": "r",
                    "unresolved": not resolved,
                    "updated": "2",
                },
            ]
        }

    _fake_gerrit(monkeypatch, get=_as_coro(lambda path: comments(my_last=False)))
    # someone replied to me, unresolved -> ↩, and it is not one of "my own" threads
    assert asyncio.run(gm.probe_reply(1, me)) == (1, {"reply": True, "mine": 0})
    _fake_gerrit(monkeypatch, get=_as_coro(lambda path: comments(my_last=True)))
    # last word is mine: I am waiting on them -> 💭, no ↩
    assert asyncio.run(gm.probe_reply(1, me)) == (1, {"reply": False, "mine": 1})
    _fake_gerrit(monkeypatch, get=_as_coro(lambda path: comments(my_last=False, resolved=True)))
    assert asyncio.run(gm.probe_reply(1, me)) == (
        1,
        {"reply": False, "mine": 0},
    )  # resolved: neither

    # a thread I never touched, last word someone else's, is plain incoming work:
    # it counts as neither ↩ nor 💭
    _fake_gerrit(
        monkeypatch,
        get=_as_coro(
            lambda path: {
                "f.py": [
                    {
                        "id": "a",
                        "author": {"_account_id": theirs},
                        "unresolved": True,
                        "updated": "1",
                    }
                ]
            }
        ),
    )
    assert asyncio.run(gm.probe_reply(1, me)) == (1, {"reply": False, "mine": 0})

    # mixed: one thread mine, one theirs -> the list shows 💬1 💭1
    _fake_gerrit(
        monkeypatch,
        get=_as_coro(
            lambda path: {
                "f.py": [
                    {
                        "id": "a",
                        "line": 1,
                        "author": {"_account_id": mine},
                        "unresolved": True,
                        "updated": "1",
                    },
                    {
                        "id": "b",
                        "line": 2,
                        "author": {"_account_id": theirs},
                        "unresolved": True,
                        "updated": "2",
                    },
                ]
            }
        ),
    )
    assert asyncio.run(gm.probe_reply(1, me)) == (1, {"reply": False, "mine": 1})

    # a patchset-level thread of mine counts too — `r` posts these, and they arrive
    # under the /PATCHSET_LEVEL pseudo-path rather than a file
    _fake_gerrit(
        monkeypatch,
        get=_as_coro(
            lambda path: {
                gm.PATCHSET_LEVEL: [
                    {"id": "a", "author": {"_account_id": mine}, "unresolved": True, "updated": "1"}
                ]
            }
        ),
    )
    assert asyncio.run(gm.probe_reply(1, me)) == (1, {"reply": False, "mine": 1})

    # an author-less comment is nobody's, least of all mine (str(None) must not match)
    _fake_gerrit(
        monkeypatch,
        get=_as_coro(lambda path: {"f.py": [{"id": "a", "unresolved": True, "updated": "1"}]}),
    )
    assert asyncio.run(gm.probe_reply(1, "")) == (1, {"reply": False, "mine": 0})
    assert asyncio.run(gm.probe_reply(1, me)) == (1, {"reply": False, "mine": 0})

    _fake_gerrit(monkeypatch, get=_as_coro(lambda path: (_ for _ in ()).throw(OSError("boom"))))
    assert asyncio.run(gm.probe_reply(1, me)) == (1, None)  # failed probe: keep last verdict


def test_row_splits_own_unresolved_comments():
    # the whole point: my own open comments must not read as "a new comment for me"
    tbl = gm.ChangeTable("mine")
    ch = {
        "number": 7,
        "owner": {"username": "me"},
        "currentPatchSet": {"number": 1},
        "lastUpdated": 0,
        "project": "p",
        "branch": "master",
        "subject": "s",
    }

    def comm(ex):
        return tbl._row(ch, {7: ex})[8].plain

    assert comm({"unres": 3}) == "💬3 " + "    " + "   " + " " + "  " + "  "  # unprobed: theirs
    assert comm({"unres": 3, "unres_mine": 3}).startswith("    💭3 ")  # all mine: no 💬
    assert comm({"unres": 3, "unres_mine": 1}).startswith("💬2 💭1 ")  # mixed
    # a stale probe can never inflate the total past the authoritative bulk count
    assert comm({"unres": 1, "unres_mine": 5}).startswith("    💭1 ")


def test_gogootter_ask_on_the_current_patchset():
    def ch(*comments):
        return {
            "owner": {"username": "me"},
            "currentPatchSet": {"number": 3},
            "comments": [
                {"reviewer": {"username": who}, "message": msg, "timestamp": ts}
                for who, msg, ts in comments
            ],
        }

    now = 10_000.0
    ask = ("me", "Patch Set 3:\n\n@gogootter fix it", now - 60)
    assert gm.gogootter_ask(ch(ask), now) == "pending"
    assert gm.gogootter_ask(ch(("me", "Patch Set 3:\n\n@gogootter", now - 3 * 3600)), now) == (
        "stale"
    )
    # an older patchset's ask, or someone else's, is no trigger
    assert gm.gogootter_ask(ch(("me", "Patch Set 2:\n\n@gogootter", now - 60)), now) is None
    assert gm.gogootter_ask(ch(("you", "Patch Set 3:\n\n@gogootter", now - 60)), now) is None
    # gogootter's answer (under the owner's login) ends it; a newer ask re-arms it
    done = ("me", "Patch Set 3:\n\ngogootter looked at it", now - 30)
    assert gm.gogootter_ask(ch(ask, done), now) is None
    again = ("me", "Patch Set 3:\n\n@gogootter and the test", now - 10)
    assert gm.gogootter_ask(ch(ask, done, again), now) == "pending"
    # an answer quoting the ask it answers is still an answer
    quoting = ("me", "Patch Set 3:\n\ngogootter looked at @gogootter fix it", now - 30)
    assert gm.gogootter_ask(ch(ask, quoting), now) is None

    tbl = gm.ChangeTable("mine")
    row = {**ch(ask), "number": 7, "lastUpdated": 0, "project": "p", "branch": "m", "subject": "s"}
    row["comments"][0]["timestamp"] = 0  # undated (sample data): never stale
    assert tbl._row(row, {})[8].plain.rstrip().endswith("🦦")


def test_arch_watch_ask_lasts_until_its_review_is_done():
    def ch(*comments):
        return {
            "number": 7,
            "owner": {"username": "someone"},
            "currentPatchSet": {"number": 3},
            "comments": [
                {"reviewer": {"username": who}, "message": msg, "timestamp": ts}
                for who, msg, ts in comments
            ],
        }

    now = 1_000_000.0
    ask = ("me", "Patch Set 3:\n\n@arch-watch only the imports", now - 60)
    assert gm.arch_watch_ask(ch(ask), "me", {}, now) == "pending"  # not taken yet
    # someone else's ask, an older patchset's, or no username: nothing
    assert gm.arch_watch_ask(ch(("you", "Patch Set 3:\n\n@arch-watch", now)), "me", {}) is None
    assert gm.arch_watch_ask(ch(("me", "Patch Set 2:\n\n@arch-watch", now)), "me", {}) is None
    assert gm.arch_watch_ask(ch(ask), None, {}, now) is None
    # taken and still open -> pending; taken and done -> gone
    taken = {"asks": {"7": now - 60}, "requests": {"7": {}}}
    assert gm.arch_watch_ask(ch(ask), "me", taken, now) == "pending"
    assert gm.arch_watch_ask(ch(ask), "me", {"asks": {"7": now - 60}}, now) is None
    # a newer ask after the done one re-arms it; an untaken one goes stale after a day
    again = ("me", "Patch Set 3:\n\n@arch-watch again", now - 10)
    assert gm.arch_watch_ask(ch(ask, again), "me", {"asks": {"7": now - 60}}, now) == "pending"
    old = ("me", "Patch Set 3:\n\n@arch-watch", now - 2 * 86400)
    assert gm.arch_watch_ask(ch(old), "me", {}, now) == "stale"
    # a ledger entry in a format we don't know counts as not taken
    for odd in ({"asks": {"7": {"at": now}}}, {"asks": ["7"]}, {"requests": ["7"]}):
        assert gm.arch_watch_ask(ch(ask), "me", odd, now) == "pending"


def test_latest_ask_is_the_askers_newest_on_the_current_patchset():
    def ch(*comments):
        return {
            "currentPatchSet": {"number": 3},
            "comments": [
                {"reviewer": {"username": who}, "message": msg, "timestamp": ts}
                for who, msg, ts in comments
            ],
        }

    first = ("me", "Patch Set 3:\n\n@gogootter fix\nthe   test", 10)
    second = ("me", "Patch Set 3: Code-Review+1\n\n@GoGootter", 20)
    assert gm.latest_ask(ch(first), "@gogootter", "me") == (10.0, "fix the test")
    assert gm.latest_ask(ch(first, second), "@gogootter", "me") == (20.0, "")
    # an older patchset's, someone else's, another workflow's, or no asker: none
    old = ("me", "Patch Set 2:\n\n@gogootter", 30)
    assert gm.latest_ask(ch(first, old), "@gogootter", "me") == (10.0, "fix the test")
    assert gm.latest_ask(ch(first), "@gogootter", "you") is None
    assert gm.latest_ask(ch(first), "@arch-watch", "me") is None
    assert gm.latest_ask(ch(first), "@gogootter", None) is None


def test_arch_watch_ledger_is_read_from_disk_and_missing_means_empty(monkeypatch, tmp_path):
    path = tmp_path / "ledger.json"
    monkeypatch.setattr(gm, "ARCH_WATCH_LEDGER", str(path))
    monkeypatch.setattr(gm, "_ARCH_WATCH_SEEN", {"at": 0.0, "mtime": None, "ledger": {}})
    assert gm.arch_watch_ledger() == {}
    path.write_text('{"asks": {"7": 1.0}}')
    gm._ARCH_WATCH_SEEN["at"] = 0.0  # past the few-seconds re-check window
    assert gm.arch_watch_ledger() == {"asks": {"7": 1.0}}
    path.write_text('["not", "a", "ledger"]')
    os.utime(path, (2.0, 2.0))
    gm._ARCH_WATCH_SEEN["at"] = 0.0
    assert gm.arch_watch_ledger() == {}


def test_a_change_on_an_outdated_parent_shows_rebase_whatever_its_state():
    tbl = gm.ChangeTable("mine")
    ch = {
        "number": 7,
        "owner": {"username": "me"},
        "currentPatchSet": {"number": 1},
        "lastUpdated": 0,
        "project": "p",
        "branch": "master",
        "subject": "s",
        "dependsOn": [{"number": 6, "isCurrentPatchSet": True}],
    }

    def chip(ex):
        return next(
            c.plain.strip()
            for c in tbl._row(ch, {7: ex})
            if c.plain.strip() in ("ready", "rebase", "gated")
        )

    assert chip({"state": "ready"}) == "ready"
    ch["dependsOn"] = [{"number": 6, "isCurrentPatchSet": False}]
    assert gm.stale_parents(ch) == [6]
    assert chip({"state": "ready"}) == "rebase"
    assert chip({"state": "ready", "needs_mcv": True}) == "rebase"  # gated submit refuses it
    assert chip({}) == "rebase"  # not ready yet either: still on an old parent patchset


def test_submit_refuses_a_chain_with_a_change_on_an_old_parent_patchset(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        submitted, notes = [], []
        monkeypatch.setattr(type(app), "_submit", lambda self, n: submitted.append(n))
        monkeypatch.setattr(type(app), "_gated_submit", lambda self, n: submitted.append(n))
        monkeypatch.setattr(app, "notify", lambda msg, **kw: notes.append(msg))
        bynum = app._bynum()
        tip, parent = bynum[141418], bynum[138557]
        assert any(d["number"] == 138557 for d in tip["dependsOn"])
        parent["dependsOn"] = [{"number": 1, "isCurrentPatchSet": False}]
        for target in (138557, 141418):
            assert app._stale_link(target) == "#138557 is on an old patchset of #1"
            triggered, stale, gated, blocked, ready = app._submit_groups({target: bynum[target]})
            assert stale == [target] and not (gated or ready)
            app._submit_one({target: bynum[target]}, triggered, stale, gated, blocked, ready)
            await pilot.pause()
            assert not isinstance(app.screen, gm.ConfirmScreen)
        assert submitted == []
        assert all("rebase the chain first" in n for n in notes) and len(notes) == 2

    run(body)


def test_reload_deferred_while_navigating():
    # a background reload that needs a full rebuild (new entry at top) must NOT
    # rebuild the focused list mid-navigation -> it would eat keypresses/scroll.
    import copy
    import time as _t

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        before = [c["number"] for c in t.changes]
        new = [
            {
                "number": 99999,
                "subject": "NEW",
                "project": "check_mk",
                "branch": "master",
                "owner": {"username": "x"},
                "lastUpdated": 9999999999,
                "commitMessage": "n\n\nChange-Id: Iz",
                "currentPatchSet": {
                    "number": 1,
                    "approvals": [],
                    "files": [{"file": "a", "type": "M"}],
                },
            }
        ]
        data = new + copy.deepcopy(gm.FAKE_CHANGES)
        ex = app._unres.get("mine", {})
        app._nav_ts = _t.time()  # just navigated
        app._apply("mine", data, ex, patch=True, old_extras=dict(ex))
        await pilot.pause()
        assert "mine" in app._pending_rebuild  # deferred, not applied
        assert [c["number"] for c in t.changes] == before
        app._nav_ts = _t.time() - (gm.NAV_QUIET + 0.5)  # go idle
        for _ in range(int((gm.NAV_QUIET + 1) * 20)):
            await pilot.pause(0.05)
        assert "mine" not in app._pending_rebuild  # flushed
        assert [c["number"] for c in t.changes][0] == 99999

    run(body)


def test_comments_built_off_thread_and_cached():
    # rendering comments (Markdown per comment) must not block the UI thread:
    # render_comments dispatches a worker, caches the result, re-visits are instant.
    async def body(app, pilot):
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.press("d")
        for _ in range(10):
            await pilot.pause()
        scr = app.screen
        PL = gm.PATCHSET_LEVEL
        big = [
            [
                {
                    "author": {"name": "CI"},
                    "message": "## Build\n\n" + "log\n" * 30,
                    "unresolved": False,
                    "patch_set": 1,
                    "line": 0,
                }
            ]
            for _ in range(20)
        ]
        scr._set_threads({PL: big})
        scr.files = [PL] + scr.files
        scr.cur_file = PL
        scr.render_comments()
        assert PL not in scr._comment_cache  # build deferred to the worker
        for _ in range(40):
            await pilot.pause(0.02)
        assert PL in scr._comment_cache  # worker built + cached
        assert len(scr._comment_cache[PL]) == 20
        lv = scr.query_one("#comments", gm.ListView)
        assert len(list(lv.query(gm.ListItem))) == 20
        scr.render_comments()  # cache hit -> stays cached
        await pilot.pause()
        assert PL in scr._comment_cache
        scr._set_threads({})  # threads change -> cache invalidated
        assert PL not in scr._comment_cache

    run(body)


def test_resolve_all_threads():
    # T marks every unresolved thread resolved (draft 'Done' replies, publish with p)
    import copy

    saved = copy.deepcopy(gm.FAKE_COMMENTS)

    async def body(app, pilot):
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.press("d")
        for _ in range(10):
            await pilot.pause()
        scr = app.screen
        before = sum(1 for ths in scr.threads.values() for th in ths if gm.thread_unresolved(th))
        assert before == 1
        scr.action_resolve_all()
        await pilot.pause()
        assert type(app.screen).__name__ == "ConfirmScreen"
        await pilot.press("y")
        for _ in range(40):
            await pilot.pause(0.02)
        after = sum(1 for ths in scr.threads.values() for th in ths if gm.thread_unresolved(th))
        assert after == 0
        drafts = [
            c
            for items in gm.FAKE_COMMENTS.values()
            for c in items
            if c.get("is_draft") and c.get("message") == "Done"
        ]
        assert len(drafts) == 1 and drafts[0]["unresolved"] is False

    try:
        run(body)
    finally:
        gm.FAKE_COMMENTS.clear()
        gm.FAKE_COMMENTS.update(saved)


def test_remove_reviewer_labels_reviewer_vs_cc():
    # [D] picker says which role each candidate holds — allReviewers mixes reviewers and
    # CCs, so without the extras' `ccs` set you can't tell what you're about to drop.
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        for r in range(t.row_count):  # park on the one with reviewers
            t.move_cursor(row=r)
            await pilot.pause()
            if t.current_change()["number"] == 138557:
                break
        n = t.current_change()["number"]
        assert n == 138557
        app.action_remove_reviewer()
        await pilot.pause()
        assert type(app.screen).__name__ == "PickScreen"
        # owner + jenkins are filtered out; the one real reviewer is not a CC
        assert [v for _, v in app.screen.options] == ["logan.connolly"]
        assert app.screen.options[0][0].endswith("— reviewer")
        app.screen.dismiss(None)
        await pilot.pause()
        # same person, now in the change's CC set -> labelled CC
        app._unres.setdefault(app._vid(), {}).setdefault(n, {})["ccs"] = {"logan.connolly"}
        app.action_remove_reviewer()
        await pilot.pause()
        assert app.screen.options[0][0].endswith("— CC")

    run(body)


def test_remove_reviewer_scopes_to_changes_that_have_them():
    # [D] honours a marked multi-selection like [a] does, and only deletes from the
    # changes the picked person is actually on (141418 has no reviewers at all).
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        nums = {c["number"] for c in t.changes}
        assert nums == {138557, 141418, 141902}  # incl. the 2.5.0 backport of 138557
        t.selected = set(nums)
        captured = {}
        app._confirm_remove = lambda ns, user: captured.update(nums=ns, user=user)
        app.action_remove_reviewer()
        await pilot.pause()
        assert type(app.screen).__name__ == "PickScreen"
        assert app.screen.options[0][0].endswith("×1")  # only on one of the two
        app.screen.dismiss("logan.connolly")
        await pilot.pause()
        assert captured == {"nums": [138557], "user": "logan.connolly"}

    run(body)


def test_remove_reviewer_no_candidates_is_a_noop():
    # a change with only the owner + CI bot on it offers nothing to remove
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        t.selected = {141418}  # no allReviewers in the sample
        before = type(app.screen).__name__
        app.action_remove_reviewer()
        await pilot.pause()
        assert type(app.screen).__name__ == before  # no PickScreen pushed

    run(body)


def test_suggest_owners_applies_to_the_whole_selection(monkeypatch):
    # [O] used to add the picked code owner to the cursor's change only, silently
    # ignoring a marked multi-selection that [a] honours. It now scopes like [a] — and
    # only to the marked changes that don't already have that person (138557 has Logan
    # as a reviewer in the sample, 141418 has nobody).
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        t.selected = {138557, 141418}
        captured = {}
        # the picker really is pushed from the worker's UI-thread hop, so collect the
        # hop and run it here rather than inline in the worker thread (no event loop)
        hops = []
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: hops.append((fn, a)))
        monkeypatch.setattr(
            type(app),
            "_pick_reviewer_state",
            lambda self, ns, user: captured.update(nums=ns, user=user),
        )
        app.action_suggest_owners()
        await app.workers.wait_for_complete()
        for fn, a in hops:
            fn(*a)
        await pilot.pause()
        assert type(app.screen).__name__ == "PickScreen"
        assert "2 selected changes" in app.screen._title
        assert app.screen.options[0][0].endswith("→ 1 change")
        app.screen.dismiss("logan.connolly")
        await pilot.pause()
        assert captured == {"nums": [141418], "user": "logan.connolly"}

    run(body)


def test_suggest_owners_sources_candidates_from_a_marked_change(monkeypatch):
    # the candidate list costs one Gerrit request per uncached file, so it is resolved
    # from ONE change however many are marked — and that change must be one being acted
    # on: the cursor's when it is in the selection, else the first marked row, never
    # whatever unmarked row the cursor happens to sit on.
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        seen = []
        monkeypatch.setattr(
            type(app),
            "suggest_owners",
            lambda self, num, files, present, ps=None: seen.append((num, ps, sorted(present))),
        )
        for r in range(t.row_count):  # park the cursor on 141418
            t.move_cursor(row=r)
            await pilot.pause()
            if t.current_change()["number"] == 141418:
                break
        assert t.current_change()["number"] == 141418
        t.selected = {138557}
        app.action_suggest_owners()
        assert seen == [(138557, 3, [138557])]  # the marked row, not the cursor
        t.selected.clear()
        app.action_suggest_owners()
        assert seen[-1] == (141418, 5, [141418])  # nothing marked -> the cursor's

    run(body)


def test_suggest_owners_drops_candidates_already_on_every_change(monkeypatch):
    # someone who is already a reviewer/CC on all the marked changes is no suggestion
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        t.selected = {138557}  # Logan already reviews this one
        notes = []
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        monkeypatch.setattr(app, "notify", lambda m, **k: notes.append(m))
        before = type(app.screen).__name__
        app.action_suggest_owners()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert type(app.screen).__name__ == before  # no PickScreen pushed
        assert any("no code-owner suggestions" in n for n in notes)

    run(body)


def test_suggest_owners_marks_candidates_who_are_away(monkeypatch):
    # picking a code owner is exactly when a vacation matters — suggesting someone who
    # is out today just parks the change. The 🌴/⛱ the list's reviewer cell already
    # shows must appear in the [O] picker's labels too.
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        t.selected = {141418}  # nobody on it yet
        hops = []
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: hops.append((fn, a)))
        app.action_suggest_owners()
        await app.workers.wait_for_complete()
        for fn, a in hops:
            fn(*a)
        await pilot.pause()
        assert type(app.screen).__name__ == "PickScreen"
        # FAKE's sole candidate (Logan Connolly) is also FAKE's sole absentee
        label = app.screen.options[0][0]
        assert label.startswith(gm.VACATION_MARK), label
        app.screen.dismiss(None)
        await pilot.pause()

    run(body)


def test_pick_screen_scrolls_a_long_option_list():
    # lifting the per-path owner limit makes the [O] picker long, and an auto-height
    # ListView inside the clamped box used to keep its full content height: the overflow
    # was clipped, max_scroll_y stayed 0 and the tail options were unreachable.
    async def body(app, pilot):
        opts = [(f"Person {i:02d}", f"p{i}") for i in range(40)]
        app.push_screen(gm.PickScreen("Pick:", opts))
        for _ in range(3):
            await pilot.pause()
        box = app.screen.query_one("#pickbox")
        lv = app.screen.query_one("#pick")
        assert box.outer_size.height <= app.size.height  # the box itself still fits
        assert lv.max_scroll_y > 0  # ...and the list scrolls
        lv.index = len(opts) - 1  # the last option is reachable
        for _ in range(3):
            await pilot.pause()
        assert lv.scroll_offset.y == lv.max_scroll_y
        app.screen.dismiss(None)
        await pilot.pause()

    run(body)


def test_gerrit_links_name_the_changes_own_project():
    # gmine lists other repositories' changes too: their links went to the configured one
    opts = dict(gm.copy_options({"number": 7, "project": "cmk-werk-zeug"}))
    assert opts["Gerrit link"].endswith("/c/cmk-werk-zeug/+/7")
    assert "/c/cmk-werk-zeug/+/7" in gm.jira_comment(7, "s", project="cmk-werk-zeug")
    assert gm.gerrit_url(7).endswith(f"/c/{gm.remote().project}/+/7")


def test_confirm_screen_answers_no_with_the_arrow_keys():
    async def body(app, pilot):
        answers = []
        app.push_screen(gm.ConfirmScreen("Release m1?"), answers.append)
        await pilot.pause()
        await pilot.press("right")
        assert app.screen.focused.id == "no"
        await pilot.press("left")
        assert app.screen.focused.id == "yes"
        await pilot.press("right", "enter")
        await pilot.pause()
        assert answers == [False]

    run(body)


def test_pick_screen_stays_compact_for_a_short_option_list():
    # the same CSS backs the 2-option reviewer/CC and vote pickers — capping the list
    # must not inflate those into a full-height box
    async def body(app, pilot):
        app.push_screen(gm.PickScreen("Add as:", [("Reviewer", "REVIEWER"), ("CC", "CC")]))
        for _ in range(3):
            await pilot.pause()
        box = app.screen.query_one("#pickbox")
        assert box.outer_size.height < app.size.height // 2
        app.screen.dismiss(None)
        await pilot.pause()

    run(body)


def test_file_marker_shows_unresolved_and_resolved_counts():
    # the diff file list shows unresolved (yellow 💬N) + resolved (green ✓N) side by
    # side — a file with 1 of 3 open reads "💬1 ✓2", not the total coloured yellow
    def label_text(lab):
        r = lab.render()
        rr = getattr(r, "_renderable", r)
        plain = rr.plain if hasattr(rr, "plain") else str(rr)

        def style_of(glyph):
            return next(
                (
                    str(sp.style)
                    for sp in getattr(rr, "spans", [])
                    if glyph in plain[sp.start : sp.end]
                ),
                "",
            )

        return plain, style_of

    async def body(app, pilot):
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.press("d")
        for _ in range(10):
            await pilot.pause()
        scr = app.screen
        f = "cmk/gui/main.py"
        scr.files = [f] + [x for x in scr.files if x != f]
        scr._set_threads(
            {
                f: [
                    [
                        {
                            "id": "a",
                            "line": 1,
                            "author": {"name": "x"},
                            "message": "q",
                            "unresolved": True,
                        }
                    ],
                    [
                        {
                            "id": "b",
                            "line": 2,
                            "author": {"name": "x"},
                            "message": "q",
                            "unresolved": False,
                        }
                    ],
                    [
                        {
                            "id": "c",
                            "line": 3,
                            "author": {"name": "x"},
                            "message": "q",
                            "unresolved": False,
                        }
                    ],
                ]
            }
        )
        await scr._set_files(scr.files)
        await pilot.pause()
        scr._mark_commented_files()
        await pilot.pause()
        lab = list(scr.query_one("#files", gm.ListView).query(gm.Label))[0]
        plain, style_of = label_text(lab)
        assert "💬1" in plain and "✓2" in plain and "💬3" not in plain
        assert "yellow" in style_of("💬1") and "green" in style_of("✓2")
        # all resolved -> only the green ✓ count, no 💬
        scr._set_threads(
            {
                f: [
                    [
                        {
                            "id": "b",
                            "line": 2,
                            "author": {"name": "x"},
                            "message": "q",
                            "unresolved": False,
                        }
                    ],
                    [
                        {
                            "id": "c",
                            "line": 3,
                            "author": {"name": "x"},
                            "message": "q",
                            "unresolved": False,
                        }
                    ],
                ]
            }
        )
        await scr._set_files(scr.files)
        await pilot.pause()
        scr._mark_commented_files()
        await pilot.pause()
        plain2, style_of2 = label_text(
            list(scr.query_one("#files", gm.ListView).query(gm.Label))[0]
        )
        assert "✓2" in plain2 and "💬" not in plain2 and "green" in style_of2("✓2")

    run(body)


def test_diff_cursor_jumps_to_comment_line():
    # selecting a comment thread (incl. the auto-selected first one) must move the
    # diff line cursor to that comment's line, regardless of diff/comment race order
    async def body(app, pilot):
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.press("d")
        for _ in range(12):
            await pilot.pause()
        scr = app.screen
        f = "tests/foo.py"
        scr.cur_file = f
        scr.render_diff(f)
        for _ in range(20):
            await pilot.pause(0.02)
        nav = sorted(scr._line_rows.keys())
        pick = nav[len(nav) // 2]
        scr._set_threads(
            {
                f: [
                    [
                        {
                            "id": "x1",
                            "line": pick,
                            "author": {"name": "rev"},
                            "message": "fix",
                            "unresolved": True,
                        }
                    ]
                ]
            }
        )
        scr.render_comments()
        for _ in range(30):
            await pilot.pause(0.02)
        dv = scr.query_one("#diffwrap", gm.DiffView)
        assert dv._marked == scr._line_rows[pick] and dv._marked is not None
        # race: comments mounted (cache) before the diff re-renders -> still correct
        scr.render_comments()
        for _ in range(5):
            await pilot.pause(0.02)
        scr.render_diff(f)
        for _ in range(20):
            await pilot.pause(0.02)
        assert dv._marked == scr._line_rows[pick]

    run(body)


def test_copy_marked_text_action():
    # ctrl+shift+c copies the current marked text anywhere; the commit-message preview
    # (a Static rendering a Group) is now extractable via SelectableStatic
    from textual.geometry import Offset
    from textual.selection import Selection

    async def body(app, pilot):
        copied = []
        app.copy_to_clipboard = lambda txt: copied.append(txt)
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        app._render_detail()
        await pilot.pause()
        hdr = app.query_one(f"#hdr-{app._vid()}", gm.Static)
        assert "#" in (hdr.get_selection(Selection(None, None))[0] or "")  # extractable
        # selection can START on it (compositor maps a click to a text offset)
        reg = app.screen._compositor.find_widget(hdr).region
        _, off = app.screen.get_widget_and_offset_at(reg.x + 2, reg.y)
        assert off is not None
        app.screen.selections = {hdr: Selection(Offset(0, 0), Offset(8, 0))}
        await pilot.pause()
        # the marked span is highlighted
        selbg = tuple(app.screen.get_component_rich_style("screen--selection").bgcolor.triplet)
        seg_bgs = {
            tuple(s.style.bgcolor.triplet)
            for s in hdr.render_line(0)._segments
            if s.style and s.style.bgcolor and s.style.bgcolor.triplet
        }
        assert selbg in seg_bgs
        app.action_copy_selection()
        await pilot.pause()
        assert copied and copied[-1] == app.screen.get_selected_text()
        n = len(copied)
        app.screen.selections = {}  # nothing marked -> no copy
        app.action_copy_selection()
        assert len(copied) == n

    run(body)


def test_comment_anchors_to_mouse_selection():
    # commenting on mouse-selected code anchors to the SELECTION, not the keyboard
    # cursor (which sits on the file\'s first line after opening)
    from textual.geometry import Offset
    from textual.selection import Selection

    async def body(app, pilot):
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.press("d")
        for _ in range(12):
            await pilot.pause()
        scr = app.screen
        scr.cur_file = "tests/foo.py"
        scr.render_diff("tests/foo.py")
        for _ in range(20):
            await pilot.pause(0.02)
        dv = scr.query_one("#diffwrap", gm.DiffView)
        cursor = scr._marked_line
        scr.selections = {dv: Selection(Offset(0, 4), Offset(0, 6))}
        await pilot.pause()
        sel = scr._selection_line()
        assert sel is not None and sel != cursor
        scr.action_new_comment()
        await pilot.pause()
        assert f"line {sel}" in app.screen.prompt  # anchored to selection
        await pilot.press("escape")
        await pilot.pause()
        scr.selections = {}  # no selection -> marked line
        scr.action_new_comment()
        await pilot.pause()
        assert f"line {scr._marked_line}" in app.screen.prompt

    run(body)


def test_overview_patchset_comments_preview_and_reply():
    # the overview detail pane shows a patchset-level comments preview (●/✓) below the
    # files, and r responds to the latest unresolved patchset thread
    async def body(app, pilot):
        vid = app._vid()
        t = app.query_one(f"#tbl-{vid}", gm.ChangeTable)
        t.focus()
        ch = t.current_change()
        num = ch["number"]
        ch.setdefault("currentPatchSet", {})["number"] = 3
        # _detail_threads holds the FULL {path: [thread]} dict (one fetch serves both the
        # preview and the change log); the preview filters to the patchset-level path.
        app._detail_threads[num] = {
            gm.PATCHSET_LEVEL: [
                # 'please rename' is on an OLDER patchset (bubbled up)
                [
                    {
                        "id": "a",
                        "author": {"name": "Logan"},
                        "message": "please rename",
                        "unresolved": True,
                        "patch_set": 2,
                    }
                ],
                [
                    {
                        "id": "b",
                        "author": {"name": "Ben"},
                        "message": "done",
                        "unresolved": False,
                        "patch_set": 3,
                    }
                ],
            ]
        }
        app._unres.setdefault(vid, {})[num] = {"unres": 1, "resolved": 1}
        app._det_sig = None
        app._render_detail()
        await pilot.pause()
        detb = app.query_one(f"#detb-{vid}", gm.Static)
        r = detb.render()
        rr = getattr(r, "_renderable", r)
        plain = rr.plain if hasattr(rr, "plain") else str(rr)
        assert "Patchset comments" in plain and "please rename" in plain
        assert "●1" in plain and "✓1" in plain
        assert "⟲PS2" in plain  # old-patchset comment bubbled up + tagged
        app.action_reply_patchset()  # r -> respond to the unresolved thread
        await pilot.pause()
        assert type(app.screen).__name__ == "CommentScreen"
        assert "Reply to Logan" in app.screen.prompt

    run(body)


def test_fetch_detail_owners_fake():
    # FAKE mode returns a deterministic owner with username + display-name keys
    owners = asyncio.run(gm.fetch_detail_owners(123, ["a.py", "b.py"]))
    assert owners and owners[0]["name"] == "Logan Connolly"
    assert "logan.connolly" in owners[0]["keys"]


def test_detail_marks_code_owners():
    # the detail header lists the change's code owners, each marked ⊙ and annotated
    # with their role in the reviewer/CC set (reviewer / CC / not added)
    async def body(app, pilot):
        vid = app._vid()
        t = app.query_one(f"#tbl-{vid}", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        # let the startup workers finish before setting up the fixture: a reload
        # replaces the table's changes and _unres, and an owner fetch overwrites
        # _detail_owners. A render during the wait re-arms the timers, so stop them
        # after it; an owner prefetch would fire after OWNER_PREFETCH_DELAY mid-test.
        # A timer firing during the wait starts a worker the wait does not cover (it
        # waits for the workers running when it starts), so wait once more.
        await app.workers.wait_for_complete()
        for name in ("_det_timer", "_own_timer"):
            if (timer := getattr(app, name)) is not None:
                timer.stop()
                setattr(app, name, None)
        await app.workers.wait_for_complete()
        ch = t.current_change()
        num = ch["number"]
        cur_ps = ch.get("currentPatchSet", {}).get("number")
        ch["allReviewers"] = [{"username": "alice", "name": "Alice"}]
        app._unres.setdefault(vid, {})[num] = {"ccs": {"bob"}}
        # pre-populate the cache for the current patchset so the render path skips the
        # async refetch and renders these owners deterministically
        app._detail_owners[num] = {
            "ps": cur_ps,
            "owners": [
                {"name": "Alice", "keys": {"alice"}},  # already a reviewer
                {"name": "Bob", "keys": {"bob"}},  # currently a CC
                {"name": "Carol", "keys": {"carol"}},  # not on the change yet
            ],
        }
        app._det_sig = None
        app._render_detail()
        await pilot.pause()
        hdr = app.query_one(f"#hdr-{vid}", gm.Static)
        plain = _rich_text(hdr.render())
        assert "Code owners:" in plain
        assert "⊙ Alice" in plain and "(reviewer)" in plain
        assert "⊙ Bob" in plain and "(CC)" in plain
        assert "⊙ Carol" in plain and "(not added)" in plain

    run(body)


def test_suggest_fills_clean_code_block():
    # S opens a comment pre-filled with the selected lines as a ```suggestion block,
    # using clean source (no gutters / line numbers / side-by-side duplication)
    from textual.geometry import Offset
    from textual.selection import Selection

    async def body(app, pilot):
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.press("d")
        for _ in range(12):
            await pilot.pause()
        scr = app.screen
        scr.cur_file = "tests/foo.py"
        scr.render_diff("tests/foo.py")
        for _ in range(20):
            await pilot.pause(0.02)
        dv = scr.query_one("#diffwrap", gm.DiffView)
        scr.selections = {dv: Selection(Offset(0, 2), Offset(0, 4))}
        await pilot.pause()
        scr.action_suggest()
        await pilot.pause()
        cs = app.screen
        assert type(cs).__name__ == "CommentScreen"
        assert cs.value.startswith("```suggestion\n") and cs.value.rstrip().endswith("```")
        inner = cs.value.split("\n", 1)[1].rsplit("```", 1)[0]
        assert "import os" in inner  # clean code present
        assert "│" not in inner  # no side-by-side separator
        assert inner.splitlines()[0] == "import os"  # no gutter/line-number prefix

    run(body)


def test_diff_view_mouse_selection():
    # the diff pane is a render_line widget; it must opt into Textual text selection
    # so click-drag can mark/copy source (extract text + paint the selection bg)
    from textual.geometry import Offset
    from textual.selection import Selection

    async def body(app, pilot):
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.press("d")
        for _ in range(12):
            await pilot.pause()
        scr = app.screen
        scr.cur_file = "tests/foo.py"
        scr.render_diff("tests/foo.py")
        for _ in range(20):
            await pilot.pause(0.02)
        dv = scr.query_one("#diffwrap", gm.DiffView)
        assert dv.ALLOW_SELECT
        # the compositor must map a click in the diff to a (widget, text-offset) pair;
        # without baked offset meta it returns None and mousedown can't start a drag
        reg = scr._compositor.find_widget(dv).region
        w, off = scr.get_widget_and_offset_at(reg.x + 5, reg.y + 3)
        assert w is dv and off is not None
        sel = Selection(Offset(0, 2), Offset(6, 4))
        # text extraction (what gets copied) matches Selection.extract over the lines
        full = "\n".join(t.plain for t in dv._lines)
        assert dv.get_selection(sel)[0] == sel.extract(full)
        # the selection background paints on the selected rows, not outside them
        dv.screen.selections = {dv: sel}
        await pilot.pause()
        # derive the expected bg from the theme (exact RGB shifts between textual versions)
        SEL = tuple(scr.get_component_rich_style("screen--selection").bgcolor.triplet)

        def has_sel_bg(y):
            strip = dv.render_line(y)
            return any(
                seg.style
                and seg.style.bgcolor
                and seg.style.bgcolor.triplet
                and tuple(seg.style.bgcolor.triplet) == SEL
                for seg in strip._segments
            )

        assert not has_sel_bg(1)  # before the selection
        assert has_sel_bg(2)  # inside
        assert has_sel_bg(3)
        assert not has_sel_bg(5)  # after

    run(body)


def test_badge_tracks_attention_not_notifications(monkeypatch):
    # the dock badge mirrors the attention count (your-turn changes), independent of
    # notifications, and is no longer cleared when the window is focused
    calls = []
    monkeypatch.setattr(gm, "set_badge", lambda n: calls.append(n))

    async def body(app, pilot):
        gm.TRIAGE["snoozed"].clear()
        app._unres = {
            "mine": {1: {"attention": True}, 2: {"attention": False}},
            "review": {3: {"attention": True}},
            "cc": {},
            "search": {99: {"attention": True}},
        }  # lazy view: must NOT count
        app._update_badge()
        assert calls[-1] == 2  # 2 visible changes need attention
        app._notif_prev = None  # baseline reload: no notifications fire
        await app._check_notifications(
            {
                "mine": [{"number": 1, "subject": "a"}, {"number": 2, "subject": "b"}],
                "review": [{"number": 3, "subject": "c"}],
                "cc": [],
            }
        )
        assert calls[-1] == 2  # badge = visible attention, not fired count
        gm.TRIAGE["snoozed"][str(1)] = "update:1"  # snoozing an attentioned change hides it
        app._update_badge()
        assert calls[-1] == 1  # ...so the badge drops too (matches the !)
        gm.TRIAGE["snoozed"].clear()

    run(body)
    assert not hasattr(gm.GmineApp, "on_app_focus")  # focus must not zero the badge


# --------------------------------------------------------------------------- notifications
async def _baseline(app):
    full = {
        "mine": [],
        "review": [{"number": 500, "subject": "r", "currentPatchSet": {"number": 1}}],
        "cc": [],
    }
    app._unres = {"mine": {}, "review": {500: {"unres": 0}}, "cc": {}}
    await app._check_notifications(full)
    return full


def test_notif_partial_reload_keeps_baseline():
    async def body(app, pilot):
        full = await _baseline(app)
        fired = []
        gm.desktop_notify
        orig = gm.desktop_notify
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a[0])
            await app._check_notifications({"mine": [], "cc": []})  # review query "failed"
            assert fired == []  # no refire
            assert 500 in app._notif_prev["review"]  # baseline preserved
            await app._check_notifications(full)  # full, unchanged
            assert fired == []
        finally:
            gm.desktop_notify = orig

    run(body)


def test_notif_skips_my_own_comment(monkeypatch):
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 0.0)  # assert the send, not the wait

    async def body(app, pilot):
        fired = []
        orig = gm.desktop_notify
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a[0])
            app._me_username = "me"
            app._unres = {"mine": {}, "review": {500: {"unres": 0}}, "cc": {}}
            base = {
                "mine": [],
                "review": [
                    {
                        "number": 500,
                        "subject": "r",
                        "currentPatchSet": {"number": 1},
                        "comments": [],
                    }
                ],
                "cc": [],
            }
            await app._check_notifications(base)
            fired.clear()
            # unres bumps, newest comment is MINE -> no notification
            app._unres = {"mine": {}, "review": {500: {"unres": 1}}, "cc": {}}
            mine = {
                "mine": [],
                "review": [
                    {
                        "number": 500,
                        "subject": "r",
                        "currentPatchSet": {"number": 1},
                        "comments": [{"reviewer": {"username": "me"}, "timestamp": 5}],
                    }
                ],
                "cc": [],
            }
            await app._check_notifications(mine)
            assert fired == [], fired
            # unres bumps again, newest comment is SOMEONE ELSE -> notify
            app._unres = {"mine": {}, "review": {500: {"unres": 2}}, "cc": {}}
            other = {
                "mine": [],
                "review": [
                    {
                        "number": 500,
                        "subject": "r",
                        "currentPatchSet": {"number": 1},
                        "comments": [{"reviewer": {"username": "logan"}, "timestamp": 6}],
                    }
                ],
                "cc": [],
            }
            await app._check_notifications(other)
            assert any("comment" in f.lower() for f in fired), fired
        finally:
            gm.desktop_notify = orig

    run(body)


def _ci_change(num, branch, tail):
    url = f"https://ci.lan/job/checkmk/job/{branch}/job/cv/job/test-system-gui-pro/7/"
    return {
        "number": num,
        "branch": branch,
        "subject": "x",
        "owner": {"username": "u"},
        "currentPatchSet": {"number": 1},
        "comments": [
            {
                "reviewer": {"username": "jenkins"},
                "message": f"Patch Set 1:\n\n{tail.format(url=url)}",
            }
        ],
    }


def test_babysat_branch_names_and_states(monkeypatch, tmp_path):
    assert gm.Babysat.branch("master") == "master"
    assert gm.Babysat.branch("2-5-0") == "2.5.0"
    out = (
        "NAME                       KIND      STATE   NOTES\n"
        "crash-resolve-sweep        Triggered Running \n"
        "gerrit-babysit-master      Triggered Running \n"
        "gerrit-babysit-2-5-0       Triggered Dormant \n"
        "gerrit-auto-review@checkmk Triggered Running \n"
    )
    monkeypatch.setattr(gm, "FAKE", False)
    otter = tmp_path / "otter"
    otter.write_text(f"#!/bin/sh\ncat <<'EOF'\n{out}EOF\n")
    otter.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert asyncio.run(gm.Babysat()._read()) == {"master"}


def test_running_runs_reads_otter_run_list(monkeypatch, tmp_path):
    out = (
        "RUN ID                               STARTED             STATUS       WORKFLOW             TRIGGER\n"
        "──────────────────────────────────────────────────\n"
        "cb351bb0-7da7-4dd3-9376-32ce2666dd1c  2026-10-23 04:31:37 running      gerrit-babysit-master rebase-161647-5\n"
        "18cfaad4-8308-4f5e-96cd-07b0a8341a43  2026-10-23 04:30:31 completed    gerrit-babysit-master rebase-161198-16\n"
    )
    monkeypatch.setattr(gm, "FAKE", False)
    otter = tmp_path / "otter"
    otter.write_text(f"#!/bin/sh\ncat <<'EOF'\n{out}EOF\n")
    otter.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert asyncio.run(gm.running_runs("gerrit-babysit-master")) == [
        ("cb351bb0-7da7-4dd3-9376-32ce2666dd1c", "rebase-161647-5")
    ]
    assert asyncio.run(gm.running_runs("gogootter-mine")) == []


def test_running_runs_tells_a_failing_otter_from_no_run(monkeypatch, tmp_path):
    monkeypatch.setattr(gm, "FAKE", False)
    otter = tmp_path / "otter"
    otter.write_text("#!/bin/sh\necho 'database is locked' >&2\nexit 1\n")
    otter.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert asyncio.run(gm.running_runs("gogootter-mine")) is None
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    assert asyncio.run(gm.running_runs("gogootter-mine")) is None


def test_stop_run_reports_why_otter_refused(monkeypatch, tmp_path):
    otter = tmp_path / "otter"
    otter.write_text("#!/bin/sh\necho 'no such run' >&2\nexit 1\n")
    otter.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert asyncio.run(gm.stop_run("cb351bb0")) == "no such run"
    otter.write_text("#!/bin/sh\nexit 0\n")
    assert asyncio.run(gm.stop_run("cb351bb0")) is None
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    assert asyncio.run(gm.stop_run("cb351bb0")) == "otter is not installed or did not answer"


def test_only_run_locks_are_stoppable():
    assert gm.run_locked("gerrit-babysit-master")
    assert gm.run_locked("gerrit-babysit-2-5-0")
    assert gm.run_locked("gogootter-mine")
    assert not gm.run_locked("arch-watch")  # a standing block list, not a run


def _lock(path, workflow, *nums):
    entry = {"reason": f"{workflow} working on its chain", "expires": time.time() + 600}
    path.joinpath(f"{workflow}.json").write_text(
        json.dumps({"changes": {str(n): entry for n in nums}})
    )


def test_stop_run_stops_the_run_and_releases_its_locks(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_LOCKS", str(tmp_path))
    running = [("cb351bb0-7da7-4dd3-9376-32ce2666dd1c", "rebase-161647-5")]
    stopped = []

    async def stop(run_id):
        stopped.append(run_id)
        running.clear()

    monkeypatch.setattr(gm, "running_runs", _as_coro(lambda wf: list(running)))
    monkeypatch.setattr(gm, "stop_run", stop)

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        n = t.current_change()["number"]
        _lock(tmp_path, "gerrit-babysit-master", n, n + 1)
        _lock(tmp_path, "arch-watch", n)
        app.action_stop_run()
        await wait_until(pilot, lambda: type(app.screen).__name__ == "ConfirmScreen")
        assert "gerrit-babysit-master: rebase-161647-5 (2 change(s) locked)" in app.screen.prompt
        assert "arch-watch" not in app.screen.prompt
        await pilot.press("y")
        await wait_until(pilot, lambda: stopped)
        await wait_until(pilot, lambda: not (tmp_path / "gerrit-babysit-master.json").exists())
        assert (tmp_path / "arch-watch.json").exists()

    run(body)


def test_stop_run_keeps_the_locks_of_a_run_it_could_not_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_LOCKS", str(tmp_path))
    monkeypatch.setattr(gm, "running_runs", _as_coro(lambda wf: [("cb351bb0", "fix-1")]))
    monkeypatch.setattr(gm, "stop_run", _as_coro(lambda run_id: "no such run"))

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        _lock(tmp_path, "gogootter-mine", t.current_change()["number"])
        app.action_stop_run()
        await wait_until(pilot, lambda: type(app.screen).__name__ == "ConfirmScreen")
        await pilot.press("y")
        await wait_until(pilot, lambda: type(app.screen).__name__ != "ConfirmScreen")
        await pilot.pause()
        assert (tmp_path / "gogootter-mine.json").exists()

    run(body)


def test_stop_run_keeps_the_locks_when_otter_cannot_tell(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_LOCKS", str(tmp_path))
    monkeypatch.setattr(gm, "running_runs", _as_coro(lambda wf: None))

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        _lock(tmp_path, "gogootter-mine", t.current_change()["number"])
        app.action_stop_run()
        await wait_until(pilot, lambda: type(app.screen).__name__ == "ConfirmScreen")
        assert "otter could not tell" in app.screen.prompt
        await pilot.press("y")
        await wait_until(pilot, lambda: type(app.screen).__name__ != "ConfirmScreen")
        await pilot.pause()
        assert (tmp_path / "gogootter-mine.json").exists()

    run(body)


def test_stale_lock_stays_when_a_run_took_it_meanwhile(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_LOCKS", str(tmp_path))
    answers = [[], [("cb351bb0", "fix-1")]]
    monkeypatch.setattr(gm, "running_runs", _as_coro(lambda wf: answers.pop(0)))

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        _lock(tmp_path, "gogootter-mine", t.current_change()["number"])
        app.action_stop_run()
        await wait_until(pilot, lambda: type(app.screen).__name__ == "ConfirmScreen")
        assert "the lock is stale" in app.screen.prompt
        await pilot.press("y")
        await wait_until(pilot, lambda: not answers)
        await pilot.pause()
        assert (tmp_path / "gogootter-mine.json").exists()

    run(body)


def test_stop_run_without_a_run_on_the_change_asks_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(gm, "OTTER_LOCKS", str(tmp_path))

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        _lock(tmp_path, "arch-watch", t.current_change()["number"])
        before = type(app.screen).__name__
        app.action_stop_run()
        await pilot.pause()
        assert type(app.screen).__name__ == before

    run(body)


def test_babysat_read_survives_missing_otter(monkeypatch, tmp_path):
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setenv("PATH", str(tmp_path))  # no otter anywhere
    assert asyncio.run(gm.Babysat()._read()) == set()


def test_babysat_branches_are_cached(monkeypatch):
    calls = []
    monkeypatch.setattr(gm.Babysat, "_read", _as_coro(lambda self: calls.append(1) or {"master"}))
    sitter = gm.Babysat()
    assert asyncio.run(sitter.branches()) == {"master"}
    assert asyncio.run(sitter.branches()) == {"master"}
    assert len(calls) == 1
    sitter._read_at -= gm.Babysat.TTL + 1
    asyncio.run(sitter.branches())
    assert len(calls) == 2


def test_notif_ci_silent_on_babysat_branch(monkeypatch):
    """A babysat branch's CI is the babysitter's job; every other branch still notifies."""
    monkeypatch.setattr(gm.BABYSAT, "_read", _as_coro(lambda: {"master"}))
    monkeypatch.setattr(gm.BABYSAT, "_read_at", 0.0)
    monkeypatch.setattr(gm.BABYSAT, "_branches", set())

    async def body(app, pilot):
        fired = []
        orig = gm.desktop_notify
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(f"{a[0]} {a[1]}")
            app._unres = {"mine": {}, "review": {}, "cc": {}}
            running = {
                "mine": [
                    _ci_change(1, "master", "Build Started {url}"),
                    _ci_change(2, "2.5.0", "Build Started {url}"),
                ],
                "review": [],
                "cc": [],
            }
            await app._check_notifications(running)
            fired.clear()
            failed = {
                "mine": [
                    _ci_change(1, "master", "{url} : FAILURE"),
                    _ci_change(2, "2.5.0", "{url} : FAILURE"),
                ],
                "review": [],
                "cc": [],
            }
            await app._check_notifications(failed)
            assert len(fired) == 1, fired
            assert "#2" in fired[0], fired
            assert app._notif_prev["ci"][1] == {"test-system-gui-pro": "fail"}
        finally:
            gm.desktop_notify = orig

    run(body)


def test_notif_comments_still_fire_on_babysat_branch(monkeypatch):
    """Only CI is delegated: a colleague's comment on a babysat change still notifies."""
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 0.0)  # assert the send, not the wait
    monkeypatch.setattr(gm.BABYSAT, "_read", _as_coro(lambda: {"master"}))
    monkeypatch.setattr(gm.BABYSAT, "_read_at", 0.0)
    monkeypatch.setattr(gm.BABYSAT, "_branches", set())

    async def body(app, pilot):
        fired = []
        orig = gm.desktop_notify
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a[0])
            app._me_username = "me"
            change = {
                "number": 1,
                "branch": "master",
                "subject": "x",
                "currentPatchSet": {"number": 1},
                "comments": [{"reviewer": {"username": "logan"}, "timestamp": 6}],
            }
            app._unres = {"mine": {1: {"unres": 0}}, "review": {}, "cc": {}}
            await app._check_notifications({"mine": [change], "review": [], "cc": []})
            fired.clear()
            app._unres = {"mine": {1: {"unres": 2}}, "review": {}, "cc": {}}
            await app._check_notifications({"mine": [change], "review": [], "cc": []})
            assert any("comment" in f.lower() for f in fired), fired
        finally:
            gm.desktop_notify = orig

    run(body)


def test_notif_suppresses_patchset_bump():
    async def body(app, pilot):
        fired = []
        orig = gm.desktop_notify
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a[0])
            app._unres = {"mine": {}, "review": {500: {"attention": True, "unres": 0}}, "cc": {}}
            base = {
                "mine": [],
                "review": [{"number": 500, "subject": "r", "currentPatchSet": {"number": 2}}],
                "cc": [],
            }
            await app._check_notifications(base)
            fired.clear()
            # same change, new patchset + extra unresolved -> suppressed
            app._unres = {"mine": {}, "review": {500: {"attention": True, "unres": 1}}, "cc": {}}
            bumped = {
                "mine": [],
                "review": [{"number": 500, "subject": "r", "currentPatchSet": {"number": 3}}],
                "cc": [],
            }
            await app._check_notifications(bumped)
            assert fired == []
        finally:
            gm.desktop_notify = orig

    run(body)


# --------------------------------------------------------------------------- interaction
def test_vote_arrows_and_send():
    notes = []

    async def body(app, pilot):
        app.notify = lambda *a, **k: notes.append(a[0] if a else "")
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.pause()
        await pilot.press("v")
        await pilot.pause()
        await pilot.pause()
        scr = app.screen
        assert type(scr).__name__ == "VoteScreen"
        await pilot.press("right")  # first -> 0
        await pilot.press("right")
        await pilot.press("right")  # -> +2
        assert scr.cr == 2
        await pilot.press("enter")  # Send (auto-focused)
        for _ in range(4):
            await pilot.pause()
        assert "Code-Review" in notes[-1]

    run(body)


def test_notify_with_brackets_does_not_crash():
    # regression: a gerrit query timeout raises subprocess.TimeoutExpired, whose str()
    # embeds the command list with '[' — fed to notify() this used to raise MarkupError
    # inside Toast.render and freeze the UI (e.g. the search spinner never cleared).
    import subprocess

    from textual.widgets._toast import Toast

    async def body(app, pilot):
        e = subprocess.TimeoutExpired(
            ["ssh", "-p", "29418", "host", "gerrit", "query", "status:open cc:self"], 40
        )
        app.notify(f"search: {e}", severity="error")
        await pilot.pause()
        await pilot.pause()
        notes = list(app._notifications)
        assert notes, "a notification should be recorded"
        n = notes[-1]
        assert n.markup is False  # markup parsing disabled by our override
        assert "[" in n.message  # the message really does carry a bracket
        Toast(n).render()  # the exact crash site — must not raise

    run(body)


def test_mcv_vote_tallies_and_abbreviates():
    ch = gm.FAKE_CHANGES[0]
    assert gm.tally(ch, gm.MCV_LABEL) == 1  # sample data carries an MCV +1
    assert gm.LABEL_ABBR[gm.MCV_LABEL] == "MCV"
    assert "MCV" in gm.votes_text(ch).plain  # per-reviewer breakdown uses the abbr


def test_list_header_has_mcv_column():
    async def body(app, pilot):
        tbl = app.query_one("#tbl-mine", gm.ChangeTable)
        await pilot.pause()
        labels = " ".join(str(c.label) for c in tbl.columns.values())
        assert "MCV" in labels

    run(body)


def _ai_cells(ch):
    """(column heads, the row's vote cell) of the Mine table for change @ch."""
    out = []

    async def body(app, pilot):
        tbl = app.query_one("#tbl-mine", gm.ChangeTable)
        await pilot.pause()
        heads = [str(c.label) for c in tbl.columns.values()]
        out.append(((" ".join(heads)).split(), tbl._row(ch, {})[6].plain))

    run(body)
    return out[0]


_AI_APPROVALS = [{"type": "AI-Review", "value": "1"}, {"type": "Code-Review", "value": "2"}]
_AI_CHANGE = dict(gm.FAKE_CHANGES[0], currentPatchSet={"number": 1, "approvals": _AI_APPROVALS})


def test_the_ai_review_vote_sits_next_to_mcv():
    heads, votes = _ai_cells(_AI_CHANGE)
    assert "AI" in heads and "+1" in votes


def test_other_repos_leave_the_ai_column_blank():
    # no AI bot votes there; the column stays, aligned
    heads, votes = _ai_cells(dict(_AI_CHANGE, project="cmk-werk-zeug"))
    assert "AI" in heads and "+1" not in votes and "+2" in votes


@pytest.mark.parametrize(
    ("value", "names"),
    [(["check_mk", "cmk-frontend.git"], {"check_mk", "cmk-frontend"}), ("check_mk", {"check_mk"}), ([], set())],
)  # fmt: skip
def test_ai_projects_take_a_list_or_one_name(value, names):
    assert gm.project_names(value) == names


def test_no_ai_projects_no_ai_column(monkeypatch):
    monkeypatch.setattr(gm, "AI_PROJECTS", set())
    heads, votes = _ai_cells(_AI_CHANGE)
    assert "AI" not in heads and "+1" not in votes


def test_vote_mcv_row_send():
    notes = []

    async def body(app, pilot):
        app.notify = lambda *a, **k: notes.append(a[0] if a else "")
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.pause()
        await pilot.press("v")
        await pilot.pause()
        await pilot.pause()
        scr = app.screen
        assert type(scr).__name__ == "VoteScreen"
        await pilot.press("down")  # cr -> ow
        await pilot.press("down")  # ow -> mcv
        assert scr._row_sel == "mcv"
        await pilot.press("right")  # first -> 0
        await pilot.press("right")  # -> +1
        assert scr.mcv == 1
        await pilot.press("enter")  # Send (auto-focused)
        for _ in range(4):
            await pilot.pause()
        assert "Medium-Chain-Verified" in str(notes[-1])

    run(body)


def test_vote_desc_abbreviates_like_the_vote_columns():
    # the bulk vote's notification reads like the list's vote columns, not raw labels
    assert (
        gm.vote_desc({"Code-Review": 2, gm.OWNER_LABEL: 1, gm.MCV_LABEL: -1}) == "CR +2 O +1 MCV -1"
    )
    assert gm.vote_desc({"Code-Review": 0}) == "CR 0"


def test_vote_on_a_selection_sends_to_every_marked_change(monkeypatch):
    # [v] follows the marked selection like [o]/[a]/[s]: same dialog, but the send goes
    # through _bulk_review instead of the dialog posting one change itself
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        a, b = t.changes[0]["number"], t.changes[1]["number"]
        t.selected = {a, b}
        called = []
        monkeypatch.setattr(
            type(app),
            "_bulk_review",
            lambda self, nums, labels, desc: called.append((sorted(nums), labels, desc)),
        )
        await pilot.press("v")
        await pilot.pause()
        await pilot.pause()
        scr = app.screen
        assert type(scr).__name__ == "VoteScreen"
        assert scr.bulk and sorted(scr.nums) == sorted([a, b])
        # submitting a selection stays with [s] (gates + parents), so no submit button
        assert len(scr.query("#submit")) == 0
        for _ in range(3):
            await pilot.press("right")  # None -> 0 -> +1 -> +2
        assert scr.cr == 2
        await pilot.press("enter")  # Send ×2 (auto-focused)
        for _ in range(4):
            await pilot.pause()
        assert called == [(sorted([a, b]), {"Code-Review": 2}, "CR +2")]
        t.selected.clear()

    run(body)


def test_rebase_asks_parent_or_branch_head(monkeypatch):
    # [R] no longer just confirms: it asks what to rebase onto. Parent is first (so
    # Enter keeps the old behaviour) and only the branch-head pick sends base="".
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        ch = t.current_change()
        called = []
        monkeypatch.setattr(
            type(app),
            "_rebase",
            lambda self, num, mode="parent", branch="": called.append((num, mode, branch)),
        )
        await pilot.press("R")
        await pilot.pause()
        scr = app.screen
        assert type(scr).__name__ == "PickScreen"
        assert [v for _lbl, v in scr.options][:2] == ["parent", "head"]  # + "chain" in one
        assert ch["branch"] in scr.options[1][0]  # "Head of master (…)"
        await pilot.press("escape")  # cancel posts nothing
        await pilot.pause()
        assert called == []

        await pilot.press("R")
        await pilot.pause()
        await pilot.press("enter")  # first option = parent
        for _ in range(3):
            await pilot.pause()
        assert called == [(ch["number"], "parent", ch["branch"])]

        called.clear()
        await pilot.press("R")
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("enter")
        for _ in range(3):
            await pilot.pause()
        assert called == [(ch["number"], "head", ch["branch"])]

    run(body)


def test_rebase_offers_the_whole_chain_only_for_a_chain(monkeypatch):
    order = [(1, None), (2, 1), (3, 2)]
    monkeypatch.setattr(gm, "rebase_chain_order", lambda anchor, by_num: order)

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        ch = t.current_change()
        called = []
        monkeypatch.setattr(
            type(app), "_rebase_chain", lambda self, o, branch: called.append((o, branch))
        )
        await pilot.press("R")
        await pilot.pause()
        scr = app.screen
        assert [v for _lbl, v in scr.options] == ["parent", "head", "chain"]
        assert "3 changes" in scr.options[2][0]
        await pilot.press("down", "down", "enter")
        for _ in range(3):
            await pilot.pause()
        assert called == [(order, ch["branch"])]

    run(body)


def test_rebase_onto_branch_head_sends_an_empty_base(monkeypatch):
    # Gerrit reads base="" as "straight onto the destination branch"; the parent
    # rebase must keep omitting base entirely.
    posts = []
    monkeypatch.setattr(gm, "FAKE", False)
    _fake_gerrit(monkeypatch, post=_as_coro(lambda path, body: posts.append((path, body))))

    async def body(app, pilot):
        await pilot.pause()

        async def post(*args):
            n = len(posts)
            app._rebase(*args)  # a thread worker: wait for it, don't race it
            for _ in range(40):
                await pilot.pause()
                if len(posts) > n:
                    return posts[-1]
            raise AssertionError("rebase never posted")

        assert await post(42, "head", "master") == ("changes/42/rebase", {"base": ""})
        assert await post(42, "parent", "master") == ("changes/42/rebase", {})

    run(body)


def test_rebase_chain_waits_for_each_parent_and_stops_above_a_conflict(monkeypatch):
    # bottom onto the branch head, the rest onto their parent — in order, each after its
    # parent returned. #3 conflicts after #2 moved: #4 on top of it stays put, while
    # the fork #5 still goes; #1 was already on the head (409, nothing moved below it).
    posts = []

    def post(path, body):
        posts.append((path, body))
        if path in ("changes/1/rebase", "changes/3/rebase"):
            raise RuntimeError("409, message='Conflict'")

    monkeypatch.setattr(gm, "FAKE", False)
    _fake_gerrit(monkeypatch, post=_as_coro(post))
    order = [(1, None), (2, 1), (3, 2), (4, 3), (5, 2)]

    async def body(app, pilot):
        await pilot.pause()
        refreshed = []
        monkeypatch.setattr(type(app), "refresh_changes", lambda self, nums: refreshed.append(nums))
        notes = []
        monkeypatch.setattr(app, "notify", lambda msg, **kw: notes.append(msg))
        app._rebase_chain(order, "master")
        await app.workers.wait_for_complete()
        assert posts == [
            ("changes/1/rebase", {"base": ""}),
            ("changes/2/rebase", {}),
            ("changes/3/rebase", {}),
            ("changes/5/rebase", {}),
        ]
        assert refreshed == [[1, 2, 3, 4, 5]]
        assert "rebased 2/5 onto master" in notes[0] and "#1" in notes[0]
        assert any("#3 not rebased: conflicts" in n for n in notes)
        assert any("#4 not rebased: parent #3" in n for n in notes)

    run(body)


def test_ctrl_o_takes_the_owner_vote_back_off_the_selection(monkeypatch):
    # [ctrl+o] is the mirror of [o]: same targets, same single request per change,
    # but the label goes out as 0 so Gerrit drops the approval
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        a, b = t.changes[0]["number"], t.changes[1]["number"]
        t.selected = {a, b}
        called = []
        monkeypatch.setattr(
            type(app),
            "_bulk_review",
            lambda self, nums, labels, desc: called.append((sorted(nums), labels, desc)),
        )
        await pilot.press("ctrl+o")
        await pilot.pause()
        assert called == [(sorted([a, b]), {gm.OWNER_LABEL: 0}, "Owner vote removed")]
        called.clear()
        await pilot.press("o")  # and [o] still votes +1 on the same rows
        await pilot.pause()
        assert called == [(sorted([a, b]), {gm.OWNER_LABEL: 1}, "Owner +1")]
        t.selected.clear()

    run(body)


def test_vote_on_one_change_keeps_the_submit_button():
    async def body(app, pilot):
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.pause()
        await pilot.press("v")
        await pilot.pause()
        await pilot.pause()
        scr = app.screen
        assert not scr.bulk and len(scr.query("#submit")) == 1

    run(body)


def test_wip_on_a_selection_flips_each_row_its_own_way(monkeypatch):
    # like [!] attention: a mixed selection makes the WIP ones ready and vice versa
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        a, b = t.changes[0]["number"], t.changes[1]["number"]
        vid = app._vid()
        app._unres.setdefault(vid, {})[a] = {"state": "WIP"}
        app._unres[vid][b] = {}
        t.selected = {a, b}
        called = []
        monkeypatch.setattr(
            type(app), "_bulk_wip", lambda self, states: called.append(dict(states))
        )
        app.action_wip()
        await pilot.pause()
        assert called == [{a: False, b: True}]
        t.selected.clear()

    run(body)


def test_clear_my_attention_removes_me_from_every_attention_row_of_the_tab(monkeypatch):
    # ctrl+a confirms, then removes me (never adds) on exactly the rows that have me
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        a, b = t.changes[0]["number"], t.changes[1]["number"]
        vid = app._vid()
        app._unres[vid] = {a: {"attention": True}, b: {"attention": False}}
        called = []
        monkeypatch.setattr(
            type(app),
            "_toggle_attention",
            lambda self, nums, state: called.append((list(nums), dict(state))),
        )
        await pilot.press("ctrl+a")
        await pilot.pause()
        assert isinstance(app.screen, gm.ConfirmScreen)
        await pilot.press("y")
        await pilot.pause()
        assert called == [([a], {a: True})]
        app._unres[vid] = {}
        app.action_clear_my_attention()  # nobody has me -> no dialog, no request
        await pilot.pause()
        assert not isinstance(app.screen, gm.ConfirmScreen)
        assert len(called) == 1

    run(body)


def test_bulk_wip_posts_both_endpoints_and_refreshes_once(monkeypatch):
    async def body(app, pilot):
        posts, marked, refreshed = [], [], []
        monkeypatch.setattr(gm, "FAKE", False)
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b=None: posts.append(p)))
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(
            type(app), "_mark_pending", lambda self, nums: marked.append(list(nums))
        )
        monkeypatch.setattr(type(app), "_clear_sel", lambda self: None)
        monkeypatch.setattr(
            type(app), "refresh_changes", lambda self, nums: refreshed.append(list(nums))
        )
        app._bulk_wip({7: True, 8: False})
        await app.workers.wait_for_complete()
        assert posts == ["changes/7/wip", "changes/8/ready"]
        assert marked == [[7, 8]] and refreshed == [[7, 8]]

    run(body)


def test_abandon_restore_on_a_selection_splits_by_status(monkeypatch):
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        t.focus()
        await pilot.pause()
        a, b = t.changes[0]["number"], t.changes[1]["number"]
        t.changes[1] = dict(t.changes[1], status="ABANDONED")
        t.selected = {a, b}
        called = []
        monkeypatch.setattr(
            type(app),
            "_bulk_abandon_restore",
            lambda self, ab, rs: called.append((list(ab), list(rs))),
        )
        app.action_abandon_restore()
        await pilot.pause()
        assert type(app.screen).__name__ == "ConfirmScreen"  # one confirm for both groups
        assert "Abandon 1" in app.screen.prompt and "Restore 1" in app.screen.prompt
        app.screen.dismiss(True)
        await pilot.pause()
        assert called == [([a], [b])]
        t.selected.clear()

    run(body)


def test_bulk_abandon_restore_posts_each_and_reloads(monkeypatch):
    # a status flip moves rows between the open tabs and Closed, so it ends in a full
    # reload rather than a targeted patch (same as the single-change path)
    async def body(app, pilot):
        posts, reloads = [], []
        monkeypatch.setattr(gm, "FAKE", False)
        _fake_gerrit(monkeypatch, post=_as_coro(lambda p, b=None: posts.append(p)))
        monkeypatch.setattr(app, "call_from_thread", lambda fn, *a: fn(*a))
        monkeypatch.setattr(app, "notify", lambda *a, **k: None)
        monkeypatch.setattr(type(app), "_mark_pending", lambda self, nums: None)
        monkeypatch.setattr(type(app), "_clear_sel", lambda self: None)
        monkeypatch.setattr(type(app), "refresh_all", lambda self, *a, **k: reloads.append(True))
        app._bulk_abandon_restore([7], [8])
        await app.workers.wait_for_complete()
        assert posts == ["changes/7/abandon", "changes/8/restore"]
        assert reloads == [True]

    run(body)


def test_comment_ctrl_enter_sends_and_enter_newlines():
    notes = []

    async def body(app, pilot):
        from textual.widgets import TextArea

        app.notify = lambda *a, **k: notes.append(a[0] if a else "")
        app.query_one("#tbl-mine", gm.ChangeTable).focus()
        await pilot.pause()
        # Enter inserts a newline, does NOT submit
        await pilot.press("c")
        await pilot.pause()
        await pilot.pause()
        ta = app.screen.query_one("#ctext", TextArea)
        ta.focus()
        await pilot.pause()
        await pilot.press("a")
        await pilot.press("enter")
        await pilot.press("b")
        await pilot.pause()
        assert ta.text == "a\nb"
        assert type(app.screen).__name__ == "CommentScreen"
        # Ctrl+Enter sends
        await pilot.press("ctrl+enter")
        for _ in range(4):
            await pilot.pause()
        assert type(app.screen).__name__ != "CommentScreen"

    run(body)


def test_diff_find_next_wraps():
    notes = []

    async def body(app, pilot):
        from textual.widgets import Input, ListView

        gm.file_diff = _as_coro(
            lambda num, ps, path, base=None: (
                [("ctx", i, i, ("MARK" if i in (10, 60) else f"line {i}")) for i in range(1, 100)]
            )
        )
        app.notify = lambda *a, **k: notes.append(a[0] if a else "")
        scr = await open_change(app, pilot)
        scr.query_one("#files", ListView).index = 1
        for _ in range(6):
            await pilot.pause()
        await pilot.press("f")  # full file so all lines show
        for _ in range(4):
            await pilot.pause()
        await pilot.press("slash")
        await pilot.pause()
        app.screen.query_one("#inp", Input).value = "MARK"
        await pilot.press("enter")
        for _ in range(3):
            await pilot.pause()
        first = notes[-1]
        await pilot.press("slash")
        await pilot.pause()
        app.screen.query_one("#inp", Input).value = ""
        await pilot.press("enter")
        for _ in range(3):
            await pilot.pause()
        assert "1/2" in first and "2/2" in notes[-1]

    run(body)


def test_diff_full_file_toggle():
    async def body(app, pilot):
        from textual.widgets import ListView

        gm.file_diff = _as_coro(
            lambda num, ps, path, base=None: (
                [("ctx", i, i, f"l{i}") for i in range(1, 30)] + [("add", None, 30, "added")]
            )
        )
        scr = await open_change(app, pilot)
        scr.query_one("#files", ListView).index = 1
        for _ in range(6):
            await pilot.pause()
        dv = scr.query_one("#diffwrap", gm.DiffView)
        collapsed = len(dv._lines)
        await pilot.press("f")
        for _ in range(5):
            await pilot.pause()
        assert len(dv._lines) > collapsed  # full file shows more lines

    run(body)


def test_pin_floats_to_top_and_marker(monkeypatch):
    # 138557 is the BASE of the sample chain (141418 sits on it), so floating it pulls its
    # whole block to the top, tip first — the pin keeps its 📌 and its └ connector rather
    # than being torn out of the chain and left wearing a connector for absent neighbours.
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": {138557}, "snoozed": {}})

    async def body(app, pilot):
        # force a reload so triage applies
        app._apply("mine", app._model.get("mine", []), app._unres.get("mine", {}))
        await pilot.pause()
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        if t.changes:
            assert [c["number"] for c in t.changes[:2]] == [141418, 138557]
            assert [c["_chain"] for c in t.changes[:2]] == ["┌", "└"]
            assert "📌" in t.get_cell("138557", col(t, "!")).plain

    run(body)


def test_pin_floats_the_whole_chain_block(monkeypatch):
    # pinning a mid-chain member used to yank that one row to the top, where its │ pointed
    # at rows that were no longer its neighbours. The block moves as a unit instead.
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": {2}, "snoozed": {}})

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        rows = t.layout_rows(
            [
                {"number": 90},  # newest standalone block
                {"number": 3, "dependsOn": [{"number": 2}]},  # the chain: 3 on 2 on 1
                {"number": 2, "dependsOn": [{"number": 1}]},
                {"number": 1},
            ]
        )
        assert [c["number"] for c in rows] == [3, 2, 1, 90]  # chain block floated whole
        assert [c["_chain"] for c in rows] == ["┌", "│", "└", " "]

    run(body)


def test_update_change_takes_a_new_chain_connector():
    # update_change used to force the OLD connector onto every patched row ("topology
    # didn't change"), which pinned a stale chain shape on exactly the event that changes
    # it — a chain member landing. A row that arrives with a connector keeps it now; one
    # that arrives without (the targeted refreshers pass a raw query row) still falls back.
    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        await pilot.pause()
        old = t.changes[0]
        num = old["number"]
        assert old["_chain"] == "┌"
        assert t.update_change({**old, "_chain": "└"}, {})
        assert next(c for c in t.changes if c["number"] == num)["_chain"] == "└"
        raw = {k: v for k, v in old.items() if k != "_chain"}  # no topology on it
        assert t.update_change(raw, {})
        assert next(c for c in t.changes if c["number"] == num)["_chain"] == "└"

    run(body)


def test_view_query_pulls_wip_drafts_into_review_and_cc():
    # Gerrit's reviewer:/cc: never match WIP changes, so both tabs add an
    # is:wip attention:self clause to surface owner-flagged drafts.
    import types

    app = types.SimpleNamespace(_search_query="", _merged_branch="x", _limit={})
    for vid in ("review", "cc"):
        assert "is:wip attention:self NOT owner:self" in gm.GmineApp._view_query(app, vid)
    # unrelated tabs are left alone
    assert "attention:self" not in gm.GmineApp._view_query(app, "mine")


def test_route_wip_sorts_drafts_by_role(monkeypatch):
    # The is:wip attention:self clause pulls WIP drafts into BOTH tabs regardless of my
    # role on them; _route_wip drops the ones that don't belong. Non-WIP rows are already
    # correctly scoped by the reviewer:/cc: clause and pass straight through.
    monkeypatch.setattr(
        gm, "remote", lambda: gm.GerritRemote(user="me", host="h", port=1, project="p")
    )
    import types

    app = types.SimpleNamespace()
    unres = {
        1: {"state": "WIP", "ccs": set()},  # WIP draft, I'm a reviewer (not CC)
        2: {"state": "WIP", "ccs": {"me"}},  # WIP draft, I'm a CC
        3: {"state": "ready", "ccs": set()},  # non-WIP change (already role-scoped)
    }
    # review query returns both drafts + a normal reviewer change
    review_in = [{"number": 1}, {"number": 2}, {"number": 3}]
    review = [c["number"] for c in gm.GmineApp._route_wip(app, "review", review_in, unres)]
    assert review == [1, 3]  # keep reviewer draft + normal; drop CC draft
    # cc query returns both drafts (via attention clause); no non-WIP reviewer rows
    cc_in = [{"number": 1}, {"number": 2}]
    cc = [c["number"] for c in gm.GmineApp._route_wip(app, "cc", cc_in, unres)]
    assert cc == [2]  # keep only the draft where I'm a CC
    # non review/cc tabs pass everything through untouched
    assert [c["number"] for c in gm.GmineApp._route_wip(app, "mine", review_in, unres)] == [1, 2, 3]


def test_diff_render_survives_dismissed_screen():
    # Regression: gmine crashed with
    #   WorkerFailed: NoMatches("No nodes match '#diffwrap' on DiffScreen()")
    # The render_diff worker resolved query_one("#diffwrap") off the UI thread (and
    # via call_from_thread) with no guard, so popping the DiffScreen mid-render (e.g.
    # after a slow/timed-out fetch) killed the worker. These callbacks must no-op
    # instead of raising when the screen (and thus #diffwrap) is gone.
    change = {"number": 138557, "subject": "x", "currentPatchSet": {"number": 2, "files": []}}
    screen = gm.DiffScreen(change)  # unmounted: #diffwrap absent
    screen._set_diff_lines([gm.Text("hi")])  # must be a no-op, not a crash
    screen._rendered_path = screen.cur_file  # reach the query in _show_rows
    screen._rows = []
    screen._show_rows()  # must be a no-op, not a crash


def test_every_diff_worker_callback_survives_dismissed_screen():
    # The same crash kept coming back on a different selector because each fix guarded
    # one call site: #difftitle (2026-07-07), #diffwrap (2026-07-23), #files (2026-08-07).
    # @screen_safe is the class fix — every callback a worker/timer can reach after the
    # screen is dismissed must no-op. This test is the whole family, so the next added
    # callback that forgets the guard fails here instead of in the user's terminal.
    change = {"number": 138557, "subject": "x", "currentPatchSet": {"number": 2, "files": []}}

    def fresh(cur_file="a.py"):
        scr = gm.DiffScreen(change)  # unmounted: no child widgets exist
        scr.cur_file = cur_file  # the mount/render callbacks bail early on a stale file,
        return scr  # so match it or the query under test is never reached

    fresh()._update_title()
    fresh()._set_diff_lines([gm.Text("hi")])
    fresh()._add_patchset_entry()
    fresh()._mark_commented_files()
    fresh()._mount_comments("a.py", [])
    fresh()._mount_batch("a.py", [gm.Text("c")], 0)
    fresh()._init_comment_selection()
    fresh().render_comments()

    scr = fresh()
    scr._rendered_path = scr.cur_file
    scr._rows = []
    scr._show_rows()

    asyncio.run(fresh()._set_files(["/COMMIT_MSG", "a.py"]))  # async callback path


def test_screen_safe_only_swallows_nomatches():
    # A blanket except would hide real bugs. Only NoMatches (the dismissed-screen race)
    # may be absorbed; anything else must still surface as a crash.
    @gm.screen_safe
    def nomatches():
        raise gm.NoMatches("gone")

    @gm.screen_safe
    def other():
        raise ValueError("a real bug")

    assert nomatches() is None
    with pytest.raises(ValueError):
        other()


def test_diff_view_v_opens_vote_screen():
    # `v` in the diff view votes on the whole change (VoteScreen); `V` still marks the
    # file reviewed. Regression guard for the v/V rebind.
    def body(app, pilot):
        async def inner(app, pilot):
            await open_change(app, pilot)
            assert type(app.screen).__name__ == "DiffScreen"
            await pilot.press("v")
            for _ in range(4):
                await pilot.pause()
            assert isinstance(app.screen, gm.VoteScreen)

        return inner(app, pilot)

    run(body)


def test_diff_view_closes_itself_on_a_successful_vote(monkeypatch):
    # A cast vote ends the review of that change, so the diff gets out of the way and
    # hands the outcome out through dismiss(). It must NOT call after_vote() as well:
    # action_detail already refreshes the change when the screen closes, so that would
    # be two Gerrit round trips for one vote. A cancelled or failed vote changes nothing.
    import types

    scr = gm.DiffScreen.__new__(gm.DiffScreen)
    scr.change = {"number": 7}
    scr.num = 7
    pushed, closed = [], []
    stub = types.SimpleNamespace(
        push_screen=lambda screen, cb: pushed.append((screen, cb)),
        after_vote=lambda *a: pytest.fail("the diff view must not refresh a second time"),
    )
    monkeypatch.setattr(gm.DiffScreen, "app", property(lambda self: stub))
    monkeypatch.setattr(gm.DiffScreen, "dismiss", lambda self, ok=None: closed.append(ok))

    gm.DiffScreen.action_vote(scr)
    screen, cb = pushed[0]
    assert isinstance(screen, gm.VoteScreen) and screen.nums == [7]
    cb(False)  # cancelled, or the POST failed
    assert closed == []  # still in the diff, nothing lost
    cb(True)
    cb(gm.SUBMITTED)
    assert closed == [True, gm.SUBMITTED]  # outcome passed on, not swallowed


def test_diff_close_refreshes_the_chain_only_for_a_submit(monkeypatch):
    # action_detail's on-close callback doubles as the after_vote of a vote cast inside
    # the diff, so it has to read the dismiss value: a submit lands the ancestors too,
    # a plain vote and a plain escape (None) touch the one change.
    async def body(app, pilot):
        import types

        seen, cbs = [], []
        monkeypatch.setattr(
            type(app), "refresh_changes", lambda self, nums: seen.append(list(nums))
        )
        monkeypatch.setattr(type(app), "push_screen", lambda self, screen, cb=None: cbs.append(cb))
        monkeypatch.setattr(
            type(app),
            "active_table",
            lambda self: types.SimpleNamespace(
                current_change=lambda: {"number": 5, "currentPatchSet": {"number": 1, "files": []}}
            ),
        )
        app._model = {"mine": [{"number": 5, "dependsOn": [{"number": 4}]}, {"number": 4}]}
        app._expanded = {}

        app.action_detail()
        cbs[0](None)  # escape out of the diff
        cbs[0](True)  # voted in there
        cbs[0](gm.SUBMITTED)  # submitted in there
        assert seen == [[5], [5], [5, 4]]

    run(body)


# ------------------------------------------------------- Jira: close on submit
def test_jira_tickets_only_offers_configured_projects(monkeypatch):
    # ticket_pattern deliberately matches more than what may be closed: SUP- is a
    # customer support ticket owned by the supporter, not something a merge finishes.
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])
    msg = "fix thing\n\nCMK-12345 and SUP-999 and cmk-12345 again\nCMK-42\nChange-Id: I1"
    assert gm.jira_tickets(msg) == ["CMK-12345", "CMK-42"]  # deduped, in order, no SUP
    assert gm.jira_tickets("") == []


def test_jira_comment_survives_braces_in_the_subject(monkeypatch):
    # the subject is interpolated by hand, not through str.format — a commit subject
    # containing braces (dict literals, f-strings) would otherwise raise KeyError.
    monkeypatch.setattr(gm, "JIRA_CLOSE_COMMENT", "Submitted: {url} · #{num} · {subject}")
    out = gm.jira_comment(138557, "fix {a: 1} handling")
    assert "fix {a: 1} handling" in out and "138557" in out
    assert gm.gerrit_url(138557) in out


def test_jira_comment_mentions_the_reporter_and_drops_the_slot_when_there_is_none(monkeypatch):
    # [~name] is Jira Server's mention markup — that notification is the whole point of
    # the In-Acceptance comment. Without a reporter the slot has to vanish with its
    # trailing space, or every such comment starts with a stray gap.
    monkeypatch.setattr(
        gm, "JIRA_ACCEPT_COMMENT", "{reporter} testable with the next daily.\n{url}"
    )
    out = gm.jira_comment(138557, "s", gm.JIRA_ACCEPT_COMMENT, "logan.connolly")
    assert out.startswith("[~logan.connolly] testable with the next daily.")
    bare = gm.jira_comment(138557, "s", gm.JIRA_ACCEPT_COMMENT, "")
    assert bare.startswith("testable with the next daily.")
    assert "[~" not in bare


def test_jira_move_plan_keeps_in_acceptance_unresolved(monkeypatch):
    monkeypatch.setattr(gm, "JIRA_ACCEPT_STATUS", "In Acceptance")
    monkeypatch.setattr(gm, "JIRA_CLOSE_STATUS", "Closed")
    monkeypatch.setattr(gm, "JIRA_CLOSE_RESOLUTION", "Done")
    monkeypatch.setattr(gm, "JIRA_ACCEPT_VIA", "In Progress")
    assert gm.jira_move_plan("accept") == (
        "In Acceptance",
        "",
        gm.JIRA_ACCEPT_COMMENT,
        "In Progress",
    )
    assert gm.jira_move_plan("resolve") == ("Closed", "Done", gm.JIRA_CLOSE_COMMENT, "")


def test_jira_api_base_is_the_browse_url_without_browse():
    assert not gm.JIRA_API.endswith("/browse")
    assert gm.JIRA_API.startswith("http")


def test_submit_offers_to_move_the_ticket_in_the_commit_message(monkeypatch):
    # the sample change 138557 carries CMK-12345 in its commit message body.
    monkeypatch.setattr(gm, "JIRA_CLOSE", True)
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])

    def body(app, pilot):
        async def inner(app, pilot):
            app.offer_jira_close([138557])
            assert await armed_choice(pilot, app)
            assert "Move CMK-12345 in Jira?" in app.screen.prompt
            assert [b.id for b in app.screen.query(gm.Button)] == ["resolve", "accept", "cancel"]
            # Cancel is the default answer — the modal writes to Jira and arrives on
            # its own schedule, so the harmless button is the one under the keyboard.
            assert app.screen.focused is app.screen.query_one("#cancel", gm.Button)
            # ←/→ and Tab walk the buttons. These have to be SCREEN actions: the app
            # disables every app-namespaced action under a modal, which is what made
            # "app.focus_next" (and hence Textual's own Tab binding) a silent no-op here.
            await pilot.press("left")
            assert app.screen.focused is app.screen.query_one("#accept", gm.Button)
            await pilot.press("right")
            assert app.screen.focused is app.screen.query_one("#cancel", gm.Button)
            await pilot.press("shift+tab")
            assert app.screen.focused is app.screen.query_one("#accept", gm.Button)
            await pilot.press("tab")
            assert app.screen.focused is app.screen.query_one("#cancel", gm.Button)
            await pilot.press("left", "left")
            assert app.screen.focused is app.screen.query_one("#resolve", gm.Button)
            notes = []
            monkeypatch.setattr(app, "notify", lambda m, **k: notes.append(str(m)))
            await pilot.press("enter")  # resolves it (FAKE: notify only)
            assert await wait_until(  # and no second modal
                pilot, lambda: not isinstance(app.screen, gm.ChoiceScreen)
            )
            assert await wait_until(pilot, lambda: bool(notes))
            assert notes == [
                f"(fake) CMK-12345 → {gm.JIRA_CLOSE_STATUS} / {gm.JIRA_CLOSE_RESOLUTION}"
            ]

        return inner(app, pilot)

    run(body)


def test_in_acceptance_moves_the_ticket_without_resolving_it(monkeypatch):
    # the second button targets jira_accept_status and, unlike Resolve, sends no
    # resolution — FAKE keeps the REST call itself out of it, so the notification
    # (which names the target) is what pins the routing down.
    monkeypatch.setattr(gm, "JIRA_CLOSE", True)
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])

    def body(app, pilot):
        async def inner(app, pilot):
            notes = []
            monkeypatch.setattr(app, "notify", lambda m, **k: notes.append(str(m)))
            app.offer_jira_close([138557])
            assert await armed_choice(pilot, app)
            await pilot.click("#accept")
            assert await wait_until(pilot, lambda: bool(notes))
            assert notes == [f"(fake) CMK-12345 → {gm.JIRA_ACCEPT_STATUS}"]
            assert gm.JIRA_CLOSE_RESOLUTION not in notes[0]

        return inner(app, pilot)

    run(body)


def test_a_ticket_already_in_acceptance_is_not_offered_it_again(monkeypatch):
    # the move would detour through jira_accept_via and ping the reporter twice, e.g.
    # for the second change of a chain naming the same ticket
    monkeypatch.setattr(gm, "JIRA_CLOSE", True)
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])

    async def status(key):
        return gm.JIRA_ACCEPT_STATUS, "a summary", "the.reporter"

    def body(app, pilot):
        async def inner(app, pilot):
            monkeypatch.setattr(gm, "FAKE", False)
            monkeypatch.setattr(gm, "jira_status", status)
            app.offer_jira_close([138557])
            assert await armed_choice(pilot, app)
            assert [b.id for b in app.screen.query(gm.Button)] == ["resolve", "cancel"]
            assert "pings" not in app.screen.prompt

        return inner(app, pilot)

    run(body)


def test_cancel_leaves_the_ticket_alone(monkeypatch):
    monkeypatch.setattr(gm, "JIRA_CLOSE", True)
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])

    def body(app, pilot):
        async def inner(app, pilot):
            notes = []
            monkeypatch.setattr(app, "notify", lambda m, **k: notes.append(str(m)))
            app.offer_jira_close([138557])
            assert await armed_choice(pilot, app)
            await pilot.click("#cancel")
            assert await wait_until(  # modal closes, nothing else opens
                pilot, lambda: not isinstance(app.screen, gm.ChoiceScreen)
            )
            for _ in range(4):
                await pilot.pause()
            assert notes == []  # and nothing was moved

        return inner(app, pilot)

    run(body)


def test_gated_submit_offers_the_whole_chains_tickets(monkeypatch):
    # A gated run rebases and lands the ancestor chain, so the parents' tickets are as
    # done as the tip's. The sample's 141418 sits on 138557 and names no ticket itself —
    # CMK-12345 comes from the parent, and used to go unasked.
    monkeypatch.setattr(gm, "JIRA_CLOSE", True)
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])

    def body(app, pilot):
        async def inner(app, pilot):
            assert app.submit_chain(141418) == [141418, 138557]
            app._gated_submit(141418)
            assert await wait_until(pilot, lambda: isinstance(app.screen, gm.ChoiceScreen))
            assert "Move CMK-12345 in Jira?" in app.screen.prompt

        return inner(app, pilot)

    run(body)


def test_the_jira_modal_ignores_input_until_it_is_armed(monkeypatch):
    # CMK-39101 was closed 0.7 s after its modal appeared — far too fast to have been
    # read. The modal is pushed asynchronously (after the submit POST, after the status
    # GET), so a key already on its way to the list lands on it. Nothing answers it,
    # button or Escape, until the deadzone is over.
    monkeypatch.setattr(gm, "JIRA_CLOSE", True)
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])
    monkeypatch.setattr(gm.ChoiceScreen, "ARM_AFTER", 30)  # never, for this test

    def body(app, pilot):
        async def inner(app, pilot):
            notes = []
            monkeypatch.setattr(app, "notify", lambda m, **k: notes.append(str(m)))
            app.offer_jira_close([138557])
            assert await wait_until(pilot, lambda: isinstance(app.screen, gm.ChoiceScreen))
            await pilot.press("left", "left", "enter")  # a stray Enter on Resolve
            await pilot.click("#resolve")  # and a stray click
            await pilot.press("escape")  # and a stray Escape
            for _ in range(8):
                await pilot.pause()
            assert isinstance(app.screen, gm.ChoiceScreen)  # still asking
            assert notes == []  # and nothing moved

        return inner(app, pilot)

    run(body)


def test_the_arrows_clamp_so_cancel_does_not_wrap_onto_resolve(monkeypatch):
    # focus_next() wraps, which put the destructive button one arrow past Cancel: a
    # user stepping right to reach Cancel and overshooting resolved the ticket instead.
    monkeypatch.setattr(gm, "JIRA_CLOSE", True)
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])

    def body(app, pilot):
        async def inner(app, pilot):
            app.offer_jira_close([138557])
            assert await armed_choice(pilot, app)
            for _ in range(4):  # past the right-hand end
                await pilot.press("right")
            assert app.screen.focused is app.screen.query_one("#cancel", gm.Button)
            for _ in range(4):  # and past the left one
                await pilot.press("left")
            assert app.screen.focused is app.screen.query_one("#resolve", gm.Button)
            await pilot.press("escape")  # still dismissable, armed
            assert await wait_until(pilot, lambda: not isinstance(app.screen, gm.ChoiceScreen))

        return inner(app, pilot)

    run(body)


def test_M_asks_where_to_move_the_ticket_on_demand(monkeypatch):
    # The offer after a submit is a single moment; Cancel (or a stray key) ends it.
    # [M] is the way back to the question — and the way to move a ticket whose change
    # landed outside gmine. It ignores jira_close: pressing the key is the prompt.
    monkeypatch.setattr(gm, "JIRA_CLOSE", False)
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])

    def body(app, pilot):
        async def inner(app, pilot):
            t = app.query_one("#tbl-mine", gm.ChangeTable)
            t.focus()
            for r in range(t.row_count):
                t.move_cursor(row=r)
                await pilot.pause()
                if t.current_change()["number"] == 138557:
                    break
            await pilot.press("M")
            assert await armed_choice(pilot, app)
            assert "Move CMK-12345 in Jira?" in app.screen.prompt

        return inner(app, pilot)

    run(body)


def test_M_says_so_when_the_commit_message_names_no_ticket(monkeypatch):
    monkeypatch.setattr(gm, "JIRA_CLOSE_PROJECTS", ["CMK"])

    def body(app, pilot):
        async def inner(app, pilot):
            notes = []
            monkeypatch.setattr(app, "notify", lambda m, **k: notes.append(str(m)))
            monkeypatch.setattr(type(app), "_targets", lambda self: [999])
            app.action_move_jira()
            for _ in range(6):
                await pilot.pause()
            assert not isinstance(app.screen, gm.ChoiceScreen)
            assert notes == ["no CMK ticket in the commit message of #999"]

        return inner(app, pilot)

    run(body)


def test_no_modal_when_the_feature_is_off(monkeypatch):
    monkeypatch.setattr(gm, "JIRA_CLOSE", False)

    def body(app, pilot):
        async def inner(app, pilot):
            app.offer_jira_close([138557])
            for _ in range(6):
                await pilot.pause()
            assert not isinstance(app.screen, gm.ChoiceScreen)

        return inner(app, pilot)

    run(body)


# ------------------------------------------------------------- mouse pane resizing
class _Mouse:
    """The two fields Splitter reads off a mouse event (chain: 2 == double-click)."""

    def __init__(self, x=0, chain=1, y=0):
        self.screen_x, self.chain, self.screen_y = x, chain, y

    def stop(self):
        pass


def _drag(sp, dx, x0=100):
    sp.on_mouse_down(_Mouse(x0))
    sp.on_mouse_move(_Mouse(x0 + dx))
    sp.on_mouse_up(_Mouse(x0 + dx))


def test_detail_splitter_resizes_every_tab_and_is_remembered(monkeypatch):
    # the detail pane is one pane per tab but one width: dragging it on Mine must not
    # leave Review and CC behind, so every tab's handle writes the same key.
    # Driven through the pilot's real mouse events, so it covers the wiring (capture,
    # event routing) and not just the arithmetic.
    monkeypatch.setattr(gm, "LAYOUT", {})
    saved = []
    monkeypatch.setattr(gm, "save_layout", lambda: saved.append(dict(gm.LAYOUT)))

    async def body(app, pilot):
        before = app.query_one("#detpane-mine").size.width
        await pilot.mouse_down("#split-mine")
        await pilot.hover("#split-mine", offset=(-20, 0))  # drag left: detail grows
        await pilot.mouse_up("#split-mine")
        await pilot.pause()
        assert app.query_one("#detpane-mine").size.width > before
        # stored as a percentage, like the [ui] detail_width knob it overrides
        assert 10 <= gm.LAYOUT["detail_width"] <= 80
        assert saved and saved[-1] == gm.LAYOUT  # written on mouse-up, once
        assert (
            app.query_one("#detpane-review").styles.width
            == app.query_one("#detpane-mine").styles.width
        )

    run(body)


def test_detail_splitter_double_click_restores_the_config_width(monkeypatch):
    monkeypatch.setattr(gm, "LAYOUT", {})
    monkeypatch.setattr(gm, "save_layout", lambda: None)

    async def body(app, pilot):
        default = app.query_one("#detpane-mine").size.width
        _drag(app.query_one("#split-mine", gm.Splitter), -20)
        await pilot.pause()
        assert app.query_one("#detpane-mine").size.width != default
        await pilot.double_click("#split-mine")
        await pilot.pause()
        assert app.query_one("#detpane-mine").size.width == default
        assert "detail_width" not in gm.LAYOUT  # the override is gone, not 0

    run(body)


def test_a_saved_width_beats_the_stylesheet(monkeypatch):
    # what you dragged last time has to survive the restart, or the feature is a toy
    monkeypatch.setattr(gm, "LAYOUT", {"detail_width": 55})

    async def body(app, pilot):
        assert app.query_one("#detpane-mine").styles.width.value == 55

    run(body)


def _drag_v(sp, dy, y0=30):
    sp.on_mouse_down(_Mouse(y=y0))
    sp.on_mouse_move(_Mouse(y=y0 + dy))
    sp.on_mouse_up(_Mouse(y=y0 + dy))


def test_detail_below_stacks_the_pane_under_the_list_and_drags_its_height(monkeypatch):
    # detail_position = "below": for a narrow screen the list keeps the whole width and
    # the detail pane goes under it; the handle turns into a row and resizes the height
    monkeypatch.setattr(gm, "UI_DETAIL_POS", "below")
    monkeypatch.setattr(gm, "LAYOUT", {"detail_width": 55})  # a side-by-side drag
    monkeypatch.setattr(gm, "save_layout", lambda: None)

    async def body(app, pilot):
        tbl, det = app.query_one("#tbl-mine"), app.query_one("#detpane-mine")
        sp = app.query_one("#split-mine", gm.Splitter)
        assert sp.vertical
        assert det.region.y > tbl.region.y and det.region.x == tbl.region.x
        assert det.size.width == tbl.size.width  # the saved width doesn't pin it
        assert sp.size.height == 1
        before = det.size.height
        _drag_v(sp, -6)  # drag up: the detail pane grows
        await pilot.pause()
        assert det.size.height > before
        assert 10 <= gm.LAYOUT["detail_height"] <= 80
        assert gm.LAYOUT["detail_width"] == 55  # the side-by-side width is kept apart
        assert (
            app.query_one("#detpane-review").styles.height
            == app.query_one("#detpane-mine").styles.height
        )

    run(body)


def test_detail_auto_moves_the_pane_below_on_a_narrow_window(monkeypatch):
    monkeypatch.setattr(gm, "UI_DETAIL_POS", "auto")
    monkeypatch.setattr(gm, "UI_BELOW_UNDER", 160)
    monkeypatch.setattr(gm, "LAYOUT", {"detail_width": 40, "detail_height": 30})

    async def body(app, pilot):
        tbl, det = app.query_one("#tbl-mine"), app.query_one("#detpane-mine")
        assert det.region.x > tbl.region.x  # 200 columns: side by side
        assert det.styles.width.value == 40
        await pilot.resize_terminal(120, 50)
        await pilot.pause()
        assert det.region.y > tbl.region.y and det.region.x == tbl.region.x
        assert det.styles.height.value == 30 and det.size.width == tbl.size.width
        await pilot.resize_terminal(200, 50)
        await pilot.pause()
        assert det.region.x > tbl.region.x and det.styles.width.value == 40

    run(body)


def test_toggling_the_detail_pane_gives_the_list_the_whole_row_on_every_tab(monkeypatch):
    monkeypatch.setattr(gm, "LAYOUT", {})
    saved = []
    monkeypatch.setattr(gm, "save_layout", lambda: saved.append(dict(gm.LAYOUT)))

    async def body(app, pilot):
        tbl = app.query_one("#tbl-mine")
        narrow = tbl.size.width
        await pilot.press("I")
        await pilot.pause()
        for vid in ("mine", "review"):  # one state for every tab, not just this one
            assert not app.query_one(f"#detpane-{vid}").display
            assert not app.query_one(f"#split-{vid}").display
        assert tbl.size.width > narrow
        assert gm.LAYOUT["detail_hidden"] and saved[-1] == gm.LAYOUT  # remembered
        await pilot.press("I")
        await pilot.pause()
        assert app.query_one("#detpane-mine").display and app.query_one("#split-mine").display
        assert tbl.size.width == narrow
        assert "detail_hidden" not in gm.LAYOUT and saved[-1] == gm.LAYOUT

    run(body)


def test_hiding_the_detail_pane_takes_the_keyboard_back_from_it(monkeypatch):
    monkeypatch.setattr(gm, "LAYOUT", {})
    monkeypatch.setattr(gm, "save_layout", lambda: None)

    async def body(app, pilot):
        app.query_one("#det-mine").focus()
        await pilot.pause()
        await pilot.press("I")
        await pilot.pause()
        assert app.focused is app.query_one("#tbl-mine")

    run(body)


def test_a_hidden_detail_pane_stays_hidden_after_a_restart(monkeypatch):
    monkeypatch.setattr(gm, "LAYOUT", {"detail_hidden": 1})

    async def body(app, pilot):
        assert not app.query_one("#detpane-mine").display
        assert app.query_one("#tbl-mine").size.width == app.query_one("#tbl-mine").parent.size.width

    run(body)


def test_a_hidden_detail_pane_also_frees_the_row_when_stacked_below(monkeypatch):
    monkeypatch.setattr(gm, "UI_DETAIL_POS", "below")
    monkeypatch.setattr(gm, "LAYOUT", {"detail_hidden": 1})

    async def body(app, pilot):
        tbl = app.query_one("#tbl-mine")
        assert not app.query_one("#detpane-mine").display
        assert not app.query_one("#split-mine").display
        assert tbl.size.height == tbl.parent.size.height

    run(body)


def test_diff_view_has_a_handle_on_both_sides_of_the_diff(monkeypatch):
    # files | diff | comments — dragging either handle resizes the list it touches, in
    # cells (the unit diff_files_width / diff_comments_width use)
    monkeypatch.setattr(gm, "LAYOUT", {})
    monkeypatch.setattr(gm, "save_layout", lambda: None)

    async def body(app, pilot):
        await open_change(app, pilot)
        scr = app.screen
        files, comments = scr.query_one("#files"), scr.query_one("#comments")
        left = scr.query_one("#split-files", gm.Splitter)
        right = scr.query_one("#split-comments", gm.Splitter)
        assert [s.id for s in scr.query(gm.Splitter)] == ["split-files", "split-comments"]

        _drag(left, 15)  # drag right: the file list gets wider
        await pilot.pause()
        assert files.size.width == gm.UI_FILES_W + 15
        assert gm.LAYOUT["diff_files_width"] == gm.UI_FILES_W + 15

        _drag(right, 10)  # drag right: the comment list shrinks
        await pilot.pause()
        assert comments.size.width == gm.UI_COMMENTS_W - 10
        assert gm.LAYOUT["diff_comments_width"] == gm.UI_COMMENTS_W - 10

    run(body)


def test_a_pane_cannot_be_dragged_away(monkeypatch):
    # both ends are clamped: a pane you can't see again is a pane you can't drag back,
    # and squashing the diff to nothing is just as bad
    monkeypatch.setattr(gm, "LAYOUT", {})
    monkeypatch.setattr(gm, "save_layout", lambda: None)

    async def body(app, pilot):
        await open_change(app, pilot)
        left = app.screen.query_one("#split-files", gm.Splitter)
        _drag(left, -500)
        await pilot.pause()
        assert app.screen.query_one("#files").size.width == gm.Splitter.MIN_W
        _drag(left, 500)
        await pilot.pause()
        row = app.screen.query_one("#files").parent.size.width
        assert app.screen.query_one("#files").size.width == row - gm.Splitter.KEEP

    run(body)


# ------------------------------------------------------- rolled-up notifications
def _pending(kind, nums, urgency="normal"):
    return [(kind, f"New {kind}", f"#{n} body", urgency, n, f"#{n} subject") for n in nums]


def _sent(monkeypatch):
    out = []
    monkeypatch.setattr(
        gm,
        "desktop_notify",
        lambda title, body="", urgency="normal", num=None: out.append((title, body, urgency, num)),
    )
    return out


def test_few_notifications_stay_one_per_change(monkeypatch):
    # the common case must not change: two new reviews are still two banners, each
    # clickable straight to its change
    out = _sent(monkeypatch)
    monkeypatch.setattr(gm, "NOTIFY_BULK", 3)
    gm.GmineApp._send_rollups(_pending("review", [1, 2]))
    assert [o[0] for o in out] == ["New review", "New review"]
    assert [o[3] for o in out] == [1, 2]


def test_notifications_roll_up_per_kind(monkeypatch):
    # at the threshold one kind collapses into one notification — and only that kind
    out = _sent(monkeypatch)
    monkeypatch.setattr(gm, "NOTIFY_BULK", 3)
    gm.GmineApp._send_rollups(_pending("review", [1, 2, 3]) + _pending("cc", [4]))
    assert [o[0] for o in out] == ["3 new reviews", "New cc"]
    assert out[0][1] == "#1 subject\n#2 subject\n#3 subject"
    assert out[0][3] == 1  # clicking a rollup opens the change it lists first
    assert out[1][3] == 4  # the lone CC keeps its change


def test_a_rollup_stays_as_loud_as_its_loudest_member(monkeypatch):
    # a CI failure must not be muted by arriving in company
    out = _sent(monkeypatch)
    monkeypatch.setattr(gm, "NOTIFY_BULK", 2)
    gm.GmineApp._send_rollups(_pending("ci-fail", [1], "critical") + _pending("ci-fail", [2]))
    assert out == [("2 CI failures ✗", "#1 subject\n#2 subject", "critical", 1)]


def test_a_long_rollup_says_how_much_it_hides(monkeypatch):
    out = _sent(monkeypatch)
    monkeypatch.setattr(gm, "NOTIFY_BULK", 3)
    monkeypatch.setattr(gm, "NOTIFY_BULK_LINES", 2)
    gm.GmineApp._send_rollups(_pending("review", [1, 2, 3, 4, 5]))
    assert out[0][0] == "5 new reviews"
    assert out[0][1] == "#1 subject\n#2 subject\n…and 3 more"


def test_the_rollup_can_be_switched_off(monkeypatch):
    out = _sent(monkeypatch)
    monkeypatch.setattr(gm, "NOTIFY_BULK", 0)
    gm.GmineApp._send_rollups(_pending("review", [1, 2, 3, 4]))
    assert len(out) == 4 and all(o[3] is not None for o in out)


def test_diff_view_y_copies_links_hash_and_file_path():
    # `y` offers the same clipboard menu as the list view (commit hash, Gerrit/Jira/CI
    # links) plus the path of the file currently selected in the diff's file list.
    def body(app, pilot):
        async def inner(app, pilot):
            scr = await open_change(app, pilot)
            assert type(scr).__name__ == "DiffScreen"
            files = app.screen.query_one("#files", gm.ListView)
            files.focus()
            target = next(i for i, f in enumerate(scr.files) if f != "/COMMIT_MSG")
            files.index = target
            for _ in range(4):
                await pilot.pause()
            await pilot.press("y")
            for _ in range(4):
                await pilot.pause()
            assert type(app.screen).__name__ == "CopyScreen"
            vals = [v for _, v in app.screen.options]
            assert vals[0] == scr.files[target]  # file path comes first
            assert gm.gerrit_url(scr.num) in vals
            rev = scr.change.get("currentPatchSet", {}).get("revision")
            assert rev is None or rev in vals

        return inner(app, pilot)

    run(body)


def test_diff_view_copy_menu_skips_commit_message_path():
    # /COMMIT_MSG is a Gerrit magic path, not a file in the tree — no "File path" entry
    scr = gm.DiffScreen.__new__(gm.DiffScreen)
    scr.change = {
        "number": 138557,
        "currentPatchSet": {"revision": "deadbeef"},
        "commitMessage": "fix thing\n\nChange-Id: I1",
    }
    scr.cur_file = "/COMMIT_MSG"
    pushed: list = []
    scr_app = type("A", (), {"push_screen": lambda self, s, cb=None: pushed.append(s)})()
    try:
        gm.DiffScreen.app = property(lambda self: scr_app)
        gm.DiffScreen.action_copy_menu(scr)
    finally:
        del gm.DiffScreen.app
    assert [v for _, v in pushed[0].options] == ["deadbeef", gm.gerrit_url(138557)]


def test_notif_rolls_three_new_reviews_into_one(monkeypatch):
    # notify_bulk_window = 0: the per-reload path, three arriving in one tick
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 0.0)

    async def body(app, pilot):
        fired = []
        orig = gm.desktop_notify
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a)
            app._unres = {"mine": {}, "review": {}, "cc": {}}
            await app._check_notifications({"mine": [], "review": [], "cc": []})
            rows = [
                {"number": n, "subject": f"s{n}", "currentPatchSet": {"number": 1}}
                for n in (501, 502, 503)
            ]
            app._unres = {
                "mine": {},
                "cc": {},
                "review": {n: {"unres": 0} for n in (501, 502, 503)},
            }
            await app._check_notifications({"mine": [], "review": rows, "cc": []})
            assert len(fired) == 1, fired
            title, body, _urgency, num = fired[0]
            assert title == "3 new reviews", fired
            # body lists them in change order, and the click opens the one it lists
            # first — a raw set difference made "first" arbitrary and the two disagreed
            assert [ln.split()[0] for ln in body.splitlines()] == ["#501", "#502", "#503"]
            assert num == 501, fired
        finally:
            gm.desktop_notify = orig

    run(body)


async def _review_tick(app, nums):
    app._unres = {"mine": {}, "cc": {}, "review": {n: {"unres": 0} for n in nums}}
    await app._check_notifications(
        {
            "mine": [],
            "cc": [],
            "review": [
                {"number": n, "subject": f"s{n}", "currentPatchSet": {"number": 1}} for n in nums
            ],
        }
    )


def test_notif_window_rolls_reviews_up_across_reloads(monkeypatch):
    # the reported bug: three reviews arriving one per 60s reload gave three banners,
    # because the rollup could only ever group what a single tick brought
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 150.0)

    async def body(app, pilot):
        fired = []
        orig, clock = gm.desktop_notify, [1000.0]
        monkeypatch.setattr(gm.time, "time", lambda: clock[0])
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a)
            await _review_tick(app, [])  # baseline
            for t, nums in ((1000.0, [501]), (1060.0, [501, 502]), (1120.0, [501, 502, 503])):
                clock[0] = t
                await _review_tick(app, nums)
                assert fired == [], f"sent at t={t}: {fired}"  # still gathering
            clock[0] = 1180.0  # first reload past the window
            await _review_tick(app, [501, 502, 503])
            assert len(fired) == 1, fired
            assert fired[0][0] == "3 new reviews"
            assert [ln.split()[0] for ln in fired[0][1].splitlines()] == ["#501", "#502", "#503"]
            assert fired[0][3] == 501  # click opens the first listed
            assert app._notif_buf == []  # nothing left held
        finally:
            gm.desktop_notify = orig

    run(body)


def test_notif_window_never_delays_a_critical_event(monkeypatch):
    # a CI failure or an attention flag is the thing worth interrupting for — it must
    # not sit in the buffer waiting for company
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 150.0)
    out = _sent(monkeypatch)
    app = gm.GmineApp()
    app._notif_buf = []
    app._flush_notifications(_pending("review", [1]) + _pending("ci-fail", [9], "critical"))
    assert [o[0] for o in out] == ["New ci-fail"], out  # review held, CI failure sent
    assert [p[4] for _t, p in app._notif_buf] == [1]


def test_notif_window_times_each_kind_from_its_own_oldest(monkeypatch):
    # a quiet kind must not be dragged out by a busy one, nor flushed early by it
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 100.0)
    out = _sent(monkeypatch)
    clock = [0.0]
    monkeypatch.setattr(gm.time, "time", lambda: clock[0])
    app = gm.GmineApp()
    app._notif_buf = []
    app._flush_notifications(_pending("review", [1]))
    clock[0] = 90.0
    app._flush_notifications(_pending("cc", [2]))
    assert out == []
    clock[0] = 110.0  # review is 110s old, the cc only 20s
    app._flush_notifications([])
    assert [o[0] for o in out] == ["New review"], out
    assert [p[4] for _t, p in app._notif_buf] == [2]


# ------------------------------------------------- armed watches / event log / do-not-notify
def _snap(**kw):
    """A notification snapshot with every key present, so watch_fires can be driven
    without standing up an app or a Gerrit."""
    base = {"ci": {}, "state": {}, "votes": {}, "ps": {}, "unres": {}, "reply": {}, "status": {}}
    base.update(kw)
    return base


def test_watch_fires_only_for_the_job_it_was_armed_on():
    w = {"num": 1, "kind": "job", "param": "test-gerrit"}
    prev = _snap(ci={1: {"test-gerrit": "run", "test-unit": "run"}})
    # a different job finishing is not the question that was asked
    cur = _snap(ci={1: {"test-gerrit": "run", "test-unit": "ok"}})
    assert gm.watch_fires(w, cur, prev) == ""
    cur = _snap(ci={1: {"test-gerrit": "ok", "test-unit": "ok"}})
    assert "test-gerrit" in gm.watch_fires(w, cur, prev)


def test_watch_on_any_job_takes_the_first_one_to_finish():
    w = {"num": 1, "kind": "job", "param": ""}
    prev = _snap(ci={1: {"a": "run", "b": "run"}})
    assert "b" in gm.watch_fires(w, _snap(ci={1: {"a": "run", "b": "fail"}}), prev)


def test_ci_all_watch_waits_for_the_last_job():
    w = {"num": 1, "kind": "ci-all", "param": ""}
    prev = _snap(ci={1: {"a": "run", "b": "run"}})
    assert gm.watch_fires(w, _snap(ci={1: {"a": "ok", "b": "run"}}), prev) == ""
    assert gm.watch_fires(w, _snap(ci={1: {"a": "ok", "b": "ok"}}), prev) == "all CI done ✓"
    out = gm.watch_fires(w, _snap(ci={1: {"a": "ok", "b": "fail"}}), prev)
    assert "1 failed" in out


def test_state_watches_are_edge_triggered_not_level_triggered():
    # the bug this guards: arming "becomes submittable" on an already-submittable
    # change would otherwise fire on the very next reload, forever
    ready = {"num": 1, "kind": "ready", "param": ""}
    assert gm.watch_fires(ready, _snap(state={1: "ready"}), _snap(state={1: "ready"})) == ""
    assert gm.watch_fires(ready, _snap(state={1: "ready"}), _snap(state={1: ""})) == "submittable ✓"

    wip = {"num": 1, "kind": "wip", "param": ""}
    assert gm.watch_fires(wip, _snap(state={1: "WIP"}), _snap(state={1: "WIP"})) == ""
    assert "left WIP" in gm.watch_fires(wip, _snap(state={1: ""}), _snap(state={1: "WIP"}))


def test_vote_watch_respects_the_sign_it_was_armed_with():
    prev = _snap(votes={1: {"Code-Review": 0}})
    neg = {"num": 1, "kind": "vote", "param": "Code-Review:neg"}
    pos = {"num": 1, "kind": "vote", "param": "Code-Review:pos"}
    assert gm.watch_fires(neg, _snap(votes={1: {"Code-Review": 2}}), prev) == ""
    assert gm.watch_fires(neg, _snap(votes={1: {"Code-Review": -1}}), prev) == "Code-Review -1"
    assert gm.watch_fires(pos, _snap(votes={1: {"Code-Review": 1}}), prev) == ""
    assert gm.watch_fires(pos, _snap(votes={1: {"Code-Review": 2}}), prev) == "Code-Review +2"


def test_merged_watch_reads_the_closed_probe():
    w = {"num": 1, "kind": "merged", "param": ""}
    assert gm.watch_fires(w, _snap(status={1: "MERGED"}), _snap()) == "merged ✓"
    assert gm.watch_fires(w, _snap(status={1: "MERGED"}), _snap(status={1: "MERGED"})) == ""


async def _mine_tick(app, pairs, unres=None):
    """One reload of the Mine tab: [(number, patchset), ...]."""
    rows = [{"number": n, "subject": f"s{n}", "currentPatchSet": {"number": ps}} for n, ps in pairs]
    app._unres = {
        "mine": {n: dict((unres or {}).get(n, {"unres": 0})) for n, _ in pairs},
        "review": {},
        "cc": {},
    }
    await app._check_notifications({"mine": rows, "review": [], "cc": []})


def _watch_state():
    """Reset every piece of watch/log/DND state a test might have dirtied."""
    gm.WATCHES[:] = []
    gm.EVENT_LOG.clear()
    gm.refresh_alerts()
    gm.DND_UNTIL = None


def test_a_closed_change_takes_its_rocket_events_off_the_badge(monkeypatch):
    # a merged change has no row left to open, so its unread 🚀 kept the badge up
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 0.0)

    async def body(app, pilot):
        await app.workers.wait_for_complete()
        app._notif_prev = None
        orig = gm.desktop_notify
        _watch_state()

        async def closed(nums):
            return {n: {"status": "MERGED", "subject": f"s{n}"} for n in nums if n == 702}

        try:
            gm.desktop_notify = lambda *a, **k: None
            app._resolve_closed = closed
            await _mine_tick(app, [(702, 1), (703, 1)])
            gm.log_event("auto", "🚀 #702 submitted", num=702, prio=True)
            gm.log_event("watch", "⏰ merged", num=702, prio=True)  # asked for by name
            gm.log_event("auto", "🚀 #703 goes in on the next reload", num=703, prio=True)
            assert gm.alerts() == {702, 703}
            await _mine_tick(app, [(703, 1)])  # 702 left the tab: it merged
            prio = [e for e in gm.EVENT_LOG if e["prio"]]  # the reload logs its own too
            assert [(e["num"], e["seen"]) for e in prio] == [
                (702, True),
                (702, False),
                (703, False),
            ]
            assert gm.alerts() == {702, 703}  # the watch still counts, 703 is open
            gm.ack_alerts(702)
            assert gm.alerts() == {703}
        finally:
            gm.desktop_notify = orig
            _watch_state()

    run(body)


def test_an_armed_watch_fires_once_and_then_disarms_itself(monkeypatch):
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 0.0)

    async def body(app, pilot):
        # Let the app's OWN startup reload finish first: it calls
        # _check_notifications from the worker thread, and a call landing between
        # this test's two ticks replaces _notif_prev — the baseline the watch is
        # diffed against — so the watch silently never fires.
        await app.workers.wait_for_complete()
        app._notif_prev = None  # and start from a baseline we control
        fired = []
        orig = gm.desktop_notify
        _watch_state()
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a)
            await _mine_tick(app, [(700, 1)])  # baseline: nothing fires
            gm.arm_watch(700, "ps", "", "s700")
            await _mine_tick(app, [(700, 2)])  # the patchset it waited for
            assert len(fired) == 1, fired
            title, text, urgency, num = fired[0]
            assert title == "⏰ new patchset" and num == 700, fired
            assert "PS2" in text, fired
            # armed watches are the loud tier: critical, so the banner actually pins
            assert urgency == "critical", fired
            assert gm.WATCHES == []  # one-shot
            await _mine_tick(app, [(700, 3)])  # and never again
            assert len(fired) == 1, fired
        finally:
            gm.desktop_notify = orig
            _watch_state()

    run(body)


def test_an_armed_watch_fires_through_a_snooze_and_through_do_not_notify(monkeypatch):
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 0.0)

    async def body(app, pilot):
        # Let the app's OWN startup reload finish first: it calls
        # _check_notifications from the worker thread, and a call landing between
        # this test's two ticks replaces _notif_prev — the baseline the watch is
        # diffed against — so the watch silently never fires.
        await app.workers.wait_for_complete()
        app._notif_prev = None  # and start from a baseline we control
        fired = []
        orig = gm.desktop_notify
        _watch_state()
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a)
            gm.TRIAGE["snoozed"]["701"] = "ps:1"
            gm.DND_UNTIL = 0  # muted until re-enabled
            await _mine_tick(app, [(701, 1)])
            gm.arm_watch(701, "ps", "", "s701")
            await _mine_tick(app, [(701, 2)])
            # snoozed AND do-not-notify, and it still gets through: you asked for it
            assert len(fired) == 1, fired
            assert fired[0][0] == "⏰ new patchset", fired
        finally:
            gm.desktop_notify = orig
            gm.TRIAGE["snoozed"].pop("701", None)
            _watch_state()

    run(body)


def test_a_snoozed_change_makes_no_ambient_noise(monkeypatch):
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 0.0)

    async def body(app, pilot):
        # Let the app's OWN startup reload finish first: it calls
        # _check_notifications from the worker thread, and a call landing between
        # this test's two ticks replaces _notif_prev — the baseline the watch is
        # diffed against — so the watch silently never fires.
        await app.workers.wait_for_complete()
        app._notif_prev = None  # and start from a baseline we control
        fired = []
        orig = gm.desktop_notify
        _watch_state()
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a)
            gm.TRIAGE["snoozed"]["801"] = "ps:1"
            await _review_tick(app, [])
            await _review_tick(app, [801, 802])
            # 801 is snoozed: its row is hidden, so its banner is too. 802 still lands.
            assert len(fired) == 1, fired
            assert fired[0][3] == 802, fired
        finally:
            gm.desktop_notify = orig
            gm.TRIAGE["snoozed"].pop("801", None)
            _watch_state()

    run(body)


def test_do_not_notify_holds_ambient_events_and_releases_one_catch_up(monkeypatch):
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 0.0)

    async def body(app, pilot):
        # Let the app's OWN startup reload finish first: it calls
        # _check_notifications from the worker thread, and a call landing between
        # this test's two ticks replaces _notif_prev — the baseline the watch is
        # diffed against — so the watch silently never fires.
        await app.workers.wait_for_complete()
        app._notif_prev = None  # and start from a baseline we control
        fired = []
        orig = gm.desktop_notify
        _watch_state()
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a)
            gm.DND_UNTIL = 0
            await _review_tick(app, [])
            await _review_tick(app, [901, 902])
            assert fired == [], fired  # nothing reaches the desktop
            assert len(app._dnd_held) == 2  # ...but nothing is lost either
            gm.DND_UNTIL = None
            app._send_catchup()
            assert len(fired) == 1, fired
            title, text, _urgency, num = fired[0]
            assert "while you were quiet" in title, fired
            assert "2 new reviews" in text, fired
            assert num == "log", fired  # the click opens the event log
            assert app._dnd_held == []
        finally:
            gm.desktop_notify = orig
            _watch_state()

    run(body)


def test_ci_recovered_closes_the_loop_a_ci_failure_opened(monkeypatch):
    monkeypatch.setattr(gm, "NOTIFY_BULK_WINDOW", 0.0)
    state = {"job": "run"}
    monkeypatch.setattr(gm, "ci_jobs", lambda ch: {"test-gerrit": {"state": state["job"]}})

    async def body(app, pilot):
        # Let the app's OWN startup reload finish first: it calls
        # _check_notifications from the worker thread, and a call landing between
        # this test's two ticks replaces _notif_prev — the baseline the watch is
        # diffed against — so the watch silently never fires.
        await app.workers.wait_for_complete()
        app._notif_prev = None  # and start from a baseline we control
        fired = []
        orig = gm.desktop_notify
        _watch_state()
        try:
            gm.desktop_notify = lambda *a, **k: fired.append(a)
            await _mine_tick(app, [(950, 1)])  # baseline, job running
            state["job"] = "fail"
            await _mine_tick(app, [(950, 1)])
            assert [f[0] for f in fired] == ["CI failed ✗"], fired
            state["job"] = "ok"
            await _mine_tick(app, [(950, 1)])
            # test-done only ever watched run->ok, so a retrigger that went green after
            # a red run told you nothing at all
            assert [f[0] for f in fired] == ["CI failed ✗", "CI recovered ✓"], fired
        finally:
            gm.desktop_notify = orig
            _watch_state()

    run(body)


def test_desktop_notify_honours_the_events_own_urgency(monkeypatch):
    # it used to accept `urgency` and hand notify-send the global default instead, so
    # "critical" only ever changed the *timing* — the banner still faded like any other
    sent = []
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(gm, "NOTIFY", True)
    monkeypatch.setattr(gm, "NOTIFY_URGENCY", "normal")
    monkeypatch.setattr(gm.subprocess, "Popen", lambda *a, **k: sent.append(a[0][2]))
    gm.desktop_notify("CI failed", "x", "critical", 42)
    gm.desktop_notify("New CC", "x", "normal", 43)
    assert "-u critical" in sent[0], sent[0]
    assert "-u normal" in sent[1], sent[1]
    # ...and a config that asks for critical is still the floor, never lowered
    monkeypatch.setattr(gm, "NOTIFY_URGENCY", "critical")
    gm.desktop_notify("New CC", "x", "normal", 44)
    assert "-u critical" in sent[2], sent[2]


def test_the_event_log_keeps_the_news_a_banner_would_have_lost():
    _watch_state()
    try:
        gm.log_event("comments", "New comments 💬", "#1 x", num=1)
        gm.log_event("watch", "⏰ test-gerrit finishes", "#2 done", num=2, prio=True)
        assert len(gm.EVENT_LOG) == 2
        # only an armed watch marks a row — ambient events are logged, not shouted
        assert gm.alerts() == {2}
        gm.ack_alerts(2)
        assert gm.alerts() == set()
    finally:
        _watch_state()


def test_arming_the_same_watch_twice_is_refused_and_disarm_clears_the_change():
    _watch_state()
    try:
        assert gm.arm_watch(5, "job", "test-gerrit", "s5") is True
        assert gm.arm_watch(5, "job", "test-gerrit", "s5") is False
        assert gm.arm_watch(5, "job", "test-unit", "s5") is True
        assert gm.watched_nums() == {5}
        assert gm.disarm_watches(5) == 2
        assert gm.WATCHES == []
    finally:
        _watch_state()


def test_N_is_bound_to_the_watch_picker():
    assert any(b.key == "N" and b.action == "arm_watch" for b in gm.GmineApp.BINDINGS), [
        b.key for b in gm.GmineApp.BINDINGS
    ]


def test_the_watch_picker_offers_every_armable_event():
    # Driven through the action rather than pilot.press("N"): the keypress has to reach
    # the app through a table that may still be rebuilding, which made this flake under
    # a loaded `-n auto` while passing serially. The binding is asserted above; what is
    # worth testing here is the menu the action builds.
    def body(app, pilot):
        async def go():
            _watch_state()
            try:
                assert await wait_until(pilot, lambda: app._targets())
                app.action_arm_watch()
                assert await wait_until(pilot, lambda: isinstance(app.screen, gm.PickScreen))
                labels = [lbl for lbl, _ in app.screen.options]
                assert any("CI job finished" in x for x in labels), labels
                assert any("becomes submittable" in x for x in labels), labels
                assert any("a vote lands" in x for x in labels), labels
            finally:
                _watch_state()

        return go()

    run(body)


def test_N_on_a_change_with_a_fired_watch_acknowledges_it_instead_of_opening_the_picker():
    def body(app, pilot):
        async def go():
            _watch_state()
            try:
                assert await wait_until(pilot, lambda: app._targets())
                num = app._targets()[0]
                gm.log_event("watch", "⏰ all CI jobs done", num=num, prio=True)
                assert num in gm.alerts()
                app.action_arm_watch()
                await pilot.pause()
                assert num not in gm.alerts()
                assert not isinstance(app.screen, gm.PickScreen)
            finally:
                _watch_state()

        return go()

    run(body)


def test_the_event_list_shows_armed_watches_above_the_history():
    # the report this fixes: "I see the clock with 1 but no change is visible" — a watch
    # only draws its ⏰ on a row that is on screen, so one on another tab, a snoozed row
    # or a closed change left the footer's count with nowhere to lead.
    _watch_state()
    try:
        gm.arm_watch(155495, "wip", "", 'Revert "Revert submission 155139"')
        gm.arm_watch(140000, "job", "test-gerrit", "another change")
        gm.log_event("ci-fail", "CI failed ✗", "#99 boom", num=99)
        rows = gm.EventLogScreen.rows()
        assert [k for k, _ in rows] == ["watch", "watch", "event"], rows
        lines = [gm.EventLogScreen._line(k, r).plain for k, r in rows]
        assert any("#155495" in x and "leaves WIP" in x for x in lines), lines
        assert any("test-gerrit finishes" in x for x in lines), lines
        assert any("CI failed" in x for x in lines), lines
    finally:
        _watch_state()


def test_the_event_list_handles_being_empty():
    _watch_state()
    assert gm.EventLogScreen.rows() == []
    assert len(gm.EventLogScreen._items()) == 1  # the hint, not a crash


def test_d_in_the_event_list_disarms_a_watch_and_drops_an_event():
    def body(app, pilot):
        async def go():
            _watch_state()
            try:
                gm.arm_watch(155495, "wip", "", "some change")
                gm.log_event("watch", "⏰ fired", "#99 x", num=99, prio=True)
                assert gm.alerts() == {99}
                app.action_event_log()
                # the screen is current before its widgets mount, so wait for the list
                assert await wait_until(
                    pilot,
                    lambda: (
                        isinstance(app.screen, gm.EventLogScreen) and app.screen.query("#evlist")
                    ),
                )
                screen = app.screen
                # opening the list acknowledges the fired ones: the ▌ markers clear
                assert gm.alerts() == set()
                screen.query_one("#evlist", gm.ListView).index = 0
                await pilot.pause()
                screen.action_delete()  # row 0 is the armed watch
                assert gm.WATCHES == [], gm.WATCHES
                assert len(gm.EVENT_LOG) == 1  # the event is untouched
                screen.query_one("#evlist", gm.ListView).index = 0
                await pilot.pause()
                screen.action_delete()  # now row 0 is the event
                assert len(gm.EVENT_LOG) == 0
            finally:
                _watch_state()

        return go()

    run(body)


def test_clearing_the_history_leaves_armed_watches_alone():
    def body(app, pilot):
        async def go():
            _watch_state()
            try:
                gm.arm_watch(155495, "wip", "", "some change")
                gm.log_event("ci-fail", "CI failed ✗", "#99 boom", num=99)
                app.action_event_log()
                assert await wait_until(
                    pilot,
                    lambda: (
                        isinstance(app.screen, gm.EventLogScreen) and app.screen.query("#evlist")
                    ),
                )
                app.screen.action_clear_history()
                assert len(gm.EVENT_LOG) == 0
                assert len(gm.WATCHES) == 1, gm.WATCHES  # deliberate, so not swept up
            finally:
                _watch_state()

        return go()

    run(body)


def test_arming_an_event_that_cannot_fire_yet_says_so():
    # "leaves WIP" is edge-triggered: armed on a change that is not WIP it waits forever,
    # which is indistinguishable from a watch that is simply quiet.
    def body(app, pilot):
        async def go():
            _watch_state()
            said = []
            try:
                app._unres = {"mine": {42: {"state": ""}, 43: {"state": "WIP"}}}
                monkey = lambda msg, **k: said.append((msg, k.get("severity")))
                app.notify = monkey
                app._reapply_current = lambda: None
                app._clear_sel = lambda: None
                app._arm(42, "wip", "", "not wip")
                assert said[-1][1] == "warning", said
                assert "not WIP right now" in said[-1][0], said
                app._arm(43, "wip", "", "is wip")
                assert said[-1][1] is None, said  # this one can actually fire
            finally:
                _watch_state()

        return go()

    run(body)


def test_the_event_list_does_not_print_the_icon_twice():
    # the titles are written for a desktop banner, which has no icon column, so they
    # carry their own glyph — "CI failed ✗", "⏰ test-gerrit finishes". The list has an
    # icon column of its own and was rendering "✗ CI failed ✗" / "⏰ ⏰ test-gerrit …".
    _watch_state()
    try:
        gm.log_event("ci-fail", "CI failed ✗", "#1 x", num=1)
        gm.log_event("watch", "⏰ test-gerrit finishes", "#2 ✓ passed", num=2, prio=True)
        lines = [gm.EventLogScreen._line(k, r).plain for k, r in gm.EventLogScreen.rows()]
        assert not any(x.count("✗") > 1 or x.count("⏰") > 1 for x in lines), lines
        assert any("✗ CI failed" in x for x in lines), lines
        assert any("⏰ test-gerrit finishes" in x for x in lines), lines
    finally:
        _watch_state()


def test_install_url_handler_survives_a_system_without_desktop_tools(tmp_path, monkeypatch, capsys):
    # xdg-utils / desktop-file-utils are optional: a minimal box or container lacks them
    def missing(argv, **kw):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(gm.subprocess, "run", missing)
    gm.install_url_handler()
    assert "xdg-settings failed or is missing" in capsys.readouterr().out
    gm.uninstall_url_handler()


@pytest.mark.parametrize(
    "argv",
    [
        ["--instal-desktop"],  # a typo must not silently start the TUI
        ["--list-apps", "--net-stats"],  # two actions: the second would be dropped
        ["--autostart"],  # a modifier without --install-desktop
        ["--force"],
        ["--install-cdp-profile", "chrome-cdp"],  # relative: would land under the cwd
        ["--window", "--net-stats"],
    ],
)
def test_the_command_line_rejects(argv):
    with pytest.raises(SystemExit) as exc:
        gm.parse_args(argv)
    assert exc.value.code == 2


@pytest.mark.parametrize(
    ("argv", "option", "value"),
    [
        (["--install-cdp-launcher"], "install_cdp_launcher", 9222),
        (["--install-cdp-launcher", "9333"], "install_cdp_launcher", 9333),
        (["--install-cdp-profile"], "install_cdp_profile", "~/.config/google-chrome-cdp"),
        (["--install-cdp-profile", "~/cdp"], "install_cdp_profile", "~/cdp"),
        (["--install-cdp-profile", "/tmp/cdp"], "install_cdp_profile", "/tmp/cdp"),
        (["--install-desktop", "--autostart"], "autostart", True),
        (["--install-desktop", "--autostart"], "force", False),
    ],
)
def test_the_command_line_keeps_its_options(argv, option, value):
    assert getattr(gm.parse_args(argv), option) == value


def test_a_setup_option_runs_and_exits_without_the_tui(monkeypatch, capsys):
    monkeypatch.setattr(gm.sys, "argv", ["gmine", "--config-sample"])

    async def found(*_args):  # not this machine's checkout
        return _TEST_REMOTE

    monkeypatch.setattr(gm, "find_remote", found)
    monkeypatch.setattr(gm, "run_app", lambda *a: pytest.fail("the TUI started"))
    with pytest.raises(SystemExit):
        gm.main()
    assert capsys.readouterr().out == gm.CONFIG_SAMPLE


class _FakeJira:
    """What gmine asks of cmk_dev_lib.jira.JiraClient, recorded."""

    def __init__(self, token=None, missing=False):
        self.token, self.missing, self.moves = token, missing, []

    async def status(self, key):
        from cmk_dev_lib.jira.client import IssueStatus

        return IssueStatus("In Progress", f"summary of {key}", "logan.connolly")

    async def transition_to(self, key, status, *, comment="", resolution=""):
        if self.missing:
            raise LookupError(f"{key}: no transition to '{status}'")
        self.moves.append((key, status, comment, resolution))


def _net_with(monkeypatch, jira):
    net = gm.Net(_TEST_REMOTE)
    net._jira = jira
    monkeypatch.setattr(gm, "NET", net)
    return net


def test_jira_status_is_one_client_call(monkeypatch):
    _net_with(monkeypatch, _FakeJira())
    assert asyncio.run(gm.jira_status("CMK-1")) == (
        "In Progress",
        "summary of CMK-1",
        "logan.connolly",
    )


def test_jira_moves_go_to_the_close_status_unless_told_otherwise(monkeypatch):
    jira = _FakeJira()
    _net_with(monkeypatch, jira)
    asyncio.run(gm.jira_transition_issue("CMK-1", "Submitted", resolution="Fixed"))
    asyncio.run(gm.jira_transition_issue("CMK-2", "", status="In Acceptance"))  # not resolved by it
    assert jira.moves == [
        ("CMK-1", gm.JIRA_CLOSE_STATUS, "Submitted", "Fixed"),
        ("CMK-2", "In Acceptance", "", ""),
    ]
    _net_with(monkeypatch, _FakeJira(missing=True))
    with pytest.raises(RuntimeError, match="no transition to 'In Acceptance'"):
        asyncio.run(gm.jira_transition_issue("CMK-3", "", status="In Acceptance"))


class _WorkflowJira(_FakeJira):
    """A ticket on hold, in Checkmk's workflow: no edge from On Hold to In Acceptance."""

    EDGES = {("On Hold", "In Progress"), ("In Progress", "In Acceptance")}

    def __init__(self, at="On Hold"):
        super().__init__()
        self.at = at

    async def transition_to(self, key, status, *, comment="", resolution=""):
        if (self.at, status) not in self.EDGES:
            raise LookupError(f"{key}: no transition to '{status}'")
        self.at = status
        self.moves.append((key, status, comment, resolution))


def test_an_on_hold_ticket_reaches_in_acceptance_through_in_progress(monkeypatch):
    jira = _WorkflowJira()
    _net_with(monkeypatch, jira)
    asyncio.run(gm.jira_transition_issue("CMK-1", "ping", "In Acceptance", via="In Progress"))
    # the detour carries no comment: the reporter is pinged once, by the real move
    assert jira.moves == [
        ("CMK-1", "In Progress", "", ""),
        ("CMK-1", "In Acceptance", "ping", ""),
    ]


def test_a_ticket_already_in_progress_takes_no_detour(monkeypatch):
    jira = _WorkflowJira(at="In Progress")
    _net_with(monkeypatch, jira)
    asyncio.run(gm.jira_transition_issue("CMK-1", "ping", "In Acceptance", via="In Progress"))
    assert jira.moves == [("CMK-1", "In Acceptance", "ping", "")]


def test_a_detour_that_leads_nowhere_says_so(monkeypatch):
    _net_with(monkeypatch, _WorkflowJira(at="Open"))
    with pytest.raises(RuntimeError, match="'In Acceptance' or 'In Progress'"):
        asyncio.run(gm.jira_transition_issue("CMK-1", "", "In Acceptance", via="In Progress"))


def test_the_jira_token_is_looked_up_like_the_other_tools(monkeypatch):
    # cmk_dev_lib.jira knows the sources ($JIRA_PAT, jira_token_cmd, ~/.netrc, the keyring);
    # gmine only hands in its token command
    seen = []

    async def lookup(url, *, token_command):
        seen.append(token_command)
        return "the-token" if token_command else None

    class Client:
        def __init__(self, url, token):
            self.token = token

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

    monkeypatch.setattr(gm, "alookup_token", lookup)
    monkeypatch.setattr(gm, "JiraClient", Client)
    monkeypatch.setattr(gm, "JIRA_TOKEN_CMD", "pass jira")
    net = _net_with(monkeypatch, None)
    assert asyncio.run(net.jira()).token == "the-token"
    monkeypatch.setattr(gm, "JIRA_TOKEN_CMD", "")
    net = _net_with(monkeypatch, None)
    with pytest.raises(RuntimeError, match="no Jira token"):
        asyncio.run(net.jira())
    assert seen == ["pass jira", None]


def test_a_missing_jira_token_is_asked_for_in_the_tui(monkeypatch):
    # with the app's dialog plugged in, cmk_dev_lib.jira' aselect_token asks it (token only,
    # a PAT has no user) instead of the lookup giving up
    asked = []

    async def select(url, prompt, *, token_command):
        answer = await prompt("Jira", "hint", False)
        return answer[0][1]

    async def prompt(service, hint, store):
        asked.append(service)
        return ("", "typed-token"), False

    class Client:
        def __init__(self, url, token):
            self.token = token

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

    monkeypatch.setattr(gm, "aselect_token", select)
    monkeypatch.setattr(gm, "JiraClient", Client)
    net = _net_with(monkeypatch, None)
    net.prompt = prompt
    assert asyncio.run(net.jira()).token == "typed-token"
    assert asked == ["Jira"]


def test_connection_options_override_the_config(monkeypatch):
    monkeypatch.setattr(gm, "CFG", {"gerrit_host": "other.example.com"})
    monkeypatch.setattr(gm, "MERGE_BRANCHES", ["master", "2.5.0"])
    monkeypatch.setattr(gm, "NET", gm.Net(_TEST_REMOTE))
    args = gm.parse_args(
        ["--gerrit-url", "https://gerrit.example.com", "--project-name", "p", "--branch", "2.5.0",
         "--gerrit-username-var", "U", "--gerrit-api-token-var", "T"]
    )  # fmt: skip
    gm.apply_connection_args(args)
    assert (gm.remote().host, gm.remote().project) == ("gerrit.example.com", "p")
    assert gm.MERGE_BRANCHES == ["2.5.0", "master"]
    assert gm.NET.gerrit_env_vars == ("U", "T")


def test_config_update_keeps_comments_and_tables():
    import tomllib

    text = (
        '# my notes\na = 1\n# key_preset = "default"\n\n'
        '[ui]\ndetail_width = 35\n\n[keys]\nvote = "V"\n\n[theme]\nchip_pos = "green"\n'
    )
    out = gm.config_update(text, {"a": 2, "key_preset": "vim", "gerrit_port": 29418})
    assert "# my notes" in out and '# key_preset = "default"' in out
    cfg = tomllib.loads(out)
    assert (cfg["a"], cfg["key_preset"], cfg["gerrit_port"]) == (2, "vim", 29418)
    assert cfg["keys"] == {"vote": "V"} and cfg["theme"] == {"chip_pos": "green"}
    # a new file is the sample with nothing active, so the defaults can change later
    assert tomllib.loads(gm.config_update(gm.new_config_text(), {"key_preset": "gerrit"})) == {
        "key_preset": "gerrit"
    }


def _configure(monkeypatch, tmp_path, answers, secrets=(), found=None, env_pat=None):
    """Run the walkthrough against fakes; returns (config, stored, resolved)."""
    import getpass
    import shutil

    cfg = tmp_path / "gmine.toml"
    stored, resolved = [], []

    class Gerrit:
        async def current_account(self):
            from cmk_dev_lib.gerrit.client import GerritAccount

            return GerritAccount.model_validate({"_account_id": 1, "name": "Me", "username": "me"})

    async def lookup(*, hostname, env_vars):
        return (found or {}).get(hostname)

    def select(args):
        resolved.append(("Gerrit", args.gerrit_url, args.store_credentials))
        return args.gerrit_url, "u", "t"

    monkeypatch.setattr(gm, "CONFIG_FILE", str(cfg))
    monkeypatch.setattr(gm, "CFG", {})
    monkeypatch.setattr(gm, "VACATION_URL", "")
    monkeypatch.setattr(gm, "JIRA_TOKEN_CMD", "")
    monkeypatch.setattr(gm, "ssh_query", _as_coro(lambda remote, q, options: []))
    monkeypatch.setattr(gm.NET, "gerrit", _as_coro(Gerrit))
    monkeypatch.setattr(gm, "alookup_credentials", lookup)
    monkeypatch.setattr(gm, "select_credentials", select)
    # cmk_dev_lib.jira' sources: $JIRA_PAT only here (no command, netrc or keyring entry)
    monkeypatch.setattr(
        gm, "alookup_token", _as_coro(lambda url, *, token_command: env_pat or None)
    )
    monkeypatch.setattr(gm, "select_token", lambda url, **kw: resolved.append(("Jira", kw)))
    monkeypatch.setattr(gm, "lookup_secret", lambda name: None)
    monkeypatch.setattr(gm, "store_token", lambda url, token: stored.append(("Jira", url, token)))
    monkeypatch.setattr(gm, "store_secret", lambda name, s, *, label: stored.append((name, s)))
    if env_pat:
        monkeypatch.setenv("JIRA_PAT", env_pat)
    else:
        monkeypatch.delenv("JIRA_PAT", raising=False)
    replies = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(replies))
    hidden = iter(secrets)
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(hidden))
    monkeypatch.setattr(shutil, "which", lambda name: None)  # no terminal: no desktop step
    assert asyncio.run(gm.configure(gm.parse_args([]))) == 0
    import tomllib

    return tomllib.loads(cfg.read_text()), stored, resolved


def test_configure_asks_cwz_credentials_and_keeps_secrets_out_of_the_config(
    monkeypatch, tmp_path, capsys
):
    # nothing found: Gerrit is resolved (prompt + keyring) the way it is at startup,
    # the feed URL goes to the keyring as a secret, and the file holds settings only
    written, stored, resolved = _configure(
        monkeypatch, tmp_path, ["", "n", "vim"], secrets=["https://cal.example/x.ics"]
    )
    assert written == {"key_preset": "vim"}
    assert resolved == [("Gerrit", gm.remote().https_url, "yes")]
    assert stored == [(gm.ABSENCE_SECRET, "https://cal.example/x.ics")]
    assert "cal.example" not in (tmp_path / "gmine.toml").read_text()
    out = capsys.readouterr().out
    assert "✓ REST works, you are Me" in out, out[out.find("2/5") : out.find("4/5")]


def test_configure_offers_a_shell_only_jira_pat_for_the_keyring(monkeypatch, tmp_path):
    host = gm.remote().host
    written, stored, resolved = _configure(
        monkeypatch,
        tmp_path,
        ["", "", "default"],  # keep connection, store the PAT, default keys
        secrets=[""],  # no feed
        found={host: ("me", "x")},
        env_pat="shell-pat",
    )
    assert resolved == []  # Gerrit was found, nothing to ask
    assert stored == [("Jira", gm.JIRA_API, "shell-pat")]


def test_the_absence_feed_comes_from_the_keyring_when_the_config_has_none(monkeypatch):
    monkeypatch.setattr(gm, "lookup_secret", {gm.ABSENCE_SECRET: "https://cal/x"}.get)
    monkeypatch.setattr(gm, "VACATION_URL", "")
    assert asyncio.run(gm.NET.vacation_url()) == "https://cal/x"
    monkeypatch.setattr(gm, "VACATION_URL", "https://config/y")  # config wins
    assert asyncio.run(gm.NET.vacation_url()) == "https://config/y"


def test_gogootter_posts_a_change_message_not_a_comment_thread(monkeypatch):
    # a patchset comment would be one more unresolved thread for gogootter to "address"
    stub = _publisher(monkeypatch)
    bodies = []

    def post(path, body):
        bodies.append((path, body))

    _fake_gerrit(monkeypatch, post=_as_coro(post))
    asyncio.run(gm.GmineApp._ask_gogootter.__wrapped__(stub, [8, 9], ""))
    asyncio.run(gm.GmineApp._ask_gogootter.__wrapped__(stub, [8], "keep the old name"))
    assert [b for _, b in bodies] == [
        {"message": "@gogootter"},
        {"message": "@gogootter"},
        {"message": "@gogootter keep the old name"},
    ]
    assert [p.split("/")[1] for p, _ in bodies] == ["8", "9", "8"]


def test_arch_watch_ask_posts_its_own_change_message(monkeypatch):
    stub = _publisher(monkeypatch)
    bodies = []
    _fake_gerrit(monkeypatch, post=_as_coro(lambda path, body: bodies.append(body)))
    asyncio.run(gm.GmineApp._ask_arch_watch.__wrapped__(stub, [8], ""))
    asyncio.run(gm.GmineApp._ask_arch_watch.__wrapped__(stub, [8], "only the new import"))
    assert bodies == [{"message": "@arch-watch"}, {"message": "@arch-watch only the new import"}]


def test_ask_presets_fill_the_input_with_up_and_down():
    presets = ["rebase on parent tip and solve conflicts", "only the new imports"]

    from typing import cast

    from gmine._screens import PresetInputScreen
    from textual.app import App
    from textual.widgets import Input, Static

    class _Host(App):
        def on_mount(self) -> None:
            self.got = "unset"
            self.push_screen(
                gm.PresetInputScreen("ask", presets),
                lambda v: setattr(self, "got", v),
            )

    async def main() -> None:
        app = _Host()
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.screen.styles.align == ("center", "middle")  # not top-left
            inp = app.screen.query_one("#inp", Input)
            assert inp.value == ""
            screen = cast(PresetInputScreen, app.screen)
            assert screen.query_one("#presets", Static).display
            assert screen._listing().plain == (
                "  rebase on parent tip and solve conflicts\n  only the new imports"
            )  # every preset's words, before any key
            await pilot.press("down")
            assert inp.value == presets[0]
            assert screen._listing().plain.startswith("› rebase")  # the one filled in
            await pilot.press("down", "down")  # wraps around
            assert inp.value == presets[0]
            await pilot.press("up")
            assert inp.value == presets[1]
            await pilot.press("space", "x", "enter")  # adjusted before sending
            await pilot.pause()
        assert app.got == "only the new imports x"

    asyncio.run(main())


def _asker(targets, owners, branches=None):
    """A stub app for action_gogootter: records screens, notes and posted asks. Every
    change is on master (arch-watch's branch) unless `branches` says otherwise."""
    stub = type("G", (), {})()
    stub.notes, stub.screens, stub.asked = [], [], []
    stub._targets = lambda: targets
    stub._my_username = lambda: "me"
    stub._bynum = lambda: {
        n: {"owner": {"username": owners[n]}, "branch": (branches or {}).get(n, "master")}
        for n in stub._targets()
    }
    stub.notify = lambda msg, **k: stub.notes.append(msg)
    stub.push_screen = lambda screen, callback: stub.screens.append((screen, callback))
    stub._ask_gogootter = lambda nums, text: stub.asked.append(("gogootter", nums, text))
    stub._ask_arch_watch = lambda nums, text: stub.asked.append(("arch-watch", nums, text))
    stub._ask_input = lambda who, nums, asked: gm.GmineApp._ask_input(stub, who, nums, asked)
    return stub


def test_f_picks_the_workflow_first_and_gogootter_only_gets_your_changes(monkeypatch):
    monkeypatch.setattr(gm, "ASK_PRESETS", {"gogootter": ["rebase on parent tip"]})
    stub = _asker([1, 2, 3], {1: "me", 2: "someone", 3: "me"})
    gm.GmineApp.action_gogootter(stub)
    picker, pick = stub.screens[0]
    assert isinstance(picker, gm.PickScreen)
    assert [v for _, v in picker.options] == ["gogootter", "arch-watch"]  # gogootter first
    # how many presets each workflow has shows before you pick it
    assert picker.options[0][0].endswith("· 1 preset") and "preset" not in picker.options[1][0]

    pick("gogootter")
    screen, send = stub.screens[1]
    assert isinstance(screen, gm.PresetInputScreen)
    assert screen.presets == ["rebase on parent tip"] and "1 not yours" in screen.hint
    assert screen.hint.startswith("Up/Down: 1 preset ·")
    send("")  # Enter alone: fix everything
    send(None)  # Escape: nothing
    send("rebase on parent tip")

    pick("arch-watch")  # reaches every target, theirs too; its own (empty) presets
    screen, send = stub.screens[2]
    assert screen.presets == [] and "no presets" in screen.hint
    send("focus on the API")
    pick(None)  # Escape in the picker: nothing
    assert stub.asked == [
        ("gogootter", [1, 3], ""),
        ("gogootter", [1, 3], "rebase on parent tip"),
        ("arch-watch", [1, 2, 3], "focus on the API"),
    ]


def test_f_on_someone_elses_change_goes_straight_to_arch_watch(monkeypatch):
    monkeypatch.setattr(gm, "ASK_PRESETS", {"arch-watch": ["only the new imports"]})
    stub = _asker([2], {2: "someone"})
    gm.GmineApp.action_gogootter(stub)
    assert len(stub.screens) == 1  # no picker: gogootter could do nothing here
    screen, send = stub.screens[0]
    assert screen.presets == ["only the new imports"] and "@arch-watch" in screen.prompt
    send("")
    assert stub.asked == [("arch-watch", [2], "")]


def test_f_offers_arch_watch_only_on_its_branch(monkeypatch):
    # an @arch-watch on a 2.5.0 change would start nothing: arch-watch reviews master
    stub = _asker([1, 2], {1: "me", 2: "me"}, branches={2: "2.5.0"})
    gm.GmineApp.action_gogootter(stub)
    picker, pick = stub.screens[0]
    assert "(1 of 2)" in picker.options[1][0]
    pick("arch-watch")
    screen, send = stub.screens[1]
    assert "1 not on master, skipped" in screen.hint
    send("")
    assert stub.asked == [("arch-watch", [1], "")]

    stub.screens.clear()
    stub._targets = lambda: [2]  # yours, off master: straight to gogootter
    gm.GmineApp.action_gogootter(stub)
    assert len(stub.screens) == 1 and "@gogootter" in stub.screens[0][0].prompt


def test_f_on_a_hands_off_change_off_master_says_why_nothing_acts(monkeypatch):
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "hands_off": {5}})
    stub = _asker([5], {5: "me"}, branches={5: "2.5.0"})
    gm.GmineApp.action_gogootter(stub)
    assert stub.screens == [] and stub.asked == []
    assert "`L` lifts it" in stub.notes[-1] and "only reviews master" in stub.notes[-1]


def test_a_row_patch_widens_a_cell_that_outgrew_its_column(monkeypatch):
    # update_cell keeps a column's width by default: a row patched to "🚫🤖!" in a
    # column sized for "!" was drawn blank until the next full rebuild of the tab
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "hands_off": set()})

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        ch = t.changes[1]
        n = ch["number"]
        gm.TRIAGE["hands_off"].add(n)
        t.update_change(ch, app._unres["mine"].get(n, {}))
        await pilot.pause()
        drawn = [
            "".join(seg.text for seg in strip) for strip in t.render_lines(t.region.reset_offset)
        ]
        assert any(str(n) in line and gm.HANDS_OFF_MARK in line for line in drawn)

    run(body)


def test_gogootter_leaves_hands_off_changes_out(monkeypatch):
    monkeypatch.setattr(gm, "TRIAGE", {"pinned": set(), "snoozed": {}, "hands_off": {3}})
    stub = _asker([1, 3], {1: "me", 3: "me"})
    gm.GmineApp.action_gogootter(stub)
    _, pick = stub.screens[0]
    pick("gogootter")
    screen, send = stub.screens[1]
    assert "1 not yours or hands off" in screen.hint
    send("")
    assert stub.asked == [("gogootter", [1], "")]

    stub.screens.clear()
    stub._targets = lambda: [3]  # hands off alone: no gogootter, arch-watch still offered
    gm.GmineApp.action_gogootter(stub)
    assert len(stub.screens) == 1 and "@arch-watch" in stub.screens[0][0].prompt


def test_input_screen_can_return_an_empty_line(monkeypatch):
    for allow_empty, want in ((False, None), (True, "")):
        scr = gm.InputScreen("x", allow_empty=allow_empty)
        got = []
        monkeypatch.setattr(scr, "dismiss", lambda value=None: got.append(value))
        scr.submitted(type("E", (), {"value": "   "})())
        assert got == [want]


def test_an_input_screen_answers_once_however_often_enter_and_escape_arrive():
    async def body(app, pilot):
        got = []
        scr = gm.InputScreen("x")
        app.push_screen(scr, got.append)
        await pilot.pause()
        enter = type("E", (), {"value": "abc"})()
        scr.submitted(enter)
        scr.submitted(enter)
        await scr.action_dismiss()
        await pilot.pause()
        assert got == ["abc"]
        assert not isinstance(app.screen, gm.InputScreen)

    run(body)


def test_a_link_to_an_unloaded_change_searches_and_clears_the_spinner():
    # a clicked Gerrit link for a change on no tab lands in Search; the spinner must go
    async def body(app, pilot):
        loaded = {c["number"] for _v, tbl in app._each_table() for c in tbl.changes}
        num = max(loaded) + 1000
        with open(gm.FOCUS_FILE, "w") as f:
            f.write(str(num))
        app._check_focus_request()
        assert await wait_until(pilot, lambda: app._search_modal is None)
        assert app._search_query == f"change:{num}"
        assert not isinstance(app.screen, gm.LoadingScreen)

    run(body)


# ── 🚀 submit when submittable ───────────────────────────────────────────────────────
_ME = "benjamin.knapp"


def _auto_change(num, branch="master", cid=None, parent=None, ps=1, **kw):
    ch = {
        "number": num,
        "branch": branch,
        "id": cid or f"I{num}",
        "status": "NEW",
        "subject": f"change {num}",
        "owner": {"username": _ME},
        "lastUpdated": 1000 + ps,
        "currentPatchSet": {
            "number": ps,
            "kind": "REWORK",
            "uploader": {"username": _ME},
            "approvals": [],
        },
        "comments": [],
    }
    if parent is not None:
        ch["dependsOn"] = [{"number": parent, "isCurrentPatchSet": True}]
    ch.update(kw)
    return ch


_READY = {"state": "ready", "unres": 0, "unres_mine": 0, "needs_mcv": False}


def test_submit_blockers_pass_a_ready_change_and_name_each_gate():
    ch, locked = _auto_change(1), set()
    assert gm.submit_blockers(ch, dict(_READY), _ME, locked, None) == []
    cases = [
        ({}, {"owner": {"username": "someone.else"}}, "not yours"),
        ({"state": "WIP"}, {}, "WIP"),
        ({"state": ""}, {}, "not submittable"),
        ({"drafts": True}, {}, "drafts"),
        ({"conflict": True}, {}, "merge conflict"),
        ({}, {"dependsOn": [{"number": 9, "isCurrentPatchSet": False}]}, "#9's current"),
    ]
    for ex_kw, ch_kw, want in cases:
        why = gm.submit_blockers({**ch, **ch_kw}, {**_READY, **ex_kw}, _ME, locked, None)
        assert any(want in w for w in why), (want, why)
    assert gm.submit_blockers(ch, dict(_READY), _ME, {"master"}, None)  # frozen branch
    # only Medium-Chain-Verified left: that is the gated-submit path, not a blocker
    assert (
        gm.submit_blockers(ch, {**_READY, "state": "", "needs_mcv": True}, _ME, locked, None) == []
    )


def test_submit_blockers_stop_at_any_negative_human_vote_but_not_a_bot_s():
    def vote(user, label="Code-Review", val=-1):
        return {"type": label, "value": str(val), "by": {"username": user, "name": user}}

    ch = _auto_change(1)
    ch["currentPatchSet"]["approvals"] = [vote("frans.fuerst")]
    assert any(
        "-1 by frans.fuerst" in w for w in gm.submit_blockers(ch, dict(_READY), _ME, set(), None)
    )
    ch["currentPatchSet"]["approvals"] = [vote("reviewmk", "AI-Review")]
    assert gm.submit_blockers(ch, dict(_READY), _ME, set(), None) == []


def test_submit_blockers_let_threads_you_had_the_last_word_in_through_once_probed():
    ch = _auto_change(1)
    stamp = str(ch["lastUpdated"])
    ex = {**_READY, "unres": 2, "unres_mine": 2}
    assert gm.submit_blockers(ch, ex, _ME, set(), stamp) == []
    # an older probe may predate a reply that made one of them someone else's again
    assert any("pending" in w for w in gm.submit_blockers(ch, ex, _ME, set(), "999"))
    assert any("pending" in w for w in gm.submit_blockers(ch, ex, _ME, set(), None))
    why = gm.submit_blockers(ch, {**ex, "unres_mine": 1}, _ME, set(), stamp)
    assert any("1 unresolved" in w for w in why), why


def _msg(ps, text, user="max.hoehl"):
    return {"message": f"Patch Set {ps}: {text}", "reviewer": {"username": user, "name": user}}


def test_revotes_due_carries_what_an_earlier_patchset_had():
    ch = _auto_change(1, ps=2)
    ch["comments"] = [_msg(1, f"Code-Review+2 {gm.OWNER_LABEL}+1")]
    assert gm.revotes_due(ch, _ME) == {"Code-Review": 2, gm.OWNER_LABEL: 1}
    # what the current patchset already has is not re-cast
    ch["currentPatchSet"]["approvals"] = [
        {"type": "Code-Review", "value": "2", "by": {"username": "max.hoehl"}}
    ]
    assert gm.revotes_due(ch, _ME) == {gm.OWNER_LABEL: 1}
    # nor over an objection on the current patchset
    ch["currentPatchSet"]["approvals"] = [
        {"type": "Code-Review", "value": "-1", "by": {"username": "frans.fuerst"}}
    ]
    assert "Code-Review" not in gm.revotes_due(ch, _ME)
    # a vote taken back later does not come back
    ch = _auto_change(1, ps=3)
    ch["comments"] = [_msg(1, "Code-Review+2"), _msg(2, "-Code-Review")]
    assert gm.revotes_due(ch, _ME) == {}


def test_revotes_due_does_not_vote_over_an_objection_on_an_older_patchset():
    ch = _auto_change(1, ps=3)
    ch["comments"] = [_msg(1, "Code-Review+2"), _msg(2, "Code-Review-1", "frans.fuerst")]
    assert gm.revotes_due(ch, _ME) == {}
    # once the objector moved on, the carried +2 is due again
    ch["comments"].append(_msg(2, "Code-Review+1", "frans.fuerst"))
    assert gm.revotes_due(ch, _ME) == {"Code-Review": 2}


def test_picks_of_pairs_by_change_id_on_lower_branches_only():
    orig = _auto_change(1, cid="Ia")
    pick = _auto_change(2, branch="2.5.0", cid="Ia")
    other = _auto_change(3, branch="2.4.0", cid="Ia", owner={"username": "someone.else"})
    merged = _auto_change(4, branch="2.4.0", cid="Ia", status="MERGED")
    unrelated = _auto_change(5, branch="2.5.0", cid="Ib")
    pool = [orig, pick, other, merged, unrelated]
    assert [p["number"] for p in gm.picks_of(orig, pool, _ME)] == [2]
    assert gm.picks_of(pick, pool, _ME) == []  # master is not a pick of 2.5.0


def test_one_auto_submit_per_change_whoever_armed_it():
    _watch_state()
    try:
        assert gm.arm_watch(1, "auto", "", "s", {"ps": 1})
        assert not gm.arm_watch(1, "auto", "7", "s", {"ps": 1})
        assert gm.arm_watch(1, "ready", "", "s")  # a ⏰ beside it is fine
        gm.disarm_auto([1])
        assert [w["kind"] for w in gm.WATCHES] == ["ready"]
    finally:
        _watch_state()


def _auto_app(app, monkeypatch, rows, ex=None):
    """Point the app at `rows` on Mine, live (not sample) mode, with every outward
    effect captured: Gerrit POSTs, banners, the refresh and the Jira ask."""
    monkeypatch.setattr(gm, "FAKE", False)
    app._my_username = lambda: _ME
    app._model = {vid: [] for vid, *_ in gm.VIEWS}
    app._model["mine"] = rows
    app._unres["mine"] = {c["number"]: dict((ex or {}).get(c["number"], _READY)) for c in rows}
    app._locked_branches = set()
    app._closed_last = {}
    posts, banners = [], []
    _fake_gerrit(monkeypatch, post=lambda path, body=None: posts.append((path, body)) or {})
    monkeypatch.setattr(gm, "desktop_notify", lambda *a, **k: banners.append(a))
    app.refresh_changes = lambda nums: None
    app.offer_jira_close = lambda nums, forced=False: None
    return posts, banners


def _collected(app):
    return {vid: app._model.get(vid, []) for vid, *_ in gm.VIEWS}


def test_auto_submit_announces_then_submits_the_tip_and_carries_the_review_to_the_pick(
    monkeypatch,
):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            base, tip = _auto_change(800), _auto_change(801, parent=800)
            pick = _auto_change(901, branch="2.5.0", cid="I801")
            posts, banners = _auto_app(app, monkeypatch, [tip, base, pick])
            app._do_arm_auto(801)
            assert {w["num"]: w["param"] for w in gm.auto_watches()} == {801: "", 901: "801"}

            app._run_auto_submits(_collected(app))  # first look: announce, don't fire
            await app.workers.wait_for_complete()
            assert posts == [] and 801 in gm.AUTO_PRIMED
            assert any("next reload" in b[0] for b in banners), banners
            assert any("original #801" in w for w in gm.AUTO_WAITING[901])

            app._run_auto_submits(_collected(app))  # second look, nothing moved: fire
            await app.workers.wait_for_complete()
            assert ("changes/801/submit", {}) in posts, posts
            assert (
                "changes/901/revisions/current/review",
                {"labels": {"Code-Review": 2, gm.OWNER_LABEL: 1}},
            ) in posts, posts
            assert not any("800" in p for p, _ in posts)  # the parent rides on the tip
            # the chain's 🚀 are answered; the pick's waits, with its original now in
            assert {w["num"]: w.get("orig_merged") for w in gm.auto_watches()} == {901: True}
            assert 901 in app._bp_declined  # and the backpick offer won't ask again
        finally:
            _watch_state()

    run(body)


def test_auto_submit_carries_the_review_only_to_picks_armed_with_it(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            tip = _auto_change(801)
            pick = _auto_change(901, branch="2.5.0", cid="I801")
            rows = [tip, pick]
            posts, _ = _auto_app(app, monkeypatch, rows)
            app._do_arm_auto(801)
            later = _auto_change(902, branch="2.4.0", cid="I801")
            rows.append(later)
            app._unres["mine"][902] = dict(_READY)
            app._run_auto_submits(_collected(app))
            app._run_auto_submits(_collected(app))
            await app.workers.wait_for_complete()
            assert ("changes/801/submit", {}) in posts, posts
            assert not any("902" in path for path, _ in posts), posts
            assert 902 not in gm.auto_nums()
        finally:
            _watch_state()

    run(body)


def test_auto_submit_leaves_picks_alone_without_backport_autovote(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            tip = _auto_change(801)
            pick = _auto_change(901, branch="2.5.0", cid="I801")
            posts, _ = _auto_app(app, monkeypatch, [tip, pick])
            monkeypatch.setattr(gm, "BACKPORT_AUTOVOTE", False)
            app._do_arm_auto(801)
            assert gm.auto_nums() == {801}
            app._run_auto_submits(_collected(app))
            app._run_auto_submits(_collected(app))
            await app.workers.wait_for_complete()
            assert posts == [("changes/801/submit", {})], posts
        finally:
            _watch_state()

    run(body)


def test_auto_submit_posts_the_gated_submit_when_only_mcv_is_left(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            tip = _auto_change(801)
            ex = {801: {**_READY, "state": "", "needs_mcv": True}}
            posts, _ = _auto_app(app, monkeypatch, [tip], ex)
            app._do_arm_auto(801)
            app._run_auto_submits(_collected(app))
            app._run_auto_submits(_collected(app))
            await app.workers.wait_for_complete()
            assert posts == [
                ("changes/801/revisions/current/review", {"message": gm.GATED_SUBMIT_COMMENT})
            ]
        finally:
            _watch_state()

    run(body)


def test_auto_submit_restarts_its_window_when_something_moves(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            tip = _auto_change(801)
            posts, _ = _auto_app(app, monkeypatch, [tip])
            app._do_arm_auto(801)
            app._run_auto_submits(_collected(app))
            tip["lastUpdated"] += 1  # e.g. a comment landed in the window
            app._run_auto_submits(_collected(app))
            await app.workers.wait_for_complete()
            assert posts == [] and 801 in gm.AUTO_PRIMED
            app._unres["mine"][801]["conflict"] = True  # a gate fails: back to waiting
            app._run_auto_submits(_collected(app))
            assert 801 not in gm.AUTO_PRIMED and gm.AUTO_WAITING[801]
        finally:
            _watch_state()

    run(body)


def test_auto_submit_disarms_on_someone_else_s_patchset_and_keeps_yours(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            tip = _auto_change(801, ps=1)
            posts, banners = _auto_app(app, monkeypatch, [tip])
            app._do_arm_auto(801)
            # your own (or your babysitter's) new patchset: still armed, re-votes carried
            tip["currentPatchSet"] = {
                **tip["currentPatchSet"],
                "number": 2,
                "kind": "TRIVIAL_REBASE",
            }
            tip["comments"] = [_msg(1, f"Code-Review+2 {gm.OWNER_LABEL}+1")]
            app._unres["mine"][801]["state"] = ""  # the new patchset lost its votes
            app._run_auto_submits(_collected(app))
            await app.workers.wait_for_complete()
            assert [w["ps"] for w in gm.auto_watches()] == [{"801": 2}]
            assert posts == [
                (
                    "changes/801/revisions/current/review",
                    {"labels": {"Code-Review": 2, gm.OWNER_LABEL: 1}},
                )
            ]
            app._run_auto_submits(_collected(app))  # once per patchset, not per reload
            await app.workers.wait_for_complete()
            assert len(posts) == 1
            # someone else's patchset: disarmed
            tip["currentPatchSet"] = {
                **tip["currentPatchSet"],
                "number": 3,
                "uploader": {"username": "frans.fuerst"},
            }
            app._run_auto_submits(_collected(app))
            assert gm.auto_watches() == []
            assert any("frans.fuerst" in b[0] for b in banners), banners
        finally:
            _watch_state()

    run(body)


def test_auto_submit_disarms_on_your_rework_that_lost_its_review(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            parent, tip = _auto_change(800), _auto_change(801, parent=800)
            posts, banners = _auto_app(app, monkeypatch, [tip, parent])
            app._do_arm_auto(801)
            parent["currentPatchSet"] = {**parent["currentPatchSet"], "number": 2}
            parent["comments"] = [_msg(1, f"Code-Review+2 {gm.OWNER_LABEL}+1")]
            app._unres["mine"][800]["state"] = ""
            app._run_auto_submits(_collected(app))
            await app.workers.wait_for_complete()
            assert gm.auto_watches() == [] and posts == []
            assert any("#800" in b[0] and "REWORK" in b[0] for b in banners), banners
        finally:
            _watch_state()

    run(body)


def test_auto_submit_revotes_a_rework_only_when_opted_in(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            monkeypatch.setattr(gm, "REVOTE_REWORK", True)
            tip = _auto_change(801)
            posts, banners = _auto_app(app, monkeypatch, [tip])
            app._do_arm_auto(801)
            tip["currentPatchSet"] = {**tip["currentPatchSet"], "number": 2}
            tip["comments"] = [_msg(1, f"Code-Review+2 {gm.OWNER_LABEL}+1")]
            app._unres["mine"][801]["state"] = ""
            app._run_auto_submits(_collected(app))
            await app.workers.wait_for_complete()
            assert [w["num"] for w in gm.auto_watches()] == [801]
            assert posts == [
                (
                    "changes/801/revisions/current/review",
                    {"labels": {"Code-Review": 2, gm.OWNER_LABEL: 1}},
                )
            ]
            assert any("REWORK" in b[0] and b[2] == "critical" for b in banners), banners
        finally:
            _watch_state()

    run(body)


def test_auto_submit_disarms_on_someone_else_s_patchset_on_a_parent(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            parent, tip = _auto_change(800), _auto_change(801, parent=800)
            posts, banners = _auto_app(app, monkeypatch, [tip, parent])
            app._do_arm_auto(801)
            parent["currentPatchSet"] = {
                **parent["currentPatchSet"],
                "number": 2,
                "uploader": {"username": "frans.fuerst"},
            }
            parent["comments"] = [_msg(1, f"Code-Review+2 {gm.OWNER_LABEL}+1")]
            app._unres["mine"][800]["state"] = ""
            app._run_auto_submits(_collected(app))
            await app.workers.wait_for_complete()
            assert gm.auto_watches() == [] and posts == []
            assert any("#800" in b[0] and "frans.fuerst" in b[0] for b in banners), banners
        finally:
            _watch_state()

    run(body)


def test_auto_submit_waits_for_an_open_parent_outside_the_tabs(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            tip = _auto_change(801, parent=800, _open_deps=[800])
            posts, _ = _auto_app(app, monkeypatch, [tip])
            app._do_arm_auto(801)
            app._run_auto_submits(_collected(app))
            app._run_auto_submits(_collected(app))
            await app.workers.wait_for_complete()
            assert posts == []
            assert any("#800 is not loaded" in w for w in gm.AUTO_WAITING[801])
        finally:
            _watch_state()

    run(body)


def test_the_auto_submit_entry_is_only_offered_on_your_own_changes_on_mine(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        _watch_state()
        try:
            tbl = app.active_table()
            assert await wait_until(pilot, lambda: app._targets())
            num = app._targets()[0]
            owner = next(c for c in tbl.changes if c["number"] == num)["owner"]["username"]
            assert app._vid() == "mine"
            for me, want in ((owner, True), ("nobody.else", False)):
                app._my_username = lambda me=me: me
                app.action_arm_watch()
                assert await wait_until(pilot, lambda: isinstance(app.screen, gm.PickScreen))
                kinds = [k for _, k in app.screen.options]
                assert ("auto" in kinds) == want, (me, kinds)
                app.screen.dismiss(None)
                await pilot.pause()
        finally:
            _watch_state()

    run(body)


def test_hide_columns_leaves_the_named_columns_out_of_every_row(monkeypatch):
    # `[ui] hide_columns`: a small screen drops what it can live without; the cells of
    # what stays must still line up with their headers, on a reload and a patch alike
    monkeypatch.setattr(gm, "UI_HIDE_COLUMNS", frozenset({"number", "ps", "age", "repo", "topic"}))

    async def body(app, pilot):
        await app.workers.wait_for_complete()
        tbl = app.query_one("#tbl-mine", gm.ChangeTable)
        labels = [str(c.label).strip() for c in tbl.columns.values()]
        for gone in ("#", "PS", "Age", "Repo", "Topic"):
            assert gone not in labels, labels
        assert labels[-1] == "Subject" and "Branch" in labels
        ch = tbl.changes[0]
        row = tbl._row(ch, {})
        assert len(row) == len(labels)
        assert row[-1].plain.endswith(ch["subject"])
        assert tbl.update_change(ch, {})  # the in-place patch path lines up too
        tbl.refresh_ages()  # no Age column: a no-op, not a crash

    run(body)


def test_hide_columns_accepts_the_aliases_and_ignores_unknown_names():
    assert gm.hidden_columns(["ID", "patchset", "project", "nope"]) == {"number", "ps", "repo"}
    assert gm.hidden_columns("topic") == frozenset()  # a bare string is not a list


def test_a_crash_group_trailer_marks_the_subject_with_an_explosion():
    t = gm.ChangeTable("q")
    ch = {
        "number": 1,
        "subject": "fix the crash",
        "owner": {"username": "x"},
        "commitMessage": "fix the crash\n\nCrash-Group-ID: 4644\nChange-Id: I1\n",
    }
    assert t._row(ch, {})[-1].plain == "💥 fix the crash"
    ch["commitMessage"] = "fix the crash\n\nno trailer, just the word crash-group\n"
    assert t._row(ch, {})[-1].plain == "fix the crash"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


_WERK = "[//]: # (werk v2)\n# HP MSA: x\n\nkey | value\n--- | ---\nversion    | 2.4.0p38\n"


def test_werk_id_is_the_bare_id_the_subject_starts_with():
    assert gm.werk_id({"subject": "22772 FIX HP MSA: component with empty location"}) == "22772"
    assert gm.werk_id({"subject": "test(hp_msa): xfail for crash group 4648"}) is None
    assert gm.werk_id({"subject": "fix 22772 later in the subject"}) is None


def test_werk_file_version_reads_the_version_row():
    assert gm.werk_file_version(_WERK) == "2.4.0p38"
    assert gm.werk_file_version("# no table") is None


def test_version_key_orders_betas_before_the_release_before_its_patches():
    keys = [gm.version_key(v) for v in ("2.5.0b9", "2.5.0", "2.5.0p1", "2.5.0p17", "2.6.0b1")]
    assert keys == sorted(keys)
    assert gm.version_key("2.5.0-2026.01.13") is None


def test_werk_outdated_only_when_both_versions_parse_and_the_werk_is_older():
    assert gm.werk_outdated("2.4.0p38", "2.4.0p39")
    assert not gm.werk_outdated("2.4.0p39", "2.4.0p39")
    assert not gm.werk_outdated("2.5.0p18", "2.5.0p17")
    assert not gm.werk_outdated("2.4.0p38", None)
    assert not gm.werk_outdated("", "2.4.0p39")


def test_probe_werk_reads_the_werk_file_at_the_current_patchset(monkeypatch):
    paths = []
    _fake_gerrit(monkeypatch, get=_as_coro(lambda path: paths.append(path) or _b64(_WERK)))
    change = {
        "number": 7,
        "project": "check_mk",
        "subject": "22772 FIX HP MSA: component with empty location",
        "currentPatchSet": {"revision": "abc123"},
    }
    assert asyncio.run(gm.probe_werk(change)) == (7, "2.4.0p38")
    assert paths == ["projects/check_mk/commits/abc123/files/.werks%2F22772.md/content"]


def test_probe_werk_without_werk_file_or_id_says_none(monkeypatch):
    def missing(path):
        # astrein: disable=http-status-literal
        raise gm.aiohttp.ClientResponseError(None, (), status=404)

    _fake_gerrit(monkeypatch, get=_as_coro(missing))
    change = {
        "number": 7,
        "project": "p",
        "subject": "22772 FIX x",
        "currentPatchSet": {"revision": "r"},
    }
    assert asyncio.run(gm.probe_werk(change)) == (7, "")
    assert asyncio.run(gm.probe_werk({"number": 8, "subject": "no werk"})) == (8, "")


def test_branch_version_is_read_once_per_ttl(monkeypatch):
    calls = []
    monkeypatch.setattr(gm, "FAKE", False)
    monkeypatch.setattr(
        gm, "remote", lambda: gm.GerritRemote(user="u", host="h", port=1, project="p")
    )
    defines = "EDITION := x\nVERSION            := 2.4.0p39\nOMD_VERSION := y\n"
    _fake_gerrit(monkeypatch, get=_as_coro(lambda path: calls.append(path) or _b64(defines)))
    gm.NET.branch_versions.clear()
    assert asyncio.run(gm.NET.branch_version("2.4.0")) == "2.4.0p39"
    assert asyncio.run(gm.NET.branch_version("2.4.0")) == "2.4.0p39"
    assert calls == ["projects/p/branches/2.4.0/files/defines.make/content"]


def _status_cells(extras: dict) -> list[str]:
    t = gm.ChangeTable("q")
    ch = {"number": 7, "subject": "22772 FIX x", "branch": "2.4.0", "project": "check_mk"}
    t.changes = [ch]
    return [getattr(c, "plain", c) for c in t._row(ch, {7: extras})]


def test_an_outdated_werk_shows_the_red_werk_chip():
    assert " werk " in _status_cells({"werk_outdated": ("2.4.0p38", "2.4.0p39")})
    assert " werk " not in _status_cells({"werk_outdated": None})


def test_a_conflict_wins_over_the_werk_chip():
    cells = _status_cells({"conflict": True, "werk_outdated": ("2.4.0p38", "2.4.0p39")})
    assert " conflict " in cells and " werk " not in cells


def test_a_reload_keeps_the_werk_verdict_until_reprobed():
    unres = {7: {"unres": 0}}
    gm.carry_probe_state({7: {"werk_outdated": ("2.4.0p38", "2.4.0p39")}}, unres)
    assert unres[7]["werk_outdated"] == ("2.4.0p38", "2.4.0p39")


def test_probe_werks_marks_outdated_werks_and_memoizes_per_revision(monkeypatch):
    async def body(app, pilot):
        probed = []
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(
            gm,
            "probe_werk",
            _as_coro(lambda ch: (probed.append(ch["number"]), (ch["number"], "2.4.0p38"))[1]),
        )
        monkeypatch.setattr(gm.NET, "branch_version", _as_coro(lambda branch: "2.4.0p39"))
        app._werk_probe.clear()
        app._unres["mine"] = {7: {}, 8: {}}
        changes = [
            {
                "number": 7,
                "subject": "22772 FIX x",
                "branch": "2.4.0",
                "currentPatchSet": {"revision": "r7"},
            },
            {
                "number": 8,
                "subject": "test(x): xfail",
                "branch": "2.4.0",
                "currentPatchSet": {"revision": "r8"},
            },
        ]
        app.probe_werks("mine", changes)
        await app.workers.wait_for_complete()
        assert probed == [7]  # only the change whose subject names a werk
        assert app._unres["mine"][7]["werk_outdated"] == ("2.4.0p38", "2.4.0p39")
        assert "werk_outdated" not in app._unres["mine"][8]
        app.probe_werks("mine", changes)
        await app.workers.wait_for_complete()
        assert probed == [7]  # same revision: served from the memo

    run(body)


def test_a_targeted_refresh_reprobes_the_werk_of_a_new_patchset(monkeypatch):
    async def body(app, pilot):
        await app.workers.wait_for_complete()
        monkeypatch.setattr(gm, "FAKE", False)
        monkeypatch.setattr(gm, "probe_werk", _as_coro(lambda ch: (ch["number"], "2.4.0p39")))
        monkeypatch.setattr(gm.NET, "branch_version", _as_coro(lambda branch: "2.4.0p39"))
        ch = {
            "number": 7,
            "subject": "22772 FIX x",
            "branch": "2.4.0",
            "status": "NEW",
            "currentPatchSet": {"number": 1, "revision": "r1"},
        }
        app._model["mine"] = [ch]
        app._unres["mine"] = {7: {"werk_outdated": ("2.4.0p38", "2.4.0p39")}}
        app._apply("mine", [ch], app._unres["mine"])
        app._werk_probe[7] = ("r1", "2.4.0p38")
        bumped = {**ch, "currentPatchSet": {"number": 2, "revision": "r2"}}
        app._patch_changes([bumped], {7: {}})
        await app.workers.wait_for_complete()
        assert app._unres["mine"][7]["werk_outdated"] is None

    run(body)


@pytest.fixture(autouse=True)
def _fresh_fake_changes() -> Iterator[None]:
    """FAKE_CHANGES is module state some tests change in place: each test gets the original
    back, whatever ran before it (a single process, unlike pytest-xdist, shows the leak)"""
    saved = copy.deepcopy(gm.FAKE_CHANGES)
    yield
    gm.FAKE_CHANGES[:] = saved


# --------------------------------------------------------------------------- workspaces
def _ws_changes():
    return {c["number"]: c for c in gm.FAKE_CHANGES}


@pytest.fixture
def ws_env(monkeypatch, tmp_path):
    """Three clones (master, 2.5.0, 2.4.0) in tmp_path, nothing assigned; ws._run answers
    git and tmux from `fake` (see _FakeRun) instead of running them."""
    found = []
    for name, branch in (("m1", "master"), ("b25", "2.5.0"), ("b24", "2.4.0")):
        (tmp_path / name / ".git").mkdir(parents=True)
        found.append(gm.Workspace(name, str(tmp_path / name), branch))
    monkeypatch.setattr(gm, "WORKSPACES", found)
    monkeypatch.setattr(gm, "WORKSPACE_FILE", str(tmp_path / "workspaces.json"))
    monkeypatch.setattr(gm, "WORKSPACE_STATE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(gm, "WORKSPACE_SETTINGS", str(tmp_path / "settings.json"))
    fake = _FakeRun()
    monkeypatch.setattr(workspaces_mod, "_run", fake)
    gm.ASSIGNED.clear()
    gm.LIVE.clear()
    yield fake
    gm.ASSIGNED.clear()
    gm.LIVE.clear()


class _FakeRun:
    """git and tmux as ws._run sees them: `windows` is what tmux runs (None: no tmux),
    `status` what git status says; every call is kept in `calls`."""

    def __init__(self):
        self.calls = []
        self.windows = set()
        self.status = ""
        self.ahead = ""  # git rev-list --count's answer: commits a local branch has
        self.changed = (0, "")  # git diff --name-only: the paths a change touches
        self.shown = {}  # git show's answers by <rev>:<path>; else no such path
        self.fetch_gate = None  # an asyncio.Event a git fetch waits for
        self.on_list = None  # called while tmux list-windows runs
        self.list_rc = None  # tmux list-windows' exit code instead of the usual

    async def __call__(self, *argv, seconds=30):
        self.calls.append(argv)
        if argv[:2] == ("git", "-C") and argv[3] == "fetch" and self.fetch_gate:
            await self.fetch_gate.wait()
        if argv[:2] == ("tmux", "list-windows"):
            if self.on_list:
                self.on_list()
            if self.list_rc is not None:
                return self.list_rc, "timed out"
            if self.windows is None:
                return 127, "no tmux"
            return (0, "\n".join(sorted(self.windows))) if self.windows else (1, "no server")
        if argv[:2] == ("tmux", "new-session"):
            self.windows.add(argv[argv.index("-n") + 1])
        if argv[0] == "git" and "--absolute-git-dir" in argv:
            return 0, os.path.join(argv[2], ".git") + "\n"
        if argv[0] == "git" and "status" in argv:
            return 0, self.status
        if argv[0] == "git" and "rev-parse" in argv:
            return 0, "abc123\n"
        if argv[0] == "git" and "diff" in argv:
            return self.changed
        if argv[0] == "git" and "show" in argv:
            return self.shown.get(argv[-1], (128, "fatal: no such path"))
        if argv[0] == "git" and "rev-list" in argv:
            return (0, self.ahead) if self.ahead else (128, "unknown revision")
        return 0, ""

    def git(self, verb):
        return [c[3:] for c in self.calls if c[0] == "git" and c[3] == verb]


def test_workspaces_config_needs_name_path_and_branch(capsys):
    found, rejected = gm.parse_workspaces(
        [
            {"name": "m1", "path": "~/git/check_mk", "branch": "master"},
            {"name": "m.2", "path": "/x", "branch": "master"},  # a tmux pane target
            {"name": "1", "path": "/x", "branch": "master"},  # a tmux window index
            {"name": "b25", "path": "/y"},
            {"name": "m1", "path": "/z", "branch": "2.5.0"},
        ]
    )
    assert found == [gm.Workspace("m1", os.path.expanduser("~/git/check_mk"), "master")]
    assert len(rejected) == 4
    assert "'m.2'" in rejected[0] and "starts with a letter" in rejected[0]
    assert "'1'" in rejected[1] and "b25" in rejected[2] and "needs name" in rejected[2]
    assert "second workspace named m1" in rejected[3]
    assert capsys.readouterr().err.count("gmine: ignoring") == 4


def test_a_rejected_workspace_is_shown_once_the_app_is_up(monkeypatch):
    # on stderr alone it vanished behind the full screen
    monkeypatch.setattr(gm.ws, "REJECTED", ["ignoring workspace '2.5': a name starts ..."])

    async def body(app, pilot):
        shown = [n.message for n in app._notifications]
        assert "config: ignoring workspace '2.5': a name starts ..." in shown

    run(body)


def test_a_workspace_task_starts_with_what_the_change_asks_for(ws_env):
    chs = _ws_changes()
    pool = list(chs.values())
    mine = chs[141418]
    me = "benjamin.knapp"
    assert gm.tasks_for(mine, {}, me, pool)[0] == "comments"
    assert gm.tasks_for(mine, {"conflict": True}, me, pool)[0] == "rebase"
    # someone else's change: only a review (the others push to it), plus a backpick
    assert gm.tasks_for(mine, {}, "someone.else", pool) == ["review", "backpick", "prompt"]
    assert gm.tasks_for(mine, {}, me, pool)[-1] == "prompt"  # your own prompt comes last


def test_no_workspace_of_the_branch_means_no_task(ws_env, monkeypatch):
    monkeypatch.setattr(gm, "WORKSPACES", [w for w in gm.WORKSPACES if w.branch != "master"])
    ch = _ws_changes()[141418]
    assert gm.tasks_for(ch, {}, "benjamin.knapp", [ch]) == ["backpick"]
    monkeypatch.setattr(gm, "WORKSPACES", [])
    assert gm.tasks_for(ch, {}, "benjamin.knapp", [ch]) == []


def test_backpick_skips_branches_already_picked_and_picks_from_the_nearest(ws_env):
    chs = _ws_changes()
    pool = list(chs.values())
    original = chs[138557]  # 141902 is its 2.5.0 pick (same Change-Id)
    assert gm.backpick_targets(original, pool) == ["2.4.0"]
    assert gm.pick_source(original, "2.4.0", pool)["number"] == 141902
    assert gm.backpick_targets(chs[141418], pool) == ["2.5.0", "2.4.0"]
    assert gm.pick_source(chs[141418], "2.4.0", pool)["number"] == 141418


def test_backpick_branch_keeps_the_topic_slug_else_ticket_else_number():
    ch = {"number": 7, "subject": "fix CMK-123 thing", "topic": "sandbox/me/master/CMK-9"}
    assert gm.pick_branch(ch, "2.5.0", "me") == "sandbox/me/2.5.0/CMK-9"
    del ch["topic"]
    assert gm.pick_branch(ch, "2.5.0", "me") == "sandbox/me/2.5.0/CMK-123"
    assert gm.pick_branch({"number": 7, "subject": "x"}, "2.4.0", None) == "sandbox/gmine/2.4.0/7"


def test_workspace_prompt_override_falls_back_on_a_bad_placeholder(monkeypatch):
    fields = {"url": "U", "num": 1, "ps": 2, "branch": "master", "subject": "S", "jobs": "j"}
    monkeypatch.setattr(gm, "WORKSPACE_PROMPTS", {"review": "Look at {url}"})
    assert gm.prompt("review", fields).startswith("Look at U")
    assert "never vote" in gm.prompt("review", fields)
    monkeypatch.setattr(gm, "WORKSPACE_PROMPTS", {"review": "Look at {nope}"})
    assert gm.prompt("review", fields).startswith(gm.PROMPTS["review"].format(**fields))


_ATTACH = ["tmux", "attach", "-t", "gmine-ws"]


def test_the_workspace_terminal_is_foot_unless_configured():
    assert workspaces_mod.terminal_argv() == [
        "foot",
        "--app-id=gmine-ws",
        "--title=gmine-ws",
        *_ATTACH,
    ]


def test_the_workspace_terminal_can_be_another_terminal(monkeypatch):
    monkeypatch.setattr(gm, "WORKSPACE_TERMINAL", "terminator --title={title} -x")

    assert workspaces_mod.terminal_argv() == ["terminator", "--title=gmine-ws", "-x", *_ATTACH]


def test_the_workspace_terminal_program_may_be_in_the_home_directory(monkeypatch):
    monkeypatch.setattr(gm, "WORKSPACE_TERMINAL", "~/bin/myterm --title={title}")

    assert workspaces_mod.terminal_argv()[0] == os.path.expanduser("~/bin/myterm")


@pytest.mark.parametrize("setting", ["", "   ", "terminator --title='unclosed"])
def test_an_unusable_workspace_terminal_gives_no_command(monkeypatch, setting):
    monkeypatch.setattr(gm, "WORKSPACE_TERMINAL", setting)

    assert workspaces_mod.terminal_argv() == []


def _sh(script: str) -> list[str]:
    """A terminal that is the shell running `script`."""
    return ["sh", "-c", script, "terminal"]


def test_a_terminal_that_exits_at_once_is_reported_with_what_it_said():
    # Terminator 2.1.3 has no --classname: it prints a usage error and exits with 2, which
    # used to be thrown away with the terminal reported as open
    argv = _sh(
        "echo 'usage: terminator [-h]' >&2; echo 'error: unrecognized arguments' >&2; exit 2"
    )

    why = workspaces_mod._start_terminal(argv)

    assert why == "sh exited with 2: error: unrecognized arguments"


def test_a_terminal_that_exits_at_once_without_a_word_is_reported_with_its_code():
    assert workspaces_mod._start_terminal(_sh("exit 3")) == "sh exited with 3"


def test_a_terminal_that_hands_over_to_a_running_instance_is_up():
    # Terminator started again asks the one that runs for a window and exits with 0
    assert workspaces_mod._start_terminal(_sh("exit 0")) == ""


def test_a_terminal_that_cannot_be_executed_is_reported(tmp_path):
    terminal = tmp_path / "terminal"
    terminal.write_text("#!/no/such/interpreter\n")
    terminal.chmod(0o755)

    why = workspaces_mod._start_terminal([str(terminal)])

    assert why.startswith(f"{terminal} didn't start: ")


class _RunningTerminal:
    """What Popen gives for a terminal that is still up when its startup time is over."""

    def wait(self, timeout):
        raise subprocess.TimeoutExpired("terminal", timeout)


def test_a_terminal_that_keeps_running_is_up(monkeypatch):
    # a real one would outlive the test
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: _RunningTerminal())

    assert workspaces_mod._start_terminal(["terminal"]) == ""


def test_the_stderr_of_a_terminal_is_a_file_that_outlives_gmine(monkeypatch):
    # a pipe would be closed with gmine, and the terminal killed by SIGPIPE on its next
    # warning (for the terminals that leave SIGPIPE at its default)
    seen = []

    def popen(argv, **kw):
        seen.append(stat.S_ISREG(os.fstat(kw["stderr"].fileno()).st_mode))
        return _RunningTerminal()

    monkeypatch.setattr(subprocess, "Popen", popen)

    workspaces_mod._start_terminal(["terminal"])

    assert seen == [True]


def test_a_terminal_that_says_a_lot_before_it_fails_is_reported_with_its_last_line():
    # more than a pipe holds: a pipe nobody reads would have stalled it
    argv = _sh("head -c 300000 /dev/zero | tr '\\0' x >&2; echo >&2; echo the end >&2; exit 4")

    assert workspaces_mod._start_terminal(argv) == "sh exited with 4: the end"


def test_a_line_a_failed_terminal_said_is_cut_before_it_goes_in_a_toast():
    argv = _sh("head -c 5000 /dev/zero | tr '\\0' x >&2; echo >&2; exit 4")

    why = workspaces_mod._start_terminal(argv)

    assert why == "sh exited with 4: " + "x" * workspaces_mod.TERMINAL_SAID_MAX


def test_what_the_last_start_said_is_not_held_against_this_one():
    workspaces_mod._start_terminal(_sh("echo first start >&2; exit 2"))

    assert workspaces_mod._start_terminal(_sh("exit 3")) == "sh exited with 3"


def _tmux_attached(monkeypatch, clients: str):
    """tmux says `clients` are attached to the session (none: the list is empty)."""

    async def fake_run(*cmd):
        return (0, clients) if cmd[:2] == ("tmux", "list-clients") else (1, "")

    monkeypatch.setattr(workspaces_mod, "_run", fake_run)


def _show_terminal() -> str:
    return asyncio.run(workspaces_mod.show_terminal())


def test_a_workspace_without_a_terminal_opens_the_configured_one(monkeypatch):
    monkeypatch.setattr(gm, "WORKSPACE_TERMINAL", "terminator --title={title} -x")
    started = []
    _tmux_attached(monkeypatch, "")
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        subprocess, "Popen", lambda argv, **kw: started.append(argv) or _RunningTerminal()
    )

    why = _show_terminal()

    assert why == ""
    assert started == [["terminator", "--title=gmine-ws", "-x", *_ATTACH]]


def test_a_workspace_terminal_that_is_not_installed_is_said_so(monkeypatch):
    monkeypatch.setattr(gm, "WORKSPACE_TERMINAL", "no-such-terminal-xyz -x")
    _tmux_attached(monkeypatch, "")

    assert _show_terminal() == "no-such-terminal-xyz is not installed"


def test_an_unusable_workspace_terminal_is_said_so(monkeypatch):
    monkeypatch.setattr(gm, "WORKSPACE_TERMINAL", "")
    _tmux_attached(monkeypatch, "")

    assert "workspace_terminal" in _show_terminal()


def test_a_workspace_terminal_that_fails_to_start_says_why(monkeypatch):
    monkeypatch.setattr(
        gm, "WORKSPACE_TERMINAL", "sh -c 'echo no such option >&2; exit 2' terminal"
    )
    _tmux_attached(monkeypatch, "")

    assert _show_terminal() == "sh exited with 2: no such option"


def _gdbus(monkeypatch, raises: dict[str, str]):
    """gdbus as raise_window calls it: answers true for the (method, value) pairs in
    `raises`. The calls it got are returned."""
    calls: list[tuple[str, str]] = []

    def fake_run(argv, **kw):
        method = argv[argv.index("--method") + 1].rsplit(".", 1)[1]
        value = argv[-1]
        calls.append((method, value))
        return types.SimpleNamespace(
            stdout="(true,)" if raises.get(method) == value else "(false,)"
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def test_an_attached_workspace_terminal_is_raised_by_class_then_title(monkeypatch):
    _tmux_attached(monkeypatch, "/dev/pts/3: gmine-ws\n")
    calls = _gdbus(monkeypatch, {})

    why = _show_terminal()

    assert why == ""  # nothing to raise is not a failure, the window is selected in tmux
    assert calls == [("activateByWmClass", "gmine-ws"), ("activateByTitle", "gmine-ws")]


def test_a_window_without_a_matching_class_is_raised_by_its_title(monkeypatch):
    calls = _gdbus(monkeypatch, {"activateByTitle": "gmine-ws"})

    raised = gm.raise_window(["gmine-ws"], ["gmine-ws"])

    assert raised
    assert calls == [("activateByWmClass", "gmine-ws"), ("activateByTitle", "gmine-ws")]


def test_a_window_raised_by_its_class_is_not_looked_up_by_title(monkeypatch):
    calls = _gdbus(monkeypatch, {"activateByWmClass": "gmine-ws"})

    raised = gm.raise_window(["gmine-ws"], ["gmine-ws"])

    assert raised
    assert calls == [("activateByWmClass", "gmine-ws")]


def test_no_window_to_raise_is_false(monkeypatch):
    _gdbus(monkeypatch, {})

    assert not gm.raise_window(["gmine-ws"], ["gmine-ws"])


def test_raising_a_window_gives_up_at_the_first_failure_of_gdbus(monkeypatch):
    # a shell that doesn't answer costs one timeout, not one per class and title
    calls = []

    def hung(argv, **kw):
        calls.append(argv)
        raise subprocess.TimeoutExpired("gdbus", 5)

    monkeypatch.setattr(subprocess, "run", hung)

    raised = gm.raise_window(["one", "two"], ["title"])

    assert not raised
    assert len(calls) == 1


def _press_enter_on_workspace_m1(monkeypatch, *, clients: str):
    """Enter on the running workspace m1 in the Ctrl+E list, with `clients` attached to the
    tmux session. Returns what went to the clipboard and the toasts that were shown."""
    answers = {"list-windows": (0, "m1\n"), "select-window": (0, ""), "list-clients": (0, clients)}

    async def fake_run(*cmd):
        return answers.get(cmd[1], (1, ""))

    monkeypatch.setattr(workspaces_mod, "_run", fake_run)
    monkeypatch.setattr(workspaces_mod, "raise_window", lambda classes, titles=(): False)
    copied: list[str] = []
    toasts: list = []

    async def body(app, pilot):
        monkeypatch.setattr(app, "to_clipboard", lambda text: copied.append(text) or "clipboard")

        app._ws_attach("m1")
        await app.workers.wait_for_complete()

        toasts.extend(app._notifications)

    run(body)
    return copied, toasts


def test_a_workspace_terminal_that_cannot_open_puts_the_attach_command_on_the_clipboard(
    monkeypatch,
):
    monkeypatch.setattr(gm, "WORKSPACE_TERMINAL", "no-such-terminal-xyz -x")

    copied, toasts = _press_enter_on_workspace_m1(monkeypatch, clients="")

    assert copied == ["tmux attach -t gmine-ws"]
    warning = [n for n in toasts if "no-such-terminal-xyz" in n.message]
    assert warning
    assert warning[0].severity == "warning"


def test_a_workspace_terminal_that_opens_leaves_the_clipboard_alone(monkeypatch):
    monkeypatch.setattr(gm, "WORKSPACE_TERMINAL", "terminal")
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: _RunningTerminal())

    copied, toasts = _press_enter_on_workspace_m1(monkeypatch, clients="")

    assert copied == []
    assert not [n for n in toasts if "can't open a terminal" in n.message]


def test_a_workspace_terminal_that_is_already_attached_leaves_the_clipboard_alone(monkeypatch):
    # even though nothing could be raised: the window is selected in the terminal it is in
    copied, toasts = _press_enter_on_workspace_m1(monkeypatch, clients="/dev/pts/3: gmine-ws\n")

    assert copied == []
    assert not [n for n in toasts if "can't open a terminal" in n.message]


def test_a_terminal_that_fails_is_reported_without_a_log_file(monkeypatch, tmp_path):
    # a log below a file can't be made: stderr is dropped, and the failure still said
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setattr(gm, "WORKSPACE_TERMINAL_LOG", str(blocker / "terminal.log"))

    why = workspaces_mod._start_terminal(_sh("echo said >&2; exit 2"))

    assert why == "sh exited with 2"


def test_a_workspace_pushes_without_marking_the_change_wip():
    fields = {"url": "U", "num": 1, "ps": 2, "branch": "master", "subject": "S", "jobs": "j"}
    for task in ("comments", "ci", "rebase"):
        assert "without marking it WIP" in gm.prompt(task, fields)


def test_dispatch_checks_out_the_patchset_and_starts_claude(ws_env):
    fake = ws_env
    ch = _ws_changes()[141418]
    m1 = gm.WORKSPACES[0]
    err = asyncio.run(workspaces_mod.dispatch(m1, ch, "review", me="test.user"))
    assert err is None
    assert fake.git("fetch") == [("fetch", "origin", "refs/changes/18/141418/5")]
    assert fake.git("checkout") == [("checkout", "--detach", "FETCH_HEAD")]
    new = next(c for c in fake.calls if c[:2] == ("tmux", "new-session"))
    command = new[-1]
    assert "-c" in new and new[new.index("-c") + 1] == m1.path
    # someone else's change that leaves the agent config alone: the clone's settings count
    assert fake.git("diff") == [
        ("diff", "-z", "--no-renames", "--name-only", "origin/master...FETCH_HEAD")
    ]
    assert command.startswith("env GMINE_WS=m1 claude --settings ")
    assert "Review it for correctness" in command
    assert "Follow your own instructions (CLAUDE.md" in command
    assert gm.ASSIGNED["m1"]["num"] == 141418
    assert json.load(open(gm.WORKSPACE_FILE))["m1"]["task"] == "review"
    settings = json.load(open(gm.WORKSPACE_SETTINGS))
    assert set(settings["hooks"]) == {"UserPromptSubmit", "Notification", "Stop", "PostToolUse"}
    assert "Bash(*%submit*)" in settings["permissions"]["deny"]
    # the second change on the busy workspace is refused
    err = asyncio.run(workspaces_mod.dispatch(m1, _ws_changes()[138557], "review", me="test.user"))
    assert err == "m1 is working on #141418"


def test_a_session_without_a_prompt_waits_for_yours(ws_env):
    fake = ws_env
    m1 = gm.WORKSPACES[0]
    err = asyncio.run(workspaces_mod.dispatch(m1, _ws_changes()[141418], "prompt", me=None))
    assert err is None
    assert fake.git("checkout") == [("checkout", "--detach", "FETCH_HEAD")]
    command = next(c for c in fake.calls if c[:2] == ("tmux", "new-session"))[-1]
    # no task prompt, but the limits still bind it, through the system prompt
    assert f"--settings {gm.WORKSPACE_SETTINGS} --append-system-prompt " in command
    assert "never vote" in command and "Gerrit change" not in command
    assert gm.LIVE["m1"] == gm.state_of("m1") == ("waiting", "type your prompt")


def test_dispatch_refuses_another_branch_a_dirty_clone_and_no_tmux(ws_env):
    fake = ws_env
    ch = _ws_changes()[141902]  # 2.5.0
    m1, b25 = gm.WORKSPACES[0], gm.WORKSPACES[1]
    assert "m1 is a master workspace" in asyncio.run(
        workspaces_mod.dispatch(m1, ch, "review", me=None)
    )
    fake.status = " M cmk/x.py\n"
    assert (
        asyncio.run(workspaces_mod.dispatch(b25, ch, "review", me=None))
        == "b25: uncommitted changes"
    )
    fake.status = ""
    os.mkdir(os.path.join(b25.path, ".git", "rebase-merge"))
    assert (
        asyncio.run(workspaces_mod.dispatch(b25, ch, "review", me=None))
        == "b25: a rebase is in progress"
    )
    fake.windows = None
    assert (
        asyncio.run(workspaces_mod.dispatch(b25, ch, "review", me=None))
        == "tmux is not installed or did not answer"
    )
    assert not fake.git("fetch")
    assert gm.ASSIGNED == {}


def test_backpick_dispatch_branches_off_the_target_in_its_own_workspace(ws_env):
    fake = ws_env
    chs = _ws_changes()
    b24 = gm.WORKSPACES[2]
    err = asyncio.run(
        workspaces_mod.dispatch(
            b24, chs[138557], "backpick", me="me", pool=list(chs.values()), target="2.4.0"
        )
    )
    assert err is None
    # picked from the 2.5.0 pick, onto a sandbox branch made from origin/2.4.0
    assert fake.git("fetch") == [
        ("fetch", "origin", "refs/changes/02/141902/1"),
        ("fetch", "origin", "2.4.0"),
    ]
    assert fake.git("checkout") == [
        ("checkout", "-B", "sandbox/me/2.4.0/CMK-12345", "origin/2.4.0")
    ]
    command = next(c for c in fake.calls if c[:2] == ("tmux", "new-session"))[-1]
    assert "werk cherry-pick" in command and "abc123" in command
    assert "the topic sandbox/me/2.4.0/CMK-12345" in command
    assert "--setting-sources" not in command and not fake.git("diff")  # origin/2.4.0
    assert gm.ASSIGNED["b24"] | {"started": 0} == {
        "num": 138557,
        "ps": 3,
        "task": "backpick",
        "branch": "2.4.0",
        "subject": chs[138557]["subject"],
        "started": 0,
    }


def test_poll_reads_the_hooks_and_drops_a_session_that_ended(ws_env):
    fake = ws_env
    gm.ASSIGNED.update({"m1": {"num": 1, "started": 100.0}, "b25": {"num": 2, "started": 100.0}})
    fake.windows = {"m1"}
    os.makedirs(gm.WORKSPACE_STATE_DIR)
    with open(gm.hook_path("m1"), "w") as f:
        json.dump({"state": "waiting", "message": "Claude needs your permission", "ts": 200}, f)
    states = asyncio.run(workspaces_mod.poll())
    assert states["m1"] == ("waiting", "Claude needs your permission")
    assert states["b25"] == ("free", "")  # its window is gone
    assert states["b24"] == ("free", "")
    assert "b25" not in gm.ASSIGNED
    assert gm.working_on() == {1: ("m1", "waiting")}
    # a hook file from the task before the current one doesn't count
    gm.ASSIGNED["m1"]["started"] = 300.0
    assert gm.state_of("m1") == ("busy", "")


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        ([{"hook_event_name": "UserPromptSubmit"}], "busy"),
        ([{"hook_event_name": "Notification", "message": "needs your permission"}], "waiting"),
        ([{"hook_event_name": "Stop"}], "done"),
        ([{"hook_event_name": "Stop", "background_tasks": []}], "done"),
        (
            [
                {
                    "hook_event_name": "Stop",
                    "background_tasks": [{"id": "a1", "type": "subagent", "status": "running"}],
                },
            ],
            "busy",
        ),
        (  # a task that is through doesn't keep it busy: nothing would wake it again
            [
                {
                    "hook_event_name": "Stop",
                    "background_tasks": [
                        {"id": "a1", "type": "subagent", "status": "completed"},
                        {"id": "t1", "type": "shell", "status": "killed"},
                    ],
                },
            ],
            "done",
        ),
        (  # not "needs you": it waits for its background work
            [
                {"hook_event_name": "Stop", "background_tasks": [{"id": "t1", "type": "shell"}]},
                {"hook_event_name": "Notification", "message": "Claude is waiting for your input"},
            ],
            "busy",
        ),
        (  # interrupted (no Stop): the reminder means it waits for you
            [
                {"hook_event_name": "UserPromptSubmit"},
                {"hook_event_name": "Notification", "message": "Claude is waiting for your input"},
            ],
            "waiting",
        ),
        (  # the background agent reports back, the session works on and stops for good
            [
                {"hook_event_name": "Stop", "background_tasks": [{"id": "a1"}]},
                {"hook_event_name": "UserPromptSubmit"},
                {"hook_event_name": "Stop", "background_tasks": []},
            ],
            "done",
        ),
        (
            [
                {"hook_event_name": "Stop"},
                {"hook_event_name": "Notification", "message": "Claude is waiting for your input"},
            ],
            "done",
        ),
        (
            [
                {"hook_event_name": "Notification", "message": "needs your permission"},
                {"hook_event_name": "PostToolUse"},
            ],
            "busy",
        ),
    ],
)
def test_ws_hook_writes_the_session_state(tmp_path, events, expected):
    import subprocess
    import sys

    for event in events:
        subprocess.run(
            [sys.executable, "-I", gm.HOOK_SCRIPT, str(tmp_path)],
            input=json.dumps(event),
            text=True,
            env={**os.environ, "GMINE_WS": "m1"},
            check=True,
        )
    assert json.loads((tmp_path / "m1.json").read_text())["state"] == expected


def test_ws_hook_names_the_background_work_it_waits_for(tmp_path):
    import subprocess
    import sys

    for event in (
        {
            "hook_event_name": "Stop",
            "background_tasks": [{"id": "a1", "type": "subagent", "description": "review"}],
        },
        {"hook_event_name": "PostToolUse", "agent_id": "a1"},  # the subagent at work
    ):
        subprocess.run(
            [sys.executable, "-I", gm.HOOK_SCRIPT, str(tmp_path)],
            input=json.dumps(event),
            text=True,
            env={**os.environ, "GMINE_WS": "m1"},
            check=True,
        )
    report = json.loads((tmp_path / "m1.json").read_text())
    assert report["state"] == "busy"
    assert report["message"] == "waiting for 1 background task(s): review"


def test_e_sends_the_change_to_the_free_workspace_of_its_branch(ws_env):
    fake = ws_env

    async def body(app, pilot):
        t = app.query_one("#tbl-mine", gm.ChangeTable)
        n = t.current_change()["number"]
        await pilot.press("e")
        assert await wait_until(pilot, lambda: isinstance(app.screen, gm.PickScreen))
        assert app.screen.options[0] == (gm.TASKS["review"], "review")
        await pilot.press("enter")
        assert await wait_until(pilot, lambda: "m1" in gm.ASSIGNED)
        assert gm.ASSIGNED["m1"]["num"] == n
        assert await wait_until(pilot, lambda: "🔧" in t.get_cell(str(n), col(t, "!")).plain)
        assert "🔧1" in app._status_suffix()
        assert any(c[:2] == ("tmux", "new-session") for c in fake.calls)

    run(body)


def test_ctrl_e_lists_the_workspaces_and_releases_one(ws_env):
    fake = ws_env
    gm.ASSIGNED["m1"] = {"num": 141418, "task": "review", "subject": "s", "started": 1.0}
    fake.windows = {"m1"}
    os.makedirs(gm.WORKSPACE_STATE_DIR)
    with open(gm.hook_path("m1"), "w") as f:
        json.dump({"state": "done", "message": "", "ts": 2.0}, f)

    async def body(app, pilot):
        assert await wait_until(pilot, lambda: gm.LIVE.get("m1", ("", ""))[0] == "done")
        assert "🔔1" in app._status_suffix()
        await pilot.press("ctrl+e")
        assert await wait_until(pilot, lambda: isinstance(app.screen, gm.WorkspacesScreen))
        text = gm.workspace_text(app.screen.rows[0]).plain
        assert "m1" in text and "#141418 review" in text and "done" in text
        await pilot.press("x")
        assert await wait_until(pilot, lambda: isinstance(app.screen, gm.ConfirmScreen))
        await pilot.press("y")
        assert await wait_until(pilot, lambda: "m1" not in gm.ASSIGNED)
        assert ("tmux", "kill-window", "-t", "=gmine-ws:m1") in fake.calls

    run(body)


def test_a_clicked_workspace_notification_opens_the_list(ws_env):
    async def body(app, pilot):
        with open(gm.FOCUS_FILE, "w") as f:
            f.write("ws:m1\n")
        assert await wait_until(pilot, lambda: isinstance(app.screen, gm.WorkspacesScreen))

    run(body)


def test_a_workspace_takes_one_change_at_a_time_while_it_is_set_up(ws_env):
    fake = ws_env
    chs = _ws_changes()
    m1 = gm.WORKSPACES[0]

    async def both():
        fake.fetch_gate = asyncio.Event()
        first = asyncio.create_task(workspaces_mod.dispatch(m1, chs[141418], "review", me=None))
        for _ in range(5):  # the first one is waiting in its fetch now
            await asyncio.sleep(0)
        # without the reservation it would wait in the same fetch: fail, don't hang
        second = await asyncio.wait_for(
            workspaces_mod.dispatch(m1, chs[138557], "review", me=None), 2
        )
        fake.fetch_gate.set()
        return await first, second

    first, second = asyncio.run(both())
    assert first is None
    assert second == "m1 is being set up for another change"
    assert fake.git("fetch") == [("fetch", "origin", "refs/changes/18/141418/5")]
    assert gm.ASSIGNED["m1"]["num"] == 141418 and not gm.PENDING


def test_poll_keeps_a_session_started_while_it_looked_and_when_tmux_is_mute(ws_env):
    fake = ws_env
    # dispatch finishes while poll's tmux list-windows runs: that list predates it
    fake.on_list = lambda: gm.ASSIGNED.setdefault("m1", {"num": 1, "started": time.time() + 1})
    asyncio.run(workspaces_mod.poll())
    assert "m1" in gm.ASSIGNED
    fake.on_list = None
    fake.list_rc = 124  # tmux did not answer: no answer is not "no windows"
    gm.ASSIGNED["m1"]["started"] = 0.0
    asyncio.run(workspaces_mod.poll())
    assert "m1" in gm.ASSIGNED


def test_release_only_kills_a_window_that_exists(ws_env):
    fake = ws_env
    gm.ASSIGNED["b2"] = {"num": 1, "started": 1.0}
    fake.windows = {"b25"}  # b2's Claude has exited; b2 would prefix-match b25
    asyncio.run(workspaces_mod.release("b2"))
    assert not any(c[:2] == ("tmux", "kill-window") for c in fake.calls)
    assert "b2" not in gm.ASSIGNED


def test_select_agent_config_paths_under_claude_known_names_or_named_by_settings():
    settings = '{"hooks": {"Stop": [{"command": "$CLAUDE_PROJECT_DIR/scripts/hook.sh"}]}}'
    changed = [
        "cmk/gui/x.py",
        ".claude/settings.json",
        "packages/a/.claude/skills/s/SKILL.md",
        "packages/a/CLAUDE.md",
        ".mcp.json",
        "scripts/hook.sh",
        "scripts/other.sh",
    ]
    assert gm.select_agent_config_paths(changed, settings) == changed[1:6]


SETTINGS, MCP, MEMORY = ".claude/settings.json", ".mcp.json", "CLAUDE.md"


@pytest.mark.parametrize(
    "changed, shown, restricted",
    [
        ("cmk/x.py\n", {SETTINGS: '{"hooks": {}}'}, False),
        ("cmk/x.py\0.claude/settings.json\0", {}, True),
        (".claude/skills/\u00e4/SKILL.md\0", {}, True),  # git would quote it
        # a warning (stderr) ahead of the first path
        ("warning: multiple merge bases\n.claude/settings.json\0", {}, True),
        ("tools/hook.py\n", {SETTINGS: '{"command": "python3 tools/hook.py"}'}, True),
        ("tools/mcp.py\0", {MCP: '{"mcpServers": {"x": {"args": ["tools/mcp.py"]}}}'}, True),
        ("AGENTS.md\0", {MEMORY: "AGENTS.md"}, True),  # CLAUDE.md -> AGENTS.md
        ("AGENTS.md\0", {MEMORY: "# Rules\n\nSee @AGENTS.md"}, True),
        ("docs/x.md\0", {f".claude/{MEMORY}": "Read @../docs/x.md first"}, True),
        # a path the prose only mentions is no import
        ("pyproject.toml\0", {MEMORY: "Versions live in pyproject.toml."}, False),
    ],
)
def test_someone_elses_change_touching_agent_config_gets_user_settings_only(
    ws_env, changed, shown, restricted
):
    ws_env.changed = (0, changed)
    ws_env.shown = {f"FETCH_HEAD:{path}": (0, text) for path, text in shown.items()}
    ch = _ws_changes()[141418]
    assert asyncio.run(workspaces_mod.dispatch(gm.WORKSPACES[0], ch, "review", me="x")) is None
    command = next(c for c in ws_env.calls if c[:2] == ("tmux", "new-session"))[-1]
    assert ("claude --setting-sources user --settings " in command) is restricted


def test_without_an_answer_from_git_the_change_is_restricted(ws_env):
    ws_env.changed = (128, "bad revision")
    asyncio.run(workspaces_mod.dispatch(gm.WORKSPACES[0], _ws_changes()[141418], "review", me="x"))
    command = next(c for c in ws_env.calls if c[:2] == ("tmux", "new-session"))[-1]
    assert "claude --setting-sources user --settings " in command


def test_claude_local_md_imports_count_too(ws_env):
    m1 = gm.WORKSPACES[0]
    with open(os.path.join(m1.path, "CLAUDE.local.md"), "w") as f:
        f.write("# Mine\n\n@notes/me.md and pyproject.toml\n")
    for changed, restricted in (("notes/me.md\0", True), ("pyproject.toml\0", False)):
        ws_env.calls.clear()
        gm.ASSIGNED.clear()
        ws_env.windows = set()
        ws_env.changed = (0, changed)
        asyncio.run(workspaces_mod.dispatch(m1, _ws_changes()[141418], "review", me="x"))
        command = next(c for c in ws_env.calls if c[:2] == ("tmux", "new-session"))[-1]
        assert ("claude --setting-sources user --settings " in command) is restricted


def test_a_linked_claude_local_md_counts_its_target(ws_env):
    m1 = gm.WORKSPACES[0]
    with open(os.path.join(m1.path, "AGENTS.md"), "w") as f:
        f.write("# Rules\n\nBe brief.\n")
    os.symlink("AGENTS.md", os.path.join(m1.path, "CLAUDE.local.md"))
    ws_env.changed = (0, "AGENTS.md\0")
    asyncio.run(workspaces_mod.dispatch(m1, _ws_changes()[141418], "review", me="x"))
    command = next(c for c in ws_env.calls if c[:2] == ("tmux", "new-session"))[-1]
    assert "claude --setting-sources user --settings " in command


def test_settings_local_json_counts_as_the_clones_settings(ws_env):
    m1 = gm.WORKSPACES[0]
    os.mkdir(os.path.join(m1.path, ".claude"))
    with open(os.path.join(m1.path, ".claude", "settings.local.json"), "w") as f:
        f.write('{"statusLine": {"command": "tools/status.sh"}}')
    ws_env.changed = (0, "tools/status.sh\n")
    asyncio.run(workspaces_mod.dispatch(m1, _ws_changes()[141418], "review", me="x"))
    command = next(c for c in ws_env.calls if c[:2] == ("tmux", "new-session"))[-1]
    assert "claude --setting-sources user --settings " in command


def test_own_change_keeps_the_project_settings(ws_env):
    ws_env.changed = (0, ".claude/settings.json\n")  # yours: trusted anyway
    ch = _ws_changes()[141418]
    err = asyncio.run(workspaces_mod.dispatch(gm.WORKSPACES[0], ch, "review", me="benjamin.knapp"))
    assert err is None
    command = next(c for c in ws_env.calls if c[:2] == ("tmux", "new-session"))[-1]
    assert command.startswith("env GMINE_WS=m1 claude --settings ")


def test_backpick_refuses_to_reset_a_branch_with_commits_of_its_own(ws_env):
    # checkout -B would leave an earlier, unpushed pick in the reflog only
    ws_env.ahead = "2\n"
    chs = _ws_changes()
    err = asyncio.run(
        workspaces_mod.dispatch(
            gm.WORKSPACES[2],
            chs[138557],
            "backpick",
            me="me",
            pool=list(chs.values()),
            target="2.4.0",
        )
    )
    assert err == (
        "b24: sandbox/me/2.4.0/CMK-12345 has 2 commit(s) not on origin/2.4.0"
        f"; to start over: git -C {gm.WORKSPACES[2].path} checkout --detach"
        f" && git -C {gm.WORKSPACES[2].path} branch -D sandbox/me/2.4.0/CMK-12345"
    )
    assert not ws_env.git("checkout") and gm.ASSIGNED == {}
    # counted by patch: a pick merged under another SHA is no commit of its own
    assert ws_env.git("rev-list")[0][2:4] == ("--cherry-pick", "--right-only")
    ws_env.ahead = "0\n"
    err = asyncio.run(
        workspaces_mod.dispatch(
            gm.WORKSPACES[2],
            chs[138557],
            "backpick",
            me="me",
            pool=list(chs.values()),
            target="2.4.0",
        )
    )
    assert err is None
    assert ws_env.git("checkout") == [
        ("checkout", "-B", "sandbox/me/2.4.0/CMK-12345", "origin/2.4.0")
    ]
