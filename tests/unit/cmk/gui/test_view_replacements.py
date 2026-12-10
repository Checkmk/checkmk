#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Callable
from typing import cast

from cmk.gui.config import Config
from cmk.gui.main_menu_pages import MainMenuPage, PermissionChecker
from cmk.gui.type_defs import Visual
from cmk.gui.view_replacements import ViewReplacement, ViewReplacementRegistry


def _may_anything(_permission: str) -> bool:
    return True


def _replacement(
    view_name: str,
    *,
    is_active: Callable[[Config], bool] = lambda _config: True,
    is_permitted: Callable[[PermissionChecker], bool] = lambda _may: True,
) -> ViewReplacement:
    page = MainMenuPage(f"new_{view_name}", lambda: cast(Visual, {}), is_permitted=is_permitted)
    return ViewReplacement(view_name, page, is_active)


def test_in_effect_skips_a_replacement_that_is_not_active_with_the_configuration() -> None:
    registry = ViewReplacementRegistry()
    registry.register(_replacement("replaced"))
    registry.register(_replacement("kept", is_active=lambda _config: False))

    assert [r.view_name for r in registry.in_effect(Config(), _may_anything)] == ["replaced"]


def test_in_effect_skips_a_replacement_whose_page_the_user_may_not_see() -> None:
    registry = ViewReplacementRegistry()
    registry.register(_replacement("replaced"))
    registry.register(_replacement("kept", is_permitted=lambda may: may("general.newpage")))

    in_effect = registry.in_effect(Config(), lambda permission: permission != "general.newpage")

    assert [r.view_name for r in in_effect] == ["replaced"]
