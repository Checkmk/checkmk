# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="arg-type"
# mypy: disable-error-code="assignment"
# mypy: disable-error-code="comparison-overlap"
# mypy: disable-error-code="explicit-override"
# mypy: disable-error-code="misc"
# mypy: disable-error-code="mutable-override"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="no-untyped-call"
# mypy: disable-error-code="redundant-expr"
# mypy: disable-error-code="type-arg"
# mypy: disable-error-code="unreachable"
# mypy: disable-error-code="unused-awaitable"
# mypy: disable-error-code="unused-coroutine"

"""The modal screens: diff and comments, votes, prompts, pickers, history, help."""

from __future__ import annotations

import asyncio
import re
import time
from typing import cast, TYPE_CHECKING

from cmk_dev_lib.gerrit.client import gerrit_time
from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.text import Text
from textual import events, on, work
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.suggester import Suggester, SuggestFromList
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    LoadingIndicator,
    SelectionList,
    Static,
    TextArea,
)
from trickkiste import tui_widgets as trickkiste_widgets

from ._changes import (
    build_threads,
    changed_files,
    cur_ps,
    ell,
    fetch_comments,
    file_label,
    gerrit_query,
    gerrit_url,
    PATCHSET_LEVEL,
    rest_file_list,
    thread_unresolved,
)
from ._config import (
    CFG,
    CI_BOT,
    CI_TRIGGER,
    COMMENT_MAX_LINES,
    COMMENT_MD_LIMIT,
    DEFAULT_SEARCH,
    FAKE,
    GATED_SUBMIT_COMMENT,
    HL_FULL_LIMIT,
    LABEL_ABBR,
    MCV_COLUMN,
    MCV_LABEL,
    OWNER_COLUMN,
    OWNER_LABEL,
    remap_keys,
    UI_COMMENTS_W,
    UI_FILES_W,
)
from ._desktop import open_url
from ._diff import (
    ADD_WORD,
    assemble_diff_line,
    collapse_entries,
    DEL_WORD,
    DIFF_GUTTER,
    file_diff,
    highlight_full,
    side_by_side,
    word_ranges,
)
from ._net import gerrit, NET
from ._render import age_cell, ClickableMarkdown, copy_options, linkify_md, mention_md
from ._sample import FAKE_COMMENTS
from ._state import (
    ack_alerts,
    AUTO_PRIMED,
    AUTO_WAITING,
    EVENT_LOG,
    load_search_history,
    refresh_alerts,
    save_events,
    save_watches,
    watch_label,
    WATCHES,
)
from ._widgets import ChangeTable, DiffView, InGmine, screen_safe, Splitter

if TYPE_CHECKING:
    from textual.app import ComposeResult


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
                    self._emphasize_words(lt, left[1], right[1], DEL_WORD, which=0)
                    self._emphasize_words(rt, left[1], right[1], ADD_WORD, which=1)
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
        md = DIFF_GUTTER.match(line.plain)
        dm = DIFF_GUTTER.match(del_text)
        am = DIFF_GUTTER.match(add_text)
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
                    await (await gerrit()).reviewed_files(self.num, revision=self.target)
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
                for items in FAKE_COMMENTS.values():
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
                await (await gerrit()).save_draft(self.num, body, revision=ps, draft_id=draft["id"])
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
        try:
            await (await gerrit()).set_reviewed(
                self.num, path, reviewed=state, revision=self.target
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
                        FAKE_COMMENTS.setdefault(file, []).append(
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
                        await (await gerrit()).save_draft(self.num, body)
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
                FAKE_COMMENTS.setdefault(self.cur_file, []).append(
                    {
                        "id": f"draft-{len(FAKE_COMMENTS.get(self.cur_file, []))}",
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
                await (await gerrit()).save_draft(self.num, body)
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
                for items in FAKE_COMMENTS.values():
                    for c in items:
                        c["is_draft"] = False
            else:
                await (await gerrit()).review(self.num, {"drafts": "PUBLISH_ALL_REVISIONS"})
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
                for path in list(FAKE_COMMENTS):
                    FAKE_COMMENTS[path] = [c for c in FAKE_COMMENTS[path] if not c.get("is_draft")]
            else:
                gerrit_ = await gerrit()
                for items in (await gerrit_.drafts(self.num)).values():
                    for c in items:
                        await gerrit_.delete_draft(
                            self.num, c["id"], revision=c.get("patch_set", self.ps)
                        )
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
        url = gerrit_url(self.num, self.change.get("project"))
        open_url(f"{url}/{self.target}/{self.cur_file}{anchor}")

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

    return " ".join(f"{LABEL_ABBR.get(k, k)} {fmt(v)}" for k, v in labels.items())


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
    cur = cur_ps(change)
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
            await (await gerrit()).review(self.change["number"], {"labels": labels})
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
            await (await gerrit()).submit(self.change["number"])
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
                data = await (await gerrit()).suggest_reviewers(self.num, value, limit=8)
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
        data = await (await gerrit()).accounts(part, limit=8, options=["DETAILS"])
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
                data = await (await gerrit()).accounts(part, limit=8, options=["DETAILS"])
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
        self,
        prompt: str,
        suggester: Suggester | None = None,
        hint: str = "",
        value: str = "",
        allow_empty: bool = False,
    ) -> None:
        super().__init__()
        self.prompt = prompt
        self.suggester = suggester
        self.hint = hint
        self.value = value
        self.allow_empty = allow_empty  # Enter on an empty line returns "", Escape None
        self._answered = False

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
        value = event.value.strip()
        self._answer(value if value or self.allow_empty else None)

    async def action_dismiss(self, result: object = None) -> None:
        self._answer(None)

    def _answer(self, result: str | None) -> None:
        # a second Enter (or an Escape) still queued after the first answer would pop
        # the screen underneath: "Can't pop screen; there must be at least one screen"
        if self._answered:
            return
        self._answered = True
        self.dismiss(result)


class PresetInputScreen(InputScreen):
    """An InputScreen whose presets fill the line with Up/Down, to be adjusted before
    Enter, and complete as you type (Tab accepts). Enter on an empty line returns "".
    The presets are listed under the line, the one Up/Down last filled in marked."""

    # a screen's own type selector doesn't reach its subclass: InputScreen's
    # `align: center middle` left this one in the top-left corner
    CSS = InputScreen.CSS + "PresetInputScreen { align: center middle; }"

    def __init__(self, prompt: str, presets: list[str], hint: str = "", value: str = "") -> None:
        suggester = SuggestFromList(presets, case_sensitive=False) if presets else None
        super().__init__(prompt, suggester, hint=hint, value=value, allow_empty=True)
        self.presets = presets
        self._preset = -1

    def on_mount(self) -> None:
        super().on_mount()
        if self.presets:
            self.query_one("#ibox", Vertical).mount(Static(self._listing(), id="presets"))

    def _listing(self) -> Text:
        out = Text()
        for i, preset in enumerate(self.presets):
            if i:
                out.append("\n")
            on = i == self._preset
            out.append(f"{'›' if on else ' '} {preset}", style="bold" if on else "dim")
        return out

    def on_key(self, event: events.Key) -> None:
        if event.key in ("up", "down") and self.presets:
            step = 1 if event.key == "down" else -1
            self._preset = (self._preset + step) % len(self.presets)
            inp = self.query_one("#inp", Input)
            inp.value = self.presets[self._preset]
            inp.cursor_position = len(inp.value)
            self.query_one("#presets", Static).update(self._listing())
            event.prevent_default()
            event.stop()
            return
        super().on_key(event)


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


class ConfirmScreen(trickkiste_widgets.ConfirmScreen):
    """trickkiste's yes/no question, Yes in red (y / Enter on Yes, n / Esc); the arrow
    keys and Tab move between Yes and No."""

    # Screen-local, as in ChoiceScreen: app-namespaced focus keys are off in a modal.
    BINDINGS = [
        Binding("left", "focus_button('yes')", show=False),
        Binding("shift+tab", "focus_button('yes')", show=False),
        Binding("right", "focus_button('no')", show=False),
        Binding("tab", "focus_button('no')", show=False),
    ]

    def __init__(self, prompt: str) -> None:
        super().__init__(prompt, yes="Yes", no="No", variant="error")
        self.prompt = prompt

    def action_focus_button(self, button_id: str) -> None:
        self.query_one(f"#{button_id}", Button).focus()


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


WS_STATES = {  # state -> (glyph, words, style)
    "free": ("○", "free", "dim"),
    "busy": ("●", "busy", "cyan"),
    "waiting": ("◐", "needs you", "bold yellow"),
    "done": ("✓", "done: look, then release", "bold green"),
}


def workspace_text(row: dict) -> Text:
    """One workspace in the `ctrl+e` list: state, name, branch, task, what it said last."""
    glyph, words, style = WS_STATES.get(row["state"], ("?", row["state"], ""))
    t = Text()
    t.append(f"{glyph} ", style=style)
    t.append(f"{row['name']}", style="bold")
    t.append(f"  {row['branch']}  ", style="magenta")
    job = row.get("job")
    if job:
        t.append(f"#{job.get('num')} ", style="bold")
        t.append(f"{job.get('task', '')} · ")
        t.append(words, style=style)
        started = float(job.get("started") or 0)
        if started:
            t.append(f" · {age_cell({'lastUpdated': int(started)}).plain}", style="dim")
        t.append(f"\n  {job.get('subject', '')[:80]}", style="dim")
    else:
        t.append(words, style=style)
    if row.get("message"):
        t.append(f"\n  {row['message'][:90]}", style=style)
    t.append(f"\n  {row['path']}", style="dim")
    return t


class WorkspacesScreen(InGmine, ModalScreen):
    """The workspaces and what their Claude sessions do; returns (action, workspace):
    attach, release or open (the change)."""

    AUTO_FOCUS = "#wslist"
    CSS = """
    WorkspacesScreen { align: center middle; }
    #wsbox { width: 100; max-width: 96%; height: auto; max-height: 80%;
             border: thick $accent; background: $surface; padding: 1 2; }
    #wslist { height: auto; max-height: 100%; margin-top: 1; }
    #wslist > ListItem { height: auto; padding: 0 1; border-bottom: solid $panel-darken-1; }
    """
    BINDINGS = [
        Binding("escape", "dismiss", "Close"),
        Binding("x", "release", "Release"),
        Binding("g", "open", "Open the change"),
    ]

    def __init__(self, rows: list[dict]) -> None:
        super().__init__()
        self.rows = rows

    def compose(self) -> ComposeResult:
        with Vertical(id="wsbox"):
            yield Label(
                "Workspaces — Enter attach to its session · x release · g open the change · "
                "Esc close"
            )
            yield ListView(*[ListItem(Static(workspace_text(r))) for r in self.rows], id="wslist")

    def show(self, rows: list[dict]) -> None:
        """Repaint with fresh states (the app polls while this is open)."""
        self.rows = rows
        for item, row in zip(self.query("#wslist ListItem").results(ListItem), rows, strict=False):
            item.query_one(Static).update(workspace_text(row))

    def _row(self) -> dict | None:
        idx = self.query_one("#wslist", ListView).index
        return self.rows[idx] if idx is not None and idx < len(self.rows) else None

    @on(ListView.Selected, "#wslist")
    def _picked(self, event: ListView.Selected) -> None:
        if row := self._row():
            self.dismiss(("attach", row["name"]))

    def action_release(self) -> None:
        if (row := self._row()) and row.get("job"):
            self.dismiss(("release", row["name"]))

    def action_open(self) -> None:
        if (row := self._row()) and row.get("job"):
            self.dismiss(("open", row["name"]))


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
            await (await gerrit()).set_commit_message(self.change["number"], msg)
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
        "auto": "🚀",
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
        if kind == "watch" and rec.get("kind") == "auto":
            # 🚀 says what it is waiting for: "why hasn't it gone in yet" is the question
            primed = rec["num"] in AUTO_PRIMED
            row = Text("🚀 armed    ", style="black on yellow" if primed else "yellow")
            row.append(f"#{rec['num']} ".ljust(9), style="bold")
            waiting = AUTO_WAITING.get(rec["num"])
            if primed:
                row.append("goes in on the next reload — d calls it off", style="bold yellow")
            elif waiting:
                more = f" (+{len(waiting) - 1})" if len(waiting) > 1 else ""
                row.append(f"waiting: {ell(waiting[0], 44)}{more}", style="yellow")
            else:
                row.append(ell(rec.get("subject", ""), 60), style="dim")
            return row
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
            if rec.get("kind") == "auto":  # a 🚀 in its window must not still fire
                AUTO_PRIMED.pop(rec["num"], None)
                AUTO_WAITING.pop(rec["num"], None)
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
                    f"  {LABEL_ABBR.get(lab, lab)} {v:+d}",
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
        except TypeError, ValueError:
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


class GatesScreen(ModalScreen):
    """The otter workflows' commit gates: which producers' marks each consumer waits
    for before it fixes a commit (gogootter and the babysitters wait for arch-watch).
    Returns the chosen {consumer: [producer, …]}, or None on cancel."""

    AUTO_FOCUS = "#gates"
    CSS = """
    GatesScreen { align: center middle; }
    #gatesbox { width: 80; height: auto; max-height: 80%; border: thick $accent; background: $surface; padding: 1 2; }
    #gates { height: auto; max-height: 100%; margin: 1 0; }
    """
    BINDINGS = [Binding("escape", "dismiss", "Cancel"), Binding("s", "save", "Save")]

    def __init__(
        self, consumers: dict[str, str], producers: dict[str, str], gates: dict[str, list[str]]
    ) -> None:
        super().__init__()
        self.consumers = consumers
        # a producer a gate names but that writes no marks (yet) still shows: it blocks
        self.producers = {
            **{p: f"{p} (writes no marks: blocks everything)" for v in gates.values() for p in v},
            **producers,
        }
        self.gates = gates

    def compose(self) -> ComposeResult:
        with Vertical(id="gatesbox"):
            yield Label("Before fixing a commit, wait until it is marked by:")
            yield SelectionList[str](
                *[
                    (
                        f"{who}: wait for {label}",
                        f"{consumer}\t{producer}",
                        producer in self.gates.get(consumer, []),
                    )
                    for consumer, who in self.consumers.items()
                    for producer, label in self.producers.items()
                    if producer != consumer  # waiting for its own marks never ends
                ],
                id="gates",
            )
            yield Label("space toggles · s saves · esc cancels")

    def action_save(self) -> None:
        chosen: dict[str, list[str]] = {consumer: [] for consumer in self.consumers}
        for value in self.query_one("#gates", SelectionList).selected:
            consumer, producer = str(value).split("\t", 1)
            chosen[consumer].append(producer)
        self.dismiss(chosen)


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
