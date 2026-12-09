---
status: accepted
date: 2026-12-09
supersedes:
superseded_by:
---

# Semantic Versions Are Parsed Next to the Old Scheme, Dailies Are Looked Up

## Motivation

Since 2026-12-08, Checkmk 3.0 builds use semantic versioning
(`packages/cmk-ccc/cmk/ccc/version.py`):

| Build                  | Folder on the download server   | Package and OMD version |
| ---------------------- | ------------------------------- | ----------------------- |
| daily                  | `3.0.0-beta.1.daily.20261209`   | same as the folder      |
| daily after a release  | `3.0.2-daily.20261126`          | same as the folder      |
| sandbox daily          | `3.0.2-sandbox.tb-foo.20261126` | same as the folder      |
| beta                   | `3.0.0-beta.1`                  | same as the folder      |
| release                | `3.0.1`                         | same as the folder      |
| release candidate      | `3.0.1-rc.2`, maybe `+security` | `3.0.1`                 |
| beta release candidate | `3.0.0-beta.1.rc.2`             | `3.0.0-beta.1`          |

The OMD version adds the edition, e.g. `3.0.0-beta.1.daily.20261209.pro`.
2.4 and 2.5 keep the old scheme (`2.5.0-2026.12.09`, `2.5.0p3`).

`cmk-dev-install` builds a daily's folder name from the branch and the date.
A semantic daily also carries the next release, `VERSION` of `defines.make`,
which the user does not know and which changes over time (`beta.1`, `beta.2`,
`3.0.1`). So `cmk-dev-install 3.0.0-daily` looks for `3.0.0-2026.12.09` and
fails, and `cmk-dev-install 3.0` silently installs the last old-scheme daily,
because the listing reader skips the new folder names. The new version
strings are rejected as input, and `cmk-dev-site` takes the installed
`3.0.0-beta.1.daily.20261209.pro` for a partial version and stops.

The fix lands in the standalone cmk-dev-site repo, which only takes bug fixes,
and is cherry-picked here. It cannot import `cmk.ccc`, and it must not depend
on the refactoring of ADR-0004, whose scenario tests do not exist yet.

## Decision

### One more version class

The old version classes stay for the old scheme. One new class holds a
semantic Checkmk version: its numbers, its pre-release part (`beta.1`,
`daily.20261209`, `rc.2`, …) and its build metadata (`+security`). It parses
the grammar of `cmk.ccc.version` and gives what the rest of the code needs:

- the branch (major and minor), for the edition choice and the feature checks
  like `>= 3.0`,
- the folder name: the version as written,
- the package version: the folder name without the release candidate part,
- the date, for dailies and sandbox dailies.

The package name and the OMD version are built from the package version in
the same way as before: `check-mk-<edition>-<package version>_0.<distro>_amd64.deb`
and `<package version>.<edition>`.

### Exact versions and searches

User input is one of two things:

- An exact version: `3.0.0-beta.1.daily.20261209`, `3.0.0-beta.1`, `3.0.1`,
  `3.0.1-rc.2`, `3.0.0-beta.1.rc.2`, `2.5.0p3`, `2.5.0-2026.12.09`. Its folder
  and package names come from the string; release candidates keep the lookup
  of a `+…` folder suffix on tstbuilds.
- A search for a daily of a branch:
  - `3.0`: the newest daily,
  - `3.0.0-daily`: today's daily,
  - `3.0.0-2026-12-09`, `3.0.0-2026.12.09` and the new short form
    `3.0.0-daily.20261209`: the daily of that date,
  - no version: today's daily of the newest branch.

A search reads the folder listing of the download servers, parses every
folder in either scheme, keeps the dailies of the branch (and date) and takes
the newest one. If one date has two dailies, e.g. on the day `VERSION` moves
from `beta.1` to `beta.2`, the higher next release wins. Searches skip sandbox
dailies; they can be installed by their exact name.

Old-scheme dates still resolve to their old folders, so a search behaves the
same for 2.4 and 2.5, and for 3.0 across the switch on 2026-12-08.

### cmk-dev-site

`cmk-dev-site` splits an OMD version at its last dot into version and edition,
as `cmk.ccc.version.Edition.from_version_string` does, and parses the version
with the parsers of `cmk-dev-install`. Default site names:

| Version        | Site name |
| -------------- | --------- |
| any 3.0 daily  | `v300`    |
| `3.0.0-beta.1` | `v300b1`  |
| `3.0.1`        | `v301`    |

A daily keeps one name from day to day, like `v250` for the 2.5 dailies, and
a beta gets the name the old scheme gives `2.5.0b1`.

### Tests

Table tests go through the public functions: the input parsers of both
commands and the package, folder and OMD names. Their rows are the examples of
`cmk.ccc.version`. The searches are tested with a fake file server, passed in,
whose listing holds the folders of 2026-12-07 to 2026-12-09, old and new
scheme.

## Consequences

- `cmk-dev-install 3.0`, `3.0.0-daily` and calls without a version install the
  new 3.0 dailies again; date input works without knowing the next release.
- Every exact semantic version can be installed, and `cmk-dev-site` and
  `cmk-dev-install-site` create sites on it.
- Nothing changes for 2.4 and 2.5.
- Limitation: there are two version models, the old classes and the new one.
  A new scheme change touches both until the refactoring merges them.
- Limitation: the parser repeats the grammar of `cmk.ccc.version`. If Checkmk
  changes its scheme, the tests only catch it once an example is added.
- Limitation: the release `3.0.0` and the 3.0 dailies share the site name
  `v300`.
- Limitation: the version order of `cmk.ccc.version` (dailies before release
  candidates before the release) is only used to choose between dailies of
  one date, not elsewhere.
- Follow-up: the fix in the cmk-dev-site repo with a changelog snippet,
  cherry-picked to `packages/cmk-dev` (CMK-43782).
- Follow-up: the refactoring of ADR-0004 replaces the version classes by one
  model; see Rejected Ideas.

## Rejected Ideas

### One version model for all schemes

Replace the five version classes and their regular expressions with one
model for both schemes. Cleaner, but it reworks most of `cmk-dev-install` and
`cmk-dev-site` without the scenario tests of ADR-0004, in a repo that only
takes bug fixes. It fits the refactoring better than this fix.

### Import `cmk.ccc.version`

One source of truth for parsing and order, and possible here. But the
standalone repo, where the fix lands first, cannot import it. Its model also
does not know folder names or that release candidate packages drop the
`rc` part, so the naming code would stay. It is an option for the
refactoring.

### Build the daily folder from the next release

Read the next release, e.g. from `defines.make` on a branch, and build
`3.0.0-beta.1.daily.20261209` without a listing. It needs a checkout or
another request, and it guesses wrong on the day the next release changes or
for builds of an older `VERSION`. The listing shows what exists.

### Only exact names for semantic dailies

Accept `3.0.0-beta.1.daily.20261209` but not dates. The user would have to
look up the next release first, and `cmk-dev-install 3.0` would still need a
listing search.
