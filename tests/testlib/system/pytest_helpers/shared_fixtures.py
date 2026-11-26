#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Fixtures on the shared `site` that tests of several features use.

A fixture used by one feature only belongs into the conftest of that feature.

Register from a conftest's `pytest_addoption` via
`tests.testlib.pytest_helpers.registration.register_pytest_plugins`.
"""

import logging
from collections import defaultdict
from collections.abc import Iterator
from typing import Final

import pytest
from faker import Faker

from tests.testlib.common.repo import repo_path
from tests.testlib.common.utils2 import is_cleanup_enabled, run
from tests.testlib.system.api_helpers import LOCALHOST_IPV4
from tests.testlib.system.emails import EmailManager
from tests.testlib.system.site import Site, SiteFactory

logger = logging.getLogger(__name__)

# `unique` only dedupes within its own Faker, so the whole session has to share one.
unique_faker = Faker().unique

AGENT_DUMP_DATA: Final = repo_path() / "tests" / "testlib" / "system" / "agent_dump_data"


@pytest.fixture(name="remote_site_wato_disabled")
def fixture_remote_site_wato_disabled(
    site: Site, request: pytest.FixtureRequest, site_factory: SiteFactory
) -> Iterator[Site]:
    """Return a second Checkmk site object for a distributed setup.

    WATO is disabled on the remote site (disable_remote_configuration=True).
    """
    try:
        with site_factory.connected_remote_site("remote", site, request.node.name) as remote_site:
            yield remote_site
    except BaseException as exc:
        exc.add_note("Error in remote site creation / connection! Failing test case run...")
        raise exc


@pytest.fixture(name="agent_dump_hosts", scope="module")
def fixture_agent_dump_hosts(site: Site) -> Iterator[dict[str, list[str]]]:
    """Create hosts which will use data from agent dump.

    Copy the agent dump to the test site, create a rule to read agent-output data from it,
    then add hosts and wait for services update. Create 3 hosts using linux agent dump and one
    host using windows dump. Delete all the created objects at the end of the session.
    """
    python_script_name = "generate_windows_and_linux_dumps.py"
    python_script_path = repo_path() / "tests/scripts" / python_script_name
    test_site_dump_path = site.path("var/check_mk/dumps")
    data_source_dump_path = AGENT_DUMP_DATA
    faker = Faker()

    rule_id: str | None = None
    created_hosts_list: list[str] = []
    try:
        logger.info("Create a folder '%s' for dumps inside test site", test_site_dump_path)
        if not site.is_dir(test_site_dump_path):
            site.makedirs(test_site_dump_path)

        logger.info("Create a rule to read agent-output data from file")
        rule_id = site.openapi.rules.create(
            ruleset_name="datasource_programs",
            value=f"python3 {test_site_dump_path}/{python_script_name} {test_site_dump_path}/<HOST>",
        )

        assert (
            run(
                ["cp", "-f", str(python_script_path), str(test_site_dump_path)],
                sudo=True,
            ).returncode
            == 0
        ), f"Error copying '{python_script_path}' file"

        dump_path_to_host_name_dict: defaultdict[str, list[str]] = defaultdict(list)

        for dump_path in data_source_dump_path.iterdir():
            if "linux" in dump_path.name:  # noqa: SIM108
                hosts_count = 3
            else:
                hosts_count = 1
            for _ in range(hosts_count):
                host_name = faker.unique.hostname()
                logger.info("Copy a dump to the new folder")
                assert (
                    run(
                        ["cp", "-f", str(dump_path), f"{test_site_dump_path}/{host_name}"],
                        sudo=True,
                    ).returncode
                    == 0
                ), f"Error copying '{dump_path}' file"
                dump_path_to_host_name_dict[dump_path.name].append(host_name)

        created_hosts_list = [*sublist for sublist in dump_path_to_host_name_dict.values()]
        hosts_dict = [
            {
                "host_name": host_name,
                "folder": "/",
                "attributes": {
                    "ipaddress": LOCALHOST_IPV4,
                    "tag_agent": "cmk-agent",
                },
            }
            for host_name in created_hosts_list
        ]

        logger.info("Creating hosts...")
        site.openapi.hosts.bulk_create(hosts_dict)

        logger.info("Discovering services and waiting for completion...")
        site.openapi.service_discovery.run_bulk_discovery_and_wait_for_completion(
            created_hosts_list
        )
        site.openapi.changes.activate_and_wait_for_completion()

        logger.info("Schedule the 'Check_MK' service")
        for host_name in created_hosts_list:
            site.reschedule_services(host_name, 3, strict=False)

        yield dump_path_to_host_name_dict
    finally:
        if is_cleanup_enabled():
            logger.info("Clean up: delete the host(s) and the rule")
            site.openapi.hosts.bulk_delete(created_hosts_list, ignore_missing=True)
            if rule_id is not None:
                site.openapi.rules.delete(rule_id)
            site.openapi.changes.activate_and_wait_for_completion()
            site.delete_dir(test_site_dump_path)


@pytest.fixture(name="linux_hosts", scope="module")
def fixture_linux_hosts(agent_dump_hosts: dict[str, list[str]]) -> list[str]:
    """Return the list of linux hosts created using agent dump."""
    return agent_dump_hosts["linux-2.4.0-2024.08.27"]


@pytest.fixture(name="windows_hosts", scope="module")
def fixture_windows_hosts(agent_dump_hosts: dict[str, list[str]]) -> list[str]:
    """Return the list of windows hosts created using agent dump."""
    return agent_dump_hosts["windows-2.3.0p10"]


@pytest.fixture(name="email_manager", scope="session")
def fixture_email_manager() -> Iterator[EmailManager]:
    """Create EmailManager instance.

    EmailManager handles setting up and tearing down Postfix SMTP-server, which is configured
    to redirect emails to a local Maildir. It also provides methods to check and wait for emails.
    """
    with EmailManager() as email_manager:
        yield email_manager
