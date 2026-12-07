#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

"""Managing in-memory caches through the execution time of cmk"""

import collections
import sys
from collections.abc import Callable, Iterator
from typing import Any


class CacheManager:
    def __init__(self) -> None:
        self._caches: dict[str, dict] = collections.defaultdict(dict)

    def __contains__(self, name: str) -> bool:
        return name in self._caches

    def obtain_cache(self, name: str) -> dict:
        """get or create cache with provided name"""
        return self._caches[name]

    def clear(self) -> None:
        self._caches.clear()

    def clear_all(self) -> None:
        for cache in self._caches.values():
            cache.clear()

    def dump_sizes(self) -> dict[str, int]:
        return {name: _total_size(cache) for name, cache in self._caches.items()}


def _total_size(o: object) -> int:
    """Returns the approximate memory footprint an object and all of its contents.

    Automatically finds the contents of the following builtin containers and
    their subclasses:  tuple, list, dict, set and frozenset.
    """
    all_handlers: dict[type[Any], Callable[[Any], Iterator[object]]] = {  # type: ignore[explicit-any]
        tuple: iter,
        list: iter,
        dict: lambda d: (*it for it in d.items()),
        set: iter,
        frozenset: iter,
    }
    seen: set[int] = set()
    default_size = sys.getsizeof(0)  # estimate sizeof object without __sizeof__

    def sizeof(o: object) -> int:
        if id(o) in seen:  # do not double count the same object
            return 0
        seen.add(id(o))
        s = sys.getsizeof(o, default_size)

        for typ, handler in all_handlers.items():
            if isinstance(o, typ):
                s += sum(map(sizeof, handler(o)))
                break
        return s

    return sizeof(o)


# This cache manager holds all caches that rely on the configuration
# and have to be flushed once the configuration is reloaded in the
# keepalive mode
# TODO(sk): Fix it(mutable global implicitly used)
cache_manager = CacheManager()
