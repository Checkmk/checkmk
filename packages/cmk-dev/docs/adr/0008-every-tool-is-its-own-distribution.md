---
status: accepted
date: 2026-12-10
supersedes:
superseded_by:
---

# Every Tool Is Its Own Distribution

## Motivation

cmk-werk-zeug shipped all its tools as one distribution with one version. A
fix in gmine was a new release of cmk-up, and whoever wanted cmk-up also got
the requirements of everything else.

The tools have different users. cmk-up has to run without a checkout
(`uvx cmk-up`, and as the interpreter line of a playbook), so it has to be on
PyPI. Most others are only used by developers who have a checkout.

Every tool must be able to run in three ways:

1. from the repo `.venv`, on the checkout's code: `.venv/bin/cmk-up`
2. installed for the user: `~/.local/bin/cmk-up`
3. from PyPI: `uvx cmk-up`

Bazel is not a goal in itself here: it is used where it brings something.

## Decision

Each tool is one distribution with its own version, named like its command:
`cmk-up`, `cmk-components`, `gmine`. The incubator is one distribution,
`cmk-dev-incubator`. The shared code in `cmk_dev_lib` (ADR-0006) is no
distribution.

- Name, version, requirements and commands of a tool are in
  `packages/cmk-dev/<module>/pyproject.toml`. A release is a change that
  raises `version` there.
- The first versions are 0.5.0, above every `cmk-werk-zeug` release; the
  incubator starts at 0.1.0.
- The build backend is `pdm-backend` with `package-dir = ".."`. The project
  directory is the module itself, and the wheel holds that module plus the
  parts of `cmk_dev_lib` it imports. Only wheels are built: a source
  distribution cannot reach the modules next to it.
- A tool asks for its own version with
  `trickkiste.package_version(<distribution>, __file__)`: the version when
  installed, "local checkout" when run from the checkout.
- `requires-python` is `>=3.14`: the repo's formatter writes `except A, B:`
  (PEP 758), which older Pythons cannot parse.

The three ways:

1. Repo `.venv`: `bazel run //:create_venv` puts `packages/cmk-dev` at the
   end of the module path and installs one wheel that holds nothing but the
   commands of all tools. They run the code of the checkout. cmk-werks,
   cmk-mkp-tool and cmk-crash get their commands the same way; the launchers
   of cmk-dev-site in `scripts/` (ADR-0003) stay as they are.
2. User: `uv tool install [--editable] packages/cmk-dev/<module>`. With
   `--editable` the command runs the code of the checkout.
3. PyPI: `uv build --wheel packages/cmk-dev/<module>`, then `uv publish`.
   Only for tools that need it, for now cmk-up, published by hand. Who
   releases, from where and with which token is left open.

Where Bazel is used:

- Sources and tests of all modules are Bazel targets: lint, mypy and unit
  tests run as for the rest of the repo, and the repo's lint coverage check
  demands it.
- `cmk_components.code_ownership` is a library and a wheel of its own, for
  `cmk-dev-ai` and `tests/qa_metrics`.
- The command wheel of the repo `.venv`.
- Not the wheels of the tools: nothing in the repo consumes them.

## Consequences

- Users of `cmk-werk-zeug` switch to the single tools:
  `uv tool install cmk-up` instead of `pipx install cmk-werk-zeug`. The
  `cmk-werk-zeug` package gets no further release.
- Limitation: two tools in one environment both bring the modules they
  share: parts of `cmk_dev_lib`, and the incubator also `cmk_up/frame.py` and
  `cmk_components/code_ownership.py`, which cmk-up, cmk-components and
  `cmk-code-ownership` ship as well. Uninstalling one of them removes files
  the other needs. `uv tool`, `uvx` and `pipx` give every tool an
  environment of its own.
- Limitation: an installed cmk-up takes `cmk_dev_site` from the PyPI package
  `cmk-dev-site`, which only gets bug fixes (ADR-0003), while
  `.venv/bin/cmk-up` runs the checkout's. The two drift apart with the first
  refactoring of `cmk_dev_site`, and how a published cmk-up gets it then is
  open.
- Limitation: requirements are written down twice, as ranges in
  `pyproject.toml` and for the lock file in `requirements.in`.
- Limitation: a tool installed without `--editable` is a copy. After a change
  in the checkout it needs `uv tool install --reinstall`; the repo `.venv` and
  an editable install do not.
- A build leaves a `.pdm-build/` directory in the module, which ignores
  itself for git.
- Follow-up: decide who releases to PyPI, from where and with which token.

## Rejected Ideas

### One distribution for all tools

One `pyproject.toml`, one version. But that is what cmk-werk-zeug was: every
fix releases everything, and every user installs the requirements of all
tools (textual, playwright, a Jenkins client) for the one they want.

### Bazel builds and publishes the wheels

One build system for everything, the version in a `BUILD` file. But
`uv tool install <directory>` needs a `pyproject.toml`, and then the same
facts are in two places. No Bazel target needs these wheels.

### `cmk_dev_lib` as a distribution

No module would be in two wheels. But it is one more thing to version and
release for a few small modules, and a tool could meet a version of them it
was not tested with.

### hatchling or setuptools as build backend

hatchling cannot ship the project directory as a package together with
modules next to it: either the shared modules land inside the tool's package,
or `pyproject.toml` and earlier build results land in the wheel. setuptools
can, but leaves `build/` in the module, from which deleted files find their
way into later wheels.
