#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.gui.monitor.legacy_context import merge_contexts
from cmk.gui.type_defs import VisualContext

_DOWN_OR_UNREACHABLE: VisualContext = {
    "hoststate": {"hst0": "", "hst1": "on", "hst2": "on", "hstp": ""},
}


def test_filters_set_on_one_side_are_all_kept() -> None:
    context: VisualContext = {"host": {"host": "heute"}}

    assert merge_contexts(context, _DOWN_OR_UNREACHABLE, tag_groups=frozenset()) == (
        {**context, **_DOWN_OR_UNREACHABLE},
        [],
    )


def test_the_states_both_sides_check_are_kept() -> None:
    context: VisualContext = {"hoststate": {"hst0": "on", "hst1": "on", "hst2": "", "hstp": ""}}

    assert merge_contexts(context, _DOWN_OR_UNREACHABLE, tag_groups=frozenset()) == (
        {"hoststate": {"hst0": "", "hst1": "on", "hst2": "", "hstp": ""}},
        [],
    )


def test_states_in_common_with_none_apply_the_conditions_and_name_the_filter() -> None:
    context: VisualContext = {"hoststate": {"hst0": "on", "hst1": "", "hst2": "", "hstp": ""}}

    assert merge_contexts(context, _DOWN_OR_UNREACHABLE, tag_groups=frozenset()) == (
        _DOWN_OR_UNREACHABLE,
        ["hoststate"],
    )


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({"hst0": "on", "hst1": "on", "hst2": "on", "hstp": "on"}, id="every-state"),
        pytest.param({"hst0": "", "hst1": "", "hst2": "", "hstp": ""}, id="no-state"),
    ],
)
def test_a_filter_that_restricts_nothing_gives_way_to_the_conditions(
    value: dict[str, str],
) -> None:
    assert merge_contexts({"hoststate": value}, _DOWN_OR_UNREACHABLE, tag_groups=frozenset()) == (
        _DOWN_OR_UNREACHABLE,
        [],
    )


def test_a_condition_that_restricts_nothing_keeps_the_filter() -> None:
    context: VisualContext = {"host_acknowledged": {"is_host_acknowledged": "1"}}

    assert merge_contexts(
        context, {"host_acknowledged": {"is_host_acknowledged": "-1"}}, tag_groups=frozenset()
    ) == (context, [])


def test_a_flag_set_to_the_same_value_is_not_named() -> None:
    # The extra blank variable does not change what the flag selects.
    context: VisualContext = {"host_acknowledged": {"is_host_acknowledged": "0", "unused": ""}}
    conditions: VisualContext = {"host_acknowledged": {"is_host_acknowledged": "0"}}

    assert merge_contexts(context, conditions, tag_groups=frozenset()) == (conditions, [])


def test_a_flag_set_to_the_other_value_applies_the_conditions_and_names_the_filter() -> None:
    conditions: VisualContext = {"host_acknowledged": {"is_host_acknowledged": "0"}}

    assert merge_contexts(
        {"host_acknowledged": {"is_host_acknowledged": "1"}}, conditions, tag_groups=frozenset()
    ) == (conditions, ["host_acknowledged"])


def test_other_texts_cannot_be_combined_and_name_the_filter() -> None:
    conditions: VisualContext = {"hostregex": {"host_regex": "db"}}

    assert merge_contexts(
        {"hostregex": {"host_regex": "web"}}, conditions, tag_groups=frozenset()
    ) == (conditions, ["hostregex"])


def test_a_filter_on_several_fields_with_the_same_meaning_is_not_named() -> None:
    conditions: VisualContext = {"in_downtime": {"is_in_downtime": "0"}}

    assert merge_contexts(
        {"in_downtime": {"is_in_downtime": "0", "unused": ""}}, conditions, tag_groups=frozenset()
    ) == (conditions, [])


def test_a_filter_on_several_fields_with_another_meaning_is_named() -> None:
    conditions: VisualContext = {"in_downtime": {"is_in_downtime": "0"}}

    assert merge_contexts(
        {"in_downtime": {"is_in_downtime": "1"}}, conditions, tag_groups=frozenset()
    ) == (conditions, ["in_downtime"])


def test_a_filter_on_several_fields_picking_another_field_is_named() -> None:
    conditions: VisualContext = {
        "hosts_having_service_problems": {"hosts_having_services_crit": "on"}
    }

    assert merge_contexts(
        {"hosts_having_service_problems": {"hosts_having_services_warn": "on"}},
        conditions,
        tag_groups=frozenset(),
    ) == (conditions, ["hosts_having_service_problems"])


def test_a_filter_missing_from_the_catalog_set_to_the_same_value_is_not_named() -> None:
    conditions: VisualContext = {"not_in_the_catalog": {"var": "1"}}

    assert merge_contexts(conditions, conditions, tag_groups=frozenset()) == (conditions, [])


def test_a_filter_missing_from_the_catalog_set_to_another_value_is_named() -> None:
    conditions: VisualContext = {"not_in_the_catalog": {"var": "1"}}

    assert merge_contexts(
        {"not_in_the_catalog": {"var": "2"}}, conditions, tag_groups=frozenset()
    ) == (conditions, ["not_in_the_catalog"])
