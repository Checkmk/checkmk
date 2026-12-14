# gmine — a Textual TUI for Gerrit changes

Browse and act on your Gerrit changes from the terminal: vote, comment, trigger CI,
rebase, manage reviewers, read syntax-highlighted diffs — without leaving the keyboard.
Built for Checkmk's Gerrit but [configurable](#configuration) for any Gerrit instance.

```
┌ Mine ─ Review ─ CC ─ Closed ─ Merged·master ─ Search ──────────────────────┐
│  change list (chains, state, CI, votes, age, comments)   │  detail / diff   │
└──────────────────────────────────────────────────────────────────────────────┘
```

## Requirements

- **The `gmine` package from a check_mk checkout** (Python ≥ 3.14), which brings the
  `gmine` command and its dependencies — see _Quick start_. It is not on PyPI.
- **SSH access to Gerrit** — used for the change queries (`gerrit query`).
- **The Gerrit HTTP password**, for the REST API (diffs, comments, votes, …), found
  the same way as by the other cmk-dev tools (see [credentials.md](credentials.md)):
  `--gerrit-username-var` / `--gerrit-api-token-var`, `~/.netrc`, or the desktop
  keyring. With none of them gmine asks once in the terminal before it starts
  (`--store-credentials yes` keeps the answer in the keyring).
  Generate the token in Gerrit → Settings → HTTP Credentials.
- Optional, for desktop integration (Ubuntu/GNOME): `libnotify-bin` (notifications),
  `python3-gi` (dock badge), the `foot` terminal, and the
  _activate-window-by-title_ GNOME extension (click-notification-to-focus).

## Quick start

```sh
uv tool install [--editable] packages/cmk-dev/gmine   # in a check_mk checkout
GMINE_FAKE=1 gmine      # try it on sample data, no Gerrit needed
gmine --configure       # connection, tokens, key preset, desktop
gmine                   # run it
```

With `--editable` the command runs the checkout's code; without it, it is a copy
that needs `--reinstall` after a change. `.venv/bin/gmine` works as well, after
`bazel run //:create_venv`.

`gmine --configure` checks the Gerrit connection (one ssh query, one REST call) and
gets what is missing with the same lookups gmine uses at startup
([cmk_dev_lib.credentials](credentials.md), like the other cmk-dev tools): the Gerrit HTTP
token (`--gerrit-*-var`, `~/.netrc` or the keyring, else a prompt that stores it in the
keyring), the Jira personal access token (`jira_token_cmd`, `~/.netrc` or the
keyring; a `$JIRA_PAT` that only your shell has is offered for the keyring, since a
gmine started from the launcher can't see it) and the Personio absence iCal link (kept
in the keyring as a secret — anyone holding it reads everyone's absences). Tokens never
go into the config. `key_preset` (and `gerrit_*` when you change the connection) is
written to `~/.config/gmine.toml` without touching its comments or tables; a new file
is the documented sample (`gmine --config-sample`) with every setting commented out, so
gmine's defaults keep applying. It ends by offering the launcher
(`--install-desktop --autostart`) and the Gerrit link handler (`--install-url-handler`).

By default gmine derives the Gerrit host/port/user/project from the `origin` remote of
`$CMK_REPO` (`~/git/checkmk`). To run without a checkout, set `gerrit_host`
(and friends) or `gerrit_url` in the config, or pass `--gerrit-url` — see below.
Without any of them it uses the package's default Gerrit.

## Command line

`gmine` alone runs the TUI. Everything else is for setup or one-off actions; the setup
options each run and exit.

| Option                                              | What it does                                                                                                                                                                                |
| --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--gerrit-url`, `--project-name`                    | Gerrit REST base and project (defaults: `gerrit_url` / `gerrit_project` in the config)                                                                                                      |
| `--branch B`                                        | put `B` first among the Merged·&lt;branch&gt; tabs                                                                                                                                          |
| `--gerrit-username-var`, `--gerrit-api-token-var`   | environment variables holding the Gerrit user and HTTP token                                                                                                                                |
| `--store-credentials VALUE`                         | store the credentials in the local keyring (any non-empty value, e.g. `yes`)                                                                                                                |
| `--configure`                                       | walk through connection, tokens, key preset and desktop (see above)                                                                                                                         |
| `--config-sample`                                   | print the documented `gmine.toml`                                                                                                                                                           |
| `--install-desktop` (`--autostart`, `--force`)      | write the launcher `.desktop`; also start at login; overwrite existing files                                                                                                                |
| `--window`                                          | open gmine in its own foot window at its last font size (what the launcher runs)                                                                                                            |
| `--install-url-handler` / `--uninstall-url-handler` | make gmine the default browser for Gerrit change links, or undo it                                                                                                                          |
| `--open URL`                                        | focus a Gerrit change link in gmine (starting it if it isn't running), or hand another link to its `[[routes]]` app; exit 0 if it did, 1 if the link is neither (what the URL handler runs) |
| `--list-apps`                                       | the app ids and WM classes for `[[routes]]`                                                                                                                                                 |
| `--install-app-router`                              | the Chrome extension that navigates an open app window                                                                                                                                      |
| `--install-cdp-launcher [PORT]`                     | the same for a Chrome that blocks extensions (port 9222)                                                                                                                                    |
| `--install-cdp-profile [DIR]`                       | move Chrome's data to DIR (default `~/.config/google-chrome-cdp`) so its debugging port works (Chrome 136+)                                                                                 |
| `--net-log`                                         | log every Gerrit request (see Performance)                                                                                                                                                  |
| `--net-stats`                                       | tally the request log; works while gmine runs                                                                                                                                               |

## Tabs

| Tab                  | Contents                                                                                                                              |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| **Mine**             | your open changes                                                                                                                     |
| **Review**           | open changes you're reviewing (incl. WIP drafts the owner put you in the attention set on — Gerrit's `reviewer:` hides WIP otherwise) |
| **CC**               | open changes you're CC'd on (incl. such WIP drafts where your role is CC)                                                             |
| **Closed**           | your merged/abandoned changes (paged)                                                                                                 |
| **Merged·\<branch>** | latest merged changes on an edition branch — `b` switches branch                                                                      |
| **Search**           | results of a `Ctrl+F` Gerrit query (paged, with history)                                                                              |

Closed/Merged/Search load lazily on open and cache between runs. The change list shows
relation **chains** (`┌` tip, `│` stacked on the row below, `└` base; `├` for a **fork** —
a change branching off the base below rather than continuing the stack; `┆` when a chain
neighbour isn't drawn here — either outside the current tab (e.g. the base of a stack you
review but don't own; `E` pulls those off-view members in) or **snoozed** (`Z` reveals it
and the chain is drawn whole again)),
a **State** chip, **CI** status per job, **votes**
(CR / Owner / MCV / Verified), **patchset count**, **age**, **💬 unresolved / 💭 mine /
✓ resolved / ✎ drafts / 🦦 gogootter asked / 📐 arch-watch asked**, **reviewers** (CC'd dimmed), and a 📌/💤/!/👤 marker column.

The subject carries a few prefixes read from the commit message: **🔧** the change adds
a werk, **🎫** it names a Jira ticket, **💥** it has a `Crash-Group-ID:` trailer (it fixes
a crash report; `X` opens the crash group).

On a small screen, `[ui] hide_columns` leaves columns out of every tab. Any of
`"number"` (the Gerrit change number; `"id"` works too), `"ps"` (or `"patchset"`), `"age"`,
`"repo"` (or `"project"`) and `"topic"`; unknown names are ignored. For example
`hide_columns = ["repo", "topic", "age"]`. The change number is still in the detail pane,
and `g` still opens the change.

**💬 vs 💭** — the unresolved count is split by _who had the last word_. Yellow `💬N`
counts the threads someone else spoke in last: those are for you. Dim cyan `💭N` counts
the threads you spoke in last — you are waiting on _them_, so nothing there is new work
for you, and a row showing only `💭` is one to scroll past. (A thread where they replied
to _you_ is `💬`, and also raises the `↩` marker: your turn in a thread you took part in.
It goes with the last open thread; a resolved one never keeps it.) The split costs **no** extra request:
`probe_reply` already fetches `changes/N/comments` for every change with unresolved
comments to drive `↩`, and classifies the threads in the same pass. Until that async
probe answers — and for views that don't run it — everything counts as `💬`, exactly as
before; the bulk `unresolved_comment_count` stays authoritative, so a stale probe can
shift the split but never the total.

**📐** — your own `@arch-watch` (`f`) sits on the current patchset and its review is
not done yet. arch-watch answers nothing on the change (its findings are your drafts,
plus a Slack DM), so gmine reads its ledger `~/.cache/otter/arch-watch/ledger.json`
(locally, no request) to see which asks it took and which reviews are still open.
Dimmed when an ask nobody took is older than arch-watch's one-day window.

**🦦** — your own `@gogootter` (`f`) sits on the current patchset and gogootter has not
answered it yet ("gogootter has pushed / looked at"): the otter workflow still owes the
change a run. Dimmed once the ask is older than gogootter's two-hour window — it will not
run any more, ask again. A new patchset clears it. Read from the change messages the ssh
query already returns: **no** extra request.

**Carried-over votes** — Gerrit clears Code-Review votes when a new patchset lands, which
hides exactly the vote you most want to see: a `+2` given _with_ review comments means
"+2 once these are implemented", and implementing them is what wipes it. A reviewer with
no vote on the current patchset therefore keeps their newest earlier one, chipped dim
behind a `⟲` (`⟲+2`) in the Reviewers column, and shown as `CR +2 ⟲PS3` in the detail
pane's Votes block — the same "bubbled up from an older patchset" marker the comment
preview uses. A vote on the current patchset always wins, and a later removal or
downgrade buries the older one rather than letting it resurface. Costs **no** Gerrit
request: the votes are recovered from the change messages the list query already fetches.

**Carrying a review onto the picks.** When a change merges — or goes into a gated submit —
its cherry-picks still sit there waiting for a review that already happened on the
original. The moment gmine sees that — the targeted refresh after you submit or gated-submit
the original, or any reload — it offers to post **Code-Review +2** and **`owner_label` +1**
on your own open picks of it, listing every change it would touch and which original it
came from. A chain counts as a whole: gated-submitting the tip lands its parents too, so
the picks of those parents are offered along with the tip's. It never votes unasked (the one exception is a 🚀 original, see **Submit when
submittable**), it stands down while any other screen is up, and a
declined offer is not raised again in that session. `backport_autovote = false` turns the
offer off entirely.

The pairing for a _vote_ is **Change-Id only** — not the sandbox-topic tie the 🍒 also
accepts. A topic slug is task-level: two changes on one sandbox branch share it, so it
would pair a pick with a sibling that was never its original. Good enough to draw a 🍒
beside, nowhere near good enough to cast a +2 with. Picks that are WIP, not yours, or
already carrying your +2 are skipped, and Verified is left to Jenkins. The detection is
free (it reads the rows every tab already holds, the cached Closed/Merged ones included); a confirmed offer costs **one** POST
per change, the same as pressing `v` on each.

**👤 — nobody is reviewing this yet.** Your own open change with no reviewer on it is
work that is going nowhere, and the list used to look exactly like one that is under
review. The marker column flags it, and `a` (add reviewer) or `O` (suggest owners from
compass) is the fix. Three cases are exempt, because for them an empty reviewer list is
the correct state: a change that is not **yours** (staffing it is its owner's job, and
Review/CC are full of those), a **WIP** (you are not finished, so nobody is waiting on
you), and a **🍒** (the original carried the review — asking per edition is how a backport
chain collects three redundant +2s). Jenkins, the review bots (`review_bots`, default
`reviewmk`) and the CCs don't count as reviewers: Jenkins votes Verified, an AI reviewer
adds itself to every change and staffs none, a CC is kept informed. Costs nothing —
`allReviewers` comes with the list query, the CC list and the WIP state with the extras
call every view already makes.

**Backports (🍒 ↴)** — when a fix introduced on `master` is carried down to a release
branch, the pick carries a **🍒** in the Branch column and the change it came from carries
**`↴n`** — n of its picks are on screen. A middle member of a family wears both. Each mark
is drawn only when the _other_ end is loaded — in this view or any other, so a pick keeps
its 🍒 once the original has **merged** out of the open tabs and is only in Closed or
Merged·<branch> (both restored from the cache at startup). Two changes count as the same work when they share a
**Change-Id** — `werk cherry-pick` keeps the commit message, so a clean pick carries the
original's — **or** the same `gw` sandbox topic on a different edition
(`sandbox/<user>/master/<slug>` ↔ `sandbox/<user>/2.5.0/<slug>`). The topic half matters
more than it sounds: a pick that had to be _adapted_ for the older edition is a new commit
with a new Change-Id, and on the Change-Id alone gmine cannot tell it from work invented on
2.5.0. The slug names the task and the base names the edition, so it can. Because the
topic is per _task_, not per commit, the topic tie also needs the **same subject**, and it
only pairs changes the Change-Id leaves unpaired: a change with a Change-Id relative on the
other's branch already has its counterpart there. Without that, every master change of a
backported chain got a `↴n` counting the whole topic below — siblings and abandoned
attempts included. Sitting on a release branch is not enough on its own, because work is
authored directly on `2.5.0` too — a SaaS fix, a test — and marking those claimed a
backport that never existed and sent `B` off to search for a family that does not exist.
The marks therefore fall away by themselves in a branch-scoped view (Merged·2.5.0, a
`branch:` search), where no row has a relative above or below it.

Both are read off the rows in the view at render time and never stamped onto the change, so
they survive a targeted row repaint (a vote, a reply) as well as a full reload — stamping
them on in the layout pass is exactly how the 🍒 first went missing on the one path that
rebuilds a row from a change fetched on its own.

**`B` moves along the family**, in either direction: from a 🍒 to the change it was
picked from, from a `↴n` to the pick(s) below it, and a middle member offers both ends.
One target moves the cursor (switching tab first if the change is loaded in another one);
several open a picker, branch by branch, newest first. It follows the same tie the marks use — Change-Id, or the sandbox
topic's slug for an adapted pick — and the list query already returns `id`, `branch` and
`topic`. Only
when no relative is loaded at all does `B` cost **one** query, `change:<Change-Id>`, which
lands the whole family in Search — it answers both "where did this come from" and "was
this ever picked down". Marking costs nothing.

Each chain is one **contiguous block**, laid out from its topology alone — so the shape
never depends on the order Gerrit returned the changes in, and blocks still sit
newest-first by their earliest member. That ordering matters: Gerrit sorts by last update,
and the layout used to be derived by walking tip-by-tip and claiming changes first-come,
so on a fork whichever tip came first took the base and the other was dumped at the end of
the list looking standalone. Any CI vote, comment or rebase could flip the whole rendering
with the topology unchanged. **Pinning** a change floats its entire block, so a pinned
mid-chain member keeps neighbours its connector actually describes.

The bottom line is a legend for the marks in the list: `!` attention, chain glyphs
`┌│└ ├ ┆`, CI `✓ ✗ ●`, 💬 unresolved / 💭 mine, ✎ drafts, ↩ your turn, 🍒 ↴n backports,
🔧 werk, 💥 crash and the vote chips.

## Keys

Press **`?`** or **`F1`** in the app for the always-current list. Highlights:

**Navigation** — `↑↓` move · `Ctrl+↑/↓` jump commit chains · `Ctrl+Shift+↑/↓` top/bottom
· `PgUp/PgDn` ±25 · `Shift+←/→` switch tab · `#` go to a change (searched in Gerrit
when no tab has it) · `/` filter the list · `B` move between a 🍒 and its original
(picker when the family is larger) · `b` on the Merged tab picks its branch · `I` hides
or shows the detail pane.
`Esc` closes the filter, `Ctrl+Shift+C` copies marked text (list, detail pane and diff),
`Ctrl+Q` quits.

The `Ctrl+F` prompt starts with `default_search`, completes Gerrit query operators
(`Tab` accepts) and lists the last `search_history` (10) queries; `↓` moves into them.

**In dialogs** — comment editor: `Ctrl+S` / `Ctrl+J` / `Ctrl+Enter` send, `Ctrl+R`
toggles resolved · commit-message editor (`m`): `Ctrl+S` saves as a new patchset · vote
dialog: `←/→` pick a value, `↑/↓` switch the label row · confirmations: `y` is yes ·
`Esc` cancels everywhere.

**Expand chain** — `E` on a change reveals the **off-view members of its chain** — the
stacked changes you're not owner/reviewer/CC on, so the tab's query never returned them.
They're fetched transitively (both directions, open only) and shown inline as full chain
members, **dimmed with the owner tagged** in the subject (`‹alice›`). Press `E` again on
the same chain to collapse them. Revealed rows survive background reloads but are dropped
once they merge/abandon or you get added to them. (Needs live Gerrit; not in `GMINE_FAKE`.)

**Views** — `Enter`/`d` open the diff · `h` change log · `g` open in Gerrit · `j` Jenkins
· `J` Jira · `X` crash group · `y` copy menu (hash/links/Jira/crash group) — `y` works
in the diff view too, where it also offers the selected file's path.

The **change log** (`h`) is the full timeline, newest first: uploads, votes, rebases and
hashtags from the ssh query, interleaved with the **file-line review comments** from REST
— each shown with its `path:line`, author and resolved state. Those comments are the point:
the ssh query passes `--current-patch-set`, so its own `comments` array carries change
messages in full but almost no inline ones (a change with 21 review comments listed none
of them), which is why the log used to look half-empty. Patchset-level comments are _not_
repeated here — Gerrit already records each as a change message. `j` toggles the Jenkins
noise, hidden by default. The comments come from the same single request the detail pane
makes, so opening `h` on the row you're on adds nothing; only a change you haven't
previewed costs one GET.

The detail pane's commit message links `CMK-`/`SUP-` tickets to Jira, `Werk #NNNN` (and a
leading bare werk id) to checkmk.com/werk, and the id of a `Crash-Group-ID: NNNN` trailer
to the crash server's group view — **only the id is the link**, the trailer key stays
plain. `X` opens that crash group in the browser (a picker if the message names several),
and it's in the `y` copy menu too. Configure via `crash_url` (`""` disables).

**Out of office** — a reviewer who is away today gets a leading 🌴, in the Reviewers
column, in the detail pane's code-owners list and in the `O` suggest-code-owners picker,
so you can see at a glance that the person you're waiting on — or the one you're about to
add — isn't going to answer. The source is an iCal feed of time-off
events (Personio: _Settings → Calendar → iCal link_): `gmine --configure` keeps it in
the keyring, or set it as `vacation_ical_url`; unset means no marks. **That URL is a
bearer secret** — it needs no login, so anyone holding it can read the whole company's
absences. Keep it out of any repo.

One GET per `vacation_ttl` (default 6 h) covers everyone, so this costs nothing per
change or per row and no Gerrit requests at all; a stale cache is used when the network
is gone, and any failure degrades to "nobody is away" rather than an error. Only
`[Time off]` events count — a feed that also carries a public-holiday calendar won't
mark reviewers in other countries as away on a German state holiday — and
`…, Substitute: <name>` resolves to the person who is _away_, not the one covering.
Personio names are matched against both the Gerrit username and display name, deriving
umlauts (`Fürst` → `fuerst`), dropped accents (`Račić` → `racic`) and compound names
(`Yunta Hernandez` → `alejandro.yunta`). Nicknames can't be derived from a name, so map
those in `[vacation_aliases]` (`"Jay Shah" = "dhananjay.shah"`).

A **half day** gets ⏳ instead of 🌴 (`vacation_half_mark`), so someone in for the
morning doesn't read as gone. The `(½ first day)` / `(½ last day)` annotation applies to
that _end_ of a booking — the days between are full — and a few-hours booking is always
partial. Bookings are summed per day rather than flagged, so two half-day bookings on one
date correctly read as a full day away (that happens) — only a total under a whole day
gets ⏳ — an hourglass rather than a second holiday glyph, because what it tells you in
practice is that this one will take longer. Both marks are double-width codepoints on
purpose: a narrow one (⛱ U+26F1 is East_Asian_Width=Ambiguous) has the terminal advance
one cell while the font paints the emoji across two, so it overdraws the first letter of
the name. A narrow mark set here is padded with a space rather than left to spill.

**Actions** — `v` vote (arrow-navigable) · `o` Owner +1 · `Ctrl+o` remove the Owner
vote (posts the label as 0, which drops the approval) · `a` add reviewer/CC ·
`O` suggest code owners · `D` remove reviewer/CC · `A` reviewer attention ·
`Ctrl+a` take yourself out of the attention set on every row of the tab (after a
confirm; one request per change that has you) · `t` trigger CI
· `f` ask an otter workflow (see below) · `s` submit ·
`R` rebase · `w` WIP toggle · `x` abandon/restore · `m` edit commit message ·
`M` move the Jira ticket · `c` comment · `C` checkout commands (fetch / checkout /
cherry-pick / pull lines for the current patchset, to copy) · `e` send to a workspace
(Claude Code in a local clone) · `Ctrl+E` workspaces (see **Workspaces**) · `!` toggle your attention ·
`r` respond to the change's patchset-level comments · `p` publish drafts ·
`Ctrl+F` search Gerrit · `Ctrl+R` reload.

`f` posts a change message that an otter workflow acts on. It first asks which:
**🦦 @gogootter** (first, so Enter picks it) fixes your own change — open comments, CI
failures; **📐 @arch-watch** reviews the architecture of any open change on
`arch_watch_branch` (master), also one you review, and leaves its findings as your
drafts. Then it asks for the
instructions that ride along after the name; Enter on an empty line sends the bare
`@gogootter` (fix everything open) or `@arch-watch` (the whole commit). Each ask skips the
selected changes its workflow can't act on — gogootter the ones not yours or hands off,
arch-watch the ones on another branch, where an ask would start nothing. With only one
workflow left the picker is skipped; with none, `f` says why (`L` lifts hands-off). Presets per workflow, in the
config's `[ask_presets]` table (`gogootter = […]`, `"arch-watch" = […]`), fill the line
with Up/Down (or complete as you type, Tab accepts), so a stock instruction like
"rebase onto the branch head and resolve the conflicts" is one key away and still
editable. The picker shows how many presets each workflow has (`· 7 presets`), the
instructions dialog lists every preset's text under the line (the one Up/Down filled
in marked `›`), or names the config table when there are none. One
request per change.

`R` asks what to rebase onto before it posts: **Parent tip** (first, so Enter picks
it) keeps the chain and only picks up a newer parent patchset, or **Head of
&lt;branch&gt;** (`master`, `2.5.0`, …), which Gerrit does via `base: ""` and which
drops the dependency on the parent change. Esc posts nothing. Either way it is the
same single request — a `409` still means "already up to date, or conflicts, rebase
locally".

On a change in a chain, a third option **Whole chain (N changes) onto head of
&lt;branch&gt;** rebases the entire open chain the change belongs to, bottom first: the
bottom-most open change goes onto the branch head, then every change onto its parent's
new patchset, each only after its parent's rebase has returned. Forks are included. A
`409` on a change whose parent didn't move counts as "already up to date" and the run
goes on; on a change whose parent was just rebased it means conflicts, and that change
and everything stacked on it stay put (other forks still go). It costs one request per
change in the chain plus one refresh, and it only sees chain members gmine has loaded,
like `s`. Children are found from their own `dependsOn`, so a child still on an old
patchset of its parent — which Gerrit leaves out of the parent's `neededBy` — is part
of the chain too. A bottom change whose parent gmine hasn't loaded is rebased onto that
parent instead of the branch head, so its dependency is never dropped.

`t` opens a filterable job picker. Its **first** entry, `ALL N heavy tests — one
comment`, fires the whole `heavy_jobs` set in a **single** comment (one `start:` line
per job) instead of one comment per job — the expensive system/e2e runs the per-change
CV never starts by itself. Everything else in the picker still starts exactly one job.

One comment carrying several `start:` lines really does start every job — verified
2026-08-12 on change 150355, where a two-line comment produced `test-system-gui-pro/9`
and `test-system-gui-ultimate/4`, which Gerrit itself reported as `(1/2)` and `(2/2)`.
Still worth a glance: a posted comment has never been proof a job runs, and a wrong
job name fails silently, so confirm one `Build Started` per job appears.

**The `(n/m)` labels are the catch.** One comment is one trigger _event_, so Jenkins
treats the jobs as a single set and posts **no** per-job `Build Successful` / `Build
Failed` until every member has finished — the Verified vote likewise lands once, at the
end. On the same change `test-system-gui-ultimate/4` sat green in Jenkins for twenty
minutes with nothing said on the change, while `test-system-gui-pro/9` was still going.
gmine reads job state from the change messages, so during that window it shows every
job in the set as still running: accurate about Gerrit, behind Jenkins.

So the combined entry trades per-job feedback for one request. Prefer it when you want
a whole set and will read the outcome at the end; start jobs individually when you want
each result as it lands, or when one job is much slower than the rest.

`D` lists everyone on the change except its owner and the CI bot, each tagged
`— reviewer` or `— CC` (`allReviewers` mixes the two, so the tag is the only way to
tell), then confirms before deleting — which drops that person's votes too. Like `a`
it follows the marked selection (`Space`) when there is one: the label shows `×N` for
how many of the marked changes the person is on, and only those N are touched.

`O` ranks the change's code owners by how many of its files they own and adds the one you
pick as reviewer or CC. It follows the marked selection too, and scopes the add per
person: the label shows `→ N changes` for how many of the marked changes are missing
them, only those N are touched, and someone already on all of them isn't offered. The
_candidate list_ comes from a single change — the ×file ranking only means anything
within one file set — the cursor's change when it's part of the selection, otherwise the
first marked row.

The candidates are the **component owners from master**, out of the same compass registry
the detail pane's ⊙ list reads (see **Request budget**), so the two always agree. Asking
Gerrit instead would answer from the OWNERS files of the change's _target branch_: on a
2.5.0 change that offers a different set of people than the detail pane shows, and on the
stable branches older than 2.5.0 — which carry no OWNERS files at all — it offers nobody.
Gerrit's per-file resolution is kept only for a Gerrit that compass knows nothing about.

Every owner is offered, not the top handful. Candidates who are **away today** carry the
same leading 🌴 / ⏳ as the Reviewers column, and the list scrolls when it outgrows the box.

`v`, `w` and `x` follow the marked selection too, so a review pass can be finished in one
keypress:

- **`v` vote** — the dialog is the same, headed `N selected changes  ·  #… #…` instead of
  one subject, and `Enter` sends the picked CR / Owner / MCV labels to every marked change
  (one request each, rows dimmed with ⟳ until the single refresh at the end, failures
  reported per change). Submitting stays single-change: `s` is the action that classifies
  gates and parents across a selection, so the vote dialog's **Submit (merge)** button is
  only offered when exactly one change is targeted.
- **`w` WIP toggle** — each target flips its _own_ way, like `!` attention: a mixed
  selection makes the WIP ones ready and the ready ones WIP, rather than forcing one
  direction onto rows whose state you can't see.
- **`x` abandon/restore** — split by status: already-abandoned targets are restored, all
  others abandoned, both behind a **single** confirm that lists each group. A lone restore
  still goes straight through, and because a status flip moves rows between the open tabs
  and Closed it ends in a full reload rather than a targeted patch.

`s` is medium-chain aware: when a change is mergeable except for the
**Medium-Chain-Verified** gate, `s` posts `gated-submit: medium-chain` (Gerrit rebases
the chain, runs composition + integration, and auto-merges on green / votes −1 on red)
instead of a direct submit; changes blocked by other gates are left alone. Changes with
no medium-chain requirement submit normally.

It follows the marked selection (`Space`) like `a`/`D`/`O`. Each marked change is
classified exactly as a lone `s` classifies one, and a **single** confirm then does each
group's right thing: submit the ready ones, post `gated-submit:` on the MCV-gated ones,
and report what it is skipping (already gating, blocked by other gates, on a frozen
branch) instead of firing a doomed request at it. Marking a whole chain is one submit of
the tip, not one per member — the parents ride along, so the covered ancestors drop out
of the target list rather than earning a 409. The submits run in sequence, each failure
is reported on its own change, and every chain that moved is patched in **one** refresh
at the end. In the list the **MCV** vote column is blank
for un-gated changes and shows `0` only once the gate applies.
The **AI** column next to MCV shows the AI review bot's vote (`ai_label`,
`AI-Review`) for the repos in `ai_projects` (default `["check_mk"]`, `[]` drops the
column); elsewhere it stays blank. The vote is optional: it doesn't gate a submit. It
comes with the list query, no request.

**Moving the Jira ticket** (`jira_close = true`, off by default) — after a successful
submit, gmine asks once per closable ticket named in the commit message: _Move CMK-NNNNN
in Jira?_, with the ticket's summary and its current status → the targets. Three buttons:

- **Resolve** — transitions to `jira_close_status` with `jira_close_resolution`.
- **In Acceptance** — `jira_accept_status`, for a change that merged but still wants QA.
  No resolution is sent; the ticket stays open. The button carries the configured status
  as its label. Its comment (`jira_accept_comment`) **mentions the reporter** — `{reporter}`
  becomes `[~name]`, so whoever filed the ticket gets the notification that it _can be
  tested with the next daily build_. The modal names them up front (_pings …_), and the
  slot drops out cleanly when the ticket has no reporter. The mention costs no extra
  request: the reporter rides on the status GET the modal already makes.
  Checkmk's workflow has no direct move from _On Hold_ to _In Acceptance_: when the
  direct transition is missing, the ticket first goes to `jira_accept_via` (default
  _In Progress_, no comment), then on to In Acceptance with the comment. `""` turns
  that detour off. A ticket that is already In Acceptance is not offered the move.
- **Cancel** (or `Esc`) — leaves the ticket alone.

Both moves post a comment linking the change (`jira_close_comment` /
`jira_accept_comment`). Nothing ever moves unattended, and a chain submit asks per ticket,
one modal after the other. This is gmine's only write to a system other than Gerrit.

**Cancel is what the keyboard hands you.** The modal arrives on its own schedule —
after the submit POST, after the status GET — so `Enter` must not be the answer that
writes to Jira. Three rules keep a keystroke aimed at the list from answering it:
**Cancel is focused** on mount (Resolve stays leftmost and red — it is the subject of
the question, not the default); `←`/`→`/`Tab` **clamp** at the ends rather than wrapping,
so one arrow past Cancel no longer lands back on Resolve; and for **1 s after the modal
mounts nothing answers it at all**, buttons and `Esc` alike. Resolving is therefore
`←` `←` `Enter`, or a click.

Press **`M`** to ask the question again, for the marked changes (or the one under the
cursor) — the offer after a submit is a single moment, and Cancel ends it. `M` also
covers a ticket whose change landed outside gmine. It ignores `jira_close` (pressing
the key _is_ the prompt) and says so when the commit message names no closable ticket.

Both submit paths ask, the **gated** one included: that change merges minutes later, on
green, but "this ticket is done" is decided when you press `s` — so the question comes
then rather than from a merge watcher that would have to survive a restart to ever ask it.
Only changes that really went in are offered (a failed submit in a selection is skipped).

Either path asks for the **whole chain**, not just the change under the cursor: a submit
takes its parents along and a gated run rebases and lands them too, so the parents'
tickets are as done as the tip's. Tickets are deduped across the chain, so a stack that
carries one ticket asks once. The chain ends at the first parent that is already merged
or abandoned: a merged change's parent is the commit before it on the branch, so going
further would walk the Merged tab's history and ask about other people's old tickets.

The transition is looked up by **target status name**, never by id (ids are workflow-local
— `41` on Checkmk's), and `resolution` is only sent when the transition declares it. Which
prefixes may be closed is a separate, narrower list than `ticket_pattern`
(`jira_close_projects`, default `["CMK"]`): `SUP-` tickets belong to the supporter who
opened them, not to a merge. An already-closed ticket is skipped with a note instead of
being asked about (an In-Acceptance one is still offered — it can still be resolved).
Auth is a Jira personal access token, looked up by cmk_dev_lib.jira: `$JIRA_PAT`,
then `jira_token_cmd` (for launchers started outside the login shell), then `~/.netrc`
and the keyring for the Jira host, else a dialog asks for it once (and may keep it in the
keyring); unreachable Jira (no VPN,
no token) costs one warning per ticket and nothing else — the submit already happened.

A change stacked on an **outdated patchset** of its parent shows **`rebase`** (red),
whatever else its state — ready, gated, or still waiting for votes; only `abandoned`,
`merged`, `conflict`, a gated run already in flight or failed (`gate✗`) and `WIP`
win over it. Gerrit's `submittable` and `mergeable` both say yes, but the chain is not
what you reviewed: `s`
refuses it — and every change whose submit would take such a change along as a parent —
with "#N is on an old patchset of #M — rebase the chain first (R)", a gated submit
included. Read from the ssh query's `dependsOn[].isCurrentPatchSet`, so it costs no
request.

A werk change whose werk names a version its branch has **already released** shows
**`werk`** (red): the werk's `version` (`.werks/<id>.md` at the current patchset) is
lower than `VERSION` in the branch head's `defines.make` — e.g. a 2.4.0 backport still
saying 2.4.0p38 after p38 shipped and the branch moved to p39. Bump the werk to the
branch's version. Only `conflict` and the closed states win over it; the detail pane
says which version the branch is at. Werk changes are those whose subject starts with
the bare werk id (`22772 FIX …`); see **Request budget** for what the check costs.

The **State** column tracks the gated submit through its whole life:

- **`gated`** (cyan) — ready, not yet triggered.
- **`submitted`** (yellow) — the `gated-submit:` comment is in but Jenkins hasn't started
  the cascade yet (the ~40s start-up gap). Flips on the instant you press `s`, so you can
  see it took even before CI reacts.
- **`gating`** (yellow) — a gated run is actually in flight: the cascade job, **or** the
  cv + medium-chain tests it kicks off on the patchset it rebased the chain to. This
  survives the rebase (trigger comment ends up on the old patchset) so the change stays
  marked while the whole run churns.
- **`gate✗`** (red) — the run went red (cascade failure or MCV voted down), re-trigger with `s`.

`submitted` and `gating` cover the **whole chain**: the run rebases and submits the
head's ancestors along with it, so every member below a gating head carries the head's
chip (an ancestor's own stale `gate✗` from an earlier attempt is superseded, but a
`conflict` still wins — that's what will sink the run). It follows the parent links
only: a `├` **fork sibling is not an ancestor**, that run doesn't carry it, so it keeps
its own state.

Triggering a gated submit (`s`, a selection, or a 🚀 auto-submit) also marks every
open change of the chain hands off (🚫🤖, see `L` below): the run rebases and tests the
chain in Gerrit, and an otter babysitter or gogootter pushing into it meanwhile would
knock the run over. The marks drop once the changes merge; those on changes the run
doesn't carry (children, `├` fork siblings) drop once the gated change merges. After a
red run, `L` lifts them. A direct submit marks nothing.

The cascade run also shows in the **CI** column as the `mc` chip (`mc●`/`mc✓`/`mc✗`), and
pressing `s` on an already-triggered change — or on a member of a chain whose head is
in flight — just warns rather than firing a second run.

The detail pane is clickable: the commit hash at its top copies it, `↗ Open change in
Gerrit` and each `CI: <job>` line open in the browser, and a file line opens the diff.

The detail pane lists the change's **code owners** (⊙), each annotated with their role
in the reviewer/CC set — `(reviewer)` / `(CC)` / `(not added)` — so you can see at a
glance which owners are already on the change. (Loaded lazily per change; needs the
code-owners plugin, i.e. `owner_column`.) The role is matched on a folded name, because
compass and Gerrit disagree on umlauts: compass says _Sebastian Grömcke_, the Gerrit
account is _Sebastian Groemcke_, and comparing raw strings marks such an owner
`(not added)` while they sit on the change as a reviewer. It also shows a **patchset-level comments**
preview (resolved ✓ / unresolved ●) below the files; `r` replies to the latest
unresolved one.

**Triage** — `Space` (de)select · `Shift+Space` select every row from the last one
`Space` touched to the cursor (it only adds, and re-anchors on the cursor, so
repeated presses walk the selection down) · `U` unselect all · `P` pin (floats to top, 📌) ·
`L` hands off for automation (🚫🤖: the otter babysitters and gogootter leave the change
alone, and never rebase a chain through it; `f` skips it too) ·
🤖 an otter workflow is working on the change right now (it locks its whole
chain; the detail pane names the workflow, read from `~/.cache/otter/locks`) ·
`K` stops that run when it is gogootter or a babysitter (asks first, naming the run's
trigger: `otter run stop`, then it drops the workflow's lock file as the run would on
its way out — a stopped run never gets there, and its locks would hold the chain for up
to 4 h; a lock whose run already died is offered for release alone, and when otter
cannot tell whether a run is on it, the locks stay; arch-watch's
review blocks are no run and stay) ·
`Ctrl+G` automation gates (which commit marks each otter workflow waits for before it
fixes a commit, e.g. gogootter and the babysitters wait for arch-watch; see below) ·
`z` snooze (hide until the next patchset, for 1 h or 4 h, until tomorrow 09:00 or for a
week, 💤; `z` on snoozed rows wakes them) · `Z` reveal snoozed. A snoozed or pinned
change that merges/abandons is dropped from that list automatically on the next reload
(it can never wake, and the mark no longer means anything), and so is a hands-off change
that merges (an abandoned one keeps its mark: it can be restored), so the 💤 📌 🚫🤖
counts never strand entries you can't see in any tab.

**Automation gates (`Ctrl+G`).** otter workflows that go over a commit write _marks_
for it (`~/.cache/otter/marks/<producer>.json`: arch-watch marks every revision of your
open master changes once its architecture review, if any, is done). The modal lists
every producer for each consumer (gogootter, the babysitters); a ticked one makes that
consumer wait for the producer's mark before it fixes a commit in the producer's scope
(another branch or project passes); `Space` toggles, `s` saves, `Esc` cancels. The
choice lands in `~/.config/otter/gates.json`, which the workflows read on every poll;
gmine reads both files locally, no Gerrit request.
The detail pane shows them per change under **Automation**: each mark of the current
patch set with its verdict and age (`✓ Architecture review (arch-watch): findings`),
and `⏳ gogootter: wait for arch-watch` while a gate still holds the patch set back.
Below the marks it lists the `f` asks still open on the patch set — the 🦦/📐 of the
list row, spelled out: `🦦 @gogootter fix the test  pending  2m ago` (the owner's
newest unanswered ask) and `📐 @arch-watch …` (yours, until its review is done), or
`expired, never picked up` once the workflow's window has passed. Read from the
change messages the reload already has and arch-watch's ledger: no request.

**+2 auto-snooze (Review tab).** Once you have given a change **+2**, it is snoozed
**until its next patchset** — the review is done, and it only needs you again when new
code lands. It writes exactly the state `z` → _Until next patchset_ writes (`ps:<n>`),
so `z` wakes it, `Z` reveals it, and the merged/abandoned reconcile drops it as usual.
Only the **Review** tab: a +2 on your own change (Mine) means something else entirely.

It costs **no request** — your vote is already in the ssh query's
`currentPatchSet.approvals`, so a +2 given in the web UI snoozes the row on the next
reload just like one given here with `v`.

**The row goes at once**, not at the next reload. A +2 cast with `v` arrives on the
targeted-refresh path, and the rule used to run only on a full/background reload — so
the change you had just finished reviewing sat on the tab for up to a reload interval.
It now runs on that path too, and the drop goes through the same triage filter the
reload uses, so `Z` (and the Search tab, which always reveals snoozed rows) still shows
it, and a `ps:` snooze whose patchset has moved wakes instead of hiding.

**Waking one by hand sticks.** gmine records the `(change, patchset)` it acted on in
`triage.json` (`auto`), and re-arms the rule only when a **new patchset** lands — which
drops your +2 anyway. Without that record every reload would re-hide a change you had
just woken. A change you snoozed some other way (`1h`, `tomorrow`) is skipped, not
overwritten. Set `auto_snooze_plus2 = false` to turn the rule off.

**Comment auto-snooze (Review tab).** The same for the reviews that end in words
rather than a vote: **publishing a comment** on a Review-tab change snoozes it **until
its next patchset** too — you have said your say, and the ball is in the owner's court
until they push. It covers every way to publish: `c` (comment), `r` (reply to the latest
unresolved patchset thread), and `p` (publish drafts) from the list or from the diff
view. A failed post snoozes nothing, and a change you snoozed some other way is skipped,
not overwritten. It costs **no request** — the patchset number is on the row already.

Only the **Review** tab, by the same reasoning as above: a comment on your own change
must not hide it from **Mine**. Unlike the +2 rule it fires on the _action_ rather than
on every reload, so it needs no `auto` record to leave a hand-woken row alone — nothing
re-runs it until you publish again, and then hiding the row again is what you asked for.
Set `auto_snooze_comment = false` to turn it off.

**Diff view** — `Esc` back · `Tab` cycle files/diff/comments · `Enter` into the diff
(on a comment: to its line) · `b` split⇄inline · `f` full-file⇄diff · `/` find (an empty
line finds the next match) · `n`/`N` next/prev hunk · `+`/`-` patchsets · `P` compare
patchsets · `Ctrl+R` re-check the patchset · `v` vote on the change (a cast vote or a submit
closes the diff — the review of that change is over) · `V` mark file reviewed ·
`g` open file@line in Gerrit · `y` copy menu (same entries as the list view, plus the
selected file's repo-relative path first) · select code with the
mouse, `Ctrl+Shift+C` copies it · comments: `c` new, `S` suggest (selected code as a
```suggestion block), `r`reply,`m`edit draft,`t`resolve/reopen,`T`resolve all
threads,`p`publish,`w` withdraw (`@`+`Tab`autocompletes mentions),`e`
expand/collapse long comments.

**Drag the panes.** The dividers between the list and the detail pane, and between
files │ diff │ comments in the diff view, are **drag handles** — grab one with the mouse
and the pane next to it resizes as you move. The handle highlights on hover so you can
find it, and the drag is clamped: no pane goes under 8 columns, and none may leave the
rest of the row less than 20 (stacked: 3 and 5 rows; the detail pane stays within
10–80 %).

**Double-click a handle** to throw the dragged width away and go back to the `[ui]`
config value (`detail_width`, `diff_files_width`, `diff_comments_width`).

Dragged widths persist in `~/.cache/gmine/layout.json`, **not** in your config: that file
is yours, hand-written and commented, and a drag is not an edit you asked to make to it.
The `[ui]` values stay the defaults and the saved layout only overrides them — which is
also why the detail pane is stored in **%** and the diff lists in **cells**, the same
units those knobs use. Delete the file to reset everything. The detail pane is one width
across all tabs: drag it on Mine and Review follows.

**Detail pane below the list.** On a narrow screen the side-by-side split leaves both
halves too thin. `[ui] detail_position` chooses the layout:

| value               | layout                                                                                                                                    |
| ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `"right"` (default) | list and detail pane side by side                                                                                                         |
| `"below"`           | stacked: the list on top with the full width, the detail pane under it, `detail_height` % (default 40) of the tab tall                    |
| `"auto"`            | below while the window is narrower than `detail_below_under` columns (default 160), side by side otherwise; it follows a resize or a zoom |

Stacked, the handle between the two is a row: drag it up or down to resize the detail
pane's **height**, saved as `detail_height` in `layout.json` next to (not over) the
side-by-side `detail_width`, so `auto` switching back and forth keeps both.

**Hide the detail pane.** `I` takes the detail pane and its handle off the screen, so
the list gets the whole row (side by side) or the whole height (stacked); press it again
to bring them back. One state for all tabs, kept in `layout.json` as `detail_hidden` and
so still in force after a restart. The pane's size is untouched: it comes back as wide
as it was. If the detail pane had the keyboard when it went, the list takes it.

**Long comments collapse.** A comment over `comment_md_limit` (1200) characters or 20
lines — CI-bot logs, tracebacks — renders as plain text truncated to `comment_max_lines`
(14), ending in `… (+N more lines — e expands)`; Markdown-parsing and laying out those
tall widgets is what used to block navigating to the patchset-level comments for
seconds. **`e`** flips the whole change between truncated and full (one flag, every
thread and every file at once — there is no per-comment state), keeps the thread you
were on highlighted, and rebuilds off the UI thread. Expanded still means plain text,
not Markdown; `g` opens the comment in Gerrit.

**What the diff is not showing you.** The default view keeps `diff_context` (10) lines
around each change and collapses the rest, and each collapsed run now says how big it is:
`⋮  193 lines  ·  f = full file`. The count matters when you are judging whether
something is _used_: an import can be added without its usages changing at all — the
symbol only moved modules, so the declaration and the import are the diff and every call
site stays byte-identical, outside the window. A bare `⋮` once cost a review comment
calling a live import dead. `f` shows the whole file; a `⋮  N lines not sent by the
server` marker is a different thing (Gerrit collapsed it, `f` won't open it — it
shouldn't happen, since diffs are fetched with `context=ALL`).

**Which patchset you are on.** The title reads `[parent → PS2/6]`, and the bracket turns
**red** whenever the target isn't the latest. The diff view makes **no periodic requests**
— it's a modal, and the background reload is suppressed while one is open — so the count
it shows is the one from when you opened it. `Ctrl+R` spends one query to re-check: it
warns if the author has pushed since (and then `+` / `P` can reach the new patchset), or
says "up to date". It never moves the content or the file cursor on its own, so a draft
you are writing stays against the patchset you wrote it for. Fresh data that arrives
anyway — from an action's targeted refresh while the diff is open — updates the marker
for free. This matters more than it sounds: reviewing PS2 of 6 means commenting on lines
the author has already rewritten, and the diff gives no other hint that it happened.

## Configuration

`~/.config/gmine.toml` (all keys optional; `gmine --config-sample` prints a fully
documented template). Precedence: **env > config > built-in default**. Covers:

- **Connection** — `repo`, or explicit `gerrit_host` / `gerrit_port` / `gerrit_user` /
  `gerrit_project`; `gerrit_url` when the REST base is not `https://<host>`.
  `gerrit_url` and `gerrit_project` are the defaults of `--gerrit-url` /
  `--project-name`.
- **Org specifics** — `jira_url`, `ticket_pattern`, `werk_url`, `crash_url`, `ci_bot`,
  `jira_close` / `jira_api_url` / `jira_close_projects` / `jira_close_status` /
  `jira_close_resolution` / `jira_accept_status` / `jira_close_comment` /
  `jira_accept_comment` / `jira_token_cmd` (move the ticket on submit — see `s` above),
  `ci_trigger_format`, `ci_jobs` (replaces the `t` picker's ~50 built-in jobs) /
  `extra_ci_jobs` (put on top of them) / `heavy_jobs` (the set behind the picker's
  `ALL N heavy tests` entry) - top-level keys, `owner_label` / `owner_requirement` / `owner_column`,
  `mcv_label` / `mcv_column` (Medium-Chain-Verified vote column + [v]ote row),
  `mcv_requirement` / `gated_submit_keyword` / `gated_job_match` (default
  `tests-medium-gated`; the medium-chain submit gate, see `s` above),
  `review_bots`, `[reviewer_aliases]` (compass name → Gerrit username/email for [O]
  when Gerrit names someone differently), `[ci_labels]` (job name → CI column chip),
  `vacation_ical_url` / `vacation_ttl` / `vacation_mark` /
  `vacation_half_mark` / `[vacation_aliases]` (out-of-office marks — see below).
- **Behaviour** — `autoreload` (seconds, default 300: each reload is a full round of
  Gerrit requests, so keep it modest), `diff_context`, `notifications`, `notify_on`
  (the **ambient** kinds only — a watch armed with `N` is never listed here and never
  silenced),
  `notify_bulk` / `notify_bulk_lines` / `notify_bulk_window` (gather notifications and
  roll them up per kind — see Notifications below),
  `lazy_throttle`, `page_size`, `search_history`, `merge_branches`, `start_tab`,
  `comment_md_limit` / `comment_max_lines` (when a comment collapses — see `e` above),
  `auto_snooze_plus2` (default `true` — snooze a Review-tab change once you +2 it),
  `auto_snooze_comment` (default `true` — the same once you publish a comment on one),
  `default_search`, age thresholds (`age_yellow_days` 3, `age_red_days` 7),
  `drafts_ttl` / `conflict_ttl`, `ssh_timeout` (15 s), `highlight_full_limit` (6000
  lines: longer files are syntax-highlighted only where visible), `backport_autovote`,
  `revote_rework`, `ai_label` / `ai_projects`, `arch_watch_branch`, `[ask_presets]`,
  `jira_accept_via`, `cdp_port`, and `net_log` / `net_log_max` (default 2 MB; see
  Performance).
- **Desktop** — `notify_urgency` (`normal`), `notify_timeout` (ms, 0 = no hard
  expire), `notify_icon` (notification and dock icon), `desktop_id` (`gmine.desktop`),
  `terminal_font`, `window_title`, `browser_wmclass` (the browser window the URL
  handler raises, default `google-chrome`).
- **Custom `[[tabs]]`** — define your own tabs, replacing the defaults entirely: `id`
  (`merged` and `search` keep their dynamic behaviour), `title`, `query` (any Gerrit
  query), `show_owner` (adds the Submitter column), `lazy` (load when opened), `paged`
  (a "load more" row).
- **`[[routes]]`** — send matching URLs to a specific app (see URL routing below).
- **`key_preset`** — a named key set: `default`, `vim` or `gerrit` (see Key presets
  below). **`[keys]`** — remap any action (`vote`, `trigger_ci`, …; the names are listed
  in `gmine --config-sample`) to another key. A bare
  name applies everywhere; a scope prefix targets one screen: `list.`, `diff.`,
  `comment.`, `editmsg.`, `log.`, `vote.` (`comment.submit = "ctrl+enter"`). `[keys]`
  entries override the preset, and a comma list binds several keys (`"j,down"`).
- **`[ui]` / `[theme]`** — pane widths (`detail_width` %, `diff_files_width` /
  `diff_comments_width` cells — the starting point for the mouse handles, see below),
  where the detail pane sits (`detail_position`, see below), which list columns to
  leave out (`hide_columns`, see **Tabs**), `syntax_theme` (Pygments, default
  `monokai`); `[theme]` chip + diff colors.

Env overrides: `GMINE_CONFIG` (config path), `GMINE_AUTORELOAD`, `GMINE_DIFF_CONTEXT`,
`GMINE_NOTIFY`, `GMINE_NETLOG=1` (request log), `GMINE_FAKE=1` (offline sample data),
`GMINE_VACATION_URL` (instead of `vacation_ical_url`), `GMINE_COMPASS_URL` (see
Performance), `CMK_REPO` (the checkout whose `origin` names the Gerrit, default
`~/git/checkmk`).

Files:

| Path                                                               | What                                                                                          |
| ------------------------------------------------------------------ | --------------------------------------------------------------------------------------------- |
| `~/.config/gmine.toml`                                             | the configuration                                                                             |
| `~/.cache/gmine/state.json`                                        | the last reload, shown at startup before the first request                                    |
| `~/.cache/gmine/searches.json`                                     | the `Ctrl+F` history                                                                          |
| `~/.cache/gmine/focus`                                             | which change a clicked notification should open                                               |
| `~/.cache/gmine/workspaces.json`, `ws/`, `ws-claude-settings.json` | workspaces: who works on what, their sessions' states, the Claude Code settings they run with |
| `~/.cache/gmine/*` (others)                                        | caches named in Performance and the request log                                               |
| `~/.local/share/applications/<desktop_id>`                         | the launcher (`--install-desktop`)                                                            |
| `~/.config/autostart/<desktop_id>`                                 | the login start (`--autostart`)                                                               |

### Key presets

`key_preset = "vim"` or `"gerrit"` in the config. Both keep the default keys working where
they only add one (arrows, PgUp/PgDn); the letters they take over move elsewhere. `?`
shows the result.

|                                            | `vim`                              | `gerrit` (web UI keys)                                            |
| ------------------------------------------ | ---------------------------------- | ----------------------------------------------------------------- |
| move down / up                             | `j` / `k`                          | `j` / `k`                                                         |
| top / bottom                               | `g` / `G`                          | —                                                                 |
| page down / up                             | `Ctrl+d` / `Ctrl+u`                | `]` / `[`                                                         |
| next / prev chain                          | `}` / `{`                          | —                                                                 |
| prev / next tab                            | `h` / `l`                          | —                                                                 |
| open diff                                  | —                                  | `o` (and Enter, `d`)                                              |
| comment (reply)                            | —                                  | `a`; in the diff `a` replies                                      |
| submit · pin                               | —                                  | `S` · `s`                                                         |
| reload                                     | —                                  | `R` (and Ctrl+R)                                                  |
| attention · select · abandon               | —                                  | `T` · `x` · `X`                                                   |
| diff: reviewed · split/inline · edit draft | —                                  | `r` · `m` · `M`                                                   |
| moved: Jenkins                             | `i`                                | `i`                                                               |
| moved: others                              | change log `H`, open in Gerrit `W` | owner +1 `+`, reviewer `c`, rebase `Ctrl+b`, crash group `Ctrl+x` |

## Workspaces: Claude Code in your own clones

gmine can hand a change to one of your local Checkmk clones and start a Claude Code
session there that works on it, while you keep going through the list. Each clone is
a **workspace** in the config, bound to the branch it is on:

```toml
[[workspaces]]
name = "m1"                 # a letter, then letters, digits, - and _ (a tmux window)
path = "~/git/check_mk"
branch = "master"
[[workspaces]]
name = "b25"
path = "~/git/check_mk_25"
branch = "2.5.0"
```

A change only goes to a workspace of its own branch: checking out a 2.5.0 change in a
master clone breaks the clone's `.venv` and bazel setup.

**`e` sends the change under the cursor to a workspace.** It asks what to do, the task
the change calls for first:

| Task                                        | Offered                                               | The session…                                                                 |
| ------------------------------------------- | ----------------------------------------------------- | ---------------------------------------------------------------------------- |
| Address the unresolved comments             | your change                                           | amends, pushes, replies to each comment as a draft                           |
| Fix the failed CI jobs                      | your change                                           | reads the failed jobs, fixes, pushes (or says a failure is not the change's) |
| Rebase and resolve the conflicts            | your change                                           | rebases onto the branch head, pushes                                         |
| Review it                                   | any change                                            | leaves its findings as draft comments, pushes nothing                        |
| Backpick it to a stable branch              | a stable branch below has a workspace and no pick yet | see below                                                                    |
| Just open Claude Code, I'll type the prompt | any change, last                                      | starts without a prompt and opens the terminal; it waits for yours           |

The first suggestion is a review for someone else's change, a rebase for a conflict, a
CI fix for a failed job, else the comments. Then gmine takes the free workspace of the
branch (asks which when several are free), refuses one with uncommitted changes or an
unfinished rebase, merge or cherry-pick, fetches the change's current patchset, checks
it out (detached) and starts `claude` there with the task as its first prompt (none when
you open it for your own: the limits below then go to its system prompt), in one
window of the tmux session `gmine-ws`. Someone else's change could bring Claude Code
hooks, which would run unasked in a clone you already trust (also when checked out
later in the session: Claude Code picks up a changed `settings.json` at once). So when
it changes what Claude Code loads from the clone, the session starts with
`--setting-sources user`: none of the clone's settings, `CLAUDE.md`, rules or skills,
only your own `~/.claude`. That is anything under `.claude/`, `.mcp.json`, a
`CLAUDE.md`, or a file that the clone's `.claude/settings.json`, `settings.local.json`
or `.mcp.json` names (a hook's script, say) or that its `CLAUDE.md` (root or
`.claude/`) or `CLAUDE.local.md` imports or links to; compared with `origin/<branch>`,
unmerged parents included. Not caught: a hook that runs a tool over the code (`make`,
`bazel`) beyond the path it names, a symlink inside `.claude/` pointing elsewhere,
imports of imports (also those of the file a `CLAUDE.md` links to), and hooks in your
own `~/.claude` that run files of the clone (those run either way).

**Backpicks** run in the workspace of the _target_ branch. With several targets, `e`
offers each and "all" (one session per branch, in parallel). The session starts on
`sandbox/<you>/<target>/<slug>` made from `origin/<target>` (refused while that branch
has commits `origin/<target>` lacks, an earlier pick not merged yet for instance; the
refusal names the commands that delete it; the slug is the original's
topic slug, else its ticket, else its number, so gmine's 🍒 ties even an adapted pick to
it), picks with `werk cherry-pick` and resolves conflicts with the backport skill. It
picks from the nearest branch above the target that has the fix: 2.4.0 from the open
2.5.0 pick if one is loaded, else from the original. A clean pick is pushed ready, so
the backport vote offer reaches it when the original merges; an adapted one as WIP.

**What a session may do.** The prompt says what to get done, not how: committing,
pushing (topics included) and reviewing follow your own Claude Code instructions
(`CLAUDE.md`, skills), and the prompt tells Claude so. It may push new patchsets (never
marking a change WIP: one that was ready stays ready, a WIP one stays WIP; only an adapted
backpick is pushed as WIP) and write draft comments. Never vote, publish drafts, mark a change ready, submit, abandon, or deploy to
a site: the prompt says so, and the Claude Code settings gmine passes deny
`cmk-dev-deploy`, `omd`, `sudo`, `gerrit review`, and the push options `submit`, `ready` and
`publish-comments` (as `%…` and `-o …`; best effort: a REST call through curl is not
covered).

**Seeing what they do.** A change a session works on carries 🔧 in the `!` column,
🔔 once the session needs you; the detail pane says which workspace, the task and the
state, and the header counts `🔔n 🔧m`. `Ctrl+E` lists every workspace:

|     | State     | Meaning                                                                                                    |
| --- | --------- | ---------------------------------------------------------------------------------------------------------- |
| ○   | free      | nothing runs                                                                                               |
| ●   | busy      | Claude is working, or waits for a background agent or command it started                                   |
| ◐   | needs you | a question or a permission prompt waits in its window, or a session you opened waits for your first prompt |
| ✓   | done      | through: look at what it did, then release it                                                              |

In the list, Enter selects the workspace's tmux window and brings the terminal attached
to `gmine-ws` to the front, or opens one (foot, or the terminal `workspace_terminal`
names); if it can't be started, the toast says why and the attach command lands on the
clipboard. `x` releases the workspace (ends its session; git status stays as is), `g`
goes to its change. A session turning to _needs you_ or _done_ sends a desktop
notification; clicking it opens the list. You can always attach by hand:
`tmux attach -t gmine-ws`, and switch between the sessions with tmux's window keys.

How gmine knows: Claude Code's hooks (`UserPromptSubmit`, `PostToolUse`,
`Notification`, `Stop`, in `~/.cache/gmine/ws-claude-settings.json`, passed with
`--settings`) run `_ws_hook.py`, which writes `~/.cache/gmine/ws/<name>.json`; gmine
reads those and `tmux list-windows` every 2 seconds. A workspace whose window is gone
(you quit Claude) is free again. Which change each workspace has is kept in
`~/.cache/gmine/workspaces.json`.

Config: `workspace_claude` (default `claude`) is the command started, and
`[workspace_prompts]` overrides a task's prompt (`comments`, `ci`, `rebase`, `review`,
`backpick`; placeholders in `gmine --config-sample`).

`workspace_terminal` is the terminal gmine opens for the session: a command that
`tmux attach -t gmine-ws` is appended to, so it ends where the terminal takes the
command to run. `{title}` is filled in with the window's title, and `{app_id}` with its
app id or WM class for the terminals that can set one (foot `--app-id`, kitty and
alacritty `--class`). To bring an open window to the front gmine tries the class, then
the exact title, so a terminal that sets only a title works too. The default is
`"foot --app-id={app_id} --title={title}"`. Terminator can set a title but no class, and
runs what follows `-x`:

```toml
workspace_terminal = "terminator --title={title} -x"
```

Put it before the first `[table]` or `[[workspaces]]` line of the file: a key written
below one belongs to that table and is ignored. The first word is the program (`~`
works there); there is no shell, so set environment variables with `env VAR=value
terminal …`. A terminal that exits at once, because of an option it doesn't know, is
reported in a toast with the last line it printed; what it prints goes to
`~/.cache/gmine/terminal.log`, emptied at each start.

Needs `tmux` and `git`; foot (or the terminal `workspace_terminal` names) to open the
terminal from gmine.

## Watches, the event log, and do-not-notify

Notifications come in two layers that are deliberately different in loudness.

**Ambient** is the quiet background — a review arrives, CI goes red, someone comments.
It rolls up, it waits for company, it skips changes you have snoozed, and it goes away
entirely while do-not-notify is on. `notify_on` chooses which of these you get:
`ci-fail`, `ci-recovered`, `test-done`, `comments`, `review`, `cc`, `attention`,
`merged`, `abandoned`.

**Watches** are the loud foreground. Press **`N`** on a change and pick the one
event you actually care about — _"tell me when `test-gerrit` finishes"_, _"tell me when
this leaves WIP"_, _"tell me if Code-Review goes negative"_. It fires **critical** (a
pinned banner, not a fading one), marks the row, bumps the badge, and gets through both
a snooze and do-not-notify: you asked for that one thing by name. Then it **disarms
itself** — the question has been answered, so it stops being asked.

| Group    | Event                                                                                  | Sub-picker                                                             |
| -------- | -------------------------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| CI       | job finished · job fails                                                               | which job (the change's live jobs, running ones included) or _any job_ |
| CI       | all CI jobs done                                                                       | —                                                                      |
| State    | leaves WIP · becomes submittable · **submit when submittable 🚀** · merged · abandoned | —                                                                      |
| Activity | new patchset · any new comment · someone replies to me                                 | —                                                                      |
| Votes    | a vote lands                                                                           | which label, and _any_ / _+2 or better_ / _negative_                   |

A second `N` on a watched change disarms every watch on it, so the key is its own undo.
On a change whose watch has already fired (red `▌`), `N` acknowledges it and clears the
marker instead of opening the picker. While any change on a tab carries an unacknowledged
`▌`, the tab itself is drawn red (over the yellow attention colour).
Watches live in `~/.cache/gmine/watches.json` and survive a restart; a watch on a
change that has since merged or been abandoned is dropped rather than left waiting forever.

**Seeing it.** A change with a fired watch you have not looked at yet shows a red `▌`
in the marker column, and its tab carries `⚑N`; a change with a watch still armed shows
`⏰` (or `🚀`, yellow while its window is open). The header's subtitle counts what you
are watching (`🚀1 ⏰3`), next to the 📌, 🚫🤖 and 💤 counts and the do-not-notify state.
In `n`, a 🚀 row says what it is waiting for. The dock badge adds fired watches to the
attention count. A 🚀 event clears by itself once its change merges or is abandoned (the
change has no row left to open); a fired ⏰ stays until you look at it.

**`n` — watches and events, in one editable list.** Watched changes (⏰) first, then the
history of everything that fired, newest first. Both belong here because both are
markers on rows you may not be looking at: a row only draws its `⏰` when it is _on
screen_, so a watch on another tab, on a snoozed row or on a change that has since
closed counts in the header and shows nowhere else. Opening the list acknowledges the
fired ones — the `▌` markers and `⚑` tab counts clear, which is what keeps them
meaningful the next time one appears.

| key         |                                                                                      |
| ----------- | ------------------------------------------------------------------------------------ |
| `d` / `Del` | remove the row under the cursor — a watch is disarmed, an event is dropped           |
| `D`         | clear the fired history (each watch was set up deliberately, so they are left alone) |
| `Enter`     | go to the change the row names                                                       |
| `Esc` / `n` | close                                                                                |

(`N` on the change itself still disarms every watch on it.) The history lives in
`~/.cache/gmine/events.jsonl`, 300 entries, so it survives a banner you missed, an
afternoon of do-not-notify, or a restart.

Every watch except 🚀 is **edge-triggered**: it waits for a transition, not a state. Arming
"leaves WIP" on a change that is not WIP waits for it to become WIP first, and arming
"becomes submittable" on something already submittable waits for the next time it gets
there. gmine says so when you arm one of those, because otherwise it is impossible to
tell that watch apart from one that is merely quiet.

### 🚀 Submit when submittable

The one watch that **acts**. It is offered only on your own changes, on **Mine**. Once the
change and every open ancestor its submit takes along are ready to go in, gmine submits
the tip, the way `s` would. If Medium-Chain-Verified is the only requirement left, it
posts `gated-submit: medium-chain` instead. All of these must hold, for each change in
the chain:

- it is yours and not WIP
- Gerrit calls it submittable, or only Medium-Chain-Verified is missing
- no negative human vote on any label (−1 included; CI and review bots don't count)
- no unresolved thread where someone else has the last word. A thread you replied to
  last doesn't block, but the split is only trusted once the reply probe has classified
  the threads at the change's current `lastUpdated`
- none of your drafts are unpublished, no merge conflict, the branch isn't frozen
- no CI job running or failed
- it sits on its parent's current patchset, and an open parent outside every tab
  blocks (gmine waits rather than spend a request on it)
- no gated submit already in flight

**The window.** The first reload on which every gate passes doesn't fire. It turns the
🚀 yellow and sends a critical banner: _"goes in on the next reload"_. The next reload
fires, but only if nothing moved in between (patchset and `lastUpdated` of every chain
member). Otherwise the window starts over. `N` on the change, or `d` in the `n` list,
calls it off. Every 🚀 milestone — announced, fired, failed, disarmed — is a critical
banner and a prio event.

**New patchsets.** A patchset uploaded by you, which includes your babysitter (it
uploads as you), keeps the 🚀 armed. One uploaded by anyone else, on the change or on
any ancestor its submit takes along, disarms it and tells you. When your new patchset lost Code-Review +2 or `owner_label` +1 that an earlier one
carried (anyone's vote, as read from the change messages), gmine casts it again, once
per patchset, unless the current patchset already has a negative vote on that label, or
a reviewer's latest vote on it on an older patchset is negative (Gerrit does not copy a
−1 onto a new patchset, so the objection would otherwise be voted over).
That re-vote only happens on its own for a patchset that changes no code (a trivial
rebase, a message update). A code-changing patchset (`REWORK`, which includes a
conflict resolution) that lost its review disarms the 🚀 and tells you: nobody has
looked at the new code, and re-casting the +2 would be you approving it yourself. With
`revote_rework = true` gmine re-votes there too, with a critical warning, and it goes in
after the window.

**Backpicks.** Arming 🚀 also arms it on your open picks of every change in the chain
(same Change-Id on a lower branch — never the topic tie) that exist at that moment, and
names them. A pick pushed later is not armed and gets no votes from the 🚀: it was not
there when you said yes, so it is left to the backpick offer. When the original fires,
gmine posts **Code-Review +2** and **`owner_label` +1** on the armed picks right away,
without the backpick offer: arming 🚀 was the yes. With `backport_autovote = false` no
pick is armed and none gets a vote. Each pick then has to pass all the gates on its own, plus one more: its
original has **merged**. A gated run can still go red, and then the picks wait with
their votes instead of landing alone.

If the change is already submittable when you arm it, gmine asks: _Submit now_, _Arm 🚀_
(go in after the window), or _Cancel_. After it fires, the Jira question is asked as
for `s`. That modal waits with Cancel focused until you are back.

**Cost.** Keeping a 🚀 armed costs no request: every gate reads the reload's rows and
extras. Firing costs what `s` costs (one submit or one comment), plus one vote POST per
backpick and one per re-vote.

**`ctrl+n` — do not notify.** Mutes the **ambient** layer for _1h / 4h / until tomorrow
09:00 / until you re-enable it_; `ctrl+n` again turns it straight back on. The choice is
persisted (`~/.cache/gmine/dnd.json`), because "until I re-enable it" has to survive a
restart to mean anything. While it is on, nothing reaches the desktop — but everything
is still logged and still marks the rows, and the moment notifications come back you get
one _"while you were quiet"_ banner counting what happened, which opens the event log
rather than any single change. **Watches ignore it entirely.**

Snoozing (`z`) now silences a change as well as hiding it: the row is out of the list,
so its ambient banners are too. The snooze still ends at its time or with the next
patchset, and a watch on a snoozed change still fires.

**None of this costs a Gerrit request.** Every watchable event is read from data the
reload already carries — CI job states from the change's own comments, WIP/submittable
from `o=SUBMITTABLE`, votes from `o=DETAILED_LABELS`, patchsets from the list query.
Merged/abandoned rides one extra `q=` on the batch that was already going out. A hundred
armed watches cost exactly what none do. The single exception is _merged / abandoned_,
which costs one small ssh query on the reload where a change actually leaves the open
tabs — see **Request budget**.

## Desktop integration (Ubuntu/GNOME) — notes

These were reverse-engineered the hard way; they matter if notifications/badge misbehave:

- **CI notifications are skipped for babysat branches.** `ci-fail` / `test-done` fire
  only for your own changes on a branch **no** otter `gerrit-babysit-<branch>` workflow
  is Running: that workflow rebases the change, reruns the flaky jobs, hands the real
  failures to an agent and DMs only when it is out of moves, so a popup here would be
  the same event twice. The branch set comes from `otter status` (13 ms, cached 5 min,
  `2-5-0` → `2.5.0`); no otter, a Dormant workflow or a failed call all mean "nothing is
  babysat". `comments` / `review` / `cc` / `attention` are never suppressed — the
  babysitter takes over CI, not people. The CI snapshot itself stays complete, so
  stopping a babysitter does not replay its changes' old failures as new.
- **Rolled up per kind.** Once `notify_bulk` (default **3**) events of the **same** kind
  have gathered, they arrive as a single notification — _"10 new reviews"_, body
  listing `#change subject` for the first `notify_bulk_lines` (8) and _"…and N more"_.
  Per kind, never across kinds: ten new reviews and two CI failures are two different
  decisions, and mixing them into one count tells you neither. Below the threshold
  nothing changes — a lone review is still its own banner, clickable straight to the
  change. Clicking a rollup opens the change it lists **first**, and it keeps the
  **loudest** urgency it swallowed (a `critical` CI failure stays critical in company).
  `notify_bulk = 0` turns the rollup off.
- **Gathered over `notify_bulk_window`** (default **150 s**). Reviews do not arrive in
  one tick — a colleague adding you to a three-change chain shows up over two or three
  reloads — so a non-critical event waits that long for company and goes out with
  whatever joined it, on the first reload past the window. Each kind is timed from its
  own oldest held event, so a quiet kind is neither dragged out nor flushed early by a
  busy one. **Critical events never wait**: a CI failure or an attention flag fires on
  the reload it arrives in (rolling up only within that tick). The buffer is in memory,
  so quitting drops what is still held — the news is in the list either way.
  `notify_bulk_window = 0` sends everything on arrival.
- **Urgency is per event, not global.** `notify_urgency` is the _floor_: an event gmine
  itself calls critical — a CI failure, an attention flag, an armed watch firing — is
  sent `-u critical` and pins its banner even when the config says `normal`. (Until
  recently the per-event urgency was accepted and then dropped, so the priority tier
  only ever changed _timing_: a CI failure got the same fading banner as a new CC.)
- **Notifications** use `notify-send`. The app-name is sent as `"gmine "` (trailing
  space) on purpose: GNOME suppresses a notification whose name matches the **focused
  window's** app-id, and the launcher uses window app-id `gmine-tui` — the trailing space
  avoids the prefix match while still displaying as "gmine".
- **Click a notification** → raises the gmine window via the _activate-window-by-title_
  extension (matched by `window_title`, default `gmine`).
- **Dock badge** — the number of changes on Mine/Review/CC that have you in their
  attention set (snoozed ones left out), plus those with a fired watch you have not
  looked at. It uses the Unity LauncherEntry signal, held by a
  **persistent** helper (`python3-gi`) — the Ubuntu dock clears the badge if the emitter
  disconnects, so a throwaway emit doesn't stick. The badge color follows the **icon's
  dominant color**. Only Ubuntu's dock renders these; other docks ignore them.
- **Zoom** is kept across restarts: the launcher runs `gmine --window`, which starts
  foot with `terminal_font` (default `monospace:size=8`) at the size the last session
  was zoomed to (Ctrl+Plus / Ctrl+Minus); the other options given with `--window` go
  to the gmine inside. Without foot, `--window` refuses. foot doesn't report its font
  size, so gmine reads the cell size foot puts
  in the pty on every resize and saves the size that means (in foot's 0.5-point
  steps) as `font_size` in `~/.cache/gmine/layout.json`. Only the sizes in
  `terminal_font` change: other fontconfig options and fallback fonts stay (a
  fallback keeps its size relative to the first font). Changing the size in
  `terminal_font` resets the zoom. A cell that jumps by more than 20% at once is
  taken as a monitor with another scale, not as a zoom.
  A launcher written before this runs foot directly: `gmine --install-desktop --force`.
- **Launcher** (`--install-desktop`): with foot the `.desktop` Exec is
  `gmine --window`, which starts foot with `--app-id=<desktop_id stem>-tui`
  (`gmine-tui`) and a matching `StartupWMClass` for correct window grouping; without
  foot it falls back to `gnome-terminal`, where badge and grouping may not attach.
  `gmine` is the installed command on `$PATH` (so it survives package upgrades; from a
  checkout it falls back to `python -m gmine` on the current interpreter). The
  autostart entry waits 8 s before it starts. Run it from the installed `gmine`, not
  from `uvx`, whose environment is a throwaway cache (it warns).

## URL routing (`--install-url-handler` + `[[routes]]`)

`gmine --install-url-handler` makes gmine the default browser via a generated shim
(`~/.local/share/gmine/gerrit-open`), so
every link on the desktop passes through it in three tiers:

1. **Gerrit change links** → focused in gmine itself (raise + focus file, or launch it).
2. **`[[routes]]` matches** → the app that owns the URL.
3. **everything else** → the previous default browser (a tab in its existing window).

It is opt-in and it changes a desktop-wide setting, so here is how to take it back:

```sh
gmine --uninstall-url-handler     # default browser (and http/https/html) back to the
                                  # one before, remembered in ~/.cache/gmine/prev-browser
rm ~/.local/share/gmine/gerrit-open ~/.local/share/applications/gmine-url.desktop
```

Without the remembered browser (a wiped cache) it falls back to `google-chrome.desktop`;
set another one with `xdg-settings set default-web-browser <id>.desktop`. The window it
raises for tier 3 is `browser_wmclass` (default `google-chrome`). Links gmine opens
itself still follow `[[routes]]`, but never come back into gmine.

A route names its target by Chrome app id, by desktop id, or by raw command:

```toml
[[routes]]
match  = "github.com"                            # substring; regex = true for a pattern
app_id = "mjoklplbddabcmpepnokjaffbmgbkkgg"      # from `gmine --list-apps`
# desktop = "org.gnome.Boxes.desktop"            # …or any installed .desktop id
# exec    = "firefox -P work %u"                 # …or a raw command (URL appended if no %u)
# wmclass = "…"                                  # override the window to raise
# capture = true                                 # see "reusing a window" below
# scope   = "https://example.com/app/"            # the app window's URL prefix (default: the URL's origin)
# navigate = false                               # don't steer an open window to the URL; launch the app
# cdp_port = 9222                                # this route's debugging port (default: cdp_port)
```

`gmine --list-apps` prints every installed app with the id and WM class to use. The
launch command and window class come from the app's `.desktop`, so a Chrome app id is
all a route needs. An already-open window of that app is raised **before** the launch,
so the link lands in the window you already have rather than behind it. The class is
tried in several forms because it differs per session: Wayland reports the `.desktop`
basename (`chrome-<app id>-Profile_N`), X11 the `StartupWMClass` (`crx_<app id>`).

**Reusing a window vs. opening a new one.** Chrome has no command line for "navigate
the app window I already have". Measured against Chrome 150 (Wayland/GNOME), every
option lands somewhere different, and none of them reuses the app window:

| route mode                          | where the link lands                                                                                                                                                                                  |
| ----------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `app_id` (default)                  | the app — but a **new app window** every time, opened on the link via `--app-launch-url-for-shortcuts-menu-item` (a bare URL next to `--app-id` is dropped and the window shows the app's start page) |
| `capture = true` (drops `--app-id`) | a tab in the **browser** window, not the app                                                                                                                                                          |

Two Chrome features look like they should fix this. Neither does, so don't burn an
afternoon on them again:

- **"Open supported links in this app"** (per-app link capturing) is implemented as a
  _navigation throttle_ (`chrome/browser/apps/link_capturing/…`). It intercepts links
  clicked inside Chrome; a URL passed on the command line goes through the browser
  startup path and never reaches the throttle. Enabling it changes nothing here.
- **Tabbed app windows** (`chrome://flags/#enable-desktop-pwas-tab-strip` +
  `…-tab-strip-settings`) would make a second launch add a tab. But the per-app
  "Open in tabbed window" item only appears for apps whose manifest declares
  `display_override: ["tabbed"]` — github.com's doesn't, so the flags do nothing.

Reuse therefore has to be driven from inside the browser. Two ways, both opt-in —
the CDP one is verified working on Chrome 150 (two consecutive links land in the same
app window, no second window):

**`gmine --install-app-router` (preferred).** Generates an MV3 extension plus a
native-messaging host under `~/.local/share/gmine/app-router`, then tells you to load
it unpacked once. The host keeps Chrome's port open and listens on
`~/.cache/gmine/route.sock`; a routed link sends `{url, scope}` there and the extension
points the app-window tab whose URL is in scope at it (`tabs.update` +
`windows.update`). The extension's manifest pins an RSA key, so its id is derived
before it is ever loaded — which is how the same command can write the
native-messaging manifest with the right `allowed_origins` in one shot. No debugging
port, permissions limited to `tabs`.

**`cdp_port` (when policy blocks extensions).** A cloud-managed Chrome may refuse to
load unpacked extensions at all. Then run `gmine --install-cdp-launcher [port]` — it
puts `--remote-debugging-port` on every entry that can start Chrome (the browser
launcher, the autostart entries, and each installed app: Chrome is a singleton, so
whichever starts first fixes the flags) — restart Chrome from the launcher and set
`cdp_port = 9222`.

If the port still doesn't answer, Chrome is refusing it: since **Chrome 136** the flag
is ignored whenever the profile sits in the default user data dir ("DevTools remote
debugging requires a non-default data directory" — a cookie-theft mitigation). A fresh
`--user-data-dir` satisfies it but has none of your logins or apps, so
`gmine --install-cdp-profile [dir]` _moves_ the existing directory instead: profiles,
cookies, installed PWAs and extensions are files inside it, so a rename carries the
whole working profile over, and the launchers are repointed in the same pass. It
refuses to run while Chrome is alive or if both directories exist, and never deletes
anything — undo is restoring the `.gmine-bak` launchers and moving the directory back.
Start Chrome from the launcher afterwards: a bare `google-chrome` in a shell has no
`--user-data-dir` and would open an empty profile at the old path. gmine finds the pages whose URL is in scope via `/json`, skips every one whose
`display-mode` is `browser` (a plain tab on the same site — `/json` lists tabs and app
windows alike, so without this a Jira tab would swallow links meant for the Jira app)
and sends `Page.navigate` + `Page.bringToFront` to the first app window. **The cost is real**: while Chrome runs with that port open, any process
on the machine can drive the browser — read cookies, open pages, act as you. Delete
the generated `.desktop` to undo.

Both paths fall back to the plain launch whenever they can't reuse: extension not
loaded, socket stale, port closed, no window in scope, or `navigate = false` on the
route.

## Crashes / troubleshooting

Every unhandled exception is appended to `~/.cache/gmine/crash.log` (timestamped
traceback) **before** Textual tears the app down — so a crash that flashes past on
exit is always recoverable: `cat ~/.cache/gmine/crash.log`. That covers the whole
`BaseException` tree, not just `Exception`: an `asyncio.CancelledError` escapes
`App.run()` past every in-app handler, and catching only `Exception` left exactly the
case where the traceback scrolls past on exit _and_ the crash log stays empty —
nothing to diagnose once the terminal window is gone. Ordinary quits (Ctrl-C,
`SystemExit`) get no traceback, so they can't bury a real crash. Every exit, normal or
not, leaves one `--- <time> exit: <reason>` line (`ctrl+q`, `SIGHUP (terminal window
closed)`, `SIGTERM`, …), which tells "gmine crashed" apart from "gmine was closed". A
failed background worker is logged with the traceback of the exception it wrapped, and
native faults (a segfault in a C extension) reach the file through `faulthandler`.

A bug while rendering the detail pane is additionally non-fatal: it's logged, shown as
an error toast, and the session keeps running (the render retries on the next
navigation).

## Performance

Startup is instant from a cache of the last reload; view reloads run in parallel; the
background reload diff-patches only changed rows (no flicker); actions refetch only
the touched change(s); the diff pane renders lazily (only visible lines), so big files
and line-navigation stay fluid.

**Every action marks its rows immediately.** The row dims and its select column turns
`⟳` before the request goes out — on a whole selection, every row involved (a submit's
parents included) at once, not one at a time as the requests work through them. It used
to appear only when the refresh _after_ the request began, so a slow round-trip read as
a swallowed keypress. Whatever repaints the row clears it; an action that fails, or that
has nothing to refetch (`A` reviewer attention — Gerrit's list query doesn't carry the
attention set), un-dims the rows itself, because a reload only repaints rows whose data
changed and a failed action changed none.

**A write repaints its row before the refetch confirms it.** Gerrit's secondary index
lags the write, and the targeted refresh fires the moment the POST returns (0–1 s — see
`~/.cache/gmine/net.log`), so the query regularly answers from the _pre-write_ index and
the row repaints the value it already had: the vote looks swallowed, and the reflex is to
cast it again and then hit `Ctrl+R`. The POST's own 2xx already says what landed, so the
row is painted from that first — my vote into `currentPatchSet.approvals` (`v`, bulk `v`,
and `v` from the diff), the `gated-submit:` trigger comment that turns the chip `gating`,
and a successful `s` marking the chain merged so it leaves the open-only views at once.
This costs **no extra request**; the refresh already in flight is what corrects it if the
server ever disagrees. A re-query-until-fresh loop would have added one request per
action, which is why it isn't one.

A targeted refresh also **removes** rows that came back merged or abandoned from the
views that only show open changes (Closed/Merged, and a `Ctrl+F` search for a specific
change, keep them). That is what lets `s` skip the full reload it used to fire: a submit
lands the change _and its parents_, so it refetches exactly that chain — the rows below
it in its block, since chains are drawn tip first — and whichever of them merged
disappear. Two requests instead of a reload of every tab, and the cursor lands on the
first survivor below what went instead of at the top of the list. Fork siblings and
children aren't touched, because the submit doesn't touch them either.

**Request budget.** A reload costs one ssh query per view plus **one** REST list query
for all of them together: Gerrit accepts repeated `q=` on `/changes/` and answers with
one result set per query, so the extras (votes, submit requirements, comment counts,
attention) arrive in a single round-trip. If that batch fails, each view falls back to
its own request rather than losing its extras. Only one reload runs at a time: an auto-reload tick that finds one still in flight (a slow ssh minute) is skipped rather than stacking a second fan-out on top, and a `Ctrl+R` queues behind it. Only one `Ctrl+R` queues: pressing it again while one already waits does nothing (the waiting one reloads fresh anyway), so impatient presses during a stall no longer pile up into a series of full reloads. A view's ssh query that takes longer than `ssh_timeout` (default 15 s) is given up: the tab keeps its last rows and shows ⏳ until a later reload gets through, instead of the whole reload waiting out a 30–40 s slow ssh minute. A targeted refresh of a few rows (after a vote, a reply) that times out shows ⏳ on exactly those rows until fresh data for them arrives. The lists stay navigable while a reload runs; the subtitle says _loading…_, and only an empty tab shows a spinner. When no view's query gets through (no VPN, say), the subtitle says _⚠ offline — showing data from HH:MM, retrying_ with _⚠ offline_ in yellow (the time of the last successful reload, or of the cache gmine started from, with the date when it is not today), a notification says it once and names the error (again on every `Ctrl+R`), and gmine reloads every 30 s instead of every `autoreload` (unless `autoreload` is off or shorter) until Gerrit answers again (_Gerrit is back_). **Armed watches (`N`) add nothing at
all** — every event they watch for is already in the reload's own data. The one
exception is _merged / abandoned_: a change leaving the open tabs is visible for free,
but which way it went is not, so that costs **one** small ssh query — asked only on the
reload where a number actually disappeared, for exactly those numbers. In steady state
it is never asked. (Riding the extras batch instead looked free and was not: with
`n=200` and the full `o=` option set, `status:closed` returns up to 200 heavy
ChangeInfos ahead of the ssh fan-out, and the entire reload waits on it.) The per-change probes on top of that are
what used to dominate, so they're all memoized:

- _mergeable_ (conflict ⚡) — re-probed when the patchset changes, else at most every
  `conflict_ttl` (default 15 min). Rows the view is hiding (snoozed) aren't probed at all,
  and neither are merged/abandoned changes: they can't conflict, so Closed and Merged
  (including every "load more" page) cost the two list queries and nothing per change.
  Gerrit can't answer this one in bulk — `o=MERGEABLE` on the list endpoint is rejected
  with HTTP 400 here, which is also why the web UI's single-call dashboard shows no ⚡.
- _werk version_ (the red `werk`) — one request per open werk change, for its
  werk file at the current patchset, memoized by revision for good (a patchset's file
  never changes): asked again only after a new patchset. Changes whose subject doesn't
  start with a werk id, and merged/abandoned ones, are never asked. The branch side is
  one request per branch for its `defines.make`, kept 1 h.
- _awaiting my reply_ — keyed on the change's `lastUpdated`; an untouched change
  replays the cached verdict instead of re-fetching its comments.
- _has:draft_ (the ✎ column) — one global query shared by all views, cached
  `drafts_ttl` (default 2 min) and invalidated whenever you write/publish/withdraw a
  draft, so only drafts made _outside_ gmine can be that stale.
  It also lets the detail pane skip the drafts request for changes that have none.
- _backport marks_ (🍒 / ↴n) — **free**: the branch and the Change-Id are already in the
  list query's result, so the marks are pure rendering over the rows in the view.
  Following one with `B` is free too while a relative is loaded somewhere, and costs
  **one** query only when none is — on your keypress, never on a reload.
- _off-view parents_ (the dashed ┆) — **one** light REST call per reload for every view
  together, made _after_ the rows have rendered. It used to be one `gerrit query` per
  view, run inside that view's fetch, so a view's rows could not appear until a query
  that wanted a single field (`status`) had come back carrying every file, the whole
  commit message, all reviewers and all comments. `net.log` priced that: 0.8 s per view
  on a good minute, 19–28 s on a bad one, three times, all of it in front of the list —
  while every REST call in the same seconds stayed under 1.2 s. Views whose dashes did
  not change are not re-rendered.
- _branch submit-freezes_ (🔒) — cached `LOCKED_TTL` (10 min); `ctrl+r` forces a re-read.
  Only the configured project's access map is read, so the 🔒 (column, detail banner,
  lockbar, submit warning) applies only to changes in that project — a frozen check_mk
  `master` does not mark cmk-crash-reporting's `master`.
- _out of office_ (🌴) — one iCal GET per `vacation_ttl` (default 6 h) for the whole
  company, cached in `~/.cache/gmine/absence.ics`; no Gerrit traffic, and nothing that
  scales per row. The parsed answer is memoized per day, so a session left open
  overnight re-answers for the new day instead of serving yesterday's.
- _code owners_ — both the detail pane's ⊙ markers and the `O` picker's candidates come
  from the **compass** registry (`~/.cache/cmk-compass.json`, refetched every 12 h,
  `GMINE_COMPASS_URL` to override): one JSON file, no Gerrit traffic, longest matching
  `codePaths` wins. The markers used to cost one request per changed file — 27 in a
  single second on a 27-file change — and `O` used to cost the same again per press
  (up to `OWNER_FILE_CAP`). Both are now free. Adding the person you picked costs **one**
  `suggest_reviewers` lookup (two for a name that is accented throughout), memoized per
  name, because compass carries display names and `POST reviewers` needs an id — an
  unresolved name is posted as-is and left to Gerrit's own resolver. That endpoint
  prefix-matches per token, so the query is one token and the answer is matched back on
  the folded name; the global `accounts/?q=` index is no substitute, as it answers 0 hits
  for a full name it certainly knows, plain, quoted and as `name:"…"` alike.
  Gerrit's per-path resolution (`OWNER_FILE_CAP` requests,
  cached per change+patchset+path, `OWNER_LIMIT` owners per path) survives only as the
  fallback for a Gerrit compass has no components for. On a marked multi-selection the
  candidates come from **one** change, so `O` is flat in the size of the selection.

An armed 🚀 (_submit when submittable_) costs nothing per reload: every gate reads data
the reload already holds. Firing costs what `s` costs, plus one vote POST per backpick
it carries the review onto and one per re-vote after a new patchset of yours.

Moving a Jira ticket (`jira_close`) costs **no Gerrit requests at all** and nothing per
row or per reload: one GET for the ticket's status, summary and reporter when the modal
opens, and on Resolve / In Acceptance one GET for its transitions plus one POST that
carries the comment along. An On-Hold ticket's detour through `jira_accept_via` adds
one more GET + POST pair, and the retried move's GET.
Cancel costs nothing beyond the status GET. It is also kept out
of `net.log` on purpose — that log and `--net-stats` are the _Gerrit_ budget, and folding
another host's traffic into them would make the numbers lie.

**Seeing the traffic.** Request _counting_ is always on. Request _logging_ is opt-in —
`net_log = true` in the config, `GMINE_NETLOG=1`, or `gmine --net-log`:

- every round-trip, cache hit and skipped probe is appended to `~/.cache/gmine/net.log`
  (`YYYY-MM-DD HH:MM:SS  KIND  duration  target · note`), plus a `stats` line every
  minute and a `reload` marker per reload — so the file doubles as a time series;
- the header shows the live rate (`⇅ 42/5m (1204)` = last 5 min / session);
- `gmine --net-stats` tallies it (per-day totals by kind, busiest endpoints with average
  latency, per-hour histogram for the most recent day) — it reads the file, so it works
  from another terminal while gmine runs. Lines logged before the date was added are
  tallied under `(undated)`;
- the log spans days and restarts while the in-header/`stats` counters are per-process,
  so `--net-stats` is the one that can answer "how many requests yesterday";
- both `net.log` and `crash.log` rotate at `net_log_max` / 1 MB, keeping one previous
  generation (`.1`).

## Testing

`GMINE_FAKE=1 gmine` runs against built-in sample data with no network.

`cmk_dev_tests/gmine/test_gmine.py` is a pytest suite (pure helpers + headless `run_test`
pilot flows; it sets `GMINE_FAKE=1` itself). Run it with
`bazel test //packages/cmk-dev:gmine_unit`, or a single test with
`--test_arg=-k --test_arg=<name>`.
The suite reads and patches gmine through one namespace (`gm`, see `_Gmine` at its
top): `monkeypatch.setattr(gm, "X", ...)` rebinds `X` in every module of the package
that imported it.

## Code layout

`gmine/` is a package, one private module per concern, each importing only the ones
above it. `gmine.main` (the entry point, `gmine = gmine:main`) is the only public
name; it imports `_cli` only when it is called, so importing one module (say `_config` or
`_sample`) doesn't load the app:

| Module                         | What                                                                                                     |
| ------------------------------ | -------------------------------------------------------------------------------------------------------- |
| `_config`                      | `~/.config/gmine.toml` (read at import), the values derived from it, `CONFIG_SAMPLE`, key presets        |
| `_netlog`                      | the request log and `--net-stats`                                                                        |
| `_sample`                      | the `GMINE_FAKE=1` sample data                                                                           |
| `_absences`                    | the absence feed parser and the 🌴 marker                                                                |
| `_net`                         | the Gerrit connection, `Net` (clients, answers kept between reloads), `gerrit query`                     |
| `_changes`                     | reading change data: votes, CI, gated submits, extras, probes, owners, chains, comments                  |
| `_state`                       | triage, watches, event log, do-not-notify, layout, crash log, search history                             |
| `_desktop`                     | icon, windows, link routing, notifications, badge, launchers (scripts in `resources/`)                   |
| `_jira`                        | moving the tickets a submit names                                                                        |
| `_workspaces`, `_ws_hook`      | workspaces: dispatch to local clones, tmux, the sessions' states; the Claude Code hook that reports them |
| `_diff`, `_render`             | diffs; links, markdown, cells and chips                                                                  |
| `_widgets`, `_screens`, `_app` | the change table and diff view; the modal screens; the Textual app                                       |
| `_configure`, `_cli`           | `--configure`; the command line and `main()`                                                             |
