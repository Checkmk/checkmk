#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator

import pytest

from tests.testlib.system.notifications import (
    create_host,
    create_notification_host,
    NotificationTarget,
)
from tests.testlib.system.pytest_helpers.shared_fixtures import unique_faker
from tests.testlib.system.site import Site


@pytest.fixture(name="configured_host")
def fixture_configured_host(site: Site) -> Iterator[str]:
    """Return the name of a host that exists in the configuration, without any agent data."""
    with create_host(site, unique_faker.hostname()) as host_name:
        yield host_name


@pytest.fixture(name="notification_host")
def fixture_notification_host(site: Site) -> Iterator[NotificationTarget]:
    """Return a host with a service whose state the test controls."""
    with create_notification_host(site, unique_faker.hostname()) as notification_host:
        yield notification_host
