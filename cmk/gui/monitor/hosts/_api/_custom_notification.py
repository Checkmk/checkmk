#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from http import HTTPStatus
from typing import Annotated

from annotated_types import MinLen

from cmk.ccc.user import UserId
from cmk.gui import sites
from cmk.gui.monitor.command import CommandOutcome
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

from .._commands import HostNotifier
from .._exceptions import HostNotFoundError
from .._impl import LiveStatusHostActions
from .._models import HostTarget
from ._family import MONITOR_HOSTS_FAMILY


@api_model
class CustomNotificationHostRef:
    site_id: str = api_field(description="Site ID the host belongs to", example="local")
    name: str = api_field(description="Host name", example="web-server-01")


@api_model
class CustomNotificationRequestBody:
    hosts: list[CustomNotificationHostRef] = api_field(
        description="The hosts to send a custom notification for.",
    )
    comment: Annotated[str, MinLen(1)] = api_field(
        description="The message the notification carries.",
        example="Testing the notification setup",
    )
    forced: bool = api_field(
        description=(
            "Send regardless of restrictions, e.g. the notification period or disabled "
            "notifications."
        ),
        example=False,
        default=False,
    )
    broadcast: bool = api_field(
        description="Send to all contacts of the hosts.",
        example=False,
        default=False,
    )


@api_model
class CustomNotificationResponse:
    notified: int = api_field(
        description="Number of hosts for which a notification was sent", example=3
    )
    unreachable_sites: list[str] = api_field(
        description="The sites that did not answer. The command was not sent for their objects.",
        example=[],
    )


def send_custom_notification(
    api_context: ApiContext, body: CustomNotificationRequestBody
) -> CustomNotificationResponse:
    """Send a custom notification for the given hosts."""
    api_context.user.need_permission("general.act")
    api_context.user.need_permission("action.customnotification")

    return _handle_custom_notification(
        LiveStatusHostActions(connection=sites.live()),
        body,
        author=api_context.user.ident,
    )


@sites_unreachable_as_bad_gateway()
def _handle_custom_notification(
    notifier: HostNotifier, body: CustomNotificationRequestBody, *, author: UserId
) -> CustomNotificationResponse:
    targets = [HostTarget(site_id=host.site_id, host_name=host.name) for host in body.hosts]
    outcome = CommandOutcome(0)
    if targets:
        try:
            outcome = notifier.send_custom_notification(
                targets,
                author=author,
                comment=body.comment,
                forced=body.forced,
                broadcast=body.broadcast,
            )
        except HostNotFoundError:
            raise ProblemException(
                status=HTTPStatus.UNPROCESSABLE_ENTITY,
                title="None of the hosts was found",
                detail="None of the hosts is monitored on the site given for it.",
            ) from None
    return CustomNotificationResponse(
        notified=outcome.count, unreachable_sites=list(outcome.unreachable_sites)
    )


ENDPOINT_SEND_CUSTOM_NOTIFICATION = VersionedEndpoint(
    metadata=EndpointMetadata(
        path="/monitor/hosts/actions/custom_notification",
        link_relation="cmk/send_custom_notification",
        method="post",
    ),
    permissions=EndpointPermissions(
        required=permissions.AllPerm(
            [
                permissions.Perm("general.act"),
                permissions.Perm("action.customnotification"),
                # sites.live() authenticates the user, which checks these permissions.
                permissions.Perm("general.see_all"),
                permissions.OkayToIgnorePerm("bi.see_all"),
                permissions.OkayToIgnorePerm("mkeventd.seeall"),
            ]
        )
    ),
    doc=EndpointDoc(family=MONITOR_HOSTS_FAMILY.name),
    behavior=EndpointBehavior(skip_locking=True, update_config_generation=False),
    versions={APIVersion.INTERNAL: EndpointHandler(handler=send_custom_notification)},
)
