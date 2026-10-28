#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.gui.pagetypes import all_page_types
from cmk.gui.permissions import permission_section_registry
from cmk.gui.visuals.type import visual_type_registry
from cmk.gui.watolib.user_element_kinds import user_element_kind_provider_registry


def test_every_visual_and_page_type_is_an_element_kind() -> None:
    kinds = {
        (kind.category, kind.type_name)
        for provider in user_element_kind_provider_registry.values()
        for kind in provider.kinds()
    }

    assert {("visual", ident) for ident in visual_type_registry} <= kinds
    assert {("pagetype", type_name) for type_name in all_page_types()} <= kinds


def test_the_published_elements_of_every_kind_have_permissions() -> None:
    sections = {
        kind.permission_section
        for provider in user_element_kind_provider_registry.values()
        for kind in provider.kinds()
    }

    assert sections <= set(permission_section_registry)
