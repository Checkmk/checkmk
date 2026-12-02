#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping
from pathlib import Path

from cmk.bakery.v2 import OS, PluginConfig
from cmk.plugins.collection.bakery.agent_exclude_sections import (
    bakery_plugin_agent_exclude_sections,
)


def _files(conf: Mapping[str, object]) -> list[object]:
    return list(
        bakery_plugin_agent_exclude_sections.files_function(
            bakery_plugin_agent_exclude_sections.parameter_parser(conf)
        )
    )


def test_disabled_sections_are_skipped_by_the_agent() -> None:
    assert _files({"sections": ["df", "systemd", "zfs", "nfs_mounts"]}) == [
        PluginConfig(
            base_os=OS.LINUX,
            lines=[
                "MK_SKIP_DF=yes",
                "MK_SKIP_SYSTEMD=yes",
                "MK_SKIP_ZFS=yes",
                "MK_SKIP_NFS_MOUNTS=yes",
            ],
            target=Path("exclude_sections.cfg"),
            include_header=True,
        ),
    ]


def test_no_selection_deploys_no_config() -> None:
    assert not _files({})
