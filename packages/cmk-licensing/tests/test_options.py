#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

import pytest

from cmk.ccc.version import Edition
from cmk.licensing.basics.options import get_license_options, LicenseFlag, LicenseOptions


def test_community() -> None:
    assert get_license_options(Path(), Edition.COMMUNITY) == LicenseOptions(
        bakery=LicenseFlag(enabled=False),
        telemetry=LicenseFlag(enabled=False),
        otel_collector=LicenseFlag(enabled=False),
        relay=LicenseFlag(enabled=False),
        aws_extended=LicenseFlag(enabled=False),
        gcp_extended=LicenseFlag(enabled=False),
        azure_extended=LicenseFlag(enabled=False),
        agent_registration=LicenseFlag(enabled=False),
        synthetic_monitoring_dashboard=LicenseFlag(enabled=False),
        real_time_checks=LicenseFlag(enabled=False),
    )


def test_pro() -> None:
    assert get_license_options(Path(), Edition.PRO) == LicenseOptions(
        bakery=LicenseFlag(enabled=True),
        telemetry=LicenseFlag(enabled=False),
        otel_collector=LicenseFlag(enabled=False),
        relay=LicenseFlag(enabled=False),
        aws_extended=LicenseFlag(enabled=False),
        gcp_extended=LicenseFlag(enabled=False),
        azure_extended=LicenseFlag(enabled=False),
        agent_registration=LicenseFlag(enabled=False),
        synthetic_monitoring_dashboard=LicenseFlag(enabled=False),
        real_time_checks=LicenseFlag(enabled=True),
    )


@pytest.mark.parametrize(
    "edition",
    [Edition.ULTIMATE, Edition.ULTIMATEMT],
)
def test_commercial(edition: Edition) -> None:
    assert get_license_options(Path(), edition) == LicenseOptions(
        bakery=LicenseFlag(enabled=True),
        telemetry=LicenseFlag(enabled=True),
        otel_collector=LicenseFlag(enabled=True),
        relay=LicenseFlag(enabled=True),
        aws_extended=LicenseFlag(enabled=True),
        gcp_extended=LicenseFlag(enabled=True),
        azure_extended=LicenseFlag(enabled=True),
        agent_registration=LicenseFlag(enabled=True),
        synthetic_monitoring_dashboard=LicenseFlag(enabled=True),
        real_time_checks=LicenseFlag(enabled=True),
    )


def test_cloud() -> None:
    assert get_license_options(Path(), Edition.CLOUD) == LicenseOptions(
        bakery=LicenseFlag(enabled=True),
        telemetry=LicenseFlag(enabled=True),
        otel_collector=LicenseFlag(enabled=True),
        relay=LicenseFlag(enabled=True),
        aws_extended=LicenseFlag(enabled=True),
        gcp_extended=LicenseFlag(enabled=True),
        azure_extended=LicenseFlag(enabled=True),
        agent_registration=LicenseFlag(enabled=True),
        synthetic_monitoring_dashboard=LicenseFlag(enabled=False),
        real_time_checks=LicenseFlag(enabled=False),
    )


def test_disabled_names_all_but_the_enabled_options() -> None:
    assert get_license_options(Path(), Edition.PRO).disabled() == {
        "agent_registration",
        "aws_extended",
        "azure_extended",
        "gcp_extended",
        "otel_collector",
        "relay",
        "synthetic_monitoring_dashboard",
        "telemetry",
    }
