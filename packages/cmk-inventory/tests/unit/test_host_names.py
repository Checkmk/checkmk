#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.inventory.transformation.host_names import _parse_host_names


def test_a_site_without_hosts_has_no_host_names() -> None:
    assert not _parse_host_names("\n")
