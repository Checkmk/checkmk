#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Constants the Windows bakery plug-ins share with the Windows agent itself."""

from typing import Final

# The Windows agent reads this value in place of a winperf section name and drops
# the counter object instead of producing a section for it. The agent spells it
# kDisableMarker, see agents/wnx/include/common/cfg_info.h.
WINPERF_DISABLE_MARKER: Final = "$DISABLE"
