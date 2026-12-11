# cmk-components

Asks Gerrit's `code-owners` plugin who owns what in `check_mk`. Interactive TUI by default,
subcommands for scripting.

## What you need

- VPN. Gerrit at `https://review.lan.tribe29.com`.
- Gerrit HTTP credentials, see [credentials.md](credentials.md).
- No checkout. Everything comes from the Gerrit REST API.

## Usage

    cmk-components [global options] [CMD [cmd options] ...]

No `CMD` starts the TUI.

### Commands

- `tui` - the interactive browser (default). `ctrl+x` quits, `u` reloads from Gerrit. The input
  box tab-completes paths and component IDs.
- `list` / `ls` - all component IDs.
- `info [COMPONENT ...]` - everything known about a component: name, type, tier, lead, members,
  product managers, code locations. No argument means all of them.
- `members [COMPONENT ...]` - lead plus members. JSON gives `{id: [lead, member, ...]}`.
- `paths COMPONENT [...]` - code locations of a component.
- `owners PATH [...]` - who owns a path. The path must exist in the remote tree.
- `component PATH [...]` - which components a path belongs to. Same path rule. JSON gives
  `{path: [id, ...]}`, empty if unowned.
- `config-files` - all `OWNERS` files in the repo.
- `my-responsibilities` / `me` - components and paths of the logged-in user. Rich output only.
- `validate-config` - runs Gerrit's own config check, then compares the local resolver with the
  plugin for every path. Exits 1 on the first mismatch. Always bypasses the cache.
- `check-plausibility [PATH ...]` - per directory: files, modified files, commits, owners, and
  how many recent committers are owners. "Recent" is the last 60 days of the Gerrit commit log,
  not `git blame`. With paths it also prints the names.

### Per-command options

- `--mode rich|json` - `rich` in a terminal, `json` when piped. Not on `tui`, `validate-config`,
  `check-plausibility`. `me` ignores it.
- `-v` - does nothing.

### Global options (before CMD)

- `--gerrit-url` (default `https://review.lan.tribe29.com`), `--project-name` (`check_mk`),
  `--branch` (`master`).
- `--gerrit-username-var`, `--gerrit-api-token-var`, `--store-credentials VALUE` - see
  [credentials.md](credentials.md).
- `--cache-mode auto|always|never` - see below.
- `-l/--log-level ALL_DEBUG|DEBUG|INFO|WARN|ERROR|CRITICAL`, `--log-file` (no-op).
- `--vcr-cache-file FILE` - record/replay HTTP via vcrpy. Debugging only.

Shell completion via argcomplete: `eval "$(register-python-argcomplete cmk-components)"`.

## Cache

One file per project and branch in `~/.cache/cwz/gerrit-repo-files/`, holding the files
read from Gerrit. They are parsed on every run.

- `auto` (default): fetches the remote branch tip, uses the cache if its commit matches.
- `always`: uses the cache no matter what. Fast, possibly stale.
- `never`: refetches everything.

The cache is rewritten every time the tool exits.

## Gotchas

- One cache file for all projects and branches. `--cache-mode always` with another `--branch`
  serves you the other branch's data.
- `update-gerrit-changes` wipes this cache on every run (shared client code). The next
  `cmk-components` call refetches.
- `--store-credentials` wants a value. A bare flag is a parse error.
- `-l WARNING` is rejected. The choice is spelled `WARN`.
- `owners` knows one component per path.
- Hidden debug commands `config`, `check-config` and `stuff` exist and may vanish.
