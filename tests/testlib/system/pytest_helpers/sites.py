#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The site the system tests run against, and the sessions to talk to it.

One site for all features: a test that needs a site requests `site`. A suite
with special needs (another edition, a site per test) defines its own fixture
of the same name in its conftest, which takes precedence.

Register from a conftest's `pytest_addoption` via `tests.testlib.pytest_helpers.register`.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from tests.testlib.pytest_helpers import faked_artifacts
from tests.testlib.system.edition_setup import edition_setup
from tests.testlib.system.event_console import CMKEventConsole
from tests.testlib.system.pytest_helpers.calls import exit_pytest_on_exceptions
from tests.testlib.system.site import (
    get_site_factory,
    GlobalSettingsUpdate,
    Site,
    SiteFactory,
    tracing_config_from_env,
)
from tests.testlib.system.web_session import CMKWebSession

# The site is called SITE_ID_PREFIX + SITE_NAME, e.g. for the page objects that select it.
SITE_ID_PREFIX: Final = "sys_"
SITE_NAME: Final = "central"


@pytest.fixture(name="site_factory", scope="session")
def fixture_site_factory(pytestconfig: pytest.Config) -> SiteFactory:
    return get_site_factory(
        prefix=SITE_ID_PREFIX,
        ignore_bakery_crashes=faked_artifacts.package_contains_faked_artifacts(pytestconfig),
    )


@pytest.fixture(name="site", scope="session")
def fixture_site(site_factory: SiteFactory, request: pytest.FixtureRequest) -> Iterator[Site]:
    setup = edition_setup(site_factory.edition)
    setup.prepare_host(Path("/"))
    with exit_pytest_on_exceptions(
        exit_msg=f"Failure in site creation using fixture '{__file__}::{request.fixturename}'!"
    ):
        yield from site_factory.get_test_site(
            name=SITE_NAME,
            description=request.node.name,
            auto_restart_httpd=True,
            tracing_config=tracing_config_from_env(os.environ),
            global_settings_updates=[
                GlobalSettingsUpdate(
                    relative_path=Path("etc") / "check_mk" / "multisite.d" / "wato" / "global.mk",
                    update={
                        "log_levels": {
                            "cmk.web": 10,
                            "cmk.web.agent_registration": 10,
                            "cmk.web.background-job": 10,
                        }
                    },
                ),
                GlobalSettingsUpdate(
                    relative_path=Path("etc") / "check_mk" / "conf.d" / "wato" / "global.mk",
                    update={"agent_bakery_logging": 10},
                ),
            ],
            lifecycle_wrapper=setup.site_environment,
        )


@pytest.fixture(name="web", scope="session")
def fixture_web(site: Site) -> CMKWebSession:
    web = CMKWebSession(site)

    if not site.edition.is_cloud_edition():
        web.login()
    site.enforce_non_localized_gui(web)
    return web


@pytest.fixture(name="ec", scope="session")
def fixture_ec(site: Site) -> CMKEventConsole:
    return CMKEventConsole(site)
