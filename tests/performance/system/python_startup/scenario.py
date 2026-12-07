#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Starting a Python interpreter in the site."""

from typing import Final

from tests.performance.system.perftest import PerformanceTest

STARTS_PER_ROUND: Final = 20


def scenario_python_startup(perftest: PerformanceTest) -> None:
    """Scenario: Site Python start-up

    Starts `python3 -c pass` 20 times in a row as the site user, so that the site's
    sitecustomize.py (import filter, license options, feature flags) runs each time.
    It is a single `sudo` per round, which the 20 starts amortize."""
    perftest.central_site.run(
        ["bash", "-c", f"for _ in $(seq {STARTS_PER_ROUND}); do python3 -c pass; done"]
    )
