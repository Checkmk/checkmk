#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.werks.tool.flavor import MinimalPath

# releases: 2.5.0b1, 2.5.0p3, and from 3.0 on semantic versions: 3.0.0-beta.1, 3.0.0, 3.0.10
VERSION_REGEX = r"^\d+\.\d+\.\d+([ipb]\d+|-beta\.[1-9]\d*)?$"


def version_from_defines_make(content: bytes) -> str | None:
    for line in content.splitlines():
        if line.startswith(b"VERSION"):
            return line.split(b"=", 1)[1].strip().decode("utf-8")
    return None


def read_current_version(werks_parent_dir: MinimalPath) -> str | None:
    if not (defines_make := werks_parent_dir / "defines.make").is_file():
        return None
    return version_from_defines_make(defines_make.read_bytes())
