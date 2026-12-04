#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from http import HTTPStatus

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

from .._commands import HostEventArchiver
from .._exceptions import HostNotFoundError
from .._impl import LiveStatusHostActions
from .._models import HostTarget
from ._family import MONITOR_HOSTS_FAMILY


@api_model
class ArchiveEventsHostRef:
    site_id: str = api_field(description="Site ID the host belongs to", example="local")
    name: str = api_field(description="Host name", example="web-server-01")


@api_model
class ArchiveEventsRequestBody:
    hosts: list[ArchiveEventsHostRef] = api_field(
        description="The hosts to archive the open Event Console events of.",
    )


@api_model
class ArchiveEventsResponse:
    archived: int = api_field(description="Number of hosts whose events were archived", example=3)
    unreachable_sites: list[str] = api_field(
        description="The sites that did not answer. The command was not sent for their objects.",
        example=[],
    )


def archive_events(
    api_context: ApiContext, body: ArchiveEventsRequestBody
) -> ArchiveEventsResponse:
    """Archive the open Event Console events of the given hosts."""
    api_context.user.need_permission("general.act")
    api_context.user.need_permission("mkeventd.archive_events_of_hosts")

    return _handle_archive_events(
        LiveStatusHostActions(connection=sites.live()), body, author=api_context.user.ident
    )


@sites_unreachable_as_bad_gateway()
def _handle_archive_events(
    archiver: HostEventArchiver, body: ArchiveEventsRequestBody, *, author: UserId
) -> ArchiveEventsResponse:
    # The selected services of one host name it once.
    targets = list(dict.fromkeys(HostTarget(host.site_id, host.name) for host in body.hosts))
    outcome = CommandOutcome(0)
    if targets:
        try:
            outcome = archiver.archive_events(targets, author=author)
        except HostNotFoundError:
            raise ProblemException(
                status=HTTPStatus.UNPROCESSABLE_ENTITY,
                title="None of the hosts was found",
                detail="None of the hosts is monitored on the site given for it.",
            ) from None
    return ArchiveEventsResponse(
        archived=outcome.count, unreachable_sites=list(outcome.unreachable_sites)
    )


ENDPOINT_ARCHIVE_EVENTS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path="/monitor/hosts/actions/archive_events",
        link_relation="cmk/archive_events",
        method="post",
    ),
    permissions=EndpointPermissions(
        required=permissions.AllPerm(
            [
                permissions.Perm("general.act"),
                permissions.Perm("mkeventd.archive_events_of_hosts"),
                # sites.live() authenticates the user, which checks these permissions.
                permissions.Perm("general.see_all"),
                permissions.OkayToIgnorePerm("bi.see_all"),
                permissions.OkayToIgnorePerm("mkeventd.seeall"),
            ]
        )
    ),
    doc=EndpointDoc(family=MONITOR_HOSTS_FAMILY.name),
    behavior=EndpointBehavior(skip_locking=True, update_config_generation=False),
    versions={APIVersion.INTERNAL: EndpointHandler(handler=archive_events)},
)
