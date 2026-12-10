#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Matching a service rule on the service identity rather than on the service name."""

from collections.abc import Sequence

import pytest

from cmk.ccc.hostaddress import HostName

# The identity types are the package's own; a caller outside it passes the ServiceID it
# already has, which is structurally the same tuple.
from cmk.ruleset_matcher._type_defs import Item, ServiceID
from cmk.ruleset_matcher.conditions import ServiceIDCondition, ServiceIDConditions
from cmk.ruleset_matcher.labels import Labels
from cmk.ruleset_matcher.matcher import RulesetMatcher, RuleSpec

_HOST = HostName("host")

# Two services of one host that render the same name, the way the SNMP- and the TCP-based
# "CPU utilization" plug-ins do.
_SHARED_NAME = "CPU utilization"
_TCP: ServiceID = ("cpu_util_tcp", None)
_SNMP: ServiceID = ("cpu_util_snmp", None)


def _no_host_labels(_host_name: HostName) -> Labels:
    return {}


def _matcher() -> RulesetMatcher:
    return RulesetMatcher(
        host_tags={_HOST: {}},
        host_paths={},
        all_configured_hosts=frozenset({_HOST}),
        clusters_of={},
        nodes_of={},
    )


def _identity(service_id: ServiceID) -> ServiceIDCondition:
    """The identity of one service; a plug-in without items names it with "any item"."""
    check_plugin_name, item = service_id
    return {
        "check_plugin_name": check_plugin_name,
        "item": ("any", None) if item is None else ("exact", item),
    }


def _rule_on_whole_check_plugins(*check_plugin_names: str) -> Sequence[RuleSpec[bool]]:
    return [
        {
            "id": "01",
            "condition": {
                "service_id": [
                    {"check_plugin_name": name, "item": ("any", None)}
                    for name in check_plugin_names
                ]
            },
            "value": True,
        }
    ]


def _rule_on_identities(*service_ids: ServiceID) -> Sequence[RuleSpec[bool]]:
    return [
        {
            "id": "01",
            "condition": {"service_id": [_identity(service_id) for service_id in service_ids]},
            "value": True,
        }
    ]


def _rule_on_all_but_identities(*service_ids: ServiceID) -> Sequence[RuleSpec[bool]]:
    return [
        {
            "id": "01",
            "condition": {
                "service_id": {"$nor": [_identity(service_id) for service_id in service_ids]}
            },
            "value": True,
        }
    ]


def _rule_on_name(name: str) -> Sequence[RuleSpec[bool]]:
    return [
        {"id": "01", "condition": {"service_description": [{"$regex": f"{name}$"}]}, "value": True}
    ]


def _rule_on_name_and_identity(name: str, service_id: ServiceID) -> Sequence[RuleSpec[bool]]:
    return [
        {
            "id": "01",
            "condition": {
                "service_description": [{"$regex": f"{name}$"}],
                "service_id": [_identity(service_id)],
            },
            "value": True,
        }
    ]


_DISABLE_BY_NAME: RuleSpec[bool] = {
    "id": "by-name",
    "condition": {"service_description": [{"$regex": f"{_SHARED_NAME}$"}]},
    "value": True,
}

_ENABLE_BY_IDENTITY: RuleSpec[bool] = {
    "id": "by-identity",
    "condition": {"service_id": [_identity(_TCP)]},
    "value": False,
}


def _matches(
    matcher: RulesetMatcher,
    ruleset: Sequence[RuleSpec[bool]],
    service_name: str = _SHARED_NAME,
    service_id: ServiceID | None = None,
) -> bool:
    return matcher.get_service_bool_value(
        _HOST, service_name, {}, ruleset, _no_host_labels, service_id
    )


def test_identity_condition_matches_only_the_service_it_names() -> None:
    """The two services share a name, so one matcher must tell them apart by identity"""
    matcher = _matcher()
    ruleset = _rule_on_identities(_TCP)

    assert _matches(matcher, ruleset, service_id=_TCP)
    assert not _matches(matcher, ruleset, service_id=_SNMP)


@pytest.mark.parametrize(
    "item, expected",
    [
        pytest.param("/var", True, id="the item it names"),
        pytest.param("/home", False, id="another item of the same plug-in"),
        pytest.param(None, False, id="no item at all"),
    ],
)
def test_identity_condition_distinguishes_the_items_of_one_plugin(
    item: Item, expected: bool
) -> None:
    matcher = _matcher()

    assert (
        _matches(matcher, _rule_on_identities(("df", "/var")), service_id=("df", item)) is expected
    )


def test_an_identity_naming_any_item_matches_every_service_of_the_plugin() -> None:
    matcher = _matcher()
    ruleset = _rule_on_whole_check_plugins("df")

    assert _matches(matcher, ruleset, service_id=("df", "/var"))
    assert _matches(matcher, ruleset, service_id=("df", "/home"))
    assert not _matches(matcher, ruleset, service_id=("mounts", "/var"))


def test_one_rule_names_an_item_of_one_plugin_and_every_item_of_another() -> None:
    """The two kinds of item selection are entries of one list and are ORed"""
    matcher = _matcher()
    ruleset: Sequence[RuleSpec[bool]] = [
        {
            "id": "01",
            "condition": {
                "service_id": [
                    {"check_plugin_name": "df", "item": ("exact", "/var")},
                    {"check_plugin_name": "mounts", "item": ("any", None)},
                ]
            },
            "value": True,
        }
    ]

    assert _matches(matcher, ruleset, service_id=("df", "/var"))
    assert not _matches(matcher, ruleset, service_id=("df", "/home"))
    assert _matches(matcher, ruleset, service_id=("mounts", "/home"))


def test_identity_condition_does_not_match_a_service_without_an_identity() -> None:
    """Active checks, custom checks and the PING services reach the ruleset without one"""
    assert not _matches(_matcher(), _rule_on_identities(_TCP))


def test_negated_identity_condition_matches_every_other_identity() -> None:
    matcher = _matcher()
    ruleset = _rule_on_all_but_identities(_TCP)

    assert not _matches(matcher, ruleset, service_id=_TCP)
    assert _matches(matcher, ruleset, service_id=_SNMP)


def test_a_negated_identity_naming_any_item_spares_every_service_of_the_plugin() -> None:
    matcher = _matcher()
    ruleset: Sequence[RuleSpec[bool]] = [
        {
            "id": "01",
            "condition": {
                "service_id": {"$nor": [{"check_plugin_name": "df", "item": ("any", None)}]}
            },
            "value": True,
        }
    ]

    assert not _matches(matcher, ruleset, service_id=("df", "/var"))
    assert not _matches(matcher, ruleset, service_id=("df", None))
    assert _matches(matcher, ruleset, service_id=("mounts", "/var"))


def test_negated_identity_condition_does_not_match_a_service_without_an_identity() -> None:
    assert not _matches(_matcher(), _rule_on_all_but_identities(_TCP))


def test_name_condition_matches_whichever_identity_the_caller_supplies() -> None:
    matcher = _matcher()
    ruleset = _rule_on_name(_SHARED_NAME)

    assert _matches(matcher, ruleset, service_id=_TCP)
    assert _matches(matcher, ruleset, service_id=_SNMP)
    assert _matches(matcher, ruleset)


@pytest.mark.parametrize(
    "conditions",
    [
        pytest.param([], id="an empty list"),
        pytest.param({"$nor": []}, id="an empty negated list"),
    ],
)
def test_a_rule_naming_no_identity_matches_every_service(
    conditions: ServiceIDConditions,
) -> None:
    matcher = _matcher()
    ruleset: Sequence[RuleSpec[bool]] = [
        {"id": "01", "condition": {"service_id": conditions}, "value": True}
    ]

    assert _matches(matcher, ruleset, service_id=_TCP)
    assert _matches(matcher, ruleset)


def test_a_rule_carrying_both_conditions_needs_both_of_them_to_match() -> None:
    """The conditions of a rule are ANDed, whichever kinds they are"""
    matcher = _matcher()
    ruleset = _rule_on_name_and_identity(_SHARED_NAME, _TCP)

    assert _matches(matcher, ruleset, service_id=_TCP)
    assert not _matches(matcher, ruleset, service_id=_SNMP)
    assert not _matches(matcher, ruleset, "Another service", _TCP)


@pytest.mark.parametrize(
    "ruleset, expected",
    [
        pytest.param(
            [_ENABLE_BY_IDENTITY, _DISABLE_BY_NAME], False, id="the identity rule comes first"
        ),
        pytest.param([_DISABLE_BY_NAME, _ENABLE_BY_IDENTITY], True, id="the name rule comes first"),
    ],
)
def test_the_first_matching_rule_decides_whichever_kind_it_names_services_by(
    ruleset: Sequence[RuleSpec[bool]], expected: bool
) -> None:
    """A rule naming identities takes its turn in the order like any other rule

    The service this asks about is named by both rules: by its name in the one, by its
    identity in the other.
    """
    assert _matches(_matcher(), ruleset, service_id=_TCP) is expected


def test_a_rule_is_skipped_when_it_does_not_name_the_service_by_its_identity() -> None:
    """The enabling rule names the other service of the pair, so the name rule decides

    The two services share a name, so the rule naming one of them by its identity must
    not answer for the other one.
    """
    assert _matches(_matcher(), [_ENABLE_BY_IDENTITY, _DISABLE_BY_NAME], service_id=_SNMP)
