#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The table the run prints: one line per measurement, in the order they ran.

pytest-benchmark reports the time of a whole batch, which is the number the database keeps.
What a reader of the result needs on top of it is per-request latency and what the receiver's
memory did while the batch ran, and those are collected here.
"""

from dataclasses import dataclass
from typing import Final

from cmk.testlib.agent_receiver.performance.load import LoadResult, MIB

_HEADER: Final = (
    f"{'measurement':<34}{'parallel':>9}{'wall s':>9}{'p50 ms':>9}"
    f"{'p95 ms':>9}{'max ms':>9}{'CPU s':>8}{'RSS MiB':>9}{'+RSS MiB':>10}{'fail':>6}"
)


@dataclass(frozen=True, slots=True)
class Measurement:
    name: str
    result: LoadResult

    def line(self) -> str:
        result = self.result
        return (
            f"{self.name:<34}{result.parallel:>9}{result.wall_seconds:>9.2f}"
            f"{result.latency_seconds(0.5) * 1000:>9.0f}"
            f"{result.latency_seconds(0.95) * 1000:>9.0f}"
            f"{max(result.latencies, default=0.0) * 1000:>9.0f}"
            f"{result.receiver_cpu_seconds:>8.2f}"
            f"{result.rss_peak_bytes / MIB:>9.0f}"
            f"{result.rss_growth_bytes / MIB:>10.0f}"
            f"{result.failures:>6}"
        )


def report_lines(measurements: list[Measurement]) -> list[str]:
    """The table of the run, and under it what the requests without a 200 ran into."""
    if not measurements:
        return []
    failures = [
        f"{measurement.name}: {measurement.result.failure_summary}"
        for measurement in measurements
        if measurement.result.failures
    ]
    return [_HEADER, *(measurement.line() for measurement in measurements), *failures]
