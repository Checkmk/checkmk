#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Steps shared by the GUI tests of 'Quick setup: Azure'."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from playwright.sync_api import expect, Page

import cmk.plugins.azure_v2.special_agent.agent_azure_v2
from tests.testlib.common.utils2 import is_cleanup_enabled, run
from tests.testlib.playwright.pom.setup.cloud_quick_setups import (
    AzureAddNewConfiguration,
    AzureConfigurationList,
)
from tests.testlib.playwright.pom.setup.hosts import SetupHost
from tests.testlib.playwright.timeouts import ANIMATION_TIMEOUT
from tests.testlib.system.get_source_file import get_source_file
from tests.testlib.system.site import Site

HOST_NAME: Final = "azure_host"


@contextmanager
def fake_azure_agent(site: Site) -> Iterator[None]:
    """Fake the Azure special agent used within Checkmk site.

    Quick setup performs validation of Azure connection.
    Faking the Azure agent bypasses such validations, which are 'out-of-scope' of UI tests.
    """
    fake_agent_azure = Path(__file__).parent / "fake_agent_azure.py"
    azure_agent = get_source_file(site, cmk.plugins.azure_v2.special_agent.agent_azure_v2)
    backup_agent = str(azure_agent).replace(".py", ".py.bck")
    run(["cp", str(azure_agent), backup_agent], sudo=True)
    try:
        run(["cp", str(fake_agent_azure), str(azure_agent)], sudo=True)
        yield
    finally:
        if is_cleanup_enabled():
            run(["cp", str(backup_agent), str(azure_agent)], sudo=True)
            run(["rm", str(backup_agent)], sudo=True)


@contextmanager
def open_azure_qs_config_page[TConfigPage: AzureAddNewConfiguration](
    page: Page, site: Site, page_type: type[TConfigPage]
) -> Iterator[TConfigPage]:
    """Navigate to the Azure Quick setup page and add new configuration page.

    On exit, delete the configuration and its folder, if the test created them.

    Args:
        page_type: The page object to create: 'AzureAddNewConfiguration' or a subclass.
    """
    configuration_name = "my_azure_account"
    folder_details = page_type.FolderDetails(
        name="azure_folder",
        parent="Main",
        create_new=True,
    )
    config_page = page_type(
        page,
        configuration_name=configuration_name,
        folder_details=folder_details,
    )
    try:
        yield config_page
    finally:
        azure_config_list_page = AzureConfigurationList(config_page.page)
        activate = False
        # quick check; validation is performed in the test
        if azure_config_list_page.configuration_row(configuration_name).count() > 0:
            azure_config_list_page.delete_configuration(configuration_name)
            activate = True

        list_hosts_page = SetupHost(azure_config_list_page.page)
        # the quick setup could have failed before the folder gets created
        if list_hosts_page.folder_icon(folder_details.name).count() > 0:
            list_hosts_page.delete_folder(folder_details.name)
            activate = True

        if activate:  # only activate if we deleted the quick setup or folder
            list_hosts_page.activate_changes(site)


def specify_stages_one_and_two(config_page: AzureAddNewConfiguration, site: Site) -> None:
    """Fill stages 1 and 2 and go to stage 3."""
    config_page.specify_stage_one_details(
        subscription_id="my_subscription_id",
        tenant_name="My Tenant",
        tenant_id="my_tenant_id",
        client_id="my_client_id",
        secret="my_secret",
    )
    config_page.validate_button_text_and_goto_next_qs_stage(current_stage=1)

    config_page.specify_stage_two_details(HOST_NAME, site_name=site.id)
    config_page.validate_button_text_and_goto_next_qs_stage(current_stage=2)


def last_stage_run_connection_test_and_save(config_page: AzureAddNewConfiguration) -> None:
    """Leave stage 3, test the configuration in stage 4 and save the Quick setup."""
    config_page.validate_button_text_and_goto_next_qs_stage(current_stage=3)

    config_page.click_test_configuration_button()
    expect(
        config_page.main_area.locator().get_by_text("Azure services found!"),
        message="Expected Azure services to be found after the connection test!",
    ).to_be_visible()
    # wait for stage transition animation
    config_page.page.wait_for_timeout(ANIMATION_TIMEOUT)
    config_page.save_quick_setup()
