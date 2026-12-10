#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.checkengine.helper_interface import HelperMode


@pytest.mark.parametrize("helper_mode", list(HelperMode))
def test_helper_mode_is_found_by_its_mode(helper_mode: HelperMode) -> None:
    assert HelperMode.from_mode(helper_mode.value) is helper_mode


def test_helper_mode_refuses_an_unknown_mode() -> None:
    with pytest.raises(ValueError):
        HelperMode.from_mode("rtc")


@pytest.mark.parametrize(
    ("helper_mode", "option"),
    [
        pytest.param(HelperMode.CHECKING, None, id="checking"),
        pytest.param(HelperMode.DISCOVERY, "--check-discovery", id="discovery"),
        pytest.param(HelperMode.INVENTORY, "--check-inventory", id="inventory"),
    ],
)
def test_helper_mode_checker_option(helper_mode: HelperMode, option: str | None) -> None:
    assert helper_mode.checker_option == option
