#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import datetime as dt
from collections.abc import Sequence
from http import HTTPStatus

from cmk.ccc.hostaddress import HostName
from cmk.ccc.site import SiteId
from cmk.gui.availability.options import get_default_avoptions
from cmk.gui.availability.type_defs import AVData, AVEntry, AVOptions
from cmk.gui.openapi.utils import ProblemException
from cmk.livestatus_client import lqencode, OnlySites
from cmk.web.utils import permission_verification as permissions

PERMISSIONS = permissions.AllPerm(
    [
        permissions.Perm("general.see_availability"),
        permissions.Undocumented(
            permissions.AnyPerm(
                [
                    permissions.Perm("general.see_all"),
                    permissions.OkayToIgnorePerm("bi.see_all"),
                    permissions.OkayToIgnorePerm("mkeventd.seeall"),
                ]
            )
        ),
    ]
)


LOG_ROW_LIMIT_DESCRIPTION = (
    "The maximum number of state history entries processed per site. A history beyond it is"
    " refused, as its figures would be incomplete. 0 processes the whole history."
)


def build_avoptions(
    time_range_from: dt.datetime, time_range_until: dt.datetime, log_row_limit: int
) -> AVOptions:
    if time_range_from >= time_range_until:
        raise ProblemException(
            title="Invalid time range",
            detail="time_range_from must be before time_range_until.",
            status=HTTPStatus.BAD_REQUEST,
        )
    avoptions = get_default_avoptions(
        range_spec=(time_range_from.timestamp(), time_range_until.timestamp())
    )
    avoptions["logrow_limit"] = log_row_limit
    return avoptions


def refuse_truncated_history(exceeded_log_row_limit: bool, log_row_limit: int) -> None:
    if exceeded_log_row_limit:
        raise ProblemException(
            title="Too much state history",
            detail=(
                f"The time range holds more than {log_row_limit} state history entries on at"
                " least one site. Narrow the time range, select fewer objects, or raise"
                " log_row_limit (0 means no limit)."
            ),
            status=HTTPStatus.BAD_REQUEST,
        )


def build_only_sites(site_id: SiteId | None) -> OnlySites:
    return [site_id] if site_id else None


def build_host_filterheader(host_name: HostName) -> str:
    return f"Filter: host_name = {lqencode(host_name)}\n"


def build_service_filterheader(host_name: HostName, service_name: str) -> str:
    return (
        f"Filter: host_name = {lqencode(host_name)}\n"
        f"Filter: service_description = {lqencode(service_name)}\n"
    )


def single_entry(
    av_data: AVData,
    not_found_detail: str,
    site_id: SiteId | None,
    unreachable_sites: Sequence[SiteId],
) -> AVEntry:
    """The entry of the one object asked for, which a host name on several sites makes ambiguous

    A site that did not answer may hold the same host name, so without a site the answer of the
    other sites is not known to be the one asked for.
    """
    if site_id is not None and site_id in unreachable_sites:
        raise ProblemException(
            title="Site did not answer",
            detail=f"The site {site_id} did not answer. Try again later.",
            status=HTTPStatus.SERVICE_UNAVAILABLE,
        )
    if site_id is None and unreachable_sites:
        raise ProblemException(
            title="Site did not answer",
            detail=(
                f"The site(s) {', '.join(unreachable_sites)} did not answer and may hold the"
                " same host name. Select the site with site_id."
            ),
            status=HTTPStatus.BAD_REQUEST,
        )
    if not av_data:
        raise ProblemException(
            title="Object does not exist",
            detail=not_found_detail,
            status=HTTPStatus.NOT_FOUND,
        )
    if len({entry["site"] for entry in av_data}) > 1:
        raise ProblemException(
            title="Host exists on several sites",
            detail="The host name exists on more than one site. Select the site with site_id.",
            status=HTTPStatus.BAD_REQUEST,
        )
    return av_data[0]


SITE_ID_DESCRIPTION = (
    "Restrict the query to a specific site. Required when the same host name exists on multiple"
    " sites or a site does not answer."
)
