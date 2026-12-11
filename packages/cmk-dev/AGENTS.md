# cmk-dev

Developer tools for working on Checkmk. Design decisions for this package are
recorded as ADRs (Architecture Decision Records) in `docs/adr/`; see
[docs/adr/README.md](docs/adr/README.md).

## Layout

- `cmk_dev_site/`: the cmk-dev-site tool, moved here unchanged from its own
  repo, which keeps its history (ADR-0003). Entry points:
  `cmk_dev_site.cmk_dev_site:main`, `cmk_dev_site.cmk_dev_install:main`,
  `cmk_dev_site.cmk_dev_install_site:main`,
  `cmk_dev_site.saas.oidc_service:run`.
- `scripts/cmk-dev-site.py` (repo root) and its symlinks
  `cmk-dev-install.py`, `cmk-dev-install-site.py`, `cmk-dev-site-mock-auth.py`:
  run each command from the checkout on the repo `.venv`.
- The tools that came from cmk-werk-zeug with their history
  ([ADR-0006](docs/adr/0006-cmk-werk-zeug-tools-move-into-cmk-dev.md),
  [ADR-0007](docs/adr/0007-cmk-werk-zeug-history-moves-in-with-the-code.md)),
  each a flat module:
  - `cmk_up/`: cmk-up (`cli.py`), the frame it shares with cmk-cockpit
    (`frame.py`) and `example-playbooks/`.
  - `cmk_components/`: cmk-components (`cli.py`) and `code_ownership.py`,
    which `cmk-dev-ai` and `tests/qa_metrics` use.
  - `gmine/`: gmine, one private module per concern.
  - `incubator/`: experiments, one file each. Nothing may depend on it.
  - `cmk_dev_lib/`: what the tools share, no tool of its own: `gerrit/`,
    `jira/`, `jenkins/`, `credentials/`. A module that belongs to a tool
    stays with it, even if others borrow it (`cmk_up/frame.py`,
    `cmk_components/code_ownership.py`).
- `docs/<tool>.md`: the docs of a tool. Read them before changing it.
- `cmk_dev_tests/`: the unit tests, run by Bazel. cmk-dev-site's are at the
  top, the other modules have `cmk_dev_tests/<module>/`, and tests that need
  a site or the network `cmk_dev_tests/<module>/system/`.
- `docs/adr/`: the ADRs.

The standalone cmk-dev-site repo still publishes the PyPI package and only
takes bug fixes; a fix there is cherry-picked here as its own change. The
cmk-werk-zeug repo is frozen.

## Rules for the cmk-werk-zeug tools

- An `__init__.py` holds the licence header and at most a docstring; a
  tool's entry point is in `cli.py`. gmine keeps its own layout.
- The test directories are no packages: as packages they would hide the
  modules they test.
- Keep the names users have data under: the keyring attribute `cwz-secret`
  and the cache directory `~/.cache/cwz`.
- check_mk is public. Docs, help texts and messages may name `~/.netrc` as one
  of the places credentials are read from, but must not tell anyone to store
  a token there or show a netrc entry for one of our hosts.
- Lines marked `debt imported with cmk-werk-zeug` (in `ruff.toml`, one list
  per module, and at the top of files) and the `# astrein: disable=` lines
  in these modules switch findings off. They are debt: remove them with the
  fix, do not add to them.

## Running a tool

Every cmk-werk-zeug tool is its own distribution
([ADR-0008](docs/adr/0008-every-tool-is-its-own-distribution.md)) and runs in
three ways:

1. `.venv/bin/<command>`, after `bazel run //:create_venv`: the code of the
   checkout. `--version` says "local checkout".
2. `uv tool install [--editable] packages/cmk-dev/<module>`: the command in
   `~/.local/bin`. With `--editable` it runs the checkout's code (the wheel's
   `.pth` puts all of `packages/cmk-dev` on its path); without it, it is a
   copy that needs `--reinstall` after a change. Either way cmk-up imports
   `cmk_dev_site` from PyPI: its `pyproject.toml` requires `cmk-dev-site`,
   and site-packages comes before the `.pth` path. Only `.venv/bin/cmk-up`
   and Bazel use the checkout's `cmk_dev_site`. `cmk-up --version-info`
   shows what runs from where.
3. From PyPI, cmk-up only: `uvx cmk-up`, `uv tool install cmk-up`. The example
   playbooks and the playbooks cmk-up writes start with
   `#!/usr/bin/env -S uvx cmk-up`.

Commands: `cmk-up`, `cmk-setup`, `cmk-components`, `gmine`, and from the
incubator `cmk-cockpit`, `cockpit`, `cmk-infect`, `cmk-check-plugins`,
`ci-build-metrics`, `update-gerrit-changes`.

## Versions and requirements

- The version of a tool is `version` in `<module>/pyproject.toml`. Raise it in
  a change of its own.
- A requirement is written down twice: in `requirements.in` (then
  `bazel run //:lock_python_requirements`) for Bazel and the repo `.venv`, and
  in the `pyproject.toml` of every tool whose wheel holds the module that
  needs it. `includes` in a `pyproject.toml` lists the modules of its wheel.
- A new command goes into the tool's `pyproject.toml` and into
  `wheel_entrypoint_only` in `BUILD`.
- Check a wheel with `uv build --wheel packages/cmk-dev/<module>`; it lands in
  `<module>/dist/`. Plain `uv build` fails: it builds an sdist first.
- Publish a tool by hand with
  `packages/cmk-dev/publish-single-tool-manually.sh <module>`: it builds the
  wheel from the committed tree, lists it and asks before the upload. For now
  only cmk-up is on PyPI.

## Build and test

```
bazel test //packages/cmk-dev/...
bazel lint //packages/cmk-dev/...
bazel build --config=mypy //packages/cmk-dev/...
```

The tests of one module are `//packages/cmk-dev:<module>_unit`. The system
tests of cmk-up and cmk-components are tagged `manual`.

## ADRs

- Before a design change, write an ADR: copy `docs/adr/template.md` to the
  next free number.
- Push each ADR as a Gerrit change of its own, holding only the ADR. Write it
  with `status: accepted`: submitting the change accepts it. If the reviewers
  reject it, amend the change to `status: rejected`, add a `## Rejection`
  section with their reason and submit it.
- Never edit an accepted ADR. Supersede it with a new one that sets
  `supersedes`. In the same change, the old ADR gets `superseded_by` and
  `status: superseded`, its only edits.
- Implementation commits name the ADR they follow, e.g. `ADR-0002`.
