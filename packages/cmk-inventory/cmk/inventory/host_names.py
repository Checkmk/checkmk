#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import subprocess
from collections.abc import Sequence
from typing import Protocol


def _parse_host_names(output: str) -> Sequence[str]:
    return list({line for line in output.splitlines() if line})


def collect_host_names() -> Sequence[str]:
    return _parse_host_names(
        subprocess.check_output(
            ["check_mk", "--list-hosts", "--all-sites", "--include-offline"],
            encoding="utf-8",
        )
    )


class HostNamesCollector(Protocol):
    def __call__(self) -> Sequence[str]: ...
