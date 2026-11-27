#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

from cmk.flags import config as flags_config
from cmk.product_usage.schema import AiAssistantData

_ENABLED_MARKER = Path("etc", "ai-control-plane", "enabled")


def collect(default_config_dir: Path, omd_root: Path) -> AiAssistantData | None:
    if not flags_config.read(default_config_dir / flags_config.CONFIG_FILENAME).exp_ai_assistant:
        return None
    return AiAssistantData(is_enabled=(omd_root / _ENABLED_MARKER).exists())
