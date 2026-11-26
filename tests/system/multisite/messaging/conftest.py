#!/usr/bin/env python3
# Copyright (C) 2020 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator

import pytest

from tests.testlib.system.message_broker import enable_rabbitmq_tracing
from tests.testlib.system.site import Site


@pytest.fixture(scope="session")
def message_broker_running(
    site: Site,
    remote_site_1: Site,
    remote_site_2: Site,
) -> Iterator[None]:
    # Note: the message broker can only be started indirectly.
    # It will start once it sees that it'll be needed by the piggyback hub:
    with (
        site.omd_config("PIGGYBACK_HUB", "on"),
        remote_site_1.omd_config("PIGGYBACK_HUB", "on"),
        remote_site_2.omd_config("PIGGYBACK_HUB", "on"),
    ):
        enable_rabbitmq_tracing(site, remote_site_1, remote_site_2)
        yield
