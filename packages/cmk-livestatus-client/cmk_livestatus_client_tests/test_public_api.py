#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import subprocess
import sys


def test_timeperiod_lookup_import_skips_commands_and_rrd_tables() -> None:
    # Other tests import these modules during collection, so start a fresh interpreter.
    script = """
import sys
from cmk.livestatus_client import get_optional_timeperiods_active_map
print(*sys.modules, sep="\\n")
"""

    loaded = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    assert "cmk.livestatus_client._api.commands" not in loaded
    assert "cmk.livestatus_client.tables" not in loaded
