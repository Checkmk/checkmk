#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging

from cmk.ccc.version import Edition
from cmk.update_config.main import load_actions


def test_available_pre_update_actions() -> None:
    assert sorted(
        action.name
        for action in load_actions(Edition.COMMUNITY, logging.getLogger(), debug=True).pre_update
    ) == [
        "agent_based_plugins",
        "autochecks",
        "check_http_rules",
        "legacy_inventory_trees",
        "livestatus_xinetd_migration",
        "rulesets",
        "service_descriptions_plugin_names",
        "ui_extensions",
    ]


def test_available_update_actions() -> None:
    assert sorted(
        action.name
        for action in load_actions(Edition.COMMUNITY, logging.getLogger(), debug=True).update
    ) == [
        "autochecks",
        "clean_up_livestatus_xinetd_conf",
        "create_builtin_host_labels_file",
        "create_precompiled_files",
        "drop_invalid_ssc_rules",
        "feature_flags",
        "global_settings",
        "migrate_crash_reports",
        "migrate_dashboard_config",
        "migrate_dashboard_widget_time_range",
        "migrate_emailchecks_graph_api_tokens",
        "migrate_legacy_maps",
        "migrate_nagvis_maps",
        "migrate_notification_parameters",
        "migrate_notification_proxy_credentials",
        "migrate_server_side_program_storage",
        "migrate_site_changes_schema",
        "migrate_snmp_backend_values",
        "migrate_user_sync_to_auth_connections",
        "migrate_wmic_process_params",
        "nagvis",
        "pagetype_topics",
        "remove_management_bulkwalk_sample_rule",
        "remove_obsolete_dashboard_graph_render_options",
        "remove_orphaned_graph_user_files",
        "remove_plain_text_server_side_program_secrets",
        "remove_saml_owned_by_site",
        "remove_unreadable_predictions",
        "rename_permissions",
        "rename_replaced_check_plugins_in_notification_rules",
        "rename_sidebar_snapins",
        "reset_deprecations_scheduling",
        "restore_backup_target_passwords",
        "revoke_see_pending_changes",
        "rotate_auth_secret",
        "rotate_login_timeout_secret",
        "rulesets",
        "rulesets_add_inventory_rules",
        "rulesets_add_ps_discovery",
        "schema_manager_sqlite",
        "selfbootstrap_agent_signature_keys",
        "selfbootstrap_conf_d_files",
        "store_unacknowledged_werks",
        "terminate_user_sessions",
        "update_core_config",
        "update_login_timeout_defaults",
        "use_new_service_description",
        "validate_config_files",
        "verify_unseeded_base_config",
        "version_specific_caches",
        "warn_encoded_proxy_credentials",
        "warn_invalid_bi_regexes",
        "warn_obsolete_hivemanager_ng_rules",
        "warn_unavailable_snmp_backend",
    ]
