#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Pages that take the place of classic views.

A page registers its replacement here from where the page itself is registered,
so the places that link to the view, e.g. the Monitor menu, do not import the
page. Whether a replacement is active depends on the configuration, which the
registering package decides.

Replacing a view only works in one direction: while the page is shown, the view
it replaces is not. While the page is not shown, e.g. because the user may not
see it, the view's own spec decides, so a hidden view stays hidden.

This is scaffolding for while the monitoring pages and the classic views
coexist: remove it together with the classic views it replaces.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import override

import cmk.ccc.plugin_registry
from cmk.gui.config import Config
from cmk.gui.main_menu_pages import MainMenuPage, PermissionChecker


@dataclass(frozen=True)
class ViewReplacement:
    """A page that takes the place of the classic view `view_name`.

    `menu_page` is the page's main menu entry, offered instead of the view's.
    `is_active` decides whether the page replaces the view with a configuration.
    """

    view_name: str
    menu_page: MainMenuPage
    is_active: Callable[[Config], bool]


class ViewReplacementRegistry(cmk.ccc.plugin_registry.Registry[ViewReplacement]):
    """The replacements by the name of the view they replace: at most one per view."""

    @override
    def plugin_name(self, instance: ViewReplacement) -> str:
        return instance.view_name

    def in_effect(self, config: Config, may: PermissionChecker) -> Sequence[ViewReplacement]:
        """The replacements that take the place of their view: active with `config` and with a
        page that a user with permission check `may` may see."""
        return [
            replacement
            for replacement in self.values()
            if replacement.is_active(config) and replacement.menu_page.is_permitted(may)
        ]


view_replacement_registry = ViewReplacementRegistry()
