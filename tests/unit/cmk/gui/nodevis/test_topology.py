#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Callable

from cmk.gui.main_menu_pages import main_menu_page_registry

TOPOLOGY_PERMISSION = "general.parent_child_topology"


def _may(*granted: str) -> Callable[[str], bool]:
    return lambda permission: permission in granted


def test_topology_menu_entry_is_shown_with_the_topology_permission() -> None:
    entry = main_menu_page_registry["parent_child_topology"]
    assert entry.is_permitted(_may(TOPOLOGY_PERMISSION))


def test_topology_menu_entry_is_hidden_without_the_topology_permission() -> None:
    entry = main_menu_page_registry["parent_child_topology"]
    assert not entry.is_permitted(_may())
