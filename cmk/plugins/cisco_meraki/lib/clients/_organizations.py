#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import time
from collections.abc import Sequence
from typing import Protocol

from meraki.exceptions import APIError  # type: ignore[import-not-found]

from cmk.plugins.cisco_meraki.lib import log, schema
from cmk.plugins.cisco_meraki.lib.type_defs import TotalPages


class OrganizationsSDK(Protocol):
    def getOrganizations(self) -> Sequence[schema.RawOrganisation]: ...
    def getOrganizationApiRequestsOverviewResponseCodesByInterval(
        self, organizationId: str, total_pages: TotalPages, t0: str, t1: str
    ) -> Sequence[schema.RawApiResponseCodes]: ...
    def getOrganizationDevices(
        self, organizationId: str, total_pages: TotalPages
    ) -> Sequence[schema.RawDevice]: ...
    def getOrganizationDevicesStatuses(
        self, organizationId: str, total_pages: TotalPages
    ) -> Sequence[schema.RawDevicesStatus]: ...
    def getOrganizationDevicesUplinksAddressesByDevice(
        self, organizationId: str, total_pages: TotalPages
    ) -> Sequence[schema.RawDeviceUplinksAddress]: ...
    def getOrganizationLicensesOverview(
        self, organizationId: str
    ) -> schema.RawLicensesOverview: ...
    def getOrganizationNetworks(
        self, organizationId: str, total_pages: TotalPages
    ) -> Sequence[schema.RawNetwork]: ...


class OrganizationsClient:
    def __init__(self, sdk: OrganizationsSDK) -> None:
        self._sdk = sdk

    def get_organizations(self) -> Sequence[schema.RawOrganisation]:
        try:
            return self._sdk.getOrganizations()
        except APIError as e:
            log.LOGGER.debug("Get organisations: %r", e)
            return []

    def get_api_response_codes(self, id: str, /) -> Sequence[schema.RawApiResponseCodes] | None:
        """Return the response code counts per interval, or None if the request failed.

        Without any requests in the window the API returns no intervals. That is reported
        as one interval without counts, so that the organisation is still reported.
        """
        now = time.time()
        t0 = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 120))
        t1 = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        try:
            intervals = self._sdk.getOrganizationApiRequestsOverviewResponseCodesByInterval(
                id, total_pages="all", t0=t0, t1=t1
            )
        except APIError as e:
            log.LOGGER.debug(f"Get API response codes {id}: {e}")
            return None
        return intervals or [schema.RawApiResponseCodes(startTs=t0, endTs=t1, counts=[])]

    def get_devices(self, id: str, /) -> Sequence[schema.RawDevice]:
        try:
            return self._sdk.getOrganizationDevices(id, total_pages="all")
        except APIError as e:
            log.LOGGER.debug("Organisation ID: %r: Get devices: %r", id, e)
            return []

    def get_device_statuses(self, id: str, /) -> Sequence[schema.RawDevicesStatus]:
        try:
            return self._sdk.getOrganizationDevicesStatuses(id, total_pages="all")
        except APIError as e:
            log.LOGGER.debug("Organisation ID: %r: Get device statuses: %r", id, e)
            return []

    def get_device_uplink_addresses(self, id: str, /) -> Sequence[schema.RawDeviceUplinksAddress]:
        try:
            return self._sdk.getOrganizationDevicesUplinksAddressesByDevice(id, total_pages="all")
        except APIError as e:
            log.LOGGER.debug("Organisation ID: %r: Get device uplink addresses: %r", id, e)
            return []

    def get_licenses_overview(self, id: str, name: str, /) -> schema.LicensesOverview | None:
        try:
            raw_overview = self._sdk.getOrganizationLicensesOverview(id)
        except APIError as e:
            log.LOGGER.debug("Organisation ID: %r: Get license overview: %r", id, e)
            return None

        return schema.LicensesOverview(organisation_id=id, organisation_name=name, **raw_overview)

    def get_networks(self, id: str, name: str, /) -> Sequence[schema.Network]:
        try:
            return [
                schema.Network(organizationName=name, **raw_network)
                for raw_network in self._sdk.getOrganizationNetworks(id, total_pages="all")
            ]
        except APIError as e:
            log.LOGGER.debug("Organisation ID: %r: Get networks: %r", id, e)
            return []
