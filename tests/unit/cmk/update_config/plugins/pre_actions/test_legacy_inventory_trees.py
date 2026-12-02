#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging

import pytest

from cmk.update_config.lib import ExpiryVersion
from cmk.update_config.plugins.pre_actions.legacy_inventory_trees import LegacyInventoryTrees
from cmk.update_config.plugins.pre_actions.utils import ConflictMode

_LEGACY_TREE_COUNT = 5


def _result(duration: object) -> object:
    return {"host_name": "host", "path": "/path", "duration": duration, "size": 1}


def _run(
    caplog: pytest.LogCaptureFixture,
    legacy_tree_count: int,
    results: object,
    from_version: str | None = None,
) -> None:
    action = LegacyInventoryTrees(
        name="legacy_inventory_trees",
        title="title",
        sort_index=100,
        expiry_version=ExpiryVersion.CMK_260,
        count_legacy_trees=lambda: legacy_tree_count,
        load_transformation_results=lambda: results,
        read_from_version=lambda: from_version,
    )
    with caplog.at_level(logging.WARNING):
        action(logging.getLogger("test"), ConflictMode.ABORT)


def test_no_warning_without_legacy_trees(caplog: pytest.LogCaptureFixture) -> None:
    _run(caplog, 0, [_result(1.0)])
    assert not caplog.records


def test_warning_without_transformation_results(caplog: pytest.LogCaptureFixture) -> None:
    _run(caplog, _LEGACY_TREE_COUNT, [])
    assert (
        "HW/SW Inventory: 5 inventory trees are still stored in the old file format. With"
        " Checkmk 3.1.0, this format can no longer be read. To prevent data loss, all trees"
        " must be converted before you update to it.\n"
        "A nightly job converts the remaining trees step by step,"
        " see Werk #18033 (https://checkmk.com/werk/18033)"
        " and Werk #19981 (https://checkmk.com/werk/19981).\n"
        "To convert all remaining trees now, run as site user:\n"
        "    cmk-transform-inventory-trees --all\n"
        "Depending on the number of trees, this can take a long time."
        " Preferably run it outside business hours.\n"
        "To see which trees are left, run:\n"
        "    cmk-transform-inventory-trees --show-results\n"
        "Once all trees are converted, this warning no longer appears. The update continues."
    ) in caplog.text


def test_warning_estimates_remaining_duration(caplog: pytest.LogCaptureFixture) -> None:
    _run(caplog, _LEGACY_TREE_COUNT, [_result(0.5), _result(1.5)])
    assert (
        "this can take a long time (based on the trees converted so far, about 5.00 s)."
    ) in caplog.text


def test_estimate_ignores_whole_second_durations(caplog: pytest.LogCaptureFixture) -> None:
    _run(caplog, _LEGACY_TREE_COUNT, [_result(0), _result(2.0)])
    assert "(based on the trees converted so far, about 10.0 s)." in caplog.text


def test_no_estimate_from_malformed_results(caplog: pytest.LogCaptureFixture) -> None:
    _run(caplog, _LEGACY_TREE_COUNT, {"duration": 1.0})
    assert "this can take a long time. Preferably" in caplog.text


def test_no_warning_on_update_from_before_the_transformation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _run(caplog, _LEGACY_TREE_COUNT, [], "2.4.0p20.community")
    assert not caplog.records


def test_warning_on_update_from_a_version_with_the_transformation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _run(caplog, _LEGACY_TREE_COUNT, [], "2.5.0p21.community")
    assert "HW/SW Inventory: 5 inventory trees are still stored in the old file format." in (
        caplog.text
    )
