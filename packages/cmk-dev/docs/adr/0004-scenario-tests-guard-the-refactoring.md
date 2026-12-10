---
status: accepted
date: 2026-12-03
supersedes:
superseded_by:
---

# Scenario Tests Guard the Refactoring

## Motivation

After the move (ADR-0003) the code is split into parts of `cmk-dev` and
refactored for testability. What makes the code hard to change is the number
of ways it can be called: release, daily build or release candidate, an
already installed version, an existing site of the same name, one site or a
distributed setup, the date. Every refactoring change has to show that these
cases still behave as before, and the check has to be fast enough to run on
every change.

The unit tests that came with the move replace single functions, so they do
not show that a whole command still does the right thing. Running the real
commands does, but it takes minutes, needs the download server and changes
the machine: `cmk-dev-install` makes the installed version the default OMD
version, and `cmk-dev-site` replaces sites of the same name, installs the
Checkmk agent and may edit sudoers.

## Decision

Fast scenario tests are the main guard for the refactoring. A manual smoke
check with the real commands shows that they still bring up a working setup.

### Scenario tests

- A scenario is a command line plus a fake world: the installed OMD versions,
  the existing sites, what the download server offers and today's date. The
  test runs the command's `main` in-process and checks what it does to that
  world: which package it installs, which sites exist afterwards and how they
  are configured, and its exit code.
- The checks stay loose enough that a refactoring which keeps the behaviour
  needs no test change: they look at the end state, not at each command
  that leads there or at the exact wording of messages.
- The fakes replace the outside world at its edges: a command runner instead
  of `sudo`, `omd` and the other programs, a file server client instead of
  the download servers, a clock, and the site's REST API client. They are
  passed in, not patched.
- The expected results are written from what the code does today, before
  the refactoring changes it. A scenario takes about a second, so there can
  be many.
- They are Bazel tests in `packages/cmk-dev/cmk_dev_tests/` and run on every change,
  like the other unit tests.
- The seams for the fakes do not exist yet. The first refactoring change adds
  them without changing behaviour, together with the first scenarios. Its
  author does the smoke check before it is submitted.

### Smoke check

- Before submitting a change that alters how cmk-dev talks to `omd`, the
  download server or the site, its author runs `cmk-dev-install` and
  `cmk-dev-site -d 1` from the checkout and checks that both sites come up and
  the central site shows a host with services for each site.
- It is a step, not code: there is no test suite for it, and nothing runs it
  in Gerrit or on a schedule.

## Consequences

- A refactoring change is checked against many cases in seconds, in Gerrit,
  before it is submitted.
- The scenarios check what cmk-dev asks of `omd`, the server and the site,
  not that they accept it. That is left to the smoke check.
- Limitation: a change that breaks a real install without changing any
  scenario's result is submitted unless its author did the smoke check. It
  is then found by the developers who use the commands every day.
- Limitation: `cmk-dev-install-site`, other editions and the mock OIDC
  provider are covered by scenarios only.
- Follow-up: the seams and first scenarios, as the first refactoring change.

## Rejected Ideas

### The end-to-end test as the Gerrit check

Runs the real commands on every cmk-dev change, but each run takes minutes,
needs the download server, and covers one path through the many command-line
combinations, so it gives little confidence when changing the code.

### A smoke test suite in the test container

A system test that installs a pinned release and creates a distributed site
in checkmk's throwaway container, run by hand. It would keep the developer's
machine untouched and check the result automatically, but developers run
these commands on their own machines every day anyway, so it would add a
suite, a pinned release to raise and slow container builds for little gain.
Running it on a schedule or in Gerrit costs more still: a Jenkins job, CI
time, and a dependency on the download server.

### Scenario tests only

Fastest, but nothing would show that a real site still comes up with the
commands cmk-dev runs.

### Fake programs on `PATH` before the seams exist

Fake `sudo` and `omd` scripts would allow scenarios without touching the code,
but the download server addresses are fixed in the code, and the tests would
depend on exact command strings and shell quoting.
