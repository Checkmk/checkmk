#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.plugins.ibm_svc.rulesets.ibm_svc_enclosure import migrate


@pytest.mark.parametrize(
    "old, expected",
    [
        pytest.param(
            {}, {"levels_lower_online_canisters": ("all_online", None)}, id="nothing_configured"
        ),
        pytest.param(
            {"levels_lower_online_canisters": False},
            {"levels_lower_online_canisters": ("all_online", None)},
            id="all_online",
        ),
        pytest.param(
            {"levels_lower_online_canisters": (2, 1)},
            {"levels_lower_online_canisters": ("levels", ("fixed", (2, 1)))},
            id="fixed_levels",
        ),
        pytest.param(
            {"levels_lower_online_canisters": ("levels", ("fixed", (2, 1)))},
            {"levels_lower_online_canisters": ("levels", ("fixed", (2, 1)))},
            id="already_migrated",
        ),
    ],
)
def test_migrate(old: object, expected: dict[str, object]) -> None:
    assert migrate(old) == expected
