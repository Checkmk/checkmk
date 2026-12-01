#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

import pytest

from cmk.licensing.basics.licensed_edition import (
    CheckmkEdition,
    read_licensed_edition,
    write_licensed_edition,
)


@pytest.mark.parametrize("edition", list(CheckmkEdition))
def test_read_returns_written_edition(tmp_path: Path, edition: CheckmkEdition) -> None:
    path = tmp_path / "licensing" / "licensed_edition"
    write_licensed_edition(path, edition)
    assert read_licensed_edition(path) is edition


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(None, id="missing"),
        pytest.param("", id="empty"),
        pytest.param("cre\n", id="unknown edition"),
    ],
)
def test_read_returns_none_for_unusable_file(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "licensed_edition"
    if content is not None:
        path.write_text(content)
    assert read_licensed_edition(path) is None
