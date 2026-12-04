---
status: accepted
date: 2026-12-10
supersedes:
superseded_by:
---

# The cmk-werk-zeug Tools Move Into cmk-dev

## Motivation

cmk-werk-zeug is a repo of its own with tools for working on Checkmk: cmk-up
(build sites, hosts and rules from a playbook), cmk-components (who owns which
code), gmine (Gerrit changes in the terminal) and a handful of experiments.
It is published to PyPI as one package, `cmk-werk-zeug`.

checkmk already depends on it: the reviewer assignment of `cmk-dev-ai` and
`tests/qa_metrics` import its code ownership module from that PyPI package. So
code that reads this repo's `OWNERS` files is built, tested and released
somewhere else, and a change to it needs a release and a lock file update
before checkmk sees it.

The dependency runs the other way, too. cmk-up builds on checkmk: it uses
cmk-dev-site, deploys with the checkout's `scripts/cmk-dev-deploy.py`, reads
`defines.make` and talks to the sites' REST API. The VS Code extension in
`.ide/vscode` and the cmk-up skill in `.claude/skills` start it. When checkmk
changes one of these, no test of cmk-werk-zeug runs, and the fix needs a
second repo, a second review and a release.

`packages/cmk-dev` is the repo package for developer tools (ADR-0001). The
tools belong there, next to cmk-dev-site.

## Decision

All tools and libraries of cmk-werk-zeug move below `packages/cmk-dev/`, taken
from its commit `138fcc1` (release 0.4.22). The move itself does not change
behaviour against that release. Later changes, also those cmk-werk-zeug got
after it, are commits of their own on top. checkmk's lock files had 0.4.19, so
`cmk-dev-ai` and `tests/qa_metrics` get three releases of the code ownership
module at once.

Each one is a flat top-level module next to `cmk_dev_site`:

| Module            | Holds                                                  |
| ----------------- | ------------------------------------------------------ |
| `cmk_up/`         | cmk-up: `cli.py`, `frame.py`, `example-playbooks/`     |
| `cmk_components/` | cmk-components: `cli.py`, `code_ownership.py`          |
| `gmine/`          | gmine, with its private modules and `resources/`       |
| `incubator/`      | experiments, one file each                             |
| `cmk_dev_lib/`    | shared: `gerrit/`, `jira/`, `jenkins/`, `credentials/` |

- Docs go to `docs/<tool>.md`, tests to `tests/<module>/`, tests that need a
  site or the network to `tests/<module>/system/`.
- Module names are flat, as `cmk_dev_site` is. No module layer rules apply to
  them.
- `cmk_dev_lib/` holds the code that belongs to no tool, and it is no tool
  itself. Inside it, `gerrit`, `jira` and `jenkins` do not clash with the
  packages of those names on PyPI. A command line for Gerrit would be a tool
  module of its own on top of `cmk_dev_lib.gerrit`.
- A module of a tool that others borrow stays with its tool:
  `cmk_up/frame.py` (cmk-cockpit uses it, too) and
  `cmk_components/code_ownership.py` (`cmk-dev-ai` and `tests/qa_metrics` use
  it, too).
- An `__init__.py` holds the licence header and at most a docstring; a
  tool's entry point is in `cli.py`. gmine keeps its own layout.
- `incubator/` holds what is not a tool yet: `cmk_cockpit.py`,
  `cmk_infect.py`, `cmk_check_plugins.py`, `ci_build_metrics.py` and
  `update_gerrit_changes.py`. Nothing may depend on it, and a tool that grows
  up leaves it for a module of its own.
- Not moved: `worklog_from_fs` and `activity_from_fs`, and the repo's own
  tooling (`pyproject.toml`, lock file, CI, type stubs, `LICENSE`,
  `Readme.md`, `AGENTS.md`).
- The tools keep their requirements. One of them is `trickkiste`, a small
  library on PyPI with the TUI frame of cmk-up and cmk-cockpit and logging
  helpers, written by one of the cmk-werk-zeug authors outside of Checkmk.
- The adaptations have no effect at runtime: import paths, GPLv2 headers,
  Bazel `BUILD` and requirements files. As in ADR-0003, mypy and lint findings
  whose fix would change behaviour or output are suppressed per file and
  marked as debt.
- Names that users have data under stay: the keyring item attribute
  `cwz-secret` and the cache directory `~/.cache/cwz`.
- `cmk-dev-ai` and `tests/qa_metrics` use `cmk_components.code_ownership` from
  here. The `cmk-werk-zeug` requirement leaves the lock files.

## Consequences

- Developers find the tools in every checkout, and a change to the code
  ownership module is tested with the code that uses it.
- The tools get the owners of `packages/cmk-dev`
  (`developer_tools_site_creation`). A module that needs other owners gets an
  `OWNERS` file of its own.
- The code is relicensed from GPL-3.0 to GPLv2. Checkmk GmbH holds the
  copyright, since all authors are employees. The versions published on PyPI
  stay GPLv3.
- Limitation: the tools need Python 3.14 or newer, because the repo's
  formatter writes `except A, B:` (PEP 758). cmk-werk-zeug ran on 3.12.
- Limitation: the code arrives with suppressed lint and typing findings.
- Follow-up: burn that debt down, each fix a change of its own.
- Limitation: `worklog_from_fs` and `activity_from_fs` only exist in the
  frozen cmk-werk-zeug repo.

## Rejected Ideas

### One repo package per tool

`packages/cmk-up`, `packages/cmk-gmine` and so on, with modules below `cmk.`.
Every tool would bring its own `BUILD`, `OWNERS` and requirements files, the
developer tools would be spread over `packages/`, and the `cmk.` namespace
would put module layer rules on code that is no product code.

### `*_utils` modules next to the tools

`gerrit_utils/`, `jira_utils/` and so on, flat like the tools. But the suffix
does not say whether a module is a tool or a library, and a `gerrit_utils`
could well grow a command line of its own.

### Keep the repo and the PyPI dependency

Nothing to move. But checkmk keeps depending on a wheel that is built and
tested elsewhere, and the tools stay out of sight of the developers they are
written for.
