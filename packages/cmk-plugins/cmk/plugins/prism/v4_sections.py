#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from typing import Final

V4_SECTIONS: Final = (
    "hosts",
    "alerts",
    "containers",
    "vms",
    "remote_support",
    "nodes",
    "host_nics",
    "storage_pools",
    "ha",
    "clusters",
    "protection_policies",
)
