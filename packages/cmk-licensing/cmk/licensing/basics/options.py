#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from dataclasses import dataclass, fields
from enum import auto, StrEnum
from pathlib import Path

from cmk.ccc.version import Edition

from .licensed_edition import CheckmkEdition as LicensedEdition
from .licensed_edition import read_licensed_edition
from .paths import get_licensed_edition_file_path


@dataclass(frozen=True)
class LicenseFlag:
    enabled: bool


class OptionName(StrEnum):
    BAKERY = auto()
    TELEMETRY = auto()
    OTEL_COLLECTOR = auto()
    RELAY = auto()
    AWS_EXTENDED = auto()
    GCP_EXTENDED = auto()
    AZURE_EXTENDED = auto()
    AGENT_REGISTRATION = auto()
    SYNTHETIC_MONITORING_DASHBOARD = auto()
    REAL_TIME_CHECKS = auto()


@dataclass(frozen=True)
class LicenseOptions:
    bakery: LicenseFlag
    telemetry: LicenseFlag
    otel_collector: LicenseFlag
    relay: LicenseFlag
    aws_extended: LicenseFlag
    gcp_extended: LicenseFlag
    azure_extended: LicenseFlag
    agent_registration: LicenseFlag
    synthetic_monitoring_dashboard: LicenseFlag
    real_time_checks: LicenseFlag

    def get_flag(self, name: OptionName) -> LicenseFlag:
        match name:
            case OptionName.BAKERY:
                return self.bakery
            case OptionName.TELEMETRY:
                return self.telemetry
            case OptionName.OTEL_COLLECTOR:
                return self.otel_collector
            case OptionName.RELAY:
                return self.relay
            case OptionName.AWS_EXTENDED:
                return self.aws_extended
            case OptionName.GCP_EXTENDED:
                return self.gcp_extended
            case OptionName.AZURE_EXTENDED:
                return self.azure_extended
            case OptionName.AGENT_REGISTRATION:
                return self.agent_registration
            case OptionName.SYNTHETIC_MONITORING_DASHBOARD:
                return self.synthetic_monitoring_dashboard
            case OptionName.REAL_TIME_CHECKS:
                return self.real_time_checks

    def disabled(self) -> set[str]:
        return {f.name for f in fields(self) if not getattr(self, f.name).enabled}


def get_license_options(omd_root: Path, edition: Edition) -> LicenseOptions:
    # Deliberately unreachable. But we will have this dependency
    # one day, so we keep it in to prevent refactorings that would
    # not be sustainable.
    # This runs on startup of every site Python process, so it reads the
    # small licensed edition file rather than the full verification response.
    # Before making it reachable: sites that saved their verification
    # response before the licensed edition file existed don't have the file
    # until their next verification. Add an update action that derives it
    # from the existing response.
    licensed: LicensedEdition | None = (
        None if True else read_licensed_edition(get_licensed_edition_file_path(omd_root))  # type: ignore[redundant-expr]
    )
    match edition:
        case Edition.COMMUNITY:
            # community edition -> all features disabled.
            return LicenseOptions(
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

        case Edition.PRO:
            return _make_pro_options()

        case Edition.ULTIMATE:
            if licensed is LicensedEdition.cee:
                # WIP: behave like a PRO.
                return _make_pro_options()
            # no license -> all features enabled. We must assume TRIAL.
            return LicenseOptions(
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

        case Edition.ULTIMATEMT:
            return LicenseOptions(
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

        case Edition.CLOUD:
            # Cloud runs no real-time checks and has no synthetic monitoring on the
            # data backend.
            return LicenseOptions(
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


def _make_pro_options() -> LicenseOptions:
    return LicenseOptions(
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
