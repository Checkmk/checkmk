#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Callable

from cmk.gui.config import Config
from cmk.gui.view_replacements import view_replacement_registry


def _may(*granted: str) -> Callable[[str], bool]:
    return lambda permission: permission in granted


def test_all_services_page_replaces_the_classic_view_with_the_new_views() -> None:
    replacement = view_replacement_registry["allservices"]

    assert replacement.menu_page.ident == "monitor_all_services"
    assert replacement.is_active(Config(default_monitoring_views="new"))


def test_all_services_page_does_not_replace_the_classic_view_with_the_classic_views() -> None:
    replacement = view_replacement_registry["allservices"]

    assert not replacement.is_active(Config(default_monitoring_views="classic"))


def test_all_services_page_is_shown_with_the_view_permission() -> None:
    entry = view_replacement_registry["allservices"].menu_page

    assert entry.is_permitted(_may("view.allservices"))


def test_all_services_page_is_hidden_without_the_view_permission() -> None:
    entry = view_replacement_registry["allservices"].menu_page

    assert not entry.is_permitted(_may())
