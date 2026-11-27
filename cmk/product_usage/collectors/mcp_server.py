#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

from cmk.ccc.site import get_omd_config
from cmk.product_usage.schema import McpServerData


def collect(omd_root: Path) -> McpServerData | None:
    if (value := get_omd_config(omd_root).get("CONFIG_MCP_SERVER")) is None:
        return None
    return McpServerData(is_enabled=value == "on")
