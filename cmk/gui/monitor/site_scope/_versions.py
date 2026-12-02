#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Leave out the remote sites older than the central site.

Remote sites are updated before the central site, so one on an older version is not supported.
The monitor pages rely on what the core of their own version offers, e.g. the `natural` option
of `OrderBy`, and an older core rejects the whole query.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from cmk.ccc.site import SiteId
from cmk.ccc.version import __version__, Version


@dataclass(frozen=True, kw_only=True)
class SupportedScope:
    site_ids: list[SiteId] | None
    """The sites to query, or `None` for every site. A list like `SiteScopedFilter.site_scope()`
    returns, where `[]` means no site."""
    unsupported: tuple[SiteId, ...]
    """The sites of the requested scope left out, as their version is not supported."""


def supported_scope(
    site_ids: Sequence[SiteId] | None,
    *,
    site_states: Mapping[SiteId, Mapping[str, object]],
    central_version: str = __version__,
) -> SupportedScope:
    """Narrow the sites to query, `None` meaning every site, to the supported ones.

    Takes the site states as `cmk.gui.sites.states()` returns them, which hold every site the
    connection knows.
    """
    requested = frozenset(site_states if site_ids is None else site_ids)
    unsupported = unsupported_sites(site_states, central_version=central_version)
    if not (left_out := requested & unsupported):
        return SupportedScope(site_ids=None if site_ids is None else list(site_ids), unsupported=())
    return SupportedScope(
        site_ids=sorted(requested - left_out), unsupported=tuple(sorted(left_out))
    )


def unsupported_sites(
    site_states: Mapping[SiteId, Mapping[str, object]], *, central_version: str = __version__
) -> frozenset[SiteId]:
    """The online sites whose Livestatus version is older than the central site's version.

    Takes the site states as `cmk.gui.sites.states()` returns them. Only the version base counts,
    so patch releases of the same version are supported. A site whose version is missing or
    can't be ordered counts as supported, so its data is never hidden on a guess, and so does
    every site while the central site's own version can't be ordered (an old-style master
    daily, whose version was only a date).
    """
    if (central := _parse(central_version)) is None or central.base is None:
        return frozenset()
    return frozenset(
        site_id
        for site_id, status in site_states.items()
        if status.get("state") == "online"
        and (remote := _parse(status.get("livestatus_version"))) is not None
        and remote.base is not None
        and remote.base < central.base
    )


def _parse(raw_version: object) -> Version | None:
    if not isinstance(raw_version, str):
        return None
    try:
        return Version.from_str(raw_version)
    except ValueError:
        return None
