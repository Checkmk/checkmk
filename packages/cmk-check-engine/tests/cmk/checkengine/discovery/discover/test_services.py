#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from typing import NoReturn

import pytest

from cmk.ccc.exceptions import MKTimeout, OnError
from cmk.ccc.hostaddress import HostName
from cmk.checkengine.discovery import discover_services
from cmk.checkengine.helper_interface import HostKey, SourceType
from cmk.checkengine.parser import HostSections
from cmk.checkengine.plugins import (
    CheckPluginName,
    DiscoveryPlugin,
    ParsedSectionName,
    SectionName,
)
from cmk.checkengine.sectionparser import ParsedSectionsResolver, SectionPlugin, SectionsParser


def _run_out_of_time(_string_table: object) -> NoReturn:
    raise MKTimeout("the time of the job is up")


def test_a_discovery_that_ignores_errors_ends_when_parsing_runs_out_of_time() -> None:
    host_name = HostName("heute")
    providers = {
        HostKey(host_name, SourceType.HOST): ParsedSectionsResolver(
            SectionsParser(
                HostSections({SectionName("one"): [["data"]]}),
                host_name,
                error_handling=lambda *_args: "error",
                debug=False,
            ),
            section_plugins={
                SectionName("one"): SectionPlugin(
                    supersedes=set(),
                    parse_function=_run_out_of_time,
                    parsed_section_name=ParsedSectionName("one"),
                )
            },
        )
    }
    plugins = {
        CheckPluginName("one"): DiscoveryPlugin(
            sections=[ParsedSectionName("one")],
            function=lambda *_args, **_kwargs: [],
            parameters=lambda _host_name: None,
        )
    }

    with pytest.raises(MKTimeout):
        discover_services(
            host_name,
            [CheckPluginName("one")],
            providers=providers,
            plugins=plugins,
            on_error=OnError.IGNORE,
            debug=False,
        )
