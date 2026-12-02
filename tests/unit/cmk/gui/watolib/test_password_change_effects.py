#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.gui.watolib.passwords import PasswordChangeEffectRegistry


def test_registrations_add_up_without_duplicates() -> None:
    registry = PasswordChangeEffectRegistry()

    registry.register(
        affected_domains_add=["core"],
        affected_domains_edit=["core", "otel"],
        affected_domains_delete=["core", "otel"],
    )
    registry.register(
        affected_domains_add=["ai", "core"],
        affected_domains_edit=["ai"],
        affected_domains_delete=["ai"],
    )

    assert (
        registry.affected_domains_add,
        registry.affected_domains_edit,
        registry.affected_domains_delete,
    ) == (["core", "ai"], ["core", "otel", "ai"], ["core", "otel", "ai"])
