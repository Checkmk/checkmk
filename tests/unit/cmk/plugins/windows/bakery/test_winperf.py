#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from cmk.bakery.v2 import WindowsConfigEntry
from cmk.plugins.windows.bakery.winperf import bakery_plugin_winperf, get_winperf_windows_config
from cmk.plugins.windows.lib import WINPERF_DISABLE_MARKER


def test_winperf_windows_config_with_counters() -> None:
    conf = {
        "counters": [
            {"section": ("name", "my_section"), "counter": "12345"},
            {"section": ("name", "other_section"), "counter": "67890"},
        ]
    }
    assert list(get_winperf_windows_config(bakery_plugin_winperf.parameter_parser(conf))) == [
        WindowsConfigEntry(
            path=["winperf", "counters"],
            content=[{"12345": "my_section"}, {"67890": "other_section"}],
        ),
    ]


def test_winperf_windows_config_empty() -> None:
    assert (
        list(get_winperf_windows_config(bakery_plugin_winperf.parameter_parser({"counters": []})))
        == []
    )


def test_winperf_windows_config_single_counter() -> None:
    conf = {"counters": [{"section": ("name", "processor"), "counter": "238"}]}
    assert list(get_winperf_windows_config(bakery_plugin_winperf.parameter_parser(conf))) == [
        WindowsConfigEntry(path=["winperf", "counters"], content=[{"238": "processor"}]),
    ]


def test_winperf_windows_config_disabled_counter() -> None:
    conf = {"counters": [{"section": ("disable", None), "counter": "234"}]}
    assert list(get_winperf_windows_config(bakery_plugin_winperf.parameter_parser(conf))) == [
        WindowsConfigEntry(path=["winperf", "counters"], content=[{"234": WINPERF_DISABLE_MARKER}]),
    ]


def test_winperf_windows_config_mixes_disabled_and_named() -> None:
    conf = {
        "counters": [
            {"section": ("disable", None), "counter": "234"},
            {"section": ("name", "ts_sessions"), "counter": "Terminal Services"},
        ]
    }
    assert list(get_winperf_windows_config(bakery_plugin_winperf.parameter_parser(conf))) == [
        WindowsConfigEntry(
            path=["winperf", "counters"],
            content=[
                {"234": WINPERF_DISABLE_MARKER},
                {"Terminal Services": "ts_sessions"},
            ],
        ),
    ]


def test_winperf_rejects_unmigrated_section() -> None:
    """The bakery bakes the migrated shape only, and refuses anything else loudly."""
    conf = {"counters": [{"section": "processor", "counter": "238"}]}
    with pytest.raises(ValidationError):
        bakery_plugin_winperf.parameter_parser(conf)


def test_disable_marker_matches_windows_agent() -> None:
    """The agent drops a counter object only for the value its own header spells.

    The header is in the data of //tests/unit/cmk/plugins:plugins, hence the path
    relative to the runfiles root.
    """
    header = Path("agents/wnx/include/common/cfg_info.h").read_text()
    match = re.search(r'kDisableMarker\{"([^"]*)"\}', header)
    assert match is not None, "kDisableMarker is gone from cfg_info.h"
    assert match.group(1) == WINPERF_DISABLE_MARKER
