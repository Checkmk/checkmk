#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Aggregate monitoring states for map objects."""

import asyncio
import gc
import hashlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache

from cmk.maps.backend.connections.base import (
    FolderTreeData,
    GeoHost,
    grid_member_name,
    GridMemberKey,
    MonitoringScope,
    QueryRefusedError,
    UNSCOPED,
)
from cmk.maps.backend.core.config import settings
from cmk.maps.backend.core.single_flight import SingleFlight
from cmk.maps.backend.core.ttl_cache import TtlCache
from cmk.maps.backend.integrations import checkmk_globals
from cmk.maps.backend.integrations.checkmk import FolderScope
from cmk.maps.backend.schemas.map import (
    FolderTreeView,
    GeoView,
    MapConfig,
    MapElement,
    RadarView,
    StaticView,
)
from cmk.maps.backend.schemas.presentation import DataElement, PresentationView, ShapeElement
from cmk.maps.backend.schemas.state import (
    FolderHostService,
    FolderTreeDelta,
    FolderTreeNode,
    FolderTreeNodePatch,
    MapStates,
    ObjectState,
    ObjectTiming,
    ServicesSummary,
)
from cmk.maps.backend.schemas.topology import (
    ServiceTiming,
    TopologyDelta,
    TopologyNode,
    TopologyTiming,
)
from cmk.maps.backend.services import map_service
from cmk.maps.backend.services.map_service import LinkSource
from cmk.maps.backend.services.settings_service import get_daemon_runtime
from cmk.maps.shared.map_links import LINKED_MAPS_MAX
from cmk.maps.shared.map_payload import (
    AUTO_OBJECT_ID_PREFIX,
    GRID_MEMBER_LIMIT,
    GridObjectType,
    ObjectType,
)
from cmk.maps.shared.states import CRITICAL_STATES, SEVERITY_RANK, severity_rank
from cmk.maps.shared.templates import reads_labels
lazy from cmk.maps.backend.connections.base import ConnectionBase

_NUMBER_RUNS = re.compile(r"(\d+)")


# The folder tree is sorted on every state tick, over every host, and the names
# barely change between ticks -- so each key is worked out once.
@lru_cache(maxsize=1 << 18)
def natural_key(name: str) -> tuple[int | str, ...]:
    """Setup's ``cmk.gui.utils.sort.key_natural_sort``, which the daemon cannot import."""
    is_symbol = not name or not name[0].isalnum()
    is_number = bool(name) and name[0].isdigit()
    order = 1 if is_symbol else 2 if is_number else 3
    return (
        order,
        *(int(part) if part.isdecimal() else part for part in _NUMBER_RUNS.split(name.casefold())),
    )


# Folders after hosts, then worst state first, then by name.
_ChildOrder = tuple[bool, int, tuple[int | str, ...]]


def sort_folder_services(services: list[FolderHostService]) -> None:
    """Order a foldertree host's services worst-state first, then by name —
    the single ordering contract shared by the lazy expand and the search result
    so the same host's services don't reshuffle depending on how they loaded."""
    services.sort(key=lambda s: (-severity_rank(s.state), natural_key(s.name)))


# Graphs and lines report the state of the object they show, under its type.
_MONITORING_TYPES: frozenset[str] = frozenset({"host", "service", "hostgroup", "servicegroup"})
# Types that contribute to the worst-state roll-up of a map-link object.
# Includes map and aggregation so nested maps transitively show up in the
# parent map's status pill.
_MAP_AGGREGATION_TYPES: frozenset[str] = _MONITORING_TYPES | {"map", "aggregation"}


@dataclass
class _LinkCache:
    # Asks which maps the names of links mean; without it no link resolves.
    source: LinkSource | None = None
    # Per (user resolving it, linked name): the owner and config linked to.
    targets: dict[tuple[str, str], tuple[str, MapConfig] | None] = field(default_factory=dict)
    capped: set[tuple[str, str]] = field(default_factory=set)
    limited: bool = False

    def note_limit(self, map_name: str) -> None:
        if not self.limited:
            self.limited = True
            logger.debug(
                "Map links reach too many maps; the link to %(map)s and later ones stay pending",
                {"map": map_name},
            )


logger = logging.getLogger(__name__)

_connections: dict[str, ConnectionBase] = {}


# Run before every lookup, so the registry follows the configured connections.
# Set by the connection service, which imports this module.
_followers: list[Callable[[], None]] = []


def follow_configuration(follow: Callable[[], None]) -> None:
    _followers[:] = [follow]


def register_connection(connection_id: str, connection: ConnectionBase) -> None:
    _connections[connection_id] = connection


def unregister_connection(connection_id: str) -> None:
    _connections.pop(connection_id, None)


def get_connection(connection_id: str) -> ConnectionBase | None:
    for follow in _followers:
        follow()
    return _connections.get(connection_id)


def get_registered_connection(connection_id: str) -> ConnectionBase | None:
    """The connection registered under the ID, without following the configuration."""
    return _connections.get(connection_id)


def list_connection_ids() -> list[str]:
    for follow in _followers:
        follow()
    return list(_connections.keys())


async def get_map_states(
    cfg: MapConfig,
    scope: MonitoringScope = UNSCOPED,
    folder_scope: FolderScope | None = None,
    *,
    map_owner: str,
    links: LinkSource | None = None,
) -> MapStates:
    """Fetch current states for all objects in a map.

    Livestatus queries are scoped to *scope*, so the user only sees objects they
    are authorised for. *folder_scope* independently scopes a foldertree
    map's SETUP folder skeleton to the folders the user may read (see-all
    guests see all hosts but not all folder names) — distinct from *scope*.
    """
    connection_id = cfg.connection_id
    connection = get_connection(connection_id)

    if connection is None:
        logger.warning(
            "No connection registered for '%(connection_id)s'", {"connection_id": connection_id}
        )
        states = [
            ObjectState(object_id=obj.id, type=obj.type, state="PENDING")
            for obj in cfg.objects
            if obj.type != "grid"
        ]
        return MapStates(
            map_name=cfg.name,
            states=[*states, *await grid_states(cfg, None, scope)],
            generated_at=time.time(),
            connection_ok=False,
            runtime=get_daemon_runtime(),
        )

    # Folder scope is set for every CMK request (admins included) so the folder
    # tree is filtered by SETUP read-permission, independently of the monitoring.
    async with connection.with_folder_scope(folder_scope), connection.with_monitoring_scope(scope):
        return await _execute_map_states(
            cfg, connection, scope=scope, map_owner=map_owner, links=links
        )


async def _derive_connection_ok(states: list[ObjectState], connection: ConnectionBase) -> bool:
    """Connection health from monitoring-object states.

    Non-monitoring types (image, textbox, map) always return PENDING without
    ``stale=True``, so they are excluded. A failed query reports a stale
    PENDING; an overdue check keeps its state, so it does not count as down. A
    grid member is kept, stale, when its query fails, and when its site is
    dead, which the dead sites say instead.
    A map without monitoring objects pings the connection.
    """
    monitoring_states = [s for s in states if s.type in _MONITORING_TYPES]
    if monitoring_states:
        dead = set(connection.dead_sites())
        return not all(
            s.stale and (s.state == "PENDING" or (s.kept and s.site_id not in dead))
            for s in monitoring_states
        )
    try:
        return await connection.is_available()
    except Exception:
        return False


async def _execute_map_states(
    cfg: MapConfig,
    connection: ConnectionBase,
    scope: MonitoringScope = UNSCOPED,
    map_owner: str = "",
    links: LinkSource | None = None,
) -> MapStates:
    """Inner state-fetch implementation; must be called with auth context already set."""
    # A scoped query leaves out what the user may not see, so a missing row
    # does not tell whether the object exists.
    restricted = scope != UNSCOPED
    if cfg.view.type == "radar":
        return await _get_radar_states(cfg, connection)

    if cfg.view.type == "foldertree":
        return await _get_folder_tree_states(cfg, connection)

    if cfg.view.type == "presentation":
        return await _get_presentation_states(cfg, connection, scope, restricted=restricted)

    # Inflate geo map automap-source hosts into transient map objects so
    # the rest of the pipeline (state fetch, stream diffing, frontend
    # rendering) treats them like any other host. They are not persisted —
    # the MapConfig in map_service still holds only the user-curated set.
    objects = [o for o in await inflate_auto_objects(cfg, connection) if o.type != "grid"]
    link_objects = [o for o in map(_as_state_source, objects) if _is_link(o)]
    with_labels = _reads_labels(cfg)
    grids, state_map, link_states = await asyncio.gather(
        grid_states(cfg, connection, scope, with_labels=with_labels),
        _states_for_objects(
            [o for o in objects if not _is_link(_as_state_source(o))],
            default_connection=connection,
            default_connection_id=cfg.connection_id,
            restricted=restricted,
            with_labels=with_labels,
        ),
        _map_link_states(
            link_objects,
            scope,
            (map_owner, cfg.name),
            _LinkCache(links),
            restricted=restricted,
        ),
    )
    states = [*state_map.values(), *link_states, *grids]

    connection_ok = await _derive_connection_ok(states, connection)

    return MapStates(
        map_name=cfg.name,
        states=states,
        generated_at=time.time(),
        connection_ok=connection_ok,
        dead_sites=connection.dead_sites(),
        runtime=get_daemon_runtime(),
    )


def _reads_labels(cfg: MapConfig) -> bool:
    """Whether a template of the map shows Checkmk labels, so its states have to carry them.

    The objects a geo map adds itself have no templates of their own.
    """
    return reads_labels(
        [
            *checkmk_globals.global_templates().texts(),
            cfg.label_template,
            cfg.hover_template,
            cfg.context_template,
            *(o.label.text for o in cfg.objects if o.label is not None),
            *(o.hover_template for o in cfg.objects),
            *(o.context_template for o in cfg.objects),
        ]
    )


async def _geo_hosts(cfg: MapConfig, view: GeoView, connection: ConnectionBase) -> list[GeoHost]:
    """The geo hosts of the map's auto source, or none if it has none or they cannot be fetched."""
    if view.auto_source is None:
        return []
    group_type = view.auto_source if view.auto_source != "all_hosts" else None
    try:
        return await connection.get_hosts_with_geo(
            group_type=group_type, group_name=view.auto_filter_value or None
        )
    except Exception:
        logger.warning(
            "Failed to fetch geo hosts for map %(map)s", {"map": cfg.name}, exc_info=True
        )
        return []


def _location_members(bundle: MapElement, geo_hosts: list[GeoHost]) -> list[str]:
    """A location bundle's stored hosts plus the geo hosts at its coordinate."""
    if bundle.lat is None or bundle.lng is None:
        return bundle.bundle_hosts or []
    prec = bundle.bundle_precision if bundle.bundle_precision is not None else 5
    lat, lng = round(bundle.lat, prec), round(bundle.lng, prec)
    at_coord = [
        h["name"]
        for h in geo_hosts
        if round(h["lat"], prec) == lat and round(h["lng"], prec) == lng
    ]
    return sorted(set(at_coord) | set(bundle.bundle_hosts or []))


async def inflate_auto_objects(cfg: MapConfig, connection: ConnectionBase) -> list[MapElement]:
    """Resolve a geo map's automap hosts and geo "bundles".

    ``auto_source`` appends every geo host as a transient marker (persisted
    objects win on name clash). Location bundles additionally re-match hosts at
    their coordinate so new hosts there auto-join; both bundle kinds suppress
    their members' individual markers.
    """
    view = cfg.view
    if not isinstance(view, GeoView):
        return cfg.objects
    has_location_bundle = any(o.bundle_kind == "location" for o in cfg.objects)
    if view.auto_source is None and not has_location_bundle:
        return cfg.objects

    # Only auto_source maps fetch the (potentially huge) geo-host list; a
    # location bundle then auto-joins from it. Without auto_source we skip the
    # fetch and the bundle falls back to its persisted member baseline.
    geo_hosts = await _geo_hosts(cfg, view, connection)

    existing_host_names = {o.host_name for o in cfg.objects if o.host_name}
    for o in cfg.objects:
        if o.bundle_kind and o.bundle_hosts:
            existing_host_names.update(o.bundle_hosts)

    inflated: list[MapElement] = []
    for o in cfg.objects:
        if o.bundle_kind == "location" and o.lat is not None and o.lng is not None:
            members = _location_members(o, geo_hosts)
            existing_host_names.update(members)
            inflated.append(o.model_copy(update={"bundle_hosts": members}))
        else:
            inflated.append(o)

    if view.auto_source is not None:
        for h in geo_hosts:
            if h["name"] in existing_host_names:
                continue
            inflated.append(
                MapElement(
                    id=f"{AUTO_OBJECT_ID_PREFIX}{h['name']}",
                    type="host",
                    host_name=h["name"],
                    lat=h["lat"],
                    lng=h["lng"],
                    # An automap host has no properties of its own to opt in
                    # with, and a host that is UP with a CRIT service is a problem.
                    recognize_services=True,
                )
            )
    return inflated


async def bundle_members(
    cfg: MapConfig, connection: ConnectionBase, object_id: str
) -> list[str] | None:
    """The hosts a geo map bundle covers, as its state is computed from them.

    ``None`` if the map has no bundle with this id.
    """
    bundle = next((o for o in cfg.objects if o.id == object_id and o.bundle_kind), None)
    if bundle is None:
        return None
    if bundle.bundle_kind != "location" or not isinstance(cfg.view, GeoView):
        return bundle.bundle_hosts or []
    return _location_members(bundle, await _geo_hosts(cfg, cfg.view, connection))


# Members of a grid, per (connection, objects, filter, hard states, services,
# labels, viewer): shared for a few seconds between grids and map links asking the same,
# and kept for a while to show stale when Livestatus fails. The viewer is the
# explicit monitoring scope, not the context variable, so each viewer gets the
# members fetched for them. Bounded by the members they hold together, as a grid holds
# anything from one to a thousand. They come with the limit they were asked with:
# a grid asks for one more for each member pinned out of it.
type _GridKey = tuple[str, GridObjectType, bytes | None, bool, bool, bool, MonitoringScope]
_GRID_SHARED_FOR = 4.0
_GRID_STALE_FOR = 600.0
_GRID_CACHE_KEYS = 512
# Two viewers' worth of a map with every grid full: what a viewer past that
# misses is fetched again, and has no stale members to fall back on. The bound
# keeps the daemon's memory flat however many restricted viewers there are.
_GRID_CACHE_MEMBERS = 20 * GRID_MEMBER_LIMIT
_grid_members: TtlCache[_GridKey, tuple[int, dict[GridMemberKey, ObjectState]]] = TtlCache(
    maxsize=_GRID_CACHE_KEYS,
    weigh=lambda fetched: len(fetched[1]),
    maxweight=_GRID_CACHE_MEMBERS,
    expire_after=_GRID_STALE_FOR,
)
# A failing grid would fail on every tick: it is asked again only once the
# members are no longer shared. Livestatus refuses a filter for every viewer
# alike, so a refusal holds the filter back for all; any other failure only for
# the viewer it happened to.
type _FailingKey = tuple[
    str, GridObjectType, bytes | None, bool, bool, bool, MonitoringScope | None
]
_failing_grids: TtlCache[_FailingKey, float] = TtlCache(
    maxsize=_GRID_CACHE_KEYS, expire_after=_GRID_SHARED_FOR
)
# When a filter last warned about failing: once per stale period, whoever views it.
type _FilterKey = tuple[str, GridObjectType, bytes | None, bool, bool, bool]
_warned_grids: TtlCache[_FilterKey, float] = TtlCache(
    maxsize=_GRID_CACHE_KEYS, expire_after=_GRID_STALE_FOR
)
# A grid that matches everything, for the map-link roll-up's dyngroup. Counting
# a whole table, it is shared for longer than a filtered grid's roll-up.
_MATCH_ALL_FILTER = "Filter: state >= 0\n"
_MATCH_ALL_SHARED_FOR = 30.0
# The worst state of every member, for map links: shared like the members.
_grid_rollup_states: TtlCache[_GridKey, ObjectState] = TtlCache(
    maxsize=_GRID_CACHE_KEYS, expire_after=_MATCH_ALL_SHARED_FOR
)
# The host members of a grid as last shown, with their member patterns applied:
# Livestatus failing, they show stale as they were.
type _ShownKey = tuple[_GridKey, str, str | None, str | None]
_shown_grids: TtlCache[_ShownKey, dict[str, ObjectState]] = TtlCache(
    maxsize=_GRID_CACHE_KEYS,
    weigh=len,
    maxweight=_GRID_CACHE_MEMBERS,
    expire_after=_GRID_STALE_FOR,
)
# When a radar last warned about failing, keyed by map and filter.
_warned_radars: TtlCache[tuple[str, str | None], float] = TtlCache(
    maxsize=_GRID_CACHE_KEYS, expire_after=_GRID_STALE_FOR
)
# The primary host of a connection as a scope sees it. It hardly ever changes, and
# every map linking to a presentation asks for it on each refresh.
_PRIMARY_HOST_SHARED_FOR = 60.0
_primary_hosts: TtlCache[tuple[str, MonitoringScope], str] = TtlCache(
    maxsize=_GRID_CACHE_KEYS, expire_after=_PRIMARY_HOST_SHARED_FOR
)
# Fetches running, which a grid asking the same joins rather than repeats.
_grid_fetches: SingleFlight[tuple[_GridKey, int], dict[GridMemberKey, ObjectState]] = SingleFlight()


def grid_member_id(grid_id: str, host: str, service: str | None) -> str:
    return f"{AUTO_OBJECT_ID_PREFIX}grid:{grid_id}:{host}" + (
        f";{service}" if service is not None else ""
    )


def _grids(cfg: MapConfig) -> list[MapElement]:
    # Only a static map lays its grids out.
    if not isinstance(cfg.view, StaticView):
        return []
    return [o for o in cfg.objects if o.type == "grid"]


def _grid_object_types(grid: MapElement) -> GridObjectType:
    return "service" if grid.object_types == "service" else "host"


def _grid_connection(
    cfg: MapConfig, grid: MapElement, default: ConnectionBase | None
) -> ConnectionBase | None:
    if grid.connection_id is None or grid.connection_id == cfg.connection_id:
        return default
    return get_connection(grid.connection_id)


def _grid_key(
    cfg: MapConfig, grid: MapElement, scope: MonitoringScope, *, with_labels: bool
) -> _GridKey:
    # By digest: a filter may be long, and the caches hold hundreds of keys.
    return (
        grid.connection_id or cfg.connection_id,
        _grid_object_types(grid),
        _filter_digest(grid.object_filter) if grid.object_filter else None,
        grid.only_hard_states,
        grid.recognize_services,
        with_labels,
        scope,
    )


def _filter_digest(object_filter: str) -> bytes:
    return hashlib.blake2b(object_filter.encode(), digest_size=16).digest()


def _refused_key(key: _GridKey) -> _FailingKey:
    return (*key[:-1], None)


def _is_failing(key: _GridKey) -> bool:
    return any(
        _failing_grids.get(failing, ttl=_GRID_SHARED_FOR) is not None
        for failing in (key, _refused_key(key))
    )


def _clear_failing(key: _GridKey) -> None:
    _failing_grids.pop(key)
    _failing_grids.pop(_refused_key(key))


def _note_failing_grid(map_name: str, grid_id: str, key: _GridKey, error: Exception) -> None:
    now = time.monotonic()
    _failing_grids.set(
        _refused_key(key) if isinstance(error, QueryRefusedError) else key, now, now=now
    )
    _log_failure_once(
        _warned_grids,
        key[:-1],
        error,
        "Failed to fetch grid %(grid)s of map %(map)s and any other with its filter",
        {"grid": grid_id, "map": map_name},
    )


def _log_failure_once[K](
    warned: TtlCache[K, float], key: K, error: Exception, message: str, args: dict[str, str]
) -> None:
    """Logs a failing query once per stale period, as it is asked on every refresh."""
    now = time.monotonic()
    if warned.get(key, ttl=_GRID_STALE_FOR, now=now) is not None:
        return
    warned.set(key, now, now=now)
    # The connection logged a refused query already.
    log = logger.debug if isinstance(error, QueryRefusedError) else logger.warning
    log(message, args, exc_info=error)


def _kept(state: ObjectState) -> ObjectState:
    return state.model_copy(update={"stale": True, "kept": True})


async def _fetch_grid_members(
    map_name: str,
    key: _GridKey,
    grid: MapElement,
    connection: ConnectionBase | None,
    limit: int,
    *,
    with_labels: bool,
) -> tuple[dict[GridMemberKey, ObjectState], bool, int] | None:
    """The grid's members, whether they are stale and the limit they were asked
    with, or ``None`` if unknown."""
    if (
        connection is not None
        and (shared := _grid_members.get(key, ttl=_GRID_SHARED_FOR)) is not None
    ):
        asked, members = shared
        # Asked with another limit, they do only complete and within this one.
        if asked == limit or sum(not s.kept for s in members.values()) <= min(asked, limit):
            return members, False, asked
    if connection is not None and not _is_failing(key):
        try:
            members = await _grid_fetches.run(
                (key, limit),
                lambda: connection.get_filter_members(
                    _grid_object_types(grid),
                    grid.object_filter,
                    only_hard=grid.only_hard_states,
                    with_services=grid.recognize_services,
                    with_labels=with_labels,
                    limit=limit,
                ),
            )
        except Exception as e:
            _note_failing_grid(map_name, grid.id, key, e)
        else:
            _clear_failing(key)
            # A dead site of a distributed setup drops out without an error, so
            # its last members stay, stale, for as long as it is gone; after the
            # live ones, which a grid past its limit keeps first.
            if dead := set(connection.dead_sites()):
                _asked, last = _grid_members.get(key, ttl=_GRID_STALE_FOR) or (limit, {})
                members = {
                    **members,
                    **{
                        k: _kept(state)
                        for k, state in last.items()
                        if state.site_id in dead and k not in members
                    },
                }
            _grid_members.set(key, (limit, members))
            return members, False, limit
    if (last_fetched := _grid_members.get(key, ttl=_GRID_STALE_FOR)) is not None:
        asked, members = last_fetched
        return members, True, asked
    return None


type _GridQuery = Callable[
    [MapConfig, MapElement, ConnectionBase | None, MonitoringScope], Awaitable[list[ObjectState]]
]


async def _per_grid(
    cfg: MapConfig,
    grids: list[MapElement],
    default: ConnectionBase | None,
    scope: MonitoringScope,
    query: _GridQuery,
) -> list[ObjectState]:
    async def ask(grid: MapElement) -> list[ObjectState]:
        connection = _grid_connection(cfg, grid, default)
        # The only scope to the viewer when the map's own connection is missing.
        if connection is None or scope == UNSCOPED:
            return await query(cfg, grid, connection, scope)
        async with connection.with_monitoring_scope(scope):
            return await query(cfg, grid, connection, scope)

    per_grid = await asyncio.gather(*(ask(grid) for grid in grids))
    return [*states for states in per_grid]


async def grid_states(
    cfg: MapConfig,
    connection: ConnectionBase | None,
    scope: MonitoringScope,
    *,
    with_labels: bool = False,
) -> list[ObjectState]:
    """The states of a static map's grids: each grid's own and its members'."""

    async def query(
        cfg: MapConfig, grid: MapElement, connection: ConnectionBase | None, scope: MonitoringScope
    ) -> list[ObjectState]:
        return await _grid_states(cfg, grid, connection, scope, with_labels=with_labels)

    return await _per_grid(cfg, _grids(cfg), connection, scope, query)


async def _grid_states(
    cfg: MapConfig,
    grid: MapElement,
    connection: ConnectionBase | None,
    scope: MonitoringScope,
    *,
    with_labels: bool = False,
) -> list[ObjectState]:
    """The grid's own state, then its members'.

    The grid leaves out what was pinned out of it. One with more than
    :data:`GRID_MEMBER_LIMIT` members keeps those with a problem first, then by
    name others the connection returned. Its own state is stale when its members
    are unknown.
    """
    pinned = {
        (o.host_name, o.service_description if o.type == "service" else None)
        for o in cfg.objects
        if o.grid_id == grid.id and o.type in ("host", "service") and o.host_name
    }
    key = _grid_key(cfg, grid, scope, with_labels=with_labels)
    # Bounded, so the pins a map gathers do not grow the query without end.
    limit = GRID_MEMBER_LIMIT + min(len(pinned), GRID_MEMBER_LIMIT)
    fetched = await _fetch_grid_members(
        cfg.name, key, grid, connection, limit, with_labels=with_labels
    )
    if fetched is None:
        return [ObjectState(object_id=grid.id, type="grid", state="PENDING", stale=True)]
    members, stale, asked = fetched
    keys = [k for k in members if k not in pinned]
    truncated = len(keys) > GRID_MEMBER_LIMIT
    own = ObjectState(object_id=grid.id, type="grid", state="PENDING", grid_truncated=truncated)
    # Past the limit by its own members, the connection ranked them, problems first;
    # the kept members of a dead site only follow the live ones.
    ranked = sum(not state.kept for state in members.values()) > asked
    if truncated and not ranked:
        # The pins raised the limit the connection was asked for, so it listed
        # the members unranked: cut by the same rule.
        keys.sort(
            key=lambda k: (
                members[k].kept,
                severity_rank(members[k].state) <= 0,
                grid_member_name(k),
            )
        )
    del keys[GRID_MEMBER_LIMIT:]
    if not ranked:
        # By host and service name run together, as the map lays them out.
        keys.sort(key=grid_member_name)
    # Host members come with their services' counts; a member pattern needs
    # them counted again below, without the services it leaves out.
    by_pattern = _grid_object_types(grid) == "host" and bool(_state_exclusion(grid))
    fold = grid.recognize_services and _grid_object_types(grid) == "host" and not by_pattern

    def as_member(state: ObjectState, object_id: str) -> ObjectState:
        update: dict[str, object] = {
            "object_id": object_id,
            "grid_id": grid.id,
            "stale": stale or state.stale,
            "kept": stale or state.kept,
        }
        if fold:
            update["state"] = _combined_state_from_summary(state.state, state.services_summary)
        return state.model_copy(update=update)

    results = {
        (object_id := grid_member_id(grid.id, *k)): as_member(members[k], object_id) for k in keys
    }
    if not by_pattern:
        return [own, *results.values()]
    enriched = False
    if connection is not None and not stale:
        host_members = [
            MapElement(
                id=object_id,
                type="host",
                host_name=state.host_name,
                recognize_services=grid.recognize_services,
                exclude_members=grid.exclude_members,
                exclude_member_states=grid.exclude_member_states,
            )
            for object_id, state in results.items()
        ]
        enriched = await _thin_grid_members(connection, host_members, results)
    shown_key = (key, grid.id, grid.exclude_members, grid.exclude_member_states)
    shown = _shown_grids.get(shown_key, ttl=_GRID_STALE_FOR) or {}

    def with_shown(object_id: str, state: ObjectState) -> ObjectState:
        if state.kept:
            return _kept(shown[object_id]) if object_id in shown else state
        if enriched:
            return state
        # The member was read, only its services were not counted: the excluded
        # ones would count again, so the counts shown last stand in.
        last = shown.get(object_id)
        summary = last.services_summary if last is not None else None
        update: dict[str, object] = {"stale": True, "services_summary": summary}
        if grid.recognize_services and summary is not None:
            update["state"] = _combined_state_from_summary(state.state, summary)
        return state.model_copy(update=update)

    results = {object_id: with_shown(object_id, state) for object_id, state in results.items()}
    if not stale and enriched:
        _shown_grids.set(shown_key, results)
    return [own, *results.values()]


async def _states_for_objects(
    objects: list[MapElement],
    *,
    default_connection: ConnectionBase,
    default_connection_id: str,
    restricted: bool,
    with_labels: bool = False,
) -> dict[str, ObjectState]:
    """Run the batched state fetch once per distinct connection, then merge.

    NagVis maps allow ``backend_id`` per object so a single map can mix
    monitoring sources (two CMK sites, …). We honour the
    same contract: an object's ``connection_id`` overrides the map default.
    Objects sharing a connection are still batched together — only the
    cross-connection split adds round-trips, which run in parallel.
    """
    groups: dict[str, list[MapElement]] = {}
    for obj in objects:
        cid = obj.connection_id or default_connection_id
        groups.setdefault(cid, []).append(obj)

    async def _run(cid: str, group_objs: list[MapElement]) -> dict[str, ObjectState]:
        conn = default_connection if cid == default_connection_id else get_connection(cid)
        if conn is None:
            return {
                obj.id: ObjectState(object_id=obj.id, type=obj.type, state="PENDING", stale=True)
                for obj in group_objs
            }
        return await _get_map_states_batched(
            conn, group_objs, restricted=restricted, with_labels=with_labels
        )

    if len(groups) == 1:
        cid, group_objs = next(iter(groups.items()))
        return await _run(cid, group_objs)

    results = await asyncio.gather(*[_run(cid, objs) for cid, objs in groups.items()])
    merged: dict[str, ObjectState] = {}
    for r in results:
        merged.update(r)
    return merged


@dataclass
class _MapElementBins:
    """Map objects split by the kind of state query each needs."""

    hosts_soft: list[MapElement] = field(default_factory=list)
    hosts_hard: list[MapElement] = field(default_factory=list)
    svcs_soft: list[MapElement] = field(default_factory=list)
    svcs_hard: list[MapElement] = field(default_factory=list)
    others: list[MapElement] = field(default_factory=list)


def _bin_map_elements(objects: list[MapElement]) -> _MapElementBins:
    """Split map objects into per-query-kind bins (hosts vs services vs …).

    Hosts and services are further split by ``only_hard_states`` so each batch
    query carries a uniform ``only_hard`` flag. Graphs and lines join the bin of
    the object whose state they show.
    """
    bins = _MapElementBins()
    for obj in map(_as_state_source, objects):
        if obj.type == "host" and obj.host_name:
            (bins.hosts_hard if obj.only_hard_states else bins.hosts_soft).append(obj)
        elif obj.type == "service" and obj.host_name and obj.service_description:
            (bins.svcs_hard if obj.only_hard_states else bins.svcs_soft).append(obj)
        elif _is_link(obj):
            continue  # see _map_link_states
        elif obj.type == "aggregation":
            continue  # resolved GUI-side, not by the daemon
        elif obj.type == "grid":
            continue  # see grid_states
        else:
            bins.others.append(obj)
    return bins


def _as_state_source(obj: MapElement) -> MapElement:
    """A graph or line as the object whose state it shows."""
    if obj.type not in ("graph", "line"):
        return obj
    bound = obj.line_object_type if obj.type == "line" else None
    if bound is None and not obj.host_name:
        return obj  # decoration, nothing to show the state of
    derived = "service" if obj.service_description else "host"
    update: dict[str, object] = {"type": bound or derived}
    if obj.type == "graph":
        # A graph leaves out no members, as in the editor.
        update |= {"exclude_members": None, "exclude_member_states": None}
    return obj.model_copy(update=update)


async def _resolve_host_states(
    connection: ConnectionBase,
    hosts_soft: list[MapElement],
    hosts_hard: list[MapElement],
    restricted: bool,
    results: dict[str, ObjectState],
    *,
    with_labels: bool,
) -> None:
    """Batch-fetch host states, then enrich with service summaries and
    ``recognize_services`` aggregation. Writes resolved states into *results*."""
    for host_group, only_hard in [(hosts_soft, False), (hosts_hard, True)]:
        if not host_group:
            continue
        batch_ok = True
        try:
            batch = await connection.get_hosts_states(
                [o.host_name for o in host_group if o.host_name is not None],
                only_hard=only_hard,
                with_labels=with_labels,
            )
        except Exception:
            logger.warning(
                "Batch host state query failed (only_hard=%(only_hard)s)",
                {"only_hard": only_hard},
                exc_info=True,
            )
            batch = {}
            batch_ok = False
        for obj in host_group:
            assert obj.host_name is not None
            if batch_ok and obj.host_name not in batch:
                state_value = "NO_PERMISSION" if restricted else "NOT_FOUND"
                results[obj.id] = ObjectState(object_id=obj.id, type="host", state=state_value)
            else:
                raw = batch.get(obj.host_name)
                s = (
                    ObjectState(**{**raw.model_dump(), "object_id": obj.id})
                    if raw is not None
                    else ObjectState(object_id=obj.id, type="host", state="PENDING", stale=True)
                )
                results[obj.id] = s

    await _enrich_host_states(connection, hosts_soft + hosts_hard, results)


async def _enrich_host_states(
    connection: ConnectionBase, host_objs: list[MapElement], results: dict[str, ObjectState]
) -> bool:
    """Add the services summary to resolved host states, and with
    ``recognize_services`` fold it into the state. False if the summary or a
    member pattern's failed."""
    summary_hosts = sorted(
        {
            o.host_name
            for o in host_objs
            if o.host_name is not None
            and results.get(o.id) is not None
            and results[o.id].state not in ("NO_PERMISSION", "NOT_FOUND")
        }
    )

    if not summary_hosts:
        return True
    try:
        summary_batch, (thinned, failed) = await asyncio.gather(
            connection.get_services_summary(summary_hosts),
            _summaries_by_pattern(connection, host_objs, set(summary_hosts)),
        )
    except Exception:
        logger.warning("Services-summary query failed", exc_info=True)
        return False
    _apply_summaries(host_objs, results, summary_batch, thinned, failed)
    return not failed


async def _thin_grid_members(
    connection: ConnectionBase, host_members: list[MapElement], results: dict[str, ObjectState]
) -> bool:
    """Count the host members' services again without those their pattern leaves out.

    The members came with all their services counted, so only the pattern's
    counts are asked for. False if they failed.
    """
    counted = {
        o.host_name: summary
        for o in host_members
        if o.host_name is not None and (summary := results[o.id].services_summary) is not None
    }
    try:
        thinned, failed = await _summaries_by_pattern(connection, host_members, set(counted))
    except Exception:
        logger.warning("Services-summary query failed", exc_info=True)
        return False
    _apply_summaries(host_members, results, counted, thinned, failed)
    return not failed


def _apply_summaries(
    host_objs: list[MapElement],
    results: dict[str, ObjectState],
    summary_batch: Mapping[str, ServicesSummary],
    thinned: Mapping[str, Mapping[str, ServicesSummary]],
    failed: Collection[str],
) -> None:
    """Put the services' counts into the hosts' states, thinned where a pattern asks."""
    for obj in host_objs:
        if obj.host_name is None:
            continue
        existing = results.get(obj.id)
        summary = summary_batch.get(obj.host_name)
        if existing is None or summary is None:
            continue
        pattern = _state_exclusion(obj)
        if pattern in failed:
            # The excluded services would count again; better none at all.
            results[obj.id] = existing.model_copy(update={"stale": True})
            continue
        if pattern is not None and pattern in thinned:
            summary = thinned[pattern].get(obj.host_name, summary)
        update: dict[str, object] = {"services_summary": summary}
        if obj.recognize_services:
            update["state"] = _combined_state_from_summary(existing.state, summary)
        results[obj.id] = existing.model_copy(update=update)


def _state_exclusion(obj: MapElement) -> str | None:
    """The member pattern that keeps members out of the state.

    As in NagVis, a pattern for the state replaces the one for the members.
    """
    return obj.exclude_member_states or obj.exclude_members


async def _summaries_by_pattern(
    connection: ConnectionBase, host_objs: list[MapElement], visible: set[str]
) -> tuple[dict[str, dict[str, ServicesSummary]], set[str]]:
    """Per member pattern, its hosts' service counts without the excluded services.

    One query per pattern, as maps imported from NagVis tend to share one. Also
    returns the patterns whose query failed; a pattern that does not apply to a
    host's services is in neither.
    """
    hosts_by_pattern: dict[str, set[str]] = {}
    for obj in host_objs:
        if (
            obj.host_name is not None
            and obj.host_name in visible
            and (pattern := _state_exclusion(obj))
        ):
            hosts_by_pattern.setdefault(pattern, set()).add(obj.host_name)
    thinned: dict[str, dict[str, ServicesSummary]] = {}
    failed: set[str] = set()

    async def _one(pattern: str, hosts: set[str]) -> None:
        try:
            summaries = await connection.get_hosts_services_summaries(sorted(hosts), pattern)
        except Exception as e:
            if not isinstance(e, QueryRefusedError):
                logger.warning("Filtered services-summary query failed", exc_info=True)
            failed.add(pattern)
            return
        if summaries is not None:
            thinned[pattern] = summaries

    await asyncio.gather(*(_one(p, hosts) for p, hosts in hosts_by_pattern.items()))
    return thinned, failed


async def _resolve_service_states(
    connection: ConnectionBase,
    svcs_soft: list[MapElement],
    svcs_hard: list[MapElement],
    restricted: bool,
    results: dict[str, ObjectState],
    *,
    with_labels: bool,
) -> None:
    """Batch-fetch service states (soft and hard groups) into *results*."""
    for svc_group, only_hard in [(svcs_soft, False), (svcs_hard, True)]:
        if not svc_group:
            continue
        pairs = [
            (o.host_name, o.service_description)
            for o in svc_group
            if o.host_name is not None and o.service_description is not None
        ]
        batch_ok = True
        try:
            svc_batch = await connection.get_services_states(
                pairs, only_hard=only_hard, with_labels=with_labels
            )
        except Exception:
            logger.warning(
                "Batch service state query failed (only_hard=%(only_hard)s)",
                {"only_hard": only_hard},
                exc_info=True,
            )
            svc_batch = {}
            batch_ok = False
        for obj in svc_group:
            assert obj.host_name is not None and obj.service_description is not None
            key = (obj.host_name, obj.service_description)
            if batch_ok and key not in svc_batch:
                state_value = "NO_PERMISSION" if restricted else "NOT_FOUND"
                results[obj.id] = ObjectState(object_id=obj.id, type="service", state=state_value)
            else:
                raw = svc_batch.get(key)
                s = (
                    ObjectState(**{**raw.model_dump(), "object_id": obj.id})
                    if raw is not None
                    else ObjectState(object_id=obj.id, type="service", state="PENDING", stale=True)
                )
                results[obj.id] = s


async def _resolve_individual_states(
    connection: ConnectionBase,
    objects: list[MapElement],
    results: dict[str, ObjectState],
) -> None:
    """Resolve objects that have no batch query one-by-one, in parallel, into
    *results*."""
    individual = [_get_object_state(connection, obj) for obj in objects]
    for state in await asyncio.gather(*individual):
        results[state.object_id] = state


def _is_link(obj: MapElement) -> bool:
    return obj.type == "map" and bool(obj.map_name)


def _link_user(owner: str, auth_user: str | None) -> str:
    # A user restricted in what they see follows a link to the map they see under
    # its name; for everyone else it means what it means to the linking map's owner.
    return owner if auth_user is None else auth_user


@dataclass
class _LinkedMap:
    cfg: MapConfig
    connection: ConnectionBase
    link_user: str
    link_names: list[str]
    # Filled once every map is found: the maps its links reach, and whether the
    # caps left out one of its links.
    edges: list[tuple[str, str]] = field(default_factory=list)
    left_out: bool = False


def _link_names(objects: list[MapElement]) -> list[str]:
    links = (o for o in map(_as_state_source, objects) if _is_link(o))
    return list(dict.fromkeys(o.map_name for o in links if o.map_name))


async def _look_up_links(cache: _LinkCache, as_user: str, names: list[str]) -> None:
    new = [name for name in dict.fromkeys(names) if (as_user, name) not in cache.targets]
    room = max(LINKED_MAPS_MAX - len(cache.targets), 0)
    looked_up, left_out = new[:room], new[room:]
    for map_name in left_out:
        cache.note_limit(map_name)
        cache.capped.add((as_user, map_name))
    found = (
        await map_service.find_link_targets(cache.source, as_user, looked_up)
        if looked_up and cache.source is not None
        else {}
    )
    for map_name in new:
        cache.targets[(as_user, map_name)] = found.get(map_name)


def _target(cache: _LinkCache, as_user: str, name: str) -> tuple[str, str] | None:
    target = cache.targets.get((as_user, name))
    return None if target is None else (target[0], name)


async def _link_graph(
    as_user: str, names: list[str], auth_user: str | None, cache: _LinkCache, root: tuple[str, str]
) -> dict[tuple[str, str], _LinkedMap]:
    """Every map the links reach, once each, by owner and name.

    Found level by level from the configs alone, so a web of links costs one
    lookup per level instead of one per path through it.
    """
    graph: dict[tuple[str, str], _LinkedMap] = {}
    unusable: set[tuple[str, str]] = set()
    level = [(as_user, names)]
    first = True
    while level:
        by_user: dict[str, list[str]] = {}
        for user, link_names in level:
            by_user.setdefault(user, []).extend(link_names)
        for user, link_names in by_user.items():
            await _look_up_links(cache, user, link_names)
        next_level = []
        for user, link_names in level:
            for name in link_names:
                if (target := cache.targets[(user, name)]) is None:
                    continue
                owner, cfg = target
                key = (owner, name)
                # Only a link of the map being fetched may show that map itself.
                if key in graph or key in unusable or (key == root and not first):
                    continue
                if (connection := get_connection(cfg.connection_id)) is None:
                    unusable.add(key)
                    continue
                linked = _LinkedMap(
                    cfg, connection, _link_user(owner, auth_user), _link_names(cfg.objects)
                )
                graph[key] = linked
                next_level.append((linked.link_user, linked.link_names))
        level = next_level
        first = False
    for linked in graph.values():
        for name in linked.link_names:
            if (edge := _target(cache, linked.link_user, name)) is None:
                linked.left_out |= (linked.link_user, name) in cache.capped
            elif edge in graph and edge != root:
                linked.edges.append(edge)
    return graph


@dataclass(frozen=True)
class _MapSummary:
    """What a linked map's own objects add to a link: the worst state the user may
    see, and whether there is a monitored object at all."""

    worst: ObjectState | None
    monitored: bool


def _summary(states: list[ObjectState]) -> _MapSummary:
    monitored = [s for s in states if s.type in _MAP_AGGREGATION_TYPES]
    seen = [s for s in monitored if s.state != "NO_PERMISSION"]
    worst = max(seen, key=lambda s: SEVERITY_RANK.get(s.state, 0)) if seen else None
    return _MapSummary(worst, bool(monitored))


def _log_link_failure(exc: Exception) -> None:
    # A broken linked map shouldn't sink the map linking to it, but the failure
    # is otherwise invisible.
    logger.debug("Nested map-link state aggregation failed: %(error)s", {"error": exc})


@dataclass(frozen=True)
class _RollupSources:
    objects: list[MapElement]
    grids: list[MapElement]


async def _rollup_sources(
    cfg: MapConfig, connection: ConnectionBase, scope: MonitoringScope
) -> _RollupSources:
    """What a link to ``cfg`` asks for that map's own state.

    Radar and presentation maps keep their members in the view, not in
    ``objects``. A radar of all hosts or services counts as the grid that
    matches them, so it shares that grid's roll-up.
    """
    match cfg.view:
        case PresentationView():
            return _RollupSources(await _presentation_objects(cfg.view, connection, scope), [])
        case RadarView(filter="all_hosts" | "all_services" as members, object_filter=matching):
            radar = MapElement(
                id="radar",
                type="grid",
                object_types="host" if members == "all_hosts" else "service",
                object_filter=matching,
            )
            return _RollupSources([], [radar])
        case RadarView(filter="hostgroup" | "servicegroup" as group_type, filter_value=group) if (
            group
        ):
            return _RollupSources([MapElement(id="radar", type=group_type, group_name=group)], [])
        case RadarView():
            return _RollupSources([], [])
        case _:
            objects = [
                o for o in cfg.objects if o.type != "grid" and not _is_link(_as_state_source(o))
            ]
            return _RollupSources(objects, _grids(cfg))


async def _linked_map_summaries(
    graph: dict[tuple[str, str], _LinkedMap], scope: MonitoringScope, *, restricted: bool
) -> dict[tuple[str, str], _MapSummary]:
    """Asks the own objects of all linked maps in one round per connection."""
    keys: dict[str, tuple[str, str]] = {}
    by_connection: dict[str, tuple[ConnectionBase, list[MapElement]]] = {}
    sources = await asyncio.gather(
        *(_rollup_sources(linked.cfg, linked.connection, scope) for linked in graph.values())
    )
    for index, ((key, linked), source) in enumerate(zip(graph.items(), sources, strict=True)):
        _, objects = by_connection.setdefault(linked.cfg.connection_id, (linked.connection, []))
        for obj in source.objects:
            # Object ids are unique within a map only.
            object_id = f"{index}/{obj.id}"
            keys[object_id] = key
            objects.append(obj.model_copy(update={"id": object_id}))

    async def own(
        connection_id: str, connection: ConnectionBase, objects: list[MapElement]
    ) -> dict[str, ObjectState]:
        try:
            return await _states_for_objects(
                objects,
                default_connection=connection,
                default_connection_id=connection_id,
                restricted=restricted,
            )
        except Exception as exc:
            _log_link_failure(exc)
            return {}

    async def rollups(linked: _LinkedMap, grids: list[MapElement]) -> list[ObjectState]:
        try:
            return await _grid_rollups(linked.cfg, grids, linked.connection, scope)
        except Exception as exc:
            _log_link_failure(exc)
            return []

    per_connection, rollups_per_map = await asyncio.gather(
        asyncio.gather(*(own(cid, *asked) for cid, asked in by_connection.items())),
        asyncio.gather(
            *(
                rollups(linked, source.grids)
                for linked, source in zip(graph.values(), sources, strict=True)
            )
        ),
    )
    states: dict[tuple[str, str], list[ObjectState]] = {key: [] for key in graph}
    for asked in per_connection:
        for object_id, state in asked.items():
            states[keys[object_id]].append(state)
    for key, rollup in zip(graph, rollups_per_map, strict=True):
        states[key].extend(rollup)
    return {key: _summary(map_states) for key, map_states in states.items()}


def _link_state(
    graph: dict[tuple[str, str], _LinkedMap],
    summaries: dict[tuple[str, str], _MapSummary],
    start: tuple[str, str],
) -> ObjectState:
    """The worst state of every map reachable from ``start``."""
    reached = {start}
    queue = [start]
    for key in queue:
        for edge in graph[key].edges:
            if edge not in reached:
                reached.add(edge)
                queue.append(edge)
    found = [summaries[key] for key in queue if key in summaries]
    seen = [summary.worst for summary in found if summary.worst is not None]
    left_out = any(graph[key].left_out for key in queue)
    if not seen:
        if any(summary.monitored for summary in found) and not left_out:
            return ObjectState(object_id="", type="map", state="NO_PERMISSION")
        return ObjectState(object_id="", type="map", state="PENDING", stale=left_out)
    worst = max(seen, key=lambda s: SEVERITY_RANK.get(s.state, 0))
    # Only a link the caps left out is a stale map state.
    return ObjectState(
        object_id="",
        type="map",
        state=worst.state,
        stale=worst.state == "PENDING" and left_out,
    )


async def _map_link_states(
    link_objects: list[MapElement],
    scope: MonitoringScope,
    root: tuple[str, str],
    cache: _LinkCache,
    *,
    restricted: bool,
) -> list[ObjectState]:
    """Aggregate each map-link object to the worst state of the maps it reaches.

    A link counts every map reachable from the one it links to, except the map
    being fetched (``root``, by owner and name), so a cycle back to it adds
    nothing.
    """
    if not link_objects:
        return []
    as_user = _link_user(root[0], scope.auth_user)
    graph = await _link_graph(as_user, _link_names(link_objects), scope.auth_user, cache, root)
    summaries = await _linked_map_summaries(graph, scope, restricted=restricted) if graph else {}
    by_target: dict[tuple[str, str], ObjectState] = {}
    states = []
    for obj in link_objects:
        assert obj.map_name is not None
        key = _target(cache, as_user, obj.map_name)
        if key is None or key not in graph:
            left_out = (as_user, obj.map_name) in cache.capped
            states.append(
                ObjectState(object_id=obj.id, type="map", state="PENDING", stale=left_out)
            )
            continue
        if key not in by_target:
            by_target[key] = _link_state(graph, summaries, key)
        states.append(by_target[key].model_copy(update={"object_id": obj.id}))
    return states


async def _grid_rollups(
    cfg: MapConfig, grids: list[MapElement], connection: ConnectionBase, scope: MonitoringScope
) -> list[ObjectState]:
    return await _per_grid(cfg, grids, connection, scope, _grid_rollup)


async def _grid_rollup(
    cfg: MapConfig, grid: MapElement, connection: ConnectionBase | None, scope: MonitoringScope
) -> list[ObjectState]:
    """What a linked map's grid adds to the link's state.

    Asked as a dyngroup, so it counts the members beyond the grid's limit too.
    A dyngroup cannot leave out members by pattern, so with such a pattern the
    members the grid shows count instead.
    """
    object_types = _grid_object_types(grid)
    object_id = grid_member_id(grid.id, "", None)
    failed = [ObjectState(object_id=object_id, type=object_types, state="PENDING", stale=True)]
    if connection is None:
        return failed
    if grid.exclude_members or grid.exclude_member_states:
        own, *shown = await _grid_states(cfg, grid, connection, scope)
        return failed if own.stale else shown
    key = _grid_key(cfg, grid, scope, with_labels=False)
    # Held back like the members' query, so a filter Livestatus refuses is not
    # asked again on every refresh.
    if _is_failing(key):
        return failed
    shared_for = _GRID_SHARED_FOR if grid.object_filter else _MATCH_ALL_SHARED_FOR
    if (state := _grid_rollup_states.get(key, ttl=shared_for)) is None:
        try:
            state = await _dyngroup_state(
                connection,
                object_types,
                grid.object_filter or _MATCH_ALL_FILTER,
                only_hard=grid.only_hard_states,
                with_services=grid.recognize_services,
            )
        except Exception as e:
            _note_failing_grid(cfg.name, grid.id, key, e)
            return failed
        _clear_failing(key)
        _grid_rollup_states.set(key, state)
    # A grid that matches nothing, or only hosts not checked yet, has nothing to
    # report, unlike a dyngroup.
    counted = state.services_summary if object_types == "service" else state.hosts_summary
    if state.state == "PENDING" or counted == ServicesSummary():
        return []
    return [state.model_copy(update={"object_id": object_id, "type": object_types})]


async def _get_map_states_batched(
    connection: ConnectionBase,
    objects: list[MapElement],
    *,
    restricted: bool,
    with_labels: bool,
) -> dict[str, ObjectState]:
    """Fetch states for all map objects using batch queries where supported.

    Objects are binned by kind (:func:`_bin_map_elements`) and each kind is
    resolved by a dedicated helper that writes into the shared ``results`` map.
    The helpers run in sequence because the host helper's output feeds the
    service-summary/recognize-services enrichment.
    """
    bins = _bin_map_elements(objects)
    results: dict[str, ObjectState] = {}

    await _resolve_host_states(
        connection, bins.hosts_soft, bins.hosts_hard, restricted, results, with_labels=with_labels
    )
    await _resolve_service_states(
        connection, bins.svcs_soft, bins.svcs_hard, restricted, results, with_labels=with_labels
    )
    await _resolve_individual_states(connection, bins.others, results)

    return results


async def _get_object_state(connection: ConnectionBase, obj: MapElement) -> ObjectState:
    try:
        if obj.type == "hostgroup" and obj.group_name:
            state = await connection.get_hostgroup_states(
                obj.group_name,
                only_hard=obj.only_hard_states,
                with_services=obj.recognize_services,
                exclude=_state_exclusion(obj),
            )
            state.state = _combined_state_from_summary(state.state, state.services_summary)
        elif obj.type == "servicegroup" and obj.group_name:
            state = await connection.get_servicegroup_states(
                obj.group_name, only_hard=obj.only_hard_states, exclude=_state_exclusion(obj)
            )
        elif obj.type == "dyngroup" and obj.bundle_kind is not None:
            state = await connection.get_hosts_bundle_state(
                obj.bundle_hosts or [],
                only_hard=obj.only_hard_states,
                with_services=obj.recognize_services,
            )
            if obj.recognize_services:
                state.state = _combined_state_from_summary(state.state, state.services_summary)
        elif obj.type == "dyngroup" and obj.object_filter:
            state = await _dyngroup_state(
                connection,
                obj.object_types or "host",
                obj.object_filter,
                only_hard=obj.only_hard_states,
                with_services=obj.recognize_services,
            )
        else:
            state = ObjectState(object_id=obj.id, type=obj.type, state="PENDING")
        state.object_id = obj.id
        return state
    except Exception as exc:
        if not isinstance(exc, QueryRefusedError):
            logger.exception(
                "Error fetching state for object %(object_id)s: %(error)s",
                {"object_id": obj.id, "error": exc},
            )
        return ObjectState(object_id=obj.id, type=obj.type, state="PENDING", stale=True)


async def _dyngroup_state(
    connection: ConnectionBase,
    object_types: str,
    object_filter: str,
    *,
    only_hard: bool,
    with_services: bool,
) -> ObjectState:
    state = await connection.get_dyngroup_state(
        object_types, object_filter, only_hard=only_hard, with_services=with_services
    )
    if object_types == "host" and with_services:
        state.state = _combined_state_from_summary(state.state, state.services_summary)
    return state


async def _resolve_primary_host(connection: ConnectionBase, scope: MonitoringScope) -> str | None:
    """Pick the connection's primary host for auto-host bindings.

    Prefers the Checkmk server's own host (named like the site, else
    ``localhost``) so shipped maps land on the server that always exists on a
    fresh install; falls back to the first host alphabetically. Returns ``None``
    on an empty site (the tiles then stay unbound placeholders).
    """
    key = (connection.connection_id, scope)
    if (cached := _primary_hosts.get(key, ttl=_PRIMARY_HOST_SHARED_FOR)) is not None:
        return cached
    preferred = [name for name in (settings.checkmk_site, "localhost") if name]
    try:
        # Asked by name first: the full host list is only needed on a site
        # without either.
        found = await connection.get_hosts_states(preferred)
        if (primary := next((name for name in preferred if name in found), None)) is None:
            primary = min(await connection.get_all_hosts_states(), default=None)
    except Exception:
        logger.warning("primary-host resolution failed", exc_info=True)
        return None
    if primary is not None:
        _primary_hosts.set(key, primary)
    return primary


async def _get_presentation_states(
    cfg: MapConfig,
    connection: ConnectionBase,
    scope: MonitoringScope,
    *,
    restricted: bool,
) -> MapStates:
    """Resolve live states for the bound data elements of a presentation map.

    Bound elements run through the shared ``_states_for_objects`` pipeline so
    per-connection batching, auth scoping and ``ObjectState`` shaping are reused.
    Results key by element id, so the frontend states store lights up the
    matching element with no extra wiring.
    """
    pv = cfg.view if isinstance(cfg.view, PresentationView) else PresentationView()
    objects = await _presentation_objects(pv, connection, scope)
    state_map = await _states_for_objects(
        objects,
        default_connection=connection,
        default_connection_id=cfg.connection_id,
        restricted=restricted,
        with_labels=_reads_labels(cfg),
    )
    # A host's state does not name it, and only the daemon knows which host an
    # auto-host tile shows.
    for obj in objects:
        if obj.host_name and (state := state_map.get(obj.id)) and state.host_name != obj.host_name:
            state_map[obj.id] = state.model_copy(update={"host_name": obj.host_name})
    states = list(state_map.values())

    connection_ok = await _derive_connection_ok(states, connection)

    return MapStates(
        map_name=cfg.name,
        states=states,
        generated_at=time.time(),
        connection_ok=connection_ok,
        dead_sites=connection.dead_sites(),
        runtime=get_daemon_runtime(),
    )


async def _presentation_objects(
    view: PresentationView, connection: ConnectionBase, scope: MonitoringScope
) -> list[MapElement]:
    """The bound elements of a presentation map as transient ``MapElement``s."""
    bindable = [el for el in view.elements if isinstance(el, DataElement | ShapeElement)]

    # Auto-host tiles (shipped/template maps) bind to the connection's primary
    # host, resolved once here, so they light up on a fresh install without a
    # hard-coded host name. An explicit host/group/aggregation always wins.
    needs_primary = any(
        el.auto_host and not (el.host_name or el.group_name or el.aggregation_id) for el in bindable
    )
    primary_host = await _resolve_primary_host(connection, scope) if needs_primary else None

    def _host_of(el: DataElement | ShapeElement) -> str | None:
        if el.host_name:
            return el.host_name
        if el.auto_host and not (el.group_name or el.aggregation_id):
            return primary_host
        return None

    bound = [el for el in bindable if _host_of(el) or el.group_name or el.aggregation_id]

    def _object_type(el: DataElement | ShapeElement) -> ObjectType:
        # Explicit object_type wins; legacy elements without one keep the
        # original host/service derivation. Mirrors the frontend's ``bindKind``
        # (PresentationBindingForm.vue) — change both together.
        if el.object_type:
            return el.object_type
        if el.aggregation_id:
            return "aggregation"
        return "service" if el.service_description else "host"

    return [
        MapElement(
            id=el.id,
            type=_object_type(el),
            connection_id=el.connection_id,
            host_name=_host_of(el),
            service_description=el.service_description,
            group_name=el.group_name,
            aggregation_id=el.aggregation_id,
            only_hard_states=el.only_hard_states,
        )
        for el in bound
    ]


def _log_radar_failure(map_name: str, object_filter: str | None, error: Exception) -> None:
    _log_failure_once(
        _warned_radars,
        (map_name, object_filter),
        error,
        "Failed to fetch the members of radar map %(map)s",
        {"map": map_name},
    )


async def _get_radar_states(cfg: MapConfig, connection: ConnectionBase) -> MapStates:
    """Fetch states for all dynamically resolved radar map members."""
    rv = cfg.view if isinstance(cfg.view, RadarView) else RadarView()
    with_labels = _reads_labels(cfg)
    states: list[ObjectState] = []
    # An empty radar would read as "nothing matches", not as a failed query.
    failed = False

    if rv.filter == "all_hosts":
        try:
            host_batch = await connection.get_all_hosts_states(
                object_filter=rv.object_filter, with_labels=with_labels
            )
        except Exception as exc:
            _log_radar_failure(cfg.name, rv.object_filter, exc)
            host_batch = {}
            failed = True
        # Operators expect to see the service-state breakdown when clicking a host
        # in the radar drawer — without this the chip row stays empty for radar
        # maps even though the data is one cheap query away.
        if host_batch:
            try:
                summaries = await connection.get_services_summary(list(host_batch.keys()))
            except Exception:
                summaries = {}
        else:
            summaries = {}
        for host, s in host_batch.items():
            s.object_id = host
            if s.services_summary is None and host in summaries:
                s.services_summary = summaries[host]
            states.append(s)
    elif rv.filter == "all_services":
        try:
            svc_batch_all = await connection.get_all_services_states(
                object_filter=rv.object_filter, with_labels=with_labels
            )
        except Exception as exc:
            _log_radar_failure(cfg.name, rv.object_filter, exc)
            svc_batch_all = {}
            failed = True
        for (host, svc), s in svc_batch_all.items():
            member_id = f"{host};{svc}"
            s.object_id = member_id
            states.append(s)
    else:
        members = await connection.get_group_members(rv.filter, rv.filter_value)
        if not members:
            return MapStates(
                map_name=cfg.name,
                states=[],
                generated_at=time.time(),
                connection_ok=True,
                runtime=get_daemon_runtime(),
            )
        host_members = [m for m in members if ";" not in m]
        svc_members: list[tuple[str, str, str]] = []
        for m in members:
            if ";" in m:
                host, svc = m.split(";", 1)
                svc_members.append((m, host, svc))

        if host_members:
            try:
                batch = await connection.get_hosts_states(host_members, with_labels=with_labels)
            except Exception:
                batch = {}
            try:
                summaries = await connection.get_services_summary(host_members)
            except Exception:
                summaries = {}
            for h in host_members:
                s = batch.get(h) or ObjectState(
                    object_id=h, type="host", state="PENDING", stale=True
                )
                s.object_id = h
                if s.services_summary is None and h in summaries:
                    s.services_summary = summaries[h]
                states.append(s)

        if svc_members:
            pairs = [(host, svc) for (_, host, svc) in svc_members]
            try:
                svc_batch = await connection.get_services_states(pairs, with_labels=with_labels)
            except Exception:
                svc_batch = {}
            for member_id, host, svc in svc_members:
                s = svc_batch.get((host, svc)) or ObjectState(
                    object_id=member_id, type="service", state="PENDING", stale=True
                )
                s.object_id = member_id
                states.append(s)

    connection_ok = not failed and await _derive_connection_ok(states, connection)
    return MapStates(
        map_name=cfg.name,
        states=states,
        generated_at=time.time(),
        connection_ok=connection_ok,
        dead_sites=connection.dead_sites(),
        runtime=get_daemon_runtime(),
    )


@contextmanager
def _gc_paused() -> Iterator[None]:
    """Pause cyclic GC for an allocation-heavy synchronous block.

    Building (or sig-walking) a 100k+-node folder tree allocates in one burst,
    which repeatedly triggers full GC passes over the ever-growing, garbage-free
    object graph and roughly doubles the wall time. The wrapped block never
    awaits, so the pause is invisible to the rest of the event loop.
    """
    if not gc.isenabled():
        yield
        return
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def _norm_folder_path(path: str) -> str:
    return path.strip("/")


def _prettify_folder_title(slug: str) -> str:
    """Slug → readable title: '_'/'-' → space, Title-Case."""
    pretty = " ".join(w.capitalize() for w in slug.replace("-", " ").replace("_", " ").split())
    return pretty or "Main"


def _combined_state_from_summary(host_state: str, summary: ServicesSummary | None) -> str:
    """Worst of the host state and its service-summary counts."""
    if summary is None:
        return host_state
    # Branch ladder instead of max()-over-candidates: this runs once per host
    # per tick (100k+ on large sites), where the list + lambda dominated.
    rank = SEVERITY_RANK.get(host_state, 0)
    if summary.critical and rank < SEVERITY_RANK["CRITICAL"]:
        return "CRITICAL"
    if summary.unknown and rank < SEVERITY_RANK["UNKNOWN"]:
        return "UNKNOWN"
    if summary.warning and rank < SEVERITY_RANK["WARNING"]:
        return "WARNING"
    return host_state


async def _get_folder_tree_states(cfg: MapConfig, connection: ConnectionBase) -> MapStates:
    """Resolve + aggregate a SETUP folder-tree map.

    Folders bubble the worst state of everything below them; a (recursively)
    hostless folder gets the synthetic ``EMPTY`` state, which is excluded from a
    parent's worst-state roll-up. ``problems_only`` / ``show_empty_folders``
    prune the tree; ``root_folder`` scopes it to a subtree.
    """
    fv = cfg.view if isinstance(cfg.view, FolderTreeView) else FolderTreeView()
    fetch_ok = True
    try:
        data = await connection.get_folder_tree(
            only_hard=fv.only_hard_states, sites=fv.sites or None
        )
    except Exception:
        logger.exception("Folder-tree fetch failed for map %(map)s", {"map": cfg.name})
        data = FolderTreeData()
        fetch_ok = False

    with _gc_paused():
        root = _build_folder_tree(data, fv)

    return MapStates(
        map_name=cfg.name,
        states=[],
        generated_at=time.time(),
        connection_ok=fetch_ok,
        dead_sites=data.dead_sites,
        folder_tree=root,
        runtime=get_daemon_runtime(),
    )


def _build_folder_tree(data: FolderTreeData, fv: FolderTreeView) -> FolderTreeNode:
    """Assemble + aggregate the folder tree from raw connection data.

    Hot path: runs per SSE tick per subscriber group over every host of the
    connection, so the host loop and ``finalize`` are written allocation- and
    attribute-access-lean (locals bound, one pass per node).
    """
    nodes: dict[str, FolderTreeNode] = {}

    def ensure_folder(
        path: str,
        title: str | None = None,
        folder_id: str = "",
        permitted: bool | None = None,
    ) -> FolderTreeNode:
        # ``permitted`` is None for implicit (ancestor) and host-folder creation,
        # which default to permitted; only the explicit skeleton pass carries the
        # real Checkmk folder permission and may downgrade an existing node.
        path = _norm_folder_path(path)
        node = nodes.get(path)
        if node is None:
            leaf_slug = path.rsplit("/", 1)[-1] if path else ""
            node = FolderTreeNode(
                path=path,
                title=title or _prettify_folder_title(leaf_slug),
                kind="folder",
                state="EMPTY",
                is_empty=True,
                folder_id=folder_id,
                permitted=permitted if permitted is not None else True,
            )
            nodes[path] = node
            if path:
                parent = path.rsplit("/", 1)[0] if "/" in path else ""
                ensure_folder(parent).children.append(node)
        else:
            if title and node.title == _prettify_folder_title(
                path.rsplit("/", 1)[-1] if path else ""
            ):
                node.title = title
            if folder_id and not node.folder_id:
                node.folder_id = folder_id
            if permitted is not None:
                node.permitted = permitted
        return node

    ensure_folder("")
    for f in data.folders:
        ensure_folder(f["path"], f.get("title"), f.get("folder_id", ""), f.get("permitted", False))

    # Hosts live only as tree nodes; the flat ``states`` list is left empty (see
    # the MapStates return). At 100k+ hosts duplicating every host into ``states``
    # doubled the payload for data the tree node already carries.
    # ``folder_cache`` collapses the per-host normalise + ensure_folder lookup —
    # hosts cluster heavily into few folders. Leaf problem/severity counts are
    # set at construction so ``finalize`` never has to revisit the 100k+ leaves.
    sev_get = SEVERITY_RANK.get
    folder_cache: dict[str, tuple[str, list[FolderTreeNode]]] = {}
    for h in data.hosts:
        cached = folder_cache.get(h["folder_path"])
        if cached is None:
            fpath = _norm_folder_path(h["folder_path"])
            cached = folder_cache[h["folder_path"]] = (fpath, ensure_folder(fpath).children)
        fpath, siblings = cached
        host_name = h["host_name"]
        summary = h.get("services_summary")
        combined = _combined_state_from_summary(h["state"], summary)
        is_problem = sev_get(combined, 0) > 0
        siblings.append(
            FolderTreeNode(
                path=f"{fpath}/{host_name}" if fpath else host_name,
                title=host_name,
                kind="host",
                state=combined,
                host_count=1,
                problem_count=1 if is_problem else 0,
                # Only hosts feed the severity breakdown; service leaves never do.
                severity_counts={combined: 1} if is_problem else {},
                output=h.get("output", ""),
                acknowledged=h.get("acknowledged", False),
                in_downtime=h.get("in_downtime", False),
                is_flapping=h.get("is_flapping", False),
                stale=h.get("stale", False),
                last_state_change=h.get("last_state_change"),
                site_id=h.get("site_id"),
                services_summary=summary,
                own_state=h["state"] if combined != h["state"] else None,
            )
        )

    def child_order(c: FolderTreeNode) -> _ChildOrder:
        return (c.kind == "folder", -sev_get(c.state, -1), natural_key(c.title))

    # Service leaves are NOT materialised here. ``show_services`` instead makes
    # hosts expandable on demand: the frontend fetches a single host's services
    # via the folder-host-services endpoint only when the operator drills into
    # that host. Eagerly querying every service (get_all_services_states ignores
    # the folder scope) would push tens of millions of rows on large sites — the
    # map must scale to 4M-host environments.
    def finalize(node: FolderTreeNode) -> None:
        # Leaves carry their counts from construction; folders aggregate all
        # children in a single pass (count sums, severity merge, worst-state).
        host_count = 0
        problem_count = 0
        counts: dict[str, int] = {}
        worst: str | None = None
        worst_rank = 0
        for child in node.children:
            if child.kind == "folder":
                finalize(child)
                if child.is_empty:
                    # Recursively hostless: nothing to add, and the synthetic
                    # EMPTY state must not feed the parent's worst-state.
                    continue
            host_count += child.host_count
            problem_count += child.problem_count
            if child.severity_counts:
                for st, n in child.severity_counts.items():
                    counts[st] = counts.get(st, 0) + n
            rank = sev_get(child.state, 0)
            if worst is None or rank > worst_rank:
                worst, worst_rank = child.state, rank
        node.host_count = host_count
        node.problem_count = problem_count
        node.severity_counts = counts
        if worst is not None:
            node.is_empty = False
            node.state = worst
        else:
            node.is_empty = True
            node.state = "EMPTY"
        # Display order: a folder's own hosts first, then its subfolders — so it
        # is obvious which hosts belong directly to this folder (e.g. Main's
        # hosts sit right under Main, before the subfolders). Within each group
        # worst-severity first (problems float up), then by name as Setup
        # orders it; EMPTY/PENDING sink below healthy via the -1 default.
        node.children.sort(key=child_order)

    # Resolve the display root (stable folder_id first, then path).
    root_path = ""
    if fv.root_folder:
        by_id = next(
            (p for p, n in nodes.items() if n.folder_id and n.folder_id == fv.root_folder), None
        )
        cand = _norm_folder_path(fv.root_folder)
        root_path = by_id if by_id is not None else (cand if cand in nodes else "")
    root = nodes.get(root_path) or nodes[""]
    finalize(root)
    hidden = _hidden_folders(nodes[""]) if data.hide_unreadable else set()
    if root.path in hidden:
        # A root Setup hides reads as one that does not exist.
        root = nodes[""]
        finalize(root)
    if hidden:
        _hoist_hosts_of_hidden_folders(root, hidden, child_order)

    # problems_severity narrows what problems_only keeps: "critical" only
    # retains CRITICAL/DOWN/UNREACHABLE — on typical sites nearly every host
    # carries some WARNING service, making the "any" filter almost a no-op.
    critical_only = fv.problems_severity == "critical"

    def _node_is_problem(node: FolderTreeNode) -> bool:
        if node.kind == "folder":
            if critical_only:
                return any(node.severity_counts.get(s, 0) > 0 for s in CRITICAL_STATES)
            return node.problem_count > 0
        if critical_only:
            return node.state in CRITICAL_STATES
        return node.problem_count > 0

    def prune(node: FolderTreeNode) -> bool:
        """Return True to keep; applies problems_only + show_empty_folders."""
        if node.kind != "folder":
            return (not fv.problems_only) or _node_is_problem(node)
        node.children = [c for c in node.children if prune(c)]
        if fv.problems_only:
            return _node_is_problem(node)
        return fv.show_empty_folders or not node.is_empty

    prune(root)
    return root


def _hidden_folders(tree_root: FolderTreeNode) -> set[str]:
    """The paths of the folders Setup hides when it hides unreadable folders.

    Setup's folder lists show a folder the user may read, one with a shown
    subfolder, and the root folder (``Folder._walk_tree``).
    """
    hidden: set[str] = set()

    def shown(node: FolderTreeNode) -> bool:
        has_shown_subfolder = False
        for child in node.children:
            if child.kind == "folder" and shown(child):
                has_shown_subfolder = True
        if has_shown_subfolder or node.permitted or node is tree_root:
            return True
        hidden.add(node.path)
        return False

    shown(tree_root)
    return hidden


def _hoist_hosts_of_hidden_folders(
    node: FolderTreeNode,
    hidden: set[str],
    child_order: Callable[[FolderTreeNode], _ChildOrder],
) -> None:
    """Drop the hidden folders below ``node``; their hosts move to the nearest
    shown folder, as the user may still see them in monitoring."""
    kept: list[FolderTreeNode] = []
    hoisted: list[FolderTreeNode] = []
    for child in node.children:
        if child.kind != "folder":
            kept.append(child)
        elif child.path in hidden:
            for host in _hosts_below(child):
                host.path = f"{node.path}/{host.title}" if node.path else host.title
                hoisted.append(host)
        else:
            _hoist_hosts_of_hidden_folders(child, hidden, child_order)
            kept.append(child)
    if hoisted:
        kept.extend(hoisted)
        kept.sort(key=child_order)
    node.children = kept


def _hosts_below(folder: FolderTreeNode) -> Iterator[FolderTreeNode]:
    for child in folder.children:
        if child.kind == "folder":
            yield from _hosts_below(child)
        else:
            yield child


# ---------------------------------------------------------------------------
# Flow Map topology snapshots — used by the broadcast loop to
# emit incremental updates instead of re-sending the full topology every tick.
# ---------------------------------------------------------------------------


def drop_map_snapshots[V](snapshot: dict[tuple[str, str | None], V], map_name: str) -> None:
    """Drop every (map, user) entry for ``map_name`` from a snapshot dict.

    The broadcast-loop snapshot dicts are keyed by ``(map_name, auth_user)``;
    forgetting a map means removing all of its per-user entries.
    """
    for key in [k for k in snapshot if k[0] == map_name]:
        snapshot.pop(key, None)


def prune_map_snapshots[V](
    snapshot: dict[tuple[str, str | None], V],
    map_name: str,
    live_groups: Collection[str | None],
) -> None:
    """Drop ``map_name`` entries whose group key is no longer subscribed.

    Subscribers come and go while a map's broadcast loop runs; without this the
    per-group snapshot dicts accumulate dead ``(map, group)`` entries until the
    loop finally exits. Called each tick with the currently-subscribed groups.
    """
    for key in [k for k in snapshot if k[0] == map_name and k[1] not in live_groups]:
        snapshot.pop(key, None)


# (map_name, auth_user) → (host_name → volatile-fields hash)
_topology_snapshots: dict[tuple[str, str | None], dict[str, int]] = {}
# Parallel to _topology_snapshots, hashing only the check-timing fields that
# _hash_topology_node deliberately omits. Lets compute_topology_delta emit a
# slim timing patch for hosts that re-checked but didn't otherwise change.
_topology_timing_snapshots: dict[tuple[str, str | None], dict[str, int]] = {}


def _hash_topology_node_timing(n: TopologyNode) -> int:
    """Hash the check-timing fields excluded from _hash_topology_node.

    Host last/next check + current_attempt, plus each service's last/next check
    (bounded — the topology truncates services to the top-N), so a recheck on the
    host or any of its listed services produces a timing patch.
    """
    services = tuple((sv.name, sv.last_check, sv.next_check) for sv in n.services)
    return hash((n.last_check, n.next_check, n.current_attempt, services))


def _hash_topology_node(n: TopologyNode) -> int:
    """Hash only operationally-significant fields.

    Stable identity/topology fields (name, parents, alias, address) are
    excluded — they're carried in `added` payloads and don't trigger
    `changed` entries on their own.

    Excluded for delta purposes (still travel inside any node that *does*
    get re-sent, just don't trigger a re-send on their own):
    - ``last_check``/``next_check``/``current_attempt`` — tick every
      Checkmk re-check (often ~30 s) regardless of whether anything real
      changed. Including them makes every host flap as ``changed`` and
      defeats the delta.
    - ``output`` (host *and* per-service) — typically embeds live latency
      like ``"OK - 127.0.0.1 rta 0.022ms lost 0%"`` which churns every
      check. Output text is rarely the *operationally* interesting bit;
      state transitions are.
    """
    s = n.services_summary
    summary = (s.ok, s.warning, s.critical, s.unknown, s.pending) if s is not None else ()
    services = tuple((sv.name, sv.state) for sv in n.services)
    return hash(
        (
            n.state,
            n.last_state_change,
            n.acknowledged,
            n.in_downtime,
            n.notifications_enabled,
            n.active_checks_enabled,
            n.services_omitted,
            n.services_truncated_count,
            summary,
            n.unhandled_service_problems,
            services,
        )
    )


def compute_topology_delta(
    map_name: str,
    auth_user: str | None,
    current: list[TopologyNode],
    *,
    force_full: bool = False,
    store: bool = True,
) -> TopologyDelta:
    """Diff `current` against the previous snapshot for (map_name, auth_user).

    Side effect (unless ``store=False``): stores the new snapshot in
    `_topology_snapshots` so the next call returns deltas relative to this one.
    Pass ``store=False`` to build a one-off full for a single joining subscriber
    without disturbing the shared snapshot the rest of the group diffs against.

    ``timing`` carries check-timing-only patches for hosts that re-checked but
    aren't in ``added``/``changed`` (those already ship fresh timing), so the
    Flow Map's next-check / overdue readouts stay live without re-sending whole
    nodes. Empty on a full send (timing rides inside the node payloads).
    """
    key = (map_name, auth_user)
    prev = _topology_snapshots.get(key)
    prev_timing = _topology_timing_snapshots.get(key)
    new_hashes = {n.name: _hash_topology_node(n) for n in current}
    new_timing = {n.name: _hash_topology_node_timing(n) for n in current}

    if force_full or prev is None:
        if store:
            _topology_snapshots[key] = new_hashes
            _topology_timing_snapshots[key] = new_timing
        return TopologyDelta(full=True, generated_at=time.time(), added=current)

    by_name = {n.name: n for n in current}
    added = [n for n in current if n.name not in prev]
    changed = [n for n in current if n.name in prev and new_hashes[n.name] != prev[n.name]]
    removed = [name for name in prev if name not in by_name]

    resent = {n.name for n in added} | {n.name for n in changed}
    timing = [
        TopologyTiming(
            name=n.name,
            last_check=n.last_check,
            next_check=n.next_check,
            current_attempt=n.current_attempt,
            services=[
                ServiceTiming(name=sv.name, last_check=sv.last_check, next_check=sv.next_check)
                for sv in n.services
            ],
        )
        for n in current
        if n.name not in resent
        and (prev_timing is None or new_timing[n.name] != prev_timing.get(n.name))
    ]

    if store:
        _topology_snapshots[key] = new_hashes
        _topology_timing_snapshots[key] = new_timing
    return TopologyDelta(
        full=False,
        generated_at=time.time(),
        added=added,
        changed=changed,
        removed=removed,
        timing=timing,
    )


def drop_topology_snapshot(map_name: str, auth_user: str | None = None) -> None:
    """Forget the snapshot for a map (call when broadcast loop ends or map is deleted).

    With `auth_user=None`, drops snapshots for *all* users of the map.
    """
    if auth_user is not None:
        _topology_snapshots.pop((map_name, auth_user), None)
        _topology_timing_snapshots.pop((map_name, auth_user), None)
        return
    drop_map_snapshots(_topology_snapshots, map_name)
    drop_map_snapshots(_topology_timing_snapshots, map_name)


# ---------------------------------------------------------------------------
# Object-state delta encoding for the broadcast loop. Without this,
# every tick re-sends the full state map (~600 B per object × N objects × M
# clients × every state_refresh_interval). Most checks are unchanged tick to
# tick, so the delta is much smaller in steady state.
# ---------------------------------------------------------------------------

# (map_name, auth_user) → (object_id → volatile-fields hash)
_state_snapshots: dict[tuple[str, str | None], dict[str, int]] = {}
# Separate from _state_snapshots so timing-only ticks ride a slim ObjectTiming
# patch instead of forcing a full-state re-send.
_timing_snapshots: dict[tuple[str, str | None], dict[str, int]] = {}


def _hash_object_timing(s: ObjectState) -> int:
    return hash((s.last_check, s.next_check, s.current_attempt))


def _summary_key(summary: ServicesSummary | None) -> tuple[int, ...]:
    if summary is None:
        return ()
    return (summary.ok, summary.warning, summary.critical, summary.unknown, summary.pending)


def _hash_object_state(s: ObjectState) -> int:
    """Hash only operationally-significant fields.

    Excluded from the change-detection hash (they still ride along inside any
    state that *does* get re-sent, just don't trigger a re-send on their own):
    - ``last_check``/``next_check``/``current_attempt`` — tick every Checkmk
      re-check regardless of whether anything real changed.
    - ``output`` — typically embeds live latency like ``"OK - rta 0.022ms"``
      that fluctuates every check; the operationally interesting bit is the
      state transition, not the text.

    ``perf_data`` *is* included because the frontend appends it to per-object
    metric history on every push — dropping it would freeze the live graphs.
    The member counts are included because they change while the worst state
    stays the same — a second host of a group going down, say. So are the labels,
    which a state carries only where a template shows them.
    """
    # AggregationNode is recursive and not directly tuple-hashable. Pydantic
    # JSON dump is fast (Rust core) and only runs for aggregation objects.
    tree_repr = s.tree.model_dump_json() if s.tree is not None else ""
    return hash(
        (
            s.state,
            s.perf_data,
            s.check_command,
            s.acknowledged,
            s.in_downtime,
            s.stale,
            s.notifications_enabled,
            s.active_checks_enabled,
            s.state_type,
            s.max_attempts,
            s.last_state_change,
            s.site_id,
            s.grid_truncated,
            _summary_key(s.services_summary),
            _summary_key(s.hosts_summary),
            tree_repr,
            tuple(sorted(s.labels.items())) if s.labels else (),
        )
    )


def compute_states_delta(
    map_name: str,
    auth_user: str | None,
    current: list[ObjectState],
    *,
    force_full: bool = False,
) -> tuple[list[ObjectState], list[str], bool, list[ObjectTiming]]:
    """Diff `current` against the previous snapshot for (map, auth_user).

    Returns ``(states_to_send, removed_ids, full, timing)``:
    - ``states_to_send``: full list when ``full=True``; else only added or changed entries
    - ``removed_ids``: object_ids no longer present (only meaningful when ``full=False``)
    - ``full``: ``True`` on first call (no prior snapshot) or when ``force_full=True``
    - ``timing``: slim check-timing patches for objects whose timing changed but
      that aren't in ``states_to_send`` (those already carry fresh timing). Empty
      on a full send, which carries timing inside the state objects.

    Side effect: stores the new state and timing hashes so the next call diffs
    against this.
    """
    key = (map_name, auth_user)
    prev = _state_snapshots.get(key)
    prev_timing = _timing_snapshots.get(key)
    new_hashes = {s.object_id: _hash_object_state(s) for s in current}
    new_timing = {s.object_id: _hash_object_timing(s) for s in current}

    if force_full or prev is None:
        _state_snapshots[key] = new_hashes
        _timing_snapshots[key] = new_timing
        return current, [], True, []

    by_id = {s.object_id: s for s in current}
    to_send = [
        s
        for s in current
        if s.object_id not in prev or new_hashes[s.object_id] != prev[s.object_id]
    ]
    to_send_ids = {s.object_id for s in to_send}
    removed = [oid for oid in prev if oid not in by_id]
    timing = [
        ObjectTiming(
            object_id=s.object_id,
            last_check=s.last_check,
            next_check=s.next_check,
            current_attempt=s.current_attempt,
        )
        for s in current
        if s.object_id not in to_send_ids
        and (prev_timing is None or new_timing[s.object_id] != prev_timing.get(s.object_id))
    ]
    _state_snapshots[key] = new_hashes
    _timing_snapshots[key] = new_timing
    return to_send, removed, False, timing


# path -> (field_sig, child_paths) per (map, auth_user); the diff source for
# folder-tree deltas (only changed nodes travel, not the whole tree each tick).
_folder_tree_snapshots: dict[tuple[str, str | None], dict[str, tuple[int, tuple[str, ...]]]] = {}


def _ft_field_sig(node: FolderTreeNode) -> int:
    # Live fields that, when changed, must reach the client — EXCEPT ``output``
    # (plugin text drifts every re-check; sent along when a node patches anyway).
    ss = node.services_summary
    return hash(
        (
            node.title,  # a WATO folder rename keeps the path but changes the title
            node.site_id,
            node.state,
            node.own_state,
            node.is_empty,
            node.host_count,
            node.problem_count,
            tuple(sorted(node.severity_counts.items())),
            node.acknowledged,
            node.in_downtime,
            node.is_flapping,
            node.stale,
            node.last_state_change,
            None if ss is None else (ss.ok, ss.warning, ss.critical, ss.unknown, ss.pending),
        )
    )


def _ft_patch(node: FolderTreeNode, include_order: bool) -> FolderTreeNodePatch:
    return FolderTreeNodePatch(
        path=node.path,
        title=node.title,
        site_id=node.site_id,
        state=node.state,
        is_empty=node.is_empty,
        host_count=node.host_count,
        problem_count=node.problem_count,
        severity_counts=node.severity_counts,
        output=node.output,
        acknowledged=node.acknowledged,
        in_downtime=node.in_downtime,
        is_flapping=node.is_flapping,
        stale=node.stale,
        last_state_change=node.last_state_change,
        services_summary=node.services_summary,
        own_state=node.own_state,
        children_order=[c.path for c in node.children] if include_order else None,
    )


def compute_folder_tree_delta(
    map_name: str, auth_user: str | None, tree: FolderTreeNode | None
) -> FolderTreeDelta:
    """Diff a folder tree against the last snapshot for (map, auth_user).

    Returns ``full`` (whole tree) on the first tick or any structural change
    (a node added/removed/moved — all change the set of paths); otherwise only
    the nodes whose live fields or child order changed. The host-state delta in
    :func:`compute_states_delta` is blind to the bubbled folder structure, so the
    tree carries its own delta. Side effect: stores the new snapshot.
    """
    key = (map_name, auth_user)
    prev = _folder_tree_snapshots.get(key)
    if tree is None:
        _folder_tree_snapshots.pop(key, None)
        return FolderTreeDelta(full=True, tree=None)

    flat: dict[str, tuple[int, tuple[str, ...]]] = {}
    by_path: dict[str, FolderTreeNode] = {}
    with _gc_paused():
        field_sig = _ft_field_sig
        stack = [tree]
        while stack:
            n = stack.pop()
            children = n.children
            flat[n.path] = (
                field_sig(n),
                tuple([c.path for c in children]) if children else (),
            )
            by_path[n.path] = n
            if children:
                stack.extend(children)

        # Path set changing = a node added/removed/moved (paths are hierarchical,
        # so a move changes the moved node's path too) → can't express as field
        # patches.
        full = prev is None or prev.keys() != flat.keys()
        _folder_tree_snapshots[key] = flat
        if full:
            return FolderTreeDelta(full=True, tree=tree)
        assert prev is not None  # full would be True otherwise

        changed: list[FolderTreeNodePatch] = []
        for path, (fsig, child_paths) in flat.items():
            old_fsig, old_children = prev[path]
            order_changed = old_children != child_paths
            if old_fsig != fsig or order_changed:
                changed.append(_ft_patch(by_path[path], order_changed))
        return FolderTreeDelta(full=False, changed=changed)


def drop_states_snapshot(map_name: str, auth_user: str | None = None) -> None:
    """Forget the snapshot for a map (call when broadcast loop ends or map is deleted).

    With ``auth_user=None``, drops snapshots for *all* users of the map.
    """
    if auth_user is not None:
        _state_snapshots.pop((map_name, auth_user), None)
        _timing_snapshots.pop((map_name, auth_user), None)
        _folder_tree_snapshots.pop((map_name, auth_user), None)
        return
    drop_map_snapshots(_state_snapshots, map_name)
    drop_map_snapshots(_timing_snapshots, map_name)
    drop_map_snapshots(_folder_tree_snapshots, map_name)


def prune_group_snapshots(map_name: str, live_groups: Collection[str | None]) -> None:
    """Drop every per-group delta snapshot for a map whose group left the stream.

    Covers all the broadcast-loop snapshot stores owned by this module (object
    state, timing, folder tree, topology). Called each tick so a long-lived map
    doesn't retain snapshots for groups whose subscribers have all disconnected.
    """
    prune_map_snapshots(_state_snapshots, map_name, live_groups)
    prune_map_snapshots(_timing_snapshots, map_name, live_groups)
    prune_map_snapshots(_folder_tree_snapshots, map_name, live_groups)
    prune_map_snapshots(_topology_snapshots, map_name, live_groups)
    prune_map_snapshots(_topology_timing_snapshots, map_name, live_groups)
