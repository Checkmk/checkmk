# update-gerrit-changes

Lists the commits on your current branch and tells you how each relates to its Gerrit change:
in sync, behind, diverged, or not pushed. Despite the name it changes nothing on Gerrit.

## What you need

- Run it inside a `check_mk` checkout with an `origin` remote.
- VPN and Gerrit credentials, see [credentials.md](credentials.md).

## Usage

    update-gerrit-changes [options]

No positional arguments. It picks the ancestor branch itself by trying `origin/master`,
`origin/2.5.0`, `origin/2.4.0`, `origin/2.3.0`, `origin/2.2.0` and taking the closest. Then it
walks `merge-base..HEAD`, reads each `Change-Id:` and asks Gerrit for all patch sets of that
change.

Output is one table: Commit, Change (clickable link), Status. Status is one of

- `same as most recent N` - your commit equals the latest patch set.
- `similar as remote N` - equals an older patch set N.
- `remote has updates N!=M` - Gerrit has newer patch sets than yours.
- `differs from all N revisions` - you have local changes not pushed.
- `not in review yet` - Change-Id unknown to Gerrit.
- `no Change-Id` - the commit message has none.

Options: `--gerrit-url` (default `https://review.lan.tribe29.com`), `--gerrit-username-var`,
`--gerrit-api-token-var`, `--store-credentials VALUE`, `-l/--log-level`.

## Gotchas

- `--project-name`, `--branch` and `--log-file` are accepted and ignored. The branch is
  auto-detected, the project comes from the change.
- All five `origin/*` branches must exist locally, else `git rev-list` fails.
- It runs `git fetch origin <sha>` for patch sets you don't have yet.
- It overwrites `~/.cache/cwz/cmk-components.json` with an empty state on every run. Harmless,
  but `cmk-components` refetches next time.
- No JSON output.
- A timeout prints "is VPN set up correctly" and exits 1.
