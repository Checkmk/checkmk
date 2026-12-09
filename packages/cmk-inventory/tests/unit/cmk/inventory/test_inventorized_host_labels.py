#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence

import pytest

from cmk.inventory.config import (
    InvHostLabelsConfig,
    InvHostLabelsConfigAttribute,
    InvHostLabelsConfigCaseConversion,
    InvHostLabelsConfigColumn,
    InvHostLabelsConfigReplaceRule,
    InvHostLabelsConfigRowFilter,
    InvHostLabelsConfigRowMatch,
    InvHostLabelsConfigValueMatch,
    InvHostLabelsConfigValueMatchOrReplace,
    InvHostLabelsLabeling,
    InvHostLabelsSource,
)
from cmk.inventory.inventorized_host_labels import compute_inv_host_labels
from cmk.inventory.trees import (
    MutableTree,
    SDKey,
    SDNodeName,
    SDValue,
)

_NO_CONVERSION = InvHostLabelsConfigCaseConversion(label="no_conversion", value="no_conversion")


def _config(
    *,
    path: str = "hardware.os",
    label_prefix: str = "cmk/inventory",
    case_conversion: InvHostLabelsConfigCaseConversion = _NO_CONVERSION,
    attributes: Sequence[InvHostLabelsConfigAttribute] = (),
    columns: Sequence[InvHostLabelsConfigColumn] = (),
) -> InvHostLabelsConfig:
    return InvHostLabelsConfig(
        source=InvHostLabelsSource(
            path=path,
            attributes=list(attributes),
            columns=list(columns),
        ),
        labeling=InvHostLabelsLabeling(
            label_prefix=label_prefix,
            case_conversion=case_conversion,
        ),
    )


def _tree_with_attributes(pairs: Mapping[SDKey, SDValue]) -> MutableTree:
    tree = MutableTree()
    tree.add(path=(SDNodeName("hardware"), SDNodeName("os")), pairs=[pairs])
    return tree


def _tree_with_table(rows: Sequence[Mapping[SDKey, SDValue]]) -> MutableTree:
    tree = MutableTree()
    tree.add(
        path=(SDNodeName("hardware"), SDNodeName("os")), key_columns=[SDKey("name")], rows=rows
    )
    return tree


@pytest.mark.parametrize(
    "attribute, result",
    [
        pytest.param(
            InvHostLabelsConfigAttribute(
                label_name="label-name",
                key_match="key",
                value_match=("use_value", None),
            ),
            {"cmk/inventory/label-name": "value"},
            id="use_value",
        ),
        pytest.param(
            InvHostLabelsConfigAttribute(
                label_name="label-name",
                key_match="key",
                value_match=(
                    "use_value_if_matches",
                    InvHostLabelsConfigValueMatch(value_match="v.*"),
                ),
            ),
            {"cmk/inventory/label-name": "value"},
            id="use_value_if_matches",
        ),
        pytest.param(
            InvHostLabelsConfigAttribute(
                label_name="label-name",
                key_match="key",
                value_match=(
                    "use_value_if_matches",
                    InvHostLabelsConfigValueMatch(value_match="nope"),
                ),
            ),
            {},
            id="use_value_if_matches-no-match",
        ),
        pytest.param(
            InvHostLabelsConfigAttribute(
                label_name="label-name",
                key_match="key",
                value_match=(
                    "match_and_replace_value",
                    [InvHostLabelsConfigReplaceRule(value_match="v.*", value_replacement="VALUE")],
                ),
            ),
            {"cmk/inventory/label-name": "VALUE"},
            id="match_and_replace-single",
        ),
        pytest.param(
            InvHostLabelsConfigAttribute(
                label_name="label-name",
                key_match="key",
                value_match=(
                    "match_and_replace_value",
                    [InvHostLabelsConfigReplaceRule(value_match="v(.*)", value_replacement=r"V\1")],
                ),
            ),
            {"cmk/inventory/label-name": "Value"},
            id="match_and_replace-group",
        ),
        pytest.param(
            InvHostLabelsConfigAttribute(
                label_name="label-name",
                key_match="key",
                value_match=(
                    "match_and_replace_value",
                    [InvHostLabelsConfigReplaceRule(value_match="al", value_replacement="AL")],
                ),
            ),
            {"cmk/inventory/label-name": "AL"},
            id="match_and_replace-replaces-whole-value",
        ),
        pytest.param(
            InvHostLabelsConfigAttribute(
                label_name="label-name",
                key_match="key",
                value_match=(
                    "match_and_replace_value",
                    [
                        InvHostLabelsConfigReplaceRule(
                            value_match="nope", value_replacement="NOPE"
                        ),
                        InvHostLabelsConfigReplaceRule(
                            value_match="val.*", value_replacement="SECOND"
                        ),
                    ],
                ),
            ),
            {"cmk/inventory/label-name": "SECOND"},
            id="match_and_replace-first-matching-rule-wins",
        ),
        pytest.param(
            InvHostLabelsConfigAttribute(
                label_name="label-name",
                key_match="key",
                value_match=(
                    "match_and_replace_value",
                    [InvHostLabelsConfigReplaceRule(value_match="nope", value_replacement="NOPE")],
                ),
            ),
            {},
            id="match_and_replace-no-rule-matches-drops-value",
        ),
    ],
)
def test_compute_inv_host_labels_from_attributes(
    attribute: InvHostLabelsConfigAttribute, result: Mapping[str, str]
) -> None:
    assert (
        compute_inv_host_labels(
            _tree_with_attributes({SDKey("key"): "value"}),
            [_config(attributes=[attribute])],
        )
        == result
    )


def test_compute_inv_host_labels_from_table_first_row_wins() -> None:
    assert compute_inv_host_labels(
        _tree_with_table(
            [
                {SDKey("name"): "value2"},
                {SDKey("name"): "value1"},
            ]
        ),
        [
            _config(
                columns=[
                    InvHostLabelsConfigColumn(
                        label_name="label-name",
                        column="name",
                        row_filter=("all_rows", None),
                        value_match=("use_value", None),
                    )
                ]
            )
        ],
    ) == {"cmk/inventory/label-name": "value2"}


def test_compute_inv_host_labels_from_table_cross_column_with_row_filter() -> None:
    assert compute_inv_host_labels(
        _tree_with_table(
            [
                {SDKey("name"): "apache2", SDKey("version"): "2.4"},
                {SDKey("name"): "nginx", SDKey("version"): "1.18"},
            ]
        ),
        [
            _config(
                columns=[
                    InvHostLabelsConfigColumn(
                        label_name="webserver-version",
                        column="version",
                        row_filter=(
                            "matching_rows",
                            InvHostLabelsConfigRowMatch(column="name", value_match="apache"),
                        ),
                        value_match=("use_value", None),
                    )
                ]
            )
        ],
    ) == {"cmk/inventory/webserver-version": "2.4"}


def test_compute_inv_host_labels_configurable_prefix() -> None:
    assert compute_inv_host_labels(
        _tree_with_attributes({SDKey("key"): "value"}),
        [
            _config(
                label_prefix="my-prefix",
                attributes=[
                    InvHostLabelsConfigAttribute(
                        label_name="label-name",
                        key_match="key",
                        value_match=("use_value", None),
                    )
                ],
            )
        ],
    ) == {"my-prefix/label-name": "value"}


def test_compute_inv_host_labels_empty_prefix_has_no_leading_slash() -> None:
    assert compute_inv_host_labels(
        _tree_with_attributes({SDKey("key"): "value"}),
        [
            _config(
                label_prefix="",
                attributes=[
                    InvHostLabelsConfigAttribute(
                        label_name="label-name",
                        key_match="key",
                        value_match=("use_value", None),
                    )
                ],
            )
        ],
    ) == {"label-name": "value"}


def test_compute_inv_host_labels_case_conversion() -> None:
    assert compute_inv_host_labels(
        _tree_with_attributes({SDKey("key"): "MixedCase"}),
        [
            _config(
                case_conversion=InvHostLabelsConfigCaseConversion(label="upper", value="lower"),
                attributes=[
                    InvHostLabelsConfigAttribute(
                        label_name="Label-Name",
                        key_match="key",
                        value_match=("use_value", None),
                    )
                ],
            )
        ],
    ) == {"cmk/inventory/LABEL-NAME": "mixedcase"}


def _attribute(
    *,
    key_match: str = "key",
    label_name: str = "label-name",
    value_match: InvHostLabelsConfigValueMatchOrReplace = ("use_value", None),
) -> InvHostLabelsConfigAttribute:
    return InvHostLabelsConfigAttribute(
        label_name=label_name, key_match=key_match, value_match=value_match
    )


def _column(
    *,
    column: str = "version",
    row_filter: InvHostLabelsConfigRowFilter = ("all_rows", None),
) -> InvHostLabelsConfigColumn:
    return InvHostLabelsConfigColumn(
        label_name="label-name",
        column=column,
        row_filter=row_filter,
        value_match=("use_value", None),
    )


def test_compute_inv_host_labels_from_missing_node() -> None:
    assert (
        compute_inv_host_labels(
            _tree_with_attributes({SDKey("key"): "value"}),
            [_config(path="hardware.cpu", attributes=[_attribute()])],
        )
        == {}
    )


@pytest.mark.parametrize(
    "pairs",
    [
        pytest.param({}, id="missing-key"),
        pytest.param({SDKey("key"): None}, id="none"),
        pytest.param({SDKey("key"): ""}, id="empty"),
    ],
)
def test_compute_inv_host_labels_from_single_value_without_value(
    pairs: Mapping[SDKey, SDValue],
) -> None:
    assert (
        compute_inv_host_labels(_tree_with_attributes(pairs), [_config(attributes=[_attribute()])])
        == {}
    )


@pytest.mark.parametrize(
    "value, expression, label_value",
    [
        pytest.param(True, "^True$", "True", id="bool"),
        pytest.param(1.5, "^1\\.5$", "1.5", id="float"),
        pytest.param(1073741824, "^1073741824$", "1073741824", id="int"),
    ],
)
def test_compute_inv_host_labels_matches_the_raw_value_as_text(
    value: SDValue, expression: str, label_value: str
) -> None:
    assert compute_inv_host_labels(
        _tree_with_attributes({SDKey("key"): value}),
        [
            _config(
                attributes=[
                    _attribute(
                        value_match=(
                            "use_value_if_matches",
                            InvHostLabelsConfigValueMatch(value_match=expression),
                        )
                    )
                ]
            )
        ],
    ) == {"cmk/inventory/label-name": label_value}


def test_compute_inv_host_labels_converts_the_case_after_matching() -> None:
    assert compute_inv_host_labels(
        _tree_with_attributes({SDKey("key"): "Apache2"}),
        [
            _config(
                case_conversion=InvHostLabelsConfigCaseConversion(label="lower", value="lower"),
                attributes=[
                    _attribute(
                        label_name="Web-Server",
                        value_match=(
                            "use_value_if_matches",
                            InvHostLabelsConfigValueMatch(value_match="^Apache"),
                        ),
                    )
                ],
            )
        ],
    ) == {"cmk/inventory/web-server": "apache2"}


def test_compute_inv_host_labels_converts_the_value_to_uppercase() -> None:
    assert compute_inv_host_labels(
        _tree_with_attributes({SDKey("key"): "value"}),
        [
            _config(
                case_conversion=InvHostLabelsConfigCaseConversion(
                    label="no_conversion", value="upper"
                ),
                attributes=[_attribute()],
            )
        ],
    ) == {"cmk/inventory/label-name": "VALUE"}


def test_compute_inv_host_labels_drops_an_empty_replacement() -> None:
    assert (
        compute_inv_host_labels(
            _tree_with_attributes({SDKey("key"): "value"}),
            [
                _config(
                    attributes=[
                        _attribute(
                            value_match=(
                                "match_and_replace_value",
                                [
                                    InvHostLabelsConfigReplaceRule(
                                        value_match="value", value_replacement=""
                                    )
                                ],
                            )
                        )
                    ]
                )
            ],
        )
        == {}
    )


def test_compute_inv_host_labels_from_table_skips_rows_without_the_column() -> None:
    assert compute_inv_host_labels(
        _tree_with_table(
            [
                {SDKey("name"): "apache2"},
                {SDKey("name"): "nginx", SDKey("version"): "1.18"},
            ]
        ),
        [_config(columns=[_column()])],
    ) == {"cmk/inventory/label-name": "1.18"}


def test_compute_inv_host_labels_row_selection_skips_rows_without_the_filter_column() -> None:
    assert compute_inv_host_labels(
        _tree_with_table(
            [
                {SDKey("name"): "apache2", SDKey("version"): "2.4"},
                {
                    SDKey("name"): "nginx",
                    SDKey("vendor"): "F5",
                    SDKey("version"): "1.18",
                },
            ]
        ),
        [
            _config(
                columns=[
                    _column(
                        row_filter=(
                            "matching_rows",
                            InvHostLabelsConfigRowMatch(column="vendor", value_match=".*"),
                        )
                    )
                ]
            )
        ],
    ) == {"cmk/inventory/label-name": "1.18"}


def test_compute_inv_host_labels_first_configuration_wins_for_the_same_label_name() -> None:
    assert compute_inv_host_labels(
        _tree_with_attributes({SDKey("first"): "1", SDKey("second"): "2"}),
        [
            _config(attributes=[_attribute(key_match="first")]),
            _config(attributes=[_attribute(key_match="second")]),
        ],
    ) == {"cmk/inventory/label-name": "1"}


def _tree_with_two_nodes() -> MutableTree:
    tree = MutableTree()
    tree.add(path=(SDNodeName("hardware"),), pairs=[{SDKey("key"): "hardware"}])
    tree.add(path=(SDNodeName("software"),), pairs=[{SDKey("key"): "software"}])
    return tree


def test_compute_inv_host_labels_combines_configurations_of_different_paths() -> None:
    assert compute_inv_host_labels(
        _tree_with_two_nodes(),
        [
            _config(path="hardware", attributes=[_attribute(label_name="hw")]),
            _config(path="software", attributes=[_attribute(label_name="sw")]),
        ],
    ) == {"cmk/inventory/hw": "hardware", "cmk/inventory/sw": "software"}


def _software_tree_with_attributes_and_table() -> MutableTree:
    tree = MutableTree()
    tree.add(
        path=(SDNodeName("software"),),
        pairs=[{SDKey("key"): "value"}],
        key_columns=[SDKey("name")],
        rows=[{SDKey("name"): "nginx", SDKey("version"): "1.18"}],
    )
    return tree


def test_compute_inv_host_labels_from_single_values_and_table_columns_of_one_node() -> None:
    assert compute_inv_host_labels(
        _software_tree_with_attributes_and_table(),
        [
            _config(
                path="software",
                attributes=[_attribute(label_name="single")],
                columns=[_column()],
            )
        ],
    ) == {"cmk/inventory/single": "value", "cmk/inventory/label-name": "1.18"}
