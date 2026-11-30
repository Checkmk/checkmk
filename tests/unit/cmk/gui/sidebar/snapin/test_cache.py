#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import override

import pytest
import time_machine
from fakeredis import FakeRedis, FakeServer

from cmk.gui.http import Request
from cmk.gui.sidebar._snapin._cache import RedisSnapinCacheStore, RenderedSnapin, SnapinCache


class CountingRenderer:
    def __init__(self, content: str, failed: bool = False) -> None:
        self._result = RenderedSnapin(content=content, failed=failed)
        self.calls = 0

    def __call__(self) -> RenderedSnapin:
        self.calls += 1
        return self._result


class ConcurrentRendering:
    """A rendering of another request that holds the lock until the test lets it finish"""

    def __init__(self, store: RedisSnapinCacheStore, snapin_id: str, result: RenderedSnapin):
        self._result = result
        self._started = threading.Event()
        self._released = threading.Event()
        self._thread = threading.Thread(
            target=lambda: _cache(store).render(snapin_id, self._render, use_cached=True)
        )

    def __enter__(self) -> ConcurrentRendering:
        self._thread.start()
        self._started.wait(timeout=5)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.finish()

    def finish(self) -> None:
        self._released.set()
        self._thread.join(timeout=5)

    def _render(self) -> RenderedSnapin:
        self._started.set()
        self._released.wait(timeout=30)
        return self._result


class InterleavingRedis(FakeRedis):
    def __init__(self, server: FakeServer, before_lock_access: Callable[[str], object]) -> None:
        super().__init__(server=server, decode_responses=True)
        self._before_lock_access = before_lock_access

    @override
    def execute_command(self, *args: object, **options: object) -> object:
        command, *arguments = args
        if arguments and str(arguments[0]).startswith("sidebar_snapin_cache_lock:"):
            self._before_lock_access(str(command).lower())
        return super().execute_command(*args, **options)  # type: ignore[no-untyped-call]


def _redis(server: FakeServer | None = None) -> FakeRedis:
    return FakeRedis(server=server or FakeServer(), decode_responses=True)


def _cache(
    store: RedisSnapinCacheStore,
    user_id: str = "alice",
    role_ids: Sequence[str] = ("user",),
    language: str = "en",
    theme: str = "modern-dark",
) -> SnapinCache:
    return SnapinCache(
        store,
        user_id=user_id,
        language=language,
        theme=theme,
        role_ids=role_ids,
        ttl=15,
    )


def _renderer(content: str, failed: bool = False) -> Callable[[], RenderedSnapin]:
    return lambda: RenderedSnapin(content=content, failed=failed)


def test_serves_content_rendered_by_an_earlier_request() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store).render("tactical_overview", _renderer("first"), use_cached=False)

    content = _cache(store).render("tactical_overview", _renderer("second"), use_cached=True)

    assert content == "first"


def test_uncached_request_renders_fresh_content_despite_cached_content() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store).render("tactical_overview", _renderer("first"), use_cached=False)

    content = _cache(store).render("tactical_overview", _renderer("second"), use_cached=False)

    assert content == "second"


def test_uncached_request_updates_the_cached_content() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store).render("tactical_overview", _renderer("first"), use_cached=False)
    _cache(store).render("tactical_overview", _renderer("second"), use_cached=False)

    content = _cache(store).render("tactical_overview", _renderer("third"), use_cached=True)

    assert content == "second"


def test_failed_rendering_is_returned_to_its_request() -> None:
    store = RedisSnapinCacheStore(_redis())

    content = _cache(store).render(
        "tactical_overview", _renderer("error", failed=True), use_cached=True
    )

    assert content == "error"


def test_failed_rendering_is_not_served_to_later_requests() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store).render("tactical_overview", _renderer("error", failed=True), use_cached=True)

    content = _cache(store).render("tactical_overview", _renderer("fine"), use_cached=True)

    assert content == "fine"


def test_a_rendering_that_raises_does_not_block_later_requests() -> None:
    store = RedisSnapinCacheStore(_redis())

    def broken() -> RenderedSnapin:
        raise RuntimeError("Livestatus went away")

    with pytest.raises(RuntimeError):
        _cache(store).render("tactical_overview", broken, use_cached=True)

    content = _cache(store).render("tactical_overview", _renderer("fine"), use_cached=True)

    assert content == "fine"


def test_content_of_one_user_is_not_served_to_another_user() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store, user_id="alice").render("site_status", _renderer("alice"), use_cached=False)

    content = _cache(store, user_id="bob").render("site_status", _renderer("bob"), use_cached=True)

    assert content == "bob"


def test_content_rendered_with_other_roles_is_not_served() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store, role_ids=["admin"]).render("site_status", _renderer("admin"), use_cached=False)

    content = _cache(store, role_ids=["user"]).render(
        "site_status", _renderer("user"), use_cached=True
    )

    assert content == "user"


def test_content_rendered_in_another_language_is_not_served() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store, language="de").render("site_status", _renderer("de"), use_cached=False)

    content = _cache(store, language="en").render("site_status", _renderer("en"), use_cached=True)

    assert content == "en"


def test_content_rendered_in_another_theme_is_not_served() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store, theme="facelift").render("site_status", _renderer("light"), use_cached=False)

    content = _cache(store, theme="modern-dark").render(
        "site_status", _renderer("dark"), use_cached=True
    )

    assert content == "dark"


def test_content_rendered_for_another_variant_is_not_served() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store).render(
        "master_control", _renderer("folded"), use_cached=False, variant="heute:off"
    )

    content = _cache(store).render(
        "master_control", _renderer("unfolded"), use_cached=True, variant="heute:on"
    )

    assert content == "unfolded"


def test_a_snapin_another_request_renders_is_left_unchanged_instead_of_rendered_again() -> None:
    store = RedisSnapinCacheStore(_redis())
    own = CountingRenderer("own")
    with ConcurrentRendering(
        store, "performance", RenderedSnapin(content="concurrent", failed=False)
    ):
        content = _cache(store).render("performance", own, use_cached=True)

    assert (content, own.calls) == (None, 0)


def test_other_snapins_render_while_one_is_rendered_by_another_request() -> None:
    store = RedisSnapinCacheStore(_redis())
    with ConcurrentRendering(
        store, "performance", RenderedSnapin(content="concurrent", failed=False)
    ):
        content = _cache(store).render("site_status", _renderer("own"), use_cached=True)

    assert content == "own"


def test_uncached_request_renders_at_once_while_another_request_holds_the_lock() -> None:
    store = RedisSnapinCacheStore(_redis())
    with ConcurrentRendering(
        store, "performance", RenderedSnapin(content="concurrent", failed=False)
    ):
        content = _cache(store).render("performance", _renderer("own"), use_cached=False)

    assert content == "own"


def test_the_lock_outlives_any_request() -> None:
    client = _redis()
    lock_ttls: list[int] = []

    def render_and_look_at_the_lock() -> RenderedSnapin:
        lock_ttls.extend(
            int(client.ttl(key)) for key in client.scan_iter("sidebar_snapin_cache_lock:*")
        )
        return RenderedSnapin(content="fine", failed=False)

    _cache(RedisSnapinCacheStore(client)).render(
        "performance", render_and_look_at_the_lock, use_cached=True
    )

    assert len(lock_ttls) == 1 and lock_ttls[0] > Request.request_timeout


def test_takes_the_content_stored_right_before_it_took_the_lock() -> None:
    server = FakeServer()
    own = CountingRenderer("own")
    with ConcurrentRendering(
        RedisSnapinCacheStore(_redis(server)),
        "performance",
        RenderedSnapin(content="concurrent", failed=False),
    ) as concurrent:

        def finish_before_taking_the_lock(operation: str) -> None:
            if operation == "set":
                concurrent.finish()

        store = RedisSnapinCacheStore(InterleavingRedis(server, finish_before_taking_the_lock))
        content = _cache(store).render("performance", own, use_cached=True)

    assert (content, own.calls) == ("concurrent", 0)


def test_finishing_after_the_lock_expired_keeps_the_lock_of_the_next_rendering() -> None:
    client = _redis()
    store = RedisSnapinCacheStore(client)

    def render_until_another_request_took_over_the_expired_lock() -> RenderedSnapin:
        for key in client.scan_iter():
            client.set(key, "next-rendering")
        return RenderedSnapin(content="slow", failed=False)

    _cache(store).render(
        "performance", render_until_another_request_took_over_the_expired_lock, use_cached=True
    )

    assert "next-rendering" in [client.get(key) for key in client.scan_iter()]


def test_invalidating_a_user_drops_only_that_users_content() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store, user_id="alice").render("site_status", _renderer("alice"), use_cached=False)
    _cache(store, user_id="bob").render("site_status", _renderer("bob"), use_cached=False)

    _cache(store, user_id="alice").invalidate_user()

    assert [
        _cache(store, user_id=user_id).render("site_status", _renderer("new"), use_cached=True)
        for user_id in ("alice", "bob")
    ] == ["new", "bob"]


def test_invalidating_a_snapin_drops_its_content_for_all_users() -> None:
    store = RedisSnapinCacheStore(_redis())
    for user_id in ("alice", "bob"):
        _cache(store, user_id=user_id).render("master_control", _renderer("old"), use_cached=False)
    _cache(store, user_id="alice").render("performance", _renderer("kept"), use_cached=False)

    _cache(store).invalidate_snapin("master_control")

    assert [
        _cache(store, user_id="alice").render("master_control", _renderer("new"), use_cached=True),
        _cache(store, user_id="bob").render("master_control", _renderer("new"), use_cached=True),
        _cache(store, user_id="alice").render("performance", _renderer("new"), use_cached=True),
    ] == ["new", "new", "kept"]


def test_cached_content_expires_after_its_ttl() -> None:
    store = RedisSnapinCacheStore(_redis())
    with time_machine.travel(0, tick=False) as traveller:
        _cache(store).render("performance", _renderer("old"), use_cached=False)
        traveller.shift(16)

        content = _cache(store).render("performance", _renderer("new"), use_cached=True)

    assert content == "new"


def test_cached_content_is_served_before_its_ttl_ends() -> None:
    store = RedisSnapinCacheStore(_redis())
    with time_machine.travel(0, tick=False) as traveller:
        _cache(store).render("performance", _renderer("old"), use_cached=False)
        traveller.shift(14)

        content = _cache(store).render("performance", _renderer("new"), use_cached=True)

    assert content == "old"


def test_cached_returns_the_content_without_rendering() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache(store).render("performance", _renderer("stored"), use_cached=False)

    assert _cache(store).cached("performance") == "stored"


def test_cached_is_none_while_redis_cannot_be_reached() -> None:
    server = FakeServer()
    _cache(RedisSnapinCacheStore(_redis(server))).render(
        "performance", _renderer("cached"), use_cached=False
    )
    server.connected = False

    assert _cache(RedisSnapinCacheStore(_redis(server))).cached("performance") is None


def test_redis_store_keeps_a_value_that_another_request_replaced() -> None:
    store = RedisSnapinCacheStore(_redis())
    store.set("lock", "other-request", 60)

    store.delete_if_equal("lock", "this-request")

    assert store.get("lock") == "other-request"


def test_redis_store_deletes_a_value_it_still_holds() -> None:
    store = RedisSnapinCacheStore(_redis())
    store.set("lock", "this-request", 60)

    store.delete_if_equal("lock", "this-request")

    assert store.get("lock") is None


@dataclass(frozen=True)
class _User:
    id: str | None
    role_ids: Sequence[str]


def _cache_for_user(
    store: RedisSnapinCacheStore,
    cache_user: _User,
    *,
    language: str = "en",
    theme: str = "modern-dark",
    sidebar_update_interval: float = 30.0,
) -> SnapinCache:
    return SnapinCache.for_user(
        store,
        cache_user,
        language=language,
        theme=theme,
        sidebar_update_interval=sidebar_update_interval,
    )


def test_cache_of_a_user_keeps_content_for_half_a_refresh_interval() -> None:
    store = RedisSnapinCacheStore(_redis())
    alice = _User(id="alice", role_ids=["user"])
    with time_machine.travel(0, tick=False) as traveller:
        _cache_for_user(store, alice).render("performance", _renderer("old"), use_cached=False)
        traveller.shift(14)
        before_ttl_end = _cache_for_user(store, alice).render(
            "performance", _renderer("new"), use_cached=True
        )
        traveller.shift(2)
        after_ttl_end = _cache_for_user(store, alice).render(
            "performance", _renderer("new"), use_cached=True
        )

    assert (before_ttl_end, after_ttl_end) == ("old", "new")


def test_cache_of_a_user_keys_content_by_the_users_id_and_roles() -> None:
    store = RedisSnapinCacheStore(_redis())
    _cache_for_user(store, _User(id="alice", role_ids=["admin"])).render(
        "site_status", _renderer("alice as admin"), use_cached=False
    )

    assert [
        _cache(store, user_id=user_id, role_ids=role_ids).render(
            "site_status", _renderer("fresh"), use_cached=True
        )
        for user_id, role_ids in (("alice", ["admin"]), ("alice", ["user"]), ("bob", ["admin"]))
    ] == ["alice as admin", "fresh", "fresh"]
