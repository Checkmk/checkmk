# Validating the Windows binary against a local Oracle host

Testing over the network (build node → DB host over TCP, see the [README](../README.md)) never touches the host-local paths a co-located agent uses: local `sysdba`/bequeath connections and registry-based instance discovery (`HKLM\SOFTWARE\ORACLE`).
To cover those, run the Windows test binaries **on** a Windows Oracle host and point them at the host's own DB — by host name, not `localhost` (see below).

## Automated: `run.ps1 --remote-host`

`run.ps1 --remote-host` (also `-R`) builds the test binaries on the current Windows node, ships the component tests `test_ora_no_db`, `test_ora_discovery` and `test_ora_with_db` plus `tests/files/` and `runtimes/` to the Oracle host over SSH, and runs them there against the host's own DB. The script it generates for the host puts the client installed in `ORACLE_HOME` on the `PATH`, but the DB tests put the shipped Instant Client from `runtimes/` before it.
`CI_ORA2` (mandatory reference endpoint) connects as `system`; `CI_ORA1` (optional second endpoint) connects as `sys` with the `sysdba` role. The endpoint-iterating tests run against both; the explicit-sysdba test requires the second one. The registry-discovery tests need no endpoint — they run whenever a local Oracle installation is detected on the machine.

Endpoints use the DB **host name**, not `localhost`: the listeners bind the host address rather than loopback, so a `localhost` connection is refused (ORA-12541).

The Jenkins job `winagt-test-mk-oracle.groovy` runs this. It requires the VM and credentials below.

It is driven entirely by environment variables. Only the password is always required, and the defaults describe the ORACLE-WIN-CI VM:

| Variable                   | Default                         | Meaning                                                                     |
| -------------------------- | ------------------------------- | --------------------------------------------------------------------------- |
| `CI_ORA_WIN_TEST_PASSWORD` | —                               | DB password for `system`/`sys` (required).                                  |
| `CI_ORA_WIN_REMOTE_HOST`   | `oracle-win-ci.lan.checkmk.net` | Host to SSH into and run the binaries on.                                   |
| `CI_ORA_WIN_DB_HOST`       | `oracle-win-ci`                 | DB host used in the connection strings (as resolved on the VM).             |
| `CI_ORA_WIN_REMOTE_USER`   | `administrator`                 | SSH user on that host.                                                      |
| `CI_ORA_WIN_REMOTE_DIR`    | `C:\ci\mk-oracle-test`          | Working directory created (and removed) on the host.                        |
| `CI_ORA_WIN_ORACLE_HOME`   | `C:\oracle\26ai\dbhomeFree`     | Oracle home on the host; `test_ora_with_db` loads the shipped client first. |
| `CI_ORA_WIN_SSH_KEYFILE`   | —                               | Private key for non-interactive SSH; required in CI only.                   |

CI prerequisites on the Oracle host: `sshd` running with port 22 open, and (because Windows OpenSSH ignores per-user `authorized_keys` for administrators) the job's public key installed in `C:\ProgramData\ssh\administrators_authorized_keys` with its ACL restricted to `Administrators` and `SYSTEM`. The matching private key is the Jenkins credential `jenkins-oracle-win-ssh-key`. `sys` must be reachable with the `sysdba` role (`sqlplus sys/<pw>@<db-host>:1521/FREE as sysdba`).

## Manual (ad-hoc)

The steps below run `test_ora_with_db` by hand — useful when debugging outside CI. Its DB tests load the shipped Instant Client from `runtimes/` when that is staged, as in the automated run; without it, they use the client installed in `ORACLE_HOME`.

### 1. SSH to the host without leaving a key behind

Password auth plus connection multiplexing authenticates once, interactively, then reuses the socket — no `authorized_keys` entry on the host and no password in later commands.

`~/.ssh/config`:

```
Host oracle-win-ci
    HostName 10.200.0.141
    User administrator
    PubkeyAuthentication no
    PreferredAuthentications password,keyboard-interactive
    ControlMaster auto
    ControlPath ~/.ssh/cm-%r@%h-%p
    ControlPersist 30m
```

```bash
# open the master once (prompts for the password, entered locally, never stored):
ssh oracle-win-ci -O check 2>/dev/null || ssh -fN oracle-win-ci
# reuse it with no password (you or tooling):
ssh oracle-win-ci 'powershell -c "reg query HKLM\SOFTWARE\ORACLE /s"'
# tear down when done:
ssh oracle-win-ci -O exit
```

The host needs `sshd` running and port 22 open.
If you prefer key auth instead, note that Windows OpenSSH ignores per-user `authorized_keys` for administrators — install the public key into `C:\ProgramData\ssh\administrators_authorized_keys` and restrict its ACL to `Administrators` and `SYSTEM`.

### 2. Build the test binary

On a Windows host with the toolchain (e.g. the existing `winagt` node):

```powershell
cargo test --release --target x86_64-pc-windows-msvc --no-run
# → target\x86_64-pc-windows-msvc\release\deps\test_ora_with_db-<hash>.exe
```

### 3. Stage on the Oracle host

Copy the executable and the `tests/files/` tree (the binary resolves fixtures relative to the working directory) into one directory on the host, preserving the `tests\files\...` layout.

### 4. Run against the local instances

Point both endpoints at the DB **host name** (the listeners refuse `localhost`, see above) and use the installed Oracle client via `ORACLE_HOME`. As in the automated flow, `CI_ORA1_DB_TEST` must connect as `sys` with the `sysdba` role:

```powershell
$pw = "<db-password>"
$env:CI_ORA2_DB_TEST = "oracle-win-ci:system:${pw}:1521:_::FREE:FREE:_:"
$env:CI_ORA1_DB_TEST = "oracle-win-ci:sys:${pw}:1521:_:sysdba:FREE:FREE:_:"
$env:ORACLE_HOME     = "C:\oracle\26ai\dbhomeFree"
$env:PATH            = "$env:ORACLE_HOME\bin;$env:PATH"
.\test_ora_with_db-<hash>.exe --test-threads=4
```

Connection strings for a host with both a 23ai Free and a 19c instance installed:

| Instance             | Port | service_name | sid      | Connection string                                    |
| -------------------- | ---- | ------------ | -------- | ---------------------------------------------------- |
| 23ai Free (CDB root) | 1521 | `FREE`       | `FREE`   | `oracle-win-ci:system:<pw>:1521:_::FREE:FREE:_:`     |
| 23ai Free (PDB)      | 1521 | `FREEPDB1`   | —        | `oracle-win-ci:system:<pw>:1521:_::FREEPDB1:_:_:`    |
| 19c (CDB root)       | 1522 | `orcl19`     | `ORCL19` | `oracle-win-ci:system:<pw>:1522:_::orcl19:ORCL19:_:` |
| 19c (PDB)            | 1522 | `orcl19pdb`  | —        | `oracle-win-ci:system:<pw>:1522:_::orcl19pdb:_:_:`   |

## Troubleshooting

- `ORA-12170` (TNS connect timeout) — the port is filtered; check the host firewall and that the listener binds a reachable address, not `127.0.0.1`.
- `ORA-01017` (invalid username/password) — reachable, wrong credentials.
- `ORA-12514` (service not known) — wrong `service_name`; confirm with `lsnrctl status` on the host.
- SSH hangs — port 22 blocked; SSH prompts for a password on reuse — the ControlMaster socket is not open, or (key auth) the `administrators_authorized_keys` ACL is wrong.
- `Skipping test_connection_with_explicit_sysdba_role` in test output — `CI_ORA1_DB_TEST` is unset; that test skips itself.
- `Skipping test_detection_registry: no local Oracle installation found` — no oratab/registry entry on this machine; expected on a build node that isn't co-located with an Oracle install.
