#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.agent_based.v2 import Result, State
from cmk.plugins.aws_v2.agent_based.aws_rds_summary import check_aws_rds_summary_db


def test_rds_db_names_an_unknown_region_by_its_id() -> None:
    section = {
        "database-1 [xx-new-1]": {"DBInstanceStatus": "available", "AvailabilityZone": "xx-new-1a"}
    }

    assert Result(state=State.OK, summary="Availability zone: xx-new-1 (a)") in list(
        check_aws_rds_summary_db("database-1 [xx-new-1]", section)
    )
