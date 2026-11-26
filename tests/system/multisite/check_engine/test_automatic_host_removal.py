#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from tests.testlib.common.utils import wait_until
from tests.testlib.system.site import Site

logger = logging.getLogger(__name__)


@pytest.mark.skip_if_edition("cloud")
def test_automatic_host_removal(
    site: Site,
    remote_site_1: Site,
) -> None:
    assert not site.openapi.changes.get_pending()

    hostname_central = "auto-remove-central"
    hostname_remote = "auto-remove-remote"

    rule_id: str | None = None
    with disable_core_check_scheduling(site), disable_core_check_scheduling(remote_site_1):
        try:
            site.openapi.hosts.create(
                hostname=hostname_central,
                attributes={
                    "ipaddress": "127.0.0.1",
                    "site": site.id,
                },
            )
            site.openapi.hosts.create(
                hostname=hostname_remote,
                attributes={
                    "ipaddress": "127.0.0.1",
                    "site": remote_site_1.id,
                },
            )

            rule_id = site.openapi.rules.create(
                ruleset_name="automatic_host_removal",
                value=("enabled", {"checkmk_service_crit": 1}),
                conditions={
                    "host_name": {
                        "match_on": [hostname_remote, hostname_central],
                        "operator": "one_of",
                    }
                },
            )

            site.activate_changes_and_wait_for_core_reload(
                allow_foreign_changes=True, reload_core_on_sites=(site, remote_site_1)
            )

            site.send_service_check_result(hostname_central, "Check_MK", 2, "FAKE CRIT")
            remote_site_1.send_service_check_result(hostname_remote, "Check_MK", 2, "FAKE CRIT")

            def _host_removal_done() -> bool:
                hostnames = set(site.openapi.hosts.get_all_names())
                return not hostnames.intersection({hostname_central, hostname_remote})

            logger.info("Waiting for hosts to be removed")
            wait_until(
                _host_removal_done,
                timeout=180,
                interval=20,
            )

            logger.info("Waiting for changes to be activated")
            wait_until(
                lambda: not site.openapi.changes.get_pending(),
                timeout=180,
                interval=20,
            )

        finally:
            if rule_id is not None:
                site.openapi.rules.delete(rule_id=rule_id)
            if hostname_central in site.openapi.hosts.get_all_names():
                site.openapi.hosts.delete(hostname_central)
            if hostname_remote in site.openapi.hosts.get_all_names():
                site.openapi.hosts.delete(hostname_remote)
            site.openapi.changes.activate_and_wait_for_completion(force_foreign_changes=True)


@contextmanager
def disable_core_check_scheduling(site: Site) -> Iterator[None]:
    site.stop_host_checks()
    site.stop_active_services()
    try:
        yield
    finally:
        site.start_host_checks()
        site.start_active_services()
