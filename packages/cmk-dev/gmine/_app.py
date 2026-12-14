# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="arg-type"
# mypy: disable-error-code="assignment"
# mypy: disable-error-code="call-overload"
# mypy: disable-error-code="explicit-override"
# mypy: disable-error-code="func-returns-value"
# mypy: disable-error-code="misc"
# mypy: disable-error-code="no-untyped-call"
# mypy: disable-error-code="truthy-bool"
# mypy: disable-error-code="type-arg"
# mypy: disable-error-code="unreachable"
# mypy: disable-error-code="unused-awaitable"

"""The Textual app: tabs, reloads, notifications, actions."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
import traceback
from typing import TYPE_CHECKING

from cmk_dev_lib.credentials.dialog import CredentialsDialog
from rich.console import Group
from rich.style import Style
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Header, Input, Static, TabbedContent, TabPane, Tabs
from trickkiste.tui_widgets import copy_text

from . import _netlog as request_log
from . import _workspaces as ws
from ._absences import absence_mark
from ._changes import (
    account_key,
    annotate_open_deps,
    apply_open_deps,
    ARCH_WATCH_ASK,
    arch_watch_ask,
    arch_watch_ledger,
    backports_in,
    branch_locked,
    branch_rank,
    build_threads,
    carry_probe_state,
    chain_component,
    changed_files,
    ci_jobs,
    cur_ps,
    effective_gate,
    ell,
    expand_chain_members,
    extras_map,
    extras_maps,
    family_origin,
    fetch_comments,
    fetch_detail_owners,
    fold_keys,
    gated_cascade_state,
    gated_cascade_url,
    gated_run_state,
    gerrit_query,
    gerrit_url,
    GOGOOTTER_ASK,
    gogootter_ask,
    latest_ask,
    my_cr_vote,
    my_label_vote,
    name_keys,
    offview_parents,
    open_status,
    owner_candidates,
    OWNER_PREFETCH_DELAY,
    PATCHSET_LEVEL,
    pending_backport_votes,
    person_keys,
    picks_of,
    probe_conflict,
    probe_reply,
    probe_werk,
    QueryTimeoutError,
    QUIET_PS_KINDS,
    rebase_chain_order,
    revisions,
    revotes_due,
    stale_parents,
    stamps,
    submit_blockers,
    tally,
    thread_unresolved,
    votes_text,
    werk_id,
    werk_outdated,
)
from ._config import (
    ARCH_WATCH_BRANCH,
    ASK_PRESETS,
    AUTO_SNOOZE_COMMENT,
    AUTO_SNOOZE_PLUS2,
    AUTO_SNOOZE_VIEW,
    AUTORELOAD,
    BACKPORT_AUTOVOTE,
    BACKPORT_VOTE_LABELS,
    CACHE_FILE,
    CFG,
    CI_BOT,
    CONFLICT_TTL,
    CRASH,
    DESKTOP_ID,
    FAKE,
    GATED_JOB_MATCH,
    GATED_SUBMIT_COMMENT,
    HANDS_OFF_MARK,
    JIRA,
    JIRA_ACCEPT_STATUS,
    JIRA_CLOSE,
    JIRA_CLOSE_PROJECTS,
    JIRA_CLOSE_RESOLUTION,
    JIRA_CLOSE_STATUS,
    LAZY,
    LAZY_THROTTLE,
    MARK_COLORS,
    MERGE_BRANCHES,
    MORE_KEY,
    NOTIFY_BULK,
    NOTIFY_BULK_LINES,
    NOTIFY_BULK_TITLE,
    NOTIFY_BULK_WINDOW,
    NOTIFY_ON,
    OFFLINE_RETRY,
    OTTER_GATE_CONSUMERS,
    OTTER_MARKS,
    OWNER_COLUMN,
    OWNER_LABEL,
    PAGE_SIZE,
    PAGED,
    remap_keys,
    REVEAL_SNOOZED,
    REVOTE_REWORK,
    RUNNING_MARK,
    SSH_TIMEOUT,
    START_TAB,
    TICKET_RE,
    UI_BELOW_UNDER,
    UI_DETAIL_H,
    UI_DETAIL_POS,
    UI_DETAIL_W,
    VIEWS,
    WINDOW_TITLE,
)
from ._desktop import (
    BABYSAT,
    cell_pixels,
    desktop_notify,
    FOCUS_FILE,
    FONT_SIZE_ENV,
    gmine_cmd,
    open_url,
    route_open,
    running_runs,
    set_badge,
    stop_run,
    ZoomMemo,
)
from ._jira import (
    jira_comment,
    jira_move_plan,
    jira_status,
    jira_tickets,
    jira_transition_issue,
)
from ._net import change_action, ChangeAction, gather_bounded, gerrit, NET, remote
from ._netlog import net_rates, netlog
from ._render import (
    age_cell,
    CI_LABEL,
    ClickableMarkdown,
    commit_md_source,
    copy_options,
    CRASH_RE,
)
from ._screens import (
    CheckoutScreen,
    ChoiceScreen,
    CI_JOBS,
    ci_trigger_body,
    CISelectScreen,
    CommentScreen,
    ConfirmScreen,
    CopyScreen,
    DiffScreen,
    EditMessageScreen,
    EventLogScreen,
    GatesScreen,
    HelpScreen,
    HistoryScreen,
    InputScreen,
    LoadingScreen,
    PickScreen,
    PresetInputScreen,
    ReviewerAttentionScreen,
    ReviewerSuggester,
    SearchPromptScreen,
    SUBMITTED,
    vote_desc,
    VoteScreen,
    with_local_gated_submit,
    with_local_merged,
    with_local_votes,
    WorkspacesScreen,
    WS_STATES,
)
from ._state import (
    ack_alerts,
    ack_closed,
    alerts,
    arm_watch,
    auto_nums,
    AUTO_PRIMED,
    auto_snoozed,
    AUTO_WAITING,
    auto_watches,
    automation_locks,
    disarm_auto,
    disarm_watches,
    dnd_active,
    dnd_label,
    gate_waits,
    gated_off,
    hands_off,
    LAYOUT,
    load_gates,
    log_crash,
    log_event,
    log_exit,
    mark_producers,
    release_locks,
    revision_marks,
    run_locked,
    save_gates,
    save_layout,
    save_search_history,
    save_triage,
    save_watches,
    set_dnd,
    TRIAGE,
    watch_fires,
    WATCH_KINDS,
    watch_label,
    WATCH_LABELS,
    WATCH_MENU,
    watched,
    WATCHES,
)
from ._widgets import ChangeTable, SelectableStatic, Splitter

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from textual.timer import Timer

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
OFFLINE_MARK = "⚠ offline"  # the subtitle's start while Gerrit is out of reach
WS_UNCONFIGURED = "no workspaces configured: add [[workspaces]] (gmine --config-sample)"
NAV_QUIET = 1.2  # s of nav stillness before a deferred reload rebuilds the list


class GmineApp(App):
    _zoom: ZoomMemo | None = None  # see on_mount; a resize can come first
    CSS = f"""
    TabbedContent {{ height: 1fr; }}
    TabbedContent ContentSwitcher {{ height: 1fr; }}
    TabbedContent TabPane {{ height: 1fr; padding: 0; }}
    TabbedContent TabPane > .panes {{ height: 1fr; layout: horizontal; }}
    TabbedContent TabPane > .panes.below {{ layout: vertical; }}
    ChangeTable {{ width: 1fr; height: 1fr; }}
    .detail {{ width: {UI_DETAIL_W}%; }}
    .panes.below > .detail {{ width: 1fr; height: {UI_DETAIL_H}%; }}
    .panes.below > Splitter {{ width: 1fr; height: 1; }}
    .panes.no-detail > .detail, .panes.no-detail > Splitter {{ display: none; }}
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
            Binding("f", "gogootter", "Ask gogootter to fix / arch-watch to review", show=False),
            Binding("R", "rebase", "Rebase (parent / branch head)", show=False),
            Binding("w", "wip", "WIP toggle", show=False),
            Binding("y", "copy_menu", "Copy…"),
            Binding("c", "comment", "Comment"),
            Binding("C", "checkout", "Checkout cmds", show=False),
            Binding("e", "send_to_workspace", "Send to a workspace (Claude)", show=False),
            Binding("ctrl+e", "workspaces", "Workspaces", show=False),
            Binding("exclamation_mark", "toggle_attention", "Attention±"),
            Binding("ctrl+a", "clear_my_attention", "Attention off tab-wide"),
            Binding("A", "reviewer_attention", "Rev attention"),
            Binding("x", "abandon_restore", "Abandon/Restore"),
            Binding("P", "pin", "Pin/unpin", show=False),
            Binding("L", "hands_off", "Hands off for automation ±", show=False),
            Binding("K", "stop_run", "Stop the otter run on it (🤖)", show=False),
            Binding("ctrl+g", "gates", "Automation gates…", show=False),
            Binding("z", "snooze", "Snooze (pick: update/1h/4h/tomorrow/week)", show=False),
            Binding("Z", "toggle_snoozed", "Show/hide snoozed", show=False),
            Binding("I", "toggle_detail", "Show/hide the detail pane", show=False),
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
        """Put text on the terminal's clipboard (OSC 52) and the desktop's (wl-copy, xclip,
        xsel): which one took it for sure."""
        return "clipboard" if copy_text(self, text, notify=False) else "terminal"

    def action_copy_selection(self) -> None:
        # copy the current mouse-marked text (diff, commit message, any selectable
        # widget) to the system clipboard — works on every screen incl. the diff modal
        sel = self.screen.get_selected_text()
        if not sel:
            self.notify("no text selected", severity="warning", timeout=1.5)
            return
        self.to_clipboard(sel)
        self.notify(f"copied {len(sel)} chars", timeout=1.5)

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent():
            for vid, title, query, owner in VIEWS:
                with TabPane(title, id=vid):
                    # side by side or stacked: the `below` class flips the layout (see
                    # _place_detail), and `no-detail` hides the pane (action_toggle_detail),
                    # so switching never rebuilds a widget
                    with Container(classes=self._panes_classes()):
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
                            below_key="detail_height",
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
                " drafts   ",
                ("↩", "bold cyan"),
                " your turn   🍒 ",
                ("↴n", "cyan"),
                " backports   🔧 werk   💥 crash   votes (CR O V) ",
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
        self._locks_shown: dict = {}  # the otter locks last painted (🤖)
        self._reload_lock = asyncio.Lock()  # one refresh_all at a time (see there)
        self._manual_reload_queued = False  # a Ctrl+R already waits for the lock
        self._timed_out_views: set[str] = set()  # last ssh query timed out: rows are stale
        self._stale_rows: set[int] = set()  # a targeted refresh of these timed out
        self._reloading = False  # a manual reload is in flight (subtitle)
        self._stale_tabs: set[str] = set()  # hidden tabs whose rebuild waits for a visit
        self._filter_timer = None  # debounce for the / filter

    def on_mount(self) -> None:
        self.title = "gmine"
        # started by `gmine --window`: follow foot's zoom, so the next start keeps it
        started = os.environ.get(FONT_SIZE_ENV)
        self._zoom = ZoomMemo(float(started), cell_pixels()) if started else None
        NET.prompt = self.prompt_credentials  # a missing Jira token is asked for in here
        self._place_detail(self.size.width)  # "auto" needs the real width to decide
        self.det_entries: list[tuple] = []
        self._det_timer = None  # debounce for detail rendering
        self._lazy_ts: dict[str, float] = {}  # last lazy-tab reload (focus throttle)
        self._model: dict[str, list] = {}  # latest changes per view (cache source)
        self._offline = False
        self._offline_retry: Timer | None = None  # the quicker reload while offline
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
        self._werk_probe: dict[int, tuple[str, str]] = {}  # num -> (revision, werk version)
        self._limit: dict[str, int] = dict(PAGED)  # current fetch limit per paged view
        self._search_query = ""  # Search tab query (ctrl+f)
        self._merged_branch = MERGE_BRANCHES[0]  # Merged tab edition branch (b toggles)
        self._locked_branches: set[str] = set()  # branches frozen for submit (Gerrit access)
        self._search_modal = None  # blocking "Searching…" overlay, while in flight
        self._nav_ts = 0.0  # last user list-navigation keypress
        self._pending_rebuild: dict[str, tuple] = {}  # reloads deferred while navigating
        self._bp_declined: set[int] = set()  # backport-vote offers you said no to
        # 🚀: what the last reload learnt about changes that left the open tabs (a pick's
        # original merging is read from it), and the (num, patchset) pairs already
        # re-voted, so a failed or slow re-vote is not re-posted on every reload
        self._closed_last: dict[int, dict] = {}
        self._revoted: set[tuple[int, int]] = set()
        self._landed: dict[int, dict] = {}  # merged by a targeted refresh (see _patch_changes)
        # per-view foreign chain members revealed with `E` (off-view, I'm not
        # reviewer/cc): {vid: {num: {"change": dict, "ex": extras}}}. Re-merged into
        # each view on every _apply so they survive background reloads.
        self._expanded: dict[str, dict[int, dict]] = {}
        self._last = time.time()
        self._loaded = False  # rows from a reload or the cache: `_last` is their time
        self._load_cache()  # instant view from the last run
        if START_TAB in {v for v, *_ in VIEWS}:
            self.query_one(TabbedContent).active = START_TAB
        self.refresh_all()
        self.set_interval(1.0, self._tick)
        if AUTORELOAD > 0:
            self.set_interval(AUTORELOAD, self._auto_reload)
        if request_log.NET_LOG_ON:  # one stats line a minute -> the log doubles as a time series
            self.set_interval(60.0, self._log_net_stats)
        self._ws_dirty = False  # a workspace changed behind a modal: repaint once it is gone
        if ws.WORKSPACES:
            self._ws_poll()
            self.set_interval(ws.POLL, self._ws_poll)
        for why in ws.REJECTED:
            self.notify(f"config: {why}", severity="warning", timeout=15)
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
    ) -> tuple[tuple[str, str], bool] | None:
        """A CredentialPrompt on a dialog. For Jira, whose token has no user, it asks for
        the token alone."""
        dialog = CredentialsDialog(service, token_hint, store_default, token_only=service == "Jira")
        return await self.push_screen_wait(dialog)

    def on_resize(self, event: events.Resize) -> None:
        if self._zoom is not None:  # a zoom resizes the grid: the cell size tells by how much
            self._zoom.update(cell_pixels())
        self._place_detail(event.size.width)

    @staticmethod
    def _panes_classes() -> str:
        """The classes a tab's list + detail container starts with: where the detail pane
        sits (`[ui] detail_position`), and hidden if it was when gmine last ran."""
        classes = ["panes"]
        if UI_DETAIL_POS == "below":
            classes.append("below")
        if LAYOUT.get("detail_hidden"):
            classes.append("no-detail")
        return " ".join(classes)

    def action_toggle_detail(self) -> None:
        """Hide the detail pane so the list gets the whole width, or show it again. One
        state for every tab, remembered in layout.json like a dragged width."""
        hide = not LAYOUT.get("detail_hidden")
        for panes in self.query(".panes"):
            panes.set_class(hide, "no-detail")
        if hide:
            LAYOUT["detail_hidden"] = 1
            # a pane that is no longer displayed can't keep the keyboard
            if self.focused is not None and any(
                a.has_class("detail") for a in self.focused.ancestors_with_self
            ):
                self.active_table().focus()
        else:
            LAYOUT.pop("detail_hidden", None)
        save_layout()
        self.notify("detail pane hidden" if hide else "detail pane shown", timeout=1.5)

    def _place_detail(self, width: int) -> None:
        """Put the detail pane right of the list or below it (`[ui] detail_position`).
        "auto" decides by the window width, so it follows a resize or a zoom."""
        below = UI_DETAIL_POS == "below" or (UI_DETAIL_POS == "auto" and width < UI_BELOW_UNDER)
        for panes in self.query(".panes"):
            if panes.has_class("below") == below:
                continue
            panes.set_class(below, "below")
            for sp in panes.query(Splitter):
                sp.relayout()

    def on_unmount(self) -> None:
        set_badge(0)  # don't leave a stale badge after quitting

    def _mark_refreshed(self) -> None:
        self._last = time.time()
        self._loaded = True
        self._tick()

    def _tick(self) -> None:
        # the periodic timer can still fire while the app is tearing down, when the last
        # screen has already been popped — and `self.screen` raises ScreenStackError on an
        # empty stack — or while the screens are being pruned, their tables already gone.
        # Nothing below has anything to update at that point.
        if not self.is_running or not self.screen_stack:
            return
        self._check_focus_request()
        # a timed do-not-notify expiring is itself the trigger for the catch-up: waiting
        # for the next reload would sit on it for a whole poll interval
        if self._dnd_held and not dnd_active():
            self._send_catchup()
        if self._alerts_dirty and not isinstance(self.screen, ModalScreen):
            self._alerts_dirty = False
            self._reapply_current()  # paint the ▌ / ⚑ a watch just earned
        if getattr(self, "_ws_dirty", False) and not isinstance(self.screen, ModalScreen):
            self._ws_repaint()
        # an otter run started, ended or its lock expired: repaint the 🤖 now, not at
        # the next reload
        if (locks := automation_locks()) != self._locks_shown and not isinstance(
            self.screen, ModalScreen
        ):
            self._locks_shown = locks
            self._reapply_current()
            self._render_detail()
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
            retrying = ", retrying" if self._offline_retry is not None else ""
            self.sub_title = f"{OFFLINE_MARK} — {self._data_note()}{retrying}"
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
        if hands_off():
            bits.append(f"{HANDS_OFF_MARK}{len(hands_off())}")
        if TRIAGE["snoozed"]:
            bits.append(
                f"💤{len(TRIAGE['snoozed'])}" + ("(shown)" if ChangeTable.show_snoozed else "")
            )
        if n_auto := len(auto_watches()):
            bits.append(f"🚀{n_auto}")
        if len(WATCHES) > n_auto:
            bits.append(f"⏰{len(WATCHES) - n_auto}")
        if dnd_label():
            bits.append(dnd_label())
        states = [state for state, _ in ws.LIVE.values()]
        if n_you := sum(s in ws.NEEDS_YOU for s in states):
            bits.append(f"🔔{n_you}")
        if n_busy := states.count("busy"):
            bits.append(f"🔧{n_busy}")
        flt = self.query("#filter").results(Input)
        if (box_ := next(flt, None)) and box_.has_class("on") and box_.value:
            bits.append(f"/{box_.value}")
        if request_log.NET_LOG_ON:  # measuring traffic: show the live request rate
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
        elif n.startswith("ws:"):  # a workspace finished or asks something
            self.action_workspaces()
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
        *,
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
        if vid in self._timed_out_views:
            count += " ⏳"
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
        # behind it, so it still reloads fresh — but only one: presses while one
        # already waits would each run another full fan-out once the stall clears.
        if silent and self._reload_lock.locked():
            netlog("reload", "skipped", note="previous reload still running")
            return
        if not silent and self._manual_reload_queued:
            netlog("reload", "skipped", note="a manual reload is already queued")
            return
        queued = not silent and self._reload_lock.locked()
        self._manual_reload_queued |= queued
        try:
            async with self._reload_lock:
                if queued:
                    self._manual_reload_queued = False
                    queued = False
                await self._refresh_all(silent)
        finally:
            if queued:
                self._manual_reload_queued = False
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
        # per view, beside the ssh fan-out: each view waits for its slice after its own
        # query, so a Gerrit out of reach (no VPN) is told by the ssh queries alone,
        # not after the REST timeout as well.
        # An empty result means the batch failed -> each view falls back on its own.
        batched = asyncio.create_task(extras_maps([q for _, q in jobs]))

        async def fetch(
            vid: str, query: str
        ) -> tuple[str, list[dict] | None, dict | None, dict | None, Exception | None]:
            try:
                changes = await gerrit_query(query, timeout=SSH_TIMEOUT)
                slice_ = (await batched).get(query)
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
        failures: list[tuple[str, str]] = []  # said once the fan-out is through
        reasons: list[str] = []  # each failure's own text, for the offline notice
        try:
            if jobs:
                for next_done in asyncio.as_completed([fetch(vid, q) for vid, q in jobs]):
                    vid, changes, unres, fresh_exp, err = await next_done
                    if err is not None or changes is None or unres is None:
                        reasons.append(str(err).strip() or type(err).__name__)
                        if isinstance(err, QueryTimeoutError):
                            self._timed_out_views.add(vid)
                            self._tab_label(vid, self._model.get(vid, []), self._unres.get(vid, {}))
                            failures.append((f"{vid}: {err}, showing the last rows", "warning"))
                        else:
                            failures.append((f"{vid}: {err}", "error"))
                        continue
                    self._timed_out_views.discard(vid)
                    old_ex = dict(self._unres.get(vid, {}))
                    carry_probe_state(old_ex, unres)  # keep probed markers until re-probed
                    self._unres[vid] = unres
                    collected[vid] = changes
                    if fresh_exp:  # refresh revealed foreign rows before applying
                        self._apply_expanded_refresh(vid, fresh_exp)
                    self._apply(vid, changes, unres, patch=silent, old_extras=old_ex)
                    if confirmed := self._stale_rows & {c["number"] for c in changes}:
                        self._stale_rows -= confirmed
                        self._restore_rows(sorted(confirmed))
                    self.probe_conflicts(vid, list(unres), revisions(changes))
                    self.probe_werks(vid, changes)
                    waiting = [n for n, ex in unres.items() if ex.get("unres")]
                    self.probe_replies(vid, waiting, stamps(changes))
        finally:  # every way out: nothing awaits the batch any more
            batched.cancel()
        if jobs and not collected:  # every view failed: probably no VPN, one notice says so
            why = reasons[0].splitlines()[0][:120]
            self._set_offline(True, why=why, say=not silent)
            return
        if not silent:
            for message, severity in failures:
                self.notify(message, severity=severity)
        prev_locked = self._locked_branches
        # manual refresh (Ctrl+R) bypasses the access-map TTL; background reloads don't
        self._locked_branches = await NET.locked_branches(force=not silent)
        self._update_lockbar()
        if self._locked_branches != prev_locked:  # a branch (un)froze -> repaint the
            self._render_detail()  # detail banner and the
            self._rerender_locked_tables()  # branch-column locks
        await self._annotate_deps(collected)  # dashed ┆ — one call for all views
        await self._check_notifications(collected)  # off-UI-thread (notify-send subprocess)
        self._run_auto_submits(collected)
        self._offer_backport_votes()
        self._save_cache(collected)
        await self._reconcile_triage(collected)  # drop triage for merged/abandoned changes
        self._set_offline(False)
        if collected:
            self._mark_refreshed()

    def format_title(self, title: str, sub_title: str) -> Content:
        """Textual's title, with an offline subtitle's mark in yellow."""
        if not sub_title.startswith(OFFLINE_MARK):
            return super().format_title(title, sub_title)
        return Content.assemble(
            Content(title),
            (" — ", "dim"),
            (OFFLINE_MARK, "bold yellow"),
            Content(sub_title[len(OFFLINE_MARK) :]).stylize("dim"),
        )

    def _set_offline(self, offline: bool, why: str = "", *, say: bool = False) -> None:
        """Mark the subtitle offline or not, say so once per change (and whenever @say:
        a manual reload), naming @why, and retry every OFFLINE_RETRY seconds while
        offline instead of waiting out `autoreload`."""
        was, self._offline = self._offline, offline
        if offline != was or (offline and say):
            self.notify(
                f"Gerrit unreachable{f' ({why})' if why else ''}, {self._data_note()}"
                if offline
                else "Gerrit is back",
                severity="warning" if offline else "information",
            )
        if offline != was:
            if self._offline_retry is not None:
                self._offline_retry.stop()
                self._offline_retry = None
            if offline and 0 < OFFLINE_RETRY < AUTORELOAD:
                self._offline_retry = self.set_interval(OFFLINE_RETRY, self._auto_reload)
        self._tick()

    def _data_note(self) -> str:
        """How old the rows on screen are, with the date unless they are from today."""
        if not self._loaded:
            return "nothing loaded yet"
        when = time.localtime(self._last)
        fmt = "%H:%M" if when[:3] == time.localtime()[:3] else "%a %d.%m. %H:%M"
        return "showing data from " + time.strftime(fmt, when)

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
                self._apply(vid, changes, self._unres.get(vid, {}), patch=True)

    async def _reconcile_triage(self, collected: dict) -> None:
        # Snoozes, pins and hands-off marks for changes that have since merged or been
        # abandoned are gone from every open-only tab: a ps:/update: snooze waits for a
        # new patchset that will never arrive, and a pin or `L` on a closed change
        # marks nothing. They still inflated the header's 💤 📌 🚫🤖 counts while
        # showing in no tab (the header counted the whole set, tabs only their loaded
        # rows). Drop the provably-terminal ones: one ssh query for every key not
        # loaded, only while there are such keys. An open change merely outside the
        # current query window isn't confirmed terminal, so it is kept. A hands-off
        # mark opts a change out of automation and an abandoned change can be
        # restored, so only a merge drops it, along with the marks its gated submit
        # put on changes the run didn't carry.
        if FAKE or not collected:
            return
        keys = (
            set(TRIAGE["snoozed"])
            | {str(n) for n in TRIAGE["pinned"]}
            | {str(n) for n in hands_off()}
            | set(gated_off())
        )
        loaded = {str(c["number"]) for chs in collected.values() for c in chs}
        orphans = sorted(keys - loaded)
        if not orphans:
            return
        try:
            rows = await gerrit_query(" OR ".join(f"change:{k}" for k in orphans))
        except Exception:
            return
        status = {str(o["number"]): o.get("status") for o in rows}
        dead = [k for k in orphans if status.get(k) in ("MERGED", "ABANDONED")]
        if dead:
            self._drop_triage(dead, [k for k in dead if status[k] == "MERGED"])

    def _drop_triage(self, dead: list, merged: list) -> None:
        # a merged/abandoned change never gets another patchset, so its +2 auto-snooze
        # record can never re-arm either — drop it with the snooze, pin and (merged only)
        # hands-off
        auto = auto_snoozed()
        pruned = [k for k in dead if auto.pop(k, None) is not None]
        gone = [k for k in dead if TRIAGE["snoozed"].pop(k, None) is not None]
        unpinned = [n for n in list(TRIAGE["pinned"]) if str(n) in dead]
        TRIAGE["pinned"].difference_update(unpinned)
        off, gated = hands_off(), gated_off()
        lifted = {n for k in merged for n in gated.pop(k, ())}
        freed = [n for n in list(off) if str(n) in merged or n in lifted]
        off.difference_update(freed)
        if gone or pruned or unpinned or freed or lifted:
            save_triage(TRIAGE)
            self._tick()  # refresh the header counts promptly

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

    @work
    async def probe_werks(self, vid: str, changes: list[dict]) -> None:
        """Mark open werk changes whose werk names an already released version.

        A werk has to name the version its branch's `defines.make` is at; once that
        version ships, every open werk still naming it needs a bump (` werk `, red). Only
        changes whose subject starts with a werk id are read, once per patchset — a
        revision's file never changes, so the memo needs no TTL. The branch versions cost
        one request per branch per BRANCH_VERSION_TTL (see NET.branch_version)."""
        if FAKE or not changes:
            return
        todo: list[dict] = []
        found: dict[int, str] = {}
        for ch in changes:
            n = ch["number"]
            if ch.get("status") in ("MERGED", "ABANDONED") or not werk_id(ch):
                continue
            rev = (ch.get("currentPatchSet") or {}).get("revision", "")
            hit = self._werk_probe.get(n)
            if hit and rev and hit[0] == rev:
                found[n] = hit[1]
            else:
                todo.append(ch)
        netlog("probe", f"werks {vid}", note=f"{len(todo)} probed · {len(found)} memo")
        revs = revisions(todo)
        for n, version in await gather_bounded(probe_werk, todo):
            if version is not None:
                found[n] = version
                self._werk_probe[n] = (revs.get(n, ""), version)
        branch_of = {ch["number"]: ch.get("branch", "") for ch in changes}
        res: dict[int, tuple[str, str] | None] = {}
        for n, version in found.items():
            branch = await NET.branch_version(branch_of[n]) if version else None
            res[n] = (version, branch) if branch and werk_outdated(version, branch) else None
        self._apply_werks(vid, res)

    def _apply_werks(self, vid: str, res: dict[int, tuple[str, str] | None]) -> None:
        tables = self.query(f"#tbl-{vid}")
        tbl = tables.first(ChangeTable) if tables else None
        ex_map = self._unres.get(vid, {})
        for n, outdated in res.items():
            ex = ex_map.get(n)
            if ex is None or ex.get("werk_outdated") == outdated:
                continue
            ex["werk_outdated"] = outdated
            if tbl is not None:
                ch = next((c for c in tbl.changes if c["number"] == n), None)
                if ch:
                    tbl.update_change(ch, ex)
        if res:
            self._render_detail()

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
            changes, extras = (
                await gerrit_query(query, timeout=SSH_TIMEOUT),
                await extras_map(query),
            )
        except QueryTimeoutError as e:
            self._stale_rows.update(nums)
            self._restore_rows(nums)
            self.notify(f"refresh: {e}, rows marked ⏳ stale", severity="warning")
            return
        except Exception as e:
            self.notify(f"refresh: {e}", severity="error")
            self._restore_rows(nums)  # un-dim from the model
            return
        self._stale_rows.difference_update(nums)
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
        no tab holds — there would be no row to update for it anyway.

        It also stops at the first ancestor that is already merged or abandoned: a submit
        doesn't take those along. A merged change's `dependsOn` is the commit before it
        on the branch, so with the Merged tab loaded the walk would otherwise run down the
        branch history, and every submit offered to close the tickets of other people's
        long-merged changes."""
        bynum = self._bynum()
        out, seen, cur = [num], {num}, num
        while True:
            deps = (bynum.get(cur) or {}).get("dependsOn") or ()
            nxt = next(
                (d["number"] for d in deps if d["number"] in bynum and d["number"] not in seen),
                None,
            )
            if nxt is None or bynum[nxt].get("status") in ("MERGED", "ABANDONED"):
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

    def hands_off_gated(self, nums: list) -> None:
        """Hands off (`L`) every open change of each chain a gated submit now runs on.

        The run rebases and tests the chain in Gerrit, and an otter babysitter or
        gogootter pushing a patch set or rebasing anywhere in it meanwhile would knock
        the run over. The whole on-screen chain is marked, not just the ancestors the
        run carries: the automation rebases chains as a unit. The marks drop on their
        own once the changes merge; those on changes the run doesn't carry (children,
        fork siblings) are remembered under the gated change and lifted once it merges.
        A red run keeps them all until `L` lifts them."""
        bynum = self._bynum()
        live = {n: c for n, c in bynum.items() if c.get("status") not in ("MERGED", "ABANDONED")}
        off, gated = hands_off(), gated_off()
        added = False
        for n in nums:
            new = chain_component(n, live) - off
            if not new:
                continue
            if extra := new - set(self.submit_chain(n)):
                gated[str(n)] = sorted({*gated.get(str(n), ()), *extra})
            off.update(new)
            added = True
        if not added:
            return
        save_triage(TRIAGE)
        self._reapply_current()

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
        # The werk verdict is carried, then re-probed per patched view below.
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
            patched = []
            for ch in changes:
                if ch["number"] in gone:  # about to leave — don't paint it first
                    continue
                ex = extras.get(ch["number"], {})
                if tbl.update_change(ch, ex):
                    self._unres.setdefault(vid, {})[ch["number"]] = ex
                    patched.append(ch)
            if patched:  # a new patchset may have bumped the werk: misses the memo
                self.probe_werks(vid, patched)
            if gone:
                self._drop_rows(vid, gone)  # re-applies the view (incl. its tab label)
            elif patched:  # attention may have flipped -> recount the (!x/y) label.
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
            self._last = data["ts"]  # offline, "data from" names the cache's time
            self._loaded = True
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
        self._closed_last = closed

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

        if ack_closed({n for n, st in cur_status.items() if st in ("MERGED", "ABANDONED")}):
            self._alerts_dirty = True  # its 🚀 is answered: drop the ▌ and the badge count

        # ── ambient ─────────────────────────────────────────────────────────────
        pending: list[tuple] = []  # (kind, title, body, urgency, num, rollup line)

        def notify(
            kind: str,
            title: str,
            body: str,
            *,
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
                            urgency="critical",
                            num=num,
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
                        and CI_LABEL.get(job) != "cv"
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
                        urgency="critical",
                        num=num,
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
            data = await (await gerrit()).query(q, limit=25)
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
        if outdated := self._unres.get(vid, {}).get(ch["number"], {}).get("werk_outdated"):
            body.append(
                f"werk version {outdated[0]} is already released — "
                f"'{ch.get('branch', '')}' is at {outdated[1]}\n",
                style="bold white on red",
            )
        body.append(
            f"#{ch['number']}  {ch.get('project', '')} [{ch.get('branch', '')}]\n", style="dim"
        )
        votes = votes_text(ch)
        if votes is not None:
            body.append("\nVotes:\n", style="bold")
            body.append_text(votes)
        body.append_text(self._automation_text(ch))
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
                meta={"@click": f"app.open_url('{gerrit_url(ch['number'], ch.get('project'))}')"},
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

    def _automation_text(self, ch: dict) -> Text:
        """The otter commit marks of the current patch set (arch-watch went over it, with
        its verdict), the `f` asks still open on it, and the gates still holding it back
        (`Ctrl+G`): local files and the change's own messages only."""
        revision = ch.get("currentPatchSet", {}).get("revision", "")
        marks = revision_marks(revision) if revision else []
        me = self._my_username()
        owner = (ch.get("owner") or {}).get("username")
        asks = [
            (mark, token, state, ask)
            for mark, token, state, ask in (
                ("🦦", GOGOOTTER_ASK, gogootter_ask(ch), latest_ask(ch, GOGOOTTER_ASK, owner)),
                (
                    "📐",
                    ARCH_WATCH_ASK,
                    arch_watch_ask(ch, me, arch_watch_ledger()),
                    latest_ask(ch, ARCH_WATCH_ASK, me),
                ),
            )
            if state and ask
        ]
        # the gated workflows (gogootter, the babysitters) only work on your own changes
        mine = owner == me
        waits = (
            gate_waits(revision, ch.get("project", ""), ch.get("branch", ""), bool(ch.get("wip")))
            if revision and mine
            else {}
        )
        running = automation_locks().get(ch.get("number", 0), [])
        workspace = ws.working_on().get(ch.get("number", 0))
        t = Text()
        if not marks and not waits and not running and not asks and not workspace:
            return t
        t.append("\nAutomation:\n", style="bold")
        if workspace:
            name, state = workspace
            job = ws.ASSIGNED.get(name, {})
            message = ws.LIVE.get(name, ("", ""))[1]
            glyph, words, style = WS_STATES.get(state, ("?", state, ""))
            t.append(f"  {glyph} workspace {name}: {job.get('task', '')} · {words}", style=style)
            t.append(f"  {ell(message, 80)}\n" if message else "\n", style="dim")
        for _name, label, mark in marks:
            if not isinstance(mark, dict):  # written by other tools: skip what is no mark
                continue
            verdict = str(mark.get("verdict", "marked"))
            color = MARK_COLORS.get(verdict, "cyan")
            t.append(f"  ✓ {label}: ", style="bold")
            t.append(verdict, style=color)
            tally = [f"{mark[k]} {k}" for k in ("fixed", "disputed") if mark.get(k)]
            if tally or mark.get("note"):
                t.append(f" ({', '.join(tally) or mark['note']})", style=color)
            try:
                at = int(mark.get("at") or 0)
            except TypeError, ValueError:
                at = 0
            if at:
                t.append(f"  {age_cell({'lastUpdated': at}).plain} ago", style="dim")
            t.append("\n")
        for workflow, reason in running:
            t.append(
                f"  {RUNNING_MARK} {workflow}: {reason or 'working on it'}\n", style="bold cyan"
            )
        for mark, token, state, (at, text) in asks:
            t.append(f"  {mark} {token}", style="bold")
            t.append(f" {ell(text, 80)}" if text else " (everything)")
            t.append(
                "  pending" if state == "pending" else "  expired, never picked up",
                style="cyan" if state == "pending" else "dim",
            )
            if at:
                t.append(f"  {age_cell({'lastUpdated': int(at)}).plain} ago", style="dim")
            t.append("\n")
        for consumer, producers in waits.items():
            who = OTTER_GATE_CONSUMERS.get(consumer, consumer)
            t.append(f"  ⏳ {who}: wait for {', '.join(producers)}\n", style="yellow")
        return t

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
            open_url(gerrit_url(ch["number"], ch.get("project")))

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
            await (await gerrit()).review(num, {"comments": {PATCHSET_LEVEL: [c]}})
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
                rev = await (await gerrit()).revision(num, options=["DOWNLOAD_COMMANDS"])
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

    # -- workspaces: local clones running a Claude Code session (see _workspaces) --
    def action_send_to_workspace(self) -> None:
        """Hand the change to a workspace of its branch (a backpick: of the target
        branch) with a task; Claude Code works on it there in a tmux window."""
        if not ws.WORKSPACES:
            self.notify(WS_UNCONFIGURED)
            return
        ch = self.active_table().current_change()
        if not ch:
            return
        n = ch["number"]
        pool = list(self._bynum().values())
        tasks = ws.tasks_for(ch, self._ex_of(n), self._my_username(), pool)
        if not tasks:
            self.notify(f"no workspace takes {ch.get('branch')} changes ([[workspaces]])")
            return
        self.push_screen(
            PickScreen(f"#{n}: what should the workspace do?", [(ws.TASKS[t], t) for t in tasks]),
            lambda task: self._ws_task_chosen(ch, task) if task else None,
        )

    def _ws_task_chosen(self, ch: dict, task: str) -> None:
        if task != "backpick":
            self._ws_send(ch, task, [None])
            return
        targets = ws.backpick_targets(ch, list(self._bynum().values()))
        if len(targets) == 1:
            self._ws_send(ch, task, targets)
            return
        options = [(f"all: {', '.join(targets)}", targets)] + [(b, [b]) for b in targets]
        self.push_screen(
            PickScreen(f"#{ch['number']}: backpick to…", options),
            lambda chosen: self._ws_send(ch, task, chosen) if chosen else None,
        )

    @work
    async def _ws_send(self, ch: dict, task: str, targets: list[str | None]) -> None:
        """Dispatch @ch once per target branch (None: its own), each to a free workspace
        of that branch; with several free ones and one target, ask which."""
        await ws.poll()
        for target in targets:
            branch = target or ch.get("branch") or ""
            free = [
                w
                for w in ws.WORKSPACES
                if w.branch == branch
                and w.name not in ws.PENDING
                and ws.LIVE.get(w.name, ("free", ""))[0] == "free"
            ]
            if not free:
                self.notify(f"no free {branch} workspace (ctrl+e lists them)", severity="warning")
                continue
            chosen = free[0]
            if len(free) > 1 and len(targets) == 1:
                chosen = await self.push_screen_wait(
                    PickScreen(
                        f"Which {branch} workspace?", [(f"{w.name}  {w.path}", w) for w in free]
                    )
                )
                if not chosen:
                    return
            self.notify(f"{chosen.name}: checking out #{ch['number']}…")
            err = await ws.dispatch(
                chosen,
                ch,
                task,
                me=self._my_username(),
                pool=list(self._bynum().values()),
                target=target,
            )
            if err:
                self.notify(err, severity="error")
                continue
            if task == "prompt":
                self.notify(f"{chosen.name}: #{ch['number']} is checked out, type your prompt")
                self._ws_attach(chosen.name)
                continue
            self.notify(f"{chosen.name}: Claude works on #{ch['number']} — ctrl+e to look")
        self._ws_repaint()

    def _ws_rows(self) -> list[dict]:
        return [
            {
                "name": w.name,
                "branch": w.branch,
                "path": w.path,
                "state": ws.LIVE.get(w.name, ("free", ""))[0],
                "message": ws.LIVE.get(w.name, ("free", ""))[1],
                "job": ws.ASSIGNED.get(w.name),
            }
            for w in ws.WORKSPACES
        ]

    def action_workspaces(self) -> None:
        if not ws.WORKSPACES:
            self.notify(WS_UNCONFIGURED)
            return
        self.push_screen(WorkspacesScreen(self._ws_rows()), self._ws_chosen)

    def _ws_chosen(self, choice: tuple[str, str] | None) -> None:
        if not choice:
            return
        action, name = choice
        job = ws.ASSIGNED.get(name)
        if action == "attach":
            self._ws_attach(name)
        elif action == "open" and job:
            self._goto_change(str(job["num"]))
        elif action == "release" and job:
            self.push_screen(
                ConfirmScreen(
                    f"Release {name}? Its Claude session on #{job['num']} "
                    f"({job.get('task')}) ends; git status stays as is."
                ),
                lambda ok: self._ws_release(name) if ok else None,
            )

    @work
    async def _ws_release(self, name: str) -> None:
        await ws.release(name)
        self.notify(f"{name} is free")
        self._ws_repaint()

    @work
    async def _ws_attach(self, name: str) -> None:
        if name not in (await ws.windows() or set()):
            if name in ws.ASSIGNED:
                self.notify(f"{name} runs no session")
            else:
                self.notify(f"{name} is free: press e on a change to send it there")
            return
        await ws.select_window(name)
        if why := await ws.show_terminal():
            self.to_clipboard(f"tmux attach -t {ws.SESSION}")
            self.notify(
                f"can't open a terminal ({why}); the attach command is on the clipboard",
                severity="warning",
                timeout=8,
            )

    @work(exclusive=True, group="ws-poll")
    async def _ws_poll(self) -> None:
        """Look at the sessions; repaint what changed, and tell when one starts to wait
        for you or is through."""
        before = dict(ws.LIVE)
        states = await ws.poll()
        if states == before:
            return
        for name, (state, message) in states.items():
            was = before.get(name, ("", ""))[0]
            # not from free: a session opened for your prompt waits right from its start
            if was not in ("", "free") and was != state and state in ws.NEEDS_YOU:
                job = ws.ASSIGNED.get(name, {})
                words = WS_STATES.get(state, ("", state, ""))[1]
                desktop_notify(
                    f"workspace {name}: {words}",
                    f"#{job.get('num')} {job.get('task', '')}: {message or job.get('subject', '')}",
                    urgency="critical" if state == "waiting" else "normal",
                    num=f"ws:{name}",
                )
        self._ws_repaint()

    def _ws_repaint(self) -> None:
        if isinstance(self.screen, WorkspacesScreen):
            self.screen.show(self._ws_rows())
        if isinstance(self.screen, ModalScreen):
            self._ws_dirty = True  # _tick repaints once the modal is gone
            return
        self._ws_dirty = False
        self._reapply_current()
        self._render_detail()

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
        targets: list[tuple[str, int, str, str | None]] = []
        for n in nums:
            ch = bynum.get(n) or {}
            subject = str(ch.get("subject", ""))
            # the whole message, not just the subject: Checkmk puts the ticket in a
            # trailer as often as in the subject line
            for tk in jira_tickets(ch.get("commitMessage") or subject):
                if tk not in seen:
                    seen.add(tk)
                    targets.append((tk, n, subject, ch.get("project")))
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
        tk, num, subject, project = targets[i]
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
        # A ticket already there is not offered it again: the move would detour through
        # jira_accept_via and ping the reporter a second time.
        accept = status.casefold() != JIRA_ACCEPT_STATUS.casefold()
        # who the In-Acceptance move would ping, before you press it
        ping = f" (pings {reporter})" if reporter else ""
        offer = f" or {JIRA_ACCEPT_STATUS}{ping}" if accept else ""
        prompt = (
            f"Move {tk} in Jira?\n{ell(summary, 64)}\n"
            f"{status or '?'} → {JIRA_CLOSE_STATUS} / {JIRA_CLOSE_RESOLUTION}"
            f"{offer}, commenting #{num}"
        )
        # Cancel goes last, which is what ChoiceScreen focuses: this modal arrives on its
        # own schedule (after the submit, after the status GET), so Enter must not be the
        # answer that writes to Jira. In Acceptance is for the ones QA still wants.
        choices = [
            ("resolve", "Resolve"),
            *([("accept", JIRA_ACCEPT_STATUS)] if accept else []),
            ("cancel", "Cancel"),
        ]
        # the callback starts the next step directly
        self.push_screen(
            ChoiceScreen(prompt, choices),
            lambda choice: (
                self._jira_do(
                    tk, num, subject, targets, i, action=choice, reporter=reporter, project=project
                )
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
        *,
        action: str = "resolve",
        reporter: str = "",
        project: str | None = None,
    ) -> None:
        """Move the ticket where the modal chose, then on to the next one. Only the
        resolve action carries a resolution — In Acceptance leaves the ticket open and
        mentions the reporter instead, so they know it is theirs to verify."""
        status, resolution, template, via = jira_move_plan(action)
        where = f"{status} / {resolution}" if resolution else status
        if FAKE:
            self.notify(f"(fake) {tk} → {where}")
        else:
            try:
                await jira_transition_issue(
                    tk,
                    jira_comment(num, subject, template, reporter, project),
                    status,
                    resolution,
                    via,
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
            self._apply(vid, changes, unres, patch=had_rows, old_extras=old_ex)
            if not had_rows:
                tbl.loading = False
            if vid == "search":  # open changes: probe conflicts/reply async
                self.probe_conflicts(vid, list(unres), revisions(changes))
                self.probe_werks(vid, changes)
                self.probe_replies(
                    vid, [n for n, ex in unres.items() if ex.get("unres")], stamps(changes)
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
            self.probe_conflicts(vid, list(unres), revisions(changes))
            self.probe_werks(vid, changes)
            self.probe_replies(
                vid, [n for n, ex in unres.items() if ex.get("unres")], stamps(changes)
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
            await (await gerrit()).review(
                num, {"comments": {PATCHSET_LEVEL: [{"message": msg, "unresolved": unresolved}]}}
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
                await (await gerrit()).review(n, {"drafts": "PUBLISH_ALL_REVISIONS"})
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

    def action_clear_my_attention(self) -> None:
        """Take yourself out of the attention set on every row of this tab that has
        you in it (snoozed rows only when the tab shows them). One request per such
        change, the same as [!] on that selection; nothing to send when none has you."""
        ex = self._unres.get(self._vid(), {})
        nums = [
            c["number"]
            for c in self.active_table().changes
            if ex.get(c["number"], {}).get("attention")
        ]
        if not nums:
            self.notify("you're in no attention set in this tab")
            return
        self.push_screen(
            ConfirmScreen(f"Remove yourself from the attention set of {len(nums)} change(s)?"),
            lambda ok: self._toggle_attention(nums, dict.fromkeys(nums, True)) if ok else None,
        )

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
                    await (await gerrit()).add_to_attention_set(num, user, reason="gmine")
                else:
                    await (await gerrit()).remove_from_attention_set(num, user, reason="gmine")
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
                    await (await gerrit()).remove_from_attention_set(n, "self", reason="gmine")
                else:  # not in it -> add me
                    await (await gerrit()).add_to_attention_set(n, "self", reason="gmine")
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
                (u, nm, c, [n for n in present if not person_keys(u) & present[n]])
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
                await (await gerrit()).remove_reviewer(num, user)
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

    def _stale_link(self, num: int) -> str:
        """Why a submit of `num` must not go out: it, or an ancestor the submit takes
        along, sits on an old patchset of its parent. Gerrit would land the old parent
        patchset's content, or refuse, so [R] (whole chain) has to come first. "" if none."""
        bynum = self._bynum()
        for m in self.submit_chain(num):
            if parents := stale_parents(bynum.get(m) or {}):
                return f"#{m} is on an old patchset of #{parents[0]}"
        return ""

    def _submit_groups(self, by_num: dict) -> tuple[list, list, list, list, list]:
        """Split submit targets into (triggered, stale, gated, blocked, ready) — the same
        cases a single [s] distinguishes, so a selection behaves like pressing [s] on
        each row in turn. Stale ones (see _stale_link) are refused before the gate is
        even looked at: a gated run would submit the chain as it is too."""
        ex_map = self._unres.get(self._vid(), {})
        triggered, stale, gated, blocked, ready = [], [], [], [], []
        for n in self._submit_targets(list(by_num)):
            ch, ex = by_num[n], ex_map.get(n, {})
            if effective_gate(ch) in ("pending", "run"):  # already triggered
                triggered.append(n)
            elif self._stale_link(n):
                stale.append(n)
            # Medium-chain-gated changes can't be submitted directly: the merge happens
            # once a `gated-submit: medium-chain` run votes MCV green.
            elif ex.get("needs_mcv"):
                gated.append(n)
            elif ex.get("mcv") == "UNSATISFIED":  # MCV blocked, but so are other gates
                blocked.append(n)
            else:
                ready.append(n)
        return triggered, stale, gated, blocked, ready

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
        triggered, stale, gated, blocked, ready = self._submit_groups(by_num)
        if len(triggered) + len(stale) + len(gated) + len(blocked) + len(ready) == 1:
            self._submit_one(by_num, triggered, stale, gated, blocked, ready)
            return
        skipped = (
            ([f"{len(triggered)} already gating"] if triggered else [])
            + ([f"{len(stale)} on an old parent patchset (rebase first)"] if stale else [])
            + ([f"{len(blocked)} blocked by other gates"] if blocked else [])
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
        self, by_num: dict, triggered: list, stale: list, gated: list, blocked: list, ready: list
    ) -> None:
        """The single-change [s] flow — one target, so it can say exactly what's wrong."""
        n = (triggered + stale + gated + blocked + ready)[0]
        if stale:
            self.notify(
                f"not submitting #{n}: {self._stale_link(n)} — rebase the chain first (R)",
                severity="warning",
            )
            return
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
        # walked before the first submit: submit_chain stops at merged parents, and a
        # reload landing between two submits would already show this chain's parents
        # merged, leaving their tickets out of the offer
        chains = {n: self.submit_chain(n) for n in ready + gated}
        marked = list(dict.fromkeys([a for n in ready for a in chains[n]] + gated))
        self.begin_action(marked)
        ok = 0
        landed: list[int] = []  # only what really went in gets its ticket offered
        for n in ready:
            try:
                await (await gerrit()).submit(n)
                ok += 1
                landed += chains[n]
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        posted, gated_ok = 0, []
        for n in gated:
            try:
                await (await gerrit()).review(n, {"message": GATED_SUBMIT_COMMENT})
                posted += 1
                gated_ok.append(n)
                landed += chains[n]  # the gated run carries the parents too
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        done = ([f"submitted {ok}/{len(ready)} (+parents)"] if ready else []) + (
            [f"gated-submit on {posted}/{len(gated)}"] if gated else []
        )
        self.notify(" · ".join(done) or "nothing submitted")
        self.paint_local_merged(landed)
        self.paint_local_gated(gated_ok)
        self.hands_off_gated(gated_ok)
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
            await (await gerrit()).review(num, {"message": GATED_SUBMIT_COMMENT})
            self.notify(
                f"posted '{GATED_SUBMIT_COMMENT}' on #{num} — Gerrit will test and "
                "auto-merge on green"
            )
            self.paint_local_gated([num])
            self.hands_off_gated([num])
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
        default, so Enter on the picker behaves like the old confirm did. A change in
        a chain gets a third target, the whole chain bottom first (see _rebase_chain)."""
        ch = self.active_table().current_change()
        if not ch:
            return
        num: int = ch["number"]
        branch = ch.get("branch") or "branch"
        # values are "parent"/"head"/"chain", not None/"", so a cancelled picker (which
        # dismisses with None) can't read as a silent pick of the default.
        opts = [
            ("Parent tip (keep the chain)", "parent"),
            (f"Head of {branch} (drop the parent)", "head"),
        ]
        order = rebase_chain_order(num, self._bynum())
        if len(order) > 1:
            opts.append(
                (f"Whole chain ({len(order)} changes) onto head of {branch}, bottom first", "chain")
            )

        def picked(mode: str | None) -> None:
            if mode == "chain":
                self._rebase_chain(order, branch)
            elif mode:
                self._rebase(num, mode, branch)

        self.push_screen(PickScreen(f"Rebase #{num} onto:", opts), picked)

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
            await (await gerrit()).rebase(num, base="" if mode == "head" else None)
            self.notify(f"rebased #{num} onto {onto} (new patchset)")
            self.refresh_changes([num])
        except Exception as e:
            msg = str(e)
            if "409" in msg:  # already up to date or needs a manual (conflict) rebase
                msg = "rebase not possible: already up to date or has conflicts (rebase locally)"
            self.fail_action([num], msg)

    @work
    async def _rebase_chain(self, order: list[tuple[int, int | None]], branch: str) -> None:
        """Rebase a whole chain, one change at a time, each onto its parent's new tip.

        The bottom change goes onto the head of the branch (`base: ""`) unless it has a
        parent gmine hasn't loaded, every other one onto its parent (no base) — and only after that parent's rebase has returned, so
        it lands on the patchset just made. Gerrit's rebase answers once the new
        patchset exists, so awaiting each request in turn is the whole wait.

        A `409` carries no reason here. On a change whose parent was not rebased in this
        run it reads as "already up to date" and the run goes on; on one whose parent
        just moved it can only be a conflict, so that change and everything stacked on
        it stay put (other forks still go). One request per change, then one refresh."""
        nums = [n for n, _p in order]
        if FAKE:
            self.notify(f"(fake) rebase chain {', '.join(f'#{n}' for n in nums)} onto {branch}")
            return
        self.begin_action(nums)
        rebased: list[int] = []
        current: list[int] = []
        stuck: dict[int, str] = {}
        for num, parent in order:
            if parent in stuck:
                stuck[num] = f"parent #{parent} not rebased"
                continue
            try:
                await (await gerrit()).rebase(num, base="" if parent is None else None)
                rebased.append(num)
            except Exception as e:
                if "409" in str(e) and parent not in rebased:
                    current.append(num)
                elif "409" in str(e):
                    stuck[num] = "conflicts, rebase locally"
                else:
                    stuck[num] = str(e)
        parts = [f"rebased {len(rebased)}/{len(nums)} onto {branch}"]
        if current:
            parts.append(
                f"unchanged (up to date or conflicts): {', '.join(f'#{n}' for n in current)}"
            )
        self.notify(" · ".join(parts))
        for num, why in stuck.items():
            self.notify(f"#{num} not rebased: {why}", severity="error")
        self.refresh_changes(nums)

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
            await (await gerrit()).set_work_in_progress(num, wip=to_wip)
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
                await (await gerrit()).set_work_in_progress(n, wip=wip)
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

    def action_hands_off(self) -> None:
        """Toggle the automation lock: babysitters and gogootter skip a marked change."""
        nums = self._targets()
        if not nums:
            return
        off = hands_off()
        if all(n in off for n in nums):
            off.difference_update(nums)
            self.notify(f"automation may touch {len(nums)} change(s) again")
        else:
            off.update(nums)
            self.notify(
                f"{HANDS_OFF_MARK} hands off {len(nums)} change(s): no automation touches them"
            )
        save_triage(TRIAGE)
        self._clear_sel()
        self._reapply_current()

    def action_stop_run(self) -> None:
        """Stop the gogootter or babysitter run working on the change(s) (🤖) and
        release its locks, which the run would otherwise hold for hours."""
        held = automation_locks()
        workflows = sorted(
            {wf for n in self._targets() for wf, _reason in held.get(n, []) if run_locked(wf)}
        )
        if not workflows:
            self.notify(f"no gogootter or babysitter run is on this change ({RUNNING_MARK})")
            return
        self._stop_runs(workflows)

    @work
    async def _stop_runs(self, workflows: list[str]) -> None:
        held = automation_locks()
        runs = {wf: await running_runs(wf) for wf in workflows}
        lines = []
        for wf, found in runs.items():
            locked = sum(any(w == wf for w, _ in holders) for holders in held.values())
            if found is None:
                what = "otter could not tell whether a run is on it, its locks stay"
            else:
                what = ", ".join(trigger or run_id[:8] for run_id, trigger in found)
            lines.append(
                f"{RUNNING_MARK} {wf}: {what or 'no run is running, the lock is stale'}"
                f" ({locked} change(s) locked)"
            )
        prompt = "Stop and release the locks?\n\n" + "\n".join(lines)
        if not await self.push_screen_wait(ConfirmScreen(prompt)):
            return
        for wf, found in runs.items():
            if found is None:
                self.notify(f"{wf}: otter could not tell — its locks stay", severity="error")
                continue
            failed = [
                f"{run_id[:8]}: {err}" for run_id, _ in found if (err := await stop_run(run_id))
            ]
            if failed:
                self.notify(f"{wf}: not stopped — {'; '.join(failed)}", severity="error")
                continue
            now = await running_runs(wf)
            if now is None:
                self.notify(f"{wf}: otter could not tell — its locks stay", severity="error")
            elif now:
                self.notify(
                    f"{wf}: {'stopped, but ' if found else ''}a run is on it now — its locks stay"
                )
            else:
                release_locks(wf)
                self.notify(f"{wf}: {'stopped, ' if found else ''}locks released")

    def action_gates(self) -> None:
        """Pick which commit marks each otter workflow waits for before it fixes a commit
        (gates.json): no gogootter or babysitter fix before arch-watch went over it."""
        producers, gates = mark_producers(), load_gates()
        if not producers and not any(gates.values()):
            self.notify(f"no otter workflow writes commit marks yet ({OTTER_MARKS})")
            return
        consumers = OTTER_GATE_CONSUMERS
        self.push_screen(GatesScreen(consumers, producers, gates), self._gates_chosen)

    def _gates_chosen(self, chosen: dict[str, list[str]] | None) -> None:
        if chosen is None:
            return
        try:
            save_gates(chosen)
        except Exception as e:
            self.notify(f"gates not saved: {e}", severity="error")
            return
        waits = [
            f"{OTTER_GATE_CONSUMERS.get(c, c)}: wait for {', '.join(p)}"
            for c, p in chosen.items()
            if p
        ]
        self.notify("; ".join(waits) or "no automation waits for any marks")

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
        import datetime as dt

        now = time.time()
        until = None
        if choice == "1h":
            until = now + 3600
        elif choice == "4h":
            until = now + 4 * 3600
        elif choice == "1w":
            until = now + 7 * 86400
        elif choice == "tom":
            d = dt.datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
            if d.timestamp() <= now:
                d += dt.timedelta(days=1)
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
        # 🚀 merges unattended, so it is offered only where that is yours to decide: your
        # own change, on Mine
        ch = next((c for c in self.active_table().changes if c["number"] == num), None)
        mine = self._vid() == "mine" and (ch or {}).get("owner", {}).get("username") == (
            self._my_username() or "\0"
        )
        opts = [
            (f"{group:<9}{WATCH_KINDS[k]}", k)
            for group, kinds in WATCH_MENU
            for k in kinds
            if k != "auto" or mine
        ]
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
        if kind == "auto":
            self._arm_auto(num)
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

    # ── 🚀 submit when submittable ──────────────────────────────────────────────
    # An auto-submit is a watch that acts. Its gates are read from the reload (see
    # changes.submit_blockers), so keeping one armed costs nothing; firing costs what
    # pressing [s] would, plus one vote POST per backpick it carries the review onto.

    def _ex_of(self, num: int) -> dict:
        """`num`'s extras, from Mine when it is there (that is where a 🚀 lives)."""
        for vid in ("mine", *self._unres):
            if num in self._unres.get(vid, {}):
                return self._unres[vid][num]
        return {}

    def _auto_pool(self) -> list[dict]:
        return list({**self._bynum(), **self._landed}.values())

    def _arm_auto(self, num: int) -> None:
        """N → submit when submittable: arm it, and say what it is still waiting for.
        If nothing is in the way already, ask — arming something that is ready this
        minute almost always means "submit it", but the window is the safer default."""
        if num in auto_nums():
            self.notify(f"🚀 already armed on #{num}", severity="warning")
            return
        why = self._auto_blockers(num, self._bynum())
        if why:
            self._do_arm_auto(num)
            more = f" (+{len(why) - 1} more, see n)" if len(why) > 1 else ""
            self.notify(f"🚀 #{num} goes in once it is ready — waiting: {why[0]}{more}")
            return

        def answer(a: str | None) -> None:
            if a in ("now", "arm"):
                self._do_arm_auto(num)
            if a == "now":
                self._fire_auto([num])

        self.push_screen(
            ChoiceScreen(
                f"#{num} is submittable right now.\nSubmit it (and its parents) now, or arm 🚀 "
                "to submit it after a second look on the next reload?",
                [("now", "Submit now"), ("arm", "Arm 🚀"), ("cancel", "Cancel")],
            ),
            answer,
        )

    def _do_arm_auto(self, num: int) -> None:
        bynum = self._bynum()
        ch = bynum.get(num) or {}
        picks = self._arm_picks(num, bynum)
        extra = {"ps": self._chain_ps(num, bynum), "picks": picks}
        arm_watch(num, "auto", "", ch.get("subject", ""), extra)
        AUTO_WAITING[num] = self._auto_blockers(num, bynum)
        if picks:
            self.notify(
                f"🚀 also armed on {len(picks)} backpick(s): {' '.join(f'#{p}' for p in picks)}"
            )
        self._clear_sel()
        self._reapply_current()

    def _arm_picks(self, num: int, bynum: dict) -> list[int]:
        """Arm 🚀 on your open backpicks of every change `num`'s submit lands, and return
        them. Only at arm time: a pick pushed later was never seen when you said yes, so
        it is left to the backpick offer. None with `backport_autovote = false`."""
        if not BACKPORT_AUTOVOTE:
            return []
        me, pool, armed = self._my_username(), self._auto_pool(), []
        for m in self.submit_chain(num):
            for p in picks_of(bynum.get(m) or {}, pool, me):
                extra = {"ps": self._chain_ps(p["number"], bynum)}
                arm_watch(p["number"], "auto", str(m), p.get("subject", ""), extra)
                armed.append(p["number"])
        return armed

    def _chain_ps(self, num: int, bynum: dict) -> dict[str, int | None]:
        """The current patchset of every change `num`'s submit lands, as a 🚀 watch
        records it: a new one on any of them is checked for who uploaded it."""
        return {str(m): cur_ps(bynum.get(m) or {}) for m in self.submit_chain(num)}

    def _orig_merged(self, w: dict, bynum: dict) -> bool:
        """Whether a pick watch's original is in. Remembered on the watch once seen: a
        merged original leaves the open tabs, and Merged/Closed may not be loaded."""
        if w.get("orig_merged"):
            return True
        try:
            orig = int(w.get("param") or 0)
        except ValueError:
            return False
        st = ((bynum.get(orig) or self._landed.get(orig) or {}).get("status")) or (
            self._closed_last.get(orig) or {}
        ).get("status")
        if st == "MERGED":
            w["orig_merged"] = True
            save_watches()
            return True
        return False

    def _auto_blockers(self, num: int, bynum: dict) -> list[str]:
        """Everything still in the way of `num` going in unattended, for the tip and
        each open ancestor its submit takes along. [] = every gate passes."""
        if num not in bynum:
            return [f"#{num} is not loaded"]
        me, chain, why = self._my_username(), self.submit_chain(num), []
        for m in chain:
            probed = (self._reply_probe.get(m) or (None,))[0]
            why += submit_blockers(bynum[m], self._ex_of(m), me, self._locked_branches, probed)
            pw = next((w for w in auto_watches() if w["num"] == m and w.get("param")), None)
            if pw and not self._orig_merged(pw, bynum):
                why.append(f"#{m} waits for its original #{pw['param']} to merge")
        base = bynum[chain[-1]]
        for d in base.get("dependsOn") or ():
            if d.get("number") not in bynum and d.get("number") in (base.get("_open_deps") or ()):
                why.append(f"open parent #{d['number']} is not loaded")
        if effective_gate(bynum[num]) in ("pending", "run"):
            why.append("a gated submit is already in flight")
        return why

    def _auto_sig(self, num: int, bynum: dict) -> str:
        """What must not move between the two looks of the gate-12 window."""
        return " ".join(
            f"{m}:{cur_ps(bynum[m])}:{bynum[m].get('lastUpdated', '')}"
            for m in self.submit_chain(num)
        )

    def _run_auto_submits(self, collected: dict) -> None:
        """After every FULL reload: walk the armed 🚀, carry votes a new patchset lost,
        and fire those whose gates passed on this reload and the one before with nothing
        moving in between. The first passing reload announces it instead (yellow 🚀 and
        a critical banner) — that interval is the window to press N and call it off."""
        expected = {vid for vid, *_ in VIEWS if vid not in LAZY}
        if not auto_watches() or not expected.issubset(collected):
            return
        me, bynum = self._my_username(), self._bynum()
        revote: list[tuple[int, dict, str, int]] = []
        ready: list[int] = []
        for w in list(auto_watches()):
            num = w["num"]
            ch = bynum.get(num)
            closed = (self._closed_last.get(num) or {}).get("status")
            if closed in ("MERGED", "ABANDONED") or (ch or {}).get("status") in (
                "MERGED",
                "ABANDONED",
            ):
                disarm_auto([num])  # landed some other way, or gone
                continue
            if w.get("param"):
                orig = int(w["param"])
                if (self._closed_last.get(orig) or {}).get("status") == "ABANDONED":
                    disarm_auto([num])
                    self._auto_event(num, f"🚀 #{num} disarmed: its original #{orig} was abandoned")
                    continue
            if ch is None:
                AUTO_WAITING[num] = [f"#{num} is not loaded"]
                continue
            if foreign := self._foreign_patchset(w, bynum, me):
                disarm_auto([num])
                self._auto_event(num, f"🚀 #{num} disarmed: {foreign}")
                continue
            if rework := self._unreviewed_rework(num, bynum, me):
                disarm_auto([num])
                self._auto_event(num, f"🚀 #{num} disarmed: {rework}")
                continue
            for m in self.submit_chain(num):
                mc = bynum[m]
                key = (m, cur_ps(mc) or 0)
                up = (mc.get("currentPatchSet", {}).get("uploader") or {}).get("username")
                if (
                    key in self._revoted
                    or (mc.get("owner") or {}).get("username") != me
                    or up != me
                ):
                    continue
                if due := revotes_due(mc, me):
                    self._revoted.add(key)
                    revote.append((m, due, mc.get("currentPatchSet", {}).get("kind", ""), key[1]))
            why = self._auto_blockers(num, bynum)
            if why:
                AUTO_WAITING[num] = why
                AUTO_PRIMED.pop(num, None)
                continue
            AUTO_WAITING.pop(num, None)
            sig = self._auto_sig(num, bynum)
            if AUTO_PRIMED.get(num) == sig:
                ready.append(num)
            else:
                AUTO_PRIMED[num] = sig
                self._auto_event(
                    num,
                    f"🚀 #{num} goes in on the next reload",
                    f"{ch.get('subject', '')}\nN on the change calls it off",
                )
        if revote:
            self._auto_revote(revote)
        if ready:
            self._fire_auto(self._submit_targets(ready))
        self._alerts_dirty = True  # repaint the 🚀 markers (_tick, on the UI thread)

    def _foreign_patchset(self, w: dict, bynum: dict, me: str | None) -> str:
        """Bring the patchsets `w` recorded up to date. Your own (or your babysitter's)
        new patchset on any chain member keeps it armed; anyone else's is returned as
        the reason to disarm, so their code never rides along on your earlier votes."""
        seen, moved = w.get("ps") or {}, False
        if not isinstance(seen, dict):  # armed before chains: the change's own patchset
            seen, moved = {**self._chain_ps(w["num"], bynum), str(w["num"]): seen}, True
        for m in self.submit_chain(w["num"]):
            ps = cur_ps(bynum[m])
            if seen.get(str(m)) == ps:
                continue
            up = (bynum[m].get("currentPatchSet", {}).get("uploader") or {}).get("username")
            if up != me:
                return f"PS{ps} of #{m} was uploaded by {up or 'someone else'}"
            seen[str(m)], moved = ps, True
        if moved:
            w["ps"] = seen
            AUTO_PRIMED.pop(w["num"], None)
            save_watches()
        return ""

    def _unreviewed_rework(self, num: int, bynum: dict, me: str | None) -> str:
        """A chain member whose new code-changing patchset lost the review the 🚀 would
        re-cast, returned as the reason to disarm. Re-casting it would be you approving
        your own unreviewed code, so that only happens with `revote_rework = true`."""
        if REVOTE_REWORK:
            return ""
        for m in self.submit_chain(num):
            mc = bynum[m]
            kind = mc.get("currentPatchSet", {}).get("kind", "")
            if kind in QUIET_PS_KINDS or (m, cur_ps(mc) or 0) in self._revoted:
                continue
            if revotes_due(mc, me):
                return f"PS{cur_ps(mc)} of #{m} is a {kind or 'new'} patchset that lost its review"
        return ""

    def _auto_event(self, num: int, title: str, body: str = "") -> None:
        """A 🚀 milestone: loud on purpose — it merges, or is about to, unattended."""
        log_event("auto", title, body, num=num, prio=True)
        desktop_notify(title, body, "critical", num)

    @work
    async def _auto_revote(self, items: list[tuple[int, dict, str, int]]) -> None:
        """Re-cast the carried-review votes a new patchset of yours dropped. A REWORK
        only gets here with `revote_rework = true`: the votes were given for code that
        has since changed, so it still goes in, but only after a critical warning and the
        usual window."""
        for n, labels, kind, ps in items:
            text = " ".join(f"{k}{v:+d}" for k, v in labels.items())
            if FAKE:
                self.notify(f"(fake) 🚀 #{n}: {text}")
                continue
            try:
                await (await gerrit()).review(n, {"labels": labels})
            except Exception as e:
                self._auto_event(n, f"🚀 #{n}: re-vote {text} failed", str(e))
                continue
            self.paint_local_votes([n], labels)
            if kind in QUIET_PS_KINDS:
                log_event("auto", f"🚀 #{n}: carried {text} onto PS{ps}", num=n)
            else:
                self._auto_event(
                    n,
                    f"🚀 #{n}: re-voted {text} on a {kind or 'new'} PS{ps}",
                    "the code changed since those votes — it goes in after the window unless "
                    "you press N",
                )

    @work
    async def _fire_auto(self, nums: list[int]) -> None:
        """Submit (or post `gated-submit:` on) each 🚀 whose window passed, then carry the
        review onto the backpicks of everything it lands: Code-Review +2 and owner +1,
        the same votes the backpick offer casts — only onto the picks armed along with
        the 🚀. The picks keep their own 🚀, which waits for the original to merge."""
        me, bynum, pool = self._my_username(), self._bynum(), self._auto_pool()
        landed, direct, gated_ok, marked = [], [], [], []
        for num in nums:
            chain = self.submit_chain(num)
            gated = any(self._ex_of(m).get("needs_mcv") for m in chain)
            armed = {p for w in auto_watches() if w["num"] in chain for p in w.get("picks") or ()}
            # pick number -> (pick, the chain member it was picked from)
            picks = {
                p["number"]: (p, m)
                for m in chain
                for p in picks_of(bynum.get(m) or {}, pool, me)
                if BACKPORT_AUTOVOTE and p["number"] in armed
            }
            disarm_auto(chain)  # every 🚀 on the chain is answered by this one submit
            if FAKE:
                self.notify(
                    f"(fake) 🚀 {'gated ' if gated else ''}submit #{num}, {len(picks)} pick(s)"
                )
                continue
            self.begin_action(chain)
            marked += chain
            try:
                if gated:
                    await (await gerrit()).review(num, {"message": GATED_SUBMIT_COMMENT})
                else:
                    await (await gerrit()).submit(num)
            except Exception as e:
                self._auto_event(num, f"🚀 #{num} auto-submit failed", str(e))
                continue
            what = f"posted '{GATED_SUBMIT_COMMENT}'" if gated else "submitted"
            parents = f" (+{len(chain) - 1} parent(s))" if len(chain) > 1 else ""
            self._auto_event(
                num, f"🚀 #{num} {what}{parents}", bynum.get(num, {}).get("subject", "")
            )
            landed += chain
            if gated:
                gated_ok.append(num)
            else:
                direct += chain
            for pn, (p, orig) in picks.items():
                extra = {"ps": self._chain_ps(pn, bynum)}
                arm_watch(pn, "auto", str(orig), p.get("subject", ""), extra)
                pw = next((w for w in auto_watches() if w["num"] == pn), None)
                if pw is not None and not gated:
                    pw["orig_merged"] = True  # a direct submit is in the moment it returns
                self._bp_declined.add(pn)  # the offer would ask for what is being cast here
                if my_label_vote(p, me, "Code-Review") >= 2:
                    continue
                try:
                    await (await gerrit()).review(pn, {"labels": dict(BACKPORT_VOTE_LABELS)})
                    self.paint_local_votes([pn], dict(BACKPORT_VOTE_LABELS))
                except Exception as e:
                    self._auto_event(pn, f"🚀 #{pn}: carrying the review failed", str(e))
            save_watches()
        if FAKE:
            return
        self.paint_local_merged(direct)
        self.paint_local_gated(gated_ok)
        self.hands_off_gated(gated_ok)
        if marked:
            self.refresh_changes(marked)
        if landed:
            self.offer_jira_close(landed)  # sits there until you are back; Cancel is focused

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
        import datetime as dt

        now = time.time()
        if choice == "off":
            until = 0  # 0 = indefinite: falsy, but not None
        elif choice == "1h":
            until = now + 3600
        elif choice == "4h":
            until = now + 4 * 3600
        else:
            d = dt.datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
            if d.timestamp() <= now:
                d += dt.timedelta(days=1)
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
    async def _abandon_restore(self, num: int, action: ChangeAction) -> None:
        verb = {"abandon": "abandoned", "restore": "restored"}[action]
        if FAKE:
            self.notify(f"(fake) {verb} #{num}")
            return
        self.begin_action([num])
        try:
            await change_action(num, action)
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
        groups: tuple[tuple[ChangeAction, list[int]], ...] = (
            ("abandon", abandon),
            ("restore", restore),
        )
        for action, group in groups:
            for n in group:
                try:
                    await change_action(n, action)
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
                await (await gerrit()).review(n, {"message": msg})
                ok += 1
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        self.notify(f"started {what} on {ok}/{len(nums)} change(s)")
        self._clear_sel()
        self.refresh_changes(nums)

    def action_gogootter(self) -> None:
        """Ask an otter workflow on the change(s) with a change message: first pick
        which one, then type (or pick a preset of that workflow) the instructions.

        `@gogootter` addresses your own change's open issues (no text = fix everything
        open); `@arch-watch` reviews the architecture of any change on its branch
        (arch_watch_branch, master) — yours or one you review — and leaves its findings
        as your drafts. Each ask goes only to the changes its workflow acts on — your
        own ones not hands off for gogootter, the ones on that branch for arch-watch —
        rather than as a comment that triggers nothing; with only one workflow left the
        picker is skipped, with none `f` says why."""
        nums = self._targets()
        if not nums:
            return
        me, bynum = self._my_username(), self._bynum()
        mine = [n for n in nums if bynum.get(n, {}).get("owner", {}).get("username") == me]
        free = [n for n in mine if n not in hands_off()]
        arch = [n for n in nums if bynum.get(n, {}).get("branch") == ARCH_WATCH_BRANCH]
        if not free and not arch:
            self.notify(
                "no otter workflow acts here: gogootter needs your own change, not hands "
                f"off ({HANDS_OFF_MARK}, `L` lifts it); arch-watch only reviews "
                f"{ARCH_WATCH_BRANCH}",
                severity="warning",
            )
            return
        if not free or not arch:
            who = "gogootter" if free else "arch-watch"
            self._ask_input(who, free or arch, len(nums))
            return
        what = f"#{nums[0]}" if len(nums) == 1 else f"{len(nums)} changes"

        def of(part: list[int], who: str) -> str:
            share = "" if len(part) == len(nums) else f" ({len(part)} of {len(nums)})"
            n = len(ASK_PRESETS.get(who, []))
            return share + (f" · {n} preset{'s' if n != 1 else ''}" if n else "")

        self.push_screen(
            PickScreen(
                f"Ask an otter workflow on {what}:",
                [
                    (f"🦦 {GOGOOTTER_ASK} — fix your change{of(free, 'gogootter')}", "gogootter"),
                    (
                        f"📐 {ARCH_WATCH_ASK} — architecture review{of(arch, 'arch-watch')}",
                        "arch-watch",
                    ),
                ],
            ),
            lambda who: (
                self._ask_input(who, free if who == "gogootter" else arch, len(nums))
                if who
                else None
            ),
        )

    def _ask_input(self, who: str, nums: list[int], asked: int) -> None:
        """The instructions for `who`, prefilled from nothing; its presets via Up/Down."""
        what = f"#{nums[0]}" if len(nums) == 1 else f"{len(nums)} changes"
        presets = ASK_PRESETS.get(who, [])
        hint = (
            f"Up/Down: {len(presets)} preset{'s' if len(presets) != 1 else ''} · "
            if presets
            else f'no presets (add "{who}" to [ask_presets] in the config) · '
        )
        hint += (
            "Enter alone: every open comment and CI failure"
            if who == "gogootter"
            else "Enter alone: the whole commit, findings become your drafts"
        )
        if left := asked - len(nums):
            hint += (
                f" · {left} not yours or hands off ({HANDS_OFF_MARK}), skipped"
                if who == "gogootter"
                else f" · {left} not on {ARCH_WATCH_BRANCH}, skipped"
            )
        ask = self._ask_gogootter if who == "gogootter" else self._ask_arch_watch
        self.push_screen(
            PresetInputScreen(f"@{who} on {what} — instructions:", presets, hint=hint),
            lambda text: ask(nums, text) if text is not None else None,
        )

    @work
    async def _ask_arch_watch(self, nums: list[int], text: str) -> None:
        await self._post_ask(nums, f"{ARCH_WATCH_ASK} {text}".strip(), "arch-watch")

    @work
    async def _ask_gogootter(self, nums: list[int], text: str) -> None:
        await self._post_ask(nums, f"{GOGOOTTER_ASK} {text}".strip(), "gogootter")

    async def _post_ask(self, nums: list[int], msg: str, who: str) -> None:
        # a change message, not a patchset comment: a comment thread would be one more
        # unresolved comment for gogootter itself to go and "address"
        if FAKE:
            self.notify(f"(fake) {msg!r} ×{len(nums)}")
            return
        self.begin_action(nums)
        ok = 0
        for n in nums:
            try:
                await (await gerrit()).review(n, {"message": msg})
                ok += 1
            except Exception as e:
                self.notify(f"#{n}: {e}", severity="error")
        self.notify(f"asked {who} on {ok}/{len(nums)} change(s)")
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
                await (await gerrit()).review(n, {"labels": labels})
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
                await (await gerrit()).add_reviewer(n, key, state=state)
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
            await (await gerrit()).submit(num)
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
