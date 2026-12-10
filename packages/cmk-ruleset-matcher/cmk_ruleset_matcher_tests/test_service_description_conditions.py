#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Which services a rule's `service_description` condition is about."""

from collections.abc import Sequence

import pytest

from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName
from cmk.ruleset_matcher.labels import Labels
from cmk.ruleset_matcher.matcher import RuleConditionsSpec, RulesetMatcher, RuleSpec

HOST = HostName("my_host")

_SERVICES = (
    "Filesystem /var",
    "Filesystem /var/log",
    "Mounted Filesystem /var",
    "Temperature CPU",
    "FILESYSTEM /opt",
)


def _no_labels(_host_name: HostName) -> Labels:
    return {}


def _make_matcher() -> RulesetMatcher:
    return RulesetMatcher(
        host_tags={HOST: {}},
        host_paths={},
        all_configured_hosts=frozenset({HOST}),
        clusters_of={},
        nodes_of={},
    )


def _named(condition: RuleConditionsSpec) -> Sequence[str]:
    """The services of `_SERVICES` a rule with this condition is about.

    A fresh matcher per call, because the ruleset caches are keyed on the
    identity of the ruleset list and a freed list's address can come back.
    """
    matcher = _make_matcher()
    ruleset: Sequence[RuleSpec[str]] = [{"id": "01", "condition": condition, "value": "named"}]
    return [
        service
        for service in _SERVICES
        if matcher.get_service_values_all(HOST, service, {}, ruleset, _no_labels)
    ]


def test_a_pattern_also_names_a_service_whose_name_is_longer() -> None:
    condition: RuleConditionsSpec = {"service_description": [{"$regex": "Filesystem /var"}]}

    assert "Filesystem /var/log" in _named(condition)


def test_a_pattern_does_not_name_a_service_it_only_occurs_inside() -> None:
    condition: RuleConditionsSpec = {"service_description": [{"$regex": "Filesystem /var"}]}

    assert "Mounted Filesystem /var" not in _named(condition)


def test_several_patterns_name_the_services_of_any_of_them() -> None:
    condition: RuleConditionsSpec = {
        "service_description": [{"$regex": "Temperature"}, {"$regex": "Filesystem /var$"}]
    }

    assert _named(condition) == ["Filesystem /var", "Temperature CPU"]


def test_a_bare_pattern_names_what_a_regex_mapping_names() -> None:
    bare: RuleConditionsSpec = {"service_description": ["Temperature"]}
    mapping: RuleConditionsSpec = {"service_description": [{"$regex": "Temperature"}]}

    assert _named(bare) == _named(mapping) == ["Temperature CPU"]


def test_a_negated_condition_names_every_service_its_patterns_do_not() -> None:
    condition: RuleConditionsSpec = {"service_description": {"$nor": [{"$regex": "Filesystem "}]}}

    assert _named(condition) == ["Mounted Filesystem /var", "Temperature CPU", "FILESYSTEM /opt"]


def test_a_rule_without_a_service_condition_names_every_service() -> None:
    assert _named({}) == list(_SERVICES)


def test_an_empty_pattern_list_names_every_service() -> None:
    assert _named({"service_description": []}) == list(_SERVICES)


def test_a_negated_empty_pattern_list_names_no_service() -> None:
    # An empty list names every service, so its negation names none. It reads
    # nothing like the two above, because `{"$nor": []}` is a non-empty
    # mapping and takes the path that applies the negation.
    assert _named({"service_description": {"$nor": []}}) == []


def test_a_case_insensitive_pattern_keeps_its_flag_beside_another_pattern() -> None:
    # The patterns of a condition become one regular expression. A global
    # modifier is only valid at the start of one, so each pattern's modifier
    # is rewritten into a local group over its own part on the way.
    condition: RuleConditionsSpec = {
        "service_description": [{"$regex": "Temperature"}, {"$regex": "(?i)filesystem /opt"}]
    }

    assert _named(condition) == ["Temperature CPU", "FILESYSTEM /opt"]


def test_a_pattern_that_cannot_be_compiled_is_a_configuration_error() -> None:
    condition: RuleConditionsSpec = {"service_description": [{"$regex": "Filesystem ("}]}

    with pytest.raises(MKGeneralException):
        _named(condition)


def test_a_negated_condition_is_decided_apart_from_the_same_patterns_unnegated() -> None:
    # Both rules are asked about one service in one go, and the answer to the
    # first must not stand in for the answer to the second. The compiled
    # conditions tell them apart only if the negation is part of what makes
    # two of them equal -- the match cache is keyed on the compiled condition.
    matcher = _make_matcher()
    ruleset: Sequence[RuleSpec[str]] = [
        {
            "id": "01",
            "condition": {"service_description": [{"$regex": "Filesystem "}]},
            "value": "named",
        },
        {
            "id": "02",
            "condition": {"service_description": {"$nor": [{"$regex": "Filesystem "}]}},
            "value": "not named",
        },
    ]

    assert matcher.get_service_values_all(HOST, "Filesystem /var", {}, ruleset, _no_labels) == [
        "named"
    ]
