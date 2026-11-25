#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from typing import Final

SHARE_MACRO: Final = "$SHARE$"
SERVICE_PREFIX: Final = "SMB Share "


def service_name(prefix: str, name: str, share: str) -> str:
    # Before rule sets had endpoints, the service name was "SMB Share <share>" with
    # every "$" removed. Keep that, so migrated rules do not rename their services.
    resolved = name.replace(SHARE_MACRO, share.replace("$", ""))
    return f"{SERVICE_PREFIX}{resolved}" if prefix == "auto" else resolved
