#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from livestatus import SiteId

from cmk.ccc.exceptions import MKGeneralException

from cmk.utils.agent_registration import get_uuid_link_manager
from cmk.utils.hostaddress import HostName
from cmk.utils.log.security_event import log_security_event, SecurityEvent

from cmk.gui.config import active_config
from cmk.gui.http import request
from cmk.gui.log import logger
from cmk.gui.site_config import get_site_config, site_is_local
from cmk.gui.watolib.automation_commands import AutomationCommand
from cmk.gui.watolib.automations import do_remote_automation


def remove_tls_registration(hosts_by_site: Mapping[SiteId, Sequence[HostName]]) -> None:
    for site_id, host_names in hosts_by_site.items():
        if not host_names:
            continue

        if site_is_local(active_config, site_id):
            _remove_tls_registration(host_names)
            continue

        do_remote_automation(
            get_site_config(active_config, site_id),
            "remove-tls-registration",
            [("host_names", json.dumps(host_names))],
        )


class AutomationRemoveTLSRegistration(AutomationCommand[Sequence[HostName]]):
    def command_name(self) -> str:
        return "remove-tls-registration"

    def get_request(self) -> Sequence[HostName]:
        value = json.loads(request.get_ascii_input_mandatory("host_names", "[]"))
        if not isinstance(value, list):
            raise MKGeneralException(f"Not a list of host names: {value}")
        valid_hostnames, invalid_hostnames = [], []
        for hostname in value:
            try:
                valid_hostnames.append(HostName(hostname))
            except ValueError:
                invalid_hostnames.append(hostname)
        if invalid_hostnames:
            logger.warning(
                "remove-tls-registration called with the following invalid host names: %s",
                ", ".join(invalid_hostnames),
            )
        return valid_hostnames

    def execute(self, api_request: Sequence[HostName]) -> None:
        _remove_tls_registration(api_request)


def _remove_tls_registration(host_names: Sequence[HostName]) -> None:
    get_uuid_link_manager().unlink(host_names)


class UUIDAlreadyLinkedError(Exception):
    pass


@dataclass
class LinkedUUIDRefusedEvent(SecurityEvent):
    def __init__(
        self, *, host_name: HostName | None, uuid: UUID, linked_host_name: HostName
    ) -> None:
        super().__init__(
            "registration of a linked UUID refused",
            {
                "host_name": None if host_name is None else str(host_name),
                "uuid": str(uuid),
                "linked_host_name": str(linked_host_name),
            },
            SecurityEvent.Domain.auth,
        )


def link_uuid_of_existing_host(host_name: HostName, uuid: UUID, *, push_configured: bool) -> None:
    """The callers hold the configuration lock of the site, so the check and the link don't race
    with another registration."""
    verify_uuid_is_not_linked(uuid, host_name=host_name)
    get_uuid_link_manager().create_link(host_name, uuid, push_configured=push_configured)


def verify_uuid_is_not_linked(uuid: UUID, *, host_name: HostName | None) -> None:
    if (linked_host_name := get_uuid_link_manager().linked_host_name(uuid)) is not None:
        log_security_event(
            LinkedUUIDRefusedEvent(
                host_name=host_name, uuid=uuid, linked_host_name=linked_host_name
            )
        )
        raise UUIDAlreadyLinkedError(f"The UUID {uuid} is already linked to a host.")
