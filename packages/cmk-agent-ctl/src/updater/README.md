# Agent updates in the agent controller

The agent controller `cmk-agent-ctl` updates the Checkmk agent on Linux and Windows hosts.
The code calls this part of the controller the integrated updater.
The integrated updater succeeds the legacy updater `cmk-update-agent`.
The code calls the legacy updater the Python updater.
The integrated updater authenticates with the TLS registration of the controller.
The integrated updater therefore needs no registration and no secret of its own.

This README describes the integrated updater as built in Checkmk 3.0.
The README is written for developers, supporters and consultants who debug or extend the integrated updater.
The [user guide](https://docs.checkmk.com/latest/en/agent_deployment.html) explains how an administrator sets up agent updates.
[Werk #22721](https://checkmk.com/werk/22721) summarizes the change for users.

## Scope

- **Linux**: DEB and RPM packages in the single-directory deployment with the Agent Controller.
  A Linux host in the classic layout cannot use the integrated updater.
  The rule set "Use classic file deployment" keeps a host in that layout, see [Werk #19234](https://checkmk.com/werk/19234).
  A package without the Agent Controller cannot use the integrated updater either.
  For such a host, the rule entries that include the legacy updater give it only the legacy updater.
  The entry "Enable agent updates with the Agent Controller" makes the bake fail for such a host.
- **Windows**: MSI packages.
- **Solaris** keeps the legacy updater for now.
  The agent controller with the integrated updater is planned for Solaris, without a target version yet.
  AIX may follow.
- **Editions**: the controller is licensed under GPLv2 and is the same on every edition.
  Only the sites of the commercial editions serve agent packages, so agent updates remain a feature of these editions.
  The section [Sites without agent updates](#sites-without-agent-updates) describes the behavior towards a site of the Community edition.

## Terms

- **Update source**: the one registered connection through which the controller asks for packages and downloads them.
- **Installer unit**: the systemd service on Linux that runs `cmk-agent-ctl install-agent` as root, once per package.
- **Registration file**: the file `var/agent-receiver/registrations/<uuid>.json` on the site of a TLS registration.
  The file records whether this registration permits agent updates.
- **Installation directory**: the directory of a single-directory deployment, `/opt/checkmk/agent/default` by default.
  The agent exports the installation directory in the variable `MK_INSTALLDIR`.
  This README writes the installation directory as `$MK_INSTALLDIR`.

## Components

On the host:

| Component                                                           | Code                                                                                             |
| :------------------------------------------------------------------ | :----------------------------------------------------------------------------------------------- |
| update thread of the daemon, and the command `cmk-agent-ctl update` | [`../modes/update.rs`](../modes/update.rs)                                                       |
| update configuration, update state, agent info, steps of a cycle    | [`../updater.rs`](../updater.rs), [`backend.rs`](backend.rs)                                     |
| choice of the update source                                         | [`source.rs`](source.rs), [`connection.rs`](connection.rs)                                       |
| signature verification                                              | [`verification.rs`](verification.rs)                                                             |
| migration from the legacy updater                                   | [`legacy_registration.rs`](legacy_registration.rs), [`python_literal.rs`](python_literal.rs)     |
| registration of the legacy updater after a controller registration  | [`python_updater.rs`](python_updater.rs)                                                         |
| entry `agent_updates` of `cmk-agent-ctl status --json`              | [`section.rs`](section.rs)                                                                       |
| installer unit, Linux only                                          | [`../modes/install_agent.rs`](../modes/install_agent.rs), protocol in [`install.rs`](install.rs) |
| file locations per layout                                           | [`../environment.rs`](../environment.rs)                                                         |
| requests to the agent receiver                                      | [`../agent_receiver_api.rs`](../agent_receiver_api.rs)                                           |

On the site:

| Component                                                                                    | Code                                                                                                                                                                               |
| :------------------------------------------------------------------------------------------- | :--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| update endpoints of the agent receiver, and the decision whether a site offers agent updates | [`endpoints.py`](../../../cmk-agent-receiver/cmk/agent_receiver/agent_receiver/endpoints.py), [`utils.py`](../../../cmk-agent-receiver/cmk/agent_receiver/agent_receiver/utils.py) |
| internal and forwarded REST endpoints, which pick the package of a host                      | commercial editions only                                                                                                                                                           |
| bakery plug-in, which writes the update configuration and the installer unit                 | commercial editions only                                                                                                                                                           |
| rule set "Agent updater (Linux, Windows, Solaris)"                                           | [`cmk_update_agent.py`](../../../../cmk/plugins/checkmk/rulesets/cmk_update_agent.py)                                                                                              |
| check plug-in of the service _Check_MK Agent_                                                | [`checkmk_agent.py`](../../../../cmk/plugins/checkmk/agent_based/checkmk_agent.py)                                                                                                 |

## An update on Linux

```mermaid
sequenceDiagram
    participant ctl as cmk-agent-ctl<br/>(agent user)
    participant receiver as agent receiver
    participant site as site
    participant installer as installer unit<br/>(root)

    ctl->>receiver: POST /agent_update/status/{uuid}<br/>(client certificate of the update source)
    receiver->>site: internal REST API
    site-->>receiver: hash and signatures of the target package
    receiver-->>ctl: UpdateStatusResponse
    ctl->>receiver: POST /agent_update/agent/{uuid}
    receiver-->>ctl: Content-Length
    ctl->>installer: InstallRequest<br/>(/run/cmk-agent-installer.sock)
    par download
        receiver-->>ctl: package bytes
    and hand-over
        ctl->>installer: the same bytes, as they arrive
    end
    installer->>installer: seal a copy in memory,<br/>verify a signature
    installer-->>ctl: InstallVerdict
    ctl->>ctl: save pending_hash
    ctl->>installer: install
    installer->>installer: dpkg -i or rpm -vU
    installer-->>ctl: InstallResult
```

1. The controller asks the agent receiver of its update source for the target package of the host.
2. The site checks that it monitors the host and that the registration file of the calling UUID permits updates.
   The site answers with the hash and the signatures of the target package.
   A remote site gets both from the central site.
3. If the target differs from the installed agent, the controller downloads the package.
4. The controller passes the bytes on to the installer unit while they arrive.
   No copy of the package is written to disk.
5. The installer unit verifies a signature against trust anchors owned by root.
   Only after that check does the installer unit install the package.
6. The next cycle confirms the installation by comparing hashes.

On Windows, the controller verifies the signature itself and hands the package to the Windows agent service, see [Installing a package on Windows](#installing-a-package-on-windows).

## Registration and authorization

The update credential is the UUID of the TLS registration.
The agent receiver identifies the host by the client certificate of the connection.
The common name of that certificate is the UUID.

### At registration

At every TLS registration, the site checks whether a user may download the agent of the host.
The user needs the permission `wato.download_all_agents`, or `wato.download_agents` together with being a contact of the host.
The registration route decides which user counts:

| Route                            | User whose permission counts                                      |
| :------------------------------- | :---------------------------------------------------------------- |
| `register` with a password       | the registering user                                              |
| `register` with a one-time token | the user who created the token, checked when the token is created |
| `register-new`                   | the user of the request, checked when the site creates the host   |

The site writes the result into the registration file of the UUID.
The agent receiver reports the result in the field `agent_update_authorization` of the registration response:

| Value               | Meaning                                                                                                                     |
| :------------------ | :-------------------------------------------------------------------------------------------------------------------------- |
| `authorized`        | The registration permits agent updates.                                                                                     |
| `not_permitted`     | The user lacks the permission. The registration still serves the monitoring.                                                |
| `community_edition` | The site runs the Community edition.                                                                                        |
| `not_licensed`      | The license of the site does not include agent updates.                                                                     |
| `unavailable`       | The registration file holds no result, or the site predates the field. The controller also maps unknown values to this one. |

The controller stores the value in the entry of the connection in `registered_connections.json`.
A new registration of the host replaces the registration file of the earlier one.
A new registration by a user without the permission therefore ends the agent updates of the host.
`cmk-agent-ctl renew-certificate` keeps the UUID, and with it the registration file.

### On every update request

The site serves a status or a package only when all of these conditions hold:

- The site monitors the host.
- The calling UUID is the registered UUID of the host.
- The registration file of the UUID permits updates.

A download also needs the global setting "Activation of automatic agent updates", and the host selection next to that setting must include the host.
The status request does not check this setting.
A host outside the selection therefore learns its target package but fails at every download.

The site answers 403 when one of these conditions fails.
The agent receiver answers 400 to a client certificate that it does not accept, for example one whose common name differs from the UUID of the request.
Removing a registration stops the updates of the host at once.

In a distributed setup, the controller talks to the site that it is registered with.
A remote site runs these checks itself and forwards the request to the central site.
The central site holds the packages and their signatures.
When the remote site cannot reach the central site, the remote site answers 503.

## The update source

A host has at most one update source.
The update state stores only the UUID of the source connection.
Every cycle resolves the UUID through `registered_connections.json`, which provides the site and the port of the agent receiver.
A UUID that is no longer registered does not count as a source.

The commands `register`, `register-new`, `delete` and `delete-all` decide the source anew, through `after_connection_changes` in [`../updater.rs`](../updater.rs).
The daemon does the same after it has registered the pre-configured connections of the package.
Only a connection whose registration reported `authorized` can become the source.
The option `updater_registration` in `cmk-agent-ctl.toml` decides which new connection becomes the source:

| Value       | Update source                                                                                        |
| :---------- | :--------------------------------------------------------------------------------------------------- |
| `keep`      | The recorded source stays. Without a source, the first authorized new connection becomes the source. |
| `overwrite` | The last authorized new connection becomes the source. Without one, the recorded source stays.       |
| `manual`    | The recorded source stays. No new connection becomes the source.                                     |

A recorded source stays only as long as its connection is registered.
The option `--automatic-updates` of `register` and `register-new` selects `overwrite` for this one run.
The bakery writes `keep` when the rule sets no value.
Without the key, for example in the vanilla package, the controller uses `manual`.

A new registration with the site of the source replaces the connection of the source.
The new connection has a new UUID, so the recorded source is gone.
Under `keep`, the new connection becomes the source.
Under `manual`, the host has no source afterwards.

Under `keep`, a host that moves to another site keeps its old source.
The old site refuses the requests of that host.
Such a host needs `register --automatic-updates`, or the deletion of the old connection before the registration.

The same option also decides for which new connection the controller registers the legacy updater, if the package contains the legacy updater.
The values work as in the table above, but `agent_update_authorization` plays no role in that decision.

## The update cycle

### Schedule

The update thread of the daemon contacts the site only when all of these conditions hold:

- The update configuration sets `activated = true`.
- The update configuration and the agent info load, and the configuration contains at least one signature key.
- The host has an update source whose site has not reported `community_edition`, or a migration from the legacy updater is pending.

Otherwise the daemon skips the cycle without a request.
The site then never learns the reason.
`cmk-agent-ctl update --check-only` names the reason on the host.

The thread waits `interval` seconds between two cycles, and never less than 60 seconds.
The thread saves the time of the next cycle as `next_check` in the update state.
After a restart, the thread waits until `next_check`, but no longer than one interval.
A new host, an overdue host and a host with an installation to confirm start after a random delay of up to a minute instead.
An installation restarts the controller, so its confirmation follows within a minute.
After its first cycle, a new host waits for a random part of the interval, so that hosts with the same package do not ask the site at the same moment.

A failed cycle is logged.
The next cycle runs at the next interval.

`cmk-agent-ctl update` runs the same cycle once.
The command ignores `activated`, because an operator who runs the command wants this one update.
The lock file `update.lock` in the download directory serializes the daemon and the command.
The registration commands take the same lock when they change the update source.
A process that does not get the lock gives up after ten attempts, one second apart.

### Steps

1. **Settle the pending installation.**
   If the state holds a `pending_hash`, the controller compares it with the hash of the installed agent.
   Equal hashes record `last_update` and clear `last_error`.
   Different hashes record a failed installation.
   On Linux, the install result file gives the reason.
2. **Migrate.**
   A host without an update source tries the migration from the legacy updater, see [Migration from the legacy updater](#migration-from-the-legacy-updater).
3. **Ask the site.**
   The controller sends `POST /agent_update/status/{uuid}` through the connection of the source.
   The body names the platform, the installed hash and the first 512 characters of `last_error`.
   The controller gives up on the call after 30 seconds.
4. **Record the answer.**
   A status answer sets `last_check`.
5. **Compare.**
   If the site has no target package, or if the target equals the installed agent, the cycle clears `last_error` and ends.
6. **Pre-check the signatures.**
   The controller checks the signatures as described in [Signature verification](#signature-verification).
   On Linux, this check only gives an early diagnostic.
   The installer unit verifies the package again.
7. **Download.**
   The controller sends `POST /agent_update/agent/{uuid}` with the platform and the target hash.
   The controller gives up on the whole call after 300 seconds.
8. **Hand over.**
   On Linux, the controller streams the package to the installer unit.
   On Windows, the controller verifies the package and hands it to the agent service.

An error of a cycle goes into `last_error` of the update state.
The next status request reports it to the site.
A refused package or a failed installation leaves such an error.
The next cycle then downloads the package again.

The controller reacts to the answers of the site as follows:

| Answer                                              | Reaction                                                                                            |
| :-------------------------------------------------- | :-------------------------------------------------------------------------------------------------- |
| 409 to the download                                 | The site replaced the target package. Nothing is recorded. The next status names the new target.    |
| 501 with the reason `community_edition`             | The controller marks the source in `source.no_agent_updates` and sends no more requests through it. |
| 501 with the reason `not_licensed`                  | The controller records the reason in `last_error` and asks again in the next cycle.                 |
| every other error, among them 400, 403, 404 and 503 | The controller records the error in `last_error` and asks again in the next cycle.                  |

The requests use a proxy only with `--detect-proxy` or with `detect_proxy = true` in `cmk-agent-ctl.toml`, as the other requests of the controller do.

## Installing a package on Linux

### Privileges

The controller runs as the agent user and never elevates its privileges.
The agent user is `cmk-agent` by default.
In the single-directory deployment, the controller takes the owner of `$MK_INSTALLDIR/runtime/controller` as the agent user.

The only code that runs as root is `cmk-agent-ctl install-agent`.
systemd starts the command for one connection on the installer socket.
The command exits when that connection ends.
The command trusts nothing that the agent user sends:

- The command reads the trust anchors from the update configuration, owned by root.
  The unit file names that configuration in the variable `CMK_AGENT_CTL_UPDATE_CONFIG`.
  The path never comes from the request.
- The command receives the package through the socket.
  The command reads no file of the agent user.
- The command installs a sealed copy of the package in memory.
  The bytes that are installed are therefore the bytes that were verified.
- The command writes the install result through a new temporary file and a rename.
  The agent user owns the directory of that file.
  The temporary file and the rename keep a symbolic link in that directory from redirecting the write.

`install-agent` refuses to run outside the single-directory deployment.

### The systemd units

The bakery puts both units into `$MK_INSTALLDIR/package/scripts/super-server/0_systemd/`.
The super-server scripts of the package install and enable the units.
The excerpts below show the relevant settings.
The bakery writes the real paths in place of `$MK_INSTALLDIR`.

`cmk-agent-ctl-installer.socket`:

```ini
[Socket]
ListenStream=/run/cmk-agent-installer.sock
Accept=yes
MaxConnections=1
SocketUser=root
SocketGroup=<group of the agent user>
SocketMode=0660
```

`cmk-agent-ctl-installer@.service`:

```ini
[Service]
ExecStart=$MK_INSTALLDIR/package/bin/cmk-agent-ctl -v install-agent
Environment='CMK_AGENT_CTL_UPDATE_CONFIG=$MK_INSTALLDIR/package/config/cmk-agent-ctl-update.toml'
StandardInput=socket
StandardOutput=socket
StandardError=journal
User=root
MemoryMax=80%
```

`Accept=yes` gives every connection a service instance of its own.
`MemoryMax=80%` makes the kernel end the installer instance, and not other processes, when a package does not fit into memory.
The service unit has no `[Install]` section, so an upgrade of the package never stops the instance that performs the upgrade.

### The conversation on the installer socket

[`install.rs`](install.rs) defines the messages.

1. The controller sends an `InstallRequest` with the hash, the size and the signatures of the package.
   The bytes of the package follow, as the download delivers them.
2. The installer copies the bytes into a `memfd` and seals the copy.
   The installer then verifies a signature over the SHA-256 digest of the sealed copy.
3. The installer answers with an `InstallVerdict`.
   A refusal names the reason, for example a short transfer or a signature that does not verify.
4. After an acceptance, the controller saves `pending_hash` and sends the plain line `install`.
   A connection that ends before `install` installs nothing.
5. The installer runs `dpkg -i` or `rpm -vU --oldpackage --replacepkgs` on `/proc/<pid>/fd/<n>`.
   Error messages of the package manager therefore name that path.
   As with the legacy updater, the arguments also allow a downgrade and a reinstallation.
6. The installer writes an `InstallResult` to `$MK_INSTALLDIR/runtime/controller/agent-install-result.json`.
   The installer also sends the result as its last line.

Both sides give up after 300 seconds without progress on the socket.
The package manager runs without a time limit.

Installing the package restarts the controller daemon.
The daemon is therefore often gone before the result arrives.
The next cycle settles the outcome from the hashes and the install result file.
A `cmk-agent-ctl update` run by an operator waits for the result and prints it.

If the update configuration names no `installer_socket`, the controller downloads nothing.

## Installing a package on Windows

The controller runs as SYSTEM, so Windows has no installer unit and no socket.

1. The controller downloads the MSI and verifies a signature in memory.
2. The controller writes the package as `<aghash>.msi` into `%ProgramData%\checkmk\agent\update\`, through a temporary file and a rename.
3. The controller saves `pending_hash` and then renames the file to `check_mk_agent.msi`.
   A `cmk-agent-ctl update` run by an operator ends here and does not wait for the installation.
4. The Windows agent service finds the file and installs it through the script `execute_update.cmd` and `msiexec`.
   If `msiexec` leaves no agent service behind, the script retries and finally reinstalls the previous agent.
   The service skips a file that is not newer than the MSI of the installed agent, and renames it to `check_mk_agent.msi.skip`.
5. The installation restarts the agent service, and with it the controller.
   The next cycle compares `pending_hash` with the hash in `%ProgramData%\checkmk\agent\install\checkmk.dat`.
   Windows has no install result file.

With `--skip-signatures`, the controller writes `<aghash>.msi` but does not rename the file.
The agent service therefore never installs an unverified package.
The file stays in the directory.

## Signature verification

The trust anchors are the certificates in `signature_keys` of the update configuration.
The bakery takes these certificates from the option "Signature keys the agent will accept" of the rule.
On Linux, root owns the update configuration.
The agent user can read the file but cannot change the file.

- On Linux, the installer unit checks the signature before the unit answers the controller.
  This check is the security boundary.
- On Windows, the controller checks the signature before the package enters the download directory.

Both checks use [`verification.rs`](verification.rs).
The signature is RSA PKCS#1 v1.5 over the SHA-256 digest of the package.
The site sends a list of signatures.
The first valid signature wins.
An expired certificate is skipped, even when it is a trust anchor.
Only RSA keys are accepted.

## Files

| File                        | Linux, below `$MK_INSTALLDIR`                     | Windows, below `%ProgramData%\checkmk\agent` | Written by                                |
| :-------------------------- | :------------------------------------------------ | :------------------------------------------- | :---------------------------------------- |
| update configuration        | `package/config/cmk-agent-ctl-update.toml`        | `cmk-agent-ctl-update.toml`                  | bakery                                    |
| controller configuration    | `package/config/cmk-agent-ctl.toml`               | `cmk-agent-ctl.toml`                         | bakery on Linux, agent service on Windows |
| agent info                  | `package/agent/agent_info.json`                   | `install\checkmk.dat`                        | bakery                                    |
| connection registry         | `runtime/controller/registered_connections.json`  | `registered_connections.json`                | controller                                |
| update state                | `runtime/controller/agent-update-state.json`      | `agent-update-state.json`                    | controller                                |
| download directory          | `runtime/controller/update/`                      | `update\`                                    | controller                                |
| install result              | `runtime/controller/agent-install-result.json`    | none                                         | installer unit                            |
| state of the legacy updater | `runtime/cmk-update-agent/cmk-update-agent.state` | `config\cmk-update-agent.state`              | legacy updater                            |
| log file                    | `runtime/log/controller/cmk-agent-ctl.log`        | none, see [Logging](#logging)                | daemon                                    |

On Linux, the download directory holds only `update.lock`, because the package goes to the installer unit through the socket.
On Windows, the agent service generates `cmk-agent-ctl.toml` from `check_mk.install.yml` whenever it starts the controller.
Manual changes to `cmk-agent-ctl.toml` on Windows therefore do not last.

### Update configuration

The bakery writes `cmk-agent-ctl-update.toml` only into a package that contains the integrated updater.
A package without the file has no integrated agent updates.

| Key                | Type            | Default | Meaning                                                                         |
| :----------------- | :-------------- | :------ | :------------------------------------------------------------------------------ |
| `activated`        | boolean         | `true`  | `false` stops the cycles of the daemon. `cmk-agent-ctl update` runs regardless. |
| `interval`         | integer         | `3600`  | seconds between two cycles of the daemon, at least 60                           |
| `signature_keys`   | list of strings | empty   | the trust anchors, one PEM certificate per string                               |
| `installer_socket` | string          | none    | Linux only: the path of the installer socket                                    |

```toml
activated = true
interval = 3600
installer_socket = "/run/cmk-agent-installer.sock"
signature_keys = [
    "-----BEGIN CERTIFICATE-----\n...\n-----END CERTIFICATE-----\n",
]
```

The controller ignores unknown keys, so that a newer site can bake for an older controller.
A file that does not parse makes `update` and `update --check-only` exit with 1.
Without a signature key, the controller accepts no package.

### Update state

The controller owns `agent-update-state.json`.
A missing file counts as the empty state.
Deleting the file therefore also forgets the update source.

| Field                     | Meaning                                                             |
| :------------------------ | :------------------------------------------------------------------ |
| `source.uuid`             | the UUID of the update source                                       |
| `source.no_agent_updates` | `community_edition` once the site of the source has said so         |
| `last_check`              | Unix time of the last status answer of the site                     |
| `last_update`             | Unix time of the last confirmed installation                        |
| `next_check`              | Unix time of the next cycle of the daemon                           |
| `pending_hash`            | the package whose installation has started and is not confirmed yet |
| `last_error`              | the error of the last cycle                                         |

## Commands

| Command                                               | Effect                                                                                                                                  |
| :---------------------------------------------------- | :-------------------------------------------------------------------------------------------------------------------------------------- |
| `cmk-agent-ctl update`                                | Runs one cycle now and installs a new package. Exits with 1 when the cycle fails.                                                       |
| `cmk-agent-ctl update --check-only`                   | Asks the site which package it has for the host. Writes nothing.                                                                        |
| `cmk-agent-ctl update --skip-signatures`, `-G`        | Skips the checks of the controller. On Linux, the installer unit still verifies the package. On Windows, the package is not installed.  |
| `cmk-agent-ctl register ... --automatic-updates`      | Makes the new connection the update source, if the registration reports `authorized`.                                                   |
| `cmk-agent-ctl status`, `cmk-agent-ctl status --json` | Shows the update source, the installed hash, the last check, the last update, a pending installation, the signature keys and the error. |
| `cmk-agent-ctl install-agent`                         | Only the installer unit runs this command.                                                                                              |

`update` and `update --check-only` name the reason when they cannot ask a site.
Without an update configuration, they say that agent updates are not configured, or that the legacy updater handles them.
They exit with 0 in that case.

On Linux, run the commands as root or as the agent user.
A controller started as root switches to the agent user before it touches any file.

## Migration from the legacy updater

A host that registered its legacy updater before Checkmk 3.0 has no authorized UUID.
The migration authorizes the UUID of such a host without any action of an operator.
The migration runs in a cycle when these conditions hold:

- The host has no update source.
- The state file of the legacy updater holds a `host_secret`.

The controller looks for a connection whose site knows the UUID under the `host_name` of the legacy registration.
Connections to the site of the legacy registration come first.
For each such connection, the controller sends a proof in a normal status request.
The proof is an HMAC-SHA256 over the site and the UUID, with the `host_secret` as key.
The `host_secret` itself never leaves the host.

The central site computes the same proof from its copy of the `host_secret`.
After a match, the site writes a registration file that permits updates.
The controller then makes the connection its update source.
The migration leaves the files of the legacy updater untouched.

A refused proof leaves an error.
The next cycle tries again.
A host whose legacy updater registered under another name, for example the FQDN instead of the short name, never migrates.
Such a host needs a new registration of the controller by a user with the permission.

## Sites without agent updates

The agent receiver decides from the edition and the license of its site whether the site offers agent updates.
A site of the Community edition never offers them.
A site that offers no agent updates answers every update request with 501 and this body:

```json
{ "detail": "<a readable sentence>", "reason": "community_edition" }
```

The reason is `community_edition` or `not_licensed`.
A registration with such a site reports the same reason in `agent_update_authorization`.

The controller reacts as follows:

- A connection to such a site never becomes the update source.
- A source whose site answers `community_edition` gets no more requests.
  Only a registration that sets a new source starts the requests again.
- A source whose site answers `not_licensed` stays.
  The controller asks again in every cycle, because a license can return without a change on the host.
- `update` prints one line for every registered site that offers no agent updates, with the remedy.

A host that only knows Community sites usually runs a package without update configuration, because a Community site has no Agent Bakery.
`update` then says that agent updates are not configured for this host.

## Status and monitoring

`cmk-agent-ctl status` prints a block "Agent updates", or "Agent updates: not configured".
`cmk-agent-ctl status --json` carries the entry `agent_updates` with these fields:
`last_check`, `last_update`, `aghash`, `pending_hash`, `update_url`, `trusted_certs` and `error`.

The field names are those of `CMKAgentUpdateSection` in [`cmk/plugins/checkmk/agent_based/lib.py`](../../../../cmk/plugins/checkmk/agent_based/lib.py), which also describes the section of the legacy updater.
A configuration that does not load still produces the entry, with the load error in `error`.
A configuration without signature keys does the same.

The agent sends the output of `cmk-agent-ctl status --json --no-query-remote` in the section `cmk_agent_ctl_status`.
The check plug-in `checkmk_agent` shows the entry in the service _Check_MK Agent_.
When both updaters run on a host, the service shows the legacy updater until the integrated updater has set `last_check`.
After that, the integrated updater determines the state of the service.

## Logging

On Linux:

- The daemon writes `$MK_INSTALLDIR/runtime/log/controller/cmk-agent-ctl.log`, at level info and above.
  The file has mode `0600`.
  At 500 kB, the daemon starts a new file and keeps the last five, see [Werk #22171](https://checkmk.com/werk/22171).
- The daemon also writes its warnings and errors to stderr.
  systemd puts them into the journal of `cmk-agent-ctl-daemon.service`.
- Every other command writes to stderr only.
  `-v` selects the level info, `-vv` debug and `-vvv` trace.
  Without the option, only warnings and errors appear.
- The installer unit logs to the journal of its instance: `journalctl -u 'cmk-agent-ctl-installer@*'`.
  The log line of the controller before a transfer names this command.

On Windows, the logs lie in `%ProgramData%\checkmk\agent\log`:

- The daemon sends its log lines to the Windows agent service, which writes them into `check_mk.log`.
- The installation of a package writes `execute_script.log` and `agent_msi.log`.
- A command run by hand writes to stderr.

## Troubleshooting

These commands show the state of a Linux host:

```bash
cmk-agent-ctl status
cmk-agent-ctl update --check-only
cmk-agent-ctl -vv update
journalctl -u 'cmk-agent-ctl-installer@*'
```

`cmk-agent-ctl -vv update` installs a new package if the site offers one.
On Windows, the logs of the agent take the place of the journal.

| Message                                                                    | Cause and remedy                                                                                                                                                                                                                    |
| :------------------------------------------------------------------------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Agent updates are not configured for this host.                            | The package contains no update configuration. Select an entry with the Agent Controller in the rule "Agent updater (Linux, Windows, Solaris)", then bake and install the package.                                                   |
| Agent updates of this host are handled by the legacy updater               | The package contains only the legacy updater, because of the rule entry or because the Linux host is in the classic layout.                                                                                                         |
| No agent update is possible for this host: no update source is recorded.   | No registration has set a source, and no migration has succeeded. The lines below the message name the refusing sites. Under `manual`, only `--automatic-updates` sets a source. Register with `--automatic-updates`.               |
| ... the connection ... of the update source is no longer registered        | The connection of the source vanished from `registered_connections.json` without a new decision on the source, for example after a registration failed at `update.lock`. Register with `--automatic-updates`.                       |
| The registration at ... permits no agent updates.                          | The registering user lacks the permission. Register again with a user who has it.                                                                                                                                                   |
| ...: Agent updates are not available on Checkmk Community edition          | The site runs the Community edition.                                                                                                                                                                                                |
| The site signed the agent package ... with no certificate this host trusts | The signature keys of the rule do not contain the key that signed the package, or that certificate has expired. Fix the rule, then bake and install the package.                                                                    |
| no signature_keys in ...                                                   | The update configuration contains no signature key. The bakery refuses to bake such a package, so someone has edited the file. Bake and install the package again.                                                                  |
| Agent update status request to ... failed                                  | The site refused the request or could not be reached. For 400 and 403, see [On every update request](#on-every-update-request).                                                                                                     |
| Agent update download of ... from ... failed                               | A 403 here, after a successful status request, usually means that the global setting "Activation of automatic agent updates" excludes the host.                                                                                     |
| Cannot reach the installer socket ...                                      | `cmk-agent-ctl-installer.socket` is not active. Check it with `systemctl status cmk-agent-ctl-installer.socket`.                                                                                                                    |
| The installer refused agent package ...                                    | The installer unit did not verify the package. The message gives the reason. The journal of the installer unit has the details.                                                                                                     |
| Installing agent package ... failed                                        | The package manager failed. The message quotes the output of the package manager. The next cycle reports the same error as "The installation of agent package ... failed".                                                          |
| The installation of agent package ... did not take effect                  | A later cycle found another hash installed and no failure reported. On Linux, check the journal of the installer unit. On Windows, check `execute_script.log` and look for `check_mk_agent.msi.skip` in the update directory.       |
| Could not lock ...                                                         | Another process holds `update.lock`, for example a cycle during a long installation. The daemon tries again in the next cycle. A registration command that fails here has registered the connection but has not decided the source. |
| Could not migrate the registration of the Python agent updater ...         | No site accepted the proof of the migration. The message names what each site answered. A host name that differs from the legacy registration is the common cause.                                                                  |

## Development

The unit tests live in `#[cfg(test)]` modules next to the code.
The doc comments of many tests name the Jira ticket and the acceptance criterion that they cover.

| Test                                                                      | Code                                                                                                | Bazel target or entry point                                          |
| :------------------------------------------------------------------------ | :-------------------------------------------------------------------------------------------------- | :------------------------------------------------------------------- |
| unit tests of the controller                                              | `src/`                                                                                              | `//packages/cmk-agent-ctl:cmk-agent-ctl-lib-internal`                |
| the command `update` against the built binary                             | [`../../tests/test_update.rs`](../../tests/test_update.rs)                                          | `//packages/cmk-agent-ctl:cmk-agent-ctl-lib-external`                |
| `install-agent` with stand-ins for `dpkg` and `rpm`                       | [`../../tests/scripts/smoke-install-agent.sh`](../../tests/scripts/smoke-install-agent.sh)          | `//packages/cmk-agent-ctl:smoke_install_agent`                       |
| the update cycle against the agent receiver, with a stand-in for the site | [`test_controller_update.py`](../../../../tests/integration/agent_update/test_controller_update.py) | `//tests/integration/agent_update`                                   |
| the Rust tests, built for Windows and run under Wine                      | as above                                                                                            | `//packages/cmk-agent-ctl:cmk-agent-ctl-tests-wine`, tagged `manual` |
| agent updates on real hosts with systemd, and on Windows                  | commercial editions only                                                                            |                                                                      |

[`../../tests/README.md`](../../tests/README.md) describes all tests of the controller.

```bash
bazel test //packages/cmk-agent-ctl/...
bazel test //tests/integration/agent_update
bazel test //packages/cmk-agent-ctl:cmk-agent-ctl-tests-wine
bazel run //:format -- packages/cmk-agent-ctl
bazel lint //packages/cmk-agent-ctl/...
```

These environment variables serve tests only:

| Variable                      | Effect                                                                  |
| :---------------------------- | :---------------------------------------------------------------------- |
| `DEBUG_NO_UPDATE_START_DELAY` | The update thread of the daemon runs its first cycle without the delay. |
| `DEBUG_NO_UPDATE_THREAD`      | The update thread of the daemon runs no cycle at all.                   |
| `DEBUG_HOME_DIR`              | The controller uses this directory as its home, in the classic layout.  |

Some formats are contracts with other components:

- The bakery writes `cmk-agent-ctl -v install-agent` into the installer unit.
  The mode name and its empty argument list must stay.
- A new key of the update configuration needs a default, because older packages lack it.
- The models of the update requests are shared with the agent receiver.
  The integration test fails when the two disagree on a path, a JSON field or the client certificate.
- The entry `agent_updates` must keep the field names of `CMKAgentUpdateSection`.

[BAZEL.md](../../../../BAZEL.md) describes the general Bazel workflows.
