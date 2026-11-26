#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator

import pytest

from tests.testlib.common.utils import wait_until
from tests.testlib.system.site import Site


@pytest.fixture(name="disable_checks")
def fixture_disable_checks(site: Site) -> Iterator[None]:
    site.stop_host_checks()
    site.stop_active_services()
    try:
        yield
    finally:
        site.start_host_checks()
        site.start_active_services()


@pytest.fixture(name="disable_flap_detection")
def fixture_disable_flap_detection(site: Site) -> Iterator[None]:
    site.live.command("DISABLE_FLAP_DETECTION")
    wait_until(
        lambda: site.is_global_flag_disabled("enable_flap_detection"), timeout=60, interval=1
    )
    try:
        yield
    finally:
        site.live.command("ENABLE_FLAP_DETECTION")
        wait_until(
            lambda: site.is_global_flag_enabled("enable_flap_detection"), timeout=60, interval=1
        )


@pytest.fixture(name="fake_sendmail")
def fixture_fake_sendmail(site: Site) -> Iterator[None]:
    """Spool mail locally instead of trying to reach a real mail transmission agent."""
    site.write_file("local/bin/sendmail", '#!/bin/bash\nset -e\necho "sendmail called with: $@"\n')
    try:
        site.run(["chmod", "0775", site.path("local/bin/sendmail").as_posix()])
        yield
    finally:
        site.delete_file("local/bin/sendmail")
