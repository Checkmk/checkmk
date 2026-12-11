# Work in progress!

We're currently in the process of reorganizing the test suites.
The full target architecture is described [here](https://checkmk-int.atlassian.net/wiki/x/ro9lD).

# Desired test suite organization in a nutshell

Organize tests by **feature, not by fixture**.

- Bad: `gui_e2e` (everything using Playwright), `composition` (everything needing a remote site), ...
- Good: `redfish`, `otel`, `piggyback`, `agent_bakery`, ...

Classify by **scope**: package tests (one package, in that package's `<package>_tests/`, `tests/` in older ones) →
integration tests (several packages, no site, `tests/integration/`) → system
tests (running site/browser/HTTP, `tests/system/<feature>/`).

# Transitional buckets

`singlesite`, `multisite`, `gui`, `gui_crawl`, `update` and `plugins` are exactly
the fixture-named grouping described as bad above. They are holding areas: the
suites were moved here unchanged so that all system tests live under one roof
first. They are to be dissolved into feature directories over time — do not add
new suites in that shape, and prefer moving a test out into its feature
directory over growing these further.

As an intermediate step, `singlesite`, `multisite` and `gui` are already
grouped by feature inside: `tests/system/<bucket>/<feature>/`, one folder per
owning component, with one `OWNERS` file each. A feature uses the same folder
name in every bucket (e.g. `singlesite/otel`, `multisite/otel`, `gui/otel`),
so dissolving the buckets merges them into `tests/system/<feature>/`. The
non-free tests of a feature are in `<feature>/nonfree/<edition>/` for now; they
move below `non-free/nonfree_tests/system/<feature>/` in that step. Only the
setup the features share stays at the bucket level: the conftests. Shared
helpers are in `tests/testlib/system/`, the page objects in
`tests/testlib/playwright/`.

Put a new test of such a suite into the folder of its feature, or create the
folder, with an `OWNERS` file naming the component.

# Pytest setup

`tests/system/conftest.py` registers
`tests.testlib.system.pytest_helpers.suite`, the setup every system suite needs:
the package under test (`--cmk-edition`, edition skips, crash reports), the
session timeout, sharding, CI selection and failure diagnostics. Each of those is
a plugin module in `tests/testlib/system/pytest_helpers/` (or in
`tests/testlib/pytest_helpers/` when it does not need a site), so a suite outside
`tests/system/` (packaging, performance, ...) can register the subset it needs
from its own conftest via
`tests.testlib.pytest_helpers.registration.register_pytest_plugins`.
`non-free/nonfree_tests/system/conftest.py` does the same for the suites below
`non-free/nonfree_tests/system/`, but without the site fixtures (`sites`,
`distributed`) that `tests/system/conftest.py` registers as well: those suites
bring their own sites.

Setup for one feature lives in that feature's conftest. When moving a test out
of a transitional bucket, move the fixtures it needs along with it, or into a
plugin module if a second suite needs them too.

Options are only known when their conftest is an _initial_ one, i.e. on the path
of a directory or file given on the command line. `pytest tests/system/gui
--local-run` works, `pytest tests/system --local-run` does not: run one suite at
a time, as run_tests.sh does.
