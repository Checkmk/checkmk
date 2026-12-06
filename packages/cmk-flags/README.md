# cmk-flags

Feature flags for Checkmk: site-wide, file-backed boolean toggles.
A feature flag hides a feature, or the old behavior it replaces, during one stage of its life cycle (unfinished, experimental, fallback to the previous behavior, deprecated), until the ticket that tracks its removal is done.

`cmk.flags.config` declares the flags and reads and writes their state in `$OMD_ROOT/etc/check_mk/feature_flags.json`.
The file always holds every declared flag, so other readers need not know the defaults.
Derived flags, the negations of configurable ones, are never stored: read them through `cmk.flags.config.read()` or `cmk-flags`.
It is cheap to import, because `sitecustomize.py` reads the flags in every site Python process to gate wheels.
`cmk.flags.gui` shows the flags in the global settings.
`cmk-flags enabled <flag>` lets shell scripts, e.g. init scripts, query a flag.

How to declare, read, gate and remove a flag, and how a changed flag takes effect, is described in [`docs/arch-comp-feature-flags.rst`](docs/arch-comp-feature-flags.rst).

## Usage

Read a flag at runtime:

```python
from cmk.flags import config as flags_config
import cmk.utils.paths

if flags_config.read(flags_config.site_config_file(cmk.utils.paths.omd_root)).exp_ai_assistant:
    ...
```
