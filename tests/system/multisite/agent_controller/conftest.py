#!/usr/bin/env python3
# Copyright (C) 2020 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.testlib.common.utils2 import run
from tests.testlib.system.agent import (
    agent_controller_daemon,
    bake_agents,
    download_and_install_agent_package,
    get_cre_agent_path,
    install_agent_package,
)
from tests.testlib.system.site import Site


@pytest.fixture(name="installed_agent_ctl_in_unknown_state", scope="function")
def _installed_agent_ctl_in_unknown_state(
    site: Site,
    ensure_cron: None,  # noqa: ARG001  # baking runs as a background job
    tmp_path: Path,
) -> Path:
    if site.edition.is_community_edition():
        # Same pre-check as download_and_install_agent_package: verify the controller binary
        # is executable on this platform before installing. The post-install script silently
        # deletes it when it can't run (e.g. wrong arch), so without this check the failure
        # surfaces as a confusing "controller not found" assertion downstream.
        run([site.path("share/check_mk/agents/linux/cmk-agent-ctl").as_posix(), "--version"])
        return install_agent_package(get_cre_agent_path(site))
    bake_agents(site)
    return download_and_install_agent_package(site, tmp_path)


@pytest.fixture(name="agent_ctl", scope="function")
def _agent_ctl(installed_agent_ctl_in_unknown_state: Path, tmp_path: Path) -> Iterator[Path]:
    with agent_controller_daemon(installed_agent_ctl_in_unknown_state, tmp_path):
        yield installed_agent_ctl_in_unknown_state
