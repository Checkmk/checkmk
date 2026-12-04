#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from cmk.ccc.site import SiteId
from cmk.livestatus_client import MultiSiteConnection


class SitesUnreachableError(Exception):
    """Raised when nothing was found because the sites asked did not answer. ``errors`` holds the
    error of each of them."""

    def __init__(self, errors: Mapping[SiteId, str]) -> None:
        super().__init__(errors)
        self.errors = errors


@dataclass(frozen=True)
class CommandOutcome:
    """For how many targets a command was sent, and the sites that did not answer, whose targets
    were skipped."""

    count: int
    unreachable_sites: tuple[str, ...] = ()


def unreachable_sites(
    connection: MultiSiteConnection, asked: Iterable[SiteId]
) -> dict[SiteId, str]:
    """The sites among ``asked`` that did not answer, with their errors. Ask after the query was
    read: a site is marked dead when it fails during the query."""
    dead = connection.dead_sites()
    return {
        site_id: str(dead[site_id].get("exception", ""))
        for site_id in sorted(set(asked) & dead.keys())
    }


def outcome_unless_unreachable(count: int, unreachable: Mapping[SiteId, str]) -> CommandOutcome:
    """The outcome of a command for ``count`` targets. Raises SitesUnreachableError if it reached
    none of them while sites did not answer: the targets may have been on those."""
    if not count and unreachable:
        raise SitesUnreachableError(unreachable)
    return CommandOutcome(count, tuple(unreachable))
