# CMK VS Code Extension — AI Agent Instructions

## Quick Reference

- **Language**: TypeScript, bundled via esbuild into a single CommonJS file
- **Entry point**: `src/extension.ts` → compiled to `out/extension.js`
- **UI**: Sidebar sections are webviews rendered by per-section modules in `src/sidebar/`
- **Config-driven**: JSON files in `config/` define commands, extensions, settings, snippets, templates
- **Config loading**: Workspace-first (`<workspace>/.ide/vscode/config/`), falls back to bundled VSIX copy
- **Dependencies**: `typescript`, `esbuild` (dev only); zero runtime npm dependencies

## Build & Install

After **every** code change, rebuild and reinstall the VSIX:

1. **Build the VSIX** via Bazel, then **install** into the active VS Code profile.
   The profile must be passed via `--profile` so the extension is installed into the correct
   profile (not the default one). Resolve it from VS Code's `storage.json`:

```sh
# Build the VSIX via Bazel
bazel build //.ide/vscode:vsix

# Resolve the VS Code profile for this workspace.
# Try the cwd folder URI first; if not associated, walk parents for a
# *.code-workspace file (workspaces opened that way are keyed by the workspace
# file URI in profileAssociations, not by the folder URI).
PROFILE=$(python3 -c "
import json, os
storage = os.path.expanduser('~/.config/Code/User/globalStorage/storage.json')
with open(storage) as f: d = json.load(f)
assoc = d.get('profileAssociations', {}).get('workspaces', {})
profiles = {p['location']: p['name'] for p in d.get('userDataProfiles', [])}

cwd = os.path.realpath('.')
candidates = ['file://' + cwd]
for parent in [cwd, os.path.dirname(cwd), os.path.expanduser('~')]:
    if not os.path.isdir(parent):
        continue
    for f in sorted(os.listdir(parent)):
        if f.endswith('.code-workspace'):
            candidates.append('file://' + os.path.join(parent, f))

pid = '__default__profile__'
for k in candidates:
    if k in assoc:
        pid = assoc[k]
        break
print('Default' if pid == '__default__profile__' else profiles.get(pid, 'Default'))
")

# Install into the resolved profile
code --profile "$PROFILE" --install-extension bazel-bin/.ide/vscode/cmk-vscode.vsix --force
```

The user must reload VS Code (`Ctrl+Shift+P` → "Developer: Reload Window") to pick up changes.
Always run both steps together. Never skip the install step.

## Architecture

### Build Toolchain

- **TypeScript** (`tsconfig.json`): Target ES2022, strict mode, type-check only (`noEmit`)
- **esbuild** (`esbuild.js`): Bundles `src/extension.ts` → `out/extension.js`, CSS imported as text via `loader: { '.css': 'text' }`, `vscode` marked external
- **Bazel** (`BUILD`): `js_run_binary` runs `esbuild.js` (bundles to `out/extension.js`), then `vsce_bin.vsce` packages a staged copy into `cmk-vscode.vsix`. Deps come from the root pnpm workspace; no `npm ci` at build time.
- **CSS type declarations**: `src/css.d.ts` allows `import css from './style.css'` as string

### Entry Point (`src/extension.ts`)

`activate(context)` registers:

1. **Always-on**: status bar logo, dashboard, build status bar, templates, build commands, IDE pickers, Gerrit push, OMD, cmk-dev-site (create site + update check)
2. **Family-gated**: Python, Frontend, Rust — each wrapped in `profileManager.register()` with disable-settings
3. **Version check**: Compares installed vs workspace version, prompts "Rebuild & Install" on mismatch
4. **First-run wizard**: Detects missing workspace settings and offers to open the dashboard
5. **Profile detector**: Monitors file activity and suggests enabling/disabling profiles

### Config Loading (`src/core/config.ts`)

`loadConfig(name)` uses a two-tier lookup:

1. **Workspace config** (branch-aware): `<workspace>/.ide/vscode/config/<name>.json`
2. **Bundled fallback**: `<installed-extension>/config/<name>.json`

This means switching branches updates configs without rebuilding the VSIX.

### Sidebar (`src/sidebar.ts` + `src/sidebar/`)

The sidebar has one activity bar container (`cmk-dashboard`) with multiple webview sections.
Each section is a `SectionViewProvider` instance registered via `vscode.window.registerWebviewViewProvider()`.

**Sections** (defined in `SECTIONS` array, in display order): `overview` (Cockpit), `environment`, `omd`, `playbooks` (CMK Playbooks), `ideHealth`, `profiles`, `activity`. The `cmk.dashboard.badge` Issues tree view sits between Profiles and Activity, registered separately because it's a `TreeDataProvider` rather than a webview.

The **Cockpit** (`overview`) is the curated dashboard — three to four collapsible domain rows (Builds, Settings, Health, Git) derived from `getDomainSummary` in `src/sidebar/overview/domainSummary.ts`. Each row knows its severity, badge text, primary action, "open section" target, and a list of per-item drill-down rows. OMD is intentionally **not** in the cockpit — it owns its own dedicated section below. The Getting Started onboarding wizard also lives in the Cockpit (renders at the top when not all-done and not dismissed).

**Severity tiers**: `Severity = 'ok' | 'info' | 'warning' | 'critical'`. `info` renders in blue (`--cmk-blue` / `--cmk-blue-dim`) and represents user-dismissed items — they stay visible in the cockpit with a `Restore` action, but don't auto-expand the row, don't render a row-level action button, and are excluded from the activity-bar badge count. `SEV_RANK = { ok: 0, info: 1, warning: 2, critical: 3 }`. Rollups should use `maxSev` / `reduce` rather than `some(critical) ? critical : 'warning'` so `info` propagates correctly.

**Dismiss / restore**: per-item buttons. A `DomainItem.dismissCommand` (+ optional `dismissTitle`) renders an X icon next to the row action. Dismiss writes a cmk setting at the appropriate scope; on the next refresh the same item re-emerges with `severity: 'info'`, `actionLabel: 'Restore'`, and `command: <restore command>`. Commands currently wired this way:

- Pre-commit hook bypassed — `cmk.cockpit.git.dismissPreCommit` ↔ `cmk.cockpit.git.restorePreCommitWarning`; setting `cmk.cockpit.git.ignorePreCommit` (folder scope).
- Jemalloc recommendation — `cmk.cockpit.jemalloc.dismissRecommendation` ↔ `cmk.cockpit.jemalloc.restoreRecommendation`; setting `cmk.cockpit.jemalloc.ignoreRecommendation` (user scope). The legacy workspaceState key `cmk.mypy.allocator.recommendationDismissed` is OR'd on read for backward compatibility and cleared on restore.
- Mypy dismissed prompts — the chip itself is an info item; its X runs `cmk.mypy.clearDismissedPrompts`, which clears the in-memory set rather than writing a setting.

**Health-row chips not covered by dismiss/restore:**

- **dmypy daemon stale** — `dmypyHealth.stale` flags when `.vscode/.mypy.ini` mtime > `.dmypy.json` mtime (plus 2 s skew). Action `cmk.mypy.restartDmypy` calls `killAllDmypyDaemons()`; the daemon respawns on the next type check. Gated on `mypyTargets.pythonProfileActive`.
- **Bazel disk cache over threshold** — `bazelCache.overThreshold` compares `du -sb` of the cache path (read from `--disk_cache` in `.bazelrc`) against `cmk.bazel.cacheSizeWarnGiB` (default 50, `application` scope because the cache is machine-wide). Stale-while-revalidate with a 5-minute TTL. Action `cmk.bazel.cleanDiskCache` `rm -rf`s the cache after a modal confirm.

**Git pre-commit info chip:** `gitState.preCommitMissing` (both `.git/hooks/pre-commit` and the cmk-disabled stash absent) is **info** (not warning) — it's a discoverability nudge for fresh clones, not an active problem. Action `cmk.installPreCommit` runs `pre-commit install` via `runCommand`. Distinct from `preCommitSkipping` (warning).

The IDE Health jemalloc dismiss button and the cockpit dismiss-X share `dismissAllocatorRecommendation()` so a single click suppresses the recommendation everywhere.

The **Activity** section renders the last 50 events from a 200-entry ring buffer fed by every `log()` / `warn()` / `error()` call in `core/log.ts`. Categories are regex-derived from message prefix. The section auto-refreshes via a callback registered with `setActivityRefreshCallback`.

The Cockpit re-renders fast: a 5-second interval calls a lightweight `refreshOverview()` that re-renders only the overview provider without rebuilding `_stateCache`. Configuration changes are debounced at 100 ms so settings edits land in the cockpit within ~150 ms.

Each section lives in its own folder under `src/sidebar/` with an `index.ts` (render + message handling + data helpers) and a `style.css`. Shared utilities live in `src/sidebar/html.ts` (esc, getNonce, wrap, renderLoading) and `src/sidebar/base.css`.

**Rendering flow**:

1. `refreshStateCache()` in `sidebar.ts` gathers all data into `_stateCache`
2. Each section's `render(state, codiconUri, cspSource)` returns full HTML
3. `wrap(nonce, css, body, codiconUri)` in `html.ts` assembles the HTML document with CSP, base styles, and codicon font
4. Section-specific CSS is imported as text strings at build time (esbuild `.css` loader)

**Message handling**: Each section exports `handleMessage(msg, ctx)` returning `true` if handled. The orchestrator delegates to each section in sequence.

**State cache** is shared across all sections and refreshed on:

- Section becoming visible
- Manual refresh (refresh icon per section)
- Post-action refresh (after build commands, profile toggles, OMD actions)
- 30-second auto-refresh (OMD)

### Modules (`src/`)

Orientation map; each directory's own contents are the ground truth for what currently exists.

- `sidebar.ts`, `sidebar/` — sidebar orchestrator (state cache, providers, message dispatch) and one folder per section. `sidebar/overview/domainSummary.ts` is the shared aggregator used by both the Cockpit and the Issues view. Shared HTML helpers are in `sidebar/html.ts`, shared CSS in `sidebar/base.css`, shared types in `sidebar/types.ts`.
- `core/` — config loading (workspace-first), shell/task helpers (`shell.ts`, `tasks.ts`), logging (`log.ts`), version parsing and the "Rebuild & Install" check.
- `profiles/` — language profile lifecycle and auto-detection; `profiles/python/` holds the mypy/dmypy, interpreter, jemalloc and snippet helpers.
- `testing/` — Bazel-based Python test runner and its VS Code test controller.
- `build/` — build target staleness, Bazel disk-cache size, settings mismatch detection.
- `omd/` — OMD site discovery and actions, socket proxy, mock auth, cmk-dev-site tooling.
- `scm/` — git helpers, pre-commit toggle, Gerrit push, sandbox branches, `gitState.ts` (stale-while-revalidate git state; also registers `cmk.installPreCommit` and `cmk.fixQaTestDataSubmodule`).
- `setup/` — IDE family picker and file templates.
- `whatsNew.ts` — "What's New" markdown preview on version upgrade (reads `changelog/v*.md`).
- `benchmark/` — startup benchmark and its chart view.
- `doctor.ts` — environment diagnostics.

### Configuration (`config/`)

| File               | Purpose                                                                                      |
| ------------------ | -------------------------------------------------------------------------------------------- |
| `commands.json`    | Build commands (name, shell cmd, required profile, post-actions, `force`, `openBrowser` URL) |
| `extensions.json`  | Extension families (IDs, required flag, disable-settings)                                    |
| `settings.json`    | Expected settings per family at folder/workspace/user scope                                  |
| `snippets.json`    | Code snippets                                                                                |
| `templates.json`   | File templates with placeholder substitution                                                 |
| `checkmk.dict.txt` | cSpell dictionary                                                                            |

## UI Conventions

### Icons

Use **VS Code codicons** exclusively. Never use emoji or Unicode symbol entities for icon buttons.

The codicon font (`icons/codicon.ttf`) is loaded in webviews via `@font-face` in `wrap()` (`src/sidebar/html.ts`).
The `codiconUri` is resolved per-provider using `webview.asWebviewUri()` and passed through
each section's `render()` → `wrap()`. Only sections that use codicons need to pass it to `wrap()`.

Usage in HTML:

```html
<span class="codicon codicon-terminal"></span>
```

Available codicon classes (add more in `wrap()` as needed):

- `codicon-terminal` — console/terminal
- `codicon-link-external` — open in browser
- `codicon-trash` — delete
- `codicon-copy` — copy to clipboard
- `codicon-refresh` — rebuild/refresh
- `codicon-chevron-right` — accordion chevron (rotates 90° when open)
- `codicon-wrench` — apply/fix single setting
- `codicon-play` — start (OMD site)
- `codicon-stop-circle` — stop (OMD site)

Browse all icons: https://microsoft.github.io/vscode-codicons/dist/codicon.html
To add a new icon, find its character code in `icons/codicon.ttf` or the codicon CSS, then add a
`.codicon-<name>::before { content: "\\xxxx"; }` rule in the `codiconCss` block inside `wrap()` in `src/sidebar/html.ts`.

### Icon Buttons

Icon buttons use the `.btn-icon` class. They are:

- **Icon only** — no text label, use `title` attribute for tooltip
- **Transparent background** — only shows background on hover
- Contain a single `<span class="codicon codicon-xxx"></span>`

```html
<button class="btn btn-small btn-icon" data-action="my-action" title="My tooltip">
  <span class="codicon codicon-terminal"></span>
</button>
```

For destructive actions, add `.btn-danger` which turns the hover background red.

### Accordion Sections

Collapsible sections (extensions, OMD sites) use the pattern:

- Container: `.ext-family` or `.omd-site` — toggled via `.open` class
- Header: `data-action="toggle-accordion"` — click handler toggles `.open` on closest container
- Chevron: `.ext-chevron.codicon.codicon-chevron-right` rotates 90° when open
- Body: hidden via `max-height: 0`, revealed via `max-height: Npx` when `.open`

### Adding a New Sidebar Section

1. Create `src/sidebar/mySection/index.ts` exporting `render(state, codiconUri, cspSource)` and `handleMessage(msg, ctx)`
2. Create `src/sidebar/mySection/style.css` with section-specific styles
3. Import the section module in `sidebar.ts` and add to `sectionModules` and `SECTIONS`
4. Add view in `package.json` under `views.cmk-dashboard`
5. Add refresh command in `package.json` (`cmk.dashboard.refresh.mySection`)
6. Add menu entry in `package.json` under `menus.view/title`
7. If it needs data, add to `refreshStateCache()` in `sidebar.ts`

### Adding a New Webview Action

1. Add `data-action="my-action"` and any `data-*` attributes to the HTML element
2. Add `case 'my-action':` in the client-side click handler (inside `wrap()` in `src/sidebar/html.ts`)
3. Post a message: `vscode.postMessage({ type: 'myAction', ... })`
4. Add `case 'myAction':` in the section's `handleMessage()` in `src/sidebar/<section>/index.ts`

### Adding a New Command

1. Register in `package.json` under `commands` and optionally `commandPalette` with `when` clause
2. Register handler via `vscode.commands.registerCommand()` in the relevant module
3. Push to `context.subscriptions`

## OMD Integration (`src/omd/omd.ts`)

OMD commands require `sudo`. Due to `tty_tickets`, sudo credentials cached in a terminal
are not visible to Node.js `execSync`. The workaround:

1. **Auth command** (`cmk.omdAuth`): Opens a terminal running `sudo -v`, then dumps
   `omd status --bare <site>` output to files in `cmk-omd-status-<uid>/` in
   `$XDG_RUNTIME_DIR`, if that is the user's own and private, or else in the temp
   directory. Root opens no file there or in the other `cmk-omd-*-<uid>/` directories:
   only commands like `omd` and `find` run under `sudo`, and the user's shell writes
   their output, into directories that `ensurePrivateDir()` (`src/omd/privateDir.ts`)
   has found to be the user's own and closed to others.
2. **Sudo keepalive**: After successful auth, a background interval runs `sudo -n -v`
   every 4 minutes for up to 1 hour, also refreshing the status files.
3. **`getOmdStatus()`**: Reads cached status files (valid for 10 min), falls back to
   `sudo -n` (non-interactive, 1s timeout to avoid blocking).
4. **Service actions** (start/stop/restart): Run via `tasks.ts` `runCommand()` in a
   visible terminal. Each action appends a status dump so the cache is updated immediately.
5. **Force refresh**: The OMD section refresh button calls `forceRefreshOmdStatusFiles()`,
   which tries `sudo -n` first, then falls back to a terminal task if `tty_tickets` blocks it.

Site discovery reads `/omd/sites/` directory + `site.conf` files — no sudo needed.

### OMD Site Header Buttons

Each site header shows conditional icon buttons:

- **Play/Stop** — starts or stops the site (hidden when status is unknown/needs auth)
- **Terminal** — opens a `sudo omd su <site>` console
- **Browser** — opens `http://localhost:<port>/<site>/` (only if port is configured)
- **Book** — `cmk.cmkUp.enroll`: writes a cmk-up playbook that rebuilds the site (only while running)
- **Trash** — deletes the site (with confirmation modal)

### OMD Socket Proxy (`src/omd/proxy.ts`)

Exposes OMD Unix sockets as TCP ports on localhost via `socat`. This allows external
tools to connect to site services (livestatus, Redis, mkeventd, rrdcached) without sudo.

**Known sockets** are defined in `KNOWN_SOCKETS` with default TCP ports in `DEFAULT_PORTS`.
The `cmk.omdProxy` command opens a QuickPick to select site + service, then spawns a
background `socat` process. Active proxies are tracked in the `activeProxies` field of
`StateCache` and displayed in the OMD sidebar section.

Proxy processes are cleaned up on extension deactivation via `registerProxyCleanup()`.

### Mock Auth Server (`src/omd/mockAuth.ts`)

Cloud (`cce`/`cloud`) and legacy SaaS (`cse`) sites authenticate against the fake
OIDC provider shipped with `cmk-dev-site` as `cmk-dev-site-mock-auth`. It binds
`127.0.0.1:8089` and answers `/healthz`; `cmk-dev-install-site` refuses to create
a cloud site while that port is free.

- `isMockAuthRunning()` — one-shot `probeHttp()` against `/healthz`.
- `startMockAuth()` — `runCommand()` in a dedicated terminal (uvicorn runs in the
  foreground and calls `sudo` to write `/etc/cse`, so it needs a visible TTY),
  then `waitForHttp()` for up to 60 s.
- `ensureMockAuthRunning()` — the idempotent entry point; also called from
  `createSite()` when the picked edition is `cloud`.
- `registerMockAuth(context, sites)` fires the auto-start once per session when a
  cloud/SaaS site exists, `cmk.omd.autoStartMockAuth` is on, and the port is
  silent. It takes the sites as a parameter rather than calling `detectOmdSites()`
  itself so `omd.ts` → `mockAuth.ts` stays the only runtime import direction.

### cmk-up Playbooks (`src/omd/cmkUp.ts`, `src/omd/cmkUpWizard.ts`)

`CmkUp` (singleton `cmkUp`, registered from `extension.ts`) finds playbooks — YAML files whose first line is a shebang naming `cmk-up` — in the workspace (`findFiles`), in `cmk.cmkUp.playbookDirectories`, and among the wheel's shipped examples (listed by the interpreter in the installed `cmk-up`'s shebang, or `uvx … python`). Every cmk-up call runs the `cmk-up` found on the extended PATH (`command -v`, looked up again on each scan, so an install takes effect on the next scan) and falls back to `uvx cmk-up@latest` when there is none (`CmkUp.installedCommand()`, `CmkUp.interpreter()`). The scan is stale-while-revalidate (`snapshot()` / `rescan()`, `scanned()` is false until the first one finished; the section shows "Scanning for playbooks…" until then) and covers only the workspace and the folders; the shipped examples are listed once, lazily, the first time `snapshot()` or `playbooks()` asks for them (retried while the listing comes back empty), so uvx never delays the workspace results; the found file paths go into the context key `cmk.cmkUp.playbookFiles`, which gates the editor-title and explorer menu entries via `resourcePath in …`.

`PlaybookRunWizard` is the `cmk.cmkUp.run` QuickPick flow: playbook → phases (`--list-phases`, skipped for one phase) → options. The run goes through `runInteractiveInKeepaliveTerminal()` in `sudoBridge.ts`: the command is typed into the keepalive terminal **unwrapped** (as the user, in the foreground, inheriting the sudo ticket) and chained onto the bridge queue, so bridge commands wait instead of being typed into cmk-up's TUI. The `playbooks` section renders `cmkUp.snapshot()` and `cmkUp.directories()` (state fields `playbooks` and `playbookDirectories`; the first directory, default `~/.local/share/cmk-up/playbooks`, is the local folder new playbooks go to and is created on demand; one search field covers local and shipped playbooks, refreshed by `refreshPlaybooks()` in `sidebar.ts`); its buttons call `cmkUp.startRun(target, preset)`, and `cmk.cmkUp.init` writes `--init` into a save-dialog path. `cmk.cmkUp.enroll` (OMD site book button) runs `--enroll FILE --only-site SITE` through the keepalive terminal too (reading global settings needs sudo). Each scan also asks `PipxUpdateCheck.available()` whether `cmk-up` is installed with pipx or `uv tool` (`cmkUp.installed()`, state field `cwzInstalled`; `null` until the first scan and when pipx is not on PATH); when pipx is there but neither lists it, the section shows an Install banner (`cmk.cmkUp.install`, which calls `PipxUpdateCheck.install()`: `pipx install --python python3.14 cmk-up`, since cmk-up needs Python 3.14 and pipx defaults to the system one, plus `--force` while pipx lists `cmk-werk-zeug`, whose `cmk-up` and `cmk-setup` links pipx would keep otherwise; its other commands stay). A playbook found both in the workspace and in a configured folder counts as a workspace playbook. There is deliberately no `--rm` action: cmk-up's `--rm` wipes every site on the machine.

### cmk-dev-site Integration (`src/omd/devSiteTools.ts`)

- **Create Site** (`cmk.omdCreateSite`): Available when `cmk-dev-site` is on PATH. The `+` button in the OMD section title bar triggers site creation.
- **Update check**: On activation, `PipxUpdateCheck` (`src/core/pipxUpdate.ts`) compares the pipx-installed `cmk-dev-site` with PyPI (once per 24h) and prompts to upgrade (`sudo pipx upgrade --global` for a global install). `CmkUp` runs the same check for `cmk-up`. Installing goes through `PipxUpdateCheck.install()` as well (`devSitePackage` for `cmk.installDevSite`), so both packages share one code path.
- **Context key**: `cmk.devSiteInstalled` controls visibility of the create-site button.

## Documentation

- **Keep `README.md` in sync** with the current state of the extension. When adding or removing features, update the README accordingly.
- Keep the README clean — no AI-specific notes, no implementation details. It is user-facing.
- Put AI-relevant architecture notes and conventions in this `CLAUDE.md` file.
- Do not add inline JSDoc or code comments unless the logic is genuinely non-obvious.

### Confluence sync

The file `.ide/vscode/ci_parity.md` (VSCode & Bazel: Local vs CI Parity) is mirrored to Confluence at:

- **Space**: DEV (Developer Documentation > IDE > VSCode)
- **Page ID**: 207980807
- **URL**: <https://checkmk-int.atlassian.net/wiki/spaces/DEV/pages/207980807>

When `.ide/vscode/ci_parity.md` changes, update the Confluence page by running:

```sh
CONFLUENCE_EMAIL=<email> CONFLUENCE_TOKEN=<token> \
  python .ide/vscode/scripts/update_confluence_vscode_page.py
```

The token is an Atlassian API token
(<https://id.atlassian.com/manage-profile/security/api-tokens>).
Use `--dry-run` to preview the generated XHTML without making API calls.

## Settings Dashboard

The settings section groups mismatched settings by plugin family in collapsible accordion sections
(reusing the `.ext-family` accordion pattern). Each family group contains:

- **Apply {Family}** button — applies all mismatches for that family (`applyFamilyMismatches` message, filtered by `family` display name)
- **Wrench icon** — applies a single setting via `writeMismatchSetting()`
- **Copy icon** — copies the full JSON key+value to clipboard (e.g. `{"key": value}`)

Settings are written using section-scoped `getConfiguration(section).update(leaf, ...)` with
`ConfigurationTarget.Workspace` to handle settings owned by inactive extensions. A fallback
to full-key `getConfiguration(undefined, wsFolder)` handles edge cases.

### Loading States

Async webview actions (OMD start/stop, settings apply, profile toggle) show a per-button
loading spinner: the clicked button is disabled and its icon replaced with a spinning ↻.
The spinner is applied client-side in the `<script>` block of `wrap()` for actions listed
in the `ASYNC_ACTIONS` set. When the host calls `refreshAll()`, the section HTML is replaced,
clearing the spinner. `showSectionLoading()` is reserved for destructive or full-section ops.

## Key Patterns

- **`safeExecAsync(cmd, opts)` / `shellExecAsync(cmd, opts)`** (`core/shell.ts`): Awaitable subprocess helpers. Return trimmed stdout, or empty string on failure / timeout. **Always prefer these over the sync variants.**
- **`safeExec` / `shellExec`** (`core/shell.ts`): Sync `execSync` wrappers. Legacy — do not introduce new call sites. Each one blocks the extension host's event loop (which is shared with `vscode.git` and every other extension) for the duration of the subprocess. See "No new blocking sync calls" below.
- **`runCommand(name, cmd, options)`**: Creates a VS Code `ShellExecution` task shown in the terminal panel and returns `vscode.tasks.executeTask`'s Thenable, or `undefined` without a workspace folder
- **`waitForTask(started, timeoutMs = 600000)`**: Resolves with the exit code when the task finishes, or `undefined` if it didn't start, had no process or outlived the timeout. It only logs why a task didn't start, so the caller reports the failure. Hand it `runCommand`'s result right away, so that waiting starts with the task; pass `null` for tasks that can run longer than 10 minutes
- **`refreshAll()`**: Refreshes state cache + all section providers. Exported from `sidebar.ts` and passed to `registerOmd()` as callback.
- **Context keys**: Set via `vscode.commands.executeCommand('setContext', key, value)` to control `when` clauses in `package.json`
- **CSP**: Webviews use nonce-based Content-Security-Policy. All inline styles and scripts must carry the nonce. External resources require explicit CSP directives (e.g. `font-src` for codicons). CSS is imported as text at build time and injected into the `<style>` tag with nonce.

### No new blocking sync calls

Never introduce `execSync`, `safeExec`, `shellExec`, or any other synchronous
subprocess call. The extension host is single-threaded and shared with
`vscode.git` (and every other extension), so even a 100 ms sync exec stalls
the SCM view, the file explorer, and Pylance startup.

When a getter is on the sidebar refresh path (anything reachable from
`refreshStateCache()` or section `render()`):

- **Always** use `safeExecAsync` / `shellExecAsync` / `gitAsync`.
- For hot-path values needed synchronously during render, use the
  **stale-while-revalidate** pattern: keep the last value in a module-level
  cache, return it (or an empty placeholder on first call) synchronously,
  and kick off an async refresh whose completion calls a stored
  `onRefresh` callback (set via a `setXxxRefreshCallback(cb)` exporter
  wired up in `sidebar.ts`). Existing examples:
  `sidebar/environment/index.ts`, `omd/devSiteTools.ts`, `omd/omd.ts`
  (`getOmdStatus` + `setOmdStatusRefreshCallback`),
  `profiles/python/jemallocAllocator.ts`.

`fs.*Sync` is fine for local file reads / stats — those return in
microseconds. Subprocess invocations are the only thing to avoid.

## Commits

Bump the patch version in `package.json` with every commit.

After bumping the version (and after each `git commit --amend` that changes the
version-bump commit), run:

```sh
bazel run //.ide/vscode:generate_changelog
git add .ide/vscode/changelog/v<new-version>.md
git commit --amend --no-edit
```

This writes/refreshes `.ide/vscode/changelog/v<new-version>.md` from the commit
message. The `tests/changelog.test.ts` vitest enforces this — it fails if no
changelog file exists for the current `package.json` version. The bundled
changelog files drive the in-extension "What's New" markdown preview shown to
users on version upgrade (see `src/whatsNew.ts`).

Use conventional commit format with `(vscode)` scope. First line must be **≤ 50 chars**.
After a blank line come the new extension version and the Jira ticket ID, if there is one,
each on a line of its own, then the body and, with a ticket, the `Jira-Ref:` trailer, each after
a blank line. Without the first blank line, git takes all three lines for the subject.

```text
<type>(vscode): <short summary>

v<extension-version>
<JIRA-TICKET-ID>

<optional detailed description>

Jira-Ref: <JIRA-TICKET-ID>
```

**Types**: `feat`, `fix`, `refactor`, `style`, `test`, `docs`, `chore`, `perf`

Example:

```text
feat(vscode): add per-button spinner

v0.1.43
CMK-33200

Replace whole-section loading with per-button spinners
for async actions like OMD start/stop and settings apply.

Jira-Ref: CMK-33200
```
