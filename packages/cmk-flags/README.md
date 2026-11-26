# cmk-flags

Feature flags for Checkmk: site-wide, file-backed boolean toggles.

A feature flag lets developers merge unfinished work to the `master` and `2.5`
branches without exposing it to users.
The flags are persisted as JSON in `$OMD_ROOT/etc/check_mk/feature_flags.json`.

`cmk.flags.config` declares the flags and reads and writes their state. It imports no
pydantic, only modules that `sitecustomize.py` loads anyway, so that
`sitecustomize.py` can read the flags in every site Python process
(see `packages/cmk-ccc/docs/arch-import-filter.rst`).
The GUI integration (flag descriptions, config domain, generated global settings,
backup domain) lives in `cmk.flags.gui`, a separate Bazel target that `cmk.gui`
discovers as a `GuiFeaturePlugin`.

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
[`docs/arch-comp-feature-flags.rst`](docs/arch-comp-feature-flags.rst) shows an example.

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
Flags already set in `feature_flags.json` stay in effect either way.

A changed flag takes effect only once it is activated, and discarding changes reverts it.

The public API is `cmk.flags.config`: `FlagConfig`, `read`, `write`, `parse`,
`flag_names`, `site_config_file` and `CONFIG_FILENAME`.

## Version compatibility

The package was introduced in 2.5.0p8 and renamed twice since: "release flags"
became "experimental flags" in 2.5.0p14 (UI) and 2.5.0p15 (Python API), and
"feature flags" on master (3.0.0).
In a distributed setup, the central site and the remote sites may run different
versions. This section tracks which combinations work.

### What crosses site boundaries

The flag files are not synced: every site reads and writes its own
`etc/check_mk/feature_flags.json`. Changing a flag on the central site only
affects the central site. Update-config moves the files from their names up to
2.5.0 (`release_flag.json`, `_pending_release_flag.json`) to the current ones.

The only name that crosses site boundaries is the `ConfigDomain` ident
`feature_flags`. The central site sends it to the remote sites during
`activate_changes`, and a remote site that does not know it fails the activation
with a `KeyError`. Up to 2.5.0 the ident was `release_flags`.
`ABCConfigDomain.previous_idents()` keeps accepting that old ident.

The flag field names are the JSON keys in the file. Renaming a flag is a removal
plus a new flag: the old key is ignored and the new flag starts off.

### History

| Version        | Change                                                                                                                                                                   |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 2.5.0p8        | Package and `release_flags` config domain (werk #19980). No flags yet.                                                                                                   |
| 2.5.0p13       | Flag `exp_relay_active_checks`                                                                                                                                           |
| 2.5.0p14       | Flag `exp_ai_assistant`. Settings section renamed to "Experimental flags (for testing only)". Werk #22265 (ident rename) added and reverted in the same release.         |
| 2.5.0p15       | Python API renamed from `release_*` to `experimental_*`                                                                                                                  |
| 2.5.0p18       | Flag `exp_relay_active_checks` removed                                                                                                                                   |
| 3.0.0 (master) | Renamed to feature flags: ident `feature_flags` (accepts `release_flags`), files `feature_flags.json` (moved by update-config), registered names, API `cmk.flags.config` |
| 3.0.0 (master) | Flag `exp_prism_phase2`                                                                                                                                                  |

3.0.0 is not released yet (state 2026-11-27).

### Mixed versions

| Central site     | Remote site      | Result                                                                                                                                              |
| ---------------- | ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| 2.5.0p8 or newer | 2.5.0p7 or older | Breaks when a flag is changed: the remote site has no flags config domain and fails the activation with a `KeyError`. Update the remote site first. |
| 2.5.0p8 or newer | 3.0.0            | Works. The remote site accepts the old ident `release_flags`.                                                                                       |
| 3.0.0            | 2.5.0            | Not supported. A changed flag fails the activation on the remote site with a `KeyError`, because 2.5.0 does not know the ident `feature_flags`.     |

### Backporting a flag

Declare the flag with the same field name on master and 2.5.0, so that it keeps its
state over an update, and add the release to the history table above on both
branches. Import the API with the names of the target branch: `release_*` before
2.5.0p15, `experimental_*` from 2.5.0p15 on the 2.5.0 branch. On master, flags
are declared in `cmk.flags.config` and described in `cmk.flags.gui.descriptions`
(see [Design](#design)).
