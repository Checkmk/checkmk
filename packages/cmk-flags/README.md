# cmk-flags

Experimental flags for Checkmk: site-wide, file-backed boolean feature toggles.

An experimental flag lets developers merge unfinished work to the `master` and `2.5`
branches without exposing it to users.
The flags are persisted as JSON in `$OMD_ROOT/etc/check_mk/release_flag.json`.

`cmk.flags.config` declares the flags and reads and writes their state. It imports no
pydantic, only modules that `sitecustomize.py` loads anyway, so that
`sitecustomize.py` can read the flags in every site Python process
(see `packages/cmk-licensing/docs/arch-import-filter.rst`).
The GUI integration (flag descriptions, config domain, generated global settings,
backup domain) lives in `cmk.flags.gui`, a separate Bazel target that `cmk.gui`
discovers as a `GuiFeaturePlugin`.

> **Legacy naming:** flags used to be called "release flags". The code is now
> named "experimental flags", but the file (`release_flag.json`) keeps the old
> name on purpose. The `ConfigDomain` ident is `"feature_flags"` and still
> accepts the old `"release_flags"`.
> See [Version compatibility](#version-compatibility).

## Design

- `ConfigurableFlags` (`cmk/flags/config.py`) declares each flag as an abstract
  property: the single source of truth for which flags exist.
- `FlagConfig` (`cmk/flags/config.py`) is the state: a frozen dataclass with one
  `bool` per flag, off by default. A flag that is not set and one that is
  switched off are the same. `read()` drops names of flags that no longer
  exist, so deleting a flag does not break sites whose on-disk config still names it.
  Only a literal `true` switches a flag on. `FlagConfig` may also hold derived
  flags (e.g. the negation of another flag) that are computed, never stored.
- `FlagDescriptions` (`cmk/flags/gui/descriptions.py`) carries the metadata that
  keeps flags from rotting: what the flag gates, and the ticket tracking its
  removal. Its assignee and component determine who is responsible for removing
  the flag.

Both derive from `ConfigurableFlags`, so a flag that is missing in one of them fails
type checking and instantiation.

## Usage

Declare a flag in `ConfigurableFlags` and `FlagConfig` (`cmk/flags/config.py`) and
describe it in `FlagDescriptions` (`cmk/flags/gui/descriptions.py`);
`doc/documentation/dev-experimental-flags.rst` shows an example.

Read flags at runtime — a missing file yields an all-off config:

```python
from pathlib import Path

from cmk.flags.config import read, site_config_file

flags = read(site_config_file(Path("/omd/sites/mysite")))
if flags.exp_new_monitoring_views:
    ...
```

Who sees a flag in the global settings depends on the lifecycle stage of its
feature in `FlagDescriptions`: an `UnfinishedFeature` is shown only on development
sites (`is_development_site()` in `packages/cmk-flags/cmk/flags/gui/global_config.py`),
an `ExperimentalFeature` (with localized title and help) to every user.
Flags already set in `release_flag.json` stay in effect either way.

A changed flag takes effect only once it is activated, and discarding changes reverts it.

The public API is `cmk.flags.config`: `FlagConfig`, `read`, `write`, `parse`,
`flag_names`, `site_config_file` and `CONFIG_FILENAME` (still `"release_flag.json"`, see above).

## Version compatibility

The package was introduced in 2.5.0p8 and renamed later. In a distributed setup,
the central site and the remote sites may run different versions: different 2.5.0
patch releases, or 2.5.0 and 3.0.0 during an update. This section tracks which
combinations work.

### Wire contract

These names cross site boundaries during `activate_changes`. A site must accept
the names that the other versions send:

| Name                 | Value                                     | Where it is used                                  |
| -------------------- | ----------------------------------------- | ------------------------------------------------- |
| `ConfigDomain` ident | `feature_flags` (accepts `release_flags`) | Domain requests the central site sends to remotes |
| Replicated file      | `release_flag.json`                       | Config sync, `etc/check_mk/release_flag.json`     |
| Flag field names     | e.g. `exp_ai_assistant`                   | JSON keys in that file                            |

Renaming the ident or the file makes remote sites on the other version fail the
activation with a `KeyError`. Werk #22265 did that and was reverted before any
release. A rename needs an alias that spans a major version (CMK-38694). On
master, `ABCConfigDomain.previous_idents()` provides that alias for the ident
(CMK-38543), so master renamed the ident to `feature_flags`; 2.5.0 does not have
the alias.

Renaming a flag is a removal plus a new flag: the old key is ignored and the new
flag starts off.

### History

| Version        | Change                                                                                                                                                           | Wire change    |
| -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------- |
| 2.5.0p8        | Package, `release_flags` config domain, replication of `release_flag.json` (werk #19980). No flags yet.                                                          | New            |
| 2.5.0p13       | Flag `exp_relay_active_checks`                                                                                                                                   | New key        |
| 2.5.0p14       | Flag `exp_ai_assistant`. Settings section renamed to "Experimental flags (for testing only)". Werk #22265 (ident rename) added and reverted in the same release. | New key        |
| 2.5.0p15       | Python API renamed from `release_*` to `experimental_*`                                                                                                          | None           |
| 3.0.0 (master) | Has the package from the start, with the `experimental_*` API. Ident `feature_flags` (accepts `release_flags`).                                                  | Ident, aliased |

2.5.0p15 and 3.0.0 are not released yet (state 2026-09-25).

### Mixed versions

| Central site               | Remote site                | Result                                                                                                                                                 |
| -------------------------- | -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 2.5.0p8 or newer, or 3.0.0 | 2.5.0p7 or older           | Breaks when a flag is changed: the remote site has no `release_flags` domain and fails the activation with a `KeyError`. Update the remote site first. |
| 2.5.0p7 or older           | 2.5.0p8 or newer, or 3.0.0 | Works. The central site syncs no flags, so the remote site keeps its own file (no file: all flags off).                                                |
| 2.5.0p8 or newer           | 3.0.0                      | Works. Flags that both versions declare are controlled by the central site.                                                                            |
| 3.0.0                      | 2.5.0p8 or newer           | Works. Flags that both versions declare are controlled by the central site.                                                                            |

In every working combination, each site only knows the flags its own version
declares:

- A key the site does not declare is ignored (on 2.5.0 `extra="ignore"`, on master
  `parse()` drops it).
- A flag the central site cannot set (because its version does not declare it) is
  off on the remote site.

Example: with a 2.5.0p12 remote site, `exp_relay_active_checks` stays off there,
even if the central site enables it.

### Backporting a flag

Declare the flag with the same field name on master and 2.5.0, and add the
release to the history table above on both branches. Import the API with the
names of the target branch: `release_*` before 2.5.0p15, `experimental_*` from
2.5.0p15. On master, flags are declared in `cmk.flags.config` and described in
`cmk.flags.gui.descriptions` (see [Design](#design)).
