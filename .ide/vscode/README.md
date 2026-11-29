# CMK Dev Tools for VS Code

VSCode extension for the Checkmk repository — language profiles, build commands, IDE setup, code snippets, file templates, and build status detection.

## Why

Checkmk uses Bazel as its build system. Some packages (`cmk-shared-typing`, `cmk-frontend`) are generated at build time and not available on disk until built. This breaks IDE features like test discovery, import resolution, and type checking. This extension bridges that gap by:

- **Language profiles** — enable/disable Python, UI, and Rust tooling with one click
- Exposing Bazel build commands in the command palette and status bar
- Auto-detecting stale build targets and notifying you
- Automating extension installation and settings configuration per language/domain
- Managing OMD development sites and exposing Unix sockets via TCP proxies
- Providing code snippets and file templates for common Checkmk patterns

## Getting Started

### 1. Install the extension

**Via Bazel** (recommended):

```sh
bazel build //.ide/vscode:vsix
code --install-extension bazel-bin/.ide/vscode/cmk-vscode.vsix --force
```

**Manual** (from source):

```sh
cd .ide/vscode
npx @vscode/vsce package --no-dependencies -o cmk-vscode.vsix
code --install-extension cmk-vscode.vsix --force
```

Reload VS Code after installation (`Ctrl+Shift+P` → "Developer: Reload Window").

### 2. Run IDE Setup

F1 → `CMK ▸ IDE: Setup (Install + Configure)` — select the families matching your work (Python, UI, Rust, C++, etc.). Required families (Bazel, General) are included automatically.

### 3. Build targets

Check the status bar — click the CMK indicator to build any stale targets. At minimum:

- **Python work:** Build venv
- **UI work:** Build shared-typing + Build cmk-frontend
- **C++ work:** Refresh C++ compile_commands.json

### 4. Verify

Open the Checkmk sidebar (activity bar icon) — the **Environment** section shows versions and build status. The **IDE Health** section confirms settings and extensions are correctly configured.

## Platform Support

The extension is built for a Linux development environment — it shells out to `bazel`, `git`, `sudo`, `omd`, and `socat`, and reads paths like `/omd/sites`. It runs natively on Linux and macOS (Linux is the primary target).

**On Windows, use WSL2.** The extension is a workspace extension, so under the [Remote - WSL](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-wsl) extension its host runs _inside_ your WSL2 distro — a real Linux environment — and every feature works there, including OMD site management, the socket proxy, and the Bazel build commands. Plain Windows (without WSL2) is **not** supported.

To set it up correctly:

1. **Clone the Checkmk repo inside the WSL2 filesystem** (e.g. `~/git/checkmk`), not on a Windows drive mount (`/mnt/c/...`). Windows mounts cripple Bazel/Git performance and don't preserve the executable bit on `.git/hooks/pre-commit`.
2. **Open the folder with WSL: Open Folder in WSL…** so the extension activates in the WSL2 extension host.
3. **Install the VSIX into the WSL remote** — run the install command from a WSL2 shell (it targets the remote, not the Windows client).
4. **OMD sites must live inside WSL2** for the OMD Sites section to manage them. VS Code's automatic port forwarding makes the **Browser** button and socket proxies reachable from your Windows browser without extra configuration.

## Features

### 1. Language Profiles

Four status bar buttons (**Py**, **UI**, **Rs**, **C++**) let you enable or disable language tooling per domain. Click a button to toggle the profile. This reduces resource usage by stopping language servers and disabling extension features you don't need.

<img src="docs/profiles-mixed.png" alt="Language profiles with Python and UI enabled, Rust disabled">

| Profile         | What it controls                                                                                 | Disable behavior                                                                          |
| --------------- | ------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------- |
| **Py** (Python) | Pylance language server, mypy daemon, interpreter resolution, Python snippets, Bazel test runner | Sets `python.languageServer: "None"`, `mypy.enabled: false`. Kills running dmypy daemons. |
| **UI**          | ESLint, Stylelint, Prettier, Volar                                                               | Sets `eslint.enable: false`, `stylelint.enable: false`, `prettier.enable: false`          |
| **Rs** (Rust)   | rust-analyzer language server                                                                    | Sets `rust-analyzer.initializeStopped: true`. Sends `rust-analyzer.stopServer` command.   |
| **C++**         | clangd language server (background indexing, clang-tidy, formatting)                             | Sets `clangd.enable: false`.                                                              |

**Status indicators:**

All enabled: <img src="docs/profiles-enabled.png" alt="All profiles enabled"> | All disabled: <img src="docs/profiles-disabled.png" alt="All profiles disabled">

| Icon   | Meaning                                      |
| ------ | -------------------------------------------- |
| `○ Py` | Profile inactive — language tooling disabled |
| `✓ Py` | Profile active and healthy                   |
| `⚠ Py` | Profile active but has stale build targets   |
| `⟳ Py` | Profile switching (loading)                  |

Profiles are persisted in `cmk.activeProfiles` in `.vscode/settings.json` and restored on reload. When a profile is disabled, its disable-settings are written to workspace settings so the corresponding extensions stop their heavy work (language servers, linters, etc.). When re-enabled, those settings are removed so the extensions resume normal operation.

**Default state:** Python and UI are enabled by default on first use. Rust and C++ are disabled by default.

### 2. Profile Detector

The extension monitors which files you edit and suggests enabling or disabling language profiles based on your activity. For example, if you haven't touched a Python file in 30 minutes, it suggests disabling the Python profile to free resources. Conversely, opening a `.py` file while the Python profile is off triggers an enable suggestion.

Configurable via:

- `cmk.profileDetector.enabled` — toggle the detector on/off (default: on)
- `cmk.profileDetector.inactivityMinutes` — inactivity threshold before suggesting disable (default: 30)

### 3. Build Status Detection

The extension monitors build targets and shows their status in the status bar:

- `$(check) CMK` — all targets are up to date
- `$(warning) CMK (2)` — 2 targets need building

**What is monitored:**

| Target             | Stale when                                                                                                                                                                               |
| ------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Python venv        | `.venv/` missing                                                                                                                                                                         |
| shared-typing (TS) | Symlink `node_modules/cmk-shared-typing` missing or broken in a package that calls `link_shared_typing()`, or the `typescript_dir` of a `shared_typing()` call missing from `bazel-bin/` |
| shared-typing (PY) | `cmk/shared_typing` missing from venv site-packages                                                                                                                                      |
| cmk-frontend       | `packages/cmk-frontend/dist` symlink missing or broken                                                                                                                                   |
| node_modules       | `node_modules/` missing or out of sync with `pnpm-lock.yaml`                                                                                                                             |
| mypy config        | `.vscode/.mypy.ini` missing                                                                                                                                                              |

**Auto-refresh triggers:** extension activation, after CMK build tasks complete, source file changes in `packages/cmk-shared-typing/source/`, `packages/cmk-frontend/src/`, the `BUILD` files of `packages/*` and `non-free/packages/*`, the pinned requirements files (`requirements.txt`, `omd/non-free/relay/requirements.txt`), `pnpm-lock.yaml`, and git branch switches (`.git/HEAD`).

Click the status bar item to see stale targets and build commands in a QuickPick. When stale targets exist, a warning banner also appears at the top of the Environment sidebar section with a **Build All Stale** button.

### 4. Build Commands (`CMK ▸ Cmd:`)

Available via the command palette (F1) or by clicking the status bar. Build commands are only visible when the required extension family is installed.

<img src="docs/build-menu.png" alt="Build Commands QuickPick">

| Command                             | Description                                                                                                                                                                                                                                                                                                                                         |
| ----------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Build venv`                        | `bazel run //:create_venv` — creates/updates the Python venv with all dependencies including generated packages.                                                                                                                                                                                                                                    |
| `Build shared-typing`               | Builds TS and PY types from `cmk-shared-typing` and symlinks the output into the `node_modules/` of every package that calls `link_shared_typing()` in its BUILD file. Also builds every other target that generates TypeScript, such as the output of every `shared_typing()` call, which the packages' `tsconfig.json` resolve from `bazel-bin/`. |
| `Build cmk-frontend`                | Builds `cmk-frontend` (webpack) and symlinks `dist/` into the package directory.                                                                                                                                                                                                                                                                    |
| `Build cmk-frontend-vue`            | Builds `cmk-frontend-vue` via Bazel.                                                                                                                                                                                                                                                                                                                |
| `Run UI Component Library`          | Starts the UI Component Library dev server via `//bazel/tools/devserver`.                                                                                                                                                                                                                                                                           |
| `Install node_modules`              | Builds the Bazel-pinned pnpm (`@pnpm//:pnpm`) and invokes it directly from the workspace cwd so `node_modules/` lands at the workspace root where ESLint, Prettier and Vitest can resolve their libraries.                                                                                                                                          |
| `Refresh C++ compile_commands.json` | Builds `bazel_env` and runs `//:refresh_compile_commands` so clangd picks up the latest compiler flags. Only visible when the C++ family is installed.                                                                                                                                                                                              |
| `Build All Stale`                   | Builds all targets that are currently stale, in sequence.                                                                                                                                                                                                                                                                                           |
| `Build Menu`                        | Opens the QuickPick with all build commands (same as clicking the status bar).                                                                                                                                                                                                                                                                      |
| `Refresh Build Status`              | Manually re-checks all build targets.                                                                                                                                                                                                                                                                                                               |
| `Regenerate mypy config`            | Regenerates `.vscode/.mypy.ini` from `mypy.ini` (`pyproject.toml` on branches without it), stripping options unsupported by the installed mypy version.                                                                                                                                                                                             |

### 5. Dashboard

The sidebar dashboard groups related information into collapsible webview sections. Default visibility on first install: **Cockpit**, **OMD Sites** and **CMK Playbooks** expanded; **Environment**, **IDE Health**, **Issues**, **Activity** collapsed; **Profiles** hidden.

#### Cockpit

Top-of-sidebar at-a-glance status. Three or four collapsible domain rows — **Builds · Settings · Health · Git** — each with:

- A coloured glyph + domain title + status badge (e.g. `Builds 3 stale`, `Settings no drift`, `Health all green`, `Git clean`)
- A row-level primary-action button when something is wrong (e.g. **Build all**, **Apply all**, **Restart**, **Reset**)
- An "open section" icon that jumps to the related sidebar view (`Settings`/`Health` → IDE Health; `Git` → Source Control)
- A per-row chevron that expands an inline list of the underlying items, each with its own action button — e.g. each stale build target, each drifted setting, each Pylance/allocator issue

Severity propagates from items to the row. Active-profile-family settings drift, missing required extensions of an active family, and Pylance crashes are **critical** (red); inactive-profile drift, non-profile-family drift, stale build targets, and Git checks are **warning** (yellow); dismissed items stay visible as **info** (blue) with a **Restore** action; everything else is **ok** (green). OMD is intentionally **not** in the Cockpit — it owns the dedicated **OMD Sites** section directly below.

Items that support being silenced (Git pre-commit hook bypassed, jemalloc recommendation) carry a small **X** icon next to the action. Clicking it writes a `cmk.cockpit.*.ignore*` setting and the item flips to blue/info — visible in the row, no longer counted in the activity-bar badge, and one click away from being restored. Settings: `cmk.cockpit.git.ignorePreCommit` (folder scope) and `cmk.cockpit.jemalloc.ignoreRecommendation` (user scope, shared with the IDE Health jemalloc dismiss button).

The **Getting Started** onboarding wizard renders at the top of the Cockpit when system / venv / IDE setup is incomplete and not dismissed.

`cmk.sidebar.density` (default `compact`) toggles a tighter padding pass across all sidebar webviews.

#### Activity

A chronological feed of the last 50 CMK events (build completed, OMD start, profile toggle, settings apply, benchmark run, Gerrit push, …). Backed by a 200-entry ring buffer fed by every `log()` / `warn()` / `error()` call in the extension — no extra instrumentation needed at call sites. Refreshes within ~1 s of any new event. Header buttons: refresh, **Open CMK Output ↗** to jump to the output channel, and clear-buffer (session-only). Each row also has a hover-only **copy icon** that puts `YYYY-MM-DD HH:MM:SS [LEVEL] message` on the clipboard, and a `title` tooltip with the full message when the row is ellipsized.

#### Environment

Shows system tool versions (Python, Node.js, Bazel, Bazelisk, Docker, GCC) and a system readiness indicator. The Python row has a **Rebuild** button.

Below the env grid, every build target is listed as a flat `✓ / ✗` row with its own **rebuild** icon button. The **Build all stale** affordance lives in the **Cockpit** Builds row (it also drives the status bar `$(check) CMK` / `$(warning) CMK (N)` indicator).

#### OMD Sites

Displays all detected OMD sites with live status. Each site header shows:

- **Play/Stop** button — starts or stops the site (contextual based on current state)
- **Logs** button — pick from all log files in `/omd/sites/<site>/var/log/` and tail the chosen file live in a terminal (`sudo tail -F`)
- **Terminal** button — opens a `sudo omd su <site>` console
- **Browser** button — opens the site in the browser (if port is configured)
- **Create playbook** button — writes a cmk-up playbook that rebuilds the running site (`cmk-up --enroll`) and opens it
- **Delete** button — removes the site (with confirmation)

Expanding a site shows individual service status with per-service start/stop/restart controls. Services that have logs in the catalog (`cmc`, `apache`, `mkeventd`, `rrdcached`, `redis`, `stunnel`, `liveproxyd`, `dcd`, `rabbitmq`, `jaeger`, `agent-receiver`, `automation-helper`, `piggyback-hub`, `ui-job-scheduler`, `xinetd`, `mknotifyd`) also show a per-service **Logs** button — opens the matching log directly, or a scoped picker if multiple files are mapped (e.g. `apache-logs` + `web.log` + `security.log` for apache).

**Create Site:** If `cmk-dev-site` is installed, a **+** button in the OMD section title bar lets you create new sites. The extension also checks PyPI daily for `cmk-dev-site` updates and prompts to upgrade when a newer version is available.

**Mock Auth Server:** Cloud and SaaS sites authenticate against a fake OIDC provider that `cmk-dev-site` ships as `cmk-dev-site-mock-auth` (it listens on `127.0.0.1:8089`). F1 → `CMK ▸ OMD: Start Mock Auth Server` starts it in a terminal, or reports that it is already running. The extension also starts it on its own when a local cloud/SaaS site exists and the port is silent, and before creating a cloud site — `cmk-dev-install-site` aborts otherwise. Set `cmk.omd.autoStartMockAuth` to `false` to opt out of the automatic start.

**Socket Proxy:** F1 → `CMK ▸ OMD: Socket Proxy` exposes OMD Unix sockets (livestatus, Redis, mkeventd, rrdcached) as TCP ports on localhost via `socat`. This allows external tools (database clients, monitoring dashboards) to connect to site sockets without sudo. Active proxies are shown in the OMD section with their assigned ports.

**Authentication:** OMD commands require sudo. Click "Authenticate (sudo)" to cache credentials. A background keepalive extends the sudo cache for up to 1 hour. Subsequent read-only OMD queries (status refresh, log discovery) are piped through the keepalive terminal's authenticated TTY so they reuse the same sudo ticket — no re-prompt per action.

**cmk-up Playbooks:** F1 → `CMK ▸ cmk-up: Run Playbook…` (also the **▶** button in the OMD section title bar, the editor title of an open playbook, and the explorer context menu of a playbook file) runs a cmk-up playbook (cmk-werk-zeug, see its `doc/cmk-up.md`) with the installed `cmk-up`, or through `uvx --from cmk-werk-zeug@latest cmk-up` when cmk-werk-zeug is not installed. Pick the playbook (type to filter), the phases of a phased playbook, and the options `--keep`, `--purge`, `--dry-run` and `--verify`. Playbooks are YAML files whose first line is the cmk-up shebang, found in the workspace, in the folders listed in `cmk.cmkUp.playbookDirectories` (e.g. where ticket attachments are downloaded), and among the examples cmk-werk-zeug ships. The run happens in the authenticated sudo keepalive terminal, so cmk-up does not ask for the password; other OMD actions wait until it ends. The OMD section refreshes when the run is over.

#### CMK Playbooks

Lists the cmk-up playbooks found in the workspace, in `cmk.cmkUp.playbookDirectories` and among the shipped examples, grouped by where they come from, each with its description and an icon for its source (book: workspace, file: local, library: shipped example). **Local playbooks** shows each configured folder with a **Reveal folder** button, and a gear that opens the setting; the first folder (default `~/.local/share/cmk-up/playbooks`) is the local playbook folder, where new playbooks are saved. A search field filters the local playbooks and the shipped examples by name and description as you type. When cmk-werk-zeug is not installed with pipx, a banner offers to install it; once installed, playbooks run with that copy, and a newer release on PyPI is announced once a day with an **Update** button, as for cmk-dev-site. A running site in **OMD Sites** has a **Create playbook** button (book icon; also F1 → `CMK ▸ cmk-up: Create Playbook from Site…`): `cmk-up --enroll` writes a playbook that rebuilds that site — versions, hosts, rules, users, BI — to a file you pick, and opens it. Per playbook: **Open**, **Dry run** (the run wizard with `--dry-run` ticked) and **Run…**. The title bar has refresh, **New Playbook** (`cmk-up --init`: writes the reference playbook to a file you pick and opens it) and **Run…**.

#### Issues (Activity Bar Badge)

The activity bar icon shows a badge with the total number of issues across the workspace. The Issues view is the canonical flat list of everything the **Cockpit** rolls up:

- Stale build targets (`venv` is critical; others are warning)
- Settings mismatches (critical on active profile family; warning otherwise)
- Missing required extensions (critical when family is active, warning otherwise)
- Extension version mismatch (critical on minor/major bump, warning on patch)
- Pylance over RSS threshold, crashed, or extension inactive (a 30-second startup grace window suppresses the "crashed" / "inactive" warnings while Pylance is spinning up)
- jemalloc allocator stale or recommendation
- Mypy targets staged changes pending apply; dismissed file-open prompts (info)
- dmypy daemon stale — `.vscode/.mypy.ini` edited since the daemon started; click to restart
- Bazel disk cache over the configured threshold — click to delete it after confirmation
- OMD auth required or stopped sites
- Pre-commit hook bypassed (warning), pre-commit hook never installed (info — click to run `pre-commit install`)
- `tests/qa-test-data` submodule dirty
- **Startup performance regression** — recent CMK sidebar startup median ≥ 1.3× the prior 20-run baseline (requires `cmk.benchmarkStartup` and ≥ 25 runs of history); click to open the chart
- High-resource extensions that should be disabled (e.g. Python Environments)
- `cmk-dev-site` not installed; workspace missing `.ide/vscode/config/`

Rows are sorted critical → warning, then by domain, then alphabetical. Icons are severity-tinted; the description ends with the action verb (`· Apply All`, `· Restart`, `· Install`, …). The view title shows `2 critical · 5 warning` when non-empty. Clicking an item runs the primary action (apply, restart, install, …) or navigates to the relevant view.

#### Profiles

A card view that mirrors the status bar profile buttons (Py, UI, Rs, C++) in webview form. Each card shows the profile state (`ON` / `OFF`) and severity (`WARN` / `CRIT` when its associated builds or settings have drift), and toggles the profile on click. Severity is derived from the same `getDomainSummary` aggregator that drives the Cockpit, so the card colours always match the Cockpit's Builds and Settings rows for that family. Hidden by default — open from the activity bar menu when you want a larger surface than the status bar buttons.

#### IDE Health

Combined view of settings mismatches, extension health per family, and extension version info. Acts as the **details** drawer for what the Cockpit summarises in its Settings and Health rows.

**Version info** shows the installed extension version. Update prompts and version-mismatch surfacing happen in the Cockpit Health row + Issues view rather than as a banner here.

**Settings** are grouped by plugin family in collapsible accordion sections. Each family group shows:

- **Apply {Family}** button — fix all mismatches for that family
- Per-setting **Wrench** icon — apply a single setting
- Per-setting **Copy** icon — copy the full JSON key+value to clipboard

(The historical top-of-section **Apply All** button has been removed; the Cockpit Settings row's `Apply all` button handles the bulk action.)

If no workspace configuration files are found in `.ide/vscode/config/`, a warning banner is shown advising to evaluate extensions and settings independently.

**Extensions** are listed below with install status per family and per-extension install buttons.

### 6. IDE Setup (`CMK ▸ IDE:`)

Three unified commands with a family picker (multi-select QuickPick):

| Command                       | What it does                                               |
| ----------------------------- | ---------------------------------------------------------- |
| `Install Extensions`          | Install VSCode extensions for selected families            |
| `Configure Settings`          | Apply workspace/folder/user settings for selected families |
| `Setup (Install + Configure)` | Both in one step                                           |

Each opens a QuickPick where you select which families to include. Required families (Bazel, General) are locked and always included. Optional families can be toggled individually.

#### Extension families

| Family       | Extensions                                                                                                 | Required              |
| ------------ | ---------------------------------------------------------------------------------------------------------- | --------------------- |
| **Bazel**    | `BazelBuild.vscode-bazel`                                                                                  | Yes (locked)          |
| **General**  | _(no extensions, settings only)_                                                                           | Yes (locked)          |
| **Python**   | `ms-python.python`, `ms-python.vscode-pylance`, `charliermarsh.ruff`, `matangover.mypy`, `monosans.djlint` | No                    |
| **UI**       | `Vue.volar`, `dbaeumer.vscode-eslint`, `esbenp.prettier-vscode`, `stylelint.vscode-stylelint`              | No                    |
| **Rust**     | `rust-lang.rust-analyzer`                                                                                  | No (not pre-selected) |
| **C++**      | `llvm-vs-code-extensions.vscode-clangd`                                                                    | No (not pre-selected) |
| **LLDB**     | `vadimcn.vscode-lldb`                                                                                      | No (not pre-selected) |
| **Markdown** | `davidanson.vscode-markdownlint`, `esbenp.prettier-vscode`                                                 | No                    |
| **cSpell**   | `streetsidesoftware.code-spell-checker`                                                                    | No (not pre-selected) |

#### Settings per family

Settings are applied at three scopes: **folder** (`.vscode/settings.json`), **workspace** (`.vscode/settings.json` for workspace-only settings), and **user** (`~/.config/Code/User/settings.json`).

The configure command shows a QuickPick with all new/changed settings where you can select which ones to apply.

| Family      | Key settings                                                                                                                                                                                                         |
| ----------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Bazel**   | `bazel.buildifierExecutable` path                                                                                                                                                                                    |
| **General** | `editor.formatOnSave`, `git.branchProtection` for master/main, `files.watcherExclude` / `search.exclude` for bazel-\*, .venv, node_modules, cache dirs                                                               |
| **Python**  | Ruff (formatter/linter on save, workspace scope), Pylance (analysis excludes, auto-import), pytest config, mypy (dmypy with auto-generated `.mypy.ini`), djlint for HTML/Jinja, `pylint.enabled: false` (user scope) |
| **UI**      | Prettier (TS/JS/Vue/JSON/CSS formatter, `prettier.configPath` points at `bazel/tools/prettier.config.cjs`), Stylelint, ESLint flat config, editor code actions on save                                               |
| **Rust**    | rust-analyzer (linked projects for check-cert, check-http, cmk-agent-ctl, mk-oracle, mk-sql; clippy), format-on-save. Requires matching Rust toolchains installed via `rustup`.                                      |
| **C++**     | clangd as default formatter for C/C++ files, `clangd.path` pointing at `bazel-bin/bazel/tools/bazel_env/bin/clangd`, clangd flags (`--background-index`, `--clang-tidy`, `--compile-commands-dir`)                   |
| **cSpell**  | Spell checker with Checkmk-specific dictionary (`.vscode/.cspell/checkmk.dict.txt`), auto-copied on configure                                                                                                        |

### 7. Code Snippets

Type the prefix in a Python file to insert boilerplate:

| Prefix              | Description                                                 |
| ------------------- | ----------------------------------------------------------- |
| `cmk-check-plugin`  | Agent-based check plugin with discovery and check functions |
| `cmk-agent-section` | Agent section with parse function                           |
| `cmk-form-spec`     | Check parameter form spec (v1 rulesets)                     |
| `cmk-special-agent` | Special agent with argument parsing                         |
| `cmk-metric`        | Graphing metric definition                                  |

All snippets include the Checkmk license header with the current year.

### 8. File Templates (`CMK ▸ New:`)

F1 → `CMK ▸ New: Create from Template` — scaffolds new files with boilerplate:

| Template                         | Creates                                                               |
| -------------------------------- | --------------------------------------------------------------------- |
| **Check Plugin**                 | `cmk/plugins/<name>/agent_based/check_plugin.py` + `agent_section.py` |
| **Special Agent**                | `cmk/plugins/<name>/special_agent/agent_<name>.py`                    |
| **Form Spec (Check Parameters)** | `cmk/plugins/<name>/rulesets/<name>.py`                               |

Prompts for the plugin name, creates the directory structure, and opens the first file.

### 9. CMK Tests (Bazel-driven Test Explorer)

Run Bazel tests for every supported language directly from the Test Explorer — no per-language test extension required.

#### Editor commands (Python only)

| Command                                      | Description                                  |
| -------------------------------------------- | -------------------------------------------- |
| `CMK ▸ Test: Run File (Bazel)`               | Run all tests in the current file            |
| `CMK ▸ Test: Run Function at Cursor (Bazel)` | Run the test function at the cursor position |

The test runner asks `bazel query` which test targets run the file, including the ones below the file's top-level directory that get it through a filegroup or library in their srcs, and lets you choose if there are several. It runs them with the edition of the Test Explorer (see below), in the file's Bazel workspace: the nearest directory above the file with a `MODULE.bazel`, `REPO.bazel`, `WORKSPACE.bazel` or `WORKSPACE` file, in any of the open folders. Results stream live into the terminal panel (`--test_output=streamed`). Only available when the Python profile is active.

#### CMK Tests Test Explorer group

A dedicated **CMK Tests** group appears in the Test Explorer view. It discovers Bazel targets across the workspace and groups them by package path (e.g. `tests / unit / cmk / gui / :tests`). Click Run on any node — a leaf, a folder, or the whole tree — to spawn `bazel test` for the selected targets. Output streams into the **Test Results** panel; per-test pass/fail is parsed from each target's JUnit `test.xml` so failing tests jump to the assertion line.

Supported test rules (auto-discovered from `BUILD` files under `tests/`, `packages/`, `non-free/packages/`, `.ide/`):

| Rule          | Language | Notes                                                                           |
| ------------- | -------- | ------------------------------------------------------------------------------- |
| `py_cmk_test` | Python   | The repo's standard pytest macro — the bulk of the unit and integration tests.  |
| `py_test`     | Python   | pytest, with `-k` keyword filter via the `Run with -k…` profile.                |
| `py_doc_test` | Python   | Doctest targets.                                                                |
| `vitest_test` | TS / Vue | Replaces the standalone Vitest extension — same hermetic version as CI.         |
| `rust_test`   | Rust     | Replaces the standalone Rust test adapter — libtest output is parsed for cases. |
| `cc_test`     | C / C++  | Bazel `cc_test` targets (e.g. `//packages/livestatus/...`).                     |

Two run profiles:

| Profile        | Action                                                                            |
| -------------- | --------------------------------------------------------------------------------- |
| `Run`          | Default. Runs the selected target(s) with the configured edition.                 |
| `Run with -k…` | Prompts for a pytest `-k` keyword expression and forwards it via `--test_arg=-k`. |

Run options are configured via the **CMK Tests · Config** webview inside the Testing view (or `CMK ▸ Test: Configure Bazel run options`). The form exposes a single field:

- **Edition** — `community` / `pro` / `ultimate` / `ultimatemt` / `cloud`, passed as `--cmk_edition=<edition>`, also by the test commands of the editor. Persists in `cmk.bazelTests.edition` workspace setting. Checkouts whose Bazel setup has no such flag, like the 2.4.0 branch, get none.

On a **community checkout** (a clone of the open-source repo), only the `community` edition can be built, so the extension auto-detects this and restricts the edition everywhere: the effective `--cmk_edition` is clamped to `community` regardless of the setting, and the other editions are dropped from the **CMK Tests · Config** dropdown, the `CMK ▸ Test: Configure Bazel run options` picker, and the OMD **Create Site** edition picker.

Site-related env vars (`VERSION`, `REUSE`, `CLEANUP`, `DEBUG`) are not exposed because they only matter for the run_tests.sh-driven system test suites, which Bazel test targets don't run. Discovery uses `find` to enumerate `BUILD` / `BUILD.bazel` files in the discovery roots; the tree refreshes automatically when any of those files changes. Trigger a manual refresh via the Test Explorer's refresh button or `CMK ▸ Test: Refresh Bazel test targets`.

Because CMK Tests covers vitest and rust tests too, the standalone **Vitest** (`vitest.explorer`) and **Rust Test Adapter** (`swellaby.vscode-rust-test-adapter`) extensions are no longer recommended — they can be uninstalled or disabled.

### 10. Gerrit Push

F1 → `CMK ▸ Push to Gerrit` pushes commits for Gerrit code review. It:

- Warns if you have uncommitted changes
- Warns if pushing from master/main
- Prompts for the target branch (defaults to `master`)
- Shows the number of commits to be pushed before confirming

Also available from the cloud-upload icon in the Source Control title bar, alongside `CMK ▸ Git: Checkout Branch…` and the pre-commit hook toggle.

Gerrit review and the custom branch-checkout button are part of the internal contribution workflow. They are auto-detected from the git remote and shown only on an internal checkout — on a community clone (a github.com remote) the Gerrit status bar item, the custom branch-checkout button, and their commands are hidden, since community contributions go through pull requests instead.

### 11. Dynamic Mypy Targets

On the Checkmk monorepo the default `mypy.targets` list covers every package — dmypy loads the whole graph into RAM (~2.9 GiB) and a daemon restart rebuilds all of it. The Dynamic Mypy Targets feature starts dmypy with a minimal subset and lets you grow it on demand, cutting resident memory roughly in half and making restarts noticeably faster.

**Opt-in setting:**

```json
"cmk.mypy.dynamicTargets.enabled": true
```

When enabled, the IDE Health dashboard gains a **Mypy Targets** card (above Settings) listing every target from the catalog.

**Target states (column prefix):**

| Icon | Meaning                                                                         |
| ---- | ------------------------------------------------------------------------------- |
| ✓    | Active — included in the `mypy.targets` list currently written to the workspace |
| ✗    | Inactive — not in the active set (dmypy ignores it)                             |

**Labels:**

- **always on** — hardcoded defaults (e.g. `cmk`) that can't be removed
- **user baseline** — saved in `cmk.mypy.dynamicTargets.baseline`; applied on startup and via _Apply Baseline_
- **staged** — a pending change that hasn't been applied to dmypy yet

**Per-row buttons:**

- `+` _(codicon-add)_ — stage activation
- `−` _(codicon-remove)_ — stage deactivation
- `⇩` _(codicon-pin)_ — stage adding to baseline
- `⇧` _(codicon-pinned)_ — stage removing from baseline

**Header buttons:**

- _Apply Baseline_ (codicon-refresh) — set active = baseline + always-on, immediate apply
- _Activate target(s)…_ (codicon-new-collection) — multi-select QuickPick of all inactive targets, immediate apply

**Staged changes — why they exist:** every change to `mypy.targets` restarts dmypy, which takes 5–15 s while it rebuilds its type graph. Rather than restart on each click, the per-row `+` / `−` / pin / unpin buttons **stage** changes. A banner appears at the top of the card listing all staged targets, with **Apply** and **Discard** buttons. The Issues tree also shows a _"Mypy: staged changes — N pending"_ entry. Applying runs a single dmypy restart. This lets you explore the target list freely without paying the restart cost until you commit.

**Opening a Python file in an uncovered target** triggers a notification with three actions:

- **Stage** — stage the addition (no restart yet)
- **Activate Now** — apply immediately (one restart)
- **Add to Baseline** — persist to the baseline setting and apply immediately

Dismissing the notification is sticky for the target for the session.

**Commands** (F1 → `CMK ▸ Mypy`):

- `Apply Baseline` — set active = baseline + always-on
- `Activate Target…` — QuickPick over inactive targets
- `Apply Staged Targets` — flush all staged changes
- `Discard Staged Targets` — clear all staged changes

**Underlying mechanics:** a write-filter in `mypyConfig.ts` intersects the full discovered catalog with the active set before writing `mypy.targets`. Skipping writes when the active set is unchanged prevents spurious dmypy restarts from configuration-change flurries. State persists across sessions in VS Code's `workspaceState`.

### 12. Mypy Allocator (jemalloc)

Long-running dmypy daemons accumulate fine-grained state and, under Python's default allocator (`pymalloc`), don't return freed pages to the kernel. RSS climbs monotonically — typical observation on the Checkmk tree is 1.8 GiB after a few minutes and 3–4 GiB by end of day. Flip `cmk.mypy.allocator: "jemalloc"` and the extension launches dmypy under jemalloc, which returns freed pages promptly and keeps steady-state RSS 15–30 % lower.

**IDE Health status row** at the top of the Mypy card, mirroring the _All settings match_ pattern:

| State                           | Row                                  | Icon buttons                                         |
| ------------------------------- | ------------------------------------ | ---------------------------------------------------- |
| jemalloc active + healthy       | `✓ jemalloc active`                  | _circle-slash_ — disable                             |
| jemalloc enabled, misconfigured | `⚠ jemalloc enabled — not active`    | _circle-slash_ — disable, _wrench_ banner → re-apply |
| Default, libjemalloc present    | `⚠ jemalloc available — not enabled` | _wrench_ — enable                                    |
| Default, libjemalloc missing    | `⚠ jemalloc not installed`           | _package_ — install                                  |

The same states surface in the **Issues** tree + activity bar badge, so you don't need the Mypy card open to notice.

**Prerequisite — install libjemalloc on the host:**

| Platform        | Install command                    |
| --------------- | ---------------------------------- |
| Debian / Ubuntu | `sudo apt install -y libjemalloc2` |
| Fedora / RHEL   | `sudo dnf install -y jemalloc`     |
| Arch            | `sudo pacman -S --needed jemalloc` |
| macOS           | `brew install jemalloc`            |

The **Install jemalloc** button opens a terminal pre-populated with the right command for your OS. If libjemalloc is missing when you flip the setting to `"jemalloc"`, the extension surfaces a one-shot notification with the same Install action and leaves the setting armed — install, reload, the feature activates. The extension never silently falls back to the default allocator.

**How it works:** on activation the extension probes `ldconfig -p` (Linux) or `brew --prefix jemalloc` (macOS), writes a small wrapper script to the extension's global storage that sets `LD_PRELOAD` (Linux) or `DYLD_INSERT_LIBRARIES` (macOS) to the detected library path, points `mypy.dmypyExecutable` at the wrapper, and forces `mypy.runUsingActiveInterpreter: false` at workspace-folder scope so matangover actually calls the wrapper. After a successful apply, stale dmypy daemons are killed so matangover respawns fresh under the wrapper on the next mypy check. Flipping the setting back to `"default"` deletes the wrapper and **restores the bundled defaults** (`mypy.dmypyExecutable = "<workspace>/.venv/bin/dmypy"`, `mypy.runUsingActiveInterpreter = true`) so matangover keeps using the venv-pinned `dmypy` — earlier builds left those keys unset, causing matangover to fall back to `python -m mypy.dmypy` against `$PATH`.

The cockpit recommendation can be silenced via its **X** icon (or the IDE Health status row's _circle-slash_ button) — both write `cmk.cockpit.jemalloc.ignoreRecommendation` (user scope), so the recommendation stays dismissed across workspaces. The item then stays visible in the Cockpit Health row in **info** (blue) state with a **Restore** action.

The two settings the extension takes over (`mypy.dmypyExecutable`, `mypy.runUsingActiveInterpreter`) are filtered out of the _Settings_ mismatch UI while jemalloc is active, so you don't get prompted to revert the extension's own overrides. A pre-existing _custom_ `mypy.dmypyExecutable` (i.e. not the Checkmk default) is never overwritten — the extension logs and skips.

**Commands** (F1 → `CMK ▸ Mypy`):

- `Install jemalloc` — opens a terminal with the right install command; no-op if already installed.
- `Re-apply jemalloc settings` — re-runs the reconciliation. Useful if a dirty `.vscode/settings.json` or `.code-workspace` buffer blocked the activation-time write (errors then surface as a toast).

**Verify jemalloc is loaded** (Linux):

```sh
PID=$(pgrep -f mypy.dmypy | head -1)
grep jemalloc /proc/$PID/maps | head -1
tr '\0' '\n' < /proc/$PID/environ | grep -E 'LD_PRELOAD|PYTHONMALLOC'
```

### 13. CMK Tests On-Demand Discovery

Bazel test discovery scans `BUILD` / `BUILD.bazel` files under `tests/`, `packages/`, `non-free/packages/` and `.ide/` to build the **CMK Tests** Test Explorer tree. On a large monorepo that scan is expensive, so by default it is deferred until you actually need tests.

| Setting                   | Default | Triggers                                              |
| ------------------------- | ------- | ----------------------------------------------------- |
| `cmk.bazelTests.onDemand` | `true`  | Test file opened, or the **CMK Tests** group expanded |

**How it works:**

- On activation the extension shows a placeholder hint in the **CMK Tests** group (`Open a test file or click ↻ to discover Bazel tests`) and skips the filesystem scan entirely.
- Opening a Python / TS / Vue / Rust / C++ test file, or expanding the **CMK Tests** group in the Test Explorer (via `TestController.resolveHandler`), kicks off discovery and starts watching the BUILD files for changes.
- First-trigger work is logged to the CMK output channel.
- Set `cmk.bazelTests.onDemand` to `false` to scan eagerly at activation instead.

### 14. Pylance Memory Monitor

Pylance's language server process on the Checkmk monorepo routinely grows past 2 GiB RSS during a workday. The extension polls `/proc/<pid>/status` every 60 s and surfaces the result as a status row in the IDE Health → Python section (`Pylance · <N> MiB`). When RSS crosses `cmk.python.pylanceMemoryWarnMiB` (default 2048, minimum 256), the row flips to warn state, an Issues entry appears, and a one-shot notification offers to restart Pylance. Linux only — the monitor is a no-op on macOS/Windows. The row's refresh icon triggers `cmk.python.restartLanguageServer`, which wraps `python.analysis.restartLanguageServer` so it works regardless of which file is focused.

### 15. First-Run Wizard

On first activation, the extension detects whether basic workspace settings (e.g. `editor.formatOnSave`, `git.branchProtection`) are configured. If not, it shows an info notification offering to open the dashboard to get started with system setup, venv build, and IDE configuration. The prompt can be permanently dismissed via "Don't Ask Again".

## Typical workflows

### UI-only setup

In step 2, select only the UI family. Then run F1 → `CMK ▸ Cmd: Build shared-typing` and `CMK ▸ Cmd: Build cmk-frontend` to populate the symlinks vitest and the TS server need.

### After a branch switch

Check the status bar — build any stale targets.

### Creating a new check plugin

F1 → `CMK ▸ New: Create from Template` → Check Plugin → enter plugin name.

## Known limitations

- **Pylance auto-import** suggests re-exports instead of barrel exports from `__init__.py`. mypy catches these via `no_implicit_reexport`.
- **mypy IDE config** (`.vscode/.mypy.ini`) is auto-generated from `mypy.ini` (from `pyproject.toml` on branches without it) on activation and when either file changes. Options unsupported by the installed mypy version are automatically stripped. `follow_imports` is overridden to `normal` (required by dmypy). Regenerate manually via `CMK ▸ Cmd: Regenerate mypy config`.
- **Prettier config** is read directly from `bazel/tools/prettier.config.cjs` via `prettier.configPath`, so the prettier plugin loads the same config CI uses. There is no auto-generated copy in `.vscode/`.
- **ESLint** extension follows `bazel-*` symlinks into protected directories, causing permission errors. Needs `bazel-*/**` in eslint global ignores in `eslint.config.mjs` (not yet implemented).
- **Profile disable-settings** require the target extension to be installed. Settings for extensions that haven't activated yet (e.g., `rust-analyzer.initializeStopped`) are written via section-scoped configuration to avoid "not a registered configuration" errors.
- **dmypy cleanup** kills all dmypy daemons for the workspace when the Python profile is disabled. Orphaned daemons from previous sessions are cleaned up periodically while the profile is active.
- **Python Environments** (`ms-python.vscode-python-envs`) is detected as a high-resource extension that can cause performance issues. It respawns automatically after being stopped and cannot be disabled via settings — the Python extension re-launches it on activation. The Issues view warns when it is installed.
- **C++ compile_commands.json** must be regenerated after BUILD changes via `CMK ▸ Cmd: Refresh C++ compile_commands.json`; clangd does not regenerate it automatically.
- Build commands require `bazel` on PATH — ensure linuxbrew or your Bazel installation is available.
