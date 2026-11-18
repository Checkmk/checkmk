#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Migrate the saved notification parameters to the current form of their plug-in

The Setup only migrates a notification parameter when it is saved again. Until then, the
notification scripts and the REST API get the parameter in the format it was saved in, for
example a webhook URL as plain text instead of a password.
"""

from collections.abc import Mapping, MutableMapping
from logging import Logger
from typing import override

from cmk.gui.config import active_config
from cmk.gui.watolib.notification_parameter import (
    migrated_notification_parameter,
    notification_parameter_registry,
    NotificationParameterRegistry,
)
from cmk.gui.watolib.notifications import NotificationParameterConfigFile
from cmk.update_config.internal import ExpiryVersion, UpdateAction
from cmk.update_config.registry import update_action_registry


def migrate_notification_parameters(
    parameters: Mapping[str, MutableMapping[str, object]],
    registry: NotificationParameterRegistry,
    logger: Logger,
) -> bool:
    """Migrate the parameters in place and return whether any of them changed

    A parameter whose migration fails keeps its value, like a rule in the rulesets action.
    """
    changed = False
    for method, method_parameters in parameters.items():
        if method not in registry:
            continue
        for parameter_id, parameter in method_parameters.items():
            try:
                migrated = migrated_notification_parameter(registry, method, parameter)
            except Exception as exc:
                # Only the type of the error, its message may contain a secret of the parameter
                logger.warning(
                    "Cannot migrate the notification parameter %(parameter_id)s of the "
                    "notification method %(method)s, it is left unchanged: %(error)s",
                    {"parameter_id": parameter_id, "method": method, "error": type(exc).__name__},
                )
                continue
            if migrated != parameter:
                method_parameters[parameter_id] = migrated
                changed = True
    return changed


class MigrateNotificationParameters(UpdateAction):
    @override
    def __call__(self, logger: Logger, *, debug: bool) -> None:
        config_file = NotificationParameterConfigFile()
        parameters = config_file.load_for_modification()
        if migrate_notification_parameters(
            parameters,  # type: ignore[arg-type]
            notification_parameter_registry,
            logger,
        ):
            config_file.save(parameters, pprint_value=active_config.wato_pprint_config)


update_action_registry.register(
    MigrateNotificationParameters(
        name="migrate_notification_parameters",
        title="Migrating notification parameters",
        # After the proxy credentials are moved to the password store (22), which the form spec
        # migration of the proxy URLs would keep as explicit passwords.
        sort_index=23,
        expiry_version=ExpiryVersion.CMK_310,
    )
)
