#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Firing requests at the agent receiver in parallel, and watching what it costs.

One event loop holds all connections of one measurement, so `parallel` requests really are
in flight at the same time: each task opens its own connection, which is what a fleet of
agents waking up together does. The TLS handshake is part of the measured time for that
reason.

The memory of the receiver is sampled from the outside, over its whole process tree, because
the number that matters is what the master and its workers hold while the requests run.
"""

import asyncio
import ssl
import threading
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus
from time import perf_counter
from typing import Final

import httpx2
import psutil

#: How often the memory of the receiver is read while a measurement runs. Below this, the
#: sampling of a large process tree starts to cost measurable CPU of its own.
_SAMPLING_INTERVAL_SECONDS: Final = 0.1

#: The status code recorded for a request that never got an answer.
NO_ANSWER: Final = 0

MIB: Final = 1024 * 1024

#: Sockets one request of a measurement holds in each process. The test process holds the
#: client's and the site stub's; the receiver's worker holds the one from the agent and one
#: to the site, because it opens a connection for every call it forwards.
_SOCKETS_PER_REQUEST: Final = 2

#: Files a process holds apart from the sockets of a measurement: Python, pytest, Gunicorn,
#: the resource sampling.
_OPEN_FILES_HEADROOM: Final = 256


class OpenFilesLimitTooLow(Exception):
    """A process may not open as many files as the measurement needs."""


@dataclass(frozen=True, slots=True)
class Load:
    """One measurement: `parallel` identical requests, all in flight at once."""

    url: str
    body: dict[str, object]
    ssl_context: ssl.SSLContext
    parallel: int
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class LoadResult:
    parallel: int
    wall_seconds: float
    latencies: tuple[float, ...]
    status_codes: Counter[int]
    bytes_received: int
    rss_baseline_bytes: int
    rss_peak_bytes: int
    receiver_cpu_seconds: float

    @property
    def answered(self) -> int:
        """Requests the receiver answered with 200."""
        return self.status_codes[int(HTTPStatus.OK)]

    @property
    def failures(self) -> int:
        return self.parallel - self.answered

    @property
    def failure_summary(self) -> str:
        """What the requests that are not answered with 200 ran into, as counts per code."""
        return ", ".join(
            f"{_code_name(code)}: {count}"
            for code, count in sorted(self.status_codes.items())
            if code != HTTPStatus.OK
        )

    @property
    def rss_growth_bytes(self) -> int:
        """Peak memory of the receiver above what it held right after it started."""
        return self.rss_peak_bytes - self.rss_baseline_bytes

    def latency_seconds(self, share: float) -> float:
        """The latency that `share` of the requests stayed below, 0.5 being the median."""
        if not self.latencies:
            return 0.0
        ordered = sorted(self.latencies)
        index = min(len(ordered) - 1, int(share * len(ordered)))
        return ordered[index]


def check_open_files_limit(parallel: int, receiver_pid: int) -> None:
    """Raise `OpenFilesLimitTooLow` if a process cannot hold the sockets of `parallel` requests.

    Running out of file descriptors does not stop a measurement: it shows up as unanswered
    requests and 502s, which read like a result. Bazel raises the soft limit of a test to the
    hard one, so the limit that bites is the hard limit of the shell Bazel started from, and
    only that shell can raise it.
    """
    needed = _SOCKETS_PER_REQUEST * parallel + _OPEN_FILES_HEADROOM
    processes = [psutil.Process(), *_receiver_processes(receiver_pid)]
    too_low = {
        process.pid: limit
        for process in processes
        if (limit := process.rlimit(psutil.RLIMIT_NOFILE)[0]) < needed
    }
    if too_low:
        raise OpenFilesLimitTooLow(
            f"{parallel} parallel requests need {needed} open files per process, but these "
            f"processes may open fewer (pid: limit): {too_low}. Raise the limit in the shell "
            f"that starts Bazel, e.g. 'ulimit -n {needed}', and restart the Bazel server."
        )


def run_load(load: Load, receiver_pid: int, rss_baseline_bytes: int) -> LoadResult:
    """Fire the requests of `load` and report their timing and what they cost the receiver.

    `rss_baseline_bytes` is the memory of the receiver before the first round. Python keeps
    freed memory, so a round that starts after another one starts from that one's peak, and
    only a baseline taken once tells how much a batch made the receiver grow.
    """
    cpu_before = _tree_cpu_seconds(receiver_pid)
    with _sampled_rss(receiver_pid) as samples:
        wall_seconds, outcomes = asyncio.run(_fire(load))
    return LoadResult(
        parallel=load.parallel,
        wall_seconds=wall_seconds,
        latencies=tuple(outcome[0] for outcome in outcomes),
        status_codes=Counter(outcome[1] for outcome in outcomes),
        bytes_received=sum(outcome[2] for outcome in outcomes),
        rss_baseline_bytes=rss_baseline_bytes,
        rss_peak_bytes=max(samples, default=rss_baseline_bytes),
        receiver_cpu_seconds=_tree_cpu_seconds(receiver_pid) - cpu_before,
    )


async def _fire(load: Load) -> tuple[float, Sequence[tuple[float, int, int]]]:
    limits = httpx2.Limits(max_connections=load.parallel, max_keepalive_connections=load.parallel)
    timeout = httpx2.Timeout(load.timeout_seconds, connect=load.timeout_seconds)
    async with httpx2.AsyncClient(
        verify=load.ssl_context, limits=limits, timeout=timeout
    ) as client:
        start = perf_counter()
        outcomes = await asyncio.gather(*(_one_request(client, load) for _ in range(load.parallel)))
        return perf_counter() - start, outcomes


async def _one_request(client: httpx2.AsyncClient, load: Load) -> tuple[float, int, int]:
    """Send one request, counting the answer as it streams in.

    The body is counted, not kept: holding a thousand packages here as well would double
    what a measurement asks of the machine, and limit the package size it can try.
    """
    start = perf_counter()
    received = 0
    try:
        async with client.stream("POST", load.url, json=load.body) as response:
            async for chunk in response.aiter_bytes():
                received += len(chunk)
    except httpx2.HTTPError:
        return perf_counter() - start, NO_ANSWER, 0
    return perf_counter() - start, response.status_code, received


def _receiver_processes(pid: int) -> list[psutil.Process]:
    """The Gunicorn master `pid` and every worker below it."""
    try:
        process = psutil.Process(pid)
        return [process, *process.children(recursive=True)]
    except psutil.NoSuchProcess:
        return []


def tree_rss_bytes(pid: int) -> int:
    """The resident memory of the receiver: its master process and every worker below it."""
    total = 0
    for process in _receiver_processes(pid):
        try:
            total += int(process.memory_info().rss)
        except psutil.NoSuchProcess:
            continue
    return total


def _tree_cpu_seconds(pid: int) -> float:
    """CPU time the receiver has used so far, user and system, over its whole process tree.

    Compared with the wall time of a batch, it tells whether the receiver was the limit: a
    single worker that used about as much CPU as the batch took was busy all along.
    """
    total = 0.0
    for process in _receiver_processes(pid):
        try:
            times = process.cpu_times()
        except psutil.NoSuchProcess:
            continue
        total += times.user + times.system
    return total


@contextmanager
def _sampled_rss(pid: int) -> Iterator[list[int]]:
    samples: list[int] = []
    done = threading.Event()

    def sample() -> None:
        while not done.is_set():
            samples.append(tree_rss_bytes(pid))
            done.wait(_SAMPLING_INTERVAL_SECONDS)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        yield samples
    finally:
        done.set()
        sampler.join(timeout=10.0)


def _code_name(status_code: int) -> str:
    if status_code == NO_ANSWER:
        return "no answer"
    return str(status_code)
