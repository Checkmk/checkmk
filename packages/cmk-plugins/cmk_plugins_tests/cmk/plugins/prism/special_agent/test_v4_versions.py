#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Set

from cmk.plugins.prism.special_agent.v4_versions import newest_version

PATH = "vmm/ahv/config/vms"
VERSIONS = ("v4.2", "v4.1", "v4.0")


class FakePrismCentral:
    def __init__(self, offered: Set[str]) -> None:
        self._offered = offered
        self.asked: list[tuple[str, str]] = []

    def has_version(self, path: str, version: str) -> bool:
        self.asked.append((path, version))
        return version in self._offered


def test_newest_version_prism_central_offers_is_used() -> None:
    assert newest_version(FakePrismCentral({"v4.0", "v4.1"}), PATH, VERSIONS) == "v4.1"


def test_oldest_version_is_used_without_asking_for_it() -> None:
    prism_central = FakePrismCentral(set())

    assert (newest_version(prism_central, PATH, VERSIONS), prism_central.asked) == (
        "v4.0",
        [(PATH, "v4.2"), (PATH, "v4.1")],
    )
