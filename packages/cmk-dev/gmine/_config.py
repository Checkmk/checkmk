# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="type-arg"

"""gmine's settings: ~/.config/gmine.toml read once at import, the values derived from it, the documented sample and the key presets."""

from __future__ import annotations

import os
import re

from textual.binding import Binding

# --------------------------------------------------------------------------- data

FAKE = os.environ.get("GMINE_FAKE") == "1"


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
BRANCH_VERSION_TTL = 3600.0  # a branch's defines.make VERSION: moves once per release
CONFLICT_TTL = TTL_DEFAULTS["conflict_ttl"]  # mergeable re-probe cadence for an unchanged patchset
SSH_TIMEOUT_DEFAULT = 15.0  # the longest one ssh query may hold up a reload


LABEL_ABBR = {"Code-Review": "CR", "Verified": "V", "Ignore-Ownership": "O"}
HANDS_OFF_MARK = "🚫🤖"  # `L`: no automation on this change
RUNNING_MARK = "🤖"  # an otter workflow is working on this change right now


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

# How long one ssh query may take before the reload gives up on it. The tab then
# keeps its last rows, marked ⏳ (stale), until a later reload gets through. Most
# queries take 1–2 s; a slow ssh minute stretches some to 30–40 s, and every reload
# used to wait that out. Values: seconds · 0 waits for the hard 40 s limit.
ssh_timeout = 15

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

# Status the ticket passes through when its workflow has no direct move to
# jira_accept_status (Checkmk's has none from On Hold). Tried only after the direct
# move found no transition; "" turns the detour off.
# jira_accept_via = "In Progress"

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

# Gerrit accounts that review automatically (an AI reviewer): being on a change
# does not count as somebody reviewing it, so the 👤 marker still shows.
# review_bots = ["reviewmk"]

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

# An armed 🚀 re-casts Code-Review+2 + owner_label+1 that a new patchset of yours
# lost when it changes no code (a trivial rebase). A patchset that changes code
# (REWORK) disarms the 🚀 instead, unless this is true: then the review is re-cast
# onto code nobody has looked at, with a critical warning.
# revote_rework = false

# Medium-Chain-Verified (MCV) vote integration (Checkmk-specific). mcv_column =
# false hides the MCV vote column and its row in the [v]ote dialog for plain
# Gerrit instances. mcv_label is the votable label (range -1..+2).
# mcv_column = true
# mcv_label = "Medium-Chain-Verified"
# The AI review bot's vote (ai_label) as a column next to MCV, for the changes of
# ai_projects (the other repos have no such bot; [] drops the column). The vote
# is optional, it doesn't gate a submit. It comes with the list query, no request.
# ai_label = "AI-Review"
# ai_projects = ["check_mk"]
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

# The branch the arch-watch otter workflow reviews (its TARGET_BRANCH): [f] offers
# @arch-watch only for changes on it, since an ask elsewhere would start nothing.
# arch_watch_branch = "master"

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

# compass names code owners by display name, and [O] finds their Gerrit account by
# that name. Where Gerrit names someone differently ("Andi" for "Andreas"), the add
# fails; map the compass name to their username or email (the OWNERS_DEFINITION
# files list the email). Also marks them as a reviewer in the detail pane.
# [reviewer_aliases]
# "Andreas Umbreit" = "andreas.umbreit@example.com"

# Short chip labels for CI jobs in the list's CI column (job name -> chip).
# Unlisted jobs show a trimmed job name.
# [ci_labels]
# "test-gerrit" = "cv"
# "test-system-gui-pro" = "e2e"

# [f] asks an otter workflow on the change: first pick @gogootter (fixes your own
# change: open comments, CI) or @arch-watch (architecture review of any change on
# arch_watch_branch, also one you review; its findings become your drafts), then
# type the instructions.
# These presets, per workflow, fill that line with Up/Down (or complete as you type,
# Tab accepts) so you can adjust them before Enter.
# [ask_presets]
# gogootter = ["rebase onto the branch head and resolve the conflicts"]
# "arch-watch" = ["only the new dependencies"]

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

# The font `gmine --window` (the launcher) starts foot with, as foot spells it.
# A zoom (Ctrl+Plus / Ctrl+Minus) is remembered and replaces the size next time.
# terminal_font = "monospace:size=8"

# CI-trigger picker ([t]) entries (top-level keys, not under [ui]); each entry is ["<jenkins-job-name>", "<label>"].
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

# ── Workspaces ───────────────────────────────────────────────────────────────
# Local Checkmk clones gmine hands a change to (`e`), each running a Claude Code
# session in one window of the tmux session "gmine-ws" (`ctrl+e` lists them).
# A clone is bound to its branch: a change only goes to a workspace of the change's
# branch (a backpick to one of the target branch), since checking out another branch
# breaks the clone's .venv and bazel setup. `name`: a letter, then letters, digits, - _.
# [[workspaces]]
# name = "m1"
# path = "~/git/check_mk"
# branch = "master"
# [[workspaces]]
# name = "b25"
# path = "~/git/check_mk_25"
# branch = "2.5.0"
#
# The command started in the workspace, the task's prompt appended (none when you
# open Claude Code to type your own).
# workspace_claude = "claude"
#
# The terminal gmine opens to show the workspaces' tmux session (Enter on a workspace
# in the Ctrl+E list): a command, with `tmux attach -t gmine-ws` appended to it, so it
# must end where the terminal takes the command to run. Like every plain key it goes
# above the first [table] or [[workspaces]] line of the file, or it lands inside that
# table and is ignored. {title} is the window's title
# and {app_id} its app id / WM class, for the terminals that can set one (foot:
# --app-id, kitty and alacritty: --class); gmine raises an open window by the class,
# then by the title. The default is foot; for Terminator, which sets a title but no
# class and runs what follows -x:
# workspace_terminal = "terminator --title={title} -x"
# workspace_terminal = "foot --app-id={app_id} --title={title}"
#
# Override a task's prompt (comments, ci, rebase, review, backpick). Placeholders:
# {url} {num} {ps} {branch} {subject} {jobs}; a backpick also has {source_url}
# {source_branch} {sha} {local_branch}.
# [workspace_prompts]
# review = "Review {url} and leave your findings as draft comments."

# Tab to activate at startup. Values: any tab id; "" = first tab.
# start_tab = "mine"

# Prefill for the Ctrl+F search input. Values: any Gerrit query string.
# default_search = ""

# ── Keybindings ──────────────────────────────────────────────────────────────
# Remap list/diff actions to other keys (action = "key"). Key names are
# Textual's: single letters, "ctrl+x", "shift+space", "f5", "plus", ...
# Main list actions: refresh open jenkins jira detail history vote owner_plus owner_clear
#   add_reviewer publish_drafts submit trigger_ci rebase wip copy_menu
#   edit_message move_jira gerrit_search toggle_select select_range clear_select
#   toggle_detail ...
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

# Where the detail pane sits relative to the change list.
# Values: "right" (default, side by side), "below" (stacked: list on top, detail
#         under it — for narrow screens), "auto" (below while the window is
#         narrower than detail_below_under columns, right otherwise).
# detail_position = "right"

# Height of the detail pane when it sits below the list, in PERCENT of the tab.
# detail_height = 40

# For detail_position = "auto": the window width, in COLUMNS, under which the
# detail pane moves below the list.
# detail_below_under = 160

# List columns to leave out, to make room on a small screen. Any of:
# "number" (the Gerrit change number), "ps" (patchset), "age", "repo", "topic".
# hide_columns = ["repo", "topic"]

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
UI = CFG.get("ui", {})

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
OFFLINE_RETRY = 30  # seconds between reloads while Gerrit is unreachable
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
SSH_TIMEOUT = float(CFG.get("ssh_timeout", SSH_TIMEOUT_DEFAULT))
UI_DETAIL_W = int(UI.get("detail_width", 35))
DETAIL_POSITIONS = ("right", "below", "auto")
UI_DETAIL_POS = str(UI.get("detail_position", "right")).lower()
if UI_DETAIL_POS not in DETAIL_POSITIONS:
    UI_DETAIL_POS = "right"
UI_DETAIL_H = int(UI.get("detail_height", 40))
UI_BELOW_UNDER = int(UI.get("detail_below_under", 160))
# The list columns `[ui] hide_columns` may leave out: config name -> column header.
HIDEABLE_COLUMNS = {"number": "#", "ps": "PS", "age": "Age", "repo": "Repo", "topic": "Topic"}
_COLUMN_ALIASES = {"id": "number", "#": "number", "patchset": "ps", "project": "repo"}


def hidden_columns(value: object) -> frozenset[str]:
    """The known column names in a `hide_columns` value; unknown ones are ignored."""
    if not isinstance(value, list | tuple):
        return frozenset()
    names = (_COLUMN_ALIASES.get(str(v).lower(), str(v).lower()) for v in value)
    return frozenset(n for n in names if n in HIDEABLE_COLUMNS)


UI_HIDE_COLUMNS = hidden_columns(UI.get("hide_columns"))
UI_FILES_W = int(UI.get("diff_files_width", 60))
UI_COMMENTS_W = int(UI.get("diff_comments_width", 50))

CI_BOT = str(CFG.get("ci_bot", "jenkins"))
_REVIEW_BOTS = CFG.get("review_bots", ["reviewmk"])
REVIEW_BOTS = frozenset(
    str(u) for u in ([_REVIEW_BOTS] if isinstance(_REVIEW_BOTS, str) else _REVIEW_BOTS)
)
REVIEWER_ALIASES = {
    " ".join(str(k).casefold().split()): str(v)
    for k, v in (CFG.get("reviewer_aliases", {}) or {}).items()
}
CI_TRIGGER = str(CFG.get("ci_trigger_format", "start: {job}"))
OWNER_LABEL = str(CFG.get("owner_label", "Ignore-Ownership"))
OWNER_REQUIREMENT = str(CFG.get("owner_requirement", "Code-Owners"))
OWNER_COLUMN = bool(CFG.get("owner_column", True))
MCV_LABEL = str(CFG.get("mcv_label", "Medium-Chain-Verified"))
# Offer to carry a merged original's review onto its cherry-picks (see
# pending_backport_votes). Never votes unasked — it only ever raises the question.
BACKPORT_AUTOVOTE = bool(CFG.get("backport_autovote", True))
BACKPORT_VOTE_LABELS = {"Code-Review": 2, OWNER_LABEL: 1}
# Let an armed 🚀 re-cast the review a code-changing (REWORK) patchset of yours lost.
# Off, such a patchset disarms the 🚀 instead: nobody has reviewed the new code.
REVOTE_REWORK = bool(CFG.get("revote_rework", False))
MCV_COLUMN = bool(CFG.get("mcv_column", True))
AI_LABEL = str(CFG.get("ai_label", "AI-Review"))


def project_names(value: object) -> set[str]:
    """Repo names from a config value: a list of them, or one ("check_mk" is not a set of
    letters)."""
    names = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return {str(name).removesuffix(".git") for name in names}


AI_PROJECTS = project_names(CFG.get("ai_projects", ["check_mk"]))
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
ARCH_WATCH_BRANCH = str(CFG.get("arch_watch_branch", "master"))
ASK_PRESETS = {
    str(who): [str(p) for p in presets] for who, presets in CFG.get("ask_presets", {}).items()
}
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
TERMINAL_FONT = str(CFG.get("terminal_font", "monospace:size=8"))
LABEL_ABBR[OWNER_LABEL] = "O"
LABEL_ABBR[MCV_LABEL] = "MCV"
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
LAYOUT_FILE = os.path.expanduser("~/.cache/gmine/layout.json")  # dragged panes, hidden detail
WATCH_FILE = os.path.expanduser("~/.cache/gmine/watches.json")  # armed event watches
EVENTS_FILE = os.path.expanduser("~/.cache/gmine/events.jsonl")  # what fired (the n log)
DND_FILE = os.path.expanduser("~/.cache/gmine/dnd.json")  # do-not-notify until
# arch-watch's own ledger (read only): which of your @arch-watch asks it took and which
# reviews are still open — it answers nothing on the change, so this is how 📐 ends
ARCH_WATCH_LEDGER = os.path.expanduser("~/.cache/otter/arch-watch/ledger.json")
# The otter workflows' commit gates: per consumer, the producers whose commit marks
# (~/.cache/otter/marks/<producer>.json, arch-watch's for one) it waits for before it
# fixes a commit. ctrl+g edits gates.json; the workflows only read it.
OTTER_GATES = os.path.expanduser("~/.config/otter/gates.json")
OTTER_MARKS = os.path.expanduser("~/.cache/otter/marks")
# the changes each otter workflow is working on right now (AutomationLocks): 🤖
OTTER_LOCKS = os.path.expanduser("~/.cache/otter/locks")
OTTER_GATE_CONSUMERS = {"gogootter-mine": "gogootter", "gerrit-babysit": "babysitters"}
# how the detail pane colours a mark's verdict (arch-watch's verdicts; others: cyan)
MARK_COLORS = {
    "clean": "green",
    "not-flagged": "green",
    "findings": "yellow",
    "findings addressed": "green",
    "gave-up": "red",
}
NET_LOG = os.path.expanduser("~/.cache/gmine/net.log")  # every Gerrit request (opt-in)
# Both logs are append-only and rotate at one previous generation (.1) — bounded disk,
# and the last few hours are always still there when you go looking.
NET_LOG_MAX = int(CFG.get("net_log_max", 2_000_000))
CRASH_LOG_MAX = 1_000_000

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
ABSENCE_SECRET = (
    "gmine-absence-ical"  # the cmk_dev_lib.credentials.credentials secret --configure stores
)


VACATION_CACHE = os.path.expanduser("~/.cache/gmine/absence.ics")
VACATION_TTL = float(CFG.get("vacation_ttl", 21600.0))  # 6h — a day's absences don't move


WINDOW_TITLE = str(CFG.get("window_title", "gmine"))  # for activate-window-by-title on click


# ------------------------------------------------------------------ URL routing
# gmine is (optionally) the system's default browser, so every link on the desktop
# passes through it: Gerrit change links open in gmine, the rest go to the browser.
# [[routes]] inserts a middle tier — send a URL to the app that owns it instead
# (GitHub links to the GitHub PWA, meet.google.com to the Meet app, …). First
# match wins; `gmine --list-apps` prints the ids to put in the config.
ROUTES = [r for r in CFG.get("routes", []) if isinstance(r, dict)]


# ------------------------------------------------------------------- workspaces
# Local clones that run a Claude Code session on a change (see _workspaces).
WORKSPACES_CFG = [w for w in CFG.get("workspaces", []) if isinstance(w, dict)]
WORKSPACE_CLAUDE = str(CFG.get("workspace_claude", "claude"))
WORKSPACE_TERMINAL = str(CFG.get("workspace_terminal", "foot --app-id={app_id} --title={title}"))
WORKSPACE_PROMPTS = {str(k): str(v) for k, v in CFG.get("workspace_prompts", {}).items()}
WORKSPACE_FILE = os.path.expanduser("~/.cache/gmine/workspaces.json")  # who works on what
WORKSPACE_STATE_DIR = os.path.expanduser("~/.cache/gmine/ws")  # written by Claude's hooks
WORKSPACE_TERMINAL_LOG = os.path.expanduser("~/.cache/gmine/terminal.log")  # its stderr
WORKSPACE_SETTINGS = os.path.expanduser("~/.cache/gmine/ws-claude-settings.json")


# ---------------------------------------------------------------- CDP fallback
# Same goal as the extension (navigate a window that is already open), for a Chrome
# that policy won't let you load an extension into. Needs Chrome started with
# --remote-debugging-port; off unless `cdp_port` is set, because that port lets any
# local process drive the browser. `gmine --install-cdp-launcher` wires up the flag.
CDP_PORT = int(CFG.get("cdp_port", 0) or 0)


JIRA = str(CFG.get("jira_url", "https://jira.lan.tribe29.com/browse/"))
WERK = str(CFG.get("werk_url", "https://checkmk.com/werk/"))
CRASH = str(CFG.get("crash_url", "https://crash.checkmk.com/gui/crashreportgroupview/show/"))
TICKET = str(CFG.get("ticket_pattern", r"(?:CMK|SUP)-\d+"))
TICKET_RE = re.compile(rf"\b{TICKET}\b")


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
# The workflow has no edge from On Hold to In Acceptance: such a ticket is moved here
# first (no comment), then on. Only tried when the direct move finds no transition.
JIRA_ACCEPT_VIA = str(CFG.get("jira_accept_via", "In Progress"))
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
MERGE_BRANCHES = [str(b) for b in CFG.get("merge_branches", ["master", "2.5.0", "2.4.0"])]
MORE_KEY = "__more__"  # row key for the load-more sentinel
