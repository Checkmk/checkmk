# cmk-up

cmk-up reads a YAML **playbook** and builds what it describes on local OMD
sites: it installs Checkmk versions (through cmk-dev-install), creates sites
(through cmk-dev-site) and fills them with hosts, faked or real services,
users, roles, contact groups, host groups, rules, BI configuration and global settings.
When the run is over it takes everything it created back again, unless told to
keep it. The playbook is the thing you attach to a ticket: a colleague runs it
and gets the same setup, down to the service summaries.

It was written to reproduce support cases (SUP-23138, SUP-30030) and to try
features out without clicking through the GUI. It started as one file,
`cmk_up.py`, in the `cmk-werk-zeug` package and is a package of its own now,
`cmk-up`.
`cmk-setup` is a second name for the same entry point.

## Notable features

**Scenario and playbook**

- One YAML playbook builds a complete Checkmk setup on local OMD sites: versions installed (cmk-dev-install), sites created (cmk-dev-site), hosts, faked services, users, roles, contact groups, host groups, rules, BI, global settings.
- Everything the run created is taken back at the end, also after Ctrl-C; `--keep` leaves it standing. When a step stops the run, a dialog asks first: **keep broken state** (look into it, Ctrl-Q leaves it standing) or **revert and quit**; without a terminal, or with `--no-pause`, it reverts. Existing sites are never recreated, changed objects never restored.
- Faked services with exact state, summary, perfdata and details; three transports: inline datasource program, dump file, custom_check.
- Real data by name: `agent_dump:` / `snmp_walk:` resolved like `use-dump` does (a bare name is a glob in zeug_cmk, exactly one match) or by path.
- The odd service kinds: passive with freshness, cached in header _and_ line form, shadow hosts, flapping (`FlappyService`, random or cycle).
- Generators: Python expressions inside the playbook, seeded and reproducible (`random_host_names`, `random_address`, `random_state`, `--seed`).
- Phases: ordered steps in one playbook with a pause between them; `--phase`, `--list-phases`, the `bi_state` action.
- Distributed monitoring: `remotes:` creates and connects remote sites, hosts are placed with the `site` attribute.
- Clusters (`nodes:`), host relations (management boards, `relations:`), cloud sites with cmk-dev-site-mock-auth running along (`mock_auth:`).
- Playbooks combine: several on the command line, `include:` in the file, `disabled: true` to leave a part out, `-` for stdin, an http(s):// or sftp:// URL.
- Several versions side by side: `versions:` with `nightly-master`, `keep_updated`, `local_path`, editions; a site name like `v240` implies its version.
- Conflict handling fail / overwrite / skip, per playbook, per site or on the command line; overwrite converges (no duplicate rules).
- Verification: `--verify` reads every declared aspect back and compares; `--verify-only`; exit code 4.
- Scale: bulk host creation in chunks of 500, one rule per folder with `transport: dump`, bulk discovery, `--purge`.
- BI by merging: one key enables the shipped `default_aggregation`; bodies are deep-merged into the pack the site ships.
- Escape hatches: generic `rules:` (value / value_raw / conditions), `global_settings:`, `omd_config:`.

**The other direction**

- `--enroll FILE`: the machine's versions, sites and configuration written as a playbook that rebuilds them; stock objects left out unless `--all`; what the schema cannot hold is listed in the header.
- `--enroll --from-crash SOURCE`: a Checkmk crash report (directory, support tarball or crash.info) becomes a playbook, with a stated tier of how much of a reproduction it is.
- `--init [FILE]`: a runnable minimal playbook with the whole schema below it, commented out.
- Playbooks are executables: a uvx shebang, so they run on a machine without cmk-up or a checkout.

**The machine**

- `--rm sites|all` / `--hauweg`: every site (and version, and the /omd tree) removed with `--kill`, exit codes checked, leftover mounts, fstab lines, users and groups swept, versions refused while anything survives.
- A stopped existing site is started for the run and stopped again afterwards.
- If that start fails (stunnel's socket left behind by a crash: "Address already in use"), the site is stopped, its tmp emptied (`omd umount`) and started once more; not with `--protect`.
- Runs on a bare machine: no `omd` needed before the first install.
- Another apt, dpkg or unattended-upgrades holding the dpkg lock is waited for (up to 15 minutes) before installing or removing a package, and once more if it took the lock meanwhile; then the step is tried again.
- After every run: what is left under /omd.

**Watching the run**

- Full-screen UI: the log beside a checkbox tree of everything the run is about to do, ticked off as it happens and unticked as the revert unrolls, with what a clicked item did at its bottom; keys, a window per site; blue for what was already so.
- Long steps say what they do: cmk-dev-install's steps appear as they start, with what they hide; every command is on record as a debug line.
- Demo mode (`--demo`, or `demo:` in the playbook): every command and REST call typed out, the GUI clicked through in a browser with a visible pointer, a pause button; for presentations and recordings.
- A window per site: web.log, apache access and error log and the core log tailed with the sidebar chatter dropped, under buttons and keys for omd restart, restart apache, cmk -R and omd stop (omd start while the site is down); their output lands in that window. **clear log** and **save to file** per pane (dimmed), a draggable split between site log and deploy log.
- Deploy: in a checkout with the site's BRANCH_VERSION (the current directory, or the site's `checkout:`) a **deploy** button runs `scripts/cmk-dev-deploy.py` for the site: once first, then watching; **watch** and **full** are checkboxes, both ticked by default. **redeploy** drops cmk-dev-deploy's state and deploys everything changed since the site's build. It stops with the site or the app.
- A **feedback** button in the header's right end: Slack #cmk-up, a Gerrit change, or @Frans directly.
- One sudo password, asked once on cmk-up's own screen and kept alive; no child process ever prompts behind the UI.
- Keys that cannot destroy by accident: Enter and Space step between phases only, Ctrl-Q leaves after the revert, Ctrl-K leaves everything standing.
- Plain mode (`--no-tui`, or any redirect): coloured log with mm:ss stamps, child stdout and stderr never hidden, `--logs` tails the sites into the output.
- Progress you can see: a ticker on every wait, countdowns on polls, a bar for the package download.
- Errors before the screen: a broken playbook or an impossible plan is printed plainly, no full screen.
- The outcome box: per site a link that logs in (login via GET, which a development site allows), for the REST user and every playbook user with a password; shown while the site is up, and at the top of the site's tab.
- Tours for UI tickets: a `tour:` of GUI steps per phase (open as a user, caption, hover, click, type, keys, scroll, wait, screenshot, pause) runs in the `--demo` browser once the phase stands; `--tour-only` replays it.
- Runtime state a view needs: acknowledgements, downtimes and comments on hosts and services, service groups and time periods; all reverted.
- Findings on what Checkmk could do better (`--complain`, on by default): a missing endpoint, a workaround, a step slower than it should be; italic orange in the log and in a `findings` tab.

**Run control**

- Every switch as `--x` / `--no-x`, defaults in `~/.config/cmk-up.toml`; command line beats playbook beats config file beats built-in, and errors name the layer that decided.
- `--dry-run`: real probes, every write and root command printed, nothing changed.
- `--report FILE` JSON summary; exit codes 0 ok, 1 playbook, 2 site, 3 apply, 4 verify, 130 interrupted.
- Filters and limits: `--only-site`, `--only-host`, `--phase`, `--skip FEATURE`, `--protect SITE` (never stop, remove or recreate it), `--no-privileged` (leave out everything that needs root), `--log-file`.

**Engineering**

- A package of its own, `cmk-up`, run as `cmk-up` or `uvx cmk-up`; imports nothing from the checkout, so it is not branch specific; installed versions only.
- Identity anchors: the `/cmk-up` folder and the `cmk-up:` rule markers are how re-runs find their own objects.

## Quick start

**Needs:** a Debian-based Linux with `apt-get`, `dpkg`, `getent`; `sudo` (a password is
asked once); `uv`. uv brings Python 3.14 or newer and the dependencies
(`cmk-dev-site`, `pyyaml`, `requests`, `rich`, `textual`). `omd` is optional:
the first install brings it. Sites are reached at
`http://localhost/<site>/check_mk/api/1.0/`.

**Ways to run it:**

```
uvx cmk-up scenario.yaml          # from PyPI, without installing
cmk-up scenario.yaml              # installed, see below
.venv/bin/cmk-up scenario.yaml    # from a check_mk checkout
./scenario.yaml                   # playbooks from --init/--enroll are executable
```

**Install:** `uv tool install cmk-up`, or from a check_mk checkout
`uv tool install [--editable] packages/cmk-dev/cmk_up`. With `--editable` the
installed command runs the checkout's code; without it, it is a copy that needs
`--reinstall` after a change.

**Without a playbook** on a terminal, `cmk-up` asks what to run: the playbooks
of the last ten runs and playbooks added with **+ add** (kept in
`~/.local/state/cmk-up/recent.json`), the shipped examples and a file browser,
each to tick (several merge, in the order ticked), plus keep / `--rm=sites` /
`--rm=all` and `--deploy=watch`. Without a terminal a playbook is still
required.

**First run:**

```
cmk-up --init                        # writes scenario.yaml: one site, the schema below it
cmk-up scenario.yaml                 # install 3.0 if missing, create v300, pause, revert
cmk-up scenario.yaml --keep          # the same, left standing
cmk-up 01-minimal                    # a shipped example, by name
```

**Without a file:** `-` reads the playbook from stdin, so a heredoc makes a one-liner to
paste into a terminal, a ticket or a chat:

```
uvx cmk-up - --verify <<'EOF'
sites:
  v300:
    hosts:
      web-01:
        services:
          - {name: HTTP, state: OK, summary: answers in 20 ms}
          - {name: Disk /, state: WARN, summary: 85% used, perfdata: "used=85;80;90;0;100"}
      db-01:
        services:
          - {name: Replication, state: CRIT, summary: 3 hours behind}
EOF
```

A pipe works the same way (`curl -s https://example.com/case.yaml | cmk-up -`). Typed without either, cmk-up says it waits for the playbook (end it with Ctrl-D). Once the
playbook is read, stdin is the terminal again (`/dev/tty`), so the pauses, the sudo
question and the full screen work as usual; without a terminal the run is plain, as
with any redirect. Relative paths in it (`agent_dump: ./x`, `imports:`) start in the
current directory; the Status box has no editor link.

**From a server:** an `http://`, `https://` or `sftp://` URL instead of a file:

```
cmk-up https://example.com/cases/SUP-12345.yaml --keep
cmk-up sftp://me@buildbox/~/cases/SUP-12345.yaml     # ~/: the home on buildbox
uvx cmk-up https://example.com/cases/SUP-12345.yaml
```

What it refers to relatively - `include:`, `imports:`, `agent_dump:` and
`snmp_walk:` paths - comes from the same server; an `include:` may name a URL
of its own. http(s) uses the credentials in `~/.netrc`; sftp runs OpenSSH's
`scp`, so `~/.ssh/config`, the agent and jump hosts apply, and a host key or
password question is asked before the full screen comes up. Each file is
fetched once per run into `~/.cache/cmk-up/remote/<scheme>/<host>/<path>`
(`$XDG_CACHE_HOME` if set), named in the log, and overwritten by the next run.
Errors and the UI title name the URL. A remote playbook is not watched for
changes; tour screenshots go to the current directory. A playbook runs Python
(`script:`, `imports:`, snippets): run a URL only from a source you would take a
script from - there is no other check.

**Several playbooks at once:** they are merged into one scenario before anything is
checked, and the merged one runs:

```
cmk-up base-site.yaml ticket-hosts.yaml          # the site from one, the hosts from the other
cmk-up 04-distributed my-extra-hosts.yaml        # a shipped example plus your own
cmk-up - base-site.yaml <<'EOF'                  # stdin counts as one of them
sites: {v300: {hosts: {probe: {services: [{name: Probe, state: OK}]}}}}
EOF
```

Mappings merge key by key (sites, hosts, users, `defaults`, `versions`, `imports`),
phases merge by name in the order they first appear. The list form of the named
sections (`hosts: [{name: web, ...}]`, likewise users, roles, contact groups, host groups and the BI
sections) merges by name like a mapping, and an empty `v300:` like `{}`. A file with
only `defaults:` / `imports:` / `versions:` goes with either kind of playbook. A value given twice must be the
same; lists (a host's `services`, `rules`, `relations`, `remotes`) are values, so two
different ones are a conflict, never glued together. Every conflict is listed with the
place and both files, and nothing runs (exit code 1):

```
 E 2 conflict(s) between the playbooks - nothing was run:
  defaults.on_conflict: web.yaml says 'overwrite', clash.yaml says 'skip'
  sites.v300.hosts.web-01.services: web.yaml says [...], clash.yaml says [...]
```

All playbooks use `sites:`, or all use `phases:`. `imports:` start at each
playbook's own directory; other relative paths (`agent_dump: ./x`) start at the first
one's. The title and the editor link show the first.

**Includes:** `include: common.yaml` (or a list) at the top of a playbook pulls the
file in as if it was pasted there: it is merged like one more playbook on the command
line, with the same conflict rules. Paths are relative to the including file, included
files may include others, a file reached twice is read once, a cycle is an error.
Relative paths inside an included file other than `imports:` start at the first
playbook, as above.

**What a run does, in order:**

1. Load the playbook, apply `--phase` and `--only-site`, take the inventory
   (`omd versions`, `omd sites`), build the plan. Errors here are printed
   before any screen comes up.
2. `--rm`, if given.
3. Install versions the plan needs (`cmk-dev-install`, a child process).
4. Create sites (`omd create --no-autostart`), configure them as cmk-dev-site
   does (LIVESTATUS_TCP, MCP, tracing, `omd_config:`), start them, set the
   admin's language to `en`, connect remotes.
5. Per site: `--purge`, `enable_login_via_get` on a development site (for the
   login links, unless the playbook sets it), global settings, roles, contact
   groups, host groups, host tag groups, users, user profiles, hosts, host
   relations, agent-data
   rules, rules, staged files, activate, agent hosts (install and register
   the agent), discovery, activate, shadow states, BI, activate, verify,
   actions.
6. The outcome box (URL and credentials), then the final pause.
7. Revert, unless `--keep`.
8. What is left on this machine: the entries of `/omd/versions` and `/omd/sites`.

## The playbook

`--init` writes this. The live part is two lines; everything below it is the
schema as commented reference.

```yaml
sites:
  v300: {} # the name says the version; host, agent and discovery come along


# Everything below is reference. Uncomment what you need, delete the rest.
# include: [common.yaml]                     # merged in like one more playbook on the
#                                            # command line (relative to this file)
# mock_auth: cloud-sites                     # cmk-dev-site-mock-auth (a cloud site's login)
#                                            # runs along: cloud-sites|created-cloud-sites|
#                                            # always|never
# demo: hybrid                               # a watchable run: hybrid|showcase|full|off
#                                            # (--demo overrides it)
# deploy: watch                              # cmk-dev-deploy once a site stands: yes|watch|off
#                                            # (--deploy overrides it)
# complain: false                            # no findings on what Checkmk could do better
#                                            # (on by default; --complain overrides it)
# ----------------------------------------------------------------- versions
# versions:
#   "2.4": {}                                # installed by cmk-dev-install if missing
#   "3.0": {spec: 3.0.0-2026.09.23, edition: pro}   # spec: what to install; else the key
#   recent-master: {spec: "3.0>=2026.09.29"}   # a daily of 3.0 from that date on (> after it):
#                                            # an installed one if new enough, else the newest
#                                            # community|pro|ultimate|ultimatemt|cloud
#   nightly-master: {alias: master, keep_updated: true}   # BRANCH_VERSION of the checkout;
#                                            # outside one an error: give spec: "3.0"
#   own: {local_path: ~/some-checkmk.deb}
#   spare: {spec: "2.4", force_install: true}   # installed though no site runs on it
#   old: {spec: "2.3", disabled: true}       # disabled: as if the entry was not there
#                                            # (versions, sites and hosts)
#
# ----------------------------------------------------------------- defaults
# defaults:                                  # every key here is also a site key
#   user: cmkadmin
#   secret: cmk
#   url: http://localhost/{site}/check_mk/api/1.0
#   on_conflict: skip                        # skip|fail|overwrite
#   folder: /cmk-up
#   transport: inline                        # inline|dump|custom_check
#   verify_timeout: 180
#   agent_discovery: rest                    # rest|cmk-dev-site (cmk -vI, all hosts)
#   preset: development                      # development|vanilla (a site as omd creates it)
#   seed: 0                                  # what the generators are seeded with
#   checkout: ~/git/check_mk               # deploy from here, not the current directory
#   user_profile:                            # every human user, existing ones too
#     interface_options: {mega_menu_icons: entry}   # a site's own merges on top; built in:
#                                            # show_mode: default_show_more
#
# -------------------------------------------------------------------- sites
# sites:
#   v300:
#     version: "3.0"                         # a versions: key; else read off the name
#     omd_config: {MCP_TRACE_FORWARD: off}
#     remotes: [v300_r1]                     # created on this version and connected
#     disabled: false                        # true: the site is left out
#     global_settings:                       # into its config domain's global.mk, needs sudo
#       use_dns_cache: false                 # core
#       user_icons_and_actions:              # GUI; a mapping merges entry by entry
#         wiki: {value_raw: "{'icon': 'notes', 'url': ('https://wiki/$HOSTNAME$', '_blank')}"}
#     contact_groups: {cg_ops: Operations}
#     host_groups: {hg_web: Web servers}      # members come from a host_groups rule
#     host_tag_groups: {env: {title: Environment, tags: {prod: Production, test: Test}}}
#     service_groups: {sg_web: Web services} # members come from a service_groups rule
#     time_periods:                          # no active_time_ranges: never active
#       never: Never
#       office: {alias: Office, active_time_ranges: [{day: monday,
#                time_ranges: [{start: "08:00", end: "17:00"}]}]}
#     roles:
#       viewer: {base: user, alias: Read-only, permissions: {bi.see_all: "yes"}}
#     users:
#       red: {fullname: Red, password: cmk-up-pw-1234, roles: [viewer],
#             contactgroups: [cg_ops], email: red@example.com,
#             interface_options: {mega_menu_icons: entry, interface_theme: dark},
#             language: en, temperature_unit: celsius, start_url: welcome_page}
#     rules:                                 # value is repr'd, value_raw goes verbatim
#       - {id: ops, ruleset: host_contactgroups, value: cg_ops}
#       - {id: lvl, ruleset: checkgroup_parameters:filesystem,
#          value_raw: "{'levels': (80.0, 90.0)}"}
#     bi_config:                             # merged into the pack the site ships
#       rules: {host: {aggregation_function: {type: worst, count: 1, restrict_state: 2}}}
#       aggregations: {default_aggregation: {computation_options: {disabled: false}}}
#
# -------------------------------------------------------------------- hosts
#     hosts:
#       h1:                                  # services, a dump and a walk exclude
#         attributes: {alias: First, ipaddress: 127.0.0.1, site: v300_r1}
#         folder: /cmk-up
#         register_agent: true               # the real agent, needs sudo
#         transport: inline                  # dump: one rule per folder, not per host
#         services:
#           - {name: Load, state: OK, summary: fine}
#           - {name: Disk, state: CRIT, summary: 98% used, perfdata: "used=98;80;90;0;100"}
#           - {name: Long, state: WARN, summary: first line, details: "and the rest"}
#           - {name: Derived, state: P, perfdata: "temp=91;80;90"}    # state from levels
#           - {name: Old local, state: WARN, cached: {interval: 300, form: line}}
#           - {name: Heartbeat, state: CRIT, passive: true, freshness: 2}
#           - {name: Unstable, flap: {interval: 60, policy: random, states: [OK, CRIT]}}
#                                              # policy: random|cycle
#       h2: {agent_dump: linux-ps}           # a bare name is looked up in zeug_cmk
#       h3: {snmp_walk: printer-brother-nc340h}       # tags the host snmp / no-agent
#       h6:                                  # a multi-line string is the content itself
#         agent_dump: |                      # (snmp_walk too; !!binary for non-UTF-8)
#           <<<check_mk>>>
#           Version: 2.4.0
#       h4: {shadow: true, services: [{name: Mirror, state: OK}]}   # pushed, not checked
#       h5: {services: [{name: Old, state: WARN, cached: 300}]}
#       h9:                                  # runtime state, once the core has checked it
#         acked: true                        # or the acknowledgement's comment
#         downtime: 60                       # minutes from now; or {duration, comment}
#         comments: [look here]              # services take all three as well
#         services: [{name: Backup, state: CRIT, acked: "known, ticket 123"}]
#       h8: {disabled: true, agent_dump: linux-ps}    # left out
#       c1: {nodes: [h1, h2]}                # a cluster; services via rule clustered_services
#       h7: {relations: [{host: h1, direction: parent}]}   # h7 is h1's management board
#                                            # (child: the reverse; expect: refused when
#                                            # Checkmk's relation discovery must say no)
#                                            # cached: N marks the whole section, so
#                                            # every service of that host must say it
#
# --------------------------------------------------------------- generators
#     hosts: |                               # a container may be a Python expression
#       {name: {"services": [{"name": "Load", "state": random_state()}]}
#        for name in random_host_names(25)}
#       # also random_host_name, random_alias, random_address, FlappyService(...)
#       # a top-level `imports: {hg: ./hostgen.py}` (relative to the playbook, or
#       # absolute) adds your own module: hg.names(random, 8)
#       # a top-level `script: |` adds your own Python inline, its functions
#       # callable by name: def services_for(name): ...
#
# ------------------------------------------------------------------- phases
# phases:                                    # instead of sites:, an ordered list
#   - name: build
#     description: what this step sets up
#     sites: {v300: {hosts: {h1: {services: [{name: Load, state: OK}]}}}}
#   - name: break
#     actions: [bi_state]                    # reported at the end of the phase
#     sites: {v300: {hosts: {h1: {services: [{name: Load, state: CRIT}]}}}}
#     tour:                                  # GUI steps once the phase stands (implies
#       - {open: view.py?view_name=allhosts, as: red}   # --demo); with sites: top level
#       - {caption: what the viewer should look at}
#       - {scroll: table, to: bottom, speed: 0.5}       # to: top|bottom|<row>
#       - {type: h1, into: search}
#       - {hover: {row: h1, column: name}, hold: 2}     # also {text: ...}, {role, name}
#       - {click: {row: h1, column: name}}              # or a CSS selector
#       - {key: [Alt, k], hold: 3}
#       - {wait: {text: Run service discovery}}         # at most --demo-wait
#       - {shot: slide-in.png, of: .slide-in}           # beside the playbook
#       - {pause: now try it yourself}
```

Top level: `include`, `imports`, `script`, `mock_auth`, `demo`, `deploy`, `complain`, `versions`, `defaults`,
and exactly one of `sites` or `phases`.
Keys use underscores. Unknown keys are errors that list the known ones.

### Versions and sites

| Key                            | Meaning                                                                                                                                                                                                                                                      |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `versions.<key>.spec`          | what cmk-dev-install installs; default: the key itself (`"2.4"`, `"3.0.0-2026.09.23"`); a date bound `"3.0>=2026.09.29"` / `"3.0>2026.09.29"`, see below                                                                                                     |
| `versions.<key>.edition`       | `community`, `pro`, `ultimate`, `ultimatemt`, `cloud`, before 2.5 `cre`, `cee`, `cme`, `cce`, `cse` (what cmk-dev-install knows; anything else is refused); default `pro`, `cee` below 2.5                                                                   |
| `versions.<key>.local_path`    | a `.deb` to install instead of downloading                                                                                                                                                                                                                   |
| `versions.<key>.keep_updated`  | always install the newest build of this version, and `omd update` existing sites on it onto that build                                                                                                                                                       |
| `versions.<key>.alias`         | a second name a site may use                                                                                                                                                                                                                                 |
| `versions.<key>.force_install` | install it although no site runs on it; without it such a version is skipped (a `skipped` row)                                                                                                                                                               |
| `nightly-master`               | a built-in key: without `spec`, the `BRANCH_VERSION` of the `defines.make` of the Checkmk checkout cmk-up runs from - outside one that is an error, so give a `spec` (the shipped examples do)                                                               |
| `sites.<name>.version`         | a `versions:` key or alias; default: read off the name                                                                                                                                                                                                       |
| `sites.<name>.omd_config`      | `omd config set` pairs applied after creation (YAML booleans become `on`/`off`)                                                                                                                                                                              |
| `sites.<name>.remotes`         | remote sites to create on the same version and connect                                                                                                                                                                                                       |
| `sites.<name>.checkout`        | the Checkmk checkout the site window deploys from (`~` expanded, relative to the playbook, also under `defaults:`; must be a directory when the playbook loads, branch, launcher and venv are checked when the window opens); default: the current directory |

How a site finds its version: `keep_updated` always installs. Otherwise the
version a site already runs pins the choice, else the newest installed match,
else an install. A site name like `v240` implies `2.4`. Version keys must be
quoted (`"2.10"` unquoted is the float `2.1` and is refused). An existing site
on a version that does not match is an error with nothing changed: cmk-up
never recreates a site. An existing site on a `keep_updated` version follows it:
once the newest build is installed, the site is stopped (if it runs), moved with
`omd -f -V <new> update --conflict=install`, and started again - its data stays.
omd cannot go back, so the revert leaves the site on the new build and keeps
that version; the old one stays installed. `--protect` keeps a site where it is.
A site to be created must use the user `cmkadmin`.

When an install fails because download.checkmk.com cannot be reached (no network,
VPN or DNS) and a build that fits the version is installed already, cmk-up asks
(a dialog, or `[y/N]` on the terminal) whether to go on with that build; the row
says `reused`. Without anyone to ask, and for a `local_path` `.deb`, the failure
stands.

Site and remote names follow omd's rule: a letter or `_`, then letters, digits or
`_`, at most 16 characters - no `-`. Yes/no keys (`keep_updated`, `force_install`,
`register_agent`, `shadow`, `passive`, `disabled`, a user's `disable_login`) take `true` or
`false` only, not `"no"`. `verify_timeout` is a whole number of at least 1.

A date bound takes a daily build of the branch from a date on (`>=`) or after it
(`>`); the date may be written `2026.09.29` or `2026-09-29`:

```yaml
versions:
  recent-master:
    spec: '3.0>=2026.09.29'
```

An installed daily that meets it is reused (the newest of them); otherwise
cmk-dev-install installs the branch's newest daily (`3.0`), and if even that one is
older, the run stops with "there is no such daily build yet" (the fresh install is
removed again by the revert). The plan says why an installed build does not count
(`3.0.0-2026.09.28.pro is not 3.0>=2026.09.29`). Releases (`3.0.0p1`) carry no date
and never meet a bound; `local_path` and a bound exclude each other.

### Cloud sites: mock auth

A cloud site (`cloud`, before 2.5 `cse`) logs in through OIDC. On a dev box that is
cmk-dev-site's fake provider, `cmk-dev-site-mock-auth`: a server on port 8089 that
writes `/etc/cse/*.json` (through sudo) when it starts. It has to run as long as the
site is used, so cmk-up starts one before it creates any site and stops it in the
revert once the sites are gone. One serves every site. If something already listens
on 8089, cmk-up leaves it alone (a `kept` row). `--keep` leaves it running and logs
its pid; it runs in a process group of its own, so it outlives the terminal too, until
you stop it (`kill -INT -<pid>`). Its output goes to `cmk-up-mock-auth-<uid>.log` in the temp directory.

The top-level key `mock_auth:` (also `--mock-auth` and the config file key
`mock_auth`) says when:

| Value                   | Starts it                                                          |
| ----------------------- | ------------------------------------------------------------------ |
| `cloud-sites` (default) | when any site of the run is a cloud site, created or already there |
| `created-cloud-sites`   | only when the run creates a cloud site                             |
| `always`                | on every run                                                       |
| `never`                 | never                                                              |

`--no-privileged` skips it (a `skipped` row), `--verify-only` does not start it.

### Demo mode

`--demo` does the run so people can watch it. Every command cmk-up runs and every REST
write (as the equivalent `curl`, without the secret) is typed out at human speed in a
**demo** tab, which the screen opens on. A Chrome window shows the Checkmk GUI, and a
pointer moves, types and clicks in it.

- A playbook can ask for it itself with the top-level key `demo:` (`hybrid`,
  `showcase`, `full` or `off`).
- `--demo=MODE` overrides the playbook's key, and `--demo=off` switches it off.

| Mode                       | In the GUI                                                                                                                                                                                                                                                                                                   |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `hybrid` (a bare `--demo`) | contact groups, host groups, service groups, time periods (name and alias; REST sets the ranges), users, hosts and BI packs are typed in; service discovery ("Accept all") and activation are clicked                                                                                                        |
| `showcase`                 | nothing: REST does it all, then the browser opens the page of each new object and points at it                                                                                                                                                                                                               |
| `full`                     | hybrid, plus the playbook's `rules:` and BI rules and aggregations: the GUI starts each with its ID and title (a rule its description, a BI rule its parameters and first node, an aggregation its first group and the rule it calls), then REST sets the rest (there is no generic way to fill these forms) |

- The GUI handles at most three objects of a kind per site. The rest go through REST.
- An object that already exists (`skipped`, e.g. left by a `--keep` run) is shown
  instead: the browser opens its page and points at it, as `showcase` does, at most
  three per kind and site. A rerun on a kept setup would show nothing otherwise.
- REST checks every object the GUI made and fills in the rest of the playbook's body,
  such as a host's attributes or a user's password. The report, the revert and
  `--verify` work as usual.
- If the GUI can't do a step (a field or button it doesn't find within 5 s), REST does
  it. A red notice on the page says so, and the row says `GUI failed: ...`.
- Only what a person would type themselves is typed at human speed: `omd`, `cmk`,
  commands as the site user, and the GUI fields. REST calls (`curl`), cmk-dev-install,
  cmk-dev-site steps and apt-get go six times faster, headings three times.
- These always go through REST and are only shown afterwards: folders, roles, global
  settings and clusters. So is BI where the mode leaves it to REST: its pages show each
  new pack, rule and aggregation.
- A new 2.5 or 3.0 site sends its admins to the trial mode selection ("Welcome to
  your new Checkmk site") before any other page. Every run but `--verify-only`,
  `--demo` or not, decides it right after reaching the site: a trial, which the
  page never asks again (Checkmk's own test sites store the same). It is a decision
  on the site, and the revert leaves it.
- Two cases get no browser, only the transcript:
  - a cloud site, which logs in through OIDC;
  - a user the GUI won't log in, such as an automation user.
- Before each step, the demo tab gets a `── next: ...` heading, and the browser shows a
  caption at the top of the page saying what comes next.
- When the playbook is through, the browser shows a card with what each site got (a
  click closes it), and the screen a green dialog with the same lines, one per site.
  Only with `--demo`; without it the run goes straight to the final pause.
- **pause**: a button at the top of the demo tab and one at the bottom right of every
  page. The run stops before its next visible step: the next typed line, pointer move or
  page. Either button continues. Ctrl-Q still works while paused. Once the demo is
  through (the final pause, the finished card) both buttons are gone.
- `--demo-speed 2` types and moves twice as fast.
- `--demo-wait SECONDS` (default 10): how long cmk-up waits for an activation or a
  service discovery the GUI started before the run goes on. An activation still running
  then is waited out; services the GUI left undecided are discovered via REST.
- A dry run shows the transcript only.

The browser comes from Playwright, a dev dependency, loaded only for `--demo`:

- from a check_mk checkout: its `.venv` has it;
- with uvx: `uvx --with playwright --from "cmk-up@latest" cmk-up ... --demo`.

It drives the desktop's Chrome. Without one, run `playwright install chromium` once.

### Tours

A UI ticket needs more than the setup: it needs the behaviour shown. A `tour:`
is an ordered list of GUI steps that runs in the demo browser once its phase is
applied and activated (after `--verify` and the runtime state). A `sites:`
playbook takes it at the top level, a `phases:` playbook per phase. A tour
implies `--demo` (its default mode, so the setup is typed as well);
`--demo=off` skips the tours and says so.

```yaml
tour:
  - { open: monitor_all_hosts.py, as: operator } # log in as
  - { caption: 'similar names: only the changing octet is bold' }
  - { scroll: table, to: bottom, speed: 0.5 }
  - { type: edge-10.20.1, into: search }
  - { hover: { row: edge-10.20.1.7, column: name }, hold: 2 }
  - { click: { row: edge-10.20.1.7, column: name } } # slide-in
  - { key: [Alt, k], hold: 3 } # key hints
  - { wait: { text: Run service discovery } }
  - { shot: slide-in.png } # next to the playbook
  - { pause: now try it yourself } # as between phases
```

| Step      | Meaning                                                             |
| --------- | ------------------------------------------------------------------- |
| `open`    | a GUI path relative to the site's `check_mk/`; `as:` logs in as     |
|           | that user (the REST user, or a playbook user with a password);      |
|           | `site:` switches to another site of the phase                       |
| `caption` | the banner the demo shows at the top of the page                    |
| `hover`   | move the pointer there, keep it `hold` seconds (default 1)          |
| `click`   | hover, then click                                                   |
| `type`    | type into the field `into:`, at `--demo-speed`                      |
| `key`     | a key or a combination (`[Alt, k]`), held `hold` seconds            |
| `scroll`  | scroll a box (`table`) `to: top`, `bottom` or a row; `speed: 0.5`   |
|           | is half as fast                                                     |
| `wait`    | until the target shows, at most `--demo-wait`                       |
| `shot`    | a screenshot of the page, or of `of: <target>`, beside the playbook |
| `pause`   | wait for Enter, as between phases                                   |

Targets:

- a CSS selector, or `table` (the scroll box of the new monitoring tables, not
  the sidebar's) and `search` (a search field: it filters on Enter, so a
  `{key: Enter}` follows the `type`);
- `{text: ...}` or `{role: ..., name: ...}`: Playwright's locators;
- `{row: <host or service>, column: <id>}`: the table row whose cell says
  exactly that, and its cell of that column (`data-column-id` in the new
  tables). The tables render only the rows near the view, so `hover`, `click`
  and `scroll ... to: <row>` page down until the row is there.

Each step is a report row (`tour`, `done` or `failed`). A target that does not
show up within 5 s fails the step: the row says why, a screenshot
`tour-<phase>-<n>-failed.png` lands beside the playbook, and the next step runs
anyway. The playbook is checked when it loads: a step key, its options, the
targets, the sites, and that every `as:` user has a password.

- `--dry-run` prints the steps instead.
- `--list-phases` lists each phase's steps below it.
- `--tour-only` replays the tours on the sites as they stand: nothing is
  installed, created or applied (a stopped site is started).

### Defaults

Every `defaults:` key is also a site key. Built-in values: `user: cmkadmin`,
`secret: cmk`, `url: http://localhost/{site}/check_mk/api/1.0`,
`on_conflict: skip`, `folder: /cmk-up`, `transport: inline`,
`verify_timeout: 180`, `seed: 0`, `checkout:` unset (the current directory),
`user_profile: {interface_options: {show_mode: default_show_more}}`,
`agent_discovery: rest`, `preset: development`. `verify_timeout` bounds site
start, activation, discovery and the BI state poll.

`preset` says how much a site gets beyond the playbook:

- `development` (default): what cmk-dev-site sets up - LIVESTATUS_TCP, MCP and
  tracing on a created site, the admin's language `en`, a host named after the
  site with the machine's agent registered (when `hosts:` is not given), and
  the built-in `user_profile`.
- `vanilla`: the site as `omd create` leaves it. None of the above; only the
  playbook's own `omd_config`, `user_profile` and `hosts` - and on a remote
  LIVESTATUS_TCP, without which its central cannot reach it.

Both decide a new site's trial mode selection, connect remotes and start the
mock auth for cloud sites.

`agent_discovery` says who discovers a host with `register_agent: true`:
`rest` (default) discovers it over REST like every other host;
`cmk-dev-site` runs cmk-dev-site's `cmk -n <site>; cmk -vI; cmk -O` instead,
which discovers every host of the site and takes about 25 s more.

`host_tag_groups: {id: {title, topic, tags: {tag_id: title}}}` creates tag
groups (topic `Custom` unless given) before the hosts, so hosts can set
`tag_<id>`. The revert deletes the ones it created.

### Hosts

| Key                             | Meaning                                                                                                                                               |
| ------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `attributes`                    | REST host attributes; default `ipaddress: 127.0.0.1`; `site: <remote>` places the host                                                                |
| `folder`                        | default `/cmk-up` (the site's `folder`)                                                                                                               |
| `services`                      | faked services, see below                                                                                                                             |
| `agent_dump`                    | a real agent output; the host gets the `cmk-agent` tag                                                                                                |
| `snmp_walk`                     | a real walk; tags `tag_agent: no-agent`, `tag_snmp_ds: snmp-v2`, a `usewalk_hosts` rule                                                               |
| `transport`                     | `inline`, `dump` or `custom_check`, per host                                                                                                          |
| `register_agent`                | install the machine's agent from the site if missing and register it through cmk-dev-site's `register_host_with_agent`; needs sudo                    |
| `shadow`                        | a CMC shadow host: no REST host, no checks, states pushed                                                                                             |
| `relations`                     | host relations, see below: `[{host, direction: parent\|child, kind: management, expect: stored\|refused}]` (`kind` defaults to the only one there is) |
| `acked`, `downtime`, `comments` | runtime state, see "Acknowledgements, downtimes, comments" below                                                                                      |

`agent_dump` and `snmp_walk` take a bare name (a glob in zeug_cmk), a path
(anything with a slash), or the content itself: a multi-line string (`|`)
holds the text exactly as the file would, `!!binary` (base64) the raw bytes of
one that is not valid UTF-8. Either way the data is staged into the site with
sudo.

`services`, `agent_dump` and `snmp_walk` exclude each other. A site without
`hosts:` gets one host named after the site on 127.0.0.1 with
`register_agent: true`, plus one per remote with `site: <remote>`. With ten or
more hosts the tool switches to bulk calls (chunks of 500) and bulk discovery.

### Services

| Key                              | Meaning                                                                                                            |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| `name`                           | no quotes allowed; unique per host                                                                                 |
| `state`                          | `OK` `WARN` `CRIT` `UNKNOWN` (or `WARNING`, `CRITICAL`, `UNKN`, `0`-`3`), or `P`: derived from the perfdata levels |
| `summary`, `details`, `perfdata` | what the local check line carries                                                                                  |
| `cached`                         | `N` seconds (header form) or `{interval: N, form: line}` (line form)                                               |
| `passive`                        | a `custom_checks` rule with freshness instead of a check; `freshness` in minutes, default 1                        |
| `flap`                           | `{interval, policy, states}`: the state moves at runtime, see below                                                |

A flapping service is neither passive nor cached; a passive service is not
cached; `flap` and `state` exclude each other.

**Transports.** `inline` writes one `datasource_programs` rule per host whose
program prints the `<<<local>>>` section (a `python3 -c` program when the host
has flapping or cached services). Above 50 inline hosts a warning suggests
`dump`. `dump` stages an executable file at `var/check_mk/dumps/<host>` and
uses one folder-level rule; it needs sudo. `custom_check` writes one
`custom_checks` rule per service and refuses dumps, walks, state `P` and
`cached`. Passive services are always custom checks, whatever the transport, and
without a command line: that is what makes the core treat them as passive.

**Cached, two forms.** `cached: 300` is the section header
`<<<local:sep(0):cached(start,300)>>>`: the core sees `cached_at`, and because
the cache belongs to the whole section every non-passive service of that host
must carry the same interval. `cached: {interval: 300, form: line}` puts the
marker on the local line instead: the core never sees it, on purpose, and it
mixes freely. The timestamp is the start of the current interval, so the age
saws like a real cache file's. The header form is CMC only; the raw edition
reports `cached_at` as 0.

**Flapping.** Window = unix time // `interval` (seconds). `random` draws a
state per window from seed, name and window; `cycle` goes round robin.
`states` defaults to `[OK, WARN, CRIT]`; repeating a state weights it; `P` is
not allowed. The site's check interval is untouched, so a 60 s fetch can make
a 60 s flap look constant (a rule `extra_service_conf:check_interval`, in
minutes, changes it: see `08-everything`). A flapping service without a summary gets
`flapping (<policy>, every <n>s)`. The same thing as an expression:
`FlappyService(name, interval, policy="random", states=None, summary="", perfdata="-", details="")`.

**Clusters.** `nodes: [h1, h2]` makes a cluster host (REST `collections/clusters`),
created after the plain hosts and discovered after its nodes, deleted before
them. It takes only `attributes` and `folder`: its services come from the
nodes through a `clustered_services` rule (and `clustered_services_configuration`
for the mode), which go into `rules:`. `overwrite` also resets the node list.

**Shadow hosts.** `shadow: true` writes `etc/check_mk/conf.d/cmk-up-shadow.mk`
(`shadow_hosts.update(...)`, the cmcdump format), runs `cmk -O`, and pushes
the declared states with `UPDATE_SHADOW_HOST_STATE` /
`UPDATE_SHADOW_SERVICE_STATE` through `lq`. Services only, with fixed states.

### Dumps and walks

A value with a slash is a path, `~` expanded, relative to the playbook. A bare
name is a glob searched next to the playbook and in `<zeug_root>/agent_output`
or `<zeug_root>/walks`; it must match exactly one file. `zeug_root` is, in
order: `--dump-root` or the config key `dump_root`; the `zeug_cmk` checkout
`use-dump` on the PATH lives in; the nearest ancestor of the playbook, then of
the current directory, that contains `zeug_cmk/agent_output`. Walks are staged at
`var/check_mk/snmpwalks/<host>`, dumps at `var/check_mk/dumps/<host>`; both
need sudo. A file inside a site that the user cannot read is refused with
the copy-out command (`sudo cp -a ... && sudo chown -R "$USER" ...`).

### Generators

Where a container is expected, a string is evaluated **once, at load time**
as a Python expression. Positions: `sites`; per site `hosts`, `roles`,
`contact_groups`, `host_groups`, `users`, `rules`, `global_settings`, `bi_config` and its
`packs` / `rules` / `aggregations`; per host `services` and `attributes`; any
string item of a `services` list. Leaf values (summary, alias, `value_raw`)
are never evaluated.

| Namespace                                        | Content                                                                                                                                                        |
| ------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| builtins                                         | `abs all any bool dict divmod enumerate filter float format int isinstance len list map max min range repr reversed round sorted str sum tuple zip ValueError` |
| modules                                          | `random` (a seeded `Random`), `math`, `itertools`, `string`                                                                                                    |
| `random_host_name()`, `random_host_names(count)` | prefix-stable names: a smaller count is a prefix of a larger one                                                                                               |
| `random_alias()`                                 | an alias                                                                                                                                                       |
| `random_address()`                               | attributes with an IPv4 or IPv6 edge case that never answers a ping (IPv6 sets `ipv6address` and `tag_address_family: ip-v6-only`)                             |
| `random_state(weights=None)`                     | default weights OK 7, WARN 2, CRIT 1                                                                                                                           |
| `FlappyService(...)`                             | see above                                                                                                                                                      |

Seeding: each section gets `Random(f"{seed}/{site}/{section}")`; the phase is
not part of it. `random_host_names` uses `{seed}/host_names` alone, so the
names are the same in every section. Seed precedence: `--seed`, the site's
`seed`, `defaults.seed`, the config file, `0`. Results are normalised: tuples
become lists, sets are refused (not reproducible), keys must be strings,
anything not JSON-able is an error that names the line. Mappings may also be
written as lists of `{name: ...}` items.

#### Imports

A top-level `imports:` maps an alias to a Python file; every snippet of the
playbook can then call into it:

```yaml
imports:
  hg: ./hostgen.py # relative to the playbook; ~ and absolute paths work too
sites:
  v300:
    hosts: |
      {name: {"services": hg.services(random, 3)} for name in hg.names(random, 8)}
```

The file is a plain module, loaded once per playbook, with full Python
(it is your code, not a snippet). It sees no seed of its own: pass the
snippet's seeded `random` in, and the result stays reproducible. That also
keeps it testable on its own, e.g. with doctests seeded by `random.Random(0)`:
`python3 -m doctest -v hostgen.py`. An alias must be an identifier and may not
hide a snippet name (`random`, `math`, the builtins above, ...). A failure in
the file names it and the line. See
[`10-advanced-scripting.yaml`](../cmk_up/example-playbooks/10-advanced-scripting.yaml) and
[`hostgen.py`](../cmk_up/example-playbooks/hostgen.py).

#### Script

A top-level `script:` is the same without a file: Python source in the
playbook, run once per load with full Python. Its public names (no leading
`_`, modules it imports excluded) are callable from every snippet as they
are, without an alias:

```yaml
script: |
  def with_disk(services, used):
      return [*services, {"name": "Disk /", "state": "P", "perfdata": f"used={used};80;90"}]
sites:
  v300:
    hosts: |
      {name: {"services": with_disk([], random.randint(50, 99))}
       for name in random_host_names(3)}
```

A name that would hide a snippet name, a builtin or an `imports:` alias is
refused; a failure names the script's line. Two merged playbooks with
different scripts conflict, as any other value given twice. A file is the
better home once the code wants tests of its own.

### Phases

`phases:` is an ordered list instead of `sites:`. Each has `name` (unique),
`description`, `sites`, `actions` and `tour` (see "Tours"). The `sites:` form is one implicit phase
called `main`. The first phase decides versions and site creation. A pause
separates the phases. The only action is `bi_state`: it polls
`aggregation_state` until `verify_timeout`, waiting for the 60 s BI compile
job, and reports the configured aggregation functions and each aggregation's
state.

### Distributed monitoring

`remotes: [name, ...]` on a site. A remote may not be a site of its own, and
only one central may claim it. Remotes share the central's version, are
created before it, and are connected with cmk-dev-site's
`connect_central_to_remote`. Hosts land on a remote through
`attributes: {site: <remote>}`. A connection added to a central that already
existed is journaled and deleted at revert; the certificate stays. `--verify`
checks the connections too.

### Host relations

Checkmk 3.0 (master, the "Relations:" series) relates hosts: so far one kind,
`management` - a management board (`direction: parent`, "is management board of") and
its OS host (`child`). A host lists its relations:

```yaml
srv-01-ilo:
  relations: [{ host: srv-01, direction: parent }]
srv-02:
  relations: [{ host: srv-02-idrac, direction: child, expect: stored }]
```

The public REST API cannot write relations, so cmk-up uses Checkmk's own relation
discovery (Setup > Relation discovery, internal REST API): the hosts get labels
`cmk-up/relation-pair-<n>` (the board's name) and `cmk-up/relation-board-<n>: yes` (on
the board), one scan proposes exactly the declared pairs, and cmk-up accepts those -
everything else the scan proposes is excluded. Rows: `created`, `kept` (already
related), `refused` (Checkmk said no, as `expect: refused` declared) or `failed`.
`--verify` reads the host custom variable `CMK_RELATIONS` (older versions:
`RELATIONS`) of both ends.

- Declaring a relation on one end or on both is the same; both ends must agree on
  `expect`.
- Checkmk refuses (so `expect: refused`): two hosts each claiming to be the other's
  board (the discovery sees a conflict and stores neither), and turning around a pair
  that is already related (`stored_otherwise` - it never overwrites).
- Checkmk does not refuse a second board for an OS host.
- Refused at load time, because no scan can propose it: a self link, a host listed as
  both parent and child, a host that is not a plain host of the same site entry.
- A relation to a host that already existed and was `skip`ped is not proposed (its
  labels were not written): `on_conflict: overwrite`.
- Deleting a host drops both halves (Checkmk), so the revert needs no step of its own;
  relations between pre-existing hosts stay, like every changed object.

### BI, rules, global settings

`bi_config` holds `packs`, `rules`, `aggregations`. An object that exists is
deep-merged under `overwrite`, so one key can enable the shipped
`default_aggregation`. A BI key can be changed but never removed.

A rule is `{id, ruleset, value | value_raw, folder, conditions}` with exactly
one of `value` (repr'd) or `value_raw` (verbatim). It is marked
`cmk-up:rule:<id>`.

`global_settings` is one mapping; cmk-up asks the site (a small program as
the site user, once per site) which config domain owns each variable and
merges it into that domain's file: the core's `etc/check_mk/conf.d/wato/
global.mk` or the GUI's `etc/check_mk/multisite.d/wato/global.mk` ("# Written
by cmk-up", never truncated; needs sudo). A variable the site does not know,
or one of another domain (Event Console, liveproxyd, ...), is an error. They
are written first in a phase, so its rules can pick what a GUI setting
defines (custom icons for `host_icons_and_actions`); the GUI reads the file
per request, and on 3.0 the internal REST API is asked whether it sees the
value. Master's internal endpoint is not used to write: it wants the GUI
form's JSON, where an icon is a set of HTML form variables.

A mapping on both sides is merged entry by entry: new entries are added, one
both declare differently goes by `on_conflict` (`skip` keeps the site's,
`overwrite` the playbook's, `fail` stops). Values are repr'd; YAML has no
tuples, so `{value_raw: "<Python literal>"}` stands for a whole variable or
for any entry inside one:

```yaml
global_settings:
  use_dns_cache: false # core
  user_icons_and_actions: # GUI
    demo_backup: { icon: backup, title: Backed up nightly }
    demo_wiki:
      value_raw: >-
        {'icon': 'notes', 'title': 'Wiki page of the host',
         'url': ('https://wiki.example.com/$HOSTNAME_URL_ENCODED$', '_blank')}
```

The revert gives every variable cmk-up changed its earlier value back, or
removes it when it was not set (then `cmk -O` for the core file). A rule
refused with "does not match any of the available choice types" says that
the value may have to be defined in a global setting first, and which one
where cmk-up knows (`CHOICE_SETTINGS`).

A user takes `fullname`, `password`, `roles`, `contactgroups` (or `contact_groups`), `email`,
`disable_login` and the profile settings as the REST API names them:
`interface_options` (`interface_theme` default/dark/light, `sidebar_position`
left/right, `navigation_bar_icons` hide/show, `mega_menu_icons` topic/entry - 3.0
also `main_menu_icons` -, `show_mode` default/default_show_less/default_show_more/
enforce_show_more, `contextual_help_icon` show_icon/hide_icon,
`navbar_changes_action` slideout_ask/slideout/full_page), `language`,
`temperature_unit` (default/celsius/fahrenheit) and `start_url`. Values are checked when the playbook is loaded and compared by
`--verify`; an existing user follows `on_conflict` like everything else.

`user_profile` (in `defaults:` and per site, the site's deep-merged on top) holds
the same profile settings for every human user of the site: declared ones, with
their own settings on top, and existing ones such as `cmkadmin`, whatever
`on_conflict` says. Automation users are left out. A user whose profile already
matches is `kept`; `--verify` compares every one of them; the revert does not
restore a changed profile. Built in is `show_mode: default_show_more`: menus show
their hidden ("show more") entries. A playbook's `user_profile` merges on top of
it; `show_mode: default` sets it back.

### Acknowledgements, downtimes, comments

What an operator would have done, for views that show it. A host or a service
takes:

| Key        | Meaning                                       |
| ---------- | --------------------------------------------- |
| `acked`    | `true`, or the acknowledgement's comment      |
| `downtime` | minutes from now on, or `{duration, comment}` |
| `comments` | a comment, or a list of them                  |

They need the core to know the object, so they are set after activation,
discovery, BI and (with `--verify`) the verification. Checkmk acknowledges only
a problem: cmk-up first waits, at most `verify_timeout`, until each host or
service to acknowledge has been checked. One that turns out OK (or UP) is a
failed row with Checkmk's answer. `--verify` reads them back through
livestatus: acknowledged, in a downtime, at least as many comments (an
acknowledgement brings one of its own).

The site keys `service_groups: {name: alias}` (members come from a
`service_groups` rule, as with host groups) and `time_periods:` (`name: alias`,
or `{alias, active_time_ranges, exceptions, exclude}` as the REST API takes
them; no ranges: never active, for "out of check period") are created with the
groups, before the rules that name them.

### Conflicts

`on_conflict` is `skip` (default), `fail` or `overwrite`, set in `defaults:`,
per site, or with `--on-conflict`. Under `overwrite`, marked rules are deleted
and recreated and hosts are moved to their folder; nothing is duplicated.
The error under `fail` names the value and the layer that set it.

## Running it

| Option                                                       | Does                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `playbook`                                                   | the YAML file, an http(s):// or sftp:// URL, or the name of a shipped example (`01-minimal`, a unique prefix like `01` does); `-` reads it from stdin; more playbooks after it are merged into it (see Quick start); optional with `--enroll`, `--init` and `--rm`                                                                                                                                                                       |
| `--only-site SITE`                                           | apply this site only; repeatable                                                                                                                                                                                                                                                                                                                                                                                                         |
| `--only-host HOST`                                           | apply this host only, the site's other settings still apply; repeatable                                                                                                                                                                                                                                                                                                                                                                  |
| `--skip FEATURE`                                             | leave out one kind of thing: `agent`, `bi`, `contact_groups`, `dumps`, `global_settings`, `host_groups`, `remotes`, `roles`, `rules`, `shadow`, `users`, `walks`; repeatable, each is reported as skipped                                                                                                                                                                                                                                |
| `--protect SITE`                                             | never stop, remove or re-version this site - not by the revert, not by `--rm`; repeatable                                                                                                                                                                                                                                                                                                                                                |
| `--log-file FILE`                                            | append every line with the wall-clock time, debug lines and request timings included                                                                                                                                                                                                                                                                                                                                                     |
| `--phase NAME`                                               | run this phase only; repeatable                                                                                                                                                                                                                                                                                                                                                                                                          |
| `--list-phases`                                              | print `name<TAB>sites<TAB>description` and exit; needs no omd                                                                                                                                                                                                                                                                                                                                                                            |
| `--on-conflict {fail,overwrite,skip}`                        | overrides the playbook                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `--mock-auth {cloud-sites,created-cloud-sites,always,never}` | when cmk-dev-site-mock-auth runs along; overrides the playbook's `mock_auth:`, see Cloud sites                                                                                                                                                                                                                                                                                                                                           |
| `--demo [MODE]`                                              | a watchable run: `hybrid` (a bare `--demo`), `showcase`, `full`; `off` overrides the playbook's `demo:`; needs Playwright, see Demo mode                                                                                                                                                                                                                                                                                                 |
| `--demo-speed FACTOR`                                        | `--demo`'s typing and pointer speed (2: twice as fast)                                                                                                                                                                                                                                                                                                                                                                                   |
| `--demo-wait SECONDS`                                        | `--demo`: how long to wait for an activation or discovery the GUI started; default 10                                                                                                                                                                                                                                                                                                                                                    |
| `--deploy [MODE]`                                            | cmk-dev-deploy once a site stands: `yes` (a bare `--deploy`) deploys once with `--full` as a step of the run (a `deploy` row), `watch` presses the site window's **deploy** (full, then watch; without the full screen like `yes`), `no`/`off` (default) leaves it to the button; the setup as root happens as on a press; overrides the playbook's `deploy:` and the config file's `deploy`; off with `--verify-only` and `--tour-only` |
| `--seed VALUE`                                               | overrides the playbook's seed                                                                                                                                                                                                                                                                                                                                                                                                            |
| `-n`, `--dry-run`                                            | real probes, every write printed as `~`, nothing changed, no pauses, no verify                                                                                                                                                                                                                                                                                                                                                           |
| `--verify-only`                                              | no install, create or start; replay the generators and compare                                                                                                                                                                                                                                                                                                                                                                           |
| `--tour-only`                                                | no install, create or apply; replay the tours on the sites as they stand                                                                                                                                                                                                                                                                                                                                                                 |
| `--report FILE`                                              | the rows (`phase`, `site`, `kind`, `ident`, `action`, `note`) as a JSON list; written before failed rows turn exit 0 into 3, so look at the `action` values rather than the exit code                                                                                                                                                                                                                                                    |
| `--dump-root DIR`                                            | the zeug_cmk checkout for bare dump names                                                                                                                                                                                                                                                                                                                                                                                                |
| `--config FILE`                                              | read defaults from FILE instead of `~/.config/cmk-up.toml`                                                                                                                                                                                                                                                                                                                                                                               |
| `--enroll FILE`                                              | write this machine as a playbook; honours `--only-site`, `--user`, `--secret`, `--all`, `-n`                                                                                                                                                                                                                                                                                                                                             |
| `--from-crash SOURCE`                                        | with `--enroll`: a crash directory, the support tarball, or a `crash.info`                                                                                                                                                                                                                                                                                                                                                               |
| `--all`                                                      | `--enroll`: include what a fresh site ships                                                                                                                                                                                                                                                                                                                                                                                              |
| `--user`, `--secret`                                         | `--enroll`: REST credentials for every site, default `cmkadmin` / `cmk`                                                                                                                                                                                                                                                                                                                                                                  |
| `--version`                                                  | print cmk-up's version (`(local checkout)` when run from one) and quit                                                                                                                                                                                                                                                                                                                                                                   |
| `--version-info`                                             | versions and locations of cmk-up, the cmk-dev-site it imports, the cmk-dev-deploy of the checkout it starts in, zeug_cmk and Python, then quit                                                                                                                                                                                                                                                                                           |
| `--init [FILE]`                                              | write a playbook to start from; default `scenario.yaml`                                                                                                                                                                                                                                                                                                                                                                                  |
| `--rm sites\|all`, `--hauweg`                                | wipe the machine, see below; `--hauweg` is `--rm=all`                                                                                                                                                                                                                                                                                                                                                                                    |

Switches, each with a `--no-` form (`--keep` / `--no-keep`):

| Switch              | Default | Does                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| ------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--tui`             | on      | the full-screen UI; needs a terminal on both ends                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `--keep`            | off     | leave versions, sites and objects in place at the end                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `--pause`           | on      | wait for a key between phases and once the setup stands                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `--verify`          | off     | read everything back after applying                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `--activate`        | on      | activate changes; off also skips discovery and verification                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `--discovery`       | on      | discover services on hosts with agent data                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `--purge`           | off     | delete the playbook's host folders before applying (never the root folder); once per site, before its first phase, the folders of every phase                                                                                                                                                                                                                                                                                                                                                 |
| `--logs`            | off     | plain mode: tail the sites' logs into the output                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `--privileged`      | on      | do what needs root; `--no-privileged` skips installs, site creation, remotes, dumps, walks, shadow hosts, global settings and agents, and reports each as skipped                                                                                                                                                                                                                                                                                                                             |
| `--foreign-changes` | on      | activate other users' pending changes too; without it such an activation is refused                                                                                                                                                                                                                                                                                                                                                                                                           |
| `--restore-moves`   | off     | move pre-existing hosts that `overwrite` put into another folder back at the end                                                                                                                                                                                                                                                                                                                                                                                                              |
| `--alert`           | on      | terminal bell and desktop notification (`notify-send`) whenever the run waits for you: a pause, the sudo password, the end                                                                                                                                                                                                                                                                                                                                                                    |
| `--verbose`, `-v`   | off     | log every request                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `--complain`        | on      | name what Checkmk could offer to make a step easier, safer or faster to automate (a missing endpoint, a workaround cmk-up needs); once per run each, italic orange in the log and in the findings tab, coloured by kind (a playbook's top-level `complain: false` turns it off, the command line wins): security (needs root), performance (a step slower than it should be, e.g. creating users), robustness, API, UI, dev-only (tools around Checkmk such as cmk-dev-site, not the product) |

`--enroll`, `--init` and `--rm` do not go together; `--from-crash` needs
`--enroll`. `--list-phases`, `--enroll`, `--init` and a `--rm` without a
playbook are always plain. Without a terminal the UI is skipped with a warning.

**Config file.** `~/.config/cmk-up.toml` is a flat table of the fourteen
switches (as booleans) plus `user`, `secret`, `on_conflict`, `dump_root`,
`mock_auth`, `deploy` and `editor` (config file only: the command the playbook link
starts, see The UI).
Unknown keys are errors. A missing default file is ignored; a missing
`--config FILE` is not.

```toml
keep = true
tui = false
on_conflict = "overwrite"
dump_root = "~/zeug_cmk"
editor = "zed"
```

**Precedence.** Command line (what was actually typed) beats the playbook
(`defaults:` and site keys) beats the config file beats the built-in default.
Error messages name the layer that decided.

**Pauses.** After the sites stage when anything was built and the playbook has
phases; after every phase but the last; always once at the end. Skipped with
`--no-pause`, `--dry-run`, `--verify-only`, or without a terminal. In plain mode the
final pause takes Enter (revert and finish, or finish with `--keep`) or `k` + Enter
(keep everything); between phases Ctrl-C aborts - and reverts too, unless `--keep`.

**Exit codes.** 0 ok; 1 playbook or arguments (also a written playbook that
does not load back); 2 site (does not answer, authentication, omd missing,
version mismatch, `--rm` survivors); 3 apply failed or a conflict under
`fail`; 4 verification failed; 130 interrupted.

**Timeouts.** REST requests 120 s with one retry for GETs (activation restarts
apache); `verify_timeout` (180 s) for site start, activation, discovery and
the BI poll; sudo refreshed every 240 s.

**Verify waits.** It first forces a check of every declared service and of
each host's `Check_MK` service (`SCHEDULE_FORCED_SVC_CHECK` through `lq` as
the site user, one command per service: the CMC ignores
`SCHEDULE_FORCED_HOST_SVC_CHECKS`; best effort, skipped with
`--no-privileged`), then polls every 4 s, up to `verify_timeout`, for results
newer than the phase's last activation (passive and shadow services: any
result), forcing the hosts still waiting again every 12 s. A service the core does not have at
all is given 20 s, host relations 30 s. A node's service that a
`clustered_services` rule moved is looked up on its cluster.

## Revert, keep, and what is never restored

The revert runs on normal exit, on error and on Ctrl-C, unless `--keep` (or
Ctrl-K in the UI). Order:

1. Objects created on sites that already existed are deleted: rules, BI
   aggregations, BI rules, BI packs, clusters, hosts, folders, users, roles,
   contact groups, host groups, service groups, time periods, host tag groups;
   then one activation per site. Before them, acknowledgements, downtimes and
   comments on hosts the run did not create (the others go with their host):
   by host and service, so one set by hand on the same object goes too.
2. Site connections the run created are logged out and deleted.
3. Global settings cmk-up changed get their earlier value back (or go), in
   both `global.mk` files; `cmk -O` after the core's. Then files created on
   existing sites (the shadow `.mk`) are removed, `cmk -O`.
4. Created sites: `omd -f rm --kill --apache-reload`.
5. Sites the run had to start: `omd stop`. Then the `cmk-dev-site-mock-auth` it
   started, if any.
6. A `check-mk-agent` package the run installed: `dpkg -P`.
7. Installed versions no site uses any more are removed: `dpkg -S` finds the
   package, `rm -rf /omd/versions/<dir>` goes first (the package's postrm
   would walk a full tree one shell per directory), then `apt-get purge -y
<package>` with its output streamed. The version that was `default`
   before the run is restored with `omd setversion`.
8. A sudoers rule installed for cmk-dev-deploy is removed when its site is.

Never restored: objects that were only updated or merged,
the decision of a new site's trial mode selection,
purged folders, staged dump and walk files on existing sites, rules that
`overwrite` deleted, the default host's agent registration. A version a
remaining site still uses is kept and says so.

## The UI

Title: `cmk-up · <playbook>`. Subtitle: keeping everything, or revert on
shutdown. The bottom line shows how many async tasks run (hover: every one,
grouped) and the version as `--version` prints it (hover: what
`--version-info` lists). Tabs: **log** (10,000 lines, stops following once you
scroll up), **findings** (with `--complain`), **demo** (with `--demo`) and one
tab per site once it is up; the table of rows is printed when the app ends
(and `--report FILE` writes it as JSON). Right column: **Status**; the keys
are in the help panel (`h`).

**Findings.** With `--complain` (the default) cmk-up says, once per run each, what
Checkmk could offer so that a step needs no workaround: a missing REST endpoint,
a write that needs root, an answer that has to be guessed. Each is a line in
italic orange in the log (marked `✎`) and a line in the **findings** tab, coloured
by kind, with a legend below (the tab says how many: `findings (5)`): security (needs root), robustness, performance,
API, UI, dev-only (tools around Checkmk such as cmk-dev-site, not the product).
Performance findings come from a time budget per step (seconds per step plus
seconds per item: creating users, activating changes, discovery, `omd create`,
installs, ...); a step over its budget is named with what it should take and what
it took. A site's step findings appear only when the whole site setup (everything
before verification) took more than 15 s. Time at the sudo prompt does not
count, and nothing is timed with `--demo` (it types). `--no-complain`, or
`complain: false` at the top of the playbook (the command line wins), turns it
off; plain mode has the log lines only.

A **feedback** button at the right end of the header opens a dialog with three
ways to reach us: the Slack channel #cmk-up, a Gerrit change for check_mk
(read `packages/cmk-dev/AGENTS.md` first) and @Frans on Slack. A plain click opens a link; Esc or
**close** shuts the dialog.

Dialogs: between phases a pause dialog offers **continue** (as Enter) and **not
yet** (as Esc; the pause stays, Enter still continues). When steps fail, a red
problem dialog comes up before the next pause: what went wrong and what it means
for the run; **ok** or Esc closes it, the details stay in the log tab and the
Status tree. With `--demo` a green dialog says the playbook finished, one line
per site, before the final pause. Ctrl-Q and Ctrl-K work in all of them.

The Status box starts with the playbook's name as a link: a click (or `e`)
opens the file in an editor, detached from the TUI - the config key `editor`,
else `$VISUAL`, else `$EDITOR`, else `xdg-open`. A terminal editor such as vim
cannot run detached and is refused with that hint. The playbook was read at
start; edits count on the next run.

Below it the Status box is a tree: one node per stage (`setup`, `<site>`, or
`<phase> / <site>`), a group per kind with `done/total`, a box per item. Up to
200 items per group are drawn, the rest are counted; bulk rows are counted,
not drawn. Its border shows the elapsed time, turns yellow while paused and
green when finished. Every stage, group and box that took a second or more
carries its duration, mm:ss, at the right edge: the time between the rows that
reached it, pauses and password prompts excluded, the revert's rows not counted. The top line is what runs right now, up to three lines,
with the seconds it has been running. The bottom says "click a status item
for more info" until you do; then it shows the item's last six rows and
follows new ones.

**What a long step shows.** cmk-dev-install's step names ("Remove
package...", "Install package...", "Verify hash...") appear the moment the
step starts, prefixed with the version and followed by what the step hides;
downloads draw a bar. apt-get's output is captured by cmk-dev-install and
arrives when the command ends, as debug lines (`d`). Every command cmk-up
starts is a debug line too (`$ ...`). An install of a fresh version is
mostly `apt-get install`: dpkg unpacks some 70,000 files, then the package's
postinst byte-compiles the whole tree in one process - minutes, not a hang.

| Glyph              | Meaning                                          |
| ------------------ | ------------------------------------------------ |
| `☐` dim            | planned, not done                                |
| `☑` green          | done                                             |
| `☑` blue           | already so before the run: skipped, kept, reused |
| `☒` red            | failed                                           |
| `✓` / `✗`          | a verify item                                    |
| box unticked again | the revert removed it                            |

| Key                                        | Does                                                                                          |
| ------------------------------------------ | --------------------------------------------------------------------------------------------- |
| Enter, Space                               | next step, between phases only; at the end it only reminds you of Ctrl-K / Ctrl-Q             |
| Esc                                        | between phases: closes the pause dialog to look around; Enter still continues                 |
| Ctrl-Q                                     | leave, revert first (at an earlier pause or mid-run: abort at the next step, then revert)     |
| Ctrl-K                                     | leave, keep everything                                                                        |
| Ctrl-Z                                     | suspend cmk-up to the shell (`fg` brings it back), also in the sudo password dialog           |
| Ctrl-C, Ctrl-Q in the sudo password dialog | leave at once: the run stops there and reverts what it created, without asking for root again |
| k                                          | toggle keep at the end                                                                        |
| d                                          | toggle debug lines                                                                            |
| /                                          | filter the log; Esc clears                                                                    |
| l                                          | log tab                                                                                       |
| s                                          | next site window                                                                              |
| R, A, C, S                                 | the site window in front: omd restart, omd restart apache, cmk -R, omd stop or start          |
| D                                          | the site window in front: deploy on or off, with the watch/full checkboxes as set             |
| e                                          | open the playbook in an editor (same as clicking its name in the Status box)                  |
| a                                          | add a playbook to the session, while paused (same as **+ add** in the Status box)             |
| h, ? (F1)                                  | help panel: every key of the focused widget and of cmk-up, with the command behind it         |
| Ctrl-P                                     | command palette: search every action, and every site window control by site                   |

With the log tab in front, the capitals only say so. With
`--no-pause` the app leaves by itself when the run ends.

**Help, where you look for it.** Every button, checkbox, pane, tab and the
status parts have a tooltip (hover): what it does, then the exact command
(`$ sudo -n su - v300 -c 'cmk -R'`), who it runs as, and where its output
goes. The texts are built from the same argv the control runs, so they say
what really happens. The help panel (`h` or `?`, F1 where the terminal passes it on; not in the filter) lists each
key with the same text; Ctrl-P finds any of them by name, e.g. `v300: cmk -R`.
The site log
pane's subtitle is its `tail` command, and the deploy pane's subtitle is the
cmk-dev-deploy command line while it runs.

**sudo.** A dialog asks once ("sudo password (for sites/versions/deploy)",
"(needed only once, then kept alive)"; three tries, Escape counts as a wrong try). The password is
used for `sudo -S -p '' -v` only and refreshed every 240 s; commands run with
`sudo -n`. It is asked for before every privileged step, on cmk-up's own
screen, so no child process ever prompts behind the UI. In plain mode sudo
prompts itself and is kept alive the same way. A dry run asks for no sudo.

**Without a terminal** (cron, CI, another program driving cmk-up): with
`SUDO_ASKPASS` set, sudo runs as `sudo -A` and asks that helper, which prints
the password. Without it, a live timestamp or a NOPASSWD rule is used if there
is one; otherwise the first privileged step stops the run with that hint,
instead of letting a child fail on a missing terminal. `--no-privileged` avoids
root altogether: what needs it is left out and reported as skipped.
cmk-dev-site's own sudo calls inherit `SUDO_ASKPASS`; whether they use it
without `-A` is up to sudo.

**Adding a playbook.** While the run is paused - between phases or at the
final pause - **+ add** next to the playbook's name (or `a`) opens a dialog: a
file browser for the playbook, starting in the current directory with its
folders and YAML files (**⬆ ..** or Backspace goes up), or its path typed in,
`on_conflict` and verify. **add** applies it right there, like the run's own playbook but without
pauses: versions and sites it needs are installed and created, its phases run,
then the pause goes on. The session's command line applies to it as well
(`--seed`, `--skip`, `--no-privileged`, `--only-host`, `--only-site`; not
`--phase`, whose names are the run's own playbook's). What it creates is
reverted with the rest; a failure is a dialog, and the session stays as it is.

**A changed playbook.** The session watches every file its playbook read (the
playbook, its `include:`s and `imports:`). When one changes, a notice says so,
and at the final pause a dialog shows the diff: **apply** re-runs the playbook
on the sites as they stand, with the session's command line (`--phase`,
`--only-site`, `--skip`, `--no-privileged`, ...) and `on_conflict: overwrite`
preselected, so changed rules and hosts converge; **not now** leaves it. Not
between phases: the run would go on with the old version's later phases and put
back what the new one changed. An edit undone before the pause is no change.
What the new version no longer declares stays until the revert; a file it reads
anew (an added `include:`) is watched from then on. A playbook from stdin or a URL
is not watched, nor one added with **+ add**.

Above the diff the dialog says what a re-run does with each change, site by
site: `✓` applied (`+user blue`, `~rule lvl`; a changed host or rule converges
with `overwrite`, `skip` keeps what stands), `⚠` ignored on a standing site
(`omd_config`, `preset`: only `omd create` takes them; `demo`, `deploy`,
`mock_auth`, `complain`: read when cmk-up starts), `✗` refused (a standing
site keeps its version), `+` a new site is created - a renamed site is one, and
the old one stays - and `-` dropped: it stays until the revert. Phases say so
too (`+ new phase`, `~actions`, `~tour`). It compares the files as written: a
generator counts as one change, and an include on its own, its lines headed by
its file name; a site that is not a mapping yet (half typed) is a `✗`.

Applying does not stop a running cmk-dev-deploy: the playbook's activations and
restarts (and a `keep_updated` version's `omd update`) would happen beside it.
While one runs, the dialog says so and offers **hold cmk-dev-deploy meanwhile**
(ticked): it stops before the apply and, once the playbook is applied, goes on
as it was - watching, or one deploy - without `--full` (cmk-dev-deploy goes by
content, so a plain deploy catches up); not if you started it again meanwhile.

**Site windows.** Once a site answers, its tab appears; when the site's setup
is complete, the tab comes to the front. Every other site installed on the
machine gets a tab as well once the sites are built, to watch its logs and use
its buttons and deploy; its top line is the plain URL, since cmk-up knows no
credentials for it (only in the full screen, not in a dry run or with
`--no-privileged`). A playbook site's top line is the same as in the outcome box: `open v300 in browser: <url> (creds: cmkadmin / cmk, red / ...)
(right-click to copy)` - the REST user, then every playbook user with a
password and without `disable_login`. The URL and each login are links that log
in (`check_mk/login.py?_login=1&_username=...&_password=...`: a development site
gets the global setting `enable_login_via_get`, werk 14261; elsewhere the login
form says "Method not allowed";
the URL takes the first login); a click opens it, a right click copies it (OSC 52
to the terminal, plus `wl-copy` or `xclip` when there is one). Its log is `sudo tail -n 20 -F`
over `var/log/web.log`, `var/log/apache/access_log`,
`var/log/apache/error_log`, `var/log/cmc.log` and `var/log/nagios.log`
(the missing ones are waited for), each line marked with its source, lines
matching `sidebar_|ajax_sidebar_` dropped. Above the log: buttons **omd
restart**, **restart apache**, **cmk -R** (as the site user), **omd stop**, coloured
apart from the rest because they run a command on the site.
One command at a time per site; its output lands in that window. When deploy is
possible the window is split top to bottom: site logs above, cmk-dev-deploy
below, each under its own row of buttons. The deploy log stays folded until the
first deploy; click its title to fold or unfold it. It keeps its height (16
rows) when the terminal is resized; the site log takes what is left. The bar
between the deploy buttons and the deploy log and the one left of the right
column can be dragged with the mouse to resize. **save to file** (in either row)
dumps a pane's plain text to `cmk-up-<site>-<pane>-<timestamp>.log` in the
current directory - a fixed name, for debugging. **clear log** (in either row)
empties its pane. After
`omd stop` the tab reads `<site> (down)` and keeps what it logged, the
button reads **omd start**, and deploy refuses until the site runs again; a
start or restart brings the tail back. A site that was stopped before cmk-up
came is shown down from the start. The tab also counts the warnings and errors its logs
showed, in bold: `v300 (24w/3e)`. Each log by its own format: web.log's
numeric levels, 5xx answers in access_log, apache's `[...:error]`/`[...:warn]`,
cmc.log's syslog levels, nagios.log's `Error:`/`Warning:` (not its alerts).
The site log's **clear log** resets the count. The tail shares cmk-up's terminal session on
purpose:
sudo's ticket is per terminal, and in a session of its own `sudo -n` would only
say that a password is required.

**Deploy.** When the site's `checkout:` (else the current directory) is inside a
git checkout whose
`defines.make` has the site's `BRANCH_VERSION` and which has
`scripts/cmk-dev-deploy.py` and `.venv/bin/python3`, the window gets a second
row of controls and, once **deploy** is pressed for the first time, a second
pane. Otherwise the first row ends in a dim `no deploy: ...` saying which of
these is missing (no Checkmk checkout here, another branch, no launcher or
venv). **deploy** runs
`scripts/cmk-dev-deploy.py --site <site> -v` with the checkout's
`.venv/bin/python3`, as you (the tool refuses root), unbuffered, in its own
process group, and streams its output into that pane; `-v` because on a pipe
cmk-dev-deploy would otherwise hide bazel's output and its skip reasons. The
checkboxes are modifiers: the button always deploys once first; **watch** (on by
default) then starts `--watch` - which only polls and would not deploy at its
start -, without it the tool ends after that one deploy; **full** (on by default) adds `--full` to the first deploy: the clone is recreated
and everything since the site build is redeployed, incremental state cleared.
The watch only starts when that first deploy exits with 0 (deployed) or 2 (deployed,
a service failed to restart); any other exit ends the sequence and the pane's
subtitle shows the code.
One cmk-dev-deploy per site: while it runs the button says **stop deploy** and the
checkboxes are frozen. It stops with SIGINT (SIGTERM after eight seconds), when
the site stops, when the button is pressed again, and when the app leaves; when
it ends on its own the button says **deploy** again, in red if it exited
non-zero, until the next press. It is not restarted. Right
next to the deploy buttons a line says what it does: **deploying**, a red light
sweeping over it, while it actually deploys (the first, one-off deploy, and every
`Deploy cycle #n` of the watch), **watching** in dark cyan while it waits for
changes, a grey **not deploying** otherwise; the Status box's top line adds
`<site>: deploying…`. Of its output only those two markers are read.
When a deploy is through (deploying turns into watching, or the deploy ends
with 0) the row lights up green, the site's tab blinks for two seconds and the
terminal bell rings (not with `--no-alert`).

`--deploy=watch` presses **deploy** for you once a site's first phase is
through; `--deploy=yes` runs a single full deploy as part of the run instead,
its output in the Log. The playbook's top-level `deploy:` and the config file's
`deploy` say the same (command line > playbook > config file; YAML's bare
`yes` and `no` are booleans and taken as `yes` and `off`).

**redeploy** deploys and builds again everything the checkout changes since the
site build, without recreating the clone. cmk-dev-deploy decides by content and by
its own record of what it deployed (`/var/tmp/cmk-dev-deploy/<site>/deploy_state.json`),
never by mtime - touching a file changes nothing. redeploy stops a running
cmk-dev-deploy, drops that record through the tool's own `delete_state()` (run with
the checkout's venv), deploys once and starts the watcher again if **watch** is
ticked.

**rebase checkout onto site** (right of **redeploy**) rebases the
checkout onto the commit the site's build was made from
(`/omd/versions/<version>/share/doc/COMMIT`), in a dialog that shows git's output,
stderr in red, and a spinner with the git command that runs:

```
git fetch origin "$BASE"
git show -s --date=format:'%Y-%m-%d %H:%M:%S' "$BASE" --format="Rebasing onto: ..."
git rebase --onto "$BASE" "$(git merge-base HEAD @{upstream})"
```

Before it asks (**abort** / **go ahead**) it checks that no rebase, merge or
cherry-pick waits to be finished, says "already there" when the checkout's own
commits sit on that commit, and predicts conflicts with `git merge-tree` (a
prediction: go ahead stays possible). A rebase that stops on a conflict offers
**abort rebase** or **keep it, I'll handle it**. No `-i`: a todo list needs an
editor, and the TUI owns the terminal. Refused while cmk-dev-deploy runs, which
would deploy a half-rebased tree. Uncommitted changes are git's to refuse.

Whether a cycle put the Vue bundle into the site is a question for the site, not
for the log: `find /omd/sites/<site>/share/check_mk/web/htdocs -newermt '<cycle
time>'`. Nothing there means the bazel step installed nothing, whatever its
summary line says (seen 2026-09-24). For Vue work `--frontend` (Vite) is the
intended path.

cmk-dev-deploy needs two things only root can make: `/omd/dev-versions` owned
by you and a sudoers drop-in `<you> ALL=(<site>) NOPASSWD: ALL`. Without a
terminal it cannot ask for them. So the first press checks for both the way
the tool does, and if they are missing asks the tool for its own
administrator script, shows it in the window and runs it with cmk-up's
sudo; the press is the consent. The drop-in is removed by the revert when the
site is; `/omd/dev-versions` stays (a site may run from it; cmk-dev-deploy's
`--purge` is the way back).

**Plain mode.** `--no-tui`, or any redirect: every line carries an `mm:ss`
stamp; child stdout is cyan `name>`, stderr magenta `name!`; the spinner is
put away while a child runs so nothing is painted over a prompt. `--logs`
tails the site logs into the output as `<site> <log>> ...`. Typed-ahead input
is flushed before every prompt.

## Writing playbooks from what exists

**`--enroll FILE`** reads the machine's versions and sites and each site's
configuration over REST (`--user` / `--secret`, default `cmkadmin` / `cmk`;
`--only-site` narrows it) and writes the playbook that rebuilds them. Users
get the password `cmk-up-enrolled` and their profile settings where they differ
from a fresh site's; role permissions are the difference to the base role. Left out unless `--all`: builtin roles, the stock users
`agent_registration` and `automation` and the enrolling user, the contact
group `all`, the shipped rules, the sample BI pack, stock global settings.
The header lists what was **not** enrolled: host relations (the REST API does not
show them), service groups, time
periods, passwords, host tag groups, auxiliary tags, notification rules, site
connections, two-factor enforcement, non-password authentication, dropped
user attributes, cluster hosts, walk files, disabled rules (enrolled as
enabled), unreachable sites. Global settings come from both `global.mk` files;
what holds a tuple is written as `value_raw`.
Replicated connections become `remotes:`. The file is made executable with
the uvx shebang, loaded back as a self-check, and printed instead with `-n`.
Reading global settings needs sudo.

**`--enroll FILE --from-crash SOURCE`** builds the playbook from a Checkmk
crash report instead: a crash directory
(`var/check_mk/crashes/<type>/<uuid>/`), the tarball packed for support, or a
`crash.info`. Only `crash.info`, `agent_output` and `snmp_info` are
unpacked (by name, next to the tarball, 256 MiB each at most; an empty member
counts as missing). The site is named `crash_<first 8 characters of the id>`
and runs the report's core (`omd_config: {CORE: ...}`). The header states the
tier:

| Tier | Meaning                                                                                                                                                                                                                                                                                                                        |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 1    | a reproduction: the agent data is in the report (`agent_output` holding the crashing section → `agent_dump:`, or `snmp_info` in walk format → `snmp_walk:`)                                                                                                                                                                    |
| 2    | a likely reproduction: the crashing section is rebuilt from the string table the report kept (`section`, `section_content`, or the locals `info` / `string_table`) as `<<<section>>>` agent output, appended to `agent_output` when that lacks it (piggyback, special agent); SNMP sections delivered that way are best effort |
| 3    | the report keeps only the parsed section: the host comes up without it, the parsed section is written for reading                                                                                                                                                                                                              |
| 4    | GUI, JavaScript, REST API crashes: the site, the user, the request; a crash while saving a rule also brings the rule (`ruleset` = `varname`, its folder, the explicit hosts as condition and as hosts, the value from the locals)                                                                                              |
| 5    | the version and the exception; this crash type carries no reproducible state                                                                                                                                                                                                                                                   |

Files the playbook needs are written next to it as `<playbook stem>.<host>.agent_output`
(and `<stem>.<host>.section.txt` for reading), referenced as `./...`; `-n`
prints the playbook and writes none of them. The header also carries the
exception, the full traceback (`local override` marks frames under `local/`),
version, edition, core, OS and Python, the crash time and the original site,
host, service, item and plugin, the page URL, method, referer and user agent
for GUI crashes, every other report field under "Also in the report", and the
crash.checkmk.com link. After the YAML, commented out: the recorded check
parameters as a `rules:` example with `checkgroup_parameters:TODO` (the
ruleset is not in the report), a `special_agents:<name>` rule for a special
agent crash, the innermost frame's locals, and a GUI request's form
variables. A path inside a site the user cannot read is refused
with the copy-out command; nothing is read through sudo.

**`--init [FILE]`** (default `scenario.yaml`) writes the reference shown
above, executable, refuses to overwrite, loads it back, prints with `-n`.

## Wiping the machine

`--rm sites` removes every site; `--rm all` (or `--hauweg`) every version and
the tree as well. Without a playbook that is the whole run, always plain; with
a playbook it runs first and the plan is built against what it leaves. There
is no confirmation: the flag is the consent.

Per site: `omd stop` (errors ignored), then `omd -f rm --kill --apache-reload`
with the exit code checked. Then a sweep of what a refused removal leaves
behind: the tmpfs is lazily unmounted, the `/etc/fstab` line dropped, user and
group deleted. Then the survivors are checked (mount, fstab, user, group,
directory); if anything is left the run stops with exit 2 ("these sites are
not gone: ... - the versions stay until they are"). With `all`: every version
but `default` is removed, leftover edition packages are purged (`check-mk-*`
patterns that spare `check-mk-agent`), then `rm -rf /opt/omd/versions
/opt/omd/sites /omd /opt/omd`. The report says **deleted**; the removal is
never reverted.

## Example playbooks

Every file in [`cmk_up/example-playbooks/`](../cmk_up/example-playbooks/) is executable and starts
with the uvx shebang. The wheel ships them too (under `cmk_up/example-playbooks/`), so any
install runs one by name: `cmk-up 01-minimal`, or a unique prefix, `cmk-up 01`. A file of
that name in the current directory wins. Paths work as before:
`cmk-up packages/cmk-dev/cmk_up/example-playbooks/01-minimal.yaml`, or
`./packages/cmk-dev/cmk_up/example-playbooks/01-minimal.yaml`.

| File                                                                                                                 | Shows                                                                                                                                   | Try                                                        |
| -------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| [`01-minimal.yaml`](../cmk_up/example-playbooks/01-minimal.yaml)                                                     | cmk-dev-install and cmk-dev-site in one file that takes itself back                                                                     | plain, or `--keep`                                         |
| [`02-generators.yaml`](../cmk_up/example-playbooks/02-generators.yaml)                                               | hosts and services from Python expressions, one seed, one scenario                                                                      | `--seed 7 --keep`                                          |
| [`03-versions.yaml`](../cmk_up/example-playbooks/03-versions.yaml)                                                   | three versions side by side, 2.4 to master, and a date bound (`disabled`)                                                               | `--keep`, or `--dry-run` for the plan                      |
| [`04-distributed.yaml`](../cmk_up/example-playbooks/04-distributed.yaml)                                             | one central, two remotes, hosts monitored from where they belong                                                                        | `--keep --verify`                                          |
| [`05-reschedule.yaml`](../cmk_up/example-playbooks/05-reschedule.yaml)                                               | CMK-38969 / werk 22458: what "reschedule" means, one host per answer                                                                    | `--keep`, then hover the reschedule icon                   |
| [`06-dumps.yaml`](../cmk_up/example-playbooks/06-dumps.yaml)                                                         | real services from the agent outputs and walks `use-dump` installs                                                                      | `--keep` (needs sudo)                                      |
| [`07-bi-phases.yaml`](../cmk_up/example-playbooks/07-bi-phases.yaml)                                                 | SUP-30030 in two phases: a frozen aggregation keeps its function                                                                        | `--keep`, `--list-phases`                                  |
| [`08-everything.yaml`](../cmk_up/example-playbooks/08-everything.yaml)                                               | every feature once, commented: the reference to copy from                                                                               | `--keep --verify`, or `--phase break --only-site v300`     |
| [`09-service-kinds.yaml`](../cmk_up/example-playbooks/09-service-kinds.yaml)                                         | `transport: custom_check`, `state: P` from perfdata levels, passive with `freshness`, a rule with `conditions`, `verify_timeout`        | `--keep --verify`                                          |
| [`10-advanced-scripting.yaml`](../cmk_up/example-playbooks/10-advanced-scripting.yaml)                               | generators from a separate, doctested Python file ([`hostgen.py`](../cmk_up/example-playbooks/hostgen.py)) and an inline `script:`      | `--dry-run`, then `python3 -m doctest -v hostgen.py`       |
| [`11-relations.yaml`](../cmk_up/example-playbooks/11-relations.yaml)                                                 | host relations: board and OS host from either side, one board for several hosts, across sites, a second board, and what Checkmk refuses | `--keep --verify`                                          |
| [`12-include.yaml`](../cmk_up/example-playbooks/12-include.yaml)                                                     | `include:` of another example, a host of it `disabled`, one added                                                                       | `--keep --verify`, or `cmk-up 09-service-kinds 12-include` |
| [`13-demo.yaml`](../cmk_up/example-playbooks/13-demo.yaml)                                                           | a setup to watch: `demo:` in the playbook, groups, a user, hosts and BI in the GUI                                                      | plain, `--demo=full`, or `--demo=off`                      |
| [`14-clusters.yaml`](../cmk_up/example-playbooks/14-clusters.yaml)                                                   | a cluster of two nodes and a host group, both made of rules                                                                             | `--keep --verify`                                          |
| [`15-cloud.yaml`](../cmk_up/example-playbooks/15-cloud.yaml)                                                         | a cloud site, with cmk-dev-site-mock-auth running along                                                                                 | `--keep`                                                   |
| [`16-tour.yaml`](../cmk_up/example-playbooks/16-tour.yaml)                                                           | a UI ticket: acknowledgements, a downtime, comments, a service group, then a tour of All hosts                                          | `--keep`, then `--tour-only`                               |
| [`partner-day-2026-views-and-relations.yaml`](../cmk_up/example-playbooks/partner-day-2026-views-and-relations.yaml) | a showcase: three chassis, one with a failing board, relations added live                                                               | `--keep --purge`                                           |

`repro-SUP-23138.yaml` and `repro-SUP-30030.yaml` in the project root are the
two support-case reproductions the tool was built for. They are not in this
repository.

## How it works

- **REST first.** Objects go through the REST API at
  `http://localhost/<site>/check_mk/api/1.0` with `Bearer <user> <secret>`;
  `ETag` / `If-Match` for updates; the payload shapes follow
  `tests/testlib/openapi_session.py` (read, never imported). Verification
  reads services back with one livestatus query per site.
- **Files through one sudo call.** Dumps, walks, `global.mk` and the shadow
  file are collected and written in one `sudo su - <site> -c "bash -s"` with
  base64 content on stdin; `global.mk` is parsed as the `key = literal` lines
  Checkmk writes (never executed), and read with a missing-file sentinel so
  a sudo failure can never truncate it.
- **Backends as child processes.** cmk-dev-install and cmk-dev-site run in
  children through `Log.run`, their output streamed and stripped of control
  codes; `\r`-updated progress becomes one status line or a bar. The tool
  imports cmk-dev-site's private module on purpose (there is no public API).
- **Identity anchors.** Hosts live in the playbook's folder (default
  `/cmk-up`); rules carry `cmk-up:<host>:<kind>[:<suffix>]`,
  `cmk-up:folder:<folder>:<ruleset>` or `cmk-up:rule:<id>` in their
  description. That is how a re-run finds its own objects and how `overwrite`
  converges. Renaming the tool must never rename them. The tool was called
  check-up until 2026-09-24 and renamed without compatibility: rules and
  folders a check-up run left on a site are not recognised.
- **Planning first.** `Inventory` (unprivileged: `omd versions`, `omd sites`)
  plus the playbook give a `SetupPlan` before anything runs, which is why the
  Status box knows every item in advance and why plan errors are printed
  before the screen.
- **What needs sudo:** installs, site creation and removal, `omd start/stop`,
  `global_settings`, `transport: dump`, walks, shadow hosts, the agent, the
  site log tails, `cmk -R`. Everything else is REST.
- **Liveness** is probed over HTTP (`GET /version`), never `omd status`: a
  gone site answers 404 from Apache, a stopped one 503 from Checkmk. HTML
  error pages are shrunk to their `<title>`.

## Limits and backlog

- Header-form `cached` is CMC only; the raw edition hardcodes `cached_at` 0.
- `customer` (managed edition) is not handled.
- BI bodies are passed through unvalidated.
- `keep_updated` updates an existing site for good: the revert cannot downgrade it.
- Global settings of domains other than core and GUI (Event Console,
  liveproxyd, ...) are refused.
- Open in `ideas.md`: fix permissions using ACL where possible; Assertions
  (per phase); "fix: --verify"; "fix: auto-discovery". The shebang of written
  playbooks pins no version (`uvx cmk-up`); pin `cmk-up>=` when the schema
  grows.
- Roadmap from the assessment against "automated site-provisioning
  playbooks": A dependencies outside the site (OpenLDAP, a mail sink, Samba AD
  in podman); C `vars:` / `--var`, `extends:`, `--diff`; D full
  restore via `omd backup` / `restore`; E parallel sites and triggered checks;
  F the rest of the scratch test suites into the repository; G assertions per phase,
  `secret: auto` (reading `automation.secret` via sudo), agent containers, a
  package split. B (distributed) is done.
- Auto-creating referenced objects (an undeclared contact group) is not done.
- Not verified live on this machine (sudo has no password-less path here):
  a fresh version's install, create and revert; a flapping run; the distributed
  run; the reschedule demo on CMC; the real site tails, `omd restart` and the
  deploy watcher; `--rm` for real.
- Shadow hosts need the CMC.
- `--enroll` writes every enrolled local service as `passive: true`: the core
  reports Checkmk services with `check_type` 1, and that is what the enroller
  reads. A replay turns them into custom checks.
- Playbooks written before 2026-09-24 carry a `cmk-check-up` shebang. Fix the
  first line by hand.

## Development

- One file, `cmk_up/cli.py` (plus the shared frame in `cmk_up/frame.py`, the
  frame and widgets from `trickkiste.tui_widgets`), run with `.venv/bin/cmk-up`
  from a check_mk checkout. No optional or lazy imports. Line width 100.
  Checked by Bazel like the rest of the repo (see `packages/cmk-dev/AGENTS.md`).
- Conventions: never rename the identity anchors; playbook keys use
  underscores; version keys are quoted; the term is "phases", not "stages";
  mode switches (`--dry-run`, `--verify-only`, `--all`, `--list-phases`) have
  no `--no-` form; `removed` stays out of the done-actions set because a
  removal unticks a box in the revert; "deleted" is `--rm`'s verb.
- History: `plan.md` holds the design notes and the Checkmk findings made on
  the way, `worklog.md` every prompt with its questions and answers,
  `prompts.md` the prompts alone, `ideas.md` the owner's list. None of them is
  in this repository.
- Tests: `cmk_dev_tests/cmk_up/test_cmk_up.py` (pytest, run by
  `bazel test //packages/cmk-dev:cmk_up_unit`). The older sixteen scratch suites (about 600
  checks: demos, visible output, TUI, enroll, flapping, revert of versions,
  dev-site steps, service classes, distributed, stopped sites, flags, crash
  reports, init, rm, prepare, site windows) lived in a session scratchpad and are
  not in the repository; moving the rest in is roadmap item F.
- `--report FILE` gives the machine-readable result; `--dry-run --no-pause
--no-tui` is the smoke test for every demo (strip the stamps with
  `sed -E 's/^[0-9][0-9]:[0-9][0-9] //'` before diffing).
