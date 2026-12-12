# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="arg-type"
# mypy: disable-error-code="assignment"
# mypy: disable-error-code="comparison-overlap"
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="explicit-override"
# mypy: disable-error-code="method-assign"
# mypy: disable-error-code="misc"
# mypy: disable-error-code="redundant-expr"
# mypy: disable-error-code="type-arg"
# mypy: disable-error-code="unreachable"

"""The change table, the diff view and the other widgets the app is built from."""

from __future__ import annotations

import functools
import inspect
import time
from collections.abc import Awaitable, Callable, Iterator
from typing import cast, Protocol, TYPE_CHECKING

from rich.segment import Segment
from rich.text import Text
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.geometry import Size
from textual.message_pump import MessagePump
from textual.scroll_view import ScrollView
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import DataTable, Static

from ._changes import (
    arch_watch_ask,
    arch_watch_ledger,
    backports_in,
    branch_locked,
    chain_blocks,
    effective_gate,
    ell,
    family_origin,
    gogootter_ask,
    lock_project,
    needs_reviewer,
    order_chains,
    reviewers_cell,
    stale_parents,
    tally,
)
from ._config import (
    AI_LABEL,
    AI_PROJECTS,
    HANDS_OFF_MARK,
    HIDEABLE_COLUMNS,
    MCV_COLUMN,
    MCV_LABEL,
    MORE_KEY,
    OWNER_COLUMN,
    PAGE_SIZE,
    remap_keys,
    RUNNING_MARK,
    TICKET_RE,
    UI_HIDE_COLUMNS,
)
from ._render import (
    age_cell,
    CHIP_GATE,
    CHIP_NEG,
    CHIP_POS,
    CHIP_WIP,
    ci_chips,
    CRASH_RE,
    short_topic,
    vote_cell,
)
from ._state import (
    alerts,
    auto_nums,
    AUTO_PRIMED,
    automation_locks,
    hands_off,
    LAYOUT,
    save_layout,
    TRIAGE,
    watched_nums,
)
from ._workspaces import NEEDS_YOU, working_on

if TYPE_CHECKING:
    from textual import events
    from textual.selection import Selection


class GmineAppLike(Protocol):
    """What widgets and screens use of the GmineApp, without importing it (import cycle)."""

    _locked_branches: set[str]
    _search_modal: object | None
    _stale_rows: set[int]

    def _auto_snooze_commented(self, nums: list[int]) -> None: ...
    def _do_copy(self, value: str) -> None: ...
    def _each_table(self) -> Iterator[tuple[str, ChangeTable]]: ...
    def _my_username(self) -> str | None: ...
    def _reapply_current(self) -> None: ...
    async def _set_reviewer_attention(self, nums: list[int], user: str, add: bool) -> None: ...
    def _vid(self) -> str: ...
    def focus_tabs(self) -> None: ...
    def notify(self, message: str, *, markup: bool = False, **kwargs: object) -> None: ...
    def paint_local_votes(self, nums: list, labels: dict) -> None: ...
    def push_screen(
        self, screen: object, callback: Callable[..., object] | None = None, /
    ) -> object: ...
    def to_clipboard(self, text: str) -> str: ...
    def trigger_load_more(self, vid: str) -> None: ...


class InGmine(MessagePump):
    """For gmine's widgets and screens that call into the app: `self.gmine` is `self.app`
    typed as the GmineApp it is."""

    @property
    def gmine(self) -> GmineAppLike:
        return cast(GmineAppLike, self.app)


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
        self._keep: list[int] | None = None  # cell positions shown (None: all), see on_mount

    def on_mount(self) -> None:
        self.cursor_foreground_priority = "renderable"  # keep cell colors on the cursor row
        heads = ["CR"]
        if OWNER_COLUMN:
            heads.append("O")
        if MCV_COLUMN:  # MCV sits right of the Owner column
            heads.append("MCV")
        if AI_PROJECTS:
            heads.append("AI")
        heads.append("V")
        votehdr = "".join(s.center(4) for s in heads)
        cols = ["✓", "!", "", "State", "#", "CI", votehdr, "PS", "C", "Age"]
        if self.show_owner:  # review / cc tabs: who owns the change
            cols.append("Submitter")
        cols += ["Reviewers", "Repo", "Branch", "Topic", "Subject"]
        # `[ui] hide_columns`: _row still builds every cell and drops the hidden ones by
        # position, so the cell code stays one list whatever is shown
        hidden = {HIDEABLE_COLUMNS[n] for n in UI_HIDE_COLUMNS}
        self._keep = [i for i, c in enumerate(cols) if c not in hidden] if hidden else None
        keys = self.add_columns(*(c for c in cols if c not in hidden))
        self._sel_col = keys[0]
        self._col_keys = list(keys)

    def _sel_cell(self, n: int) -> Text:
        """The indicator column: ✓ when selected, else ⏳ when a refresh of it timed out."""
        if n in self.selected:
            return Text("✓", style="bold green")
        try:
            stale = n in self.gmine._stale_rows
        except Exception:
            stale = False
        return Text("⏳", style="yellow") if stale else Text(" ")

    def _paint_sel(self, n: int) -> None:
        try:
            self.update_cell(str(n), self._sel_col, self._sel_cell(n))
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
            # a patched cell may outgrow its column (🚫🤖 next to !): without update_width
            # Textual keeps the old width and draws the cell blank until a full rebuild
            self.update_cell(str(n), key, cell, update_width=True)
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
        comm = Text()  # fixed slots: 💬theirs 💭mine ✓resolved ✎draft 🦦gogootter 📐arch
        comm.append(f"💬{theirs:<2}" if theirs else "    ", style="yellow")
        comm.append(f"💭{mine:<2}" if mine else "    ", style="dim cyan")
        comm.append(f"✓{res:<2}" if res else "   ", style="green")
        comm.append("✎" if ex.get("drafts") else " ", style="bold magenta")
        ask = gogootter_ask(ch)  # an @gogootter on the current patchset, not yet answered
        comm.append("🦦" if ask else "  ", style="dim" if ask == "stale" else "")
        # your @arch-watch on the current patchset, its review not done yet
        arch = arch_watch_ask(ch, self._me(), arch_watch_ledger())
        comm.append("📐" if arch else "  ", style="dim" if arch == "stale" else "")
        gstate = effective_gate(ch)  # own or chain-head's gated run state
        if ch.get("status") == "ABANDONED":
            scell = Text(" abandoned ", style=f"black on {CHIP_WIP[alt]}")
        elif ch.get("status") == "MERGED":
            scell = Text(" merged ", style=f"black on {CHIP_POS[alt]}")
        elif conflict:
            scell = Text(" conflict ", style=f"bold white on {CHIP_NEG[alt]}")
        elif ex.get("werk_outdated"):  # the werk names an already released version
            scell = Text(" werk ", style=f"bold white on {CHIP_NEG[alt]}")
        elif gstate == "pending":  # triggered via comment, cascade not started yet
            scell = Text(" submitted ", style=f"bold black on {CHIP_WIP[alt]}")
        elif gstate == "run":  # cascade actually running, in flight
            scell = Text(" gating ", style=f"bold black on {CHIP_WIP[alt]}")
        elif gstate == "fail":  # medium-chain run went red — re-trigger
            scell = Text(" gate✗ ", style=f"bold white on {CHIP_NEG[alt]}")
        elif ex.get("state") == "WIP":
            scell = Text(" WIP ", style=f"black on {CHIP_WIP[alt]}")
        elif stale_parents(ch):  # on an old parent patchset: [s] refuses it until [R]
            scell = Text(" rebase ", style=f"bold white on {CHIP_NEG[alt]}")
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
        if not AI_PROJECTS:
            acell = Text("")
        # a change without a project (sample data) is the connection's, as for the locks
        elif str(ch.get("project") or lock_project()).removesuffix(".git") not in AI_PROJECTS:
            acell = Text("    ")  # no AI review in this repo: blank, but aligned
        else:
            acell = vote_cell(tally(ch, AI_LABEL), alt)
        votes = Text.assemble(
            vote_cell(tally(ch, "Code-Review"), alt),
            ocell,
            mcell,
            acell,
            vote_cell(tally(ch, "Verified"), alt),
        )
        sel = self._sel_cell(n)
        pool = getattr(self, "_pool_memo", None)  # render_rows gathered it once
        if pool is None:
            pool = self._family_pool()  # the 🍒/↴n link, and what exempts 👤 below
        att = Text()
        if n in alerts():  # an armed watch fired here and you haven't looked
            att.append("▌", style="bold red")
        if n in auto_nums():  # yellow: its gates passed once, it goes in next reload
            att.append("🚀", style="on yellow" if n in AUTO_PRIMED else "")
        elif n in watched_nums():
            att.append("⏰", style="bold magenta")
        if n in TRIAGE["pinned"]:
            att.append("📌", style="bold yellow")
        if n in hands_off():
            att.append(HANDS_OFF_MARK, style="bold")
        elif n in automation_locks():  # a workflow is on it (its whole chain is locked)
            att.append(RUNNING_MARK, style="bold cyan")
        if workspace := working_on().get(n):  # a local Claude session: 🔔 when it needs you
            att.append("🔔" if workspace[1] in NEEDS_YOU else "🔧")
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
        # 💥: a `Crash-Group-ID:` trailer — the change fixes a crash report (X opens it)
        crash = bool(CRASH_RE.search(ch.get("commitMessage") or ""))
        subject = (
            ("🔧 " if werk else "")
            + ("🎫 " if ticket else "")
            + ("💥 " if crash else "")
            + ch.get("subject", "")
        )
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
        return [cells[i] for i in self._keep] if self._keep is not None else cells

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

    Inside a container with the `below` class (the list view's stacked layout,
    `detail_position`) the handle is a row instead: it drags vertically, writes the
    pane's *height*, and saves it under `below_key` — a height and a width are not the
    same number, so neither layout clobbers the other's.
    """

    ALLOW_SELECT = False  # a drag here resizes, it doesn't select text
    DEFAULT_CSS = """
    Splitter { width: 1; height: 1fr; background: $panel; color: $panel-lighten-2; }
    Splitter:hover { background: $accent 40%; }
    Splitter.-drag { background: $accent; }
    """
    GLYPH = "│"
    GLYPH_V = "─"
    MIN_W = 8  # no pane may be dragged narrower than this
    KEEP = 20  # ...nor may it leave the rest of the row less than this
    MIN_H, KEEP_H = 3, 5  # the same two limits in rows, for a stacked layout

    def __init__(
        self,
        target: str,
        grows: str = "left",
        *,
        key: str = "",
        pct: bool = False,
        apply: str = "",
        id: str | None = None,
        below_key: str = "",
    ) -> None:
        super().__init__(id=id)
        self.target = target  # selector of the pane this handle measures
        self.apply = apply or target  # ...and of every pane the new width is written to
        self.sign = 1 if grows == "left" else -1
        self.key_w = key  # layout.json key ("" = a width worth saving it isn't)
        self.below_key = below_key  # ...and for the pane's height when stacked
        self.pct = pct  # size in % of the row rather than in cells
        self._grab: tuple[int, int] | None = None  # (screen pos, pane size) at mouse-down

    @property
    def vertical(self) -> bool:
        """Stacked panes: the handle is a row and the pane grows downwards-up."""
        parent = self.parent
        return isinstance(parent, Widget) and parent.has_class("below")

    @property
    def key(self) -> str:
        return self.below_key if self.vertical else self.key_w

    def render_line(self, y: int) -> Strip:
        if self.vertical:
            return Strip([Segment(self.GLYPH_V * self.size.width, self.rich_style)])
        return Strip([Segment(self.GLYPH, self.rich_style)])

    def _pane(self) -> Widget | None:
        try:
            return self.screen.query_one(self.target)
        except Exception:
            return None

    def on_mount(self) -> None:
        if self.key in LAYOUT:
            self._write(LAYOUT[self.key])

    def relayout(self) -> None:
        """The container just switched orientation: drop the size written for the old
        one (an inline width would pin a stacked pane, an inline height a side pane)
        and put back what was saved for the new one."""
        for pane in self.screen.query(self.apply):
            pane.styles.width = None
            pane.styles.height = None
        if self.key in LAYOUT:
            self._write(LAYOUT[self.key])
        self.refresh()

    def _write(self, val: str) -> None:
        size = f"{val}%" if self.pct else int(val)
        for pane in self.screen.query(self.apply):
            if self.vertical:
                pane.styles.height = size
            else:
                pane.styles.width = size

    def on_mouse_down(self, event: events.MouseDown) -> None:
        pane = self._pane()
        if pane is None:
            return
        if self.vertical:
            self._grab = (event.screen_y, pane.size.height)
        else:
            self._grab = (event.screen_x, pane.size.width)
        self.capture_mouse()
        self.add_class("-drag")
        event.stop()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._grab is None:
            return
        x0, w0 = self._grab
        pos = event.screen_y if self.vertical else event.screen_x
        self._resize(w0 + self.sign * (pos - x0))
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
            pane.styles.height = None
        if LAYOUT.pop(self.key, None) is not None:
            save_layout()
        what = "height" if self.vertical else "width"
        self.app.notify(f"pane {what} reset to the config default", timeout=2)
        event.stop()

    def _resize(self, cells: int) -> None:
        pane = self._pane()
        if pane is None:
            return
        parent = pane.parent
        if self.vertical:
            row = (
                parent.size.height if isinstance(parent, Widget) else 0
            ) or self.screen.size.height
            lo, keep = self.MIN_H, self.KEEP_H
        else:
            row = (parent.size.width if isinstance(parent, Widget) else 0) or self.screen.size.width
            lo, keep = self.MIN_W, self.KEEP
        cells = max(lo, min(cells, max(lo, row - keep)))
        val = max(10, min(80, round(cells * 100 / max(1, row)))) if self.pct else cells
        self._write(val)
        if self.key:
            LAYOUT[self.key] = val
