#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""What the forms need of a site, in process: the pieces for the test's
fixtures, and `stand_in` putting them together for the dataset generator.

A fake site in a temporary directory, the edition's plug-ins registered, a
request context, the sample config and the check information the enforced
services' forms ask an automation for.
"""

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from cmk.ccc import version as cmk_version
from cmk.ccc.version import Edition
from cmk.checkengine.plugin_backend import load_all_plugins
from cmk.checkengine.plugins import AgentBasedPlugins, CheckPluginName
from cmk.utils.redis import disable_redis
from tests.testlib.unit import fake_site

if TYPE_CHECKING:
    # Nothing of the GUI is imported before fake_paths ran: some of it binds
    # the site's paths at import time.
    from cmk.gui.config import Config

CHECK_INFORMATION: str = "cmk.gui.watolib.rulespecs.get_check_information_cached"
SECTION_INFORMATION: str = "cmk.gui.wato._check_mk_configuration.get_section_information_cached"
"""The automation calls the forms make; `check_information` and
`section_information` compute their answers from the loaded plug-ins."""

ICON: str = "checkmark"
EMBLEM: str = "search"
"""The icon and the emblem the seeded site offers, for the icon selectors"""

MERGED_PASSWORD_FILE: str = "cmk.gui.watolib.rulesets.update_merged_password_file"
"""The automation call saving rulesets makes (the update actions that rewrite
rules save them); the fake site has no password file to merge."""


@contextmanager
def fake_environment(edition: Edition) -> Iterator[None]:
    """OMD_SITE, the umask a site has, and a site version naming the edition

    The update looks the edition up in the site's version: there is none here.
    """
    os.environ["OMD_SITE"] = "NO_SITE"
    old_mask = os.umask(0o0007)
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                cmk_version,
                "omd_version",
                lambda *args, **kw: f"{cmk_version.__version__}.{edition.long}",  # noqa: ARG005
            )
            cmk_version.edition.cache_clear()
            yield
    finally:
        os.umask(old_mask)


def check_information(plugins: AgentBasedPlugins) -> Mapping[CheckPluginName, Mapping[str, object]]:
    """What the check type choice of an enforced service's form asks for"""
    checks: dict[CheckPluginName, Mapping[str, object]] = {}
    for plugin in plugins.check_plugins.values():
        info: dict[str, object] = {"title": plugin.service_name}
        if plugin.check_ruleset_name:
            info["group"] = str(plugin.check_ruleset_name)
        checks[plugin.name] = info
    return checks


def section_information(plugins: AgentBasedPlugins) -> Mapping[str, Mapping[str, str]]:
    """What the SNMP section choices ask for"""
    return {str(name): {"name": str(name), "type": "agent"} for name in plugins.agent_sections} | {
        str(name): {"name": str(name), "type": "snmp"} for name in plugins.snmp_sections
    }


def seed_site(config: Config) -> None:
    """What a site holds that rule values refer to

    The sample config every site starts with (the tag groups such as
    criticality, the contact group "all", the agent registration automation
    user), a host group and a service group (the sample config has none, the
    group rulesets offer only what exists), the password the update tests
    create, the "empty" icon the icon selector insists on plus one icon and
    one emblem to select, and one remote alert handler script (the bakery
    rule offers only installed ones). The forms take the tag groups from the
    loaded config: load it again afterwards.
    """
    from cmk.gui.watolib.groups_io import load_group_information, save_group_information  # ruff: ignore[import-outside-top-level]
    from cmk.gui.watolib.hosts_and_folders import make_folder_tree  # ruff: ignore[import-outside-top-level]
    from cmk.gui.watolib.password_store import PasswordStore  # ruff: ignore[import-outside-top-level]
    from cmk.gui.watolib.sample_config import init_wato_datastructures  # ruff: ignore[import-outside-top-level]
    from cmk.utils import paths  # ruff: ignore[import-outside-top-level]
    from cmk.utils.password_store import PasswordConfig  # ruff: ignore[import-outside-top-level]

    with disable_redis():
        init_wato_datastructures(make_folder_tree(config))
    groups = load_group_information()
    groups["host"]["my_hosts"] = {"alias": "My hosts"}
    groups["service"]["my_services"] = {"alias": "My services"}
    save_group_information(groups, pprint_value=False)
    PasswordStore().save(
        {
            "mydummypass": PasswordConfig(
                title="Dummypass",
                comment="",
                docu_url="",
                password="dummy",
                owned_by=None,
                shared_with=[],
            )
        },
        pprint_value=False,
        update_merged_file=False,  # an automation call
    )
    icons = Path(paths.web_dir) / "htdocs/themes/facelift/images"
    icons.mkdir(parents=True, exist_ok=True)
    for name in ("icon_empty.svg", f"icon_{ICON}.svg", f"emblem_{EMBLEM}.svg"):
        (icons / name).write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    handlers = Path(paths.omd_root) / "local/share/check_mk/agents/linux/alert_handlers"
    handlers.mkdir(parents=True, exist_ok=True)
    (handlers / "restart_service").write_text("#!/bin/sh\n")
    (handlers / "restart_service").chmod(0o755)


def default_config() -> Config:
    from cmk.gui.config import get_default_config, make_config_object  # ruff: ignore[import-outside-top-level]
    from cmk.ruleset_matcher.tags import get_effective_tag_config  # ruff: ignore[import-outside-top-level]

    raw_config = get_default_config()
    raw_config["tags"] = get_effective_tag_config(raw_config["wato_tags"])
    return make_config_object(raw_config)


@contextmanager
def stand_in(edition: Edition) -> Iterator[None]:
    """Everything above, for the dataset generator: the test's fixtures, in order"""
    fake_site.fake_paths()
    from tests.testlib.unit.gui.common_fixtures import (  # ruff: ignore[import-outside-top-level]
        create_flask_app,
        perform_load_config,
        perform_load_plugins,
    )

    with ExitStack() as stack:
        mp = stack.enter_context(pytest.MonkeyPatch.context())
        stack.enter_context(fake_environment(edition))
        perform_load_plugins(edition)
        stack.enter_context(contextmanager(fake_site.setup_fake_omd_site)(mp))
        stack.enter_context(contextmanager(fake_site.use_fakeredis)())
        stack.enter_context(contextmanager(create_flask_app)())
        seed_site(default_config())
        stack.enter_context(contextmanager(perform_load_config)())
        plugins = load_all_plugins(raise_errors=True)
        mp.setattr(CHECK_INFORMATION, lambda *, debug: check_information(plugins))  # noqa: ARG005
        mp.setattr(SECTION_INFORMATION, lambda *, debug: section_information(plugins))  # noqa: ARG005
        mp.setattr(MERGED_PASSWORD_FILE, lambda *, debug: None)  # noqa: ARG005
        yield
