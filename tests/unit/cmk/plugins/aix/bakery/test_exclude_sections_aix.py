#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

from cmk.bakery.v2 import OS, PluginConfig
from cmk.plugins.aix.bakery.exclude_sections_aix import bakery_plugin_exclude_sections_aix


def test_disabled_sections_are_skipped_by_the_agent() -> None:
    conf = {"sections_aix": ["checkmk_agent_plugins", "aix_lparstat", "aix_paging", "multipathing"]}

    assert list(
        bakery_plugin_exclude_sections_aix.files_function(
            bakery_plugin_exclude_sections_aix.parameter_parser(conf)
        )
    ) == [
        PluginConfig(
            base_os=OS.AIX,
            lines=[
                "MK_SKIP_CHECKMK_AGENT_PLUGINS=yes",
                "MK_SKIP_AIX_LPARSTAT=yes",
                "MK_SKIP_AIX_PAGING=yes",
                "MK_SKIP_MULTIPATHING=yes",
            ],
            target=Path("exclude_sections_aix.cfg"),
            include_header=True,
        ),
    ]
