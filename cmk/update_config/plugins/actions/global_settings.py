#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence
from logging import Logger
from typing import override

import cmk.utils.paths
from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.version import edition
from cmk.gui.config import active_config, Config
from cmk.gui.form_specs._utils import migrate_form_spec_disk_value
from cmk.gui.logged_in import LoggedInSuperUser, LoggedInUser
from cmk.gui.type_defs import GlobalSettings
from cmk.gui.watolib.config_domain_name import (
    config_variable_registry,
    filter_unknown_settings,
    UNREGISTERED_SETTINGS,
)
from cmk.gui.watolib.global_settings import (
    load_configuration_settings,
    load_site_global_settings,
    make_global_settings_context,
    save_global_settings_raw,
    save_site_global_settings_raw,
)
from cmk.gui.watolib.hosts_and_folders import make_folder_tree
from cmk.gui.watolib.sites import site_globals_editable, site_management_registry
from cmk.update_config.internal import ExpiryVersion, UpdateAction
from cmk.update_config.registry import update_action_registry
from cmk.utils.log import VERBOSE

# List[(old_config_name, new_config_name, replacement_dict{old: new})]
_RENAMED_GLOBALS: Sequence[tuple[str, str, Mapping[object, object]]] = [
    ("metric_backend", "data_backend", {}),
]
_REMOVED_OPTIONS: Sequence[str] = []


class UpdateGlobalSettings(UpdateAction):
    @override
    def __call__(self, logger: Logger, *, debug: bool) -> None:
        acting_user = LoggedInSuperUser()
        _update_installation_wide_global_settings(logger, active_config, acting_user)
        _update_site_specific_global_settings(logger, active_config, acting_user)
        _update_remote_site_specific_global_settings(logger, active_config, acting_user)


update_action_registry.register(
    UpdateGlobalSettings(
        name="global_settings",
        title="Global settings",
        sort_index=20,
        expiry_version=ExpiryVersion.NEVER,
    )
)


def _update_installation_wide_global_settings(
    logger: Logger,
    ui_config: Config,
    acting_user: LoggedInUser,
) -> None:
    """Update the globals.mk of the local site"""
    save_global_settings_raw(
        update_global_config(
            logger,
            # Load full config (with undefined settings)
            load_configuration_settings(full_config=True),
            ui_config,
            acting_user,
            target_site_id=omd_site(),
        ),
    )


def _update_site_specific_global_settings(
    logger: Logger,
    ui_config: Config,
    acting_user: LoggedInUser,
) -> None:
    """Update the sitespecific.mk of the local site

    Every site runs with its own: on a remote the central site pushes it, on any other
    site it is written along with the local site's settings in the sites file.
    """
    save_site_global_settings_raw(
        update_global_config(
            logger,
            load_site_global_settings(),
            ui_config,
            acting_user,
            target_site_id=omd_site(),
        )
    )


def _update_remote_site_specific_global_settings(
    logger: Logger,
    ui_config: Config,
    acting_user: LoggedInUser,
) -> None:
    """Update the site specific global settings in the central site configuration"""
    site_mgmt = site_management_registry["site_management"]
    configured_sites = site_mgmt.load_sites()
    for site_id, site_spec in configured_sites.items():
        if site_globals_editable(configured_sites, site_spec):
            site_spec["globals"] = dict(
                update_global_config(
                    logger,
                    site_spec.setdefault("globals", {}),
                    ui_config,
                    acting_user,
                    target_site_id=site_id,
                )
            )
    site_mgmt.save_sites(
        make_folder_tree(ui_config),
        configured_sites,
        activate=False,
        pprint_value=ui_config.wato_pprint_config,
        liveproxyd_enabled=ui_config.liveproxyd_enabled,
        use_git=ui_config.wato_use_git,
        acting_user_id=None,
    )


def update_global_config(
    logger: Logger,
    global_settings: GlobalSettings,
    ui_config: Config,
    acting_user: LoggedInUser,
    *,
    target_site_id: SiteId,
) -> GlobalSettings:
    """Update the settings of the site target_site_id

    The site matters: the form of a setting may offer different values for a remote than
    for the central site, so a remote's value must not be checked against the central's form.
    """
    new_settings = _remove_options(logger, global_settings, _REMOVED_OPTIONS)
    new_settings = _update_renamed_global_config_vars(
        logger,
        new_settings,
    )
    new_settings = _transform_global_config_values(
        new_settings, ui_config, acting_user, target_site_id
    )
    return _normalize_user_icons_and_actions(logger, new_settings)


def _normalize_user_icons_and_actions(
    logger: Logger,
    global_settings: GlobalSettings,
) -> GlobalSettings:
    user_icons = global_settings.get("user_icons_and_actions")
    if not isinstance(user_icons, Mapping):
        return global_settings

    normalized_icons = {
        icon_id: _normalize_user_icon_spec(icon_spec) for icon_id, icon_spec in user_icons.items()
    }

    if normalized_icons == user_icons:
        return global_settings

    logger.log(VERBOSE, "Normalizing invalid user_icons_and_actions icon values")
    return {
        **global_settings,
        "user_icons_and_actions": normalized_icons,
    }


def _normalize_user_icon_spec(icon_spec: object) -> object:
    # Only migrate non-string icon values: they can never resolve. A string is
    # kept untouched - it may resolve later once its icon file is added.
    if not isinstance(icon_spec, Mapping):
        return icon_spec
    if isinstance(icon_spec.get("icon"), str):
        return icon_spec
    return {**icon_spec, "icon": "missing"}


def _update_renamed_global_config_vars(
    logger: Logger,
    global_settings: GlobalSettings,
) -> GlobalSettings:
    global_settings_updated = dict(global_settings)
    for old_config_name, new_config_name, replacement in _RENAMED_GLOBALS:
        if old_config_name in global_settings_updated:
            logger.log(
                VERBOSE,
                "Replacing %(old_config_name)s with %(new_config_name)s",
                {"old_config_name": old_config_name, "new_config_name": new_config_name},
            )
            old_value = global_settings_updated[old_config_name]
            if replacement:
                global_settings_updated.setdefault(new_config_name, replacement[old_value])
            else:
                global_settings_updated.setdefault(new_config_name, old_value)

            del global_settings_updated[old_config_name]

    return filter_unknown_settings(global_settings_updated)


def _remove_options(
    logger: Logger,
    global_config: GlobalSettings,
    options_to_remove: Sequence[str],
) -> GlobalSettings:
    """remove options_to_remove from global_config

    Meant to cleanup no longer used config options"""

    config = dict(global_config)
    for option_to_remove in options_to_remove:
        if option_to_remove in config:
            logger.log(
                VERBOSE,
                "Removing old unused option %(option_to_remove)r",
                {"option_to_remove": option_to_remove},
            )
        config.pop(option_to_remove, None)
    return config


def _transform_global_config_value(
    global_settings_var: str,
    global_settings_val: object,
    ui_config: Config,
    acting_user: LoggedInUser,
    target_site_id: SiteId,
) -> object:
    try:
        config_variable = config_variable_registry[global_settings_var]
    except KeyError:
        return global_settings_val
    context = make_global_settings_context(
        edition(cmk.utils.paths.omd_root),
        target_site_id,
        sites=ui_config.sites,
        graph_timeranges=ui_config.graph_timeranges,
        folder_choices=lambda: make_folder_tree(ui_config).folder_choices_fulltitle(acting_user),
    )
    return migrate_form_spec_disk_value(config_variable.value_model(context), global_settings_val)


def _transform_global_config_values(
    global_settings: GlobalSettings,
    ui_config: Config,
    acting_user: LoggedInUser,
    target_site_id: SiteId,
) -> GlobalSettings:
    return {
        **global_settings,
        **{
            config_var: _transform_global_config_value(
                config_var, config_val, ui_config, acting_user, target_site_id
            )
            for config_var, config_val in global_settings.items()
            if config_var not in UNREGISTERED_SETTINGS
        },
    }
