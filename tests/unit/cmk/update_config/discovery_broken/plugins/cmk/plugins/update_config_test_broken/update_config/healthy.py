#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from logging import Logger
from typing import override

from cmk.update_config.internal import ExpiryVersion, UpdateAction


class _NoOpUpdate(UpdateAction):
    @override
    def __call__(self, logger: Logger, *, debug: bool) -> None:
        pass


update_action_update_config_test_healthy = _NoOpUpdate(
    name="update_config_test_healthy",
    title="Test update action next to broken modules",
    sort_index=0,
    expiry_version=ExpiryVersion.NEVER,
)
