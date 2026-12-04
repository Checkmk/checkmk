# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""gmine — a Textual TUI for Gerrit changes.

Tabs: Mine / Review / CC / Closed / Merged·<branch> / Search (Closed/Merged/Search are
lazy + paged with a "load more" row; Ctrl+F searches any Gerrit query with autocomplete
and history; b picks the Merged branch). Left = change list (chains ┌│└, ├ fork, ┆ off-view, State chips,
CI per job, votes CR/O/MCV/(AI)/V, PS count, age, 💬 unresolved (💭 = my own) + ✎ drafts, reviewers with vote
chips, topic); right = detail pane (commit hash to copy, per-reviewer votes, markdown
commit message, CI links, files).

Keys (press ? or F1 in-app for the full, always-current list):
  navigation  ↑↓ · Ctrl+↑/↓ chains · Ctrl+Shift+↑/↓ top/bottom · PgUp/PgDn ±25
              E expand/collapse the off-view members of the chain under the cursor
  views       Enter/d diff · h change log · g gerrit · j jenkins · J jira ·
              X crash group (Crash-Group-ID trailer) · y copy menu
  actions     v vote (arrow-navigable) · o owner+1 · Ctrl+o remove owner vote ·
              a reviewer · O suggest owners · t trigger CI · s submit ·
              R rebase (onto parent, branch head or whole chain) · w wip ·
              x abandon/restore · m edit commit msg · M move the Jira ticket · Space select ·
              Shift+Space select to here ·
              U unselect all · ! attention · ctrl+a attention off tab-wide ·
              e send to a workspace (Claude Code in a local clone) · ctrl+e workspaces ·
              ctrl+r reload · ctrl+q quit
Diff view: side-by-side default (b inline) · syntax highlighting · +/- patchsets ·
P interdiff · comments pane (c new, r reply, m edit draft, t resolve, p publish,
w withdraw, @mention Tab-completion) · V mark file reviewed · v vote · n/N hunk jump.

Performance: instant startup from ~/.cache/gmine/state.json; parallel reloads;
silent 5 min auto-reload diff-patches rows in place; actions refresh only the touched
changes (dimmed + ⟳ while in flight); merge-conflict probes run async.
Desktop notifications (new review/CC/comments/CI fail) + dock badge.

Data: `ssh ... gerrit query` for lists; Gerrit REST for everything else, with the
credentials credentials_utils.credentials finds (~/.netrc, keyring, --gerrit-*-var; asked once if none).
Env: GMINE_FAKE=1 offline sample data · GMINE_AUTORELOAD=<s> (0=off) ·
GMINE_DIFF_CONTEXT=<n> · GMINE_NOTIFY=0.
Config: ~/.config/gmine.toml (gmine --config-sample prints a commented template).
Install: `uv tool install packages/cmk-dev/gmine` in a Checkmk checkout. gmine
--install-desktop [--autostart] [--force] writes the launcher/autostart .desktop files
(notifications, dock badge, app grid) from the config.
"""


def main() -> None:
    """gmine's entry point, `_cli.main`. Imported on the call: `_cli` brings the whole app
    (Textual and all), which importing one module - config, sample, ... - mustn't."""
    from ._cli import main as cli_main  # noqa: PLC0415 - lazy on purpose

    cli_main()
