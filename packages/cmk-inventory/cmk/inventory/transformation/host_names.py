#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import subprocess
from collections.abc import Sequence
from typing import Protocol


def collect_host_names() -> Sequence[str]:
    return list(
        set(
            subprocess.check_output(
                ["check_mk", "--list-hosts", "--all-sites", "--include-offline"],
                encoding="utf-8",
            ).splitlines()
        )
    )


class HostNamesCollector(Protocol):
    def __call__(self) -> Sequence[str]: ...
