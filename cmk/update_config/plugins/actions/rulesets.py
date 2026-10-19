#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from logging import Logger
from typing import override

import cmk.utils.paths
from cmk.base import config as base_config
from cmk.ccc.site import omd_site
from cmk.gui.config import active_config
from cmk.gui.site_config import all_activation_sites
from cmk.gui.watolib.hosts_and_folders import make_folder_tree
from cmk.gui.watolib.pending_changes import (
    NoopPendingChangesStore,
    PendingChanges,
)
from cmk.update_config.internal import ExpiryVersion, UpdateAction
from cmk.update_config.registry import update_action_registry
from cmk.update_config.rulesets import load_and_transform, validate_rule_values


class UpdateRulesets(UpdateAction):
    @override
    def __call__(self, logger: Logger, *, debug: bool) -> None:
        loading_result = base_config.load(
            validate_hosts=True, omd_root=cmk.utils.paths.omd_root, debug=debug
        )
        pending_changes = PendingChanges(
            activation_sites=all_activation_sites(active_config.sites),
            local_site=omd_site(),
            acting_user=None,
            store=NoopPendingChangesStore(),
            hooks=(),
        )
        all_rulesets = load_and_transform(
            make_folder_tree(active_config),
            logger,
            pending_changes=pending_changes,
            use_new_descriptions_for=loading_result.loaded_config.use_new_descriptions_for,
            debug=debug,
        )
        validate_rule_values(logger, all_rulesets)
        all_rulesets.save(pprint_value=active_config.wato_pprint_config, debug=active_config.debug)


update_action_registry.register(
    UpdateRulesets(
        name="rulesets",
        title="Rulesets",
        sort_index=30,
        expiry_version=ExpiryVersion.NEVER,
    )
)
