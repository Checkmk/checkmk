#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import datetime

import pytest
import time_machine

from cmk.agent_based.v2 import Result, State
from cmk.plugins.artec.agent_based import artec_documents
from cmk.plugins.artec.agent_based.artec_documents import check_artec_documents

_LAST_CHECK = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


@pytest.fixture(name="value_store")
def fixture_value_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    value_store: dict[str, object] = {}
    monkeypatch.setattr(artec_documents, "get_value_store", lambda: value_store)
    return value_store


def test_document_count_is_reported_with_its_rate(value_store: dict[str, object]) -> None:
    value_store["Sign count"] = (_LAST_CHECK.timestamp(), 1000)

    with time_machine.travel(_LAST_CHECK + datetime.timedelta(seconds=60), tick=False):
        results = list(check_artec_documents([["Sign count", "1600"]]))

    assert results == [Result(state=State.OK, summary="Sign: 1600 (10.00/s)")]


def test_document_counter_without_value_is_skipped(value_store: dict[str, object]) -> None:
    value_store["Amount Documents Count"] = (_LAST_CHECK.timestamp(), 1000)

    with time_machine.travel(_LAST_CHECK + datetime.timedelta(seconds=60), tick=False):
        results = list(
            check_artec_documents([["Replicate Count", ""], ["Amount Documents Count", "1600"]])
        )

    assert results == [Result(state=State.OK, summary="Amount Documents: 1600 (10.00/s)")]
