#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The kinds of elements users can publish, provided by the components that own them."""

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import Literal, override, TypeGuard

from cmk.ccc.plugin_registry import Registry
from cmk.ccc.user import UserId


@dataclass(frozen=True)
class ElementKind:
    name: str
    """As in the name of its file, e.g. "views" or "graph_collections"."""
    title: str
    category: Literal["visual", "pagetype"]
    type_name: str
    permission_section: str
    """Prefixes the instance permissions, e.g. "view" in "view.<ID>"."""
    ids: Callable[[], Collection[tuple[UserId, str]]]
    """The IDs of the published elements by owner and of the built-ins, owned by
    ``UserId.builtin()``. Private elements are left out: only their owner sees them."""
    invalidate_caches: Callable[[], None] = lambda: None
    """Called after the files of this kind were changed outside of the owning component."""

    def instance_permission(self, element_id: str) -> str:
        """Registered via ``dynamic_permission_registry``, e.g. "view.cpu"."""
        return f"{self.permission_section}.{element_id}"


def is_published(element: object) -> TypeGuard[dict[str, object]]:
    return isinstance(element, dict) and bool(element.get("public"))


@dataclass(frozen=True)
class UserElementKindProvider:
    ident: str
    kinds: Callable[[], Iterable[ElementKind]]


class UserElementKindProviderRegistry(Registry[UserElementKindProvider]):
    @override
    def plugin_name(self, instance: UserElementKindProvider) -> str:
        return instance.ident


user_element_kind_provider_registry = UserElementKindProviderRegistry()
