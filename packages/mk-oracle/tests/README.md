# mk-oracle Tests

Tests for the `mk-oracle` agent plugin, most of which drive a real Oracle database.
The suite is endpoint-driven: connection targets come from environment variables, not hard-coded hosts.
This document gives the overview and quick start; the details live in [`docs/`](docs/).

## Documentation

- [`docs/test-systems.md`](docs/test-systems.md) — inventory of the Oracle test systems (VMs, containers, build nodes): purpose, provisioning, ownership, credential pointers.
- [`docs/ci-jobs.md`](docs/ci-jobs.md) — which CI jobs exercise mk-oracle, triggered by which development stage (Gerrit CV, post-submit heavy chain, nightly build chain), against which systems.
- [`docs/endpoints.md`](docs/endpoints.md) — the endpoint model: `CI_ORA1_DB_TEST` / `CI_ORA2_DB_TEST`, the connection-string format, and how CI constructs endpoints from credentials.
- [`docs/windows-local-testing.md`](docs/windows-local-testing.md) — manual procedure for validating the **Windows** binary against a **locally installed** Oracle host over SSH, plus troubleshooting.

## Test tiers

```mermaid
flowchart LR
    U["Unit tests<br/>(no DB)"] --> C["Component tests<br/>(real Oracle DB,<br/>network or on-host)"]
    C --> I["System tests<br/>(Docker DB + both plugins,<br/>tests/system/mk_oracle)"]
    I --> E["E2E via agent + site<br/>(manual for now)"]
```

- **Unit** — `bazel test //packages/mk-oracle:mk-oracle-lib-test-internal`; pure Rust, no database.
- **Component** — this directory's `test_ora_no_db.rs` / `test_ora_discovery.rs` / `test_ora_with_db.rs` (`mk-oracle-lib-test-external`, tagged `component`); the DB-dependent ones run against a real Oracle DB (see [`docs/test-systems.md`](docs/test-systems.md) for which one).
- **Binary** — `test_mk_oracle_bin.rs` (`bazel test //packages/mk-oracle:mk-oracle-bin-test`) drives the built binary without a database, so CI runs it with the unit tests.
- **System** — `tests/system/mk_oracle/` at the repo root: Dockerised Oracle Free, exercises the built plugin end-to-end including the legacy-vs-new comparison harness.
- **Perf / regression** — semi-automated local tiers under `perf/` and `regression/`.

## Layout

Split three ways by what each test actually needs, so CI can ship only the
binary a given host can run:

- `test_ora_no_db.rs` — needs neither a database nor a local Oracle install: runtime/SID
  detection, plugin creation, configuration and SQL-file resolution. The only binary that
  runs on hosts with no Oracle access at all (e.g. the Solaris and AIX build machines).
- `test_ora_discovery.rs` — SID/registry discovery. Reads `/etc/oratab` or the Windows
  registry directly; needs an Oracle install on the same machine, but no DB connection.
- `test_ora_with_db.rs` — connects to every endpoint in `WORKING_ENDPOINTS` (the mandatory
  reference plus the optional secondary one) and exercises sections, discovery, PDB
  handling, and custom metrics.
- `test_mk_oracle_bin.rs` — drives the built binary end-to-end (CLI behaviour, agent output).
- `common/tools.rs` — helpers that build mini `Config`s from an endpoint and, on Windows, patch `PATH`/`TNS_ADMIN` to the bundled OCI runtime.
- `files/` — fixtures: TNS config under `tns/`, docker compose under `docker/`, and the `test-*.yml` configs.
- `perf/`, `regression/` — performance and regression fixtures.

## Running the tests

By default both flows connect **over the network** to the shared Rocky-Linux CI DB. The dedicated Windows job runs the component tests `test_ora_no_db`, `test_ora_discovery` and `test_ora_with_db` on the Windows Oracle host instead (see below).
How the target databases are selected is described in [`docs/endpoints.md`](docs/endpoints.md).

**Linux** — via Bazel:

```bash
bazel test //packages/mk-oracle:mk-oracle-lib-test-internal   # unit tests, no DB
bazel test //packages/mk-oracle:mk-oracle-bin-test           # binary CLI + migration tests, no DB
bazel test //packages/mk-oracle:mk-oracle-lib-test-external   # component tests, needs a DB + OCI client
```

[BAZEL.md](../../../BAZEL.md) describes the general Bazel workflows.

The component tests need the Oracle Instant Client staged under `runtimes/`; the package's `run` script orchestrates that and constructs `CI_ORA2_DB_TEST` for `oracle-rocky-ci.lan.checkmk.net` from `CI_ORA_TEST_PASSWORD`.

**Windows** — `run.ps1 --component-tests` builds the `x86_64-pc-windows-msvc` target and runs the suite.
By default it constructs `CI_ORA2_DB_TEST` for the Rocky DB from `CI_ORA_TEST_PASSWORD`, exactly as on Linux.
The `winagt-test-mk-oracle` job runs `run.ps1 --remote-host` instead, which executes the component tests `test_ora_no_db`, `test_ora_discovery` and `test_ora_with_db` on `oracle-win-ci.lan.checkmk.net` against that host's own DB (see [`docs/windows-local-testing.md`](docs/windows-local-testing.md)), while the shared build jobs keep using Rocky.

**Windows in a VM** — `bazel test --config=qemu //packages/mk-oracle:mk-oracle-tests-qemu` runs the cross-compiled lib, component and binary tests inside a real-Windows QEMU VM (`agents/wnx/test-vm`), against the local Docker database by default: start `tests/files/docker/run-db.sh -v 23` and run the test, with nothing else to set (the endpoint is in `tests/files/docker/endpoint`).
For another database, write its endpoint to a file, not under `/tmp`, which the sandbox hides, and export the file's absolute path as `CI_ORA2_DB_TEST_FILE` (and `CI_ORA1_DB_TEST_FILE` for the optional second endpoint).
Bazel passes on only those paths, never an endpoint, whose password would go into the action and the caches.
On the CI cluster's Buildbarn (`--config=qemu-remote`) the worker sets `CI_ORA2_DB_TEST_FILE` to a file of its own, the CI database; a path from your machine does not exist there, so leave it unset for remote runs.
A `localhost` endpoint is rewritten to the host as the guest sees it.
Tests that would pass without testing anything are skipped by name (`qemu-skipped-tests.txt`).
The tier is `manual`, never cached (`external`: Bazel tracks neither the database nor the files) and needs `/dev/kvm`; no CI job runs it yet.

To exercise the host-local code paths on Windows (local `sysdba`/bequeath connections, registry discovery), see [`docs/windows-local-testing.md`](docs/windows-local-testing.md).

## Maintenance

The documents under `docs/` are the maintained overview of the Oracle test
infrastructure (CMK-36530, linked from epic
[CMK-33846](https://jira.lan.tribe29.com/browse/CMK-33846)). They only stay
useful if they stay current:

- Changing the CI wiring (Jenkins groovy under `buildscripts/scripts/`,
  `stages.yml`, the `run*` scripts here) → update
  [`docs/ci-jobs.md`](docs/ci-jobs.md) in the same change.
- Adding, retiring, or re-provisioning a test system (VMs, Docker images,
  build nodes) → update [`docs/test-systems.md`](docs/test-systems.md).
- Open questions are marked as `TODO` comments inside the documents — resolve
  them when the information becomes available rather than letting them age.
