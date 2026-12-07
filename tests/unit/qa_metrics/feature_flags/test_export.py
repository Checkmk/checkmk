#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from pathlib import Path

import pytest

from cmk.flags.config import flag_names
from cmk.flags.descriptions import (
    DeprecatedFeature,
    ExperimentalFeature,
    FallbackToPrevious,
    Feature,
    UnfinishedFeature,
)
from cmk.rulesets.v1 import Help, Title
from tests.qa_metrics.feature_flags.export import main, report


@pytest.mark.parametrize(
    "feature, expected_stage",
    [
        pytest.param(
            UnfinishedFeature(ticket="CMK-1", description="d"), "unfinished", id="unfinished"
        ),
        pytest.param(
            ExperimentalFeature(ticket="CMK-1", title=Title("t"), help=Help("h")),
            "experimental",
            id="experimental",
        ),
        pytest.param(
            FallbackToPrevious(ticket="CMK-1", title=Title("t"), help=Help("h")),
            "fallback",
            id="fallback",
        ),
        pytest.param(
            DeprecatedFeature(ticket="CMK-1", title=Title("t"), help=Help("h")),
            "deprecated",
            id="deprecated",
        ),
    ],
)
def test_report_names_the_stage_of_a_flag(feature: Feature, expected_stage: str) -> None:
    assert report({"flag": feature}, commit="abc")["flags"] == [
        {"name": "flag", "stage": expected_stage, "ticket": "CMK-1"}
    ]


def test_report_lists_the_flags_by_name_with_their_tickets() -> None:
    assert report(
        {
            "zeta": UnfinishedFeature(ticket="CMK-2", description="d"),
            "alpha": UnfinishedFeature(ticket="CMK-1", description="d"),
        },
        commit="abc",
    ) == {
        "version": 1,
        "commit": "abc",
        "flags": [
            {"name": "alpha", "stage": "unfinished", "ticket": "CMK-1"},
            {"name": "zeta", "stage": "unfinished", "ticket": "CMK-2"},
        ],
    }


def test_main_writes_every_declared_flag(tmp_path: Path) -> None:
    output = tmp_path / "missing_dir" / "feature_flags.json"

    main(["--output", str(output), "--commit", "abc"])

    exported = json.loads(output.read_text())
    assert exported["commit"] == "abc"
    assert [flag["name"] for flag in exported["flags"]] == sorted(flag_names())
