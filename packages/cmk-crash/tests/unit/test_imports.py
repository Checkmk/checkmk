#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


def test_import_cmk_crash() -> None:
    import cmk.crash  # noqa: F401  # ruff: ignore[import-outside-top-level]


def test_import_cmk_crash_reporting() -> None:
    import cmk.crash_reporting  # noqa: F401  # ruff: ignore[import-outside-top-level]
