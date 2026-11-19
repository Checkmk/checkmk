#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Options, site setup and parametrization shared by the update test suites.

The conftests of tests/system/update/ and non-free/nonfree_tests/system/update/
register this module as plugin. pytest loads only one of them per run.
"""

import itertools
import logging
import os
from collections.abc import Generator
from contextlib import contextmanager

import pytest

from tests.system.update.helpers import (
    BaseVersions,
    bulk_discover_and_schedule,
    cleanup_cmk_package,
    create_password,
    create_site,
    DUMPS_DIR,
    inject_rules,
    InteractiveModeDistros,
)
from tests.testlib.common.utils2 import is_cleanup_enabled
from tests.testlib.common.version import (
    CMKEdition,
    edition_from_env,
    TypeCMKEdition,
)
from tests.testlib.system.agent_dumps import get_dump_names, inject_dumps
from tests.testlib.system.pytest_helpers.options import ARG_SITE_ID
from tests.testlib.system.site import Site

logger = logging.getLogger(__name__)


def pytest_sessionstart(session: pytest.Session) -> None:
    if session.config.getoption(ARG_SITE_ID):
        raise pytest.UsageError(f"{ARG_SITE_ID}: update test-runs are not supported!")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--disable-interactive-mode",
        action="store_true",
        default=False,
        help="Disable interactive site creation and update. Use CLI instead.",
    )
    parser.addoption(
        "--latest-base-version",
        action="store_true",
        default=False,
        help="Use the latest base-version only.",
    )
    parser.addoption(
        "--store-lost-services",
        action="store_true",
        default=False,
        help="Store list of lost services in a json reference.",
    )
    parser.addoption(
        "--disable-rules-injection",
        action="store_true",
        default=False,
        help="Disable rules' injection in the test-site.",
    )
    parser.addoption(
        "--target-edition",
        action="store",
        default=None,
        help="Edition for the target test-site; Options: community, pro, ultimate, ultimatemt, cloud.",
    )
    parser.addoption(
        "--skip-uninstall",
        action="store_true",
        default=False,
        help="Do not uninstall the Checkmk package at teardown.",
    )


@contextmanager
def _setup_host(site: Site, hostname: str, ip_address: str) -> Generator[None]:
    try:
        logger.info("Creating new host: %s", hostname)
        site.openapi.hosts.create(
            hostname=hostname, attributes={"ipaddress": ip_address, "tag_agent": "cmk-agent"}
        )
        site.openapi.changes.activate_and_wait_for_completion()

        bulk_discover_and_schedule(site, hostname)
        yield
    finally:
        site.openapi.hosts.delete(hostname=hostname)
        site.openapi.changes.activate_and_wait_for_completion()


@pytest.fixture(name="test_setup", scope="module")
def _setup(
    request: pytest.FixtureRequest,
) -> Generator[tuple[Site, TypeCMKEdition, bool, str]]:
    """Install the test site with the base version."""
    base_package, interactive_mode = request.param
    target_edition_raw = request.config.getoption(name="--target-edition")
    target_edition = (
        CMKEdition.edition_from_text(target_edition_raw)
        if target_edition_raw
        else edition_from_env()
    )
    logger.info("Base edition: %s", base_package.edition.long)
    logger.info("Target edition: %s", target_edition.long)

    if (
        request.config.getoption(name="--latest-base-version")
        and base_package.version != BaseVersions.get_latest_base_package().version
    ):
        pytest.skip("Only latest base-version selected")

    interactive_mode = interactive_mode and not request.config.getoption(
        name="--disable-interactive-mode"
    )
    logger.info("Setting up test-site ...")
    test_site = create_site(base_package)
    try:
        inject_dumps(test_site, DUMPS_DIR, check_dumps_up_to_date=False)
        create_password(test_site)
        disable_rules_injection = request.config.getoption(name="--disable-rules-injection")
        if not edition_from_env().is_cloud_edition() and not disable_rules_injection:
            inject_rules(test_site)

        hostname = get_dump_names(DUMPS_DIR)[0]
        with _setup_host(test_site, hostname=hostname, ip_address="127.0.0.1"):
            yield test_site, target_edition, interactive_mode, hostname
    finally:
        cleanup = is_cleanup_enabled()
        test_site.save_results()
        if cleanup:
            test_site.rm()
        cleanup_cmk_package(test_site, request)


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "test_setup" in metafunc.fixturenames:
        # Generate test parameters for test_setup fixture. This has to be done here to be able to
        # access --cmk-edition command line option
        test_params = [
            pytest.param(
                (base_package, interactive_mode),
                id=(
                    f"base-version={base_package.version.version}"
                    f"|interactive-mode={interactive_mode}"
                ),
            )
            for base_package, interactive_mode in itertools.product(
                BaseVersions.get_base_packages(), [True, False]
            )
            # interactive mode enabled for some specific distros
            if interactive_mode == (os.environ.get("DISTRO") in InteractiveModeDistros.DISTROS)
        ]
        metafunc.parametrize("test_setup", test_params, indirect=True)
