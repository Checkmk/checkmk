#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging

from cmk.ccc.version import Edition
from cmk.update_config import main


def test_load_actions_keeps_one_action_per_name(test_edition: Edition) -> None:
    actions = main.load_actions(test_edition, logging.getLogger(), debug=True)

    assert [a.name for a in actions.update].count("update_config_test_duplicate") == 1
