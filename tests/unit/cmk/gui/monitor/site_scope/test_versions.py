#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.ccc.site import SiteId
from cmk.gui.monitor.site_scope import supported_scope, SupportedScope, unsupported_sites

_CENTRAL = SiteId("central")
_OLD = SiteId("old")
_CENTRAL_VERSION = "3.0.1"


def _online(version: str) -> dict[str, object]:
    return {"state": "online", "livestatus_version": version}


@pytest.mark.parametrize("version", ["2.4.0p1", "2.5.0p20", "2.5.0-2026.11.30"])
def test_a_site_older_than_the_central_site_is_unsupported(version: str) -> None:
    assert unsupported_sites({_OLD: _online(version)}, central_version=_CENTRAL_VERSION) == {_OLD}


@pytest.mark.parametrize(
    "version", ["3.0.0", "3.0.0-beta.1", "3.0.1-rc.2", "3.0.2-daily.20261126", "3.1.0"]
)
def test_a_site_on_the_central_version_or_newer_is_supported(version: str) -> None:
    assert (
        unsupported_sites({_CENTRAL: _online(version)}, central_version=_CENTRAL_VERSION)
        == frozenset()
    )


@pytest.mark.parametrize("version", ["2026.11.30", "garbage"])
def test_a_site_whose_version_cannot_be_ordered_is_supported(version: str) -> None:
    assert (
        unsupported_sites({_OLD: _online(version)}, central_version=_CENTRAL_VERSION) == frozenset()
    )


def test_no_site_is_unsupported_while_the_central_version_cannot_be_ordered() -> None:
    assert unsupported_sites({_OLD: _online("2.5.0p20")}, central_version="2026.11.30") == (
        frozenset()
    )


def test_a_site_that_is_not_online_is_not_judged_by_its_version() -> None:
    assert (
        unsupported_sites(
            {_OLD: {"state": "dead", "livestatus_version": "2.5.0"}},
            central_version=_CENTRAL_VERSION,
        )
        == frozenset()
    )


def test_every_site_stays_in_scope_while_all_are_supported() -> None:
    assert supported_scope(
        None, site_states={_CENTRAL: _online("3.0.0")}, central_version=_CENTRAL_VERSION
    ) == SupportedScope(site_ids=None, unsupported=())


def test_an_unsupported_site_is_taken_out_of_every_site() -> None:
    site_states = {_CENTRAL: _online("3.0.0"), _OLD: _online("2.5.0p20")}

    assert supported_scope(
        None, site_states=site_states, central_version=_CENTRAL_VERSION
    ) == SupportedScope(site_ids=[_CENTRAL], unsupported=(_OLD,))


def test_an_unsupported_site_outside_the_requested_sites_is_not_named() -> None:
    site_states = {_CENTRAL: _online("3.0.0"), _OLD: _online("2.5.0p20")}

    assert supported_scope(
        [_CENTRAL], site_states=site_states, central_version=_CENTRAL_VERSION
    ) == SupportedScope(site_ids=[_CENTRAL], unsupported=())


def test_nothing_is_left_to_query_when_only_unsupported_sites_are_requested() -> None:
    site_states = {_CENTRAL: _online("3.0.0"), _OLD: _online("2.5.0p20")}

    assert supported_scope(
        [_OLD], site_states=site_states, central_version=_CENTRAL_VERSION
    ) == SupportedScope(site_ids=[], unsupported=(_OLD,))
