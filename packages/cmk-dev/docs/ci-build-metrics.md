# ci-build-metrics

Pulls finished Jenkins builds, digests the failed ones against a list of known error patterns,
and pushes the result into a local PostgreSQL. Sheriff tooling, built for one user, and it shows.

## What you need

- VPN, Jenkins at `https://ci.lan.tribe29.com`, an API token. See
  [credentials.md](credentials.md) (`--jenkins-username-var`, `--jenkins-api-token-var`,
  `--store-credentials`).
- For `export`: a local PostgreSQL with exactly this: user `ci_user`, password `ci_pw`, database
  `ci_build_metrics_db`, port 5432. The DSN is hardcoded.

      sudo apt install postgresql
      sudo -u postgres psql -c "CREATE USER ci_user WITH PASSWORD 'ci_pw';"
      sudo -u postgres psql -c "CREATE DATABASE ci_build_metrics_db OWNER ci_user;"

- For `spreadsheet`: `odfpy`. Not a declared dependency, install it yourself.
- A `known_issues.yaml`. The default location is the repo root, which is git-ignored. Without it
  every failure is "unidentified".

## Usage

    ci-build-metrics [global options] CMD [cmd options]

`--help` calls the tool `ci-metrics`.

### Pipeline

- `fetch` (`f`) - walk the whole job tree, store info, stages and (for non-SUCCESS builds) the
  log of each finished build under `~/.cache/ci_metrics/builds/<job>/<nr>/`, gzipped. Newest
  first, stops per job at the first build older than `--date-from`. Skips builds already on disk.
- `create-digests` (`d`) `[BUILD ...]` - write `digest.json` next to each build: matched known
  issues, causes, upstream/downstream. Parallel with `--max-processes`. BUILD is a path relative
  to the builds dir or an absolute `build_info.json*`.
- `index` - write `~/.cache/ci_metrics/index.json` from the digests. `report` reads only this.
- `fuse` - infer upstream builds across digests and rewrite them.
- `export` (`e`) - drop and recreate `finished_builds`, `known_issues`, `regex_matchings` in
  PostgreSQL, then fill them. Exits 1 if the round trip doesn't match.
- `update` - fetch, create-digests, index, fuse, export. Its help text says three steps. It runs
  five.

### Looking at things

- `info` (`i`) BUILD [...] - one build. Build IDs or Jenkins URLs.
- `report` - failed builds in a date range, grouped by issue. Writes `--report-file`
  (`report.json`). Options: `--result` (default `~success`, comma list, `~` negates),
  `--match-count 0|1|>|>=`, `--sort-by result|timestamp|match_count`, `--regex-filter`,
  `--print-totals-only`. Exits 1 if any failure matched no known issue.
- `spreadsheet` - turn `--report-file` into `--failed-builds-file` (`failed-builds.ods`).
- `issue-figures` - how often each regex matched. `--regex-filter`, `--markdown` for links.

### Common command options

- `--date-from`, `--date-to` - unix timestamp, ISO date, or an age like `2d`, `3h`. Empty means
  no limit.
- `--include REGEX`, `--exclude REGEX` - on job names. Default exclude:
  `^(Testing/|qa-kpis/|docs.checkmk.com/|cma/|docs/)`.
- `--rebuild`, `--refresh` - create-digests only: ignore an existing digest / redo complete ones.
- `-v`, `--markdown`.

`info` has none of these.

### Global options (before CMD)

`--jenkins-url`, `--timeout` (120 s), `--base-dir` (`~/.cache/ci_metrics`), `--builds-dir`,
`--max-processes` (10), `--max-results` (create-digests only), `--known-issues-file`,
`--report-file`, `--failed-builds-file`, `-l/--log-level`, `--log-file` (no-op).

## known_issues.yaml

A list. Each entry has a `regex`, optionally a `category` (`Timeout`, `Error`, `Load`, `Code`,
`CI`, `Bazel`, `Network IO`, `Flaky Test`), a ticket and details. Regexes are matched against the
build log.

    - regex: 'ImportError while loading conftest'
      category: "Code"

## Gotchas

- `--date-from` defaults to last Saturday for `fetch`, `report` and `issue-figures`. For
  `create-digests` it means all builds. `update` ignores whatever you pass.
- `fetch` ignores `--include`/`--exclude`. It always walks everything.
- `--builds-dir` doesn't follow `--base-dir`. Set both if you move things.
- `report` is only as fresh as the last `index`.
- `export` wipes the three tables every time.
- A missing `--known-issues-file` silently means an empty list, e.g. in a pip install.
- The spreadsheet sheet name comes out as `KW<function ...>`. Cosmetic.
- `--log-file` is ignored.
