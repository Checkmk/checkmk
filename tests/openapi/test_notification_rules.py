#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="type-arg"

from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from copy import deepcopy
from http import HTTPStatus
from typing import Any, cast, Final, get_args, Literal
from unittest.mock import ANY

import pytest

from cmk.ccc import version
from cmk.ccc.user import UserId
from cmk.events.notify_types import (
    CaseStateStr,
    CustomPluginName,
    ExplicitProxyAuthSpec,
    ExplicitProxySpec,
    IncidentStateStr,
    NotifyPlugin,
    PluginOptions,
    RoutingKeyType,
    StructuredExplicitProxy,
)
from cmk.gui.config import Config
from cmk.gui.openapi.api_endpoints.site_management.models.config_example import (
    default_config_example as _default_config,
)
from cmk.gui.openapi.endpoints.notification_rules.common import (
    notification_rule_request_example,
)
from cmk.gui.openapi.endpoints.notification_rules.request_schemas import (
    AsciiMailPluginCreate,
    CiscoWebexPluginCreate,
    CreateNotificationsWithParameters,
    HTMLMailPluginCreate,
    IlertPluginCreate,
    JiraPluginCreate,
    MkEventDPluginCreate,
    MSTeamsPluginCreate,
    OpsGeniePluginCreate,
    PagerDutyPluginCreate,
    PushOverPluginCreate,
    RuleNotification,
    RuleNotificationMethod,
    RuleProperties,
    ServiceNowPluginCreate,
    Signl4PluginCreate,
    SlackPluginCreate,
    SMSAPIPluginCreate,
    SMSPluginBase,
    SpectrumPluginBase,
    VictoropsPluginCreate,
)
from cmk.gui.rest_api_types.notifications_rule_types import (
    AckStateAPI,
    API_BasicAuthExplicit,
    API_BasicAuthStore,
    API_ExplicitToken,
    API_JiraData,
    API_PushOverData,
    API_ServiceNowData,
    API_StoreToken,
    APIConditions,
    APIContactSelection,
    APINotificationRule,
    APIPluginDict,
    APIPluginList,
    APIRuleProperties,
    DowntimeStateAPI,
    MatchHostEventsAPIType,
    MatchServiceEventsAPIType,
    MgmtTypeCaseAPI,
    MgmtTypeCaseParamsAPI,
    MgmtTypeIncidentAPI,
    MgmtTypeIncidentParamsAPI,
    NotificationBulkingAPIAttrs,
    NotificationBulkingAPIValueType,
    PluginType,
    RecoveryStateCaseAPI,
    RecoveryStateIncidentAPI,
    TagGroupIsOrIsNot,
    TagGroupOneOfOrNoneOf,
    TagGroupOperator,
)
from cmk.gui.role_types import BuiltInUserRole, CustomUserRole
from cmk.gui.valuespec import Checkbox, Dictionary, Integer, ListOfStrings, TextInput
from cmk.gui.watolib.notification_parameter import (
    notification_parameter_registry,
    NotificationParameter,
    register_notification_parameters,
)
from cmk.gui.watolib.notifications import (
    NotificationParameterConfigFile,
    NotificationRuleConfigFile,
)
from cmk.gui.watolib.user_scripts import load_notification_scripts
from cmk.ruleset_matcher.tags import TagID
from cmk.rulesets.v1 import form_specs
from cmk.utils import paths
from tests.testlib.unit.gui.openapi_monitoring import roles_without_permission
from tests.testlib.unit.gui.web_test_app import SetConfig
from tests.testlib.unit.rest_api_client import ClientRegistry, Response


def test_get_notification_rule(clients: ClientRegistry) -> None:
    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(config)
    r2 = clients.RuleNotification.get(rule_id=r1.json["id"])
    assert r2.json["extensions"]["rule_config"] == config


def test_get_notification_rules(clients: ClientRegistry) -> None:
    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(config)
    r2 = clients.RuleNotification.create(config)
    r3 = clients.RuleNotification.get_all()
    rules = r3.json["value"]
    assert rules[0]["id"] == r1.json["id"]
    assert rules[1]["id"] == r2.json["id"]


def _create_rules(clients: ClientRegistry, count: int) -> list[str]:
    config = notification_rule_request_example()
    return [clients.RuleNotification.create(config).json["id"] for _ in range(count)]


def _rule_order(clients: ClientRegistry) -> list[str]:
    return [rule["id"] for rule in clients.RuleNotification.get_all().json["value"]]


def test_notification_rule_index_is_exposed(clients: ClientRegistry) -> None:
    rule_ids = _create_rules(clients, 3)
    assert [
        rule["extensions"]["rule_index"]
        for rule in clients.RuleNotification.get_all().json["value"]
    ] == [0, 1, 2]
    assert clients.RuleNotification.get(rule_id=rule_ids[2]).json["extensions"]["rule_index"] == 2


@pytest.mark.parametrize(
    "position, source, destination, expected_order",
    [
        pytest.param("top_of_list", 2, None, [2, 0, 1, 3], id="top_of_list"),
        pytest.param("bottom_of_list", 1, None, [0, 2, 3, 1], id="bottom_of_list"),
        pytest.param("before_specific_rule", 3, 1, [0, 3, 1, 2], id="before_specific_rule"),
        pytest.param("after_specific_rule", 0, 2, [1, 2, 0, 3], id="after_specific_rule"),
        pytest.param("before_specific_rule", 0, 1, [0, 1, 2, 3], id="before_direct_successor"),
        pytest.param("after_specific_rule", 1, 0, [0, 1, 2, 3], id="after_direct_predecessor"),
    ],
)
def test_move_notification_rule(
    clients: ClientRegistry,
    position: Literal[
        "top_of_list", "bottom_of_list", "before_specific_rule", "after_specific_rule"
    ],
    source: int,
    destination: int | None,
    expected_order: list[int],
) -> None:
    rule_ids = _create_rules(clients, 4)
    clients.RuleNotification.move(
        rule_id=rule_ids[source],
        position=position,
        dest_rule_id=None if destination is None else rule_ids[destination],
    )
    assert _rule_order(clients) == [rule_ids[i] for i in expected_order]


def test_move_notification_rule_updates_the_index(clients: ClientRegistry) -> None:
    rule_ids = _create_rules(clients, 3)
    clients.RuleNotification.move(rule_id=rule_ids[2], position="top_of_list")
    assert clients.RuleNotification.get(rule_id=rule_ids[2]).json["extensions"]["rule_index"] == 0


def test_move_unknown_notification_rule(clients: ClientRegistry) -> None:
    _create_rules(clients, 1)
    resp = clients.RuleNotification.move(
        rule_id="5425d554-5741-4bbf-b907-1a391dfab5bb",
        position="top_of_list",
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.NOT_FOUND)


def test_move_notification_rule_before_unknown_rule(clients: ClientRegistry) -> None:
    rule_ids = _create_rules(clients, 2)
    resp = clients.RuleNotification.move(
        rule_id=rule_ids[0],
        position="before_specific_rule",
        dest_rule_id="5425d554-5741-4bbf-b907-1a391dfab5bb",
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.NOT_FOUND)
    assert _rule_order(clients) == rule_ids


def test_move_notification_rule_relative_to_itself(clients: ClientRegistry) -> None:
    rule_ids = _create_rules(clients, 2)
    resp = clients.RuleNotification.move(
        rule_id=rule_ids[1],
        position="after_specific_rule",
        dest_rule_id=rule_ids[1],
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert _rule_order(clients) == rule_ids


def test_move_notification_rule_without_destination(clients: ClientRegistry) -> None:
    rule_ids = _create_rules(clients, 1)
    resp = clients.RuleNotification.move(
        rule_id=rule_ids[0],
        position="before_specific_rule",
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


def test_create_notification_rule(clients: ClientRegistry) -> None:
    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(config)
    assert r1.json["extensions"]["rule_config"] == config


def test_update_rule_with_full_contact_selection_data(clients: ClientRegistry) -> None:
    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(config)

    clients.ContactGroup.bulk_create(
        groups=(
            _group_entry("cg1", "cg1"),
            _group_entry("cg2", "cg2"),
        )
    )

    config["contact_selection"] = {
        "all_contacts_of_the_notified_object": {"state": "enabled"},
        "all_users": {"state": "enabled"},
        "all_users_with_an_email_address": {"state": "enabled"},
        "the_following_users": {"state": "enabled", "value": []},
        "members_of_contact_groups": {"state": "enabled", "value": ["cg1", "cg2"]},
        "explicit_email_addresses": {
            "state": "enabled",
            "value": ["monkey@example.com", "thelionsleepstonight@example.com"],
        },
        "restrict_by_custom_macros": {"state": "enabled", "value": []},
        "restrict_by_contact_groups": {"state": "enabled", "value": []},
    }

    r2 = clients.RuleNotification.edit(r1.json["id"], config)
    assert r2.json["extensions"]["rule_config"] == config


def test_create_rule_delete_rule(clients: ClientRegistry) -> None:
    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(rule_config=config)
    clients.RuleNotification.get(rule_id=r1.json["id"])
    clients.RuleNotification.delete(rule_id=r1.json["id"])
    clients.RuleNotification.get(
        rule_id=r1.json["id"],
        expect_ok=False,
    ).assert_status_code(HTTPStatus.NOT_FOUND)


def _roles_with_permissions(
    config: Config,
    role: str,
    permissions: Mapping[str, bool],
) -> dict[str, BuiltInUserRole | CustomUserRole]:
    roles = deepcopy(config.roles)
    roles[role]["permissions"] = {**roles[role].get("permissions", {}), **permissions}
    return roles


def test_user_role_may_not_read_notification_rules(
    clients: ClientRegistry,
    with_user: tuple[UserId, str],
) -> None:
    rule_id = clients.RuleNotification.create(notification_rule_request_example()).json["id"]
    clients.RuleNotification.set_credentials(*with_user)

    clients.RuleNotification.get_all(expect_ok=False).assert_status_code(HTTPStatus.FORBIDDEN)
    clients.RuleNotification.get(rule_id, expect_ok=False).assert_status_code(HTTPStatus.FORBIDDEN)


def test_user_role_may_not_create_notification_rules(
    clients: ClientRegistry,
    with_user: tuple[UserId, str],
) -> None:
    clients.RuleNotification.set_credentials(*with_user)

    clients.RuleNotification.create(
        notification_rule_request_example(), expect_ok=False
    ).assert_status_code(HTTPStatus.FORBIDDEN)


def test_read_access_to_all_setup_modules_may_read_but_not_modify_notification_rules(
    clients: ClientRegistry,
    with_user: tuple[UserId, str],
    load_config: Config,
    set_config: SetConfig,
) -> None:
    config = notification_rule_request_example()
    rule_id = clients.RuleNotification.create(config).json["id"]
    clients.RuleNotification.set_credentials(*with_user)
    roles = _roles_with_permissions(load_config, "user", {"wato.use": True, "wato.seeall": True})

    with set_config(roles=roles):
        assert clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"] == config
        clients.RuleNotification.delete(rule_id, expect_ok=False).assert_status_code(
            HTTPStatus.FORBIDDEN
        )


def test_notification_rule_actions_need_the_permission_for_the_notification_method(
    clients: ClientRegistry,
    with_admin: tuple[UserId, str],
    load_config: Config,
    set_config: SetConfig,
) -> None:
    config = notification_rule_request_example()
    rule_id = clients.RuleNotification.create(config).json["id"]
    clients.RuleNotification.set_credentials(*with_admin)
    roles = roles_without_permission(load_config, "admin", "notification_plugin.mail")

    with set_config(roles=roles):
        clients.RuleNotification.create(
            config,
            expect_ok=False,
        ).assert_status_code(HTTPStatus.FORBIDDEN)
        clients.RuleNotification.edit(
            rule_id,
            config,
            expect_ok=False,
        ).assert_status_code(HTTPStatus.FORBIDDEN)
        clients.RuleNotification.move(
            rule_id,
            position="top_of_list",
            expect_ok=False,
        ).assert_status_code(HTTPStatus.FORBIDDEN)
        clients.RuleNotification.delete(
            rule_id,
            expect_ok=False,
        ).assert_status_code(HTTPStatus.FORBIDDEN)


def test_notification_rule_hides_the_parameters_of_a_forbidden_notification_method(
    clients: ClientRegistry,
    with_admin: tuple[UserId, str],
    load_config: Config,
    set_config: SetConfig,
) -> None:
    rule_id = clients.RuleNotification.create(notification_rule_request_example()).json["id"]
    clients.RuleNotification.set_credentials(*with_admin)
    roles = roles_without_permission(load_config, "admin", "notification_plugin.mail")

    with set_config(roles=roles):
        rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]

    assert rule_config["notification_method"]["notify_plugin"]["plugin_params"] == {
        "plugin_name": "mail"
    }


def _group_entry(name: str, alias: str) -> dict[str, str]:
    entry: dict[str, str] = {"name": name, "alias": alias}
    if version.edition(paths.omd_root) is version.Edition.ULTIMATEMT:
        entry["customer"] = "provider"
    return entry


def setup_site_data(clients: ClientRegistry) -> None:
    clients.ContactGroup.bulk_create(
        groups=(
            _group_entry("cg1", "cg1"),
            _group_entry("cg2", "cg2"),
        )
    )

    clients.TimePeriod.create(
        time_period_data={
            "name": "time_period_1",
            "alias": "time_period_1",
            "active_time_ranges": [{"day": "all"}],
            "exceptions": [{"date": "2020-01-01"}],
        }
    )

    clients.HostGroup.bulk_create(
        groups=(
            _group_entry("hg1", "hg1"),
            _group_entry("hg2", "hg2"),
        )
    )

    clients.ServiceGroup.bulk_create(
        groups=(
            _group_entry("sg1", "sg1"),
            _group_entry("sg2", "hs2"),
        )
    )
    clients.SiteManagement.create(site_config=_default_config())

    clients.Password.create(
        ident="some_store_id",
        title="foobar",
        password="tt",
        shared=["all"],
        editable_by="admin",
    )

    clients.Folder.create(title="test_folder1", parent="~")
    clients.Folder.create(title="test_folder2", parent="~test_folder1")


def host_event_types(value: bool) -> MatchHostEventsAPIType:
    event_types_for_host: MatchHostEventsAPIType = {
        "up_down": value,
        "up_unreachable": value,
        "down_up": value,
        "down_unreachable": value,
        "unreachable_down": value,
        "unreachable_up": value,
        "any_up": value,
        "any_down": value,
        "any_unreachable": value,
        "start_or_end_of_flapping_state": value,
        "start_or_end_of_scheduled_downtime": value,
        "acknowledgement_of_problem": value,
        "alert_handler_execution_successful": value,
        "alert_handler_execution_failed": value,
    }
    return event_types_for_host


def service_event_types(value: bool) -> MatchServiceEventsAPIType:
    event_types_for_service: MatchServiceEventsAPIType = {
        "ok_warn": value,
        "ok_ok": value,
        "ok_crit": value,
        "ok_unknown": value,
        "warn_ok": value,
        "warn_crit": value,
        "warn_unknown": value,
        "crit_ok": value,
        "crit_warn": value,
        "crit_unknown": value,
        "unknown_ok": value,
        "unknown_warn": value,
        "unknown_crit": value,
        "any_ok": value,
        "any_warn": value,
        "any_crit": value,
        "any_unknown": value,
        "start_or_end_of_flapping_state": value,
        "start_or_end_of_scheduled_downtime": value,
        "acknowledgement_of_problem": value,
        "alert_handler_execution_successful": value,
        "alert_handler_execution_failed": value,
    }
    return event_types_for_service


def conditions_set_1() -> APIConditions:
    """Here we are testing sets of 'conditions' for rule notifications.
    The conditions are being tested with sets to cover all valid field values.
    We are testing in sets to reduce the number of api requests and therefore
    reduce the test time. These sets are not testing anything specific to any
    of the fields that are being passed, only that the schemas accept the
    correct fields and field values.
    """

    conditions: APIConditions = {
        "match_sites": {"state": "enabled", "value": ["site_id_1"]},
        "match_folder": {
            "state": "enabled",
            "value": "~",
        },
        "match_host_tags": {
            "state": "enabled",
            "value": [],
        },
        "match_host_labels": {
            "state": "enabled",
            "value": [{"key": "label1", "value": "value1"}, {"key": "label2", "value": "value2"}],
        },
        "match_host_groups": {"state": "enabled", "value": ["hg1", "hg2"]},
        "match_hosts": {"state": "enabled", "value": ["example.com"]},
        "match_exclude_hosts": {"state": "enabled", "value": ["example.com"]},
        "match_service_labels": {
            "state": "enabled",
            "value": [{"key": "label1", "value": "value1"}, {"key": "label2", "value": "value2"}],
        },
        "match_service_groups": {"state": "enabled", "value": ["sg1", "sg2"]},
        "match_exclude_service_groups": {"state": "enabled", "value": ["sg1", "sg2"]},
        "match_service_groups_regex": {
            "state": "enabled",
            "value": {"match_type": "match_id", "regex_list": ["^abc", "^def"]},
        },
        "match_exclude_service_groups_regex": {
            "state": "enabled",
            "value": {"match_type": "match_alias", "regex_list": ["alias1", "alias2"]},
        },
        "match_services": {"state": "enabled", "value": ["str1", "str2", "str3"]},
        "match_exclude_services": {"state": "enabled", "value": ["str4", "str5", "str6"]},
        "match_check_types": {"state": "enabled", "value": ["ch1", "ch2", "ch3"]},
        "match_plugin_output": {"state": "enabled", "value": "str1"},
        "match_contact_groups": {"state": "enabled", "value": ["cg1", "cg2"]},
        "match_service_levels": {
            "state": "enabled",
            "value": {"from_level": 0, "to_level": 30},
        },
        "match_only_during_time_period": {"state": "enabled", "value": "time_period_1"},
        "match_host_event_type": {
            "state": "enabled",
            "value": host_event_types(True),
        },
        "match_service_event_type": {
            "state": "enabled",
            "value": service_event_types(True),
        },
        "restrict_to_notification_numbers": {
            "state": "enabled",
            "value": {"beginning_from": 2, "up_to": 493},
        },
        "throttle_periodic_notifications": {
            "state": "enabled",
            "value": {"beginning_from": 2, "send_every_nth_notification": 493},
        },
        "match_notification_comment": {"state": "enabled", "value": "str1"},
        "event_console_alerts": {
            "state": "enabled",
            "value": {"match_type": "do_not_match_event_console_alerts"},
        },
    }
    return conditions


def conditions_set_2() -> APIConditions:
    conditions: APIConditions = {
        "match_folder": {
            "state": "enabled",
            "value": "~test_folder1~test_folder2",
        },
        "match_host_tags": {
            "state": "enabled",
            "value": [
                {
                    "tag_type": "aux_tag",
                    "tag_id": TagID("ip-v4"),
                    "operator": "is_set",
                },
                {
                    "tag_type": "tag_group",
                    "tag_group_id": "piggyback",
                    "operator": "is_not",
                    "tag_id": TagID("auto-piggyback"),
                },
            ],
        },
        "match_service_groups_regex": {
            "state": "enabled",
            "value": {"match_type": "match_alias", "regex_list": ["alias1", "alias2"]},
        },
        "match_exclude_service_groups_regex": {
            "state": "enabled",
            "value": {"match_type": "match_id", "regex_list": ["^abc", "^def"]},
        },
        "match_host_event_type": {
            "state": "enabled",
            "value": host_event_types(False),
        },
        "match_service_event_type": {
            "state": "enabled",
            "value": service_event_types(False),
        },
        "event_console_alerts": {
            "state": "enabled",
            "value": {
                "match_type": "match_only_event_console_alerts",
                "values": {
                    "match_rule_ids": {
                        "state": "enabled",
                        "value": ["rule_id1", "rule_id2"],
                    },
                    "match_syslog_priority": {
                        "state": "enabled",
                        "value": {"from_priority": "emerg", "to_priority": "emerg"},
                    },
                    "match_syslog_facility": {
                        "state": "enabled",
                        "value": "kern",
                    },
                    "match_event_comment": {
                        "state": "enabled",
                        "value": "comment_1",
                    },
                },
            },
        },
    }
    return conditions


def conditions_set_3() -> APIConditions:
    conditions: APIConditions = {
        "match_folder": {
            "state": "enabled",
            "value": "~test_folder1",
        },
        "event_console_alerts": {
            "state": "enabled",
            "value": {
                "match_type": "match_only_event_console_alerts",
                "values": {
                    "match_rule_ids": {"state": "disabled"},
                    "match_syslog_priority": {"state": "disabled"},
                    "match_syslog_facility": {"state": "disabled"},
                    "match_event_comment": {"state": "disabled"},
                },
            },
        },
    }
    return conditions


@pytest.mark.usefixtures("mock_password_file_regeneration")
@pytest.mark.parametrize("testdata", [conditions_set_1(), conditions_set_2(), conditions_set_3()])
def test_create_and_update_rule_with_conditions_data_200(
    clients: ClientRegistry,
    testdata: APIConditions,
) -> None:
    setup_site_data(clients)
    clients.HostConfig.create(host_name="example.com", folder="/")

    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(rule_config=config)

    config["conditions"].update(testdata)
    r2 = clients.RuleNotification.edit(
        rule_id=r1.json["id"],
        rule_config=config,
    )
    assert r2.json["extensions"]["rule_config"] == config


@pytest.mark.parametrize(
    "testdata, default_events",
    [
        pytest.param(
            {"match_host_event_type": {"state": "enabled"}},
            {"any_up", "any_down"},
            id="match_host_event_type",
        ),
        pytest.param(
            {"match_service_event_type": {"state": "enabled"}},
            {"any_ok", "any_warn", "any_crit"},
            id="match_service_event_type",
        ),
    ],
)
def test_event_type_condition_without_value_matches_default_events(
    clients: ClientRegistry,
    testdata: APIConditions,
    default_events: set[str],
) -> None:
    config = notification_rule_request_example()
    config["conditions"].update(testdata)

    rule_id = clients.RuleNotification.create(rule_config=config).json["id"]

    (condition,) = testdata
    stored = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    events = stored["conditions"][condition]["value"]
    assert {event for event, enabled in events.items() if enabled} == default_events


def test_event_console_condition_disables_omitted_fields(clients: ClientRegistry) -> None:
    config = notification_rule_request_example()
    config["conditions"]["event_console_alerts"] = {
        "state": "enabled",
        "value": {"match_type": "match_only_event_console_alerts", "values": {}},
    }

    rule_id = clients.RuleNotification.create(rule_config=config).json["id"]

    stored = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    assert stored["conditions"]["event_console_alerts"] == {
        "state": "enabled",
        "value": {
            "match_type": "match_only_event_console_alerts",
            "values": {
                "match_rule_ids": {"state": "disabled"},
                "match_syslog_priority": {"state": "disabled"},
                "match_syslog_facility": {"state": "disabled"},
                "match_event_comment": {"state": "disabled"},
            },
        },
    }


rule_properties_testdata: list[APIRuleProperties] = [
    {"allow_users_to_deactivate": {"state": "enabled"}},
    {"do_not_apply_this_rule": {"state": "disabled"}},
    {"do_not_apply_this_rule": {"state": "enabled"}},
    {"description": "updated description"},
    {"comment": "updated_comment"},
    {"documentation_url": "updated_doc_url"},
]


@pytest.mark.parametrize("testdata", rule_properties_testdata)
def test_create_and_update_rule_with_properties_data(
    clients: ClientRegistry,
    testdata: APIRuleProperties,
) -> None:
    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(rule_config=config)
    config["rule_properties"].update(testdata)
    r2 = clients.RuleNotification.edit(
        rule_id=r1.json["id"],
        rule_config=config,
    )
    assert r2.json["extensions"]["rule_config"] == config


contact_selection_testdata: list[APIContactSelection] = [
    {"all_contacts_of_the_notified_object": {"state": "enabled"}},
    {"all_users": {"state": "enabled"}},
    {"all_users_with_an_email_address": {"state": "enabled"}},
    {"the_following_users": {"state": "enabled", "value": ["user1", "user2", "user3"]}},
    {"members_of_contact_groups": {"state": "enabled", "value": ["cg1", "cg2"]}},
    {
        "explicit_email_addresses": {
            "state": "enabled",
            "value": ["bob@tribe.com", "jess@tribe.com", "sofia@tribe.com"],
        }
    },
    {
        "restrict_by_custom_macros": {
            "state": "enabled",
            "value": [
                {"macro_name": "macro1", "match_regex": "^abc"},
                {"macro_name": "macro2", "match_regex": "^abc"},
            ],
        }
    },
    {"restrict_by_contact_groups": {"state": "enabled", "value": ["cg3"]}},
]


@pytest.mark.parametrize("testdata", contact_selection_testdata)
def test_create_and_update_rule_with_contact_selection_data(
    clients: ClientRegistry,
    testdata: APIContactSelection,
) -> None:
    clients.ContactGroup.bulk_create(
        groups=(
            _group_entry("cg1", "cg1"),
            _group_entry("cg2", "cg2"),
            _group_entry("cg3", "cg3"),
        )
    )

    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(rule_config=config)
    config["contact_selection"].update(testdata)
    r2 = clients.RuleNotification.edit(
        rule_id=r1.json["id"],
        rule_config=config,
    )
    assert r2.json["extensions"]["rule_config"] == config


bulking_method_test_data: list[NotificationBulkingAPIAttrs] = [
    {
        "when_to_bulk": "always",
        "params": {
            "time_horizon": 1212,
            "subject_for_bulk_notifications": {"state": "enabled", "value": "always_subject"},
            "max_bulk_size": 111,
            "notification_bulks_based_on": ["folder", "sl", "ec_comment", "state"],
            "notification_bulks_based_on_custom_macros": ["macro1", "macro2"],
        },
    },
    {
        "when_to_bulk": "timeperiod",
        "params": {
            "time_period": "24X7",
            "subject_for_bulk_notifications": {"state": "enabled", "value": "time_period_subject"},
            "max_bulk_size": 222,
            "notification_bulks_based_on": ["host", "service", "check_type", "ec_contact"],
            "notification_bulks_based_on_custom_macros": ["macro3", "macro4"],
            "bulk_outside_timeperiod": {"state": "disabled"},
        },
    },
    {
        "when_to_bulk": "timeperiod",
        "params": {
            "time_period": "24X7",
            "subject_for_bulk_notifications": {"state": "enabled", "value": "time_period_subject"},
            "max_bulk_size": 333,
            "notification_bulks_based_on": ["host", "service", "check_type", "ec_contact"],
            "bulk_outside_timeperiod": {
                "state": "enabled",
                "value": {
                    "subject_for_bulk_notifications": {
                        "state": "enabled",
                        "value": "time_period_subject",
                    },
                    "max_bulk_size": 444,
                    "notification_bulks_based_on": ["check_type"],
                    "notification_bulks_based_on_custom_macros": ["macro5", "macro6"],
                    "time_horizon": 3434,
                },
            },
        },
    },
]


@pytest.mark.parametrize("testdata", bulking_method_test_data)
def test_create_and_update_rule_with_bulking_method_data(
    clients: ClientRegistry,
    testdata: NotificationBulkingAPIAttrs,
) -> None:
    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(rule_config=config)

    notification_bulking: NotificationBulkingAPIValueType = {"state": "enabled", "value": testdata}
    config["notification_method"]["notification_bulking"] = notification_bulking
    clients.RuleNotification.edit(
        rule_id=r1.json["id"],
        rule_config=config,
    )

    # The response to the edit is built from the request, not from the stored rule.
    assert clients.RuleNotification.get(r1.json["id"]).json["extensions"]["rule_config"] == config


plugin_test_data: list[PluginType] = [
    {
        "plugin_name": "cisco_webex_teams",
        "webhook_url": {
            "option": "explicit",
            "url": "http://abc.com",
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "http"},
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
    },
    {
        "plugin_name": "cisco_webex_teams",
        "webhook_url": {
            "option": "explicit",
            "url": "http://abc.com",
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "http"},
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "global", "global_proxy_id": "some_proxy_id"},
        },
    },
    {
        "plugin_name": "cisco_webex_teams",
        "webhook_url": {
            "option": "store",
            "store_id": "some_store_id",
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "http"},
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
    },
    {
        "plugin_name": "mkeventd",
        "syslog_facility_to_use": {
            "state": "enabled",
            "value": "user",
        },
        "ip_address_of_remote_event_console": {
            "state": "enabled",
            "value": "123.12.14.1",
        },
    },
    {
        "plugin_name": "asciimail",
        "from_details": {
            "state": "enabled",
            "value": {"address": "abc@tribe.com", "display_name": "name_example"},
        },
        "reply_to": {
            "state": "enabled",
            "value": {"address": "def@tribe.com", "display_name": "name_example"},
        },
        "subject_for_host_notifications": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$ - $EVENT_TXT$",
        },
        "subject_for_service_notifications": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$/$SERVICEDESC$ $EVENT_TXT$",
        },
        "sort_order_for_bulk_notifications": {
            "state": "enabled",
            "value": "newest_first",
        },
        "send_separate_notification_to_every_recipient": {
            "state": "enabled",
        },
        "body_head_for_both_host_and_service_notifications": {
            "state": "enabled",
            "value": "Host:     $HOSTNAME$\nAlias:    $HOSTALIAS$\nAddress:  $HOSTADDRESS$\n",
        },
        "body_tail_for_host_notifications": {
            "state": "enabled",
            "value": "Event:    $EVENT_TXT$\nOutput:   $HOSTOUTPUT$\nPerfdata: $HOSTPERFDATA$\n$LONGHOSTOUTPUT$\n",
        },
        "body_tail_for_service_notifications": {
            "state": "enabled",
            "value": "Service:  $SERVICEDESC$\nEvent:    $EVENT_TXT$\nOutput:   $SERVICEOUTPUT$\nPerfdata: $SERVICEPERFDATA$\n$LONGSERVICEOUTPUT$\n",
        },
    },
    {
        "plugin_name": "mail",
        "from_details": {
            "state": "enabled",
            "value": {"address": "asdfasfdsa@ladjf.com", "display_name": "name_example"},
        },
        "reply_to": {
            "state": "enabled",
            "value": {"address": "afasdfas@tribe.com", "display_name": "name_example"},
        },
        "subject_for_host_notifications": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$ - $EVENT_TXT$",
        },
        "subject_for_service_notifications": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$/$SERVICEDESC$ $EVENT_TXT$",
        },
        "info_to_be_displayed_in_the_email_body": {
            "state": "enabled",
            "value": [
                "address",
                "abstime",
                "longoutput",
                "ack_author",
                "ack_comment",
                "notification_author",
                "perfdata",
                "graph",
            ],
        },
        "insert_html_section_between_body_and_table": {
            "state": "enabled",
            "value": "<HTMLTAG>CONTENT</HTMLTAG>\n",
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "https"},
        },
        "sort_order_for_bulk_notifications": {"state": "enabled", "value": "newest_first"},
        "send_separate_notification_to_every_recipient": {"state": "enabled"},
        "enable_sync_smtp": {
            "state": "enabled",
            "value": {
                "auth": {
                    "state": "enabled",
                    "value": {
                        "method": "plaintext",
                        "password": {"option": "explicit", "password": "gav1234"},
                        "user": "gav",
                    },
                },
                "encryption": "ssl_tls",
                "port": 25,
                "smarthosts": ["abc", "def"],
            },
        },
        "display_graphs_among_each_other": {
            "state": "enabled",
        },
        "graphs_per_notification": {
            "state": "enabled",
            "value": 5,
        },
        "bulk_notifications_with_graphs": {
            "state": "enabled",
            "value": 5,
        },
    },
    {
        "plugin_name": "ilert",
        "api_key": {
            "option": "explicit",
            "key": "abcdefghijklmnopqrstuvwxyz",
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "notification_priority": "HIGH",
        "custom_summary_for_host_alerts": "$NOTIFICATIONTYPE$ Host Alert: $HOSTNAME$ is $HOSTSTATE$ - $HOSTOUTPUT$",
        "custom_summary_for_service_alerts": "$NOTIFICATIONTYPE$ Service Alert: $HOSTALIAS$/$SERVICEDESC$ is $SERVICESTATE$ - $SERVICEOUTPUT$",
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "manual", "url": "http://klapp0084/heute/check_mk"},
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
    },
    {
        "plugin_name": "ilert",
        "api_key": {
            "option": "store",
            "store_id": "some_store_id",
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "notification_priority": "HIGH",
        "custom_summary_for_host_alerts": "$NOTIFICATIONTYPE$ Host Alert: $HOSTNAME$ is $HOSTSTATE$ - $HOSTOUTPUT$",
        "custom_summary_for_service_alerts": "$NOTIFICATIONTYPE$ Service Alert: $HOSTALIAS$/$SERVICEDESC$ is $SERVICESTATE$ - $SERVICEOUTPUT$",
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "manual", "url": "http://klapp0084/heute/check_mk"},
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
    },
    {
        "plugin_name": "jira_issues",
        "jira_url": "https://test_jira_url.com/here",
        "disable_ssl_cert_verification": {"state": "disabled"},
        "auth": {
            "option": "explicit_password",
            "username": "user_username",
            "password": "user_password",
        },
        "project_id": "1234",
        "issue_type_id": "2345",
        "host_custom_id": "3456",
        "service_custom_id": "",
        "monitoring_url": "http://test_monitoring_url.com/here",
        "site_custom_id": {
            "state": "disabled",
        },
        "priority_id": {
            "state": "enabled",
            "value": "123456",
        },
        "host_summary": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$ - $HOSTSHORTSTATE$",
        },
        "service_summary": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$/$SERVICEDESC$ $SERVICESHORTSTATE$",
        },
        "label": {
            "state": "enabled",
            "value": "label_key:label_value",
        },
        "graphs_per_notification": {
            "state": "enabled",
            "value": 3,
        },
        "resolution_id": {
            "state": "enabled",
            "value": "abc",
        },
        "optional_timeout": {
            "state": "enabled",
            "value": "11",
        },
    },
    {
        "plugin_name": "opsgenie_issues",
        "api_key": {
            "option": "explicit",
            "key": "abcdefghijklmnopqrstuvwxyz",
        },
        "domain": {
            "state": "enabled",
            "value": "https://domain_test",
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {"state": "enabled", "value": {"option": "no_proxy"}},
        "owner": {
            "state": "enabled",
            "value": "Gav",
        },
        "source": {
            "state": "enabled",
            "value": "abc",
        },
        "priority": {
            "state": "enabled",
            "value": "moderate",
        },
        "note_while_creating": {
            "state": "enabled",
            "value": "Alert created by Check_MK",
        },
        "note_while_closing": {
            "state": "enabled",
            "value": "Alert closed by Check_MK",
        },
        "desc_for_host_alerts": {
            "state": "enabled",
            "value": "Host: $HOSTNAME$\nEvent:    $EVENT_TXT$\nOutput:   $HOSTOUTPUT$\nPerfdata: $HOSTPERFDATA$\n$LONGHOSTOUTPUT$\n",
        },
        "desc_for_service_alerts": {
            "state": "enabled",
            "value": "Host: $HOSTNAME$\nService:  $SERVICEDESC$\nEvent:    $EVENT_TXT$\nOutput:   $SERVICEOUTPUT$\nPerfdata: $SERVICEPERFDATA$\n$LONGSERVICEOUTPUT$\n",
        },
        "message_for_host_alerts": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$ - $HOSTSHORTSTATE$",
        },
        "message_for_service_alerts": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$/$SERVICEDESC$ $SERVICESHORTSTATE$",
        },
        "responsible_teams": {
            "state": "enabled",
            "value": ["test_team_1", "test_team_2"],
        },
        "actions": {
            "state": "enabled",
            "value": ["action_1", "action_2", "action_3", "action_4"],
        },
        "tags": {
            "state": "enabled",
            "value": ["tag_test_1", "tag_test_2", "tag_test_3"],
        },
        "entity": {
            "state": "enabled",
            "value": "entity_test",
        },
        "extra_properties": {"state": "disabled"},
    },
    {
        "plugin_name": "opsgenie_issues",
        "api_key": {
            "option": "store",
            "store_id": "some_store_id",
        },
        "domain": {
            "state": "enabled",
            "value": "https://domain_test",
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "no_proxy"},
        },
        "owner": {
            "state": "enabled",
            "value": "Gav",
        },
        "source": {
            "state": "enabled",
            "value": "abc",
        },
        "priority": {
            "state": "enabled",
            "value": "critical",
        },
        "note_while_creating": {
            "state": "enabled",
            "value": "Alert created by Check_MK",
        },
        "note_while_closing": {
            "state": "enabled",
            "value": "Alert closed by Check_MK",
        },
        "desc_for_host_alerts": {
            "state": "enabled",
            "value": "Host: $HOSTNAME$\nEvent:    $EVENT_TXT$\nOutput:   $HOSTOUTPUT$\nPerfdata: $HOSTPERFDATA$\n$LONGHOSTOUTPUT$\n",
        },
        "desc_for_service_alerts": {
            "state": "enabled",
            "value": "Host: $HOSTNAME$\nService:  $SERVICEDESC$\nEvent:    $EVENT_TXT$\nOutput:   $SERVICEOUTPUT$\nPerfdata: $SERVICEPERFDATA$\n$LONGSERVICEOUTPUT$\n",
        },
        "message_for_host_alerts": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$ - $HOSTSHORTSTATE$",
        },
        "message_for_service_alerts": {
            "state": "enabled",
            "value": "Check_MK: $HOSTNAME$/$SERVICEDESC$ $SERVICESHORTSTATE$",
        },
        "responsible_teams": {
            "state": "enabled",
            "value": ["test_team_1", "test_team_2"],
        },
        "actions": {
            "state": "enabled",
            "value": ["action_1", "action_2", "action_3", "action_4"],
        },
        "tags": {
            "state": "enabled",
            "value": ["tag_test_1", "tag_test2", "tag_test3"],
        },
        "entity": {
            "state": "enabled",
            "value": "entity_test",
        },
        "extra_properties": {
            "state": "enabled",
            "value": [
                "omd_site",
                "hosttags",
                "address",
                "abstime",
                "reltime",
                "longoutput",
                "ack_author",
                "ack_comment",
                "notification_author",
                "notification_comment",
                "perfdata",
                "notesurl",
                "context",
            ],
        },
    },
    {
        "plugin_name": "pagerduty",
        "integration_key": {
            "option": "explicit",
            "key": "abcdefghijklmnopqrstuvqxyz",
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {
                "option": "manual",
                "scheme": "http",
                "proxy_server_name": "explicit_proxy_settings",
                "port": 80,
            },
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "manual", "url": "http://klapp0084/heute/check_mk/"},
        },
        "webhook_url": "https://events.pagerduty.com/v2/enqueue",
    },
    {
        "plugin_name": "pagerduty",
        "integration_key": {
            "option": "store",
            "store_id": "some_store_id",
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {
                "option": "manual",
                "scheme": "http",
                "proxy_server_name": "explicit_proxy_settings",
                "port": 80,
            },
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "manual", "url": "http://klapp0084/heute/check_mk/"},
        },
        "webhook_url": "https://events.eu.pagerduty.com/v2/enqueue",
    },
    {
        "plugin_name": "pushover",
        "api_key": {"option": "explicit", "key": "azGDORePK8gMaC0QOYAMyEEuzJnyUi"},
        "user_group_key": "azGDORePK8gMaC0QOYAMyEEuzJnyUi",
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "manual", "url": "http://klapp0084/heute/check_mk/"},
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
        "priority": {
            "state": "enabled",
            "value": {"level": "high"},
        },
        "sound": {
            "state": "enabled",
            "value": "cosmic",
        },
    },
    {
        "plugin_name": "servicenow",
        "servicenow_url": "https://service_now_url_test",
        "http_proxy": {
            "state": "enabled",
            "value": {
                "option": "manual",
                "scheme": "http",
                "proxy_server_name": "http_proxy_test_url",
                "port": 80,
            },
        },
        "auth": {
            "option": "explicit_password",
            "username": "user_username",
            "password": "user_password",
        },
        "use_site_id_prefix": {
            "state": "enabled",
            "value": "use_site_id",
        },
        "optional_timeout": {
            "state": "enabled",
            "value": "13",
        },
        "management_type": {
            "option": "incident",
            "params": {
                "caller": "",
                "host_description": {
                    "state": "disabled",
                },
                "host_short_description": {
                    "state": "disabled",
                },
                "impact": {
                    "state": "disabled",
                },
                "service_description": {
                    "state": "disabled",
                },
                "service_short_description": {
                    "state": "disabled",
                },
                "state_acknowledgement": {
                    "state": "disabled",
                },
                "state_downtime": {
                    "state": "disabled",
                },
                "state_recovery": {
                    "state": "disabled",
                },
                "urgency": {
                    "state": "disabled",
                },
            },
        },
    },
    {
        "plugin_name": "servicenow",
        "servicenow_url": "https://service_now_url_test",
        "http_proxy": {
            "state": "enabled",
            "value": {
                "option": "manual",
                "scheme": "http",
                "proxy_server_name": "http_proxy_test_url",
                "port": 80,
            },
        },
        "auth": {
            "option": "explicit_token",
            "token": "explicit_service_now_token",
        },
        "use_site_id_prefix": {
            "state": "enabled",
            "value": "use_site_id",
        },
        "optional_timeout": {
            "state": "enabled",
            "value": "13",
        },
        "management_type": {
            "option": "incident",
            "params": {
                "caller": "",
                "host_description": {
                    "state": "disabled",
                },
                "host_short_description": {
                    "state": "disabled",
                },
                "impact": {
                    "state": "disabled",
                },
                "service_description": {
                    "state": "disabled",
                },
                "service_short_description": {
                    "state": "disabled",
                },
                "state_acknowledgement": {
                    "state": "disabled",
                },
                "state_downtime": {
                    "state": "disabled",
                },
                "state_recovery": {
                    "state": "disabled",
                },
                "urgency": {
                    "state": "disabled",
                },
            },
        },
    },
    {
        "plugin_name": "signl4",
        "team_secret": {
            "option": "explicit",
            "secret": "explicit_team_secret",
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "manual", "url": "http://klapp0084/heute/check_mk/"},
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
    },
    {
        "plugin_name": "signl4",
        "team_secret": {
            "option": "store",
            "store_id": "some_store_id",
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "manual", "url": "http://klapp0084/heute/check_mk/"},
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
    },
    {
        "plugin_name": "slack",
        "webhook_url": {
            "option": "explicit",
            "url": "https://hooks.slack.com/services/sorry/not/real",
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "https"},
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
    },
    {
        "plugin_name": "slack",
        "webhook_url": {
            "option": "store",
            "store_id": "some_store_id",
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "https"},
        },
        "disable_ssl_cert_verification": {
            "state": "disabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
    },
    {
        "plugin_name": "slack",
        "webhook_url": {
            "option": "explicit",
            "url": "http://my-mattermost.local/hook/not-real",
        },
        "url_prefix_for_links_to_checkmk": {
            "state": "disabled",
        },
        "disable_ssl_cert_verification": {
            "state": "enabled",
        },
        "http_proxy": {
            "state": "disabled",
        },
    },
    {
        "plugin_name": "sms_api",
        "modem_type": "trb140",
        "modem_url": "https://teltonika.com",
        "disable_ssl_cert_verification": {
            "state": "disabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
        "username": "test_username",
        "user_password": {
            "option": "explicit",
            "password": "password_1",
        },
        "timeout": "10",
    },
    {
        "plugin_name": "sms_api",
        "modem_type": "trb140",
        "modem_url": "https://teltonika.com",
        "disable_ssl_cert_verification": {
            "state": "disabled",
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
        "username": "test_username",
        "user_password": {
            "option": "store",
            "store_id": "some_store_id",
        },
        "timeout": "10",
    },
    {
        "plugin_name": "sms",
        "params": ["param_1", "param_2", "param_3"],
    },
    {
        "plugin_name": "spectrum",
        "base_oid": "1.3.6.1.4.1.1234",
        "destination_ip": "127.0.0.1",
        "snmp_community": "abcdefghijklmnopqrstuvwxyz",
    },
    {
        "plugin_name": "victorops",
        "disable_ssl_cert_verification": {"state": "enabled"},
        "http_proxy": {"state": "enabled", "value": {"option": "no_proxy"}},
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "http"},
        },
        "splunk_on_call_rest_endpoint": {
            "option": "explicit",
            "url": "https://alert.victorops.com/integrations/splunk_on_call_endpoint",
        },
    },
    {
        "plugin_name": "victorops",
        "disable_ssl_cert_verification": {"state": "enabled"},
        "http_proxy": {"state": "enabled", "value": {"option": "no_proxy"}},
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "http"},
        },
        "splunk_on_call_rest_endpoint": {
            "option": "store",
            "store_id": "some_store_id",
        },
    },
    {
        "plugin_name": "msteams",
        "affected_host_groups": {"state": "enabled"},
        "host_details": {
            "state": "enabled",
            "value": "__Host__: $HOSTNAME$\n"
            "\n"
            "__Event__:    $EVENT_TXT$\n"
            "\n"
            "__Output__:   $HOSTOUTPUT$\n"
            "\n"
            "__Perfdata__: $HOSTPERFDATA$\n"
            "\n"
            "<br>\n"
            "$LONGHOSTOUTPUT$\n",
        },
        "service_details": {
            "state": "enabled",
            "value": "__Host__: $HOSTNAME$\n"
            "\n"
            "__Service__:  $SERVICEDESC$\n"
            "\n"
            "__Event__:    $EVENT_TXT$\n"
            "\n"
            "__Output__:   $SERVICEOUTPUT$\n"
            "\n"
            "__Perfdata__: $SERVICEPERFDATA$\n"
            "\n"
            "<br>\n"
            "$LONGSERVICEOUTPUT$\n",
        },
        "host_summary": {"state": "enabled", "value": "Checkmk: $HOSTNAME$ - $EVENT_TXT$"},
        "service_summary": {
            "state": "enabled",
            "value": "Checkmk: $HOSTNAME$/$SERVICEDESC$ $EVENT_TXT$",
        },
        "host_title": {"state": "enabled", "value": "Checkmk: $HOSTNAME$ - $HOSTSHORTSTATE$"},
        "service_title": {
            "state": "enabled",
            "value": "Checkmk: $HOSTNAME$/$SERVICEDESC$ $SERVICESHORTSTATE$",
        },
        "http_proxy": {"state": "enabled", "value": {"option": "no_proxy"}},
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "http"},
        },
        "webhook_url": {
            "option": "explicit",
            "url": "http://abc.com",
        },
    },
    {
        "plugin_name": "pushover",
        "api_key": {"option": "explicit", "key": "azGDORePK8gMaC0QOYAMyEEuzJnyUi"},
        "user_group_key": "azGDORePK8gMaC0QOYAMyEEuzJnyUi",
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "manual", "url": "http://klapp0084/heute/check_mk/"},
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
        "priority": {
            "state": "enabled",
            "value": {
                "level": "emergency",
                "retry": 60,
                "expire": 3600,
                "receipt": "abcdefghijklmnopqrst0123456789",
            },
        },
        "sound": {
            "state": "enabled",
            "value": "cosmic",
        },
    },
]


def test_update_notification_method_cancel_previous(
    clients: ClientRegistry,
) -> None:
    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(rule_config=config)

    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.CANCEL,
        "plugin_params": {"plugin_name": "mail"},
    }
    r2 = clients.RuleNotification.edit(
        rule_id=r1.json["id"],
        rule_config=config,
    )
    assert r2.json["extensions"]["rule_config"] == config


@pytest.mark.parametrize("plugin_data", plugin_test_data)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_update_notification_method(
    clients: ClientRegistry,
    plugin_data: PluginType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_site_data(clients)

    monkeypatch.setattr(
        "cmk.gui.fields.custom_fields._global_proxy_choices",
        lambda: [("some_proxy_id")],
    )

    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(rule_config=config)
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": plugin_data,
    }
    if config["notification_method"]["notify_plugin"]["plugin_params"]["plugin_name"] not in (
        "mail",
        "asciimail",
    ):
        del config["notification_method"]["notification_bulking"]

    r2 = clients.RuleNotification.edit(
        rule_id=r1.json["id"],
        rule_config=config,
    )
    notify_plugin = r2.json["extensions"]["rule_config"]["notification_method"]["notify_plugin"]
    assert notify_plugin["plugin_params"]["plugin_name"] == plugin_data["plugin_name"]


def _slack_with_proxy(http_proxy: dict[str, Any]) -> PluginType:
    return cast(
        PluginType,
        {
            "plugin_name": "slack",
            "webhook_url": {
                "option": "explicit",
                "url": "https://hooks.slack.com/services/sorry/not/real",
            },
            "url_prefix_for_links_to_checkmk": {
                "state": "enabled",
                "value": {"option": "automatic", "schema": "https"},
            },
            "disable_ssl_cert_verification": {"state": "enabled"},
            "http_proxy": http_proxy,
        },
    )


def _edit_rule_with_plugin(clients: ClientRegistry, plugin: PluginType) -> dict[str, Any]:
    setup_site_data(clients)
    config = notification_rule_request_example()
    r1 = clients.RuleNotification.create(rule_config=config)
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": plugin,
    }
    del config["notification_method"]["notification_bulking"]
    r2 = clients.RuleNotification.edit(rule_id=r1.json["id"], rule_config=config)
    return cast(
        dict[str, Any],
        r2.json["extensions"]["rule_config"]["notification_method"]["notify_plugin"][
            "plugin_params"
        ]["http_proxy"],
    )


@pytest.mark.parametrize(
    "manual_proxy, returned_proxy",
    [
        pytest.param(
            {"option": "manual", "scheme": "http", "proxy_server_name": "proxy.lan", "port": 3128},
            {"option": "manual", "scheme": "http", "proxy_server_name": "proxy.lan", "port": 3128},
            id="without authentication",
        ),
        pytest.param(
            {
                "option": "manual",
                "scheme": "socks5",
                "proxy_server_name": "proxy.lan",
                "port": 1080,
                "auth": {"user": "user", "password": {"option": "explicit", "password": "s3crit"}},
            },
            {
                "option": "manual",
                "scheme": "socks5",
                "proxy_server_name": "proxy.lan",
                "port": 1080,
                "auth": {"user": "user", "password": {"option": "explicit", "password": "******"}},
            },
            id="explicit password",
        ),
        pytest.param(
            {
                "option": "manual",
                "scheme": "https",
                "proxy_server_name": "proxy.lan",
                "port": 3128,
                "auth": {
                    "user": "user",
                    "password": {"option": "store", "store_id": "some_store_id"},
                },
            },
            {
                "option": "manual",
                "scheme": "https",
                "proxy_server_name": "proxy.lan",
                "port": 3128,
                "auth": {
                    "user": "user",
                    "password": {"option": "store", "store_id": "some_store_id"},
                },
            },
            id="stored password",
        ),
    ],
)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_manual_http_proxy_round_trip(
    clients: ClientRegistry,
    manual_proxy: Mapping[str, object],
    returned_proxy: Mapping[str, object],
) -> None:
    assert _edit_rule_with_plugin(
        clients, _slack_with_proxy({"state": "enabled", "value": manual_proxy})
    ) == {"state": "enabled", "value": returned_proxy}


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_structured_proxy_stored_by_the_setup_survives_get_and_put(clients: ClientRegistry) -> None:
    setup_site_data(clients)
    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": _slack_with_proxy(
            {"state": "enabled", "value": {"option": "environment"}}
        ),
    }
    del config["notification_method"]["notification_bulking"]
    rule_id = clients.RuleNotification.create(rule_config=config).json["id"]
    # Store the proxy the way the Setup and the update write it
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    stored_proxy: StructuredExplicitProxy = (
        "cmk_postprocessed",
        "explicit_proxy",
        ExplicitProxySpec(
            scheme="http",
            proxy_server_name="proxy.lan",
            port=3128,
            auth=ExplicitProxyAuthSpec(
                user="user",
                password=("cmk_postprocessed", "stored_password", ("some_store_id", "")),
            ),
        ),
    )
    for parameter in parameters["slack"].values():
        parameter["parameter_properties"]["proxy_url"] = stored_proxy  # type: ignore[typeddict-unknown-key]
    parameter_file.save(parameters, pprint_value=False)
    expected_proxy = {
        "state": "enabled",
        "value": {
            "option": "manual",
            "scheme": "http",
            "proxy_server_name": "proxy.lan",
            "port": 3128,
            "auth": {"user": "user", "password": {"option": "store", "store_id": "some_store_id"}},
        },
    }

    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    clients.RuleNotification.edit(rule_id=rule_id, rule_config=rule_config)
    resaved = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]

    for got in (rule_config, resaved):
        assert (
            got["notification_method"]["notify_plugin"]["plugin_params"]["http_proxy"]
            == expected_proxy
        )


@pytest.mark.parametrize(
    "proxy_url",
    [
        pytest.param(("url", "http://user:s3crit@proxy.lan:3128"), id="url"),
        pytest.param(
            ("cmk_postprocessed", "explicit_proxy", "http://user:s3crit@proxy.lan:3128"),
            id="explicit proxy",
        ),
    ],
)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_proxy_url_saved_before_the_structured_form_is_masked_and_converted_when_written_back(
    clients: ClientRegistry, proxy_url: tuple[str, ...]
) -> None:
    rule_id = _create_slack_rule(clients)
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    for parameter in parameters["slack"].values():
        parameter["parameter_properties"]["proxy_url"] = proxy_url  # type: ignore[typeddict-unknown-key, arg-type]
    parameter_file.save(parameters, pprint_value=False)

    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    clients.RuleNotification.edit(rule_id=rule_id, rule_config=rule_config)

    assert rule_config["notification_method"]["notify_plugin"]["plugin_params"]["http_proxy"] == {
        "state": "enabled",
        "value": {
            "option": "manual",
            "scheme": "http",
            "proxy_server_name": "proxy.lan",
            "port": 3128,
            "auth": {"user": "user", "password": {"option": "explicit", "password": "******"}},
        },
    }
    (rule,) = NotificationRuleConfigFile().load_for_reading()
    _plugin, parameter_id = rule["notify_plugin"]
    saved = NotificationParameterConfigFile().load_for_reading()["slack"][parameter_id]  # type: ignore[index]
    assert saved["parameter_properties"]["proxy_url"] == (  # type: ignore[typeddict-item]
        "cmk_postprocessed",
        "explicit_proxy",
        {
            "scheme": "http",
            "proxy_server_name": "proxy.lan",
            "port": 3128,
            "auth": {
                "user": "user",
                "password": ("cmk_postprocessed", "explicit_password", (ANY, "s3crit")),
            },
        },
    )


def _create_slack_rule(clients: ClientRegistry) -> str:
    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": _slack_with_proxy({"state": "disabled"}),
    }
    del config["notification_method"]["notification_bulking"]
    return str(clients.RuleNotification.create(rule_config=config).json["id"])


def test_webhook_url_is_stored_as_password(clients: ClientRegistry) -> None:
    _create_slack_rule(clients)

    (stored,) = NotificationParameterConfigFile().load_for_reading()["slack"].values()
    match stored["parameter_properties"]["webhook_url"]:  # type: ignore[typeddict-item]
        case ("cmk_postprocessed", "explicit_password", (_, url)):
            assert url == "https://hooks.slack.com/services/sorry/not/real"
        case other:
            pytest.fail(f"Webhook URL is not stored as password: {other!r}")


@pytest.mark.parametrize(
    "legacy_webhook_url, expected",
    [
        pytest.param(
            ("webhook_url", "https://hooks.slack.com/services/legacy"),
            {"option": "explicit", "url": "******"},
            id="explicit",
        ),
        pytest.param(
            ("store", "some_store_id"),
            {"option": "store", "store_id": "some_store_id"},
            id="password store",
        ),
    ],
)
def test_webhook_url_stored_before_it_became_a_password_is_masked(
    clients: ClientRegistry,
    legacy_webhook_url: tuple[str, str],
    expected: dict[str, str],
) -> None:
    rule_id = _create_slack_rule(clients)
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    for parameter in parameters["slack"].values():
        parameter["parameter_properties"]["webhook_url"] = legacy_webhook_url  # type: ignore[typeddict-unknown-key, arg-type]
    parameter_file.save(parameters, pprint_value=False)

    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]

    assert rule_config["notification_method"]["notify_plugin"]["plugin_params"]["webhook_url"] == (
        expected
    )


_PUSHOVER_KEY = "azGDORePK8gMaC0QOYAMyEEuzJnyUi"


def _pushover_rule(api_key: dict[str, str]) -> APINotificationRule:
    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": cast(
            PluginType,
            {"plugin_name": "pushover", "api_key": api_key, "user_group_key": _PUSHOVER_KEY},
        ),
    }
    del config["notification_method"]["notification_bulking"]
    return config


def _create_pushover_rule(clients: ClientRegistry, api_key: dict[str, str]) -> str:
    return str(clients.RuleNotification.create(rule_config=_pushover_rule(api_key)).json["id"])


def _pushover_api_key(clients: ClientRegistry, rule_id: str) -> object:
    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    return rule_config["notification_method"]["notify_plugin"]["plugin_params"]["api_key"]


@pytest.mark.parametrize(
    "api_key, stored, returned",
    [
        pytest.param(
            {"option": "explicit", "key": _PUSHOVER_KEY},
            ("explicit_password", _PUSHOVER_KEY),
            {"option": "explicit", "key": "******"},
            id="explicit",
        ),
        pytest.param(
            {"option": "store", "store_id": "some_store_id"},
            ("stored_password", "some_store_id"),
            {"option": "store", "store_id": "some_store_id"},
            id="password store",
        ),
    ],
)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_pushover_api_key_is_stored_as_password_and_read_back(
    clients: ClientRegistry,
    api_key: dict[str, str],
    stored: tuple[str, str],
    returned: dict[str, str],
) -> None:
    setup_site_data(clients)
    rule_id = _create_pushover_rule(clients, api_key)

    (parameter,) = NotificationParameterConfigFile().load_for_reading()["pushover"].values()
    match parameter["parameter_properties"]["api_key"]:  # type: ignore[typeddict-item]
        case ("cmk_postprocessed", password_type, (password_id, password)):
            assert (password_type, password or password_id) == stored
        case other:
            pytest.fail(f"API key is not stored as password: {other!r}")
    assert _pushover_api_key(clients, rule_id) == returned


def test_pushover_api_key_stored_as_text_is_masked(clients: ClientRegistry) -> None:
    rule_id = _create_pushover_rule(clients, {"option": "explicit", "key": "b" * 30})
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    for parameter in parameters["pushover"].values():
        parameter["parameter_properties"]["api_key"] = _PUSHOVER_KEY  # type: ignore[typeddict-unknown-key]
    parameter_file.save(parameters, pprint_value=False)

    assert _pushover_api_key(clients, rule_id) == {"option": "explicit", "key": "******"}


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_http_proxy_url_is_converted_to_manual_proxy(clients: ClientRegistry) -> None:
    http_proxy = {
        "state": "enabled",
        "value": {"option": "url", "url": "http://user:s3crit@proxy.lan:3128"},
    }
    assert _edit_rule_with_plugin(clients, _slack_with_proxy(http_proxy)) == {
        "state": "enabled",
        "value": {
            "option": "manual",
            "scheme": "http",
            "proxy_server_name": "proxy.lan",
            "port": 3128,
            "auth": {"user": "user", "password": {"option": "explicit", "password": "******"}},
        },
    }


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_http_proxy_url_without_structured_form_is_rejected(clients: ClientRegistry) -> None:
    setup_site_data(clients)
    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": _slack_with_proxy(
            {"state": "enabled", "value": {"option": "url", "url": "ftp://user:pw@proxy.lan:21"}}
        ),
    }
    del config["notification_method"]["notification_bulking"]

    clients.RuleNotification.create(rule_config=config, expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


@pytest.mark.parametrize(
    "manual_proxy",
    [
        pytest.param(
            {"option": "manual", "scheme": "ftp", "proxy_server_name": "proxy.lan", "port": 21},
            id="unsupported scheme",
        ),
        pytest.param(
            {"option": "manual", "scheme": "http", "proxy_server_name": "proxy.lan", "port": 0},
            id="invalid port",
        ),
        pytest.param(
            {
                "option": "manual",
                "scheme": "http",
                "proxy_server_name": "proxy.lan",
                "port": 3128,
                "auth": {"user": "user"},
            },
            id="missing password",
        ),
    ],
)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_invalid_manual_http_proxy_400(
    clients: ClientRegistry,
    manual_proxy: Mapping[str, object],
) -> None:
    setup_site_data(clients)
    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": _slack_with_proxy({"state": "enabled", "value": manual_proxy}),
    }
    del config["notification_method"]["notification_bulking"]
    clients.RuleNotification.create(rule_config=config, expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


invalid_pushover_keys = [
    "TwentyNineCharacters123456789",
    "FortyOneCharacters12345678901234567899012",
    "Between30&40But_Not_all_Letters/Numbers",
]


@pytest.mark.parametrize("invalid_key", invalid_pushover_keys)
def test_pushover_key_regex(
    clients: ClientRegistry,
    invalid_key: str,
) -> None:
    push_over_plugin: API_PushOverData = {
        "plugin_name": "pushover",
        "api_key": {"option": "explicit", "key": invalid_key},
        "user_group_key": invalid_key,
        "url_prefix_for_links_to_checkmk": {
            "state": "enabled",
            "value": {"option": "automatic", "schema": "http"},
        },
        "http_proxy": {
            "state": "enabled",
            "value": {"option": "environment"},
        },
        "priority": {
            "state": "enabled",
            "value": {"level": "low"},
        },
        "sound": {
            "state": "enabled",
            "value": "cosmic",
        },
    }

    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": push_over_plugin,
    }

    r = clients.RuleNotification.create(rule_config=config, expect_ok=False)
    r.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert r.json["fields"]["rule_config"]["notification_method"]["notify_plugin"][
        "plugin_params"
    ] == {
        "api_key": {"key": [f"'{invalid_key}' does not match pattern '^[a-zA-Z0-9]{{30,40}}$'."]},
        "user_group_key": [f"'{invalid_key}' does not match pattern '^[a-zA-Z0-9]{{30,40}}$'."],
    }


service_now: API_ServiceNowData = {
    "plugin_name": "servicenow",
    "servicenow_url": "https://service_now_url_test",
    "http_proxy": {
        "state": "enabled",
        "value": {
            "option": "manual",
            "scheme": "http",
            "proxy_server_name": "http_proxy_test_url",
            "port": 80,
        },
    },
    "auth": {
        "option": "explicit_password",
        "username": "user_username",
        "password": "user_password",
    },
    "use_site_id_prefix": {
        "state": "enabled",
        "value": "use_site_id",
    },
    "optional_timeout": {
        "state": "enabled",
        "value": "13",
    },
    "management_type": {},
}

service_now_incident: MgmtTypeIncidentAPI = {
    "option": "incident",
    "params": {
        "caller": "",
        "host_description": {
            "state": "disabled",
        },
        "host_short_description": {
            "state": "disabled",
        },
        "impact": {
            "state": "disabled",
        },
        "service_description": {
            "state": "disabled",
        },
        "service_short_description": {
            "state": "disabled",
        },
        "state_acknowledgement": {"state": "enabled", "value": {"start_integer": 4}},
        "state_downtime": {"state": "enabled", "value": {"start_integer": 1, "end_integer": 2}},
        "state_recovery": {"state": "enabled", "value": {"start_integer": 3}},
        "urgency": {
            "state": "disabled",
        },
    },
}


def incident_states() -> list[MgmtTypeIncidentParamsAPI]:
    d: list[MgmtTypeIncidentParamsAPI] = []
    for n, predefined_state in enumerate(list(get_args(IncidentStateStr))):
        d.append(
            MgmtTypeIncidentParamsAPI(
                state_acknowledgement=AckStateAPI(
                    state="enabled",
                    value={"start_predefined": predefined_state},
                ),
            ),
        )
        d.append(
            MgmtTypeIncidentParamsAPI(
                state_acknowledgement=AckStateAPI(
                    state="enabled",
                    value={"start_integer": n},
                ),
            ),
        )
        d.append(
            MgmtTypeIncidentParamsAPI(
                state_downtime=DowntimeStateAPI(
                    state="enabled",
                    value={
                        "start_predefined": predefined_state,
                        "end_predefined": predefined_state,
                    },
                ),
            ),
        )
        d.append(
            MgmtTypeIncidentParamsAPI(
                state_downtime=DowntimeStateAPI(
                    state="enabled",
                    value={"start_integer": n, "end_integer": n},
                ),
            ),
        )
        d.append(
            MgmtTypeIncidentParamsAPI(
                state_recovery=RecoveryStateIncidentAPI(
                    state="enabled",
                    value={"start_predefined": predefined_state},
                ),
            ),
        )
        d.append(
            MgmtTypeIncidentParamsAPI(
                state_recovery=RecoveryStateIncidentAPI(
                    state="enabled",
                    value={"start_integer": n},
                ),
            ),
        )
    return d


@pytest.mark.parametrize("mgmt_type_data", incident_states())
def test_service_now_management_incident_types_200(
    clients: ClientRegistry,
    mgmt_type_data: MgmtTypeIncidentParamsAPI,
) -> None:
    service_now["management_type"] = service_now_incident
    service_now["management_type"]["params"].update(mgmt_type_data)  # type: ignore[typeddict-item]
    config = notification_rule_request_example()
    del config["notification_method"]["notification_bulking"]
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": service_now,
    }
    r1 = clients.RuleNotification.create(rule_config=config)
    notify_plugin = r1.json["extensions"]["rule_config"]["notification_method"]["notify_plugin"]
    assert notify_plugin["plugin_params"]["management_type"] == service_now["management_type"]


service_now_case: MgmtTypeCaseAPI = {
    "option": "case",
    "params": {
        "host_description": {
            "state": "disabled",
        },
        "host_short_description": {
            "state": "disabled",
        },
        "service_description": {
            "state": "disabled",
        },
        "service_short_description": {
            "state": "disabled",
        },
        "state_recovery": {"state": "enabled", "value": {"start_integer": 3}},
        "priority": {
            "state": "disabled",
        },
    },
}


def case_states() -> list[MgmtTypeCaseParamsAPI]:
    d: list[MgmtTypeCaseParamsAPI] = []
    for n, predefined_state in enumerate(list(get_args(CaseStateStr))):
        d.append(
            MgmtTypeCaseParamsAPI(
                state_recovery=RecoveryStateCaseAPI(
                    state="enabled",
                    value={"start_predefined": predefined_state},
                ),
            ),
        )
        d.append(
            MgmtTypeCaseParamsAPI(
                state_recovery=RecoveryStateCaseAPI(
                    state="enabled",
                    value={"start_integer": n},
                ),
            ),
        )
    return d


@pytest.mark.parametrize("mgmt_type_data", case_states())
def test_service_now_management_case_types_200(
    clients: ClientRegistry,
    mgmt_type_data: MgmtTypeCaseParamsAPI,
) -> None:
    service_now["management_type"] = service_now_case
    service_now["management_type"]["params"].update(mgmt_type_data)  # type: ignore[typeddict-item]
    config = notification_rule_request_example()
    del config["notification_method"]["notification_bulking"]
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": service_now,
    }
    r1 = clients.RuleNotification.create(rule_config=config)
    notify_plugin = r1.json["extensions"]["rule_config"]["notification_method"]["notify_plugin"]
    assert notify_plugin["plugin_params"]["management_type"] == service_now["management_type"]


def config_with_bulk(plugin: PluginType) -> APINotificationRule:
    config = notification_rule_request_example()
    notification_bulking: NotificationBulkingAPIValueType = {
        "state": "enabled",
        "value": bulking_method_test_data[0],
    }
    config["notification_method"]["notification_bulking"] = notification_bulking

    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": plugin,
    }
    return config


def plugin_with_bulking(
    bulking: Literal["allowed", "not_allowed"],
) -> Iterator[APINotificationRule]:
    notification_scripts = load_notification_scripts()
    is_community = version.edition(paths.omd_root) is version.Edition.COMMUNITY
    nonfree_plugins = {"jira_issues", "servicenow"}
    plugins: list[str] = []
    for plugin in plugin_test_data:
        if is_community and plugin["plugin_name"] in nonfree_plugins:
            continue
        if plugin["plugin_name"] not in plugins:
            if bulking == "allowed":
                if notification_scripts[plugin["plugin_name"]]["bulk"]:
                    yield config_with_bulk(plugin)
                    plugins.append(plugin["plugin_name"])
                continue

            if not notification_scripts[plugin["plugin_name"]]["bulk"]:
                yield config_with_bulk(plugin)
                plugins.append(plugin["plugin_name"])


_SLACK_URL = "https://hooks.slack.com/services/sorry/not/real"


def _slack_rule(webhook_url: Mapping[str, str]) -> APINotificationRule:
    return _rule_with_plugin({"plugin_name": "slack", "webhook_url": webhook_url})


def _webhook_url(rule_config: Mapping[str, Any]) -> object:
    return rule_config["notification_method"]["notify_plugin"]["plugin_params"]["webhook_url"]


def _stored_slack_webhook_url() -> object:
    (rule,) = NotificationRuleConfigFile().load_for_reading()
    _plugin, parameter_id = rule["notify_plugin"]
    parameter = NotificationParameterConfigFile().load_for_reading()["slack"][parameter_id]  # type: ignore[index]
    return parameter["parameter_properties"]["webhook_url"]  # type: ignore[typeddict-item]


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_rules_are_returned_with_secrets_masked(clients: ClientRegistry) -> None:
    rule_id = clients.RuleNotification.create(
        rule_config=_slack_rule({"option": "explicit", "url": _SLACK_URL})
    ).json["id"]

    masked = {"option": "explicit", "url": "******"}
    assert (
        _webhook_url(clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"])
        == masked
    )
    assert [
        _webhook_url(rule["extensions"]["rule_config"])
        for rule in clients.RuleNotification.get_all().json["value"]
    ] == [masked]


def _stored_notify_plugin() -> NotifyPlugin:
    (rule,) = NotificationRuleConfigFile().load_for_reading()
    return rule["notify_plugin"]


def _stored_parameter_properties() -> object:
    plugin_name, parameter_id = _stored_notify_plugin()
    parameters = NotificationParameterConfigFile().load_for_reading()[plugin_name]
    return parameters[parameter_id]["parameter_properties"]  # type: ignore[index]


@pytest.mark.parametrize("plugin_data", plugin_test_data)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_rule_sent_back_unchanged_keeps_saved_parameters(
    clients: ClientRegistry,
    plugin_data: PluginType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_site_data(clients)
    monkeypatch.setattr(
        "cmk.gui.fields.custom_fields._global_proxy_choices",
        lambda: [("some_proxy_id")],
    )
    rule_config = _rule_with_plugin(plugin_data)
    if plugin_data["plugin_name"] not in ("mail", "asciimail"):
        del rule_config["notification_method"]["notification_bulking"]
    rule_id = clients.RuleNotification.create(rule_config=rule_config).json["id"]
    notify_plugin = _stored_notify_plugin()
    saved = _stored_parameter_properties()

    returned = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    clients.RuleNotification.edit(rule_id=rule_id, rule_config=returned)

    assert _stored_notify_plugin() == notify_plugin
    assert _stored_parameter_properties() == saved


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_rule_sent_with_new_secret_replaces_saved_secret(clients: ClientRegistry) -> None:
    rule_id = clients.RuleNotification.create(
        rule_config=_slack_rule({"option": "explicit", "url": _SLACK_URL})
    ).json["id"]

    clients.RuleNotification.edit(
        rule_id=rule_id,
        rule_config=_slack_rule({"option": "explicit", "url": f"{_SLACK_URL}/new"}),
    )

    assert f"{_SLACK_URL}/new" in str(_stored_slack_webhook_url())


def test_create_rule_with_masked_secret_400(clients: ClientRegistry) -> None:
    resp = clients.RuleNotification.create(
        rule_config=_slack_rule({"option": "explicit", "url": "******"}), expect_ok=False
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["title"] == "Masked secret"


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_edit_rule_to_other_method_with_masked_secret_400(clients: ClientRegistry) -> None:
    rule_id = clients.RuleNotification.create(
        rule_config=_slack_rule({"option": "explicit", "url": _SLACK_URL})
    ).json["id"]

    resp = clients.RuleNotification.edit(
        rule_id=rule_id,
        rule_config=_rule_with_plugin(
            {"plugin_name": "msteams", "webhook_url": {"option": "explicit", "url": "******"}}
        ),
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["title"] == "Masked secret"


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_masked_secret_over_a_password_store_reference_400(clients: ClientRegistry) -> None:
    setup_site_data(clients)
    rule_id = _create_pushover_rule(clients, {"option": "store", "store_id": "some_store_id"})

    resp = clients.RuleNotification.edit(
        rule_id=rule_id,
        rule_config=_pushover_rule({"option": "explicit", "key": "******"}),
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["title"] == "Masked secret"


@pytest.fixture
def custom_plugin_with_password(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    monkeypatch.setattr(
        "cmk.gui.openapi.endpoints.notification_rules.request_schemas.user_script_choices",
        lambda what: [("my_password_plugin", "info")],  # noqa: ARG005
    )
    notification_parameter_registry.register(
        NotificationParameter(
            ident="my_password_plugin",
            spec=lambda: Dictionary(elements=[]),
            form_spec=lambda: form_specs.Dictionary(
                elements={
                    "password": form_specs.DictElement(
                        parameter_form=form_specs.Password(), required=True
                    )
                }
            ),
        )
    )
    yield
    notification_parameter_registry.unregister("my_password_plugin")


def _rule_with_custom_password(password: str) -> APINotificationRule:
    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_CUSTOM_PARAMS,
        "plugin_params": cast(
            APIPluginDict,
            {
                "plugin_name": "my_password_plugin",
                "password": ["cmk_postprocessed", "explicit_password", ["uuid1234", password]],
            },
        ),
    }
    return config


@pytest.mark.usefixtures("mock_password_file_regeneration", "custom_plugin_with_password")
def test_password_of_custom_plugin_is_masked(clients: ClientRegistry) -> None:
    rule_id = clients.RuleNotification.create(
        rule_config=_rule_with_custom_password("s3crit")
    ).json["id"]

    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]

    assert rule_config["notification_method"]["notify_plugin"]["plugin_params"]["password"] == [
        "cmk_postprocessed",
        "explicit_password",
        ["uuid1234", "******"],
    ]


@pytest.mark.usefixtures("mock_password_file_regeneration", "custom_plugin_with_password")
def test_masked_password_of_custom_plugin_keeps_saved_password(clients: ClientRegistry) -> None:
    rule_id = clients.RuleNotification.create(
        rule_config=_rule_with_custom_password("s3crit")
    ).json["id"]

    clients.RuleNotification.edit(rule_id=rule_id, rule_config=_rule_with_custom_password("******"))

    (rule,) = NotificationRuleConfigFile().load_for_reading()
    _plugin, parameter_id = rule["notify_plugin"]
    stored = str(
        NotificationParameterConfigFile().load_for_reading()["my_password_plugin"][parameter_id]  # type: ignore[index]
    )
    assert "s3crit" in stored
    assert "******" not in stored


def _rule_with_plugin(plugin: Mapping[str, object]) -> APINotificationRule:
    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": cast(PluginType, plugin),
    }
    return config


def _rule_with_service_now(management_type: Mapping[str, object]) -> APINotificationRule:
    return _rule_with_plugin(
        {
            "plugin_name": "servicenow",
            "servicenow_url": "https://service_now_url_test",
            "auth": {
                "option": "explicit_password",
                "username": "user_username",
                "password": "user_password",
            },
            "management_type": management_type,
        }
    )


def _rule_with_time_period_bulking() -> APINotificationRule:
    config = notification_rule_request_example()
    config["notification_method"]["notification_bulking"] = {
        "state": "enabled",
        "value": {
            "when_to_bulk": "timeperiod",
            "params": {
                "time_period": "24X7",
                "subject_for_bulk_notifications": {"state": "disabled"},
                "max_bulk_size": 222,
                "notification_bulks_based_on": ["host"],
                "bulk_outside_timeperiod": {"state": "disabled"},
            },
        },
    }
    return config


def _rule_matching_event_console_alerts() -> APINotificationRule:
    config = notification_rule_request_example()
    config["conditions"]["event_console_alerts"] = {
        "state": "enabled",
        "value": {
            "match_type": "match_only_event_console_alerts",
            "values": {
                "match_rule_ids": {"state": "disabled"},
                "match_syslog_priority": {"state": "disabled"},
                "match_syslog_facility": {"state": "disabled"},
                "match_event_comment": {"state": "disabled"},
            },
        },
    }
    return config


def _with_value_at(
    config: APINotificationRule, path: Sequence[str], value: object
) -> APINotificationRule:
    rule_config = deepcopy(config)
    *parents, field = path
    node = cast(dict[str, object], rule_config)
    for key in parents:
        node = cast(dict[str, object], node[key])
    node[field] = value
    return rule_config


def _error_at(path: Sequence[str], error: object) -> object:
    for key in reversed(path):
        error = {key: error}
    return error


_PLUGIN_PARAMS = ("notification_method", "notify_plugin", "plugin_params")
_MANAGEMENT_TYPE_PARAMS = (*_PLUGIN_PARAMS, "management_type", "params")


def _assert_checkbox_value_required(
    clients: ClientRegistry, config: APINotificationRule, path: Sequence[str]
) -> None:
    rule_config = _with_value_at(config, path, {"state": "enabled"})

    resp = clients.RuleNotification.create(rule_config=rule_config, expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["fields"]["rule_config"] == _error_at(
        path, {"value": ["Missing data for required field."]}
    )


@pytest.mark.parametrize(
    "condition",
    [
        # The event type conditions are not listed, they fall back to a default value
        "match_sites",
        "match_folder",
        "match_host_tags",
        "match_host_labels",
        "match_host_groups",
        "match_hosts",
        "match_exclude_hosts",
        "match_service_labels",
        "match_service_groups",
        "match_exclude_service_groups",
        "match_service_groups_regex",
        "match_exclude_service_groups_regex",
        "match_services",
        "match_exclude_services",
        "match_check_types",
        "match_plugin_output",
        "match_contact_groups",
        "match_service_levels",
        "match_only_during_time_period",
        "restrict_to_notification_numbers",
        "throttle_periodic_notifications",
        "match_notification_comment",
        "event_console_alerts",
    ],
)
def test_condition_enabled_without_value_400(clients: ClientRegistry, condition: str) -> None:
    _assert_checkbox_value_required(
        clients, notification_rule_request_example(), ("conditions", condition)
    )


@pytest.mark.parametrize("field", ["match_syslog_priority", "match_syslog_facility"])
def test_event_console_alert_field_enabled_without_value_400(
    clients: ClientRegistry, field: str
) -> None:
    _assert_checkbox_value_required(
        clients,
        _rule_matching_event_console_alerts(),
        ("conditions", "event_console_alerts", "value", "values", field),
    )


@pytest.mark.parametrize(
    "field",
    [
        "the_following_users",
        "members_of_contact_groups",
        "explicit_email_addresses",
        "restrict_by_contact_groups",
        "restrict_by_custom_macros",
    ],
)
def test_contact_selection_enabled_without_value_400(clients: ClientRegistry, field: str) -> None:
    _assert_checkbox_value_required(
        clients, notification_rule_request_example(), ("contact_selection", field)
    )


def test_notification_bulking_enabled_without_value_400(clients: ClientRegistry) -> None:
    _assert_checkbox_value_required(
        clients,
        notification_rule_request_example(),
        ("notification_method", "notification_bulking"),
    )


def test_bulk_outside_timeperiod_enabled_without_value_400(clients: ClientRegistry) -> None:
    _assert_checkbox_value_required(
        clients,
        _rule_with_time_period_bulking(),
        (
            "notification_method",
            "notification_bulking",
            "value",
            "params",
            "bulk_outside_timeperiod",
        ),
    )


@pytest.mark.parametrize(
    "field",
    [
        "from_details",
        "reply_to",
        "subject_for_host_notifications",
        "subject_for_service_notifications",
        "insert_html_section_between_body_and_table",
        "url_prefix_for_links_to_checkmk",
        "enable_sync_smtp",
    ],
)
def test_mail_param_enabled_without_value_400(clients: ClientRegistry, field: str) -> None:
    _assert_checkbox_value_required(
        clients, _rule_with_plugin({"plugin_name": "mail"}), (*_PLUGIN_PARAMS, field)
    )


def test_mkeventd_syslog_facility_enabled_without_value_400(clients: ClientRegistry) -> None:
    _assert_checkbox_value_required(
        clients,
        _rule_with_plugin({"plugin_name": "mkeventd"}),
        (*_PLUGIN_PARAMS, "syslog_facility_to_use"),
    )


def test_slack_http_proxy_enabled_without_value_400(clients: ClientRegistry) -> None:
    _assert_checkbox_value_required(
        clients,
        _rule_with_plugin(
            {"plugin_name": "slack", "webhook_url": {"option": "explicit", "url": "http://abc.com"}}
        ),
        (*_PLUGIN_PARAMS, "http_proxy"),
    )


@pytest.mark.parametrize("field", ["responsible_teams", "actions", "tags"])
def test_opsgenie_issues_param_enabled_without_value_400(
    clients: ClientRegistry, field: str
) -> None:
    _assert_checkbox_value_required(
        clients,
        _rule_with_plugin(
            {"plugin_name": "opsgenie_issues", "api_key": {"option": "explicit", "key": "abcde"}}
        ),
        (*_PLUGIN_PARAMS, field),
    )


@pytest.mark.parametrize("field", ["responsible_teams", "additional_responders", "actions", "tags"])
def test_jsm_operations_param_enabled_without_value_400(
    clients: ClientRegistry, field: str
) -> None:
    _assert_checkbox_value_required(
        clients,
        _rule_with_plugin(
            {"plugin_name": "jsm_operations", "api_key": {"option": "explicit", "key": "abcde"}}
        ),
        (*_PLUGIN_PARAMS, field),
    )


@pytest.mark.parametrize("field", ["state_acknowledgement", "state_downtime", "state_recovery"])
def test_service_now_incident_state_enabled_without_value_400(
    clients: ClientRegistry, field: str
) -> None:
    _assert_checkbox_value_required(
        clients,
        _rule_with_service_now({"option": "incident", "params": {}}),
        (*_MANAGEMENT_TYPE_PARAMS, field),
    )


def test_service_now_case_state_recovery_enabled_without_value_400(
    clients: ClientRegistry,
) -> None:
    _assert_checkbox_value_required(
        clients,
        _rule_with_service_now({"option": "case", "params": {}}),
        (*_MANAGEMENT_TYPE_PARAMS, "state_recovery"),
    )


_START_STATE_REQUIRED = "At least one of 'start_predefined' or 'start_integer' is required."
_ANY_STATE_REQUIRED = (
    "At least one of 'start_predefined', 'start_integer', 'end_predefined' or "
    "'end_integer' is required."
)
_END_STATE = {"end_predefined": "resolved"}


@pytest.mark.parametrize(
    "management_type, field, states, error",
    [
        pytest.param(
            "incident", "state_acknowledgement", {}, _START_STATE_REQUIRED, id="incident_ack_empty"
        ),
        pytest.param(
            "incident",
            "state_acknowledgement",
            _END_STATE,
            _START_STATE_REQUIRED,
            id="incident_ack_end_only",
        ),
        pytest.param(
            "incident", "state_downtime", {}, _ANY_STATE_REQUIRED, id="incident_downtime_empty"
        ),
        pytest.param(
            "incident", "state_recovery", {}, _START_STATE_REQUIRED, id="incident_recovery_empty"
        ),
        pytest.param(
            "incident",
            "state_recovery",
            _END_STATE,
            _START_STATE_REQUIRED,
            id="incident_recovery_end_only",
        ),
        pytest.param("case", "state_recovery", {}, _START_STATE_REQUIRED, id="case_recovery_empty"),
    ],
)
def test_service_now_state_without_required_state_400(
    clients: ClientRegistry,
    management_type: str,
    field: str,
    states: Mapping[str, object],
    error: str,
) -> None:
    path = (*_MANAGEMENT_TYPE_PARAMS, field)
    rule_config = _with_value_at(
        _rule_with_service_now({"option": management_type, "params": {}}),
        path,
        {"state": "enabled", "value": states},
    )

    resp = clients.RuleNotification.create(rule_config=rule_config, expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["fields"]["rule_config"] == _error_at(path, {"value": [error]})


def _read_management_type_params(clients: ClientRegistry, rule_id: str) -> dict[str, object]:
    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    return cast(
        dict[str, object],
        rule_config["notification_method"]["notify_plugin"]["plugin_params"]["management_type"][
            "params"
        ],
    )


def test_service_now_downtime_state_with_end_only(clients: ClientRegistry) -> None:
    state_downtime = {"state": "enabled", "value": _END_STATE}
    rule_config = _with_value_at(
        _rule_with_service_now({"option": "incident", "params": {}}),
        (*_MANAGEMENT_TYPE_PARAMS, "state_downtime"),
        state_downtime,
    )

    rule_id = clients.RuleNotification.create(rule_config=rule_config).json["id"]

    assert _read_management_type_params(clients, rule_id)["state_downtime"] == state_downtime


@pytest.mark.parametrize(
    "stored_management_type, field, state",
    [
        pytest.param(
            ("incident", {"caller": "", "ack_state": {}}),
            "state_acknowledgement",
            {"state": "disabled"},
            id="incident_ack_empty",
        ),
        pytest.param(
            ("incident", {"caller": "", "dt_state": {}}),
            "state_downtime",
            {"state": "disabled"},
            id="incident_downtime_empty",
        ),
        pytest.param(
            ("incident", {"caller": "", "dt_state": {"end": ("predefined", "resolved")}}),
            "state_downtime",
            {"state": "enabled", "value": _END_STATE},
            id="incident_downtime_end_only",
        ),
        pytest.param(
            ("incident", {"caller": "", "recovery_state": {}}),
            "state_recovery",
            {"state": "disabled"},
            id="incident_recovery_empty",
        ),
        pytest.param(
            ("case", {"recovery_state": {}}),
            "state_recovery",
            {"state": "disabled"},
            id="case_recovery_empty",
        ),
    ],
)
def test_service_now_state_without_start_stored_by_the_setup_can_be_read(
    clients: ClientRegistry,
    stored_management_type: tuple[str, Mapping[str, object]],
    field: str,
    state: Mapping[str, object],
) -> None:
    rule_id = clients.RuleNotification.create(
        rule_config=_rule_with_service_now({"option": stored_management_type[0], "params": {}})
    ).json["id"]
    # The Setup stores a state without a start state if only its checkbox is ticked
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    for parameter in parameters["servicenow"].values():
        cast(dict[str, object], parameter["parameter_properties"])["mgmt_type"] = (
            stored_management_type
        )
    parameter_file.save(parameters, pprint_value=False)

    params = _read_management_type_params(clients, rule_id)

    assert params[field] == state


@pytest.mark.parametrize(
    "management_type, default_params",
    [
        pytest.param(
            "incident",
            {
                "caller": "",
                "host_description": {"state": "disabled"},
                "host_short_description": {"state": "disabled"},
                "impact": {"state": "disabled"},
                "service_description": {"state": "disabled"},
                "service_short_description": {"state": "disabled"},
                "state_acknowledgement": {"state": "disabled"},
                "state_downtime": {"state": "disabled"},
                "state_recovery": {"state": "disabled"},
                "urgency": {"state": "disabled"},
            },
            id="incident",
        ),
        pytest.param(
            "case",
            {
                "host_description": {"state": "disabled"},
                "host_short_description": {"state": "disabled"},
                "priority": {"state": "disabled"},
                "service_description": {"state": "disabled"},
                "service_short_description": {"state": "disabled"},
                "state_recovery": {"state": "disabled"},
            },
            id="case",
        ),
    ],
)
def test_service_now_management_type_without_params_uses_defaults(
    clients: ClientRegistry,
    management_type: str,
    default_params: Mapping[str, object],
) -> None:
    rule_config = _rule_with_service_now({"option": management_type})

    rule_id = clients.RuleNotification.create(rule_config=rule_config).json["id"]

    assert _read_management_type_params(clients, rule_id) == default_params


def test_enable_sync_smtp_with_empty_value_uses_defaults(clients: ClientRegistry) -> None:
    rule_config = _rule_with_plugin(
        {"plugin_name": "mail", "enable_sync_smtp": {"state": "enabled", "value": {}}}
    )

    rule_id = clients.RuleNotification.create(rule_config=rule_config).json["id"]

    stored = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    assert stored["notification_method"]["notify_plugin"]["plugin_params"]["enable_sync_smtp"] == {
        "state": "enabled",
        "value": {"auth": {"state": "disabled"}, "port": 25, "smarthosts": []},
    }


def _smtp_rule(auth: Mapping[str, object]) -> APINotificationRule:
    return _rule_with_plugin(
        {
            "plugin_name": "mail",
            "enable_sync_smtp": {
                "state": "enabled",
                "value": {
                    "auth": {"state": "enabled", "value": auth},
                    "port": 25,
                    "smarthosts": ["smtp.example.com"],
                },
            },
        }
    )


def _create_smtp_rule(clients: ClientRegistry, password: dict[str, str]) -> str:
    rule_config = _smtp_rule({"method": "plaintext", "user": "smtpuser", "password": password})
    return str(clients.RuleNotification.create(rule_config=rule_config).json["id"])


def _smtp_password(clients: ClientRegistry, rule_id: str) -> object:
    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    smtp = rule_config["notification_method"]["notify_plugin"]["plugin_params"]["enable_sync_smtp"]
    return smtp["value"]["auth"]["value"]["password"]


@pytest.mark.parametrize(
    "password, stored, returned",
    [
        pytest.param(
            {"option": "explicit", "password": "s3cret"},
            ("cmk_postprocessed", "explicit_password", (ANY, "s3cret")),
            {"option": "explicit", "password": "******"},
            id="explicit",
        ),
        pytest.param(
            {"option": "store", "store_id": "some_store_id"},
            ("cmk_postprocessed", "stored_password", ("some_store_id", "")),
            {"option": "store", "store_id": "some_store_id"},
            id="password store",
        ),
    ],
)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_smtp_password_is_stored_as_password_and_read_back(
    clients: ClientRegistry,
    password: dict[str, str],
    stored: tuple[object, ...],
    returned: dict[str, str],
) -> None:
    setup_site_data(clients)
    rule_id = _create_smtp_rule(clients, password)

    (parameter,) = NotificationParameterConfigFile().load_for_reading()["mail"].values()
    assert parameter["parameter_properties"]["smtp"]["auth"]["password"] == stored  # type: ignore[typeddict-item]
    assert _smtp_password(clients, rule_id) == returned


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_smtp_password_stored_as_text_is_masked(clients: ClientRegistry) -> None:
    rule_id = _create_smtp_rule(clients, {"option": "explicit", "password": "other"})
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    for parameter in parameters["mail"].values():
        parameter["parameter_properties"]["smtp"]["auth"]["password"] = "s3cret"  # type: ignore[typeddict-item]
    parameter_file.save(parameters, pprint_value=False)

    assert _smtp_password(clients, rule_id) == {"option": "explicit", "password": "******"}


@pytest.mark.parametrize(
    "auth",
    [
        pytest.param({"method": "plaintext", "user": "smtpuser"}, id="missing password"),
        pytest.param(
            {
                "method": "plaintext",
                "user": "smtpuser",
                "password": {"option": "store", "store_id": "unknown_store_id"},
            },
            id="unknown password store ID",
        ),
    ],
)
def test_smtp_password_that_cannot_be_used_400(
    clients: ClientRegistry, auth: Mapping[str, object]
) -> None:
    resp = clients.RuleNotification.create(rule_config=_smtp_rule(auth), expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "password" in str(resp.json["fields"])


def _smtp_settings(rule_config: Mapping[str, Any]) -> dict[str, Any]:
    plugin_params = rule_config["notification_method"]["notify_plugin"]["plugin_params"]
    return cast(dict[str, Any], plugin_params["enable_sync_smtp"]["value"])


def _stored_smtp_settings() -> Mapping[str, object]:
    return cast(Mapping[str, Mapping[str, object]], _stored_parameter_properties())["smtp"]


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_changed_smarthost_with_masked_password_400(clients: ClientRegistry) -> None:
    rule_id = _create_smtp_rule(clients, {"option": "explicit", "password": "s3cret"})
    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    _smtp_settings(rule_config)["smarthosts"] = ["smtp.attacker.example"]

    resp = clients.RuleNotification.edit(rule_id=rule_id, rule_config=rule_config, expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["title"] == "Masked secret"
    assert _stored_smtp_settings()["smarthosts"] == ["smtp.example.com"]


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_changed_smarthost_with_actual_password_is_saved(clients: ClientRegistry) -> None:
    rule_id = _create_smtp_rule(clients, {"option": "explicit", "password": "s3cret"})
    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    _smtp_settings(rule_config)["smarthosts"] = ["smtp2.example.com"]
    _smtp_settings(rule_config)["auth"]["value"]["password"] = {
        "option": "explicit",
        "password": "s3cret",
    }

    clients.RuleNotification.edit(rule_id=rule_id, rule_config=rule_config)

    assert _stored_smtp_settings()["smarthosts"] == ["smtp2.example.com"]


@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_changed_description_with_masked_password_keeps_saved_password(
    clients: ClientRegistry,
) -> None:
    rule_id = _create_smtp_rule(clients, {"option": "explicit", "password": "s3cret"})
    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    rule_config["rule_properties"]["description"] = "changed description"

    clients.RuleNotification.edit(rule_id=rule_id, rule_config=rule_config)

    assert _stored_smtp_settings()["auth"] == {
        "method": "plaintext",
        "user": "smtpuser",
        "password": ("cmk_postprocessed", "explicit_password", (ANY, "s3cret")),
    }


def _create_pagerduty_rule(clients: ClientRegistry, integration_key: dict[str, str]) -> str:
    rule_config = _rule_with_plugin(
        {
            "plugin_name": "pagerduty",
            "integration_key": integration_key,
        }
    )
    return str(clients.RuleNotification.create(rule_config=rule_config).json["id"])


def _pagerduty_integration_key(clients: ClientRegistry, rule_id: str) -> object:
    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    return rule_config["notification_method"]["notify_plugin"]["plugin_params"]["integration_key"]


def _set_stored_pagerduty_routing_key(routing_key: RoutingKeyType) -> None:
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    for parameter in parameters["pagerduty"].values():
        parameter["parameter_properties"]["routing_key"] = routing_key  # type: ignore[typeddict-unknown-key]
    parameter_file.save(parameters, pprint_value=False)


@pytest.mark.parametrize(
    "integration_key, stored, returned",
    [
        pytest.param(
            {"option": "explicit", "key": "mykey"},
            ("cmk_postprocessed", "explicit_password", (ANY, "mykey")),
            {"option": "explicit", "key": "******"},
            id="explicit",
        ),
        pytest.param(
            {"option": "store", "store_id": "some_store_id"},
            ("cmk_postprocessed", "stored_password", ("some_store_id", "")),
            {"option": "store", "store_id": "some_store_id"},
            id="password store",
        ),
    ],
)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_pagerduty_integration_key_is_stored_as_password_and_read_back(
    clients: ClientRegistry,
    integration_key: dict[str, str],
    stored: tuple[object, ...],
    returned: dict[str, str],
) -> None:
    setup_site_data(clients)
    rule_id = _create_pagerduty_rule(clients, integration_key)

    (parameter,) = NotificationParameterConfigFile().load_for_reading()["pagerduty"].values()
    assert parameter["parameter_properties"]["routing_key"] == stored  # type: ignore[typeddict-item]
    assert _pagerduty_integration_key(clients, rule_id) == returned


@pytest.mark.parametrize(
    "routing_key, returned",
    [
        pytest.param(
            ("routing_key", "mykey"),
            {"option": "explicit", "key": "******"},
            id="explicit",
        ),
        pytest.param(
            ("store", "my_key"),
            {"option": "store", "store_id": "my_key"},
            id="password store",
        ),
    ],
)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_pagerduty_routing_key_in_old_format_is_masked(
    clients: ClientRegistry,
    routing_key: RoutingKeyType,
    returned: dict[str, str],
) -> None:
    rule_id = _create_pagerduty_rule(clients, {"option": "explicit", "key": "otherkey"})
    _set_stored_pagerduty_routing_key(routing_key)

    assert _pagerduty_integration_key(clients, rule_id) == returned


_OPSGENIE_PARAMS: Final = {
    "plugin_name": "opsgenie_issues",
    "api_key": {"option": "explicit", "key": "otherkey"},
}

_ILERT_PARAMS: Final = {
    "plugin_name": "ilert",
    "api_key": {"option": "explicit", "key": "otherkey"},
    "notification_priority": "HIGH",
    "custom_summary_for_host_alerts": "Host Alert",
    "custom_summary_for_service_alerts": "Service Alert",
}

_SPECTRUM_PARAMS: Final = {
    "plugin_name": "spectrum",
    "base_oid": "1.3.6.1.4.1.1234",
    "destination_ip": "127.0.0.1",
    "snmp_community": "othercommunity",
}

_JIRA_PARAMS: Final = {
    "plugin_name": "jira_issues",
    "jira_url": "https://test_jira_url.com/here",
    "auth": {"option": "explicit_password", "username": "user", "password": "otherpassword"},
    "project_id": "1234",
    "issue_type_id": "2345",
    "host_custom_id": "3456",
    "service_custom_id": "",
    "monitoring_url": "http://test_monitoring_url.com/here",
}

_JSM_OPERATIONS_PARAMS: Final = {
    "plugin_name": "jsm_operations",
    "api_key": {"option": "explicit", "key": "otherkey"},
}

_SERVICENOW_PARAMS: Final = {
    "plugin_name": "servicenow",
    "servicenow_url": "https://service_now_url_test",
    "auth": {"option": "explicit_password", "username": "user", "password": "otherpassword"},
    "management_type": {"option": "incident", "params": {}},
}

_MASKED_API_KEY: Final = {"option": "explicit", "key": "******"}

_MASKED_BASIC_AUTH: Final = {
    "option": "explicit_password",
    "username": "user",
    "password": "******",
}


@pytest.mark.parametrize(
    "plugin_params, field, stored, returned_field, returned",
    [
        pytest.param(
            _OPSGENIE_PARAMS,
            "password",
            ("password", "s3cret"),
            "api_key",
            _MASKED_API_KEY,
            id="OpsGenie, API key as text",
        ),
        pytest.param(
            _OPSGENIE_PARAMS,
            "password",
            ("explicit_password", "some_id", "s3cret"),
            "api_key",
            _MASKED_API_KEY,
            id="OpsGenie, API key in the format of 2.3 beta",
        ),
        pytest.param(
            _ILERT_PARAMS,
            "ilert_api_key",
            ("ilert_api_key", "s3cret"),
            "api_key",
            _MASKED_API_KEY,
            id="iLert, API key as text",
        ),
        pytest.param(
            _JIRA_PARAMS,
            "auth",
            ("auth_basic", {"username": "user", "password": ("password", "s3cret")}),
            "auth",
            _MASKED_BASIC_AUTH,
            id="Jira, password as text",
        ),
        pytest.param(
            _JIRA_PARAMS,
            "auth",
            ("auth_token", {"token": ("password", "s3cret")}),
            "auth",
            {"option": "explicit_token", "token": "******"},
            id="Jira, token as text",
        ),
        pytest.param(
            _JSM_OPERATIONS_PARAMS,
            "password",
            ("password", "s3cret"),
            "api_key",
            _MASKED_API_KEY,
            id="JSM Operations, API key as text",
        ),
        pytest.param(
            _SERVICENOW_PARAMS,
            "auth",
            ("auth_basic", {"username": "user", "password": ("password", "s3cret")}),
            "auth",
            _MASKED_BASIC_AUTH,
            id="ServiceNow, password as text",
        ),
        pytest.param(
            _SPECTRUM_PARAMS,
            "community",
            "s3cret",
            "snmp_community",
            "******",
            id="Spectrum, SNMP community as text",
        ),
    ],
)
def test_secret_in_old_format_is_masked(
    clients: ClientRegistry,
    plugin_params: Mapping[str, object],
    field: str,
    stored: object,
    returned_field: str,
    returned: object,
) -> None:
    rule_id = clients.RuleNotification.create(rule_config=_rule_with_plugin(plugin_params)).json[
        "id"
    ]
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    for parameter in parameters[str(plugin_params["plugin_name"])].values():
        parameter["parameter_properties"][field] = stored  # type: ignore[literal-required]
    parameter_file.save(parameters, pprint_value=False)

    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]

    assert (
        rule_config["notification_method"]["notify_plugin"]["plugin_params"][returned_field]
        == returned
    )


def test_jira_credentials_from_before_the_authentication_section_are_masked(
    clients: ClientRegistry,
) -> None:
    rule_id = clients.RuleNotification.create(rule_config=_rule_with_plugin(_JIRA_PARAMS)).json[
        "id"
    ]
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    for parameter in parameters["jira_issues"].values():
        properties = cast(dict[str, object], parameter["parameter_properties"])
        del properties["auth"]
        properties.update({"username": "user", "password": "s3cret"})
    parameter_file.save(parameters, pprint_value=False)

    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]

    assert rule_config["notification_method"]["notify_plugin"]["plugin_params"]["auth"] == (
        _MASKED_BASIC_AUTH
    )


@pytest.mark.parametrize(
    "show",
    [
        pytest.param(
            lambda clients, rule_id: clients.RuleNotification.get(rule_id, expect_ok=False),
            id="one rule",
        ),
        pytest.param(
            lambda clients, _rule_id: clients.RuleNotification.get_all(expect_ok=False),
            id="all rules",
        ),
    ],
)
def test_secret_in_unknown_format_is_not_returned(
    clients: ClientRegistry, show: Callable[[ClientRegistry, str], Response]
) -> None:
    rule_id = clients.RuleNotification.create(rule_config=_rule_with_plugin(_OPSGENIE_PARAMS)).json[
        "id"
    ]
    _save_opsgenie_api_key_in_unknown_format()

    response = show(clients, rule_id)

    response.assert_status_code(HTTPStatus.INTERNAL_SERVER_ERROR)
    assert rule_id in response.json["detail"]
    assert b"s3cret" not in (response.body or b"")


def test_rule_with_secret_in_unknown_format_is_repaired_by_sending_the_secret(
    clients: ClientRegistry,
) -> None:
    rule_id = clients.RuleNotification.create(rule_config=_rule_with_plugin(_OPSGENIE_PARAMS)).json[
        "id"
    ]
    _save_opsgenie_api_key_in_unknown_format()

    clients.RuleNotification.edit(rule_id=rule_id, rule_config=_rule_with_plugin(_OPSGENIE_PARAMS))

    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    assert rule_config["notification_method"]["notify_plugin"]["plugin_params"]["api_key"] == {
        "option": "explicit",
        "key": "******",
    }


def _save_opsgenie_api_key_in_unknown_format() -> None:
    parameter_file = NotificationParameterConfigFile()
    parameters = parameter_file.load_for_modification()
    for parameter in parameters["opsgenie_issues"].values():
        parameter["parameter_properties"]["password"] = ("unknown", "s3cret")  # type: ignore[arg-type, typeddict-unknown-key]
    parameter_file.save(parameters, pprint_value=False)


def _stored_pagerduty_routing_key() -> object:
    (rule,) = NotificationRuleConfigFile().load_for_reading()
    _plugin, parameter_id = rule["notify_plugin"]
    parameters = NotificationParameterConfigFile().load_for_reading()["pagerduty"]
    return parameters[parameter_id]["parameter_properties"]["routing_key"]  # type: ignore[index, typeddict-item]


@pytest.mark.parametrize(
    "routing_key, stored",
    [
        pytest.param(
            ("routing_key", "mykey"),
            ("cmk_postprocessed", "explicit_password", (ANY, "mykey")),
            id="explicit",
        ),
        pytest.param(
            ("store", "some_store_id"),
            ("cmk_postprocessed", "stored_password", ("some_store_id", "")),
            id="password store",
        ),
    ],
)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_pagerduty_routing_key_in_old_format_is_kept_when_written_back(
    clients: ClientRegistry, routing_key: RoutingKeyType, stored: tuple[object, ...]
) -> None:
    setup_site_data(clients)
    rule_id = _create_pagerduty_rule(clients, {"option": "explicit", "key": "otherkey"})
    _set_stored_pagerduty_routing_key(routing_key)

    rule_config = clients.RuleNotification.get(rule_id).json["extensions"]["rule_config"]
    clients.RuleNotification.edit(rule_id=rule_id, rule_config=rule_config)

    assert _stored_pagerduty_routing_key() == stored


@pytest.mark.parametrize(
    "plugin, url_field",
    [
        pytest.param({"plugin_name": "cisco_webex_teams"}, "webhook_url", id="cisco_webex_teams"),
        pytest.param(
            {
                "plugin_name": "jira_issues",
                "auth": {
                    "option": "explicit_password",
                    "username": "user_username",
                    "password": "user_password",
                },
                "host_custom_id": "3456",
                "service_custom_id": "",
                "monitoring_url": "http://test_monitoring_url.com/here",
            },
            "jira_url",
            id="jira_issues",
        ),
    ],
)
def test_plugin_without_url_400(
    clients: ClientRegistry,
    plugin: Mapping[str, object],
    url_field: str,
) -> None:
    rule_config = _rule_with_plugin(plugin)

    resp = clients.RuleNotification.create(rule_config=rule_config, expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["fields"]["rule_config"] == _error_at(
        (*_PLUGIN_PARAMS, url_field), ["Missing data for required field."]
    )


@pytest.mark.parametrize("config", list(plugin_with_bulking(bulking="allowed")))
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_bulking_200(
    clients: ClientRegistry,
    config: APINotificationRule,
) -> None:
    setup_site_data(clients)

    clients.RuleNotification.create(rule_config=config)


@pytest.mark.parametrize("config", list(plugin_with_bulking(bulking="not_allowed")))
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_bulking_400(
    clients: ClientRegistry,
    config: APINotificationRule,
) -> None:
    setup_site_data(clients)

    resp = clients.RuleNotification.create(
        rule_config=config,
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)

    plugin_name = config["notification_method"]["notify_plugin"]["plugin_params"]["plugin_name"]
    assert resp.json["title"] == "Building bulks is not allowed"
    assert (
        resp.json["detail"]
        == "The notification script %s does not allow building bulks." % plugin_name
    )


def test_create_notification_with_invalid_custom_plugin(
    clients: ClientRegistry,
) -> None:
    config = notification_rule_request_example()
    plugin_params: APIPluginDict = {
        "plugin_name": CustomPluginName("my_cool_plugin"),
    }
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_CUSTOM_PARAMS,
        "plugin_params": plugin_params,
    }

    resp = clients.RuleNotification.create(rule_config=config, expect_ok=False)
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)

    assert resp.json["fields"]["rule_config"]["notification_method"]["notify_plugin"] == {
        "plugin_params": {"_schema": ["my_cool_plugin does not exist"]}
    }


invalid_list_configs = [
    (
        {
            "params": ["param1", "param2", "param3"],
        },
        {
            "plugin_name": ["Missing data for required field."],
        },
    ),
    (
        {
            "plugin_name": "my_cool_plugin",
        },
        {
            "params": ["Missing data for required field."],
        },
    ),
    (
        {
            "plugin_name": "my_cool_plugin",
            "params": ["param1", "param2", "param3"],
            "extra_field": "extra",
        },
        {
            "extra_field": ["Unknown field."],
        },
    ),
]


@pytest.mark.parametrize("plugin_params, expected_error", invalid_list_configs)
def test_create_notification_custom_plugin_invalid_list_config(  # type: ignore[misc]
    clients: ClientRegistry,
    plugin_params: APIPluginList,
    expected_error: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.endpoints.notification_rules.request_schemas.user_script_choices",
        lambda what: [("my_cool_plugin", "info")],  # noqa: ARG005
    )

    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_CUSTOM_PARAMS,
        "plugin_params": plugin_params,
    }

    resp = clients.RuleNotification.create(rule_config=config, expect_ok=False)
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)

    assert (
        resp.json["fields"]["rule_config"]["notification_method"]["notify_plugin"]["plugin_params"]
        == expected_error
    )


def test_create_notification_custom_plugin_valid_list_config(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.endpoints.notification_rules.request_schemas.user_script_choices",
        lambda what: [("my_cool_plugin", "info")],  # noqa: ARG005
    )

    plugin_params: APIPluginList = {
        "plugin_name": CustomPluginName("my_cool_plugin"),
        "params": ["param1", "param2", "param3"],
    }

    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_CUSTOM_PARAMS,
        "plugin_params": plugin_params,
    }

    resp = clients.RuleNotification.create(rule_config=config)
    clients.RuleNotification.get(rule_id=resp.json["id"])


@pytest.fixture
def register_custom_plugin() -> Generator:
    register_notification_parameters(
        "my_cool_plugin",
        Dictionary(
            optional_keys=["originator", "list_of_strings", "test_dict", "test_int", "test_bool"],
            elements=[
                (
                    "user_key",
                    TextInput(
                        title="User Key",
                        size=40,
                        allow_empty=False,
                    ),
                ),
                (
                    "api_password",
                    TextInput(
                        title="API Password",
                        size=40,
                        allow_empty=False,
                    ),
                ),
                (
                    "originator",
                    TextInput(
                        title="Originator",
                        size=40,
                    ),
                ),
                ("list_of_strings", ListOfStrings(TextInput())),
                (
                    "test_dict",
                    Dictionary(
                        elements=[
                            (
                                "key1",
                                TextInput(),
                            ),
                            (
                                "key2",
                                TextInput(),
                            ),
                        ],
                    ),
                ),
                (
                    "test_int",
                    Integer(),
                ),
                ("test_bool", Checkbox()),
            ],
        ),
    )
    yield
    notification_parameter_registry.unregister("my_cool_plugin")


valid_dict_configs = [
    {
        "plugin_name": "my_cool_plugin",
        "user_key": "some_user_key",
        "api_password": "some_api_password",
    },
    {
        "plugin_name": "my_cool_plugin",
        "user_key": "some_user_key",
        "api_password": "some_api_password",
        "originator": "me",
    },
    {
        "plugin_name": "my_cool_plugin",
        "user_key": "some_user_key",
        "api_password": "some_api_password",
        "originator": "me",
        "list_of_strings": ["str1", "str2", "str3", "str4"],
    },
    {
        "plugin_name": "my_cool_plugin",
        "user_key": "some_user_key",
        "api_password": "some_api_password",
        "originator": "me",
        "list_of_strings": ["str1", "str2", "str3", "str4"],
        "test_dict": {"key1": "sometext", "key2": "somemoretext"},
    },
    {
        "plugin_name": "my_cool_plugin",
        "user_key": "some_user_key",
        "api_password": "some_api_password",
        "originator": "me",
        "list_of_strings": ["str1", "str2", "str3", "str4"],
        "test_dict": {"key1": "sometext", "key2": "somemoretext"},
        "test_int": 3,
    },
    {
        "plugin_name": "my_cool_plugin",
        "user_key": "some_user_key",
        "api_password": "some_api_password",
        "originator": "me",
        "list_of_strings": ["str1", "str2", "str3", "str4"],
        "test_dict": {"key1": "sometext", "key2": "somemoretext"},
        "test_bool": True,
    },
]


@pytest.mark.parametrize("plugin_params", valid_dict_configs)
@pytest.mark.usefixtures("register_custom_plugin")
def test_create_notification_custom_plugin_valid_dict_config(
    clients: ClientRegistry,
    plugin_params: APIPluginDict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.endpoints.notification_rules.request_schemas.user_script_choices",
        lambda what: [("my_cool_plugin", "info")],  # noqa: ARG005
    )

    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_CUSTOM_PARAMS,
        "plugin_params": plugin_params,
    }

    resp = clients.RuleNotification.create(rule_config=config)
    clients.RuleNotification.get(rule_id=resp.json["id"])


invalid_dict_configs = [
    (
        {
            "user_key": "some_user_key",
            "api_password": "some_api_password",
        },
        {"plugin_name": ["Missing data for required field."]},
    ),
    (
        {
            "plugin_name": "my_cool_plugin",
            "api_password": "some_api_password",
        },
        {"plugin_params": ["A required (sub-)field is missing."]},
    ),
    (
        {
            "plugin_name": "my_cool_plugin",
            "non_valid_key": "some_invalid_key",
            "user_key": "some_user_key",
            "api_password": "some_api_password",
        },
        {
            "plugin_params": [
                "Undefined key 'non_valid_key' in the dictionary. Allowed are user_key, api_password, originator, list_of_strings, test_dict, test_int, test_bool."
            ]
        },
    ),
    (
        {
            "plugin_name": "my_cool_plugin",
            "user_key": "some_user_key",
            "api_password": {"some_api_password": "pass", "non_valid_key": "some_invalid_key"},
        },
        {"plugin_params": ["The value must be of type str, but it has type dict"]},
    ),
]


@pytest.mark.parametrize("plugin_params, expected_error", invalid_dict_configs)
@pytest.mark.usefixtures("register_custom_plugin")
def test_create_notification_custom_plugin_invalid_dict_config(  # type: ignore[misc]
    clients: ClientRegistry,
    plugin_params: APIPluginDict,
    expected_error: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.endpoints.notification_rules.request_schemas.user_script_choices",
        lambda what: [("my_cool_plugin", "info")],  # noqa: ARG005
    )
    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_CUSTOM_PARAMS,
        "plugin_params": plugin_params,
    }

    resp = clients.RuleNotification.create(rule_config=config, expect_ok=False)
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)

    assert (
        resp.json["fields"]["rule_config"]["notification_method"]["notify_plugin"]["plugin_params"]
        == expected_error
    )


def setup_host_tags_on_site(clients: ClientRegistry) -> None:
    clients.HostTagGroup.create(
        ident="criticality",
        title="Criticality",
        help_text="",
        tags=[
            {"id": "prod", "title": "Productive system"},
            {"id": "critical", "title": "Business critical"},
            {"id": "test", "title": "Test system"},
            {"id": "offline", "title": "Do not monitor this host"},
        ],
    )

    clients.HostTagGroup.create(
        ident="networking",
        title="Networking Segment",
        help_text="",
        tags=[
            {"id": "lan", "title": "Local network (low latency)"},
            {"id": "wan", "title": "WAN (high latency)"},
            {"id": "dmz", "title": "DMZ (low latency, secure access)"},
        ],
    )

    test_data: dict[str, Any] = {
        "aux_tag_id": "aux_tag_id_1",
        "title": "aux_tag_1",
        "topic": "topic_1",
        "help": "HELP",
    }
    clients.AuxTag.create(tag_data=test_data)


def test_match_host_tags(clients: ClientRegistry) -> None:
    setup_host_tags_on_site(clients)
    config = notification_rule_request_example()
    config["conditions"]["match_host_tags"] = {
        "state": "enabled",
        "value": [
            {
                "tag_type": "aux_tag",
                "tag_id": TagID("aux_tag_id_1"),
                "operator": "is_set",
            },
            {
                "tag_type": "tag_group",
                "tag_group_id": "criticality",
                "operator": "is_not",
                "tag_id": TagID("prod"),
            },
            {
                "tag_type": "tag_group",
                "tag_group_id": "networking",
                "operator": "is_not",
                "tag_id": TagID("lan"),
            },
            {
                "tag_type": "tag_group",
                "tag_group_id": "agent",
                "operator": "is",
                "tag_id": TagID("cmk-agent"),
            },
            {
                "tag_type": "tag_group",
                "tag_group_id": "snmp_ds",
                "operator": "one_of",
                "tag_ids": [TagID("snmp-v1"), TagID("no-snmp"), TagID("snmp-v2")],
            },
            {
                "tag_type": "tag_group",
                "tag_group_id": "address_family",
                "operator": "none_of",
                "tag_ids": [TagID("ip-v4-only"), TagID("ip-v4v6")],
            },
        ],
    }

    resp = clients.RuleNotification.create(rule_config=config)
    assert resp.json["extensions"]["rule_config"] == config


@pytest.mark.parametrize(
    "operator, missing_field",
    [
        pytest.param("is", "tag_id", id="is without tag_id"),
        pytest.param("is_not", "tag_id", id="is_not without tag_id"),
        pytest.param("one_of", "tag_ids", id="one_of without tag_ids"),
        pytest.param("none_of", "tag_ids", id="none_of without tag_ids"),
    ],
)
def test_tag_group_condition_without_tags_is_rejected(
    clients: ClientRegistry, operator: TagGroupOperator, missing_field: str
) -> None:
    config = notification_rule_request_example()
    config["conditions"]["match_host_tags"] = {
        "state": "enabled",
        "value": [
            cast(
                TagGroupIsOrIsNot | TagGroupOneOfOrNoneOf,
                {"tag_type": "tag_group", "tag_group_id": "agent", "operator": operator},
            )
        ],
    }

    resp = clients.RuleNotification.create(rule_config=config, expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["fields"]["rule_config"]["conditions"]["match_host_tags"]["value"]["0"] == {
        missing_field: ["Missing data for required field."]
    }


@pytest.mark.parametrize("plugin", [plugin_test_data[8], plugin_test_data[14]])
@pytest.mark.parametrize(
    "auth_method, returned_auth",
    [
        pytest.param(
            {"option": "explicit_password", "username": "a_user_name", "password": "_!$%@w&*@"},
            {"option": "explicit_password", "username": "a_user_name", "password": "******"},
            id="explicit password",
        ),
        pytest.param(
            {"option": "password_store_id", "username": "a_user_name", "store_id": "some_store_id"},
            {"option": "password_store_id", "username": "a_user_name", "store_id": "some_store_id"},
            id="stored password",
        ),
        pytest.param(
            {"option": "explicit_token", "token": "some_token"},
            {"option": "explicit_token", "token": "******"},
            id="explicit token",
        ),
        pytest.param(
            {"option": "token_store_id", "store_id": "some_store_id"},
            {"option": "token_store_id", "store_id": "some_store_id"},
            id="stored token",
        ),
    ],
)
@pytest.mark.usefixtures("mock_password_file_regeneration")
def test_create_rules_with_basic_and_token_auth(
    clients: ClientRegistry,
    plugin: API_JiraData | API_ServiceNowData,
    auth_method: API_ExplicitToken | API_StoreToken | API_BasicAuthExplicit | API_BasicAuthStore,
    returned_auth: Mapping[str, str],
) -> None:
    setup_site_data(clients)
    plugin["auth"] = auth_method
    config = notification_rule_request_example()
    del config["notification_method"]["notification_bulking"]
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_PARAMS,
        "plugin_params": plugin,
    }
    r1 = clients.RuleNotification.create(rule_config=config)
    notify_plugin = r1.json["extensions"]["rule_config"]["notification_method"]["notify_plugin"]
    assert notify_plugin["plugin_params"]["auth"] == returned_auth


def test_forbid_explicit_email_addresses_in_a_create_notification_request_in_cloud(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that explicit_email_addresses field is forbidden in CLOUD edition."""
    monkeypatch.setattr(
        "cmk.gui.openapi.endpoints.notification_rules.request_schemas.version.edition",
        lambda _: version.Edition.CLOUD,
    )

    config = notification_rule_request_example()
    config["contact_selection"]["explicit_email_addresses"] = {
        "state": "enabled",
        "value": ["test@example.com"],
    }

    resp = clients.RuleNotification.create(rule_config=config, expect_ok=False)
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)

    assert "explicit_email_addresses" in resp.json["fields"]["rule_config"]["contact_selection"]
    assert (
        "not allowed in the Cloud edition"
        in resp.json["fields"]["rule_config"]["contact_selection"]["explicit_email_addresses"][0]
    )


def test_explicit_email_addresses_disabled_in_cloud(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that explicit_email_addresses field is disabled in Cloud edition."""
    monkeypatch.setattr(
        "cmk.gui.openapi.endpoints.notification_rules.request_schemas.version.edition",
        lambda _: version.Edition.CLOUD,
    )

    config = notification_rule_request_example()
    del config["contact_selection"]["explicit_email_addresses"]

    resp = clients.RuleNotification.create(rule_config=config)
    assert (
        "explicit_email_addresses"
        not in resp.json["extensions"]["rule_config"]["contact_selection"]
    )


@pytest.mark.parametrize("edition", [e for e in version.Edition if e != version.Edition.CLOUD])
def test_explicit_email_addresses_allowed_in_non_cloud_editions(
    clients: ClientRegistry,
    edition: version.Edition,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that explicit_email_addresses field is allowed in all non-CLOUD editions."""
    monkeypatch.setattr(
        "cmk.gui.openapi.endpoints.notification_rules.request_schemas.version.edition",
        lambda _: edition,
    )

    config = notification_rule_request_example()
    config["contact_selection"]["explicit_email_addresses"] = {
        "state": "enabled",
        "value": ["test@example.com"],
    }

    resp = clients.RuleNotification.create(rule_config=config)
    assert (
        resp.json["extensions"]["rule_config"]["contact_selection"]["explicit_email_addresses"][
            "state"
        ]
        == "enabled"
    )


@pytest.mark.parametrize(
    "plugin",
    [
        HTMLMailPluginCreate().load({"plugin_name": "mail"}),
        AsciiMailPluginCreate().load({"plugin_name": "asciimail"}),
        CiscoWebexPluginCreate().load(
            {
                "plugin_name": "cisco_webex",
                "webhook_url": {"option": "explicit", "url": "http://abc.com"},
            }
        ),
        IlertPluginCreate().load(
            {
                "plugin_name": "ilert",
                "api_key": {"option": "explicit", "key": "abcde"},
                "notification_priority": "HIGH",
                "custom_summary_for_host_alerts": "$NOTIFICATIONTYPE$ Host Alert: $HOSTNAME$ is $HOSTSTATE$ - $HOSTOUTPUT$",
                "custom_summary_for_service_alerts": "$NOTIFICATIONTYPE$ Service Alert: $HOSTALIAS$/$SERVICEDESC$ is $SERVICESTATE$ - $SERVICEOUTPUT$",
            }
        ),
        JiraPluginCreate().load(
            {
                "plugin_name": "jira_issues",
                "jira_url": "https://test_jira_url.com/here",
                "auth": {
                    "option": "explicit_password",
                    "username": "user_username",
                    "password": "user_password",
                },
                "host_custom_id": "3456",
                "service_custom_id": "",
                "monitoring_url": "http://test_monitoring_url.com/here",
            },
        ),
        MkEventDPluginCreate().load({"plugin_name": "mkeventd"}),
        MSTeamsPluginCreate().load(
            {
                "plugin_name": "msteams",
                "webhook_url": {"option": "explicit", "url": "http://abc.com"},
            },
        ),
        OpsGeniePluginCreate().load(
            {
                "plugin_name": "opsgenie_issues",
                "api_key": {"option": "explicit", "key": "abcde"},
            },
        ),
        PagerDutyPluginCreate().load(
            {
                "plugin_name": "pagerduty",
                "integration_key": {"option": "explicit", "key": "abcde"},
            },
        ),
        PushOverPluginCreate().load(
            {
                "plugin_name": "pushover",
                "api_key": {"option": "explicit", "key": "azGDORePK8gMaC0QOYAMyEEuzJnyUi"},
                "user_group_key": "azGDORePK8gMaC0QOYAMyEEuzJnyUi",
            }
        ),
        ServiceNowPluginCreate().load(
            {
                "plugin_name": "servicenow",
                "servicenow_url": "https://service_now_url_test",
                "auth": {
                    "option": "explicit_password",
                    "username": "user_username",
                    "password": "user_password",
                },
            }
        ),
        Signl4PluginCreate().load(
            {
                "plugin_name": "signl4",
                "team_secret": {
                    "option": "explicit",
                    "secret": "explicit_team_secret",
                },
            },
        ),
        SlackPluginCreate().load(
            {
                "plugin_name": "slack",
                "webhook_url": {"option": "explicit", "url": "http://abc.com"},
            },
        ),
        SMSAPIPluginCreate().load(
            {
                "plugin_name": "sms_api",
                "modem_url": "https://teltonika.com",
                "username": "test_username",
                "user_password": {
                    "option": "explicit",
                    "password": "test_password",
                },
            },
        ),
        SMSPluginBase().load({"plugin_name": "sms"}),
        SpectrumPluginBase().load(
            {
                "plugin_name": "spectrum",
                "destination_ip": "127.0.0.1",
                "snmp_community": "abcde",
            },
        ),
        VictoropsPluginCreate().load(
            {
                "plugin_name": "victorops",
                "splunk_on_call_rest_endpoint": {
                    "option": "explicit",
                    "url": "https://alert.victorops.com/integrations/splunk_on_call_endpoint",
                },
            },
        ),
    ],
)
def test_defaults_are_loaded(plugin: dict[str, Any], clients: ClientRegistry) -> None:  # type: ignore[misc]
    """Test minimal notification rule creation."""
    clients.RuleNotification.create(
        rule_config=cast(
            APINotificationRule,
            RuleNotification().load(
                {
                    "rule_properties": RuleProperties().load(
                        {"description": "Test rule with defaults"}
                    ),
                    "notification_method": RuleNotificationMethod().load(
                        {
                            "notify_plugin": CreateNotificationsWithParameters().load(
                                {"option": PluginOptions.WITH_PARAMS.value, "plugin_params": plugin}
                            )
                        }
                    ),
                }
            ),
        )
    )


def test_create_rule_rejects_built_in_plugin_with_custom_parameters(
    clients: ClientRegistry,
) -> None:
    config = notification_rule_request_example()
    config["notification_method"]["notify_plugin"] = {
        "option": PluginOptions.WITH_CUSTOM_PARAMS,
        "plugin_params": {"plugin_name": "mail"},
    }

    resp = clients.RuleNotification.create(rule_config=config, expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
