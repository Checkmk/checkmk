#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Distributed monitoring: remote sites connected to the central `site`.

A test that needs remote sites requests `remote_site_1` (and `remote_site_2`).
Both build on `distributed_environment`, which is what tells a test apart as a
multisite test (see `selection.system_suite`). A test that needs the
distributed setup but no remote site of its own requests it directly.

Register from a conftest's `pytest_addoption` via
`tests.testlib.pytest_helpers.registration.register_pytest_plugins`.
"""

import logging
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from shutil import which
from typing import Literal

import pytest

from tests.testlib.common.utils2 import is_containerized, run
from tests.testlib.system.edition_setup import edition_setup
from tests.testlib.system.pytest_helpers.cmk_package import add_host_diagnostics
from tests.testlib.system.pytest_helpers.selection import DISTRIBUTED_FIXTURE
from tests.testlib.system.site import Site, SiteFactory

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DistributedEnvironment:
    central: Site


@pytest.fixture(name=DISTRIBUTED_FIXTURE, scope="session")
def fixture_distributed_environment(
    site: Site,
    ensure_cron: None,  # noqa: ARG001  # the remote sites' background jobs need it
) -> DistributedEnvironment:
    return DistributedEnvironment(central=site)


@pytest.fixture(name="remote_site_1", scope="session")
def fixture_remote_site_1(
    distributed_environment: DistributedEnvironment,
    site_factory: SiteFactory,
    request: pytest.FixtureRequest,
) -> Iterator[Site]:
    yield from _make_connected_remote_site(
        "remote", site_factory, distributed_environment.central, request.node.name
    )


@pytest.fixture(name="remote_site_2", scope="session")
def fixture_remote_site_2(
    distributed_environment: DistributedEnvironment,
    site_factory: SiteFactory,
    request: pytest.FixtureRequest,
) -> Iterator[Site]:
    yield from _make_connected_remote_site(
        "remote2", site_factory, distributed_environment.central, request.node.name
    )


def _make_connected_remote_site(
    site_name: Literal["remote", "remote2"],  # just to track what we're doing...
    site_factory: SiteFactory,
    central_site: Site,
    site_description: str,
) -> Iterator[Site]:
    setup = edition_setup(site_factory.edition)
    setup.prepare_host(Path("/"))
    with site_factory.connected_remote_site(
        site_name,
        central_site,
        site_description,
        lifecycle_wrapper=setup.site_environment,
    ) as remote_site:
        yield remote_site


@pytest.fixture(name="ensure_cron", scope="session")
def fixture_ensure_cron() -> None:
    """Run cron for background jobs"""
    if not is_containerized():
        return

    logger.info("Ensure system cron is running")

    # cron  - Ubuntu, Debian, ...
    # crond - RHEL (AlmaLinux)
    cron_cmd = "crond" if Path("/etc/redhat-release").exists() else "cron"

    if not which(cron_cmd):
        raise RuntimeError(f"No cron executable found (tried {cron_cmd})")

    if run(["pgrep", cron_cmd], check=False, capture_output=True).returncode == 0:
        return

    # Start cron daemon. It forks an will keep running in the background
    run([cron_cmd], check=True, sudo=True)


@pytest.hookimpl(tryfirst=True)
def pytest_exception_interact(
    node: pytest.Item | pytest.Collector,
    call: pytest.CallInfo[object],
    report: pytest.CollectReport | pytest.TestReport,
) -> None:
    """With several sites involved, show what all of them were up to when a test failed."""
    if DISTRIBUTED_FIXTURE not in getattr(node, "fixturenames", ()):
        return
    if not (excinfo := call.excinfo):
        return
    add_host_diagnostics(excinfo.value, sudo=is_containerized())
    report.longrepr = node.repr_failure(excinfo)


@pytest.fixture(name="customers", scope="session")
def fixture_customers(distributed_environment: DistributedEnvironment) -> Sequence[str]:
    """Create the customers the ultimatemt tests assign remote sites to.

    They are only created on the central site: a remote site gets its customers from the
    central site with the config sync, like in a real setup.
    """
    central_site = distributed_environment.central
    customer_ids = ("customer1", "customer2")
    # The customers are already there if the site is reused (REUSE=1)
    existing_ids = {customer["id"] for customer in central_site.openapi.customers.get_all()}
    for customer_id in customer_ids:
        if customer_id not in existing_ids:
            central_site.openapi.customers.create(customer_id, name=customer_id)
    return customer_ids


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def _verify_central_livestatus_alive(request: pytest.FixtureRequest) -> Iterator[None]:
    """xfail (with diagnostics) if the central site's livestatus is dead.

    Mitigation for CMK-34867: under back-to-back activations cmc can die
    silently mid-reload, leaving Apache up but livestatus refusing connections.
    Without this guard the symptom only surfaces minutes later as a cascade of
    unrelated test failures (e.g. activate-changes 409 "site offline"), which
    masks the actual point of failure. The probe runs both before and after
    each test so the culprit test (the one whose activation killed the core)
    is the one that is xfailed. We xfail rather than fail because the underlying
    core crash is a known, unresolved defect (CMK-34867); a hard failure only
    adds red-herring CI noise until the fix lands. xfail (not skip) keeps the
    occurrence visible as a tracked known failure tied to the ticket.

    Only for distributed tests, where the activations reach several sites. It
    must not bring a site into existence for any other test.
    """
    if DISTRIBUTED_FIXTURE not in request.fixturenames:
        yield
        return
    environment = request.getfixturevalue(DISTRIBUTED_FIXTURE)
    assert isinstance(environment, DistributedEnvironment)
    _assert_central_livestatus_alive(environment.central, when=f"before {request.node.name}")
    yield
    _assert_central_livestatus_alive(environment.central, when=f"after {request.node.name}")


def _assert_central_livestatus_alive(site: Site, *, when: str) -> None:
    last_error: BaseException | None = None
    for _ in range(3):
        try:
            site.live.query_value("GET status\nColumns: program_start\n")
            return
        except Exception as exc:
            last_error = exc
            time.sleep(1)
    diagnostics = _collect_central_diagnostics(site)
    pytest.xfail(
        f"Central site livestatus is unreachable {when} (see CMK-34867).\n"
        f"Last error: {last_error!r}\n\n{diagnostics}"
    )


def _collect_central_diagnostics(site: Site) -> str:
    parts: list[str] = []
    try:
        omd_status = site.omd("status")
        parts.append(f"omd status (rc={omd_status.returncode}):\n{omd_status.stdout}")
    except Exception as exc:
        parts.append(f"Could not run 'omd status': {exc!r}")
    try:
        cmc_lines = site.read_file("var/log/cmc.log").splitlines()
        parts.append("Last 30 lines of var/log/cmc.log:\n" + "\n".join(cmc_lines[-30:]))
    except Exception as exc:
        parts.append(f"Could not read var/log/cmc.log: {exc!r}")
    return "\n\n".join(parts)
