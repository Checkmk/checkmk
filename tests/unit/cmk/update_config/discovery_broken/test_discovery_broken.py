#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging

import pytest

from cmk.ccc.version import Edition
from cmk.update_config import main


def test_load_actions_reports_and_skips_broken_modules(
    test_edition: Edition, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        actions = main.load_actions(test_edition, logging.getLogger(), debug=False)

    assert "update_config_test_healthy" in {a.name for a in actions.update}
    assert sorted(r.getMessage() for r in caplog.records) == [
        "Error in update action plug-in: cmk.plugins.update_config_test_broken.update_config.one: one",
        "Error in update action plug-in: cmk.plugins.update_config_test_broken.update_config.two: two",
    ]


def test_load_actions_raises_on_broken_module_in_debug_mode(test_edition: Edition) -> None:
    with pytest.raises(ImportError):
        main.load_actions(test_edition, logging.getLogger(), debug=True)
