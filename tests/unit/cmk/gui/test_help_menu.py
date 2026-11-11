#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.gui import help_menu
from cmk.gui.main_menu import MainMenuRegistry


@pytest.mark.usefixtures("request_context")
def test_unack_incomp_werks_button_links_to_filtered_werks() -> None:
    registry = MainMenuRegistry()
    help_menu.register(
        registry,
        help_menu.default_info_line,
        list,
        list,
        list,
    )

    header = registry.menu_help().header
    assert header is not None
    assert header.trigger_button is not None
    assert header.trigger_button.target_url == "change_log.py?show_unack=1"


@pytest.mark.usefixtures("request_context")
def test_keyboard_shortcuts_entry_reveals_keyboard_help_without_navigating() -> None:
    entry = next(
        entry for entry in help_menu.default_learning_entries() if entry.id == "keyboard_shortcuts"
    )

    assert entry.reveals_keyboard_help is True
    assert entry.url is None
