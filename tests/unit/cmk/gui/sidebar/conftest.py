#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# ruff: noqa: ARG001  # Unused fixtures are needed for setup side effects

import pytest

from cmk.utils.redis import get_redis_client


@pytest.fixture(name="snapin_cache_store")
def fixture_snapin_cache_store(
    allow_redis: None, use_fakeredis_client: None, patch_theme: None
) -> None:
    get_redis_client().flushall()
