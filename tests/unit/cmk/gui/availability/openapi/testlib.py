#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence

from cmk.livestatus_client.testing import MockLiveStatusConnection

TIME_FROM = "2023-11-14T22:13:20Z"
TIME_UNTIL = "2023-11-15T22:13:20Z"
START = 1700000000
END = START + 86400


def span(
    host_name: str,
    start: int,
    until: int,
    state: int,
    service_description: str = "",
    in_downtime: int = 0,
) -> dict[str, object]:
    """One row of the Livestatus statehist table: a state the object was in from start until"""
    return {
        "host_name": host_name,
        "service_description": service_description,
        "time": start,
        "from": start,
        "until": until,
        "duration": until - start,
        "state": state,
        "host_down": 0,
        "in_downtime": in_downtime,
        "in_host_downtime": 0,
        "in_notification_period": 1,
        "in_service_period": 1,
        "is_flapping": 0,
    }


def expect_statehist(
    live: MockLiveStatusConnection,
    rows: Sequence[dict[str, object]],
    site: str = "NO_SITE",
    queried_sites: Sequence[str] | None = None,
) -> None:
    live.add_table("statehist", list(rows), site=site)
    live.expect_query(["GET statehist"], match_type="loose", sites=queried_sites)
