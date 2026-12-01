#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.flags import gui as feature_flags_gui
from cmk.flags.gui.global_config import (
    ConfigGeneratorFeatureFlags,
    FEATURE_FLAGS_CONFIG_DIR,
    FEATURE_FLAGS_STAGED_FILENAME,
    is_development_site,
)
from cmk.gui.i18n import _
from cmk.gui.watolib.backup_snapshots import backup_domains
from cmk.gui_plugins.internal.feature_registration import GuiFeaturePlugin, RegistrationContext


def _register(ctx: RegistrationContext) -> None:
    feature_flags_gui.register(
        ctx.config_domain_registry,
        ctx.config_variable_registry,
        ctx.config_variable_group_registry,
        dev_site=is_development_site(),
    )
    ctx.sample_config_generator_registry.register(ConfigGeneratorFeatureFlags)
    # Snapshots the staged flags, so that discarding changes reverts them.
    backup_domains["feature_flags"] = {
        "group": _("Configuration"),
        "title": _("Experimental features"),
        "prefix": FEATURE_FLAGS_CONFIG_DIR,
        "paths": [("file", FEATURE_FLAGS_STAGED_FILENAME)],
        "default": True,
    }


feature_plugin_feature_flags = GuiFeaturePlugin(
    name="feature_flags",
    register=_register,
)
