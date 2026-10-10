#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from logging import Logger
from typing import override

from cmk.update_config.internal import (
    ConflictMode,
    ExpiryVersion,
    PreUpdateAction,
    UpdateAction,
)


class _NoOpPreUpdate(PreUpdateAction):
    @override
    def __call__(self, logger: Logger, conflict_mode: ConflictMode, *, debug: bool) -> None:
        pass


class _NoOpUpdate(UpdateAction):
    @override
    def __call__(self, logger: Logger, *, debug: bool) -> None:
        pass


pre_update_action_update_config_test = _NoOpPreUpdate(
    name="update_config_test_pre",
    title="Test pre-update action",
    sort_index=0,
    expiry_version=ExpiryVersion.NEVER,
)

# The definition order is the reverse of the expected execution order,
# so the tests see whether the loaded actions are sorted.

# Its name sorts before the others, so only the sort index puts it last.
update_action_update_config_test_late = _NoOpUpdate(
    name="update_config_test_0_late",
    title="Test update action, late",
    sort_index=2,
    expiry_version=ExpiryVersion.NEVER,
)

update_action_update_config_test_b = _NoOpUpdate(
    name="update_config_test_b",
    title="Test update action, tied with a",
    sort_index=1,
    expiry_version=ExpiryVersion.NEVER,
)

update_action_update_config_test_a = _NoOpUpdate(
    name="update_config_test_a",
    title="Test update action, tied with b",
    sort_index=1,
    expiry_version=ExpiryVersion.NEVER,
)
