#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import time
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Annotated

from annotated_types import Ge

from cmk.gui import sites
from cmk.gui.monitor.shared import sites_unreachable_as_bad_gateway
from cmk.gui.openapi.framework import (
    ApiContext,
    APIVersion,
    EndpointBehavior,
    EndpointDoc,
    EndpointHandler,
    EndpointMetadata,
    EndpointPermissions,
    VersionedEndpoint,
)
from cmk.gui.openapi.framework.model import api_field, api_model
from cmk.gui.openapi.utils import ProblemException
from cmk.web.utils import permission_verification as permissions

from .._commands import ServiceRescheduler
from .._exceptions import ServiceNotFoundError
from .._impl import LiveStatusServiceActions
from .._models import ServiceTarget, UnixTimestamp
from ._family import MONITOR_SERVICES_FAMILY


@api_model
class RescheduleServiceRef:
    site_id: str = api_field(description="Site ID the service belongs to", example="local")
    host_name: str = api_field(description="Host the service belongs to", example="web-server-01")
    name: str = api_field(description="Service name", example="CPU load")


@api_model
class RescheduleServicesRequestBody:
    services: list[RescheduleServiceRef] = api_field(
        description="The services whose active checks should be rescheduled.",
    )
    spread_minutes: Annotated[int, Ge(0)] = api_field(
        description=(
            "Spread the rescheduled checks evenly over this many minutes to avoid a load spike on "
            "the monitoring server. Use 0 to reschedule all selected services immediately."
        ),
        example=5,
        default=0,
    )


@api_model
class RescheduleServicesResponse:
    rescheduled: int = api_field(
        description="Number of services for which a check was rescheduled", example=3
    )
    scheduled_at: UnixTimestamp = api_field(
        description=(
            "The time at which the checks were rescheduled. A service has been checked again once "
            "its last check is at or after this time."
        ),
        example=1767225600,
    )
    wait_timeout: float = api_field(
        description=(
            "How many seconds to wait for a rescheduled check to run before giving up on seeing "
            "its result, as configured in the global settings."
        ),
        example=10.0,
    )
    unreachable_sites: list[str] = api_field(
        description="The sites that did not answer. The command was not sent for their objects.",
        example=[],
    )


def reschedule_checks(
    api_context: ApiContext, body: RescheduleServicesRequestBody
) -> RescheduleServicesResponse:
    """Reschedule active checks for the given services."""
    api_context.user.need_permission("general.act")
    api_context.user.need_permission("action.reschedule")

    return _handle_reschedule_checks(
        LiveStatusServiceActions(connection=sites.live()),
        services=body.services,
        spread_minutes=body.spread_minutes,
        wait_timeout=api_context.config.reschedule_timeout,
    )


@sites_unreachable_as_bad_gateway()
def _handle_reschedule_checks(
    service_actions: ServiceRescheduler,
    *,
    services: list[RescheduleServiceRef],
    spread_minutes: int,
    wait_timeout: float,
) -> RescheduleServicesResponse:
    now = time.time()
    if not services:
        return RescheduleServicesResponse(
            rescheduled=0,
            scheduled_at=int(now),
            wait_timeout=wait_timeout,
            unreachable_sites=[],
        )

    targets = [
        ServiceTarget(
            site_id=service.site_id, host_name=service.host_name, description=service.name
        )
        for service in services
    ]
    try:
        outcome = service_actions.reschedule(
            targets, start=datetime.fromtimestamp(now), spread=timedelta(minutes=spread_minutes)
        )
    except ServiceNotFoundError:
        raise ProblemException(
            status=HTTPStatus.UNPROCESSABLE_ENTITY,
            title="None of the services was found",
            detail="None of the services is monitored on the site given for it.",
        ) from None

    return RescheduleServicesResponse(
        rescheduled=outcome.count,
        scheduled_at=int(now),
        wait_timeout=wait_timeout,
        unreachable_sites=list(outcome.unreachable_sites),
    )


ENDPOINT_RESCHEDULE_CHECKS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path="/monitor/services/actions/reschedule",
        link_relation="cmk/run",
        method="post",
    ),
    permissions=EndpointPermissions(
        required=permissions.AllPerm(
            [
                permissions.Perm("general.act"),
                permissions.Perm("action.reschedule"),
                # sites.live() authenticates the user, which checks these permissions.
                permissions.Perm("general.see_all"),
                permissions.OkayToIgnorePerm("bi.see_all"),
                permissions.OkayToIgnorePerm("mkeventd.seeall"),
            ]
        )
    ),
    doc=EndpointDoc(family=MONITOR_SERVICES_FAMILY.name),
    behavior=EndpointBehavior(skip_locking=True, update_config_generation=False),
    versions={APIVersion.INTERNAL: EndpointHandler(handler=reschedule_checks)},
)
