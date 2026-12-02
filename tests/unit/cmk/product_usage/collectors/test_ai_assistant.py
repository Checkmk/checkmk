#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from pathlib import Path

import cmk.product_usage.collectors.ai_assistant as ai_assistant_collector
from cmk.flags import config as flags_config
from cmk.product_usage.schema import AiAssistantData


def test_ai_assistant_is_reported_activated_when_its_activation_is_in_effect(
    tmp_path: Path,
) -> None:
    _write_flags(tmp_path, {"exp_ai_assistant": True})
    _activate_ai_assistant(tmp_path)

    data = ai_assistant_collector.collect(tmp_path, tmp_path)

    assert data == AiAssistantData(is_enabled=True)


def test_ai_assistant_is_reported_off_when_it_is_not_activated(tmp_path: Path) -> None:
    _write_flags(tmp_path, {"exp_ai_assistant": True})

    data = ai_assistant_collector.collect(tmp_path, tmp_path)

    assert data == AiAssistantData(is_enabled=False)


def test_ai_assistant_is_not_reported_when_its_flag_is_not_in_the_flag_file(
    tmp_path: Path,
) -> None:
    _write_flags(tmp_path, {})
    _activate_ai_assistant(tmp_path)

    data = ai_assistant_collector.collect(tmp_path, tmp_path)

    assert data is None


def test_ai_assistant_is_not_reported_when_its_flag_is_off(tmp_path: Path) -> None:
    _write_flags(tmp_path, {"exp_ai_assistant": False})
    _activate_ai_assistant(tmp_path)

    data = ai_assistant_collector.collect(tmp_path, tmp_path)

    assert data is None


def test_ai_assistant_is_not_reported_without_a_flag_file(tmp_path: Path) -> None:
    _activate_ai_assistant(tmp_path)

    data = ai_assistant_collector.collect(tmp_path, tmp_path)

    assert data is None


def test_ai_assistant_is_not_reported_when_the_flag_file_is_broken(tmp_path: Path) -> None:
    (tmp_path / flags_config.CONFIG_FILENAME).write_text("{")
    _activate_ai_assistant(tmp_path)

    data = ai_assistant_collector.collect(tmp_path, tmp_path)

    assert data is None


def _write_flags(config_dir: Path, flags: dict[str, bool]) -> None:
    (config_dir / flags_config.CONFIG_FILENAME).write_text(json.dumps(flags))


def _activate_ai_assistant(omd_root: Path) -> None:
    marker = omd_root / "etc" / "ai-control-plane" / "enabled"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
