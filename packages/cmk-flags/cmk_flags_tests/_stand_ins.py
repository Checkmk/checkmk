#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from dataclasses import dataclass, field

from cmk.flags.config import FlagConfig


@dataclass(frozen=True)
class ConfigWithDerivedFlag(FlagConfig):
    """Stand-in with a derived flag, since ``FlagConfig`` may declare none."""

    exp_no_ai_assistant: bool = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "exp_no_ai_assistant", not self.exp_ai_assistant)
