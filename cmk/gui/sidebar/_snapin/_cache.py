#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Short-lived per-user cache for rendered sidebar snap-in content

Every page load requests the content of all sidebar snap-ins. A navigation is a full page
load, and the browser drops a running snap-in request without the server noticing, so fast
click navigation piles up identical Livestatus work. This cache keeps the rendered content
for half a sidebar refresh interval, and a request that finds a snap-in already being rendered
by another request leaves it unchanged instead of rendering it again.
"""

import hashlib
import math
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from redis import Redis, RedisError

from cmk.gui.config import active_config, Config
from cmk.gui.http import Request
from cmk.gui.i18n import get_current_language
from cmk.gui.logged_in import user
from cmk.gui.theme.current_theme import theme
from cmk.utils.redis import get_redis_client, redis_enabled


class RedisSnapinCacheStore:
    _DELETE_IF_EQUAL = (
        "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end "
        "return 0"
    )

    def __init__(self, client: Redis) -> None:
        self._client = client

    def get(self, key: str) -> str | None:
        value = self._client.get(key)
        return value if isinstance(value, str) else None

    def set(self, key: str, value: str, ttl: int) -> None:
        self._client.set(key, value, ex=ttl)

    def add(self, key: str, value: str, ttl: int) -> bool:
        return bool(self._client.set(key, value, ex=ttl, nx=True))

    def delete_if_equal(self, key: str, value: str) -> None:
        self._client.eval(self._DELETE_IF_EQUAL, 1, key, value)

    def increment(self, key: str) -> None:
        self._client.incr(key)


class CacheUser(Protocol):
    """What the cache needs to know about the user whose content it keeps"""

    @property
    def id(self) -> str | None: ...

    @property
    def role_ids(self) -> Sequence[str]: ...


@dataclass(frozen=True)
class RenderedSnapin:
    content: str
    failed: bool


class SnapinCache:
    """Rendered snap-in content of one user in one language, theme and set of roles

    Entries live half a sidebar refresh interval, so all tabs of a user share one rendering
    per snap-in and content shown in the sidebar is at most one and a half intervals old.

    All sessions of a user share an entry, so only content without session-bound data may be
    cached: a CSRF token or a transaction ID rendered into it would reach other sessions.

    Invalidating increases a version number that is part of every key, so it costs a single
    write however many entries exist; the entries of the old version expire on their own.

    One request renders a snap-in at a time, under a lock that lives as long as a request may
    run, so it only expires once the request holding it is gone. A request that finds the lock
    taken does not wait: it gets no content for that snap-in, and the sidebar keeps showing what
    it has until the next refresh. A failed rendering is returned to its request but not cached.
    """

    _PREFIX = "sidebar_snapin_cache"
    _LOCK_PREFIX = "sidebar_snapin_cache_lock"
    _VERSION_PREFIX = "sidebar_snapin_cache_version"

    def __init__(
        self,
        store: RedisSnapinCacheStore,
        *,
        user_id: str,
        language: str,
        theme: str,
        role_ids: Sequence[str],
        ttl: int,
        lock_ttl: int = Request.request_timeout + 10,
    ) -> None:
        self._store = store
        self._user_part = user_id.encode().hex()
        self._variant = f"{language}:{theme}:{','.join(sorted(role_ids))}"
        self._ttl = ttl
        self._lock_ttl = lock_ttl

    @classmethod
    def for_user(
        cls,
        store: RedisSnapinCacheStore,
        cache_user: CacheUser,
        *,
        language: str,
        theme: str,
        sidebar_update_interval: float,
    ) -> SnapinCache:
        return cls(
            store,
            user_id=str(cache_user.id),
            language=language,
            theme=theme,
            role_ids=cache_user.role_ids,
            ttl=math.ceil(sidebar_update_interval / 2),
        )

    @classmethod
    def for_logged_in_user(cls, config: Config) -> SnapinCache:
        return cls.for_user(
            RedisSnapinCacheStore(get_redis_client()),
            user,
            language=get_current_language(),
            theme=theme.get(),
            sidebar_update_interval=config.sidebar_update_interval,
        )

    @classmethod
    def for_page_of_logged_in_user(cls, config: Config) -> SnapinCache | None:
        """Cache to embed content into a page from, or None while Redis is explicitly disabled

        Embedding only saves a request, so a page renders without it, e.g. during update-config.
        """
        return cls.for_logged_in_user(config) if redis_enabled() else None

    def render(
        self,
        snapin_id: str,
        renderer: Callable[[], RenderedSnapin],
        *,
        use_cached: bool,
        variant: str = "",
    ) -> str | None:
        """Serve the cached content of the snap-in or render it; None while another request does

        Content rendered for one variant, e.g. a fold state the snap-in shows, is never served
        for another variant of the same snap-in. A request without `use_cached`, e.g. an
        explicitly requested snap-in update, renders right away even while another request holds
        the lock.
        """
        suffix = self._suffix(snapin_id, variant)
        if not use_cached:
            return self._render(suffix, renderer)
        if (cached := self._store.get(self._key(suffix))) is not None:
            return cached
        token = uuid.uuid4().hex
        if not self._store.add(self._lock_key(suffix), token, self._lock_ttl):
            return None
        try:
            # The content may have arrived between the check above and taking the lock.
            if (cached := self._store.get(self._key(suffix))) is not None:
                return cached
            return self._render(suffix, renderer)
        finally:
            self._store.delete_if_equal(self._lock_key(suffix), token)

    def cached(self, snapin_id: str, variant: str = "") -> str | None:
        """The cached content of the snap-in, without rendering it

        None as well while Redis cannot be reached: embedding only saves a request, so a page
        must not fail over it. The snap-in request that follows reports the Redis error.
        """
        try:
            return self._store.get(self._key(self._suffix(snapin_id, variant)))
        except RedisError:
            return None

    def invalidate_user(self) -> None:
        """Drop all cached content of this user, e.g. after the user changed the site selection"""
        self._store.increment(self._user_version_key())

    def invalidate_snapin(self, snapin_id: str) -> None:
        """Drop the cached content of a snap-in for all users, e.g. after a global state change"""
        self._store.increment(self._snapin_version_key(snapin_id))

    @classmethod
    def invalidate_logged_in_user(cls) -> None:
        if redis_enabled():
            cls.for_logged_in_user(active_config).invalidate_user()

    def _render(self, suffix: str, renderer: Callable[[], RenderedSnapin]) -> str:
        result = renderer()
        if not result.failed:
            self._store.set(self._key(suffix), result.content, self._ttl)
        return result.content

    def _key(self, suffix: str) -> str:
        return f"{self._PREFIX}:{suffix}"

    def _lock_key(self, suffix: str) -> str:
        return f"{self._LOCK_PREFIX}:{suffix}"

    def _suffix(self, snapin_id: str, variant: str) -> str:
        user_version = self._store.get(self._user_version_key()) or "0"
        snapin_version = self._store.get(self._snapin_version_key(snapin_id)) or "0"
        variant_hash = hashlib.sha256(variant.encode()).hexdigest()[:16]
        return (
            f"{self._user_part}:{snapin_id}:{self._variant}:{variant_hash}"
            f":{user_version}:{snapin_version}"
        )

    def _user_version_key(self) -> str:
        return f"{self._VERSION_PREFIX}:user:{self._user_part}"

    def _snapin_version_key(self, snapin_id: str) -> str:
        return f"{self._VERSION_PREFIX}:snapin:{snapin_id}"
