#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""An async-loaded value kept for a while: `TtlMemo`"""

import asyncio
import time
import weakref
from collections.abc import Awaitable, Callable, Hashable


class TtlMemo[T]:
    """The answer of @load, kept for @ttl seconds (or what @ttl() returns, asked each
    time) and as long as @key() returns what it
    returned at load time (e.g. today's date for an answer about today).

    Concurrent callers of `get` share one load: the second waits for the first and takes
    its answer instead of asking again. A failed load is never kept: `get` returns the
    last good answer (stale) if there is one and raises otherwise, and the next call
    tries again. @on_hit hears "cached" / "cached (waited)" for answers served without
    loading (e.g. for a request log)."""

    def __init__(
        self,
        load: Callable[[], Awaitable[T]],
        ttl: float | Callable[[], float],
        *,
        key: Callable[[], Hashable] = lambda: None,
        on_hit: Callable[[str], None] = lambda _note: None,
    ) -> None:
        """Nothing is loaded before the first `get`."""
        self._load = load
        self._ttl = ttl  # or what returns it, for a TTL a config may still change
        self._key = key
        self._on_hit = on_hit
        self._value: tuple[float, Hashable, T] | None = None  # (loaded at, key, answer)
        # an asyncio.Lock belongs to one event loop; a process may run several
        self._locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )

    def peek(self) -> T | None:
        """The last good answer, fresh or not, without loading."""
        return None if self._value is None else self._value[2]

    def fresh(self) -> bool:
        return (
            self._value is not None
            and self._value[1] == self._key()
            and time.time() - self._value[0] < (self._ttl() if callable(self._ttl) else self._ttl)
        )

    def loading(self) -> bool:
        """Whether a `get` on the running event loop is loading right now."""
        try:
            lock = self._locks.get(asyncio.get_running_loop())
        except RuntimeError:
            return False
        return bool(lock and lock.locked())

    def invalidate(self) -> None:
        """Forget the answer: the next `get` loads."""
        self._value = None

    def set(self, value: T) -> None:
        """Keep @value as if @load had just returned it."""
        self._value = (time.time(), self._key(), value)

    async def get(self, *, force: bool = False) -> T:
        """The kept answer while it is fresh, else a new one (see the class)."""
        if not force and self._value is not None and self.fresh():
            self._on_hit("cached")
            return self._value[2]
        lock = self._locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
        waited = lock.locked()
        async with lock:
            if waited and self._value is not None and self.fresh():  # a concurrent load won
                self._on_hit("cached (waited)")
                return self._value[2]
            try:
                value = await self._load()
            except Exception:
                if self._value is None:
                    raise
                return self._value[2]
            self.set(value)
            return value
