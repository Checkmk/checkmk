#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from typing import Literal

import pytest
from pydantic import TypeAdapter, ValidationError

from cmk.ccc.site import SiteId
from cmk.gui.monitor.hosts._api._filters import parse_as_livestatus_filter, scope_filter_by_site
from cmk.gui.monitor.shared import (
    AndNode,
    BooleanCondition,
    FilterNode,
    FolderCondition,
    LabelChoiceCondition,
    NameChoiceCondition,
    NotNode,
    NumericCondition,
    NumericOp,
    OrNode,
    SiteChoiceCondition,
    StateChoiceCondition,
    StringCondition,
    StringOp,
    TimestampCondition,
    TimestampOp,
)
from tests.testlib.unit.gui.web_test_app import SetConfig


def test_query_builder_nested_conditions_and_nodes() -> None:
    nodes = AndNode(
        type="and",
        children=[
            StringCondition(type="condition", field="name", op="contains", value="heute"),
            OrNode(
                type="or",
                children=[
                    StringCondition(type="condition", field="name", op="matches", value="gestern"),
                    NumericCondition(type="condition", field="num_services", op="eq", value=42),
                ],
            ),
            NotNode(
                type="not",
                child=OrNode(
                    type="or",
                    children=[
                        BooleanCondition(
                            type="condition", field="acknowledged", op="eq", value=True
                        ),
                        StringCondition(
                            type="condition", field="alias", op="matches", value="Zukunft"
                        ),
                    ],
                ),
            ),
        ],
    )

    value = parse_as_livestatus_filter(nodes)
    expected = (
        "Filter: name ~~ heute\n"
        "Filter: name ~ gestern\n"
        "Filter: num_services = 42\n"
        "Or: 2\n"
        "Filter: acknowledged = 1\n"
        "Filter: alias ~ Zukunft\n"
        "Or: 2\n"
        "Negate:\n"
        "And: 3"
    )

    assert value == expected


@pytest.mark.parametrize(
    "op, ls_op",
    [
        ("contains", "~~"),
        ("matches", "~"),
    ],
)
def test_query_builder_string_condition(op: StringOp, ls_op: str) -> None:
    condition = StringCondition(type="condition", field="name", op=op, value="heute")
    assert parse_as_livestatus_filter(condition) == f"Filter: name {ls_op} heute"


_TITLES = {"": "Main", "dc_muc": "Data center Munich", "network": "Netzwerk"}


def test_query_builder_folder_condition() -> None:
    condition = FolderCondition(
        type="condition", field="folder", op="contains", value="Data center"
    )
    assert (
        parse_as_livestatus_filter(condition, setup_folders=lambda: _TITLES)
        == "Filter: filename = /wato/dc_muc/hosts.mk"
    )


def test_query_builder_folder_condition_selects_nothing_without_a_matching_title() -> None:
    """Emitting no filter at all would select every host, so it says "no host" out loud."""
    condition = FolderCondition(type="condition", field="folder", op="contains", value="dc_muc")

    assert parse_as_livestatus_filter(condition, setup_folders=lambda: _TITLES) == "\n".join(  # noqa: FLY002
        [
            "Filter: state >= 0",
            "Negate:",
        ]
    )


def test_query_builder_folder_condition_counts_as_a_single_child() -> None:
    """A folder condition may need several filters, which must not skew the and/or counts."""
    nodes = AndNode(
        type="and",
        children=[
            StringCondition(type="condition", field="name", op="contains", value="heute"),
            # All three titles carry an "n", so negating it selects the hosts left over: those
            # in no folder Setup knows a title for.
            NotNode(
                type="not",
                child=FolderCondition(type="condition", field="folder", op="contains", value="n"),
            ),
        ],
    )

    expected = "\n".join(  # noqa: FLY002
        [
            "Filter: name ~~ heute",
            "Filter: filename = /wato/hosts.mk",
            "Filter: filename = /wato/dc_muc/hosts.mk",
            "Filter: filename = /wato/network/hosts.mk",
            "Or: 3",
            "Negate:",
            "And: 2",
        ]
    )

    assert parse_as_livestatus_filter(nodes, setup_folders=lambda: _TITLES) == expected


@pytest.mark.parametrize(
    "op, ls_op",
    [
        ("eq", "="),
        ("lt", "<"),
        ("lte", "<="),
        ("gt", ">"),
        ("gte", ">="),
    ],
)
def test_query_builder_numeric_condition(op: NumericOp, ls_op: str) -> None:
    condition = NumericCondition(type="condition", field="num_services", op=op, value=42)
    assert parse_as_livestatus_filter(condition) == f"Filter: num_services {ls_op} 42"


@pytest.mark.parametrize(
    "value, ls_value",
    [
        (True, 1),
        (False, 0),
    ],
)
def test_query_builder_boolean_condition(value: bool, ls_value: int) -> None:
    condition = BooleanCondition(type="condition", field="acknowledged", op="eq", value=value)
    assert parse_as_livestatus_filter(condition) == f"Filter: acknowledged = {ls_value}"


@pytest.mark.parametrize(
    "value, expected",
    [
        (True, "Filter: scheduled_downtime_depth > 0"),
        (False, "Filter: scheduled_downtime_depth = 0"),
    ],
)
def test_query_builder_downtime_condition(value: bool, expected: str) -> None:
    condition = BooleanCondition(type="condition", field="in_downtime", op="eq", value=value)
    assert parse_as_livestatus_filter(condition) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        pytest.param(
            True,
            "Filter: modified_attributes_list >= active_checks_enabled\n"
            "Filter: active_checks_enabled = 0\n"
            "And: 2",
            id="manually disabled",
        ),
        pytest.param(
            False,
            "Filter: modified_attributes_list >= active_checks_enabled\n"
            "Filter: active_checks_enabled = 0\n"
            "And: 2\n"
            "Negate:",
            id="not manually disabled",
        ),
    ],
)
def test_query_builder_active_checks_disabled_condition(value: bool, expected: str) -> None:
    condition = BooleanCondition(
        type="condition", field="active_checks_disabled", op="eq", value=value
    )
    assert parse_as_livestatus_filter(condition) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        pytest.param(
            True,
            "Filter: modified_attributes_list >= passive_checks_enabled\n"
            "Filter: accept_passive_checks = 0\n"
            "And: 2",
            id="manually disabled",
        ),
        pytest.param(
            False,
            "Filter: modified_attributes_list >= passive_checks_enabled\n"
            "Filter: accept_passive_checks = 0\n"
            "And: 2\n"
            "Negate:",
            id="not manually disabled",
        ),
    ],
)
def test_query_builder_passive_checks_disabled_condition(value: bool, expected: str) -> None:
    condition = BooleanCondition(
        type="condition", field="passive_checks_disabled", op="eq", value=value
    )
    assert parse_as_livestatus_filter(condition) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        (True, "Filter: comments !="),
        (False, "Filter: comments ="),
    ],
)
def test_query_builder_has_comments_condition(value: bool, expected: str) -> None:
    condition = BooleanCondition(type="condition", field="has_comments", op="eq", value=value)
    assert parse_as_livestatus_filter(condition) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        (True, "Filter: staleness >= 3.5"),
        (False, "Filter: staleness < 3.5"),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_query_builder_stale_condition(value: bool, expected: str, set_config: SetConfig) -> None:
    condition = BooleanCondition(type="condition", field="stale", op="eq", value=value)
    with set_config(staleness_threshold=3.5):
        assert parse_as_livestatus_filter(condition) == expected


def test_query_builder_state_choice_single_no_or() -> None:
    condition = StateChoiceCondition(type="condition", field="state", op="one_of", value=["DOWN"])
    value = parse_as_livestatus_filter(condition)
    expected = "\n".join(  # noqa: FLY002
        [
            "Filter: state = 1",
            "Filter: has_been_checked = 1",
            "And: 2",
        ]
    )

    assert value == expected


def test_query_builder_state_choice_multiple_with_or() -> None:
    condition = StateChoiceCondition(
        type="condition",
        field="state",
        op="one_of",
        value=["DOWN", "UNREACHABLE"],
    )

    value = parse_as_livestatus_filter(condition)
    expected = "\n".join(  # noqa: FLY002
        [
            "Filter: state = 1",
            "Filter: has_been_checked = 1",
            "And: 2",
            "Filter: state = 2",
            "Filter: has_been_checked = 1",
            "And: 2",
            "Or: 2",
        ]
    )

    assert value == expected


def test_query_builder_state_choice_pending_matches_has_been_checked_only() -> None:
    """A pending host's raw ``state`` column is meaningless, so 'PENDING' is not translated into a
    ``state = X`` filter at all - only into ``has_been_checked``."""
    condition = StateChoiceCondition(
        type="condition", field="state", op="one_of", value=["PENDING"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: has_been_checked = 0"


def test_query_builder_state_choice_mixes_pending_and_real_states() -> None:
    condition = StateChoiceCondition(
        type="condition", field="state", op="one_of", value=["UP", "PENDING"]
    )

    value = parse_as_livestatus_filter(condition)
    expected = "\n".join(  # noqa: FLY002
        [
            "Filter: state = 0",
            "Filter: has_been_checked = 1",
            "And: 2",
            "Filter: has_been_checked = 0",
            "Or: 2",
        ]
    )

    assert value == expected


def test_query_builder_label_choice_single_no_and() -> None:
    condition = LabelChoiceCondition(
        type="condition", field="labels", op="all_of", value=["cmk/os_family:linux"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: labels = 'cmk/os_family' 'linux'"


def test_query_builder_label_choice_multiple_with_and() -> None:
    condition = LabelChoiceCondition(
        type="condition",
        field="tags",
        op="all_of",
        value=["criticality:prod", "networking:core"],
    )

    expected = "\n".join(  # noqa: FLY002
        [
            "Filter: tags = 'criticality' 'prod'",
            "Filter: tags = 'networking' 'core'",
            "And: 2",
        ]
    )

    assert parse_as_livestatus_filter(condition) == expected


def test_label_choice_condition_rejects_a_newline() -> None:
    payload = {
        "type": "condition",
        "field": "labels",
        "op": "all_of",
        "value": ["key:va\nlue"],
    }

    with pytest.raises(ValidationError):
        TypeAdapter(FilterNode).validate_python(  # astrein: disable=pydantic-type-adapter
            payload, strict=False
        )


def test_query_builder_label_choice_splits_on_the_first_colon_only() -> None:
    condition = LabelChoiceCondition(
        type="condition", field="labels", op="all_of", value=["url:https://example.com"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: labels = 'url' 'https://example.com'"


def test_query_builder_label_choice_value_prefix_matches_by_regex() -> None:
    condition = LabelChoiceCondition(
        type="condition", field="labels", op="all_of", value=["cmk/os_family:lin*"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: labels ~ 'cmk/os_family' '^lin'"


def test_query_builder_label_choice_key_prefix_matches_the_names_column() -> None:
    condition = LabelChoiceCondition(
        type="condition", field="labels", op="all_of", value=["cmk/os*"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: label_names ~ ^cmk/os"


def test_query_builder_tag_key_prefix_matches_its_own_names_column() -> None:
    condition = LabelChoiceCondition(type="condition", field="tags", op="all_of", value=["crit*"])

    assert parse_as_livestatus_filter(condition) == "Filter: tag_names ~ ^crit"


def test_query_builder_label_any_value_matches_the_key_in_the_names_column() -> None:
    condition = LabelChoiceCondition(
        type="condition", field="labels", op="all_of", value=["cmk/os_family:*"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: label_names >= cmk/os_family"


def test_query_builder_tag_any_value_matches_the_group_in_the_names_column() -> None:
    condition = LabelChoiceCondition(
        type="condition", field="tags", op="all_of", value=["criticality:*"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: tag_names >= criticality"


@pytest.mark.parametrize(
    "pair",
    [
        pytest.param("*", id="only-star"),
        pytest.param(":*", id="any-value-without-key"),
    ],
)
def test_label_choice_condition_rejects_an_incomplete_pair(pair: str) -> None:
    payload = {"type": "condition", "field": "labels", "op": "all_of", "value": [pair]}

    with pytest.raises(ValidationError):
        TypeAdapter(FilterNode).validate_python(  # astrein: disable=pydantic-type-adapter
            payload, strict=False
        )


@pytest.mark.parametrize(
    "pair, expected",
    [
        pytest.param("role:", "Filter: labels = 'role' ''", id="empty value"),
        pytest.param("env:prod\\*", "Filter: labels = 'env' 'prod*'", id="value ending in star"),
        pytest.param("env:\\*", "Filter: labels = 'env' '*'", id="value of just a star"),
    ],
)
def test_query_builder_label_choice_matches_an_exact_value(pair: str, expected: str) -> None:
    condition = LabelChoiceCondition(type="condition", field="labels", op="all_of", value=[pair])

    assert parse_as_livestatus_filter(condition) == expected


def test_query_builder_label_choice_prefix_is_a_literal_not_a_pattern() -> None:
    condition = LabelChoiceCondition(
        type="condition", field="labels", op="all_of", value=["cmk/os_family:a.b*"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: labels ~ 'cmk/os_family' '^a\\.b'"


def test_query_builder_name_choice_single_no_or() -> None:
    condition = NameChoiceCondition(
        type="condition", field="contact_groups", op="one_of", value=["all"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: contact_groups >= all"


def test_query_builder_name_choice_multiple_with_or() -> None:
    condition = NameChoiceCondition(
        type="condition", field="contacts", op="one_of", value=["alice", "bob"]
    )

    expected = "\n".join(  # noqa: FLY002
        [
            "Filter: contacts >= alice",
            "Filter: contacts >= bob",
            "Or: 2",
        ]
    )

    assert parse_as_livestatus_filter(condition) == expected


def test_query_builder_name_choice_multiple_with_and() -> None:
    condition = NameChoiceCondition(
        type="condition", field="contact_groups", op="all_of", value=["ops", "dev"]
    )

    expected = "\n".join(  # noqa: FLY002
        [
            "Filter: contact_groups >= ops",
            "Filter: contact_groups >= dev",
            "And: 2",
        ]
    )

    assert parse_as_livestatus_filter(condition) == expected


def test_query_builder_name_choice_prefix_matches_by_regex() -> None:
    condition = NameChoiceCondition(
        type="condition", field="contact_groups", op="one_of", value=["ops*"]
    )

    assert parse_as_livestatus_filter(condition) == "Filter: contact_groups ~ ^ops"


def test_query_builder_name_choice_matches_host_groups() -> None:
    condition = NameChoiceCondition(type="condition", field="groups", op="one_of", value=["linux"])

    assert parse_as_livestatus_filter(condition) == "Filter: groups >= linux"


_SITE_ID = SiteId("NO_SITE")


def test_scope_filter_by_site_bare_condition() -> None:
    condition = SiteChoiceCondition(
        type="condition",
        field="site_id",
        op="one_of",
        value=[_SITE_ID],
    )

    scoped = scope_filter_by_site(condition)
    residual, site_ids = scoped.node, scoped.site_scope(frozenset({_SITE_ID, SiteId("other")}))

    assert residual is None
    assert site_ids == [_SITE_ID]


def test_scope_filter_by_site_negated_condition_is_a_complement() -> None:
    node = NotNode(
        type="not",
        child=SiteChoiceCondition(
            type="condition",
            field="site_id",
            op="one_of",
            value=[_SITE_ID],
        ),
    )

    scoped = scope_filter_by_site(node)
    residual, site_ids = scoped.node, scoped.site_scope(frozenset({_SITE_ID, SiteId("other")}))

    assert residual is None
    assert site_ids == [SiteId("other")]


def test_scope_filter_by_site_negating_every_site_yields_empty_set() -> None:
    node = NotNode(
        type="not",
        child=SiteChoiceCondition(
            type="condition",
            field="site_id",
            op="one_of",
            value=[_SITE_ID],
        ),
    )

    site_ids = scope_filter_by_site(node).site_scope(frozenset({_SITE_ID}))

    assert site_ids == []


def test_scope_filter_by_site_and_combined_with_unrelated_condition() -> None:
    node = AndNode(
        type="and",
        children=[
            SiteChoiceCondition(
                type="condition",
                field="site_id",
                op="one_of",
                value=[_SITE_ID],
            ),
            StringCondition(type="condition", field="name", op="contains", value="heute"),
        ],
    )

    scoped = scope_filter_by_site(node)
    residual, site_ids = scoped.node, scoped.site_scope(frozenset({_SITE_ID}))

    assert residual == StringCondition(type="condition", field="name", op="contains", value="heute")
    assert site_ids == [_SITE_ID]


def test_scope_filter_by_site_at_various_and_nesting_depths() -> None:
    node = AndNode(
        type="and",
        children=[
            AndNode(
                type="and",
                children=[
                    SiteChoiceCondition(
                        type="condition",
                        field="site_id",
                        op="one_of",
                        value=[_SITE_ID],
                    ),
                    StringCondition(type="condition", field="name", op="contains", value="heute"),
                ],
            ),
            NumericCondition(type="condition", field="num_services", op="gt", value=0),
        ],
    )

    scoped = scope_filter_by_site(node)
    residual, site_ids = scoped.node, scoped.site_scope(frozenset({_SITE_ID}))

    assert residual == AndNode(
        type="and",
        children=[
            StringCondition(type="condition", field="name", op="contains", value="heute"),
            NumericCondition(type="condition", field="num_services", op="gt", value=0),
        ],
    )
    assert site_ids == [_SITE_ID]


def test_scope_filter_by_site_leaves_a_site_free_tree_unaffected() -> None:
    node = AndNode(
        type="and",
        children=[
            StringCondition(type="condition", field="name", op="contains", value="heute"),
            NumericCondition(type="condition", field="num_services", op="gt", value=0),
        ],
    )

    scoped = scope_filter_by_site(node)
    residual, site_ids = scoped.node, scoped.site_scope(frozenset({_SITE_ID}))

    assert residual == node
    assert site_ids is None


def test_scope_filter_by_site_rejects_a_second_site_condition() -> None:
    node = AndNode(
        type="and",
        children=[
            SiteChoiceCondition(
                type="condition",
                field="site_id",
                op="one_of",
                value=[_SITE_ID],
            ),
            SiteChoiceCondition(
                type="condition",
                field="site_id",
                op="one_of",
                value=[_SITE_ID],
            ),
        ],
    )

    with pytest.raises(ValueError, match="Only one"):
        scope_filter_by_site(node)


def test_scope_filter_by_site_rejects_nesting_under_or() -> None:
    node = OrNode(
        type="or",
        children=[
            SiteChoiceCondition(
                type="condition",
                field="site_id",
                op="one_of",
                value=[_SITE_ID],
            ),
            StringCondition(type="condition", field="name", op="contains", value="heute"),
        ],
    )

    with pytest.raises(ValueError, match="'or'"):
        scope_filter_by_site(node)


def test_scope_filter_by_site_rejects_negating_a_mixed_subtree() -> None:
    node = NotNode(
        type="not",
        child=AndNode(
            type="and",
            children=[
                SiteChoiceCondition(
                    type="condition",
                    field="site_id",
                    op="one_of",
                    value=[_SITE_ID],
                ),
                StringCondition(type="condition", field="name", op="contains", value="heute"),
            ],
        ),
    )

    with pytest.raises(ValueError, match="'or'"):
        scope_filter_by_site(node)


def test_scope_filter_by_site_keeps_a_site_that_is_gone() -> None:
    condition = SiteChoiceCondition(
        type="condition",
        field="site_id",
        op="one_of",
        value=[_SITE_ID, SiteId("gone")],
    )

    site_ids = scope_filter_by_site(condition).site_scope(frozenset({_SITE_ID}))

    assert set(site_ids or []) == {_SITE_ID, SiteId("gone")}


@pytest.mark.parametrize(
    "op, ls_op",
    [
        ("lt", "<"),
        ("lte", "<="),
        ("gt", ">"),
        ("gte", ">="),
    ],
)
@pytest.mark.parametrize("field", ["last_check", "last_state_change"])
def test_query_builder_timestamp_condition(
    field: Literal["last_check", "last_state_change"],
    op: TimestampOp,
    ls_op: str,
) -> None:
    condition = TimestampCondition(type="condition", field=field, op=op, value=1752405510)
    assert parse_as_livestatus_filter(condition) == f"Filter: {field} {ls_op} 1752405510"


def test_query_builder_timestamp_range() -> None:
    nodes = AndNode(
        type="and",
        children=[
            TimestampCondition(type="condition", field="last_check", op="gte", value=1752405510),
            TimestampCondition(type="condition", field="last_check", op="lte", value=1752491910),
        ],
    )

    value = parse_as_livestatus_filter(nodes)
    expected = "Filter: last_check >= 1752405510\nFilter: last_check <= 1752491910\nAnd: 2"

    assert value == expected


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("1752405510", id="numeric string"),
        pytest.param(1752405510.0, id="float"),
        pytest.param("2026-07-13T11:38:30Z", id="iso timestamp"),
        pytest.param(True, id="boolean"),
    ],
)
def test_timestamp_condition_only_accepts_unix_timestamps(value: object) -> None:
    payload = {"type": "condition", "field": "last_check", "op": "gte", "value": value}

    with pytest.raises(ValidationError):
        TypeAdapter(FilterNode).validate_python(  # astrein: disable=pydantic-type-adapter
            payload, strict=False
        )
