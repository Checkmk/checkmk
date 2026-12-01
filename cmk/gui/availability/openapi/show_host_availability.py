#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import datetime as dt
from http import HTTPStatus
from typing import Annotated

from annotated_types import Ge
from pydantic import AwareDatetime

from cmk.ccc.site import SiteId
from cmk.gui import sites
from cmk.gui.availability.annotations import load_annotations
from cmk.gui.availability.computation import (
    compute_availability,
    get_host_service_availability_rawdata,
)
from cmk.gui.availability.options import DEFAULT_LOGROW_LIMIT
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
from cmk.gui.openapi.framework.model.common_fields import AnnotatedHostName
from cmk.gui.openapi.restful_objects.constructors import object_href

from ._utils import (
    build_avoptions,
    build_host_filterheader,
    build_only_sites,
    LOG_ROW_LIMIT_DESCRIPTION,
    PERMISSIONS,
    refuse_truncated_history,
    single_entry,
    SITE_ID_DESCRIPTION,
)
from .endpoint_family import HOST_AVAILABILITY_FAMILY
from .models.response_models import HostAvailabilityObject


def show_host_availability_v1(
    api_context: ApiContext,  # noqa: ARG001
    host_name: Annotated[
        AnnotatedHostName,
        PathParam(
            description="The host name.",
            example="my-host",
        ),
    ],
    time_range_from: Annotated[
        dt.datetime,
        AwareDatetime,
        QueryParam(
            description="Start of the time range as an ISO 8601 datetime with timezone.",
            example="2023-11-14T22:13:20+00:00",
        ),
    ],
    time_range_until: Annotated[
        dt.datetime,
        AwareDatetime,
        QueryParam(
            description="End of the time range as an ISO 8601 datetime with timezone.",
            example="2023-11-15T22:13:20+00:00",
        ),
    ],
    site_id: Annotated[
        SiteId | None,
        QueryParam(
            description=SITE_ID_DESCRIPTION,
            example="mysite",
        ),
    ] = None,
    log_row_limit: Annotated[
        Annotated[int, Ge(0)],
        QueryParam(description=LOG_ROW_LIMIT_DESCRIPTION, example="5000"),
    ] = DEFAULT_LOGROW_LIMIT,
) -> HostAvailabilityObject:
    """Show availability data for a single host"""
    user.need_permission("general.see_availability")
    avoptions = build_avoptions(time_range_from, time_range_until, log_row_limit)
    only_sites = build_only_sites(site_id)

    raw_data, exceeded_log_row_limit = get_host_service_availability_rawdata(
        what="host",
        context={},
        filterheaders=build_host_filterheader(host_name),
        only_sites=only_sites,
        av_object=None,
        include_output=False,
        include_long_output=False,
        avoptions=avoptions,
        # This endpoint filters by host/service, not by a visual context
        active_filters=(),
    )
    refuse_truncated_history(exceeded_log_row_limit, log_row_limit)
    av_data = compute_availability("host", raw_data, avoptions, load_annotations())

    return HostAvailabilityObject.from_internal(
        single_entry(
            av_data,
            f"No availability data found for host '{host_name}'.",
            site_id,
            sites.unreachable_sites(only_sites),
        )
    )


ENDPOINT_SHOW_HOST_AVAILABILITY = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=object_href("host_availability", "{host_name}"),
        link_relation="cmk/show",
        method="get",
    ),
    permissions=EndpointPermissions(required=PERMISSIONS),
    doc=EndpointDoc(family=HOST_AVAILABILITY_FAMILY.name),
    versions={
        APIVersion.UNSTABLE: EndpointHandler(
            handler=show_host_availability_v1,
            status_descriptions={HTTPStatus.SERVICE_UNAVAILABLE: "The given site did not answer."},
            additional_status_codes=[HTTPStatus.SERVICE_UNAVAILABLE],
        )
    },
)
