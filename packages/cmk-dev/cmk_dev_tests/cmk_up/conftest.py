#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Fixtures for every unit test of cmk-up."""

from pathlib import Path

import pytest
from cmk_up import cli as cmk_up


@pytest.fixture(autouse=True)
def _private_recent_playbooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs in tests must not land in the developer's cmk-up history."""
    monkeypatch.setattr(cmk_up, "RECENT_PATH", tmp_path / "recent.json")
