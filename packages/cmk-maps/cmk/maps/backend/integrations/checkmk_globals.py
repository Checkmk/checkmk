#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Read the Maps daemon's runtime settings from its config domain's files.

The daemon's runtime knobs are native Checkmk *global settings* owned by the
Maps config domain (``ConfigDomainMaps``, ident ``maps``): ``maps_connections``,
``maps_log_level`` and ``maps_state_refresh_interval``. Like every other Checkmk
daemon (liveproxyd, dcd, mkeventd), WATO writes them to the daemon's *own*
directory ``etc/check_mk/maps.d/wato/`` — ``global.mk`` plus per-site
``sitespecific.mk`` — which a ReplicationPath ships to remote sites on Activate
Changes. We never read the GUI's ``multisite.d``. Of the map/object authoring
defaults, which the GUI keeps in the same files, only the object defaults'
templates are read here: they tell whether states have to carry labels.

Flask-free, the same direct ``exec`` pattern :mod:`checkmk_sites` uses for
``sites.mk``. ``sitespecific.mk`` is loaded *after* ``global.mk`` into the same
namespace, so a remote site's per-site override wins over the replicated central
value.
"""

import logging
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

from cmk.maps.backend.core.config import settings
from cmk.maps.backend.integrations import checkmk as _cmk_integration
from cmk.maps.shared import config_vars as maps_config_vars
from cmk.maps.shared.config_vars import ObjectDefaultTemplates

log = logging.getLogger(__name__)

# The daemon-side names of the GUI↔daemon runtime globals; the string values are
# the shared contract (cmk.maps.shared.config_vars), re-exported here so callers
# read them off the daemon's own globals module.
VAR_CONNECTIONS = maps_config_vars.VAR_CONNECTIONS
VAR_LOG_LEVEL = maps_config_vars.VAR_LOG_LEVEL
VAR_STATE_REFRESH_INTERVAL = maps_config_vars.VAR_STATE_REFRESH_INTERVAL

VAR_OBJECT_DEFAULTS = maps_config_vars.VAR_OBJECT_DEFAULTS

_MAPS_VARS = (
    VAR_CONNECTIONS,
    VAR_LOG_LEVEL,
    VAR_STATE_REFRESH_INTERVAL,
    VAR_OBJECT_DEFAULTS,
)

# Unique marker for "not present in any .mk file" (distinct from a configured value).
_ABSENT = sentinel("_ABSENT")


def _maps_wato_dir() -> Path:
    # The Maps config domain's own directory (ConfigDomainMaps.config_dir()), NOT
    # the GUI's multisite.d — the daemon reads its own config like every other
    # Checkmk daemon (liveproxyd/dcd/mkeventd).
    return Path(settings.checkmk_omd_root) / "etc" / "check_mk" / "maps.d" / "wato"


def load_maps_globals() -> dict[str, object]:
    """Return the effective Maps global settings, ``None`` per var if unset.

    Reads ``global.mk`` then ``sitespecific.mk`` into one namespace, so a remote
    site's per-site override wins over the replicated central value — the same
    merge the GUI does. ``None`` (var absent from both files) lets the caller
    fall back to its own defaults rather than treat "never configured" as a
    value.
    """
    wato_dir = _maps_wato_dir()
    # Activate Changes sends the daemon no reload, so every request asks for them;
    # the files are read again only once one changed, as mknotifyd does.
    mtimes = tuple(_mtime_ns(path) for path in _config_file_paths(wato_dir))
    return dict(_read_maps_globals(wato_dir, mtimes))


def _config_file_paths(wato_dir: Path) -> tuple[Path, ...]:
    return (wato_dir / "global.mk", wato_dir / "sitespecific.mk")


def _mtime_ns(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


@lru_cache(maxsize=1)
def _read_maps_globals(wato_dir: Path, _mtimes: tuple[int | None, ...]) -> dict[str, object]:
    ns: dict[str, object] = dict.fromkeys(_MAPS_VARS, _ABSENT)
    for path in _config_file_paths(wato_dir):
        if not path.is_file():
            continue
        try:
            ns = _cmk_integration.exec_mk_file(path, ns)
        except Exception:
            log.exception("Failed to parse %(path)s", {"path": path})
    return {var: (None if ns.get(var, _ABSENT) is _ABSENT else ns[var]) for var in _MAPS_VARS}


def global_templates() -> ObjectDefaultTemplates:
    """The templates every map and object without one of its own falls back to."""
    defaults = load_maps_globals()[VAR_OBJECT_DEFAULTS]
    return ObjectDefaultTemplates.model_validate(defaults if isinstance(defaults, Mapping) else {})
