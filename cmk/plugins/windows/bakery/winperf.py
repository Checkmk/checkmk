#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence
from typing import assert_never, Literal

from pydantic import BaseModel

from cmk.bakery.v2 import BakeryPlugin, WindowsConfigEntry, WindowsConfigGenerator
from cmk.plugins.windows.lib import WINPERF_DISABLE_MARKER


class _Counter(BaseModel):
    section: tuple[Literal["name"], str] | tuple[Literal["disable"], None]
    counter: str

    @property
    def section_name(self) -> str:
        """Return the name the agent reads, which is the marker for a counter object to drop."""
        match self.section[0]:
            case "name":
                return self.section[1]
            case "disable":
                return WINPERF_DISABLE_MARKER
            case unknown:
                assert_never(unknown)


class _Config(BaseModel):
    counters: Sequence[_Counter] = ()


def get_winperf_windows_config(config: _Config) -> WindowsConfigGenerator:
    if counters := [{c.counter: c.section_name} for c in config.counters]:
        yield WindowsConfigEntry(path=["winperf", "counters"], content=counters)


bakery_plugin_winperf = BakeryPlugin(
    name="winperf",
    parameter_parser=_Config.model_validate,
    default_parameters=None,
    windows_config_function=get_winperf_windows_config,
)
