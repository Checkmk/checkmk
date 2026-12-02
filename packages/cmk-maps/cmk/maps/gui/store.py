#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Maps-as-pagetypes storage, mirroring ``cmk.gui.nonfree.pro.graphing``.

Maps are Checkmk pagetypes: they live in the standard per-user pagetype store
(``var/check_mk/web/<user>/user_maps.mk``) via :meth:`MapPage.load` /
:meth:`MapPage.save_user_instances`, inheriting ownership, the publish/permission
model and Activate Changes replication — like graph collections. The list/edit UI
stays maps-own (the SPA); only the storage and permission plumbing is shared.
"""

import time
from collections.abc import Callable
from pathlib import Path

import cmk.utils.paths
from cmk.ccc import fileio
from cmk.ccc.user import UserId
from cmk.gui import pagetypes
from cmk.gui.config import active_config
from cmk.gui.hooks import request_memoize
from cmk.gui.permissions import all_permissions
from cmk.gui.type_defs import VisualPublic
from cmk.gui.utils.roles import UserPermissions
from cmk.maps.gui._daemon_notice import tell_withdrawn, TellDaemon
from cmk.maps.gui.pagetype import MapPage
from cmk.maps.gui.type_defs import map_config_from_spec, MapName, MapSpec


@request_memoize()
def _user_permissions() -> UserPermissions:
    return UserPermissions.from_config(active_config, all_permissions())


@request_memoize()
def _instances() -> pagetypes.OverridableInstances[MapPage]:
    """Load all maps (built-ins + every user's) once per request."""
    return MapPage.load()


def all_maps() -> list[MapPage]:
    """Every map: the built-ins and those of every user, seen or not."""
    return _instances().instances()


def get_permitted_maps(user_permissions: UserPermissions | None = None) -> list[MapPage]:
    """The maps the user may see, with built-in/foreign shadowing.

    ``user_permissions`` defaults to the logged-in user's; callers that already
    resolved a permission set (e.g. the main-menu builder) pass it through so
    map visibility is computed against the same set as the rest of the menu.
    """
    return _instances().pages(user_permissions or _user_permissions())


def get_menu_maps(user_permissions: UserPermissions | None = None) -> list[MapPage]:
    """The maps to offer in the Monitor menu: permitted and not hidden from it.

    A map hidden from the menu stays in the maps overview and usable by direct
    link, so the filter belongs here and not in :func:`get_permitted_maps`.
    """
    return [page for page in get_permitted_maps(user_permissions) if not page.is_hidden()]


def get_permitted_map(name: MapName) -> MapPage | None:
    """The single map ``name`` resolves to for the logged-in user (or ``None``)."""
    page = _instances().find_page(name, _user_permissions())
    # The core's lookup by name returns a built-in without its own permission,
    # which the list of the maps applies.
    if page is not None and page.is_builtin() and not page.may_see():
        return None
    return page


def get_own_map(owner: UserId, name: MapName) -> MapPage | None:
    """``owner``'s own stored map by name, regardless of visibility (or ``None``)."""
    instances = _instances()
    key = (owner, name)
    return instances.instance(key) if instances.has_instance(key) else None


def user_maps_path(owner: UserId) -> Path:
    return cmk.utils.paths.profile_dir / owner / f"user_{MapPage.type_name()}s.mk"


def _own_instances(owner: UserId) -> pagetypes.OverridableInstances[MapPage]:
    """``owner``'s own stored maps, freshly loaded from disk.

    Handed to ``save_user_instances``, which rewrites a whole file from the set it
    gets — hence the fresh load inside each writer's lock. It is given *only* the
    owner's own pages on purpose: given every loaded page it would additionally
    rewrite every other owner's ``user_maps.mk`` (and, since built-ins carry the
    empty owner, a stray one beside the profile directories), files the lock taken
    here does not cover. Nothing is lost by leaving them out, because every writer
    below changes exactly one ``(owner, name)`` and ``owner`` is always the map's
    true owner.
    """
    own = pagetypes.OverridableInstances[MapPage]()
    for page in MapPage.load().instances():
        if page.owner() == owner:
            own.add_instance((owner, page.name()), page)
    return own


def _stamped(map_spec: MapSpec, stored: MapPage | None) -> MapSpec:
    """``map_spec`` with the version this save stores, whatever the caller sent.

    Later than the stored one, so the daemon can tell an older signed config from
    the saved one, and no earlier than now, so a map deleted and created again
    does not start over below a config signed before.
    """
    previous = stored.config.map_spec.get("version") if stored else None
    floor = previous + 1 if isinstance(previous, int) else 0
    return {**map_spec, "version": max(floor, time.time_ns() // 1_000_000)}


def create_map(
    owner: UserId,
    name: MapName,
    map_spec: MapSpec,
    public: VisualPublic | None,
    hidden: bool = False,
    prepare: Callable[[], None] = lambda: None,
) -> bool:
    """Atomically create ``owner``'s map ``name``; return ``False`` if it already exists.

    A plain ``get_own_map`` check followed by :func:`save_map` is a check-then-write
    race: two concurrent creates of the same name both see it absent and the second
    silently overwrites the first. Serialize the existence check and the write under a
    file lock on the owner's pagetype store, reloading the instances fresh from disk
    inside the lock so a map that landed after this request's memoized load is still
    seen (see :func:`_own_instances` for what that set contains).

    This request's memoized set is updated too, for the same reason
    :func:`save_map` does it: the REST endpoint reads the map back right after
    creating it.

    ``prepare`` runs inside the lock once the name is free and may still complete
    ``map_spec`` or raise to refuse the create, so nothing it does is left over
    from a create that did not happen.
    """
    with fileio.locked(user_maps_path(owner)):
        instances = _own_instances(owner)
        if instances.has_instance((owner, name)):
            return False
        prepare()
        page = MapPage(map_config_from_spec(owner, name, _stamped(map_spec, None), public, hidden))
        instances.add_instance((owner, name), page)
        MapPage.save_user_instances(instances, _user_permissions(), owner)
    _instances().add_instance((owner, name), page)
    return True


def save_map(
    owner: UserId,
    name: MapName,
    map_spec: MapSpec,
    public: VisualPublic | None,
    hidden: bool = False,
    verify: Callable[[MapPage | None], None] = lambda _stored: None,
    saved: Callable[[MapPage], None] = lambda _page: None,
    tell_daemon: TellDaemon = tell_withdrawn,
) -> None:
    """Persist ``map_spec`` as ``owner``'s map ``name`` with the given envelope.

    Locked and reloaded inside the lock for the same reason as :func:`create_map`:
    ``save_user_instances`` rewrites the owner's *whole* ``user_maps.mk`` from the
    instance set it is handed, so writing from the request-memoized (already
    stale) set would drop a map another request stored in the meantime.

    The request-memoized set is updated too, so a read later in *this* request
    (the REST update endpoint renders the saved map) sees the new state without
    re-reading the file.

    ``verify`` gets the stored map, or ``None``, inside the lock and raises to
    refuse the save, so no other save can land between its check and the write.
    ``saved`` gets the stored map right after the write, still inside the lock.
    A changed visibility is told to the daemon, which ends the map's streams.
    """
    with fileio.locked(user_maps_path(owner)):
        instances = _own_instances(owner)
        stored = (
            instances.instance((owner, name)) if instances.has_instance((owner, name)) else None
        )
        verify(stored)
        page = MapPage(
            map_config_from_spec(owner, name, _stamped(map_spec, stored), public, hidden)
        )
        instances.add_instance((owner, name), page)
        MapPage.save_user_instances(instances, _user_permissions(), owner)
        saved(page)
    _instances().add_instance((owner, name), page)
    if stored is not None and stored.config.public != page.config.public:
        tell_daemon(owner, name, deleted=False)


def delete_map(owner: UserId, name: MapName, tell_daemon: TellDaemon = tell_withdrawn) -> None:
    """Remove ``owner``'s map and tell the daemon. No-op if it does not exist.

    Locked and reloaded like :func:`save_map` — a whole-file rewrite from a stale
    set would resurrect maps deleted, or drop maps saved, since this request
    loaded — and this request's memoized set is kept in sync as well.
    """
    with fileio.locked(user_maps_path(owner)):
        instances = _own_instances(owner)
        if not instances.has_instance((owner, name)):
            return
        instances.remove_instance((owner, name))
        MapPage.save_user_instances(instances, _user_permissions(), owner)
    memoized = _instances()
    if memoized.has_instance((owner, name)):
        memoized.remove_instance((owner, name))
    tell_daemon(owner, name, deleted=True)


def rotation_pools_of(value: object) -> list[str]:
    return [pool for pool in value if isinstance(pool, str)] if isinstance(value, list) else []
