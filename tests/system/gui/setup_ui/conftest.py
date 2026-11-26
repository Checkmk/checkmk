#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

from collections.abc import Iterator
from typing import Any

import pytest
from faker import Faker

from tests.testlib.common.utils2 import run
from tests.testlib.system.api_helpers import LOCALHOST_IPV4
from tests.testlib.system.pytest_helpers.options import ARG_SITE_ID
from tests.testlib.system.site import Site, SiteFactory


def _create_bulk_hosts(
    target_site: Site, num_hosts: int, central_site: Site, activate: bool = False
) -> Iterator[list[dict[str, Any]]]:
    """Helper function to create hosts in bulk on the specified site.

    Args:
        target_site: The site the hosts are monitored by. Could be central or remote.
        num_hosts: Number of hosts to create.
        central_site: The central site the hosts are configured on.
        activate: Whether to activate changes after host creation.

    Yields:
        List of the hosts that been created.
    """
    faker = Faker()

    hosts_list = [faker.unique.hostname() for _ in range(num_hosts)]
    entries = [
        {
            "host_name": host,
            "folder": "/",
            "attributes": {
                "ipaddress": LOCALHOST_IPV4,
                "site": target_site.id,
                "tag_agent": "no-agent",
            },
        }
        for host in hosts_list
    ]

    try:
        created_hosts = central_site.openapi.hosts.bulk_create(entries=entries, bake_agent=False)
        if activate:
            central_site.openapi.changes.activate_and_wait_for_completion()

        yield created_hosts
    finally:
        central_site.openapi.hosts.bulk_delete(hosts_list, ignore_missing=True)
        central_site.openapi.changes.activate_and_wait_for_completion()


@pytest.fixture(name="bulk_create_hosts_central_site")
def fixture_bulk_create_hosts_central_site(
    request: pytest.FixtureRequest, site: Site
) -> Iterator[list[dict[str, Any]]]:
    """Create hosts in bulk on the site, parametrized by number."""
    if isinstance(request.param, tuple):
        num_hosts, activate = request.param
    else:
        num_hosts = int(request.param)
        activate = False
    yield from _create_bulk_hosts(site, num_hosts, site, activate)


@pytest.fixture(name="bulk_create_hosts_remote_site")
def fixture_bulk_create_hosts_remote_site(
    request: pytest.FixtureRequest, remote_site_wato_disabled: Site, site: Site
) -> Iterator[list[dict[str, Any]]]:
    """Create hosts in bulk on remote_site, parametrized by number."""
    if isinstance(request.param, tuple):
        num_hosts, activate = request.param
    else:
        num_hosts = int(request.param)
        activate = False
    yield from _create_bulk_hosts(remote_site_wato_disabled, num_hosts, site, activate)


@pytest.fixture(name="bypass_nslookup")
def fixture_bypass_nslookup(site: Site) -> Iterator[None]:
    """Fixture to bypass `nslookup` command in the checkmk site.

    For any reason, `nslookup` does not work properly in CI, so this fixture creates a dummy
    `nslookup` command that always return 0 (OK), so then checkmk will execute `ping` to validate
    the hostname.
    """
    dummy_nslookup = site.path("local/bin/nslookup")

    _input = "\n".join(  # noqa: FLY002
        (
            "#!/bin/bash",
            "",
            "sleep 1",
            "",
            "if [ $2 == 'localhost' ]",
            "then",
            "  exit 0",
            "else",
            "  exit 1",
            "fi",
            "",
        )
    )

    run(["tee", str(dummy_nslookup)], input_=_input, sudo=True)
    run(["chmod", "a+x", str(dummy_nslookup)], sudo=True)

    yield

    run(["rm", str(dummy_nslookup)], sudo=True)


@pytest.fixture(name="remote_site_unconnected", scope="module")
def fixture_remote_site_unconnected(
    site_factory: SiteFactory, pytestconfig: pytest.Config
) -> Iterator[Site]:
    """Return a remote site that is *not* connected to the central site.

    The site connection is meant to be established by the test itself.
    On teardown the distributed-setup files pushed by
    the central site are removed so the remote's local setup is unlocked again.
    Not supported with --site-id: raises NotImplementedError.
    """
    try:
        if pytestconfig.getoption(ARG_SITE_ID):
            raise NotImplementedError(f"{ARG_SITE_ID!r}: distributed setup is not supported!")
        with site_factory.get_test_site_ctx(name="remote2") as remote_site:
            try:
                yield remote_site
            finally:
                for file_to_delete in (
                    "etc/check_mk/multisite.d/wato/sitespecific.mk",
                    "etc/check_mk/conf.d/distributed_wato.mk",
                ):
                    if remote_site.file_exists(file_to_delete):
                        remote_site.delete_file(file_to_delete)
    except BaseException as exc:
        exc.add_note("Error in remote site creation / connection! Failing test case run...")
        raise exc
