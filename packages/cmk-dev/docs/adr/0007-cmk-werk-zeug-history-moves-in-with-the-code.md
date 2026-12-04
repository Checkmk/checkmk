---
status: accepted
date: 2026-12-10
supersedes:
superseded_by:
---

# The cmk-werk-zeug History Moves In With the Code

## Motivation

ADR-0006 moves the cmk-werk-zeug tools into `packages/cmk-dev`. 390 commits
of their repo touch what moves, by eight authors, written between February
2024 and November 2026. The commit messages say why the code is the way it
is; for most of it there is no other record.

ADR-0003 moved cmk-dev-site in as one commit and left its history in the old
repo. That repo stays alive: it still publishes the PyPI package and takes
bug fixes. The cmk-werk-zeug repo does not: development continues here, and
the old repo is frozen. A history that only lives in a frozen repo is out of
reach of `git log` and `git blame`, and nobody looks there.

## Decision

The history comes along, with the mechanism of ADR-0002.

- The cmk-werk-zeug commits up to `138fcc1` are rewritten with
  `git filter-repo`: every file moves to its module below
  `packages/cmk-dev/` (ADR-0006), files that do not move are dropped, and so
  are commits that are empty afterwards. `Change-Id` trailers are removed, so
  Gerrit does not take the commits for changes of the old project.
- The result is made linear (the two merges go) and put on top of a checkmk
  commit. Every imported commit holds the whole checkmk tree of that base commit
  plus the cmk-werk-zeug files as they were at that point.
- Authors and author dates are kept. The committer is the uploader. Version
  tags are not imported.
- The adaptations of ADR-0006 follow as ordinary commits on top.
- All of it is pushed once to a sandbox branch. The move is then one merge
  change on master with that branch as second parent, so Gerrit opens one
  review change for it.

This differs from ADR-0003 and does not supersede it: cmk-dev-site stays
moved as one commit.

How it answers the objections of ADR-0003:

- "Commits on master that hold no Checkmk": every imported commit is a full
  checkmk checkout. `git bisect` can step into one and finds the checkmk of
  the base commit, with files nothing else refers to yet.
  `git bisect --first-parent` does not step into them at all.
- "The old repo keeps that history anyway": true for cmk-dev-site, whose repo
  stays in use. The cmk-werk-zeug repo is frozen with the move.

## Consequences

- `git log` and `git blame` below `packages/cmk-dev/` show who wrote what and
  why, back to 2024. `git log --follow` crosses the renames of the import.
- master gets about 400 more commits behind one merge.
- Limitation: the imported commits never ran through checkmk's CI and would
  not pass it (no `BUILD` files, no licence headers). Only the merge does.
- Limitation: the paths in the imported commits are those below
  `packages/cmk-dev/`, not the ones the authors used. Messages that name old
  paths (`cwz/...`) are kept as they are.
- Limitation: `git log --format=fuller` shows the uploader as committer.
- Limitation: as in ADR-0002, a merge change strains the tools around it, and
  every rebase of the merge drops its review vote.
- Commits cmk-werk-zeug got after `138fcc1` are not imported: they come as
  ordinary commits on top, like the adaptations.
- Run again, the scripts give the same trees and messages, not the same
  commits: the base commit and the committer differ.

## Rejected Ideas

### One commit (ADR-0003)

Simple, and master only gets tested states. But `git blame` would stop at the
move commit, and the reasons for 390 commits would stay in a repo that nobody
works in any more.

### Land the history in CI-ready pieces

As in ADR-0003: each commit would need `BUILD` targets, licence headers and
lint fixes, so they would no longer be the original commits, and each would
be a review change of its own.

### Push the imported history for review directly

As in ADR-0002: Gerrit would open one review change per imported commit.
