#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""What the in-process update needs: a fake site in a temporary directory, the
edition's plug-ins registered, a request context, and the check information
the enforced services' forms ask an automation for. The pieces are in
common/site_stand_in.py, shared with the dataset generator."""

# ruff: noqa: ARG001  # Unused fixtures are needed for setup side effects

from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest

from cmk.ccc.version import Edition
from cmk.checkengine.plugin_backend import load_all_plugins
from cmk.checkengine.plugins import AgentBasedPlugins
from tests.integration.update_rule_values.common import site_stand_in
from tests.testlib.unit import fake_site

if TYPE_CHECKING:
    from cmk.gui.config import Config

# Before anything imports the GUI: some of it binds the site's paths at import time.
fake_site.fake_paths()


@pytest.fixture(scope="session")
def test_edition() -> Edition:
    return fake_site.edition()


@pytest.fixture(scope="session")
def fake_site_environment(test_edition: Edition) -> Iterator[None]:
    with site_stand_in.fake_environment(test_edition):
        yield


@pytest.fixture(scope="session")
def load_plugins(fake_site_environment: None, test_edition: Edition) -> None:
    from tests.testlib.unit.gui.common_fixtures import perform_load_plugins  # ruff: ignore[import-outside-top-level]

    perform_load_plugins(test_edition)


@pytest.fixture(scope="session")
def agent_based_plugins() -> AgentBasedPlugins:
    return load_all_plugins(raise_errors=True)


@pytest.fixture()
def cleanup_after_test() -> Iterator[None]:
    yield from fake_site.cleanup_omd_root_after_test()


@pytest.fixture()
def patch_omd_site(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    yield from fake_site.setup_fake_omd_site(monkeypatch)


@pytest.fixture(scope="module")
def use_fakeredis_client() -> Iterator[None]:
    yield from fake_site.use_fakeredis()


@pytest.fixture()
def request_context(
    patch_omd_site: None, use_fakeredis_client: None, load_plugins: None
) -> Iterator[None]:
    """The form spec visitors and the config need a request"""
    from tests.testlib.unit.gui.common_fixtures import create_flask_app  # ruff: ignore[import-outside-top-level]

    yield from (None for _app in create_flask_app())


@pytest.fixture()
def config() -> Config:
    return site_stand_in.default_config()


@pytest.fixture()
def automation_results(
    agent_based_plugins: AgentBasedPlugins, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the forms ask automations for, from the loaded plug-ins instead

    The check type choice of an enforced service's form and the SNMP section
    choices ask a site's automation helper, a process boundary; the
    automations compute them from the loaded plug-ins, as this does. Saving
    rulesets asks it to merge the password file; there is none here.
    """
    checks = site_stand_in.check_information(agent_based_plugins)
    sections = site_stand_in.section_information(agent_based_plugins)
    monkeypatch.setattr(site_stand_in.CHECK_INFORMATION, lambda *, debug: checks)  # noqa: ARG005
    monkeypatch.setattr(site_stand_in.SECTION_INFORMATION, lambda *, debug: sections)  # noqa: ARG005
    monkeypatch.setattr(site_stand_in.MERGED_PASSWORD_FILE, lambda *, debug: None)  # noqa: ARG005


@pytest.fixture()
def seeded_site(config: Config, request_context: None, cleanup_after_test: None) -> Iterator[None]:
    """What the base site held that the dataset's values refer to"""
    from tests.testlib.unit.gui.common_fixtures import perform_load_config  # ruff: ignore[import-outside-top-level]

    site_stand_in.seed_site(config)
    yield from (None for _config in perform_load_config())
