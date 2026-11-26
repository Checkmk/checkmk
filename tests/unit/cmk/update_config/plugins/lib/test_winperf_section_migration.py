#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.bakery.v2 import WindowsConfigEntry
from cmk.gui.form_specs import get_visitor, RawDiskData, VisitorOptions
from cmk.plugins.windows.bakery.winperf import bakery_plugin_winperf, get_winperf_windows_config
from cmk.plugins.windows.rulesets.winperf import rule_spec_winperf

_EXPECTED = {"counters": [{"section": ("name", "processor"), "counter": "238"}]}


def _migrate_like_update_config(value: object) -> object:
    """Run the step cmk-update-config applies to every rule value.

    See transform_rule_values in cmk/update_config/plugins/lib/rulesets.py.
    """
    visitor = get_visitor(
        rule_spec_winperf.parameter_form(),
        VisitorOptions(migrate_values=True, mask_values=False),
    )
    return visitor.to_disk(RawDiskData(value))


def test_update_config_migrates_rule_saved_as_list_of_tuples() -> None:
    assert _migrate_like_update_config([("processor", "238")]) == _EXPECTED


def test_update_config_keeps_rule_with_switch_off_choice() -> None:
    saved = {"counters": [{"section": ("disable", None), "counter": "234"}]}
    assert _migrate_like_update_config(saved) == saved


def test_bakery_accepts_what_update_config_produced() -> None:
    migrated = _migrate_like_update_config([("processor", "238")])
    assert isinstance(migrated, dict)
    conf = bakery_plugin_winperf.parameter_parser(migrated)
    assert list(get_winperf_windows_config(conf)) == [
        WindowsConfigEntry(path=["winperf", "counters"], content=[{"238": "processor"}]),
    ]
