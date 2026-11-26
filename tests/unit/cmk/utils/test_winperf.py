#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import re
from pathlib import Path

from cmk.utils.winperf import WINPERF_DISABLE_MARKER


def test_disable_marker_matches_windows_agent() -> None:
    """The agent drops a counter object only for the value its own header spells.

    The header is in the data of //tests/unit:repo, hence the path relative to the
    runfiles root.
    """
    header = Path("agents/wnx/include/common/cfg_info.h").read_text()
    match = re.search(r'kDisableMarker\{"([^"]*)"\}', header)
    assert match is not None, "kDisableMarker is gone from cfg_info.h"
    assert match.group(1) == WINPERF_DISABLE_MARKER
