#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Tests for gmine._memo."""

import asyncio

import pytest

from gmine._memo import TtlMemo


def test_concurrent_callers_share_one_load() -> None:
    """Three callers at once, one load; the waiting ones hear "cached (waited)"."""
    loads: list[int] = []
    hits: list[str] = []

    async def load() -> int:
        loads.append(1)
        await asyncio.sleep(0.01)
        return len(loads)

    memo = TtlMemo(load, 60, on_hit=hits.append)

    async def scenario() -> list[int]:
        return list(await asyncio.gather(memo.get(), memo.get(), memo.get()))

    assert asyncio.run(scenario()) == [1, 1, 1]
    assert asyncio.run(memo.get()) == 1
    assert hits == ["cached (waited)", "cached (waited)", "cached"]
    assert asyncio.run(memo.get(force=True)) == 2  # noqa: PLR2004 - the second load


def test_a_failure_is_never_kept() -> None:
    """Without an answer yet it raises, and the next call loads again; with one, the
    stale answer is returned and the load is retried next time."""
    answers: list[int | Exception] = [RuntimeError("offline"), 7, RuntimeError("blip"), 8]

    async def load() -> int:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    memo = TtlMemo(load, 0)  # never fresh: every get loads
    with pytest.raises(RuntimeError):
        asyncio.run(memo.get())
    assert asyncio.run(memo.get()) == 7  # noqa: PLR2004
    assert asyncio.run(memo.get()) == 7  # noqa: PLR2004 - the blip: stale
    assert asyncio.run(memo.get()) == 8  # noqa: PLR2004


def test_a_changed_key_is_a_miss() -> None:
    """An answer about "today" is not fresh tomorrow, whatever the TTL says."""
    day = ["mon"]

    async def load() -> str:
        return f"absent on {day[0]}"

    memo = TtlMemo(load, 3600, key=lambda: day[0])
    assert asyncio.run(memo.get()) == "absent on mon"
    day[0] = "tue"
    assert not memo.fresh()
    assert memo.peek() == "absent on mon"
    assert asyncio.run(memo.get()) == "absent on tue"
    memo.invalidate()
    assert memo.peek() is None
