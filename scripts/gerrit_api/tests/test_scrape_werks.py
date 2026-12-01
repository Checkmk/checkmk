#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import csv
import io

import pytest

from scripts.gerrit_api.client import TChangeStatus
from scripts.gerrit_api.scrape_werks import CSVEntry, is_werk_listed, write_csv
from scripts.gerrit_api.werks import WerkImpact


@pytest.mark.parametrize(
    "change_status, werk_version",
    [
        pytest.param(TChangeStatus.MERGED, "2.5.0p23", id="merged-matching-version"),
        pytest.param(TChangeStatus.NEW, "2.5.0p23", id="open-matching-version"),
        pytest.param(TChangeStatus.MERGED, None, id="merged-no-version"),
    ],
)
def test_werk_is_listed(change_status: TChangeStatus, werk_version: str | None) -> None:
    assert is_werk_listed("2.5.0p23", change_status, werk_version)


@pytest.mark.parametrize(
    "change_status, werk_version",
    [
        pytest.param(TChangeStatus.NEW, None, id="open-no-version"),
        pytest.param(TChangeStatus.MERGED, "2.5.0p22", id="merged-other-version"),
        pytest.param(TChangeStatus.NEW, "2.5.0p24", id="open-other-version"),
    ],
)
def test_werk_is_not_listed(change_status: TChangeStatus, werk_version: str | None) -> None:
    assert not is_werk_listed("2.5.0p23", change_status, werk_version)


def test_csv_columns_are_kept_when_summary_contains_commas() -> None:
    entry = CSVEntry(
        change_url="https://review.lan.tribe29.com/c/check_mk/+/168858",
        jira_url="None",
        change_status=TChangeStatus.MERGED,
        is_reviewed=False,
        tested=True,
        werk_id="https://checkmk.com/werk/22829",
        werk_version=None,
        werk_summary="Collect operating system, users, languages",
        werk_impact=WerkImpact.LOW,
    )
    file = io.StringIO()

    write_csv(file, [entry])

    header, row = csv.reader(io.StringIO(file.getvalue()))
    assert dict(zip(header, row, strict=True))["Werk summary"] == (
        "Collect operating system, users, languages"
    )
