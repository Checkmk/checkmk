#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.agent_based.v2 import Result, State
from cmk.plugins.checkmk.agent_based.mkeventd_status import (
    check_mkeventd_status,
    parse_mkeventd_status,
)


def test_event_console_not_answering_is_critical() -> None:
    # Only the site's header: The status socket exists, but no status came.
    section = parse_mkeventd_status([['["heute"]']])

    assert list(check_mkeventd_status("heute", section)) == [
        Result(state=State.CRIT, summary="Not answering")
    ]
