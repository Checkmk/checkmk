#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import cmk.utils.caching


def test_cache_manager() -> None:
    cmk.utils.caching.CacheManager()


def test_create_dict_cache() -> None:
    mgr = cmk.utils.caching.CacheManager()
    key = "test"

    assert key not in mgr
    cache = mgr.obtain_cache(key)
    assert key in mgr

    assert isinstance(cache, dict)


def test_clear_all() -> None:
    mgr = cmk.utils.caching.CacheManager()

    cache = mgr.obtain_cache("test_dict")
    assert not cache

    cache["asd"] = 1
    cache.update({"a": 1, "b": 3})
    assert cache

    mgr.clear_all()
    assert not cache
