#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.base.config import make_base_config
from cmk.base.configlib.loaded_config import BaseConfig
from cmk.config import get_legacy_default_base_config


def test_base_config_defaults_match_legacy_default_config() -> None:
    assert BaseConfig() == make_base_config(get_legacy_default_base_config())


def test_make_base_config_uses_loaded_values() -> None:
    assert make_base_config({"agent_port": 6557}).agent_port == 6557


def test_make_base_config_falls_back_to_dataclass_defaults() -> None:
    assert make_base_config({}) == BaseConfig()


def test_make_base_config_ignores_unrelated_names() -> None:
    assert make_base_config({"not_a_base_config_field": 1}) == BaseConfig()
