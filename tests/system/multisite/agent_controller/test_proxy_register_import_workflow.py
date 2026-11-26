#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
from pathlib import Path

import pytest

from cmk.ccc.hostaddress import HostName
from tests.testlib.common.utils2 import run
from tests.testlib.system.agent import wait_until_host_has_services, wait_until_host_receives_data
from tests.testlib.system.site import Site

logger = logging.getLogger(__name__)


@pytest.mark.skip_if_faked_artifacts
@pytest.mark.skip_if_not_containerized
def test_proxy_register_import_workflow(
    *,
    site: Site,
    agent_ctl: Path,
) -> None:
    hostname = HostName("proxy-host")
    site.openapi.hosts.create(hostname=hostname, attributes={"ipaddress": "127.0.0.1"})
    site.openapi.changes.activate_and_wait_for_completion()

    try:
        proxy_registration_proc = run(
            [
                agent_ctl.as_posix(),
                "proxy-register",
                "--server",
                site.http_address,
                "--site",
                site.id,
                "--hostname",
                hostname,
                "--user",
                "cmkadmin",
                "--password",
                site.admin_password,
                "--trust-cert",
            ],
            sudo=True,
        )
        run(
            [agent_ctl.as_posix(), "import"],
            sudo=True,
            text=True,
            input_=proxy_registration_proc.stdout,
        )

        logger.info("Waiting for controller to open TCP socket or push data")
        wait_until_host_receives_data(site, hostname)

        site.openapi.service_discovery.run_discovery_and_wait_for_completion(hostname)
        site.openapi.changes.activate_and_wait_for_completion()

        wait_until_host_has_services(
            site,
            hostname,
            timeout=30,
            interval=10,
        )
    finally:
        site.openapi.hosts.delete(hostname=hostname)
        site.openapi.changes.activate_and_wait_for_completion(force_foreign_changes=True)
