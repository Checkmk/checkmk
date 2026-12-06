#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from logging import Logger
from typing import Final, override

from cmk.flags.gui.descriptions import features
from cmk.flags.gui.global_config import ConfigDomainFeatureFlags
from cmk.update_config.internal import ExpiryVersion, UpdateAction
from cmk.update_config.registry import update_action_registry

# The file names up to 2.5.0
_PRE_3_0_CONFIG_FILENAME: Final = "release_flag.json"
_PRE_3_0_STAGED_FILENAME: Final = "_pending_release_flag.json"


def _rename_pre_3_0_files(domain: ConfigDomainFeatureFlags) -> None:
    for old_file, new_file in (
        (domain.config_dir() / _PRE_3_0_CONFIG_FILENAME, domain.active_config_file()),
        (domain.config_dir() / _PRE_3_0_STAGED_FILENAME, domain.config_file(site_specific=False)),
    ):
        if not old_file.exists():
            continue
        if new_file.exists():
            old_file.unlink()
        else:
            old_file.replace(new_file)


class UpdateFeatureFlags(UpdateAction):
    """Move the flag files to their current names, and store exactly the declared flags in them.

    Existing sites keep their deprecated features: their new flags are stored as on.
    """

    @override
    def __call__(self, logger: Logger, *, debug: bool) -> None:
        domain = ConfigDomainFeatureFlags()
        _rename_pre_3_0_files(domain)
        domain.update_declared_flags(features())


update_action_registry.register(
    UpdateFeatureFlags(
        name="feature_flags",
        title="Feature flags: Rename files and store all declared flags",
        # Before every action that re-saves all config domains (the first is
        # migrate_snmp_backend_values, 16): that would write an empty staged file.
        sort_index=15,
        expiry_version=ExpiryVersion.NEVER,
    )
)
