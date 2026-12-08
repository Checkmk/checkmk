#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""On-demand object lookups the Maps SPA's drawer and editor pickers need.

Thin wrappers around :mod:`cmk.maps.gui._object_queries`, which owns the
livestatus/Setup reads (this layer may not talk to livestatus itself).
"""

from typing import Annotated

from cmk.gui.logged_in import user
from cmk.gui.openapi.framework import (
    ApiContext,
    APIVersion,
    EndpointDoc,
    EndpointHandler,
    EndpointMetadata,
    EndpointPermissions,
    PathParam,
    QueryParam,
    VersionedEndpoint,
)
from cmk.gui.openapi.framework.model import ApiOmitted
from cmk.gui.openapi.framework.model.converter import folder_tree_of_request
from cmk.gui.openapi.restful_objects.constructors import (
    collection_href,
    domain_type_action_href,
    object_href,
)
from cmk.maps.gui._object_queries import (
    dyngroup_members,
    folder_choices,
    group_members,
    host_geo,
    host_members,
    Member,
    perf_metrics,
    search_matches,
    SearchTerm,
    site_choices,
)
from cmk.maps.rest_api.internal.endpoint_family import MAPS_INTERNAL_FAMILY
from cmk.maps.rest_api.internal.models.request_models import (
    AnnotatedMemberPattern,
    MapsHostMembersRequest,
    MapsSearchRequest,
)
from cmk.maps.rest_api.internal.models.response_models import (
    MapsFolder,
    MapsFoldersResponse,
    MapsGeoCoordinates,
    MapsHostGeoResponse,
    MapsMember,
    MapsMembersResponse,
    MapsPerfMetricsResponse,
    MapsSearchMatch,
    MapsSearchResponse,
    MapsSearchService,
    MapsSite,
    MapsSitesResponse,
)
from cmk.maps.rest_api.utils import LIVESTATUS_PERMISSIONS, NO_CONFIG_CHANGE
from cmk.maps.shared.map_payload import GRID_MEMBER_LIMIT
from cmk.web.utils import permission_verification as permissions

_LIVESTATUS_LOOKUP_PERMISSIONS = permissions.AllPerm(
    [permissions.Perm("maps.use"), *LIVESTATUS_PERMISSIONS]
)
# The folder list widens to every folder with ``wato.see_all_folders``.
_FOLDER_PERMISSIONS = permissions.AllPerm(
    [permissions.Perm("maps.use"), permissions.Optional(permissions.Perm("wato.see_all_folders"))]
)


def _members_response(members: list[Member], *, truncated: bool) -> MapsMembersResponse:
    return MapsMembersResponse(
        truncated=truncated,
        members=[
            MapsMember(
                host=member.host,
                service=member.service,
                state=member.state,
                output=member.output,
                acknowledged=member.acknowledged,
                in_downtime=member.in_downtime,
                notifications_enabled=member.notifications_enabled,
                last_state_change=member.last_state_change,
            )
            for member in members
        ],
    )


def show_host_geo_v1(
    host_name: Annotated[
        str,
        PathParam(description="The host to resolve coordinates for.", example="heute"),
    ],
) -> MapsHostGeoResponse:
    """Show a host's map coordinates"""
    user.need_permission("maps.use")
    coords = host_geo(host_name)
    return MapsHostGeoResponse(
        geo=None if coords is None else MapsGeoCoordinates(lat=coords.lat, lng=coords.lng)
    )


def show_perf_metrics_v1(
    host_name: Annotated[
        str,
        QueryParam(description="The host the perfdata belongs to.", example="heute"),
    ],
    service_description: Annotated[
        str | None,
        QueryParam(
            description="The service to read perfdata from; omit for host perfdata.",
            example="CPU load",
        ),
    ] = None,
) -> MapsPerfMetricsResponse:
    """Show an object's raw perfdata"""
    user.need_permission("maps.use")
    source = perf_metrics(host_name, service_description)
    return MapsPerfMetricsResponse(
        perf_data=source.perf_data,
        check_command=source.check_command,
        metrics=source.metrics,
    )


def list_group_members_v1(
    group_type: Annotated[
        str,
        QueryParam(description="Either hostgroup or servicegroup.", example="hostgroup"),
    ],
    group_name: Annotated[
        str,
        QueryParam(description="The group to list members of.", example="linux"),
    ],
    exclude_members: Annotated[
        AnnotatedMemberPattern | ApiOmitted,
        QueryParam(
            description="The members to leave out, as the map object's ``exclude_members`` "
            "pattern names them.",
            example="^test-",
        ),
    ] = ApiOmitted(),
) -> MapsMembersResponse:
    """Show a group's members"""
    user.need_permission("maps.use")
    found = group_members(
        group_type,
        group_name,
        exclude=ApiOmitted.to_optional(exclude_members),
        limit=GRID_MEMBER_LIMIT,
    )
    return _members_response(found.members, truncated=found.truncated)


def list_dyngroup_members_v1(
    object_filter: Annotated[
        str,
        QueryParam(
            description="One or more Livestatus ``Filter:`` lines defining the dyngroup.",
            example="Filter: name ~~ web\n",
        ),
    ],
    object_types: Annotated[
        str,
        QueryParam(description="Either host or service.", example="host"),
    ] = "host",
) -> MapsMembersResponse:
    """Show a dyngroup's members"""
    user.need_permission("maps.use")
    found = dyngroup_members(object_types, object_filter, limit=GRID_MEMBER_LIMIT)
    return _members_response(found.members, truncated=found.truncated)


def show_host_members_v1(body: MapsHostMembersRequest) -> MapsMembersResponse:
    """Show the members of a geo map bundle"""
    user.need_permission("maps.use")
    return _members_response(host_members(body.host_names), truncated=False)


def search_v1(body: MapsSearchRequest) -> MapsSearchResponse:
    """Match a map's hosts and services by labels, tags or groups"""
    user.need_permission("maps.use")
    matches = search_matches(
        [SearchTerm(kind=term.kind, value=term.value) for term in body.terms], body.host_names
    )
    return MapsSearchResponse(
        matches=[
            MapsSearchMatch(
                hosts=match.hosts,
                services=[
                    MapsSearchService(host=host, service=service)
                    for host, service in match.services
                ],
            )
            for match in matches
        ]
    )


def list_folders_v1(api_context: ApiContext) -> MapsFoldersResponse:
    """Show the Setup folders"""
    user.need_permission("maps.use")
    return MapsFoldersResponse(
        folders=[
            MapsFolder(path=choice.path, title=choice.title)
            for choice in folder_choices(folder_tree_of_request(api_context))
        ]
    )


def list_sites_v1() -> MapsSitesResponse:
    """Show the monitoring sites"""
    user.need_permission("maps.use")
    return MapsSitesResponse(
        sites=[MapsSite(site_id=choice.site_id, alias=choice.alias) for choice in site_choices()]
    )


ENDPOINT_SHOW_HOST_GEO = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=object_href("maps_host_geo", "{host_name}"),
        link_relation="cmk/show_maps_host_geo",
        method="get",
    ),
    permissions=EndpointPermissions(required=_LIVESTATUS_LOOKUP_PERMISSIONS),
    doc=EndpointDoc(family=MAPS_INTERNAL_FAMILY.name),
    behavior=NO_CONFIG_CHANGE,
    versions={APIVersion.INTERNAL: EndpointHandler(handler=show_host_geo_v1)},
)

ENDPOINT_SHOW_PERF_METRICS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=collection_href("maps_perf_metrics"),
        link_relation="cmk/show_maps_perf_metrics",
        method="get",
    ),
    permissions=EndpointPermissions(required=_LIVESTATUS_LOOKUP_PERMISSIONS),
    doc=EndpointDoc(family=MAPS_INTERNAL_FAMILY.name),
    behavior=NO_CONFIG_CHANGE,
    versions={APIVersion.INTERNAL: EndpointHandler(handler=show_perf_metrics_v1)},
)

# Two collections of the same domain type: the members are the same shape, only
# the way of naming the set differs (a configured group vs. an ad-hoc filter).
ENDPOINT_LIST_GROUP_MEMBERS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=collection_href("maps_member", "group"),
        link_relation="cmk/list_maps_group_members",
        method="get",
    ),
    permissions=EndpointPermissions(required=_LIVESTATUS_LOOKUP_PERMISSIONS),
    doc=EndpointDoc(family=MAPS_INTERNAL_FAMILY.name),
    behavior=NO_CONFIG_CHANGE,
    versions={APIVersion.INTERNAL: EndpointHandler(handler=list_group_members_v1)},
)

ENDPOINT_LIST_DYNGROUP_MEMBERS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=collection_href("maps_member", "dyngroup"),
        link_relation="cmk/list_maps_dyngroup_members",
        method="get",
    ),
    permissions=EndpointPermissions(required=_LIVESTATUS_LOOKUP_PERMISSIONS),
    doc=EndpointDoc(family=MAPS_INTERNAL_FAMILY.name),
    behavior=NO_CONFIG_CHANGE,
    versions={APIVersion.INTERNAL: EndpointHandler(handler=list_dyngroup_members_v1)},
)

# POST on a read: a bundle holds up to a thousand hosts, too many for a query string.
ENDPOINT_SHOW_HOST_MEMBERS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=domain_type_action_href("maps_member", "show-hosts"),
        link_relation="cmk/show_maps_host_members",
        method="post",
    ),
    permissions=EndpointPermissions(required=_LIVESTATUS_LOOKUP_PERMISSIONS),
    doc=EndpointDoc(family=MAPS_INTERNAL_FAMILY.name),
    behavior=NO_CONFIG_CHANGE,
    versions={APIVersion.INTERNAL: EndpointHandler(handler=show_host_members_v1)},
)

# POST on a read: the hosts of a large map do not fit a query string.
ENDPOINT_SEARCH = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=domain_type_action_href("maps_member", "search"),
        link_relation="cmk/search_maps_members",
        method="post",
    ),
    permissions=EndpointPermissions(required=_LIVESTATUS_LOOKUP_PERMISSIONS),
    doc=EndpointDoc(family=MAPS_INTERNAL_FAMILY.name),
    behavior=NO_CONFIG_CHANGE,
    versions={APIVersion.INTERNAL: EndpointHandler(handler=search_v1)},
)

ENDPOINT_LIST_FOLDERS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=collection_href("maps_folder"),
        link_relation="cmk/list_maps_folders",
        method="get",
    ),
    permissions=EndpointPermissions(required=_FOLDER_PERMISSIONS),
    doc=EndpointDoc(family=MAPS_INTERNAL_FAMILY.name),
    behavior=NO_CONFIG_CHANGE,
    versions={APIVersion.INTERNAL: EndpointHandler(handler=list_folders_v1)},
)

ENDPOINT_LIST_SITES = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=collection_href("maps_site"),
        link_relation="cmk/list_maps_sites",
        method="get",
    ),
    permissions=EndpointPermissions(required=permissions.Perm("maps.use")),
    doc=EndpointDoc(family=MAPS_INTERNAL_FAMILY.name),
    behavior=NO_CONFIG_CHANGE,
    versions={APIVersion.INTERNAL: EndpointHandler(handler=list_sites_v1)},
)
