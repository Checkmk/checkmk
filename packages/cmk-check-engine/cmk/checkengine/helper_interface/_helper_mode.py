#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import enum
from typing import Self


class HelperMode(enum.Enum):
    _value_: str
    check_command: str
    """The check command of its services, for INVENTORY only its part before the arguments"""
    crash_plugin_name: str

    CHECKING = ("checking", "check-mk", "mk")
    DISCOVERY = ("discovery", "check-mk-inventory", "discover")
    INVENTORY = ("inventory", "check_mk_active-cmk_inv", "check_mk_active-cmk_inv")

    def __new__(cls, mode: str, check_command: str, crash_plugin_name: str) -> Self:
        member = object.__new__(cls)
        member._value_ = mode
        member.check_command = check_command
        member.crash_plugin_name = crash_plugin_name
        return member

    @property
    def checker_option(self) -> str | None:
        return None if self is HelperMode.CHECKING else f"--check-{self.value}"

    @classmethod
    def from_mode(cls, mode: str) -> Self:
        for helper_mode in cls:
            if helper_mode.value == mode:
                return helper_mode
        raise ValueError(f"Unknown helper mode: {mode!r}")
