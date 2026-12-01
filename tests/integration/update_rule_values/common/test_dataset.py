#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Merging the datasets of an edition and cutting the merge into parts."""

from pathlib import Path

import pytest

from tests.integration.update_rule_values.common.dataset import Dataset, merge
from tests.testlib.common.version import CMKVersion

OLD, NEW = "2.5.0", "2.5.0p17"


def _dataset(
    version: str, rulesets: dict[str, list[object]], dropped: dict[str, list[str]] | None = None
) -> Dataset:
    return Dataset(
        path=Path(f"{version}.repr.gz"),
        edition="pro",
        base_version=CMKVersion(version),
        generator_commit="abc",
        rulesets=rulesets,
        dropped=dropped or {},
    )


def test_merge_keeps_a_shared_value_once_with_both_versions() -> None:
    merged = merge(
        [
            _dataset(NEW, {"a": [{"x": 1, "y": 2}, {"new": True}]}),
            _dataset(OLD, {"a": [{"y": 2, "x": 1}, {"old": True}]}),
        ]
    )
    assert merged.versions == frozenset({OLD, NEW})
    # The older version's values first, in its order; what the newer one added after.
    assert merged.rulesets == {"a": [{"y": 2, "x": 1}, {"old": True}, {"new": True}]}
    assert merged.origins == {"a": [frozenset({OLD, NEW}), frozenset({OLD}), frozenset({NEW})]}


def test_merge_joins_the_dropped_reasons() -> None:
    merged = merge(
        [
            _dataset(OLD, {}, {"a": ["refused", "also refused"]}),
            _dataset(NEW, {}, {"a": ["refused"]}),
        ]
    )
    assert {(d.reason, d.versions) for d in merged.dropped["a"]} == {
        ("refused", frozenset({OLD, NEW})),
        ("also refused", frozenset({OLD})),
    }


def test_merge_refuses_several_editions_and_nothing() -> None:
    with pytest.raises(ValueError, match="no dataset"):
        merge([])
    other = _dataset(NEW, {})
    object.__setattr__(other, "edition", "community")
    with pytest.raises(ValueError, match="several editions"):
        merge([_dataset(OLD, {}), other])


def test_parts_partition_the_rulesets() -> None:
    merged = merge([_dataset(OLD, {name: [1] for name in "abcde"}, {"f": ["refused"]})])
    parts = [merged.part(index, 3) for index in range(3)]
    assert [sorted(part.rulesets) for part in parts] == [["a", "d"], ["b", "e"], ["c"]]
    assert [sorted(part.dropped) for part in parts] == [[], [], ["f"]]
    assert all(part.origins.keys() == part.rulesets.keys() for part in parts)
    assert all(part.versions == merged.versions for part in parts)
