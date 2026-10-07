#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.gui.main_menu import main_menu_registry
from cmk.shared_typing.main_menu import NavItemIdEnum


@pytest.mark.usefixtures("load_gui_plugins")
def test_the_community_main_menu_has_no_ai_assistant() -> None:
    assert NavItemIdEnum.ai_assistant not in main_menu_registry
