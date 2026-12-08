#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""On-demand object detail/picker queries for the Maps SPA.

These are single-object, on-demand reads (drawer details, editor pickers) — they
do NOT feed the SSE state stream and do not scale with the host count, so they
belong in the GUI rather than the daemon (which owns only the live-state plane).

They run through ``cmk.gui.sites.live()``, which is auth-scoped to the logged-in
user's contact groups automatically — so a user only ever sees objects they are
authorised for (unlike the daemon command path this replaces; see the Maps
backend review #4).

The results are plain frozen dataclasses; :mod:`cmk.maps.rest_api.internal` maps
them onto the wire models its endpoints publish.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from cmk.gui.exceptions import MKUserError
from cmk.gui.i18n import _
from cmk.gui.logged_in import user
from cmk.gui.sites import live, set_limit
from cmk.gui.user_sites import get_configured_site_choices
from cmk.gui.utils.labels import encode_label_for_livestatus, Label
from cmk.gui.watolib.hosts_and_folders import FolderTree
from cmk.livestatus_client import lqencode, quote_dict
from cmk.livestatus_client.expressions import And
from cmk.livestatus_client.queries import Query, ResultRow
from cmk.livestatus_client.tables.hosts import Hosts
from cmk.livestatus_client.tables.services import Services
from cmk.livestatus_client.types import Column
from cmk.maps.shared.filters import (
    excluded_members_filter,
    ExcludedMembers,
    normalize_object_filter,
    OBJECT_FILTER_MAX_BYTES,
    one_of,
    wildcard_pattern,
)
from cmk.maps.shared.geo import resolve_host_coords
from cmk.maps.shared.perfdata import parse_perf_metrics
from cmk.maps.shared.states import HOST_STATE_MAP, SERVICE_STATE_MAP, state_token

_HOST_MEMBER_COLUMNS = [
    Hosts.name,
    Hosts.state,
    Hosts.plugin_output,
    Hosts.acknowledged,
    Hosts.scheduled_downtime_depth,
    Hosts.notifications_enabled,
    Hosts.last_state_change,
    Hosts.has_been_checked,
]
_SVC_MEMBER_COLUMNS = [
    Services.host_name,
    Services.description,
    Services.state,
    Services.plugin_output,
    Services.acknowledged,
    Services.scheduled_downtime_depth,
    Services.notifications_enabled,
    Services.last_state_change,
    Services.has_been_checked,
]


@dataclass(frozen=True, kw_only=True)
class GeoCoordinates:
    lat: float
    lng: float


@dataclass(frozen=True, kw_only=True)
class PerfMetricsSource:
    """An object's raw perfdata plus the labels parsed out of it."""

    perf_data: str
    check_command: str
    metrics: list[str]


@dataclass(frozen=True, kw_only=True)
class Member:
    """One host or service in a group's / dyngroup's member triage list."""

    host: str
    service: str
    state: str
    output: str
    acknowledged: bool
    in_downtime: bool
    notifications_enabled: bool
    last_state_change: float | None


@dataclass(frozen=True, kw_only=True)
class Members:
    """The members of a group up to a limit, and whether more of them matched."""

    members: list[Member]
    truncated: bool


@dataclass(frozen=True, kw_only=True)
class FolderChoice:
    path: str
    title: str


@dataclass(frozen=True, kw_only=True)
class SiteChoice:
    site_id: str
    alias: str


def _first_line(output: object) -> str:
    return str(output or "").split("\n", 1)[0]


def _int(value: object) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _timestamp(value: object) -> float | None:
    """Livestatus emits 0 for "never changed"; the SPA renders that as unknown."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value:
        return float(value)
    return None


# ---------------------------------------------------------------------------
# Host geo coordinates (geo map placement)
# ---------------------------------------------------------------------------


def host_geo(host: str) -> GeoCoordinates | None:
    """Coordinates for a host, from its Maps labels or legacy custom variables.

    Mirrors the daemon's resolution order: the ``maps_lat``/``maps_lng`` host
    labels first, then the legacy ``LAT``/``LONG`` custom variables.
    """
    row = Query(
        [Hosts.labels, Hosts.custom_variable_names, Hosts.custom_variable_values],
        Hosts.name == host,
    ).first(live())
    if row is None:
        return None

    labels = row["labels"] if isinstance(row["labels"], dict) else {}
    names = row["custom_variable_names"]
    values = row["custom_variable_values"]
    custom_vars = {
        str(name): value
        for name, value in zip(
            names if isinstance(names, list) else [],
            values if isinstance(values, list) else [],
            strict=False,
        )
    }
    coords = resolve_host_coords(labels, custom_vars)
    return None if coords is None else GeoCoordinates(lat=coords[0], lng=coords[1])


# ---------------------------------------------------------------------------
# Perfdata source (drawer metric picker)
# ---------------------------------------------------------------------------


def perf_metrics(host: str, service: str | None) -> PerfMetricsSource:
    """The raw perfdata of one object, plus the metric labels parsed out of it."""
    if service:
        row = Query(
            [Services.perf_data, Services.check_command],
            And(Services.host_name == host, Services.description == service),
        ).first(live())
        perf_data = str(row["perf_data"] or "") if row else ""
        check_command = str(row["check_command"] or "") if row else ""
    else:
        row = Query([Hosts.perf_data], Hosts.name == host).first(live())
        perf_data = str(row["perf_data"] or "") if row else ""
        check_command = ""
    return PerfMetricsSource(
        perf_data=perf_data,
        check_command=check_command,
        metrics=[m["label"] for m in parse_perf_metrics(perf_data)],
    )


# ---------------------------------------------------------------------------
# Group / dyngroup member triage lists (drawer)
# ---------------------------------------------------------------------------


def _member_state(row: ResultRow, states: Mapping[int, str]) -> str:
    return state_token(_int(row["state"]), bool(row["has_been_checked"]), states)


def _host_members(rows: Iterable[ResultRow]) -> list[Member]:
    return [
        Member(
            host=str(row["name"]),
            service="",
            state=_member_state(row, HOST_STATE_MAP),
            output=_first_line(row["plugin_output"]),
            acknowledged=bool(row["acknowledged"]),
            in_downtime=_int(row["scheduled_downtime_depth"]) > 0,
            notifications_enabled=bool(row["notifications_enabled"]),
            last_state_change=_timestamp(row["last_state_change"]),
        )
        for row in rows
        if row["name"]
    ]


def _service_members(rows: Iterable[ResultRow]) -> list[Member]:
    return [
        Member(
            host=str(row["host_name"]),
            service=str(row["description"]),
            state=_member_state(row, SERVICE_STATE_MAP),
            output=_first_line(row["plugin_output"]),
            acknowledged=bool(row["acknowledged"]),
            in_downtime=_int(row["scheduled_downtime_depth"]) > 0,
            notifications_enabled=bool(row["notifications_enabled"]),
            last_state_change=_timestamp(row["last_state_change"]),
        )
        for row in rows
        if row["host_name"] and row["description"]
    ]


def _member_rows(query: Query, limit: int) -> list[ResultRow]:
    """The rows of *query*, one more than *limit* if more match."""
    with set_limit(limit):
        return query.fetchall(live())


def _problems_first(query: Query, state: Column, limit: int) -> tuple[list[ResultRow], bool]:
    """Up to *limit* rows of *query*, those in a problem state first, and whether more
    matched.

    Livestatus does not sort, so the problems are asked for first and the rows in
    an OK state fill what is left.
    """
    problems = _member_rows(query.filter(state > 0), limit)
    if len(problems) > limit:
        return problems[:limit], True
    left = limit - len(problems)
    others = _member_rows(query.filter(state == 0), left)
    return problems + others[:left], len(others) > left


def _limited_hosts(query: Query, limit: int) -> Members:
    rows, truncated = _problems_first(query, Hosts.state, limit)
    return Members(members=_host_members(rows), truncated=truncated)


def _limited_services(query: Query, limit: int) -> Members:
    rows, truncated = _problems_first(query, Services.state, limit)
    return Members(members=_service_members(rows), truncated=truncated)


def _exclusion(members: ExcludedMembers, exclude: str | None) -> list[str]:
    lines = "" if exclude is None else excluded_members_filter(members, exclude)
    return [lines] if lines else []


def group_members(group_type: str, group_name: str, *, exclude: str | None, limit: int) -> Members:
    """Per-member state for a host- or service-group (drawer Members tab), up to
    *limit* members, without the members *exclude* leaves out, as the daemon leaves
    them out of its state.
    """
    if group_type == "hostgroup":
        headers = _exclusion("hosts", exclude)
        # ``==`` on a list column is a membership filter (``groups >= <name>``).
        query = Query(_HOST_MEMBER_COLUMNS, Hosts.groups == group_name, extra_headers=headers)
        return _limited_hosts(query, limit)
    if group_type == "servicegroup":
        headers = _exclusion("services", exclude)
        query = Query(_SVC_MEMBER_COLUMNS, Services.groups == group_name, extra_headers=headers)
        return _limited_services(query, limit)
    return Members(members=[], truncated=False)


def _checked_object_filter(value: str) -> str:
    # A dyngroup filter is spliced straight into an LQL query; the shared
    # allowlist (cmk.maps.shared.filters) rejects anything but safe combinator
    # headers so an escaped newline can't smuggle in Stats:/Columns:/GET.
    try:
        return normalize_object_filter(value)
    except ValueError:
        raise MKUserError(
            "object_filter",
            _("object_filter must be one or more 'Filter: …' lines, at most %(max)d bytes.")
            % {"max": OBJECT_FILTER_MAX_BYTES},
        )


def host_members(host_names: Collection[str]) -> list[Member]:
    """Per-member state for the hosts of a geo map bundle (drawer Members tab)."""
    if not host_names:
        return []
    return _host_members(
        Query(_HOST_MEMBER_COLUMNS, extra_headers=[one_of("name", host_names)]).fetchall(live())
    )


def dyngroup_members(object_types: str, object_filter: str, *, limit: int) -> Members:
    """Per-member state for a dyngroup filter (drawer Members tab), up to *limit*
    members.

    The filter is stored — and evaluated by the daemon — as ready-made
    ``Filter:`` lines, so it rides along as an extra header instead of being
    rebuilt as a typed expression. The allowlist above is what makes that safe.
    """
    headers = [_checked_object_filter(object_filter)]
    if object_types == "service":
        return _limited_services(Query(_SVC_MEMBER_COLUMNS, extra_headers=headers), limit)
    return _limited_hosts(Query(_HOST_MEMBER_COLUMNS, extra_headers=headers), limit)


# ---------------------------------------------------------------------------
# Search terms only Livestatus can answer (map search)
# ---------------------------------------------------------------------------

SearchKind = Literal["hostlabel", "servicelabel", "hosttag", "hostgroup", "servicegroup"]

_SERVICE_KINDS: frozenset[SearchKind] = frozenset({"servicelabel", "servicegroup"})


@dataclass(frozen=True, kw_only=True)
class SearchTerm:
    """One term of a map search the SPA cannot match from what the map holds.

    Labels and tags compare as the Checkmk search does: ``key:value`` exactly, a
    tag as ``group:tag`` or by its ID alone. A group name matches by containment,
    regardless of case, ``*`` standing for any characters, as the map search
    matches names."""

    kind: SearchKind
    value: str


@dataclass(frozen=True, kw_only=True)
class SearchMatch:
    """What one term matched among the asked hosts: hosts for a host term,
    ``(host, service)`` pairs for a service term."""

    hosts: list[str]
    services: list[tuple[str, str]]


def _label(value: str) -> Label | None:
    key, sep, label_value = value.partition(":")
    return Label(key, label_value, False) if sep and key and label_value else None


def search_filter(term: SearchTerm) -> str | None:
    """The Livestatus filter line for *term*, or ``None`` if nothing can match it."""
    match term.kind:
        case "hostlabel" | "servicelabel":
            label = _label(term.value)
            return None if label is None else encode_label_for_livestatus("labels", label)
        case "hosttag":
            group, sep, tag = term.value.partition(":")
            if not sep:
                return f"Filter: tag_values >= {lqencode(term.value)}" if term.value else None
            if not (group and tag):
                return None
            return f"Filter: tags = {lqencode(quote_dict(group))} {lqencode(quote_dict(tag))}"
        case "hostgroup" | "servicegroup":
            return f"Filter: groups ~~ {wildcard_pattern(term.value)}" if term.value else None


def search_matches(terms: Sequence[SearchTerm], host_names: Collection[str]) -> list[SearchMatch]:
    """What each of *terms* matches among *host_names*, one entry per term."""
    if not host_names:
        return [SearchMatch(hosts=[], services=[]) for _term in terms]
    hosts = one_of("name", host_names)
    service_hosts = one_of("host_name", host_names)
    return [_search_match(term, hosts, service_hosts) for term in terms]


def _search_match(term: SearchTerm, hosts: str, service_hosts: str) -> SearchMatch:
    line = search_filter(term)
    if line is None:
        return SearchMatch(hosts=[], services=[])
    if term.kind in _SERVICE_KINDS:
        rows = Query(
            [Services.host_name, Services.description], extra_headers=[line, service_hosts]
        ).fetchall(live())
        return SearchMatch(
            hosts=[],
            services=[(str(row["host_name"]), str(row["description"])) for row in rows],
        )
    rows = Query([Hosts.name], extra_headers=[line, hosts]).fetchall(live())
    return SearchMatch(hosts=[str(row["name"]) for row in rows], services=[])


# ---------------------------------------------------------------------------
# Foldertree editor pickers (GUI-native, no Livestatus)
# ---------------------------------------------------------------------------


def folder_choices(tree: FolderTree) -> list[FolderChoice]:
    """Setup folders for the foldertree root-folder picker, as Setup's folder
    choices list them: unreadable folders are hidden only when
    ``wato_hide_folders_without_read_permissions`` is set.
    """
    return [
        FolderChoice(path=str(path), title=str(title)) for path, title in tree.folder_choices(user)
    ]


def site_choices() -> list[SiteChoice]:
    """Monitoring sites for the foldertree site-scope picker (auth-scoped)."""
    return [
        SiteChoice(site_id=str(site_id), alias=str(alias))
        for site_id, alias in get_configured_site_choices()
    ]
