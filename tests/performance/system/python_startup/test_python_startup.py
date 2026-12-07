#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Performance: starting a Python interpreter in the site."""

from functools import partial

import pytest
from pytest_benchmark.fixture import BenchmarkFixture

from tests.performance.system.perftest import PerformanceTest
from tests.performance.system.python_startup import scenario


@pytest.mark.usefixtures("track_system_resources")
def test_python_startup(perftest: PerformanceTest, benchmark: BenchmarkFixture) -> None:
    """Site Python start-up (repeated starts of `python3 -c pass`)"""
    benchmark.pedantic(  # type: ignore[no-untyped-call]
        partial(scenario.scenario_python_startup, perftest),
        rounds=perftest.rounds,
        warmup_rounds=max(1, perftest.warmup_rounds),
        iterations=perftest.iterations,
    )
