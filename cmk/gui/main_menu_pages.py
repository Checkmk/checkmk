#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Plain GUI pages that want an entry in a main menu.

Views, dashboards and pagetypes reach a main menu through their own stores. A
plain `Page` has no store, so its entry is described by a `MainMenuPage`.

A page registers its entry here from where the page itself is registered, so
the sidebar snap-in that builds the menu does not import the page. That
snap-in is edition-independent, so a non-free feature plugin registers its
entry the same way. Edition gating comes for free: a plugin only loads in the
editions that ship it.

A page that replaces a classic view registers its entry with the replacement
instead, see `cmk.gui.view_replacements`: whether it is offered depends on the
configuration.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override, Protocol

import cmk.ccc.plugin_registry
from cmk.gui.type_defs import Visual


class PermissionChecker(Protocol):
    """Checks whether the user may do something, given a permission name.

    The purpose of this protocol is to inject the user's `may` method without
    depending on the user here. We prefer a plain check over the
    `UserPermissions` that sibling hooks take, because that one needs a user id,
    so the hook would have to read the logged-in user to get it. This is
    simpler and easier to test. The menu builder still passes the logged-in
    user's check.
    """

    def __call__(self, permission_name: str, /) -> bool: ...


def _everybody(_may: PermissionChecker) -> bool:
    return True


@dataclass(frozen=True)
class MainMenuPage:
    """A page's menu entry.

    `visual_spec` is a callable rather than a value so its title is translated
    per request, in the visitor's language.

    `is_permitted` decides whether a user sees the entry. It gets the user's
    permission check, `may`, rather than reading the logged-in user itself.
    By default, everybody sees the entry.
    """

    ident: str
    visual_spec: Callable[[], Visual]
    is_permitted: Callable[[PermissionChecker], bool] = _everybody


class MainMenuPageRegistry(cmk.ccc.plugin_registry.Registry[MainMenuPage]):
    @override
    def plugin_name(self, instance: MainMenuPage) -> str:
        return instance.ident


main_menu_page_registry = MainMenuPageRegistry()
