#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

import re
from collections.abc import Mapping
from typing import Any, cast, get_args, override

from marshmallow import post_load, pre_load, ValidationError
from marshmallow_oneofschema.one_of_schema import OneOfSchema
from urllib3.util import parse_url

from cmk import fields
from cmk.ccc import version
from cmk.events.notify_types import (
    CaseStateStr,
    EmailBodyElementsType,
    GroupbyType,
    IlertPriorityType,
    IncidentStateStr,
    MgmntPriorityType,
    MgmntUrgencyType,
    OpsgenieElement,
    OpsGeniePriorityStrType,
    PluginOptions,
    PushOverPriorityStringType,
    RegexModes,
    SoundType,
    SysLogFacilityStrType,
    SysLogPriorityStrType,
)
from cmk.gui.fields import (
    AuxTagIDField,
    ContactGroupField,
    FolderIDField,
    GlobalHTTPProxyField,
    GroupField,
    HostField,
    IPField,
    PasswordStoreIDField,
    ServiceLevelField,
    SiteField,
    SplunkURLField,
    TagGroupIDField,
    TimePeriodIDField,
)
from cmk.gui.fields.utils import BaseSchema
from cmk.gui.form_specs import get_visitor, RawDiskData, VisitorOptions
from cmk.gui.form_specs.unstable import LegacyValueSpec
from cmk.gui.openapi.api_endpoints.notification_rule.masking import MASKED_PASSWORD
from cmk.gui.openapi.endpoints.notification_rules.common import (
    EVENT_CONSOLE_ALERTS_DESCRIPTION,
    EVENT_CONSOLE_MATCH_TYPE_DESCRIPTION,
    notification_rule_request_example,
)
from cmk.gui.watolib.notification_parameter import notification_parameter_registry
from cmk.gui.watolib.tags import load_tag_group
from cmk.gui.watolib.user_scripts import user_script_choices
from cmk.rulesets.internal.form_specs import InternalProxySchema, parse_proxy_url
from cmk.rulesets.v1.form_specs import Dictionary
from cmk.rulesets.v1.rule_specs import NotificationParameters
from cmk.utils import paths


class Checkbox(BaseSchema):
    state = fields.String(
        enum=["enabled", "disabled"],
        required=True,
        description="To enable or disable this field",
        example="enabled",
    )


class CheckboxOneOfSchema(OneOfSchema):
    type_field = "state"
    type_field_remove = False


class OptionOneOfSchema(OneOfSchema):
    type_field = "option"
    type_field_remove = False


class CheckboxWithFolderStr(Checkbox):
    value = FolderIDField(
        presence="should_exist",
        required=True,
        description="This condition makes the rule match only hosts that are managed via WATO and that are contained in this folder - either directly or in one of its subfolders.",
    )


class AuxTag(BaseSchema):
    tag_type = fields.String(
        enum=["aux_tag"],
        required=True,
        example="aux_tag",
    )
    operator = fields.String(
        enum=["is_set", "is_not_set"],
        required=True,
        example="is_set",
        description="",
    )
    tag_id = AuxTagIDField(
        presence="should_exist",
        required=True,
        example="snmp",
        description="Tag ids are available via the aux tag endpoint.",
    )


class TagGroupBase(BaseSchema):
    tag_type = fields.String(
        enum=["tag_group"],
        required=True,
        example="aux_tag",
    )

    tag_group_id = TagGroupIDField(
        presence="should_exist",
        required=True,
        example="agent",
        description="Tag group ids are available via the host tag group endpoint.",
    )

    @post_load
    def _post_load(self, data: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:  # type: ignore[misc]
        tg = load_tag_group(ident=data["tag_group_id"])
        if tg is not None:
            existing_tag_ids = tg.get_tag_ids()

            if "tag_id" in data and data["tag_id"] not in existing_tag_ids:
                raise ValidationError(
                    f"The tag id {data['tag_id']} does not belong to the tag group {data['tag_group_id']}"
                )
            if "tag_ids" in data:
                for tag_id in data["tag_ids"]:
                    if tag_id not in existing_tag_ids:
                        raise ValidationError(
                            f"The tag id {tag_id} does not belong to the tag group {data['tag_group_id']}"
                        )
        return data


class TagGroupNoneOfOrOneof(TagGroupBase):
    operator = fields.String(enum=["one_of", "none_of"], required=True)
    tag_ids = fields.List(
        AuxTagIDField(
            example="checkmk-agent",
            description="Tag groups tag ids are available via the host tag group endpoint.",
        ),
        required=True,
        example=["ip-v4-only", "ip-v6-only"],
    )


class TagGroupIsNotOrIs(TagGroupBase):
    operator = fields.String(enum=["is", "is_not"], required=True)
    tag_id = AuxTagIDField(
        required=True,
        example="checkmk-agent",
        description="Tag groups tag ids are available via the host tag group endpoint.",
    )


class TagGroupSelector(OneOfSchema):
    type_field = "operator"
    type_field_remove = False
    type_schemas = {  # type: ignore[mutable-override]
        "one_of": TagGroupNoneOfOrOneof,
        "none_of": TagGroupNoneOfOrOneof,
        "is_not": TagGroupIsNotOrIs,
        "is": TagGroupIsNotOrIs,
    }


class TagTypeSelector(OneOfSchema):
    type_field = "tag_type"
    type_field_remove = False
    type_schemas = {  # type: ignore[mutable-override]
        "aux_tag": AuxTag,
        "tag_group": TagGroupSelector,
    }


class CheckboxMatchHostTags(Checkbox):
    value = fields.List(
        fields.Nested(TagTypeSelector),
        required=True,
        example=[
            {
                "tag_type": "tag_group",
                "tag_group_id": "agent",
                "operator": "is",
                "tag_id": "checkmk-agent",
            },
            {
                "tag_type": "aux_tag",
                "operator": "is_set",
                "tag_id": "snmp",
            },
        ],
        description="A list of tag groups or aux tags with conditions",
    )


class CheckboxWithListOfSites(Checkbox):
    value = fields.List(
        SiteField(presence="should_exist"),
        required=True,
        description="Match only hosts of the selected sites.",
        example=["site_1", "site_2"],
    )


class CustomMacro(BaseSchema):
    macro_name = fields.String(
        required=True,
        description="The name of the macro",
        example="macro_1",
    )
    match_regex = fields.String(
        required=True,
        description="The text entered here is handled as a regular expression pattern",
        example="[A-Z]+",
    )


class MatchCustomMacros(Checkbox):
    value = fields.List(
        fields.Nested(CustomMacro),
        required=True,
    )


class CheckboxWithStrValue(Checkbox):
    value = fields.String(
        required=True,
    )


class CheckboxWithListOfContactGroups(Checkbox):
    value = fields.List(
        ContactGroupField(presence="should_exist"),
        required=True,
        uniqueItems=True,
    )


class CheckboxWithListOfEmailAddresses(Checkbox):
    value = fields.List(
        fields.Email,
        required=True,
        description="You may paste a text from your clipboard which contains several parts separated by ';' characters into the last input field. The text will then be split by these separators and the single parts are added into dedicated input fields",
        example=["email1@tribe.com", "email2@tribe.com"],
        uniqueItems=True,
    )


class CheckboxWithListOfStr(Checkbox):
    value = fields.List(fields.String, required=True)


class HttpProxy(BaseSchema):
    option = fields.String(
        enum=["no_proxy", "environment", "url", "global", "manual"],
        required=True,
        example="",
    )


def _validate_proxy_url(url: object) -> None:
    # A URL that cannot be converted would be stored as it is, with its credentials in plain
    # text, so it is rejected
    if not isinstance(url, str) or parse_proxy_url(url) is None:
        raise ValidationError(
            "The proxy URL cannot be converted into a manual proxy configuration. "
            "Please use the option 'manual'."
        )


class HttpProxyUrl(HttpProxy):
    url = fields.String(
        required=True,
        example="http://example_proxy",
        validate=_validate_proxy_url,
        description="Deprecated: use the option 'manual' instead. The URL is converted into a "
        "manual proxy configuration. Credentials in the URL are saved as an explicit password. "
        "A URL that cannot be converted is rejected.",
    )


class HttpProxyPasswordOption(BaseSchema):
    option = fields.String(
        enum=["store", "explicit"],
        required=True,
        example="store",
    )


class HttpProxyStoredPassword(HttpProxyPasswordOption):
    store_id = PasswordStoreIDField(
        presence="should_exist",
        required=True,
    )


class HttpProxyExplicitPassword(HttpProxyPasswordOption):
    password = fields.String(
        required=True,
        example="password",
    )


class HttpProxyPasswordSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": HttpProxyExplicitPassword,
        "store": HttpProxyStoredPassword,
    }


class HttpProxyAuth(BaseSchema):
    user = fields.String(
        required=True,
        minLength=1,
        example="proxy_user",
        description="The user name for the proxy authentication.",
    )
    password = fields.Nested(
        HttpProxyPasswordSelector,
        required=True,
        description="The password for the proxy authentication, either from the password store "
        "or explicitly configured.",
    )


class HttpProxyManual(HttpProxy):
    scheme = fields.String(
        enum=[schema.value for schema in InternalProxySchema],
        required=True,
        example="http",
    )
    proxy_server_name = fields.String(
        required=True,
        minLength=1,
        example="proxy.example.com",
        description="The name or IP address of the proxy server.",
    )
    port = fields.Integer(
        required=True,
        minimum=1,
        maximum=65535,
        example=3128,
    )
    auth = fields.Nested(
        HttpProxyAuth,
        required=False,
        description="The authentication for the proxy, if required.",
    )


class HttpProxyGlobal(HttpProxy):
    global_proxy_id = GlobalHTTPProxyField(
        required=True,
        presence="should_exist",
    )


class HttpProxyOptions(OneOfSchema):
    type_field = "option"
    type_field_remove = False
    type_schemas = {  # type: ignore[mutable-override]
        "no_proxy": HttpProxy,
        "environment": HttpProxy,
        "url": HttpProxyUrl,
        "global": HttpProxyGlobal,
        "manual": HttpProxyManual,
    }


class HttpProxyValue(Checkbox):
    value = fields.Nested(
        HttpProxyOptions,
        required=True,
        description="Use the proxy settings from the environment variables. The variables NO_PROXY, HTTP_PROXY and HTTPS_PROXY are taken into account during execution. Have a look at the python requests module documentation for further information. Note that these variables must be defined as a site-user in ~/etc/environment and that this might affect other notification methods which also use the requests module",
    )


CHECKMK_URL_PREFIX_URL = fields.String(
    required=True,
    example="http://example_url_prefix",
)


CHECKMK_PREFIX_SCHEMA = fields.String(
    enum=["http", "https"],
    required=True,
    example="http",
)


CHECKMK_URL_PREFIX_OPTION = fields.String(
    enum=["manual", "automatic"],
    required=True,
    example="automatic",
)


class HostOrServiceEventTypeCommon(BaseSchema):
    start_or_end_of_flapping_state = fields.Boolean(
        load_default=False,
        example=True,
    )
    start_or_end_of_scheduled_downtime = fields.Boolean(
        load_default=False,
        example=True,
    )
    acknowledgement_of_problem = fields.Boolean(
        load_default=False,
        example=False,
    )
    alert_handler_execution_successful = fields.Boolean(
        load_default=False,
        example=True,
    )
    alert_handler_execution_failed = fields.Boolean(
        load_default=False,
        example=False,
    )


class HostEventType(HostOrServiceEventTypeCommon):
    up_down = fields.Boolean(
        load_default=False,
        example=True,
    )
    up_unreachable = fields.Boolean(
        load_default=False,
        example=False,
    )
    down_up = fields.Boolean(
        load_default=False,
        example=True,
    )
    down_unreachable = fields.Boolean(
        load_default=False,
        example=False,
    )
    unreachable_down = fields.Boolean(
        load_default=False,
        example=False,
    )
    unreachable_up = fields.Boolean(
        load_default=False,
        example=False,
    )
    any_up = fields.Boolean(
        load_default=True,
        example=False,
    )
    any_down = fields.Boolean(
        load_default=True,
        example=True,
    )
    any_unreachable = fields.Boolean(
        load_default=False,
        example=True,
    )


class ServiceEventType(HostOrServiceEventTypeCommon):
    ok_warn = fields.Boolean(
        load_default=False,
        example=True,
    )
    ok_ok = fields.Boolean(
        load_default=False,
        example=True,
    )
    ok_crit = fields.Boolean(
        load_default=False,
        example=False,
    )
    ok_unknown = fields.Boolean(
        load_default=False,
        example=True,
    )
    warn_ok = fields.Boolean(
        load_default=False,
        example=False,
    )
    warn_crit = fields.Boolean(
        load_default=False,
        example=False,
    )
    warn_unknown = fields.Boolean(
        load_default=False,
        example=False,
    )
    crit_ok = fields.Boolean(
        load_default=False,
        example=True,
    )
    crit_warn = fields.Boolean(
        load_default=False,
        example=True,
    )
    crit_unknown = fields.Boolean(
        load_default=False,
        example=True,
    )
    unknown_ok = fields.Boolean(
        load_default=False,
        example=True,
    )
    unknown_warn = fields.Boolean(
        load_default=False,
        example=True,
    )
    unknown_crit = fields.Boolean(
        load_default=False,
        example=True,
    )
    any_ok = fields.Boolean(
        load_default=True,
        example=False,
    )
    any_warn = fields.Boolean(
        load_default=True,
        example=False,
    )
    any_crit = fields.Boolean(
        load_default=True,
        example=True,
    )
    any_unknown = fields.Boolean(
        load_default=False,
        example=False,
    )


class CheckboxHostEventType(BaseSchema):
    state = fields.String(
        enum=["enabled", "disabled"],
        required=True,
        description="To enable or disable this field",
        example="enabled",
    )
    value = fields.Nested(
        HostEventType,
        load_default=lambda: HostEventType().load({}),
        description="Select the host event types and transitions this rule should handle. Note: If you activate this option and do not also specify service event types then this rule will never hold for service notifications! Note: You can only match on event types created by the core.",
    )


class CheckboxServiceEventType(BaseSchema):
    state = fields.String(
        enum=["enabled", "disabled"],
        required=True,
        description="To enable or disable this field",
        example="enabled",
    )
    value = fields.Nested(
        ServiceEventType,
        load_default=lambda: ServiceEventType().load({}),
        description="Select the service event types and transitions this rule should handle. Note: If you activate this option and do not also specify host event types then this rule will never hold for host notifications! Note: You can only match on event types created by the core",
    )


class ThrottlePeriodicNotifications(BaseSchema):
    beginning_from = fields.Integer(
        required=True,
        example=10,
        description="Beginning notification number",
    )
    send_every_nth_notification = fields.Integer(
        required=True,
        example=5,
        description="The rate then you will receive the notification 1 through 10 and then 15, 20, 25... and so on",
    )


class CheckboxThrottlePeriodicNotifcations(Checkbox):
    value = fields.Nested(
        ThrottlePeriodicNotifications,
        required=True,
    )


class FromToServiceLevels(BaseSchema):
    from_level = ServiceLevelField()
    to_level = ServiceLevelField()


class CheckboxWithFromToServiceLevels(Checkbox):
    value = fields.Nested(
        FromToServiceLevels,
        required=True,
        description="Host or service must be in the following service level to get notification",
    )


class FromToNotificationNumbers(BaseSchema):
    beginning_from = fields.Integer(
        required=True,
        example=1,
        description="Let through notifications counting from this number. The first notification always has the number 1",
    )
    up_to = fields.Integer(
        required=True,
        example=999999,
        description="Let through notifications counting upto this number",
    )


class CheckboxRestrictNotificationNumbers(Checkbox):
    value = fields.Nested(
        FromToNotificationNumbers,
        required=True,
    )


class CheckboxWithListOfCheckTypes(Checkbox):
    value = fields.List(
        fields.String,
        required=True,
        uniqueItems=True,
        example=["3par_capacity", "acme_fan", "acme_realm"],
        description="Only apply the rule if the notification originates from certain types of check plug-ins. Note: Host notifications never match this rule if this option is being used",
    )


class CheckboxWithListOfHosts(Checkbox):
    value = fields.List(
        HostField(should_exist=True),
        required=True,
        example=["host_1", "host_2"],
        description="",
        uniqueItems=True,
    )


class CheckboxLabel(BaseSchema):
    key = fields.String(
        required=True,
        example="cmk/os_family",
    )
    value = fields.String(
        required=True,
        example="linux",
    )


class CheckboxWithListOfLabels(Checkbox):
    value = fields.List(
        fields.Nested(CheckboxLabel),
        required=True,
        description="A list of key, value label pairs",
    )


class CheckboxWithListOfHostGroups(Checkbox):
    value = fields.List(
        GroupField(
            group_type="host",
            should_exist=True,
            example="host_group_1",
        ),
        example=["host_group1", "host_group2"],
        description="The host must be in one of the selected host groups",
        required=True,
        uniqueItems=True,
    )


class CheckboxWithListOfServiceGroups(Checkbox):
    value = fields.List(
        GroupField(
            group_type="service",
            should_exist=True,
            example="service_group_1",
        ),
        required=True,
    )


class ServiceGroupsRegex(BaseSchema):
    match_type = fields.String(
        enum=list(get_args(RegexModes)),
        required=True,
        example="match_alias",
    )
    regex_list = fields.List(
        fields.String,
        required=True,
        uniqueItems=True,
        example=["[A-Z]+123", "[A-Z]+456"],
        description="The text entered in this list is handled as a regular expression pattern",
    )


class CheckboxWithListOfServiceGroupsRegex(Checkbox):
    value = fields.Nested(
        ServiceGroupsRegex,
        required=True,
        description="The service group alias must not match one of the following regular expressions. For host events this condition is simply ignored. The text entered here is handled as a regular expression pattern. The pattern is applied as infix search. Add a leading ^ to make it match from the beginning and/or a tailing $ to match till the end of the text. The match is performed case sensitive. Read more about regular expression matching in Checkmk in our user guide. You may paste a text from your clipboard which contains several parts separated by ';' characters into the last input field. The text will then be split by these separators and the single parts are added into dedicated input field",
    )


class CheckboxWithTimePeriod(Checkbox):
    value = TimePeriodIDField(
        presence="should_exist",
        required=True,
        description="Match this rule only during times where the selected time period from the monitoring system is active",
    )


class StrValueOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithStrValue,
    }


class NotificationBulkingCommon(BaseSchema):
    subject_for_bulk_notifications = fields.Nested(
        StrValueOneOfSchema,
        required=True,
    )
    max_bulk_size = fields.Integer(
        required=True,
        description="At most that many notifications are kept back for bulking. A value of 1 essentially turns off notification bulking.",
        example="1000",
    )
    notification_bulks_based_on = fields.List(
        fields.String(
            enum=list(get_args(GroupbyType)),
        ),
        required=True,
        uniqueItems=True,
    )
    notification_bulks_based_on_custom_macros = fields.List(
        fields.String(
            required=True,
            description="If you enter the names of host/service-custom macros here then for each different combination of values of those macros a separate bulk will be created. Service macros match first, if no service macro is found, the host macros are searched. This can be used in combination with the grouping by folder, host etc. Omit any leading underscore. Note: If you are using Nagios as a core you need to make sure that the values of the required macros are present in the notification context. This is done in check_mk_templates.cfg. If you macro is _FOO then you need to add the variables NOTIFY_HOST_FOO and NOTIFY_SERVICE_FOO. You may paste a text from your clipboard which contains several parts separated by ';' characters into the last input field. The text will then be split by these separators and the single parts are added into dedicated input fields",
            example="",
        ),
        required=False,
    )


class NotificationBulkingAlways(NotificationBulkingCommon):
    time_horizon = fields.Integer(
        required=True,
        description="Notifications are kept back for bulking at most for this time (seconds)",
        example=60,
    )


class OutsideTimeperiodValue(Checkbox):
    value = fields.Nested(
        NotificationBulkingAlways,
        required=True,
    )


class TimePeriodOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": OutsideTimeperiodValue,
    }


class NotificationBulkingTimePeriod(NotificationBulkingCommon):
    time_period = fields.String(
        required=True,
        description="",
        example="24X7",
    )
    bulk_outside_timeperiod = fields.Nested(
        TimePeriodOneOfSchema,
        required=True,
    )


class WhenToBulk(BaseSchema):
    when_to_bulk = fields.String(
        enum=["always", "timeperiod"],
        required=True,
        description="Bulking can always happen or during a set time period",
        example="always",
    )


class AlwaysBulk(WhenToBulk):
    params = fields.Nested(
        NotificationBulkingAlways,
        required=True,
    )


class TimePeriod(WhenToBulk):
    params = fields.Nested(
        NotificationBulkingTimePeriod,
        required=True,
    )


class EventConsoleAlertAttributesBase(BaseSchema):
    match_type = fields.String(
        enum=["match_only_event_console_alerts", "do_not_match_event_console_alerts"],
        required=True,
        example="match_only_event_console_alerts",
        description=EVENT_CONSOLE_MATCH_TYPE_DESCRIPTION,
    )


class CheckboxWithListOfRuleIds(Checkbox):
    value = fields.List(
        fields.String,
        uniqueItems=True,
        required=True,
        example="",
        description="",
    )


class MatchRuleIdsOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfRuleIds,
    }


class SysLogToFromPriorities(BaseSchema):
    from_priority = fields.String(
        enum=list(get_args(SysLogPriorityStrType)),
        required=True,
        example="warning",
        description="",
    )
    to_priority = fields.String(
        enum=list(get_args(SysLogPriorityStrType)),
        required=True,
        example="warning",
        description="",
    )


class CheckboxWithSysLogPriority(Checkbox):
    value = fields.Nested(
        SysLogToFromPriorities,
        required=True,
    )


class CheckboxWithSysLogFacility(Checkbox):
    value = fields.String(
        enum=list(get_args(SysLogFacilityStrType)),
        required=True,
        example="kern",
        description="",
    )


class MatchSysLogPriOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithSysLogPriority,
    }


class MatchSysLogFacOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithSysLogFacility,
    }


class EventConsoleAlertAttrsCreate(BaseSchema):
    match_rule_ids = fields.Nested(
        MatchRuleIdsOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    match_syslog_priority = fields.Nested(
        MatchSysLogPriOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    match_syslog_facility = fields.Nested(
        MatchSysLogFacOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    match_event_comment = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )


class EventConsoleAlertAttributes(EventConsoleAlertAttributesBase):
    values = fields.Nested(
        EventConsoleAlertAttrsCreate,
        required=True,
    )


class MatchTypeSelector(OneOfSchema):
    type_field = "match_type"
    type_field_remove = False
    type_schemas = {  # type: ignore[mutable-override]
        "match_only_event_console_alerts": EventConsoleAlertAttributes,
        "do_not_match_event_console_alerts": EventConsoleAlertAttributesBase,
    }


class CheckboxEventConsoleAlerts(Checkbox):
    value = fields.Nested(
        MatchTypeSelector,
        required=True,
    )


# Plugins -----------------------------------------------------------


class EmailAndDisplayName(BaseSchema):
    address = fields.String(
        required=False,
        description="",
        example="mail@example.com",
    )
    display_name = fields.String(
        required=False,
        description="",
        example="",
    )


class FromEmailAndNameCheckbox(Checkbox):
    value = fields.Nested(
        EmailAndDisplayName,
        required=True,
        description="The email address and visible name used in the From header of notifications messages. If no email address is specified the default address is OMD_SITE@FQDN is used. If the environment variable OMD_SITE is not set it defaults to checkmk",
    )


class ToEmailAndNameCheckbox(Checkbox):
    value = fields.Nested(
        EmailAndDisplayName,
        required=True,
        description="The email address and visible name used in the Reply-To header of notifications messages",
    )


class FromDetailsOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": FromEmailAndNameCheckbox,
    }


class ReplyToOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": ToEmailAndNameCheckbox,
    }


class SubjectForHostNotificationsCheckbox(Checkbox):
    value = fields.String(
        required=True,
        description="Here you are allowed to use all macros that are defined in the notification context.",
        example="Check_MK: $HOSTNAME$ - $EVENT_TXT$",
    )


class SubjectForServiceNotificationsCheckbox(Checkbox):
    value = fields.String(
        required=True,
        description="Here you are allowed to use all macros that are defined in the notification context.",
        example="Check_MK: $HOSTNAME$/$SERVICEDESC$ $EVENT_TXT$",
    )


class SubjectHostOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": SubjectForHostNotificationsCheckbox,
    }


class SubjectServiceOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": SubjectForServiceNotificationsCheckbox,
    }


class CheckboxSortOrderValue(Checkbox):
    value = fields.String(
        enum=["oldest_first", "newest_first"],
        required=True,
        description="With this option you can specify, whether the oldest (default) or the newest notification should get shown at the top of the notification mail",
        example="oldest_first",
    )


class SortOrderOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxSortOrderValue,
    }


class MailBaseCreate(BaseSchema):
    from_details = fields.Nested(FromDetailsOneOfSchema, load_default=lambda: {"state": "disabled"})
    reply_to = fields.Nested(ReplyToOneOfSchema, load_default=lambda: {"state": "disabled"})
    subject_for_host_notifications = fields.Nested(
        SubjectHostOneOfSchema, load_default=lambda: {"state": "disabled"}
    )
    subject_for_service_notifications = fields.Nested(
        SubjectServiceOneOfSchema, load_default=lambda: {"state": "disabled"}
    )
    send_separate_notification_to_every_recipient = fields.Nested(
        Checkbox, load_default=lambda: {"state": "disabled"}
    )
    sort_order_for_bulk_notifications = fields.Nested(
        SortOrderOneOfSchema, load_default=lambda: {"state": "disabled"}
    )


# Ascii Mail --------------------------------------------------------


class AsciiMailPluginCreate(MailBaseCreate):
    plugin_name = fields.Constant(
        "asciimail",
        required=True,
        description="The ASCII Mail plug-in.",
        example="asciimail",
    )
    body_head_for_both_host_and_service_notifications = fields.Nested(
        StrValueOneOfSchema, load_default=lambda: {"state": "disabled"}
    )
    body_tail_for_host_notifications = fields.Nested(
        StrValueOneOfSchema, load_default=lambda: {"state": "disabled"}
    )
    body_tail_for_service_notifications = fields.Nested(
        StrValueOneOfSchema, load_default=lambda: {"state": "disabled"}
    )


# HTML Mail ---------------------------------------------------------


class HtmlSectionBetweenBodyAndTableCheckbox(Checkbox):
    value = fields.String(
        required=True,
        description="Insert HTML section between body and table",
        example="<HTMLTAG>CONTENT</HTMLTAG>",
    )


class CheckboxWithListOfEmailInfoStrs(Checkbox):
    value = fields.List(
        fields.String(enum=list(get_args(EmailBodyElementsType))),
        required=True,
        description="Information to be displayed in the email body.",
        example=["abstime", "graph"],
        uniqueItems=True,
    )


class ExplicitOrStoreOptions(BaseSchema):
    option = fields.String(
        enum=["store", "explicit"],
        required=True,
        example="store",
    )


PASSWORD_STORE_ID_SHOULD_EXIST = PasswordStoreIDField(
    presence="should_exist",
    required=True,
)


class SMTPExplicitPassword(ExplicitOrStoreOptions):
    password = fields.String(
        required=True,
        example="password",
    )


class SMTPStoredPassword(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class SMTPPasswordSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": SMTPExplicitPassword,
        "store": SMTPStoredPassword,
    }


class Authentication(BaseSchema):
    method = fields.String(
        enum=["plaintext"],
        required=False,
        description="The authentication method is fixed at 'plaintext' for now.",
        example="plaintext",
        load_default="plaintext",
    )
    user = fields.String(
        required=False,
        description="The username for the SMTP connection.",
        example="user_1",
        load_default="",
    )
    password = fields.Nested(
        SMTPPasswordSelector,
        required=True,
        description="The password for the SMTP connection, either from the password store or "
        "explicitly configured.",
    )


class AuthenticationValue(Checkbox):
    value = fields.Nested(
        Authentication,
        required=True,
    )


class AuthOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": AuthenticationValue,
    }


class EnableSynchronousDeliveryViaSMTP(BaseSchema):
    auth = fields.Nested(
        AuthOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    encryption = fields.String(
        enum=["ssl_tls", "starttls"],
        required=False,
        description="The encryption type for the SMTP connection.",
        example="ssl_tls",
    )
    port = fields.Integer(
        load_default=25,
        description="",
        example=25,
    )
    smarthosts = fields.List(
        fields.String(),
        uniqueItems=True,
        load_default=[],
    )


class EnableSynchronousDeliveryViaSMTPValue(Checkbox):
    value = fields.Nested(
        EnableSynchronousDeliveryViaSMTP,
        required=True,
    )


class EmailInfoOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfEmailInfoStrs,
    }


class InsertHtmlOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": HtmlSectionBetweenBodyAndTableCheckbox,
    }


class EnableSyncOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": EnableSynchronousDeliveryViaSMTPValue,
    }


class GraphsPerNotification(Checkbox):
    value = fields.Integer(
        required=True,
        description="Sets a limit for the number of graphs that are displayed in a notification",
        example=5,
    )


class GraphsPerNotificationOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": GraphsPerNotification,
    }


class BulkNotificationsWithGraphs(Checkbox):
    value = fields.Integer(
        required=True,
        description="Sets a limit for the number of notifications in a bulk for which graphs are displayed. If you do not use bulk notifications this option is ignored. Note that each graph increases the size of the mail and takes time to renderon the monitoring server. Therefore, large bulks may exceed the maximum size for attachements or the plug-in may run into a timeout so that a failed notification is produced",
        example=5,
    )


class BulkNotificationsOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": BulkNotificationsWithGraphs,
    }


class CheckMKURLPrefixBase(BaseSchema):
    option = CHECKMK_URL_PREFIX_OPTION


class CheckMKURLPrefixAuto(CheckMKURLPrefixBase):
    schema = CHECKMK_PREFIX_SCHEMA


class CheckMKURLPrefixManual(CheckMKURLPrefixBase):
    url = CHECKMK_URL_PREFIX_URL


class ManualOrAutomaticSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "automatic": CheckMKURLPrefixAuto,
        "manual": CheckMKURLPrefixManual,
    }


class CheckMKURLPrefixValue(Checkbox):
    value = fields.Nested(
        ManualOrAutomaticSelector,
        required=True,
        description="If you use Automatic HTTP/s, the URL prefix for host and service links within the notification is filled automatically. If you specify an URL prefix here, then several parts of the notification are armed with hyperlinks to your Check_MK GUI. In both cases, the recipient of the notification can directly visit the host or service in question in Check_MK. Specify an absolute URL including the .../check_mk/",
    )


class UrlPrefixOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckMKURLPrefixValue,
    }


URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE = fields.Nested(
    UrlPrefixOneOfSchema, load_default=lambda: {"state": "disabled"}
)


class HTMLMailPluginCreate(MailBaseCreate):
    plugin_name = fields.Constant(
        "mail",
        required=True,
        description="The HTML mail plug-in.",
        example="mail",
    )
    info_to_be_displayed_in_the_email_body = fields.Nested(
        EmailInfoOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    insert_html_section_between_body_and_table = fields.Nested(
        InsertHtmlOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )

    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE

    display_graphs_among_each_other = fields.Nested(
        Checkbox,
        load_default=lambda: {"state": "disabled"},
    )
    enable_sync_smtp = fields.Nested(
        EnableSyncOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    graphs_per_notification = fields.Nested(
        GraphsPerNotificationOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    bulk_notifications_with_graphs = fields.Nested(
        BulkNotificationsOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )


# Cisco -------------------------------------------------------------

DISABLE_SSL_CERT_VERIFICATION = fields.Nested(
    Checkbox,
    load_default=lambda: {"state": "disabled"},
    description="Ignore unverified HTTPS request warnings. Use with caution.",
)


class _AcceptsMaskedSecret(fields.Field):
    """A secret field that also accepts the masked secret the endpoints return

    A rule sent back unchanged contains the masked secret, which keeps the saved secret.
    """

    @override
    def deserialize(
        self,
        value: object,
        attr: str | None = None,
        data: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        if value == MASKED_PASSWORD:
            return value
        return super().deserialize(value, attr, data, **kwargs)


class _URLOrMaskedSecret(_AcceptsMaskedSecret, fields.URL):
    pass


class _StringOrMaskedSecret(_AcceptsMaskedSecret, fields.String):
    pass


class _SplunkURLOrMaskedSecret(_AcceptsMaskedSecret, SplunkURLField):
    pass


class CiscoPasswordStore(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class CiscoExplicitWebhookUrl(ExplicitOrStoreOptions):
    url = _URLOrMaskedSecret(
        required=True,
        example="http://example_webhook_url.com",
        description="`******`, the masked value returned by the endpoints, keeps the saved value.",
    )


class CiscoUrlOrStoreSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": CiscoExplicitWebhookUrl,
        "store": CiscoPasswordStore,
    }


class HttpProxyOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": HttpProxyValue,
    }


HTTP_PROXY_CREATE = fields.Nested(
    HttpProxyOneOfSchema,
    load_default=lambda: {"state": "disabled"},
    description="Use the proxy settings from the environment variables. The variables NO_PROXY, HTTP_PROXY and HTTPS_PROXY are taken into account during execution.",
)


class CiscoWebexPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "cisco_webex_teams",
        required=True,
        description="The Cisco plug-in.",
        example="cisco_webex_teams",
    )
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    webhook_url = fields.Nested(CiscoUrlOrStoreSelector, required=True)
    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE
    http_proxy = HTTP_PROXY_CREATE


# MkEvent -----------------------------------------------------------


class CheckboxSysLogFacilityToUseValue(Checkbox):
    value = fields.String(
        enum=list(get_args(SysLogFacilityStrType)),
        required=True,
        description="",
        example="",
    )


class SysLogFacilityOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxSysLogFacilityToUseValue,
    }


class CheckBoxIPAddressValue(Checkbox):
    value = IPField(
        ip_type_allowed="ipv4",
        required=True,
    )


class IPAddressOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckBoxIPAddressValue,
    }


class MkEventDPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "mkeventd",
        required=True,
        description="The MkEventd plug-in.",
        example="mkeventd",
    )
    syslog_facility_to_use = fields.Nested(
        SysLogFacilityOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    ip_address_of_remote_event_console = fields.Nested(
        IPAddressOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )


# Ilert -------------------------------------------------------------


class IlertPasswordStoreID(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class IlertAPIKey(ExplicitOrStoreOptions):
    key = fields.String(
        required=True,
        example="example_api_key",
    )


class IlertKeyOrStoreSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": IlertAPIKey,
        "store": IlertPasswordStoreID,
    }


class IlertPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "ilert",
        required=True,
        description="The Ilert plug-in.",
        example="ilert",
    )
    notification_priority = fields.String(
        enum=list(get_args(IlertPriorityType)),
        required=True,
        description="HIGH - with escalation, LOW - without escalation",
        example="HIGH",
    )
    custom_summary_for_host_alerts = fields.String(
        required=True,
        example="$NOTIFICATIONTYPE$ Host Alert: $HOSTNAME$ is $HOSTSTATE$ - $HOSTOUTPUT$",
        description="A custom summary for host alerts",
    )
    custom_summary_for_service_alerts = fields.String(
        required=True,
        example="$NOTIFICATIONTYPE$ Service Alert: $HOSTALIAS$/$SERVICEDESC$ is $SERVICESTATE$ - $SERVICEOUTPUT$",
        description="A custom summary for service alerts",
    )
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    api_key = fields.Nested(IlertKeyOrStoreSelector, required=True)
    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE
    http_proxy = HTTP_PROXY_CREATE


# Jira --------------------------------------------------------------
class AuthOptions(BaseSchema):
    option = fields.String(
        enum=["explicit_token", "token_store_id", "explicit_password", "password_store_id"],
        required=True,
        example="password_store_id",
    )


class BasicAuth(AuthOptions):
    username = fields.String(
        required=True,
        example="username_example",
        description="Your username",
    )


class BasicAuthExplicit(BasicAuth):
    password = fields.String(
        required=True,
        example="password_example",
        description="Your password",
    )


class BasicAuthStorePassword(BasicAuth):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class ExplicitToken(AuthOptions):
    token = fields.String(
        required=True,
        example="token_example",
        description="Your personal access token",
    )


class AuthStoreToken(AuthOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class AuthSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "password_store_id": BasicAuthStorePassword,
        "explicit_password": BasicAuthExplicit,
        "explicit_token": ExplicitToken,
        "token_store_id": AuthStoreToken,
    }


class JiraPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "jira_issues",
        required=True,
        description="The Jira plug-in.",
        example="jira_issues",
    )
    jira_url = fields.String(
        required=True,
        example="http://jira_url_example.com",
        description="Configure the Jira URL here",
    )
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    auth = fields.Nested(
        AuthSelector,
        required=True,
        description="The authentication credentials for the Jira connection",
    )
    project_id = fields.String(
        load_default="",
        example="",
        description="The numerical Jira project ID. If not set, it will be retrieved from a custom user attribute named jiraproject. If that is not set, the notification will fail",
    )
    issue_type_id = fields.String(
        load_default="",
        example="",
        description="The numerical Jira issue type ID. If not set, it will be retrieved from a custom user attribute named jiraissuetype. If that is not set, the notification will fail",
    )
    host_custom_id = fields.String(
        required=True,
        example="",
        description="The numerical Jira custom field ID for host problems",
    )
    service_custom_id = fields.String(
        required=True,
        example="",
        description="The numerical Jira custom field ID for service problems",
    )
    monitoring_url = fields.String(
        required=True,
        example="",
        description="Configure the base URL for the monitoring web GUI here. Include the site name. Used for linking to Checkmk out of Jira",
    )
    site_custom_id = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="The numerical ID of the Jira custom field for sites. Please use this option if you have multiple sites in a distributed setup which send their notifications to the same Jira instance",
    )
    priority_id = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="The numerical Jira priority ID. If not set, it will be retrieved from a custom user attribute named jirapriority. If that is not set, the standard priority will be used",
    )
    host_summary = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Here you are allowed to use all macros that are defined in the notification context",
    )
    service_summary = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Here you are allowed to use all macros that are defined in the notification context",
    )
    label = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Here you can set a custom label for new issues. If not set, 'monitoring' will be used",
    )
    graphs_per_notification = fields.Nested(
        GraphsPerNotificationOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Here you can set a limit for the number of graphs that are displayed in a notification. If not set, 0 will be used",
    )
    resolution_id = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="The numerical Jira resolution transition ID. 11 - 'To Do', 21 - 'In Progress', 31 - 'Done'",
    )
    optional_timeout = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Here you can configure timeout settings.",
    )


# OpsGenie ----------------------------------------------------------


class OpsGenieStoreID(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class OpsGenieExplicitKey(ExplicitOrStoreOptions):
    key = fields.String(
        required=True,
        example="example_api_key",
    )


class OpsGenisStoreOrExplicitKeySelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": OpsGenieExplicitKey,
        "store": OpsGenieStoreID,
    }


class CheckboxOpsGeniePriorityValue(Checkbox):
    value = fields.String(
        enum=list(get_args(OpsGeniePriorityStrType)),
        required=True,
        description="",
        example="moderate",
    )


class OpsGeniePriorityOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxOpsGeniePriorityValue,
    }


class ListOfStrOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfStr,
    }


class JsmTypedResponder(BaseSchema):
    type = fields.String(
        enum=["user", "schedule", "escalation"],
        required=True,
        description="JSM Operations responder type. ``user`` adds an individual responder, ``schedule`` an on-call schedule, ``escalation`` an escalation policy.",
        example="user",
    )
    name = fields.String(
        required=True,
        description="Identifier of the responder. For ``user`` this is the username (typically the email address); for ``schedule`` and ``escalation`` it is the configured name in JSM Operations.",
        example="alice@example.com",
    )


class CheckboxWithListOfTypedResponders(Checkbox):
    value = fields.List(fields.Nested(JsmTypedResponder), required=True)


class ListOfTypedRespondersOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfTypedResponders,
    }


class ListOfExtraProperties(Checkbox):
    value = fields.List(
        fields.String(enum=list(get_args(OpsgenieElement))),
        load_default=["abstime", "address", "longoutput"],
        uniqueItems=True,
    )


class ListOfExtraPropertiesOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": ListOfExtraProperties,
    }


class JsmOperationsPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "jsm_operations",
        required=True,
        description="The Jira Service Management Operations plug-in.",
        example="jsm_operations",
    )
    api_key = fields.Nested(
        OpsGenisStoreOrExplicitKeySelector,
        required=True,
    )
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    http_proxy = HTTP_PROXY_CREATE
    owner = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Sets the assignee of the alert. Display name of an existing JSM user",
    )
    source = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Source field of the alert. Default value is IP address of the incoming request",
    )
    priority = fields.Nested(
        OpsGeniePriorityOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    note_while_creating = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Additional note that will be added while creating the alert",
    )
    note_while_closing = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Additional note that will be added while closing the alert",
    )
    desc_for_host_alerts = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Description field of host alert that is generally used to provide a detailed information about the alert",
    )
    desc_for_service_alerts = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Description field of service alert that is generally used to provide a detailed information about the alert",
    )
    message_for_host_alerts = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="",
    )
    message_for_service_alerts = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="",
    )
    responsible_teams = fields.Nested(
        ListOfStrOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Team names that will be added as responders for the alert. The integration's own team is always implicitly responsible; entries here add additional teams.",
    )
    additional_responders = fields.Nested(
        ListOfTypedRespondersOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Additional non-team responders (user, on-call schedule, escalation policy) to attach to the alert.",
    )
    actions = fields.Nested(
        ListOfStrOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Custom actions that will be available for the alert.",
    )
    tags = fields.Nested(
        ListOfStrOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Tags of the alert.",
    )
    entity = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Is used to specify which domain the alert is related to",
    )
    extra_properties = fields.Nested(
        ListOfExtraPropertiesOneOfSchema,
        description="A list of extra properties that will be included in the notification",
        load_default=lambda: {"state": "disabled"},
    )


class OpsGeniePluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "opsgenie_issues",
        required=True,
        description="The OpsGenie plug-in.",
        example="opsgenie_issues",
    )
    api_key = fields.Nested(
        OpsGenisStoreOrExplicitKeySelector,
        required=True,
    )
    domain = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="If you have an european account, please set the domain of your opsgenie. Specify an absolute URL like https://api.eu.opsgenie.com",
    )
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    http_proxy = HTTP_PROXY_CREATE
    owner = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Sets the user of the alert. Display name of the request owner",
    )
    source = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Source field of the alert. Default value is IP address of the incoming request",
    )
    priority = fields.Nested(
        OpsGeniePriorityOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    note_while_creating = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Additional note that will be added while creating the alert",
    )
    note_while_closing = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Additional note that will be added while closing the alert",
    )
    desc_for_host_alerts = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Description field of host alert that is generally used to provide a detailed information about the alert",
    )
    desc_for_service_alerts = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Description field of service alert that is generally used to provide a detailed information about the alert",
    )
    message_for_host_alerts = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="",
    )
    message_for_service_alerts = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="",
    )
    responsible_teams = fields.Nested(
        ListOfStrOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Team names which will be responsible for the alert. If the API Key belongs to a team integration, this field will be overwritten with the owner team. You may paste a text from your clipboard which contains several parts separated by ';' characters into the last input field. The text will then be split by these separators and the single parts are added into dedicated input fields",
    )
    actions = fields.Nested(
        ListOfStrOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Custom actions that will be available for the alert. You may paste a text from your clipboard which contains several parts separated by ';' characters into the last input field. The text will then be split by these separators and the single parts are added into dedicated input fields",
    )
    tags = fields.Nested(
        ListOfStrOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Tags of the alert. You may paste a text from your clipboard which contains several parts separated by ';' characters into the last input field. The text will then be split by these separators and the single parts are added into dedicated input fields",
    )
    entity = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Is used to specify which domain the alert is related to",
    )
    extra_properties = fields.Nested(
        ListOfExtraPropertiesOneOfSchema,
        description="A list of extra properties that will be included in the notification",
        load_default=lambda: {"state": "disabled"},
    )


# PagerDuty ---------------------------------------------------------


class PagerDutyAPIKeyStoreID(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class PagerDutyExplicitKey(ExplicitOrStoreOptions):
    key = fields.String(
        required=True,
        example="some_key_example",
    )


class PagerDutyStoreOrIntegrationKeySelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": PagerDutyExplicitKey,
        "store": PagerDutyAPIKeyStoreID,
    }


class PagerDutyPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "pagerduty",
        required=True,
        description="The PagerDuty plug-in.",
        example="pagerduty",
    )
    integration_key = fields.Nested(
        PagerDutyStoreOrIntegrationKeySelector,
        required=True,
    )
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE
    http_proxy = HTTP_PROXY_CREATE
    webhook_url = fields.String(
        enum=[
            "https://events.pagerduty.com/v2/enqueue",
            "https://events.eu.pagerduty.com/v2/enqueue",
        ],
        load_default="https://events.pagerduty.com/v2/enqueue",
        description=(
            "PagerDuty Events API v2 endpoint to post incidents to. Pick the URL "
            "matching the PagerDuty region (US or EU) your account belongs to."
        ),
        example="https://events.pagerduty.com/v2/enqueue",
    )


# PushOver ----------------------------------------------------------


class PushOverPriorityBase(BaseSchema):
    level = fields.String(
        enum=list(get_args(PushOverPriorityStringType)),
        required=True,
        description="The pushover priority level",
        example="normal",
    )


class PushOverPriorityEmergency(BaseSchema):
    level = fields.String(
        enum=["emergency"],
        required=True,
        description="The pushover priority level",
        example="emergency",
    )
    retry = fields.Integer(
        required=True,
        description="The retry interval in seconds",
        example=60,
    )
    expire = fields.Integer(
        required=True,
        description="The expiration time in seconds",
        example=3600,
    )
    receipt = fields.String(
        required=True,
        description="The receipt of the message",
        example="The receipt can be used to periodically poll receipts API to get "
        "the status of the notification. "
        'See <a href="https://pushover.net/api#receipt" target="_blank">'
        "Pushover receipts and callbacks</a> for more information.",
        pattern="^[a-zA-Z0-9]{30,40}$",
    )


class PushOverPrioritySelector(OneOfSchema):
    type_field = "level"
    type_field_remove = False
    type_schemas = {  # type: ignore[mutable-override]
        "lowest": PushOverPriorityBase,
        "low": PushOverPriorityBase,
        "normal": PushOverPriorityBase,
        "high": PushOverPriorityBase,
        "emergency": PushOverPriorityEmergency,
    }


class PushOverPriority(Checkbox):
    value = fields.Nested(
        PushOverPrioritySelector,
        required=True,
        description="The pushover priority level",
        example="normal",
    )


class PushOverOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": PushOverPriority,
    }


class Sounds(Checkbox):
    value = fields.String(
        enum=list(get_args(SoundType)),
        required=True,
        description="See https://pushover.net/api#sounds for more information and trying out available sounds.",
        example="none",
    )


class SoundsOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": Sounds,
    }


class PushOverAPIKey(ExplicitOrStoreOptions):
    key = _StringOrMaskedSecret(
        required=True,
        example="azGDORePK8gMaC0QOYAMyEEuzJnyUi",
        pattern="^[a-zA-Z0-9]{30,40}$",
        description="`******`, the masked value returned by the endpoints, keeps the saved value.",
    )


class PushOverPasswordStoreID(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class PushOverKeyOrStoreSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": PushOverAPIKey,
        "store": PushOverPasswordStoreID,
    }


class PushOverPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "pushover",
        required=True,
        description="The Pushover plug-in.",
        example="pushover",
    )
    api_key = fields.Nested(
        PushOverKeyOrStoreSelector,
        required=True,
        description="You need to provide a valid API key to be able to send push notifications using Pushover. Register and login to Pushover, then create your Checkmk installation as application and obtain your API key. The key can also be taken from the password store.",
    )
    user_group_key = fields.String(
        required=True,
        example="azGDORePK8gMaC0QOYAMyEEuzJnyUi",
        description="Configure the user or group to receive the notifications by providing the user or group key here. The key can be obtained from the Pushover website.",
        pattern="^[a-zA-Z0-9]{30,40}$",
    )
    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE
    priority = fields.Nested(
        PushOverOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    sound = fields.Nested(
        SoundsOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    http_proxy = HTTP_PROXY_CREATE


# ServiceNow --------------------------------------------------------
class CheckBoxUseSiteIDPrefix(Checkbox):
    value = fields.String(
        enum=["use_site_id", "deactivated"],
        required=True,
        description="",
        example="use_site_id",
    )


class SiteIDPrefixOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckBoxUseSiteIDPrefix,
    }


class IncidentAndCaseParams(BaseSchema):
    host_description = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    service_description = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    host_short_description = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    service_short_description = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )


class CheckboxWithMgmtTypePriorityValue(Checkbox):
    value = fields.String(
        enum=list(get_args(MgmntPriorityType)),
        required=True,
    )


class PriorityOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithMgmtTypePriorityValue,
    }


def _validate_start_state(states: Mapping[str, object]) -> None:
    if not states.keys() & {"start_predefined", "start_integer"}:
        raise ValidationError("At least one of 'start_predefined' or 'start_integer' is required.")


class ManagementTypeCaseStates(BaseSchema):
    start_predefined = fields.String(
        enum=list(get_args(CaseStateStr)),
        example="new",
    )
    start_integer = fields.Integer(
        example=1,
        minimum=0,
    )


class CheckboxWithManagementTypeStateCaseValues(Checkbox):
    value = fields.Nested(
        ManagementTypeCaseStates,
        required=True,
        validate=_validate_start_state,
        description="A start state is required, either predefined or as an integer.",
    )


class StateRecoveryOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithManagementTypeStateCaseValues,
    }


class CaseParams(IncidentAndCaseParams):
    priority = fields.Nested(
        PriorityOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    state_recovery = fields.Nested(
        StateRecoveryOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )


class ManagementTypeIncedentStates(BaseSchema):
    start_predefined = fields.String(
        enum=list(get_args(IncidentStateStr)),
        example="hold",
    )
    start_integer = fields.Integer(
        example=1,
        minimum=0,
    )
    end_predefined = fields.String(
        enum=list(get_args(IncidentStateStr)),
        example="resolved",
    )
    end_integer = fields.Integer(
        example=0,
        minimum=0,
    )


class CheckboxWithManagementTypeStateIncedentValues(Checkbox):
    value = fields.Nested(
        ManagementTypeIncedentStates,
        required=True,
        validate=_validate_start_state,
        description="A start state is required, either predefined or as an integer. An end state has no effect.",
    )


class TypeStateOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithManagementTypeStateIncedentValues,
    }


def _validate_downtime_state(states: Mapping[str, object]) -> None:
    if not states:
        raise ValidationError(
            "At least one of 'start_predefined', 'start_integer', 'end_predefined' or "
            "'end_integer' is required."
        )


class CheckboxWithManagementTypeDowntimeStateValues(Checkbox):
    value = fields.Nested(
        ManagementTypeIncedentStates,
        required=True,
        validate=_validate_downtime_state,
        description="A start state, an end state or both are required, each either predefined or as an integer.",
    )


class DowntimeStateOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithManagementTypeDowntimeStateValues,
    }


class CheckboxWithMgmtTypeUrgencyValue(Checkbox):
    value = fields.String(
        enum=list(get_args(MgmntUrgencyType)),
        required=True,
    )


class TypeUrgencyOneOfSchema(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithMgmtTypeUrgencyValue,
    }


class IncidentParams(IncidentAndCaseParams):
    caller = fields.String(
        load_default="",
        example="Alice",
        description="Caller is the user on behalf of whom the incident is being reported within ServiceNow.",
    )
    urgency = fields.Nested(
        TypeUrgencyOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    impact = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    state_acknowledgement = fields.Nested(
        TypeStateOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    state_downtime = fields.Nested(
        DowntimeStateOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    state_recovery = fields.Nested(
        TypeStateOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )


class MgmntTypeCommon(BaseSchema):
    option = fields.String(
        enum=["case", "incident"],
        required=True,
        example="case",
    )


class MgmntTypeCaseParams(MgmntTypeCommon):
    params = fields.Nested(CaseParams, load_default=lambda: CaseParams().load({}))


class MgmntTypeIncidentParams(MgmntTypeCommon):
    params = fields.Nested(IncidentParams, load_default=lambda: IncidentParams().load({}))


class MgmntTypeSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "case": MgmntTypeCaseParams,
        "incident": MgmntTypeIncidentParams,
    }


class ServiceNowPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "servicenow",
        required=True,
        description="The ServiceNow plug-in.",
        example="servicenow",
    )
    servicenow_url = fields.String(
        required=True,
        example="https://myservicenow.com",
        description="Configure your ServiceNow URL here",
    )
    auth = fields.Nested(
        AuthSelector,
        required=True,
        description="The authentication credentials for the ServiceNow connection",
    )
    http_proxy = HTTP_PROXY_CREATE
    use_site_id_prefix = fields.Nested(
        SiteIDPrefixOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    optional_timeout = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
    )
    management_type = fields.Nested(
        MgmntTypeSelector,
        load_default=lambda: {"option": "incident", "params": IncidentParams().load({})},
    )


# Signl4 ------------------------------------------------------------


class SignL4TeamSecretStoreID(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class FarazSmsApiKeyStoreID(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class SignL4TeamSecret(ExplicitOrStoreOptions):
    secret = fields.String(
        required=True,
        example="team_secret_example",
    )


class FarazSmsApiKey(ExplicitOrStoreOptions):
    secret = fields.String(
        required=True,
        example="api_key_example",
    )


class SignL4ExplicitOrStoreSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": SignL4TeamSecret,
        "store": SignL4TeamSecretStoreID,
    }


class FarazSmsExplicitOrStoreSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": FarazSmsApiKey,
        "store": FarazSmsApiKeyStoreID,
    }


class Signl4PluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "signl4",
        required=True,
        description="The Signl4 plug-in.",
        example="signl4",
    )
    team_secret = fields.Nested(SignL4ExplicitOrStoreSelector, required=True)
    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    http_proxy = HTTP_PROXY_CREATE


class FarazSmsPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "farazsms",
        required=True,
        description="The Faraz SMS plug-in.",
        example="farazsms",
    )
    api_key = fields.Nested(FarazSmsExplicitOrStoreSelector, required=True)
    line_number = fields.String(
        required=True,
        example="3000505",
        description="The Faraz SMS sender line.",
    )
    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    http_proxy = HTTP_PROXY_CREATE


# Slack -------------------------------------------------------------


class SlackWebhookStore(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


def _validate_slack_uses_https(url: object) -> bool:
    if not isinstance(url, str):
        return False

    parsed = parse_url(url)
    if (
        isinstance(parsed.host, str)
        and parsed.host.endswith("slack.com")
        and parsed.scheme != "https"
    ):  # Mattermost uses the same plugin, but we allow HTTP there
        raise ValidationError("Slack Webhooks must use HTTPS")

    return True


class SlackWebhookURL(ExplicitOrStoreOptions):
    url = _URLOrMaskedSecret(
        required=True,
        example="https://example_webhook_url.com",
        schemes={"http", "https"},
        validate=_validate_slack_uses_https,
        description="Configure your Slack or Mattermost Webhook URL here. Slack Webhooks must use HTTPS. `******`, the masked value returned by the endpoints, keeps the saved value.",
    )


class SlackStoreOrExplicitURLSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": SlackWebhookURL,
        "store": SlackWebhookStore,
    }


class SlackPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "slack",
        required=True,
        description="The Slack plug-in.",
        example="slack",
    )
    webhook_url = fields.Nested(SlackStoreOrExplicitURLSelector, required=True)
    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    http_proxy = HTTP_PROXY_CREATE


# SMS API -----------------------------------------------------------


class SMSAPIPStoreID(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class SMSAPIExplicitPassword(ExplicitOrStoreOptions):
    password = fields.String(
        required=True,
        example="https://example_webhook_url.com",
    )


class SMSAPIPasswordSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": SMSAPIExplicitPassword,
        "store": SMSAPIPStoreID,
    }


class SMSAPIPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "sms_api",
        required=True,
        description="The SMS API plug-in.",
        example="sms_api",
    )
    modem_type = fields.String(
        enum=["trb140"],
        load_default="trb140",
        example="trb140",
        description="Choose what modem is used. Currently supported is only Teltonika-TRB140.",
    )
    modem_url = fields.URL(
        required=True,
        example="https://mymodem.mydomain.example",
        description="Configure your modem URL here",
    )
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    username = fields.String(
        required=True,
        example="username_a",
        description="Configure the user name here",
    )
    timeout = fields.String(
        load_default="10",
        example="10",
        description="Here you can configure timeout settings",
    )
    user_password = fields.Nested(
        SMSAPIPasswordSelector,
        required=True,
    )
    http_proxy = HTTP_PROXY_CREATE


# SMS ---------------------------------------------------------------


class SMSPluginBase(BaseSchema):
    plugin_name = fields.Constant(
        "sms",
        required=True,
        description="The SMS plug-in.",
        example="sms",
    )
    params = fields.List(
        fields.String,
        load_default=[],
        uniqueItems=True,
        description="The given parameters are available in scripts as NOTIFY_PARAMETER_1, NOTIFY_PARAMETER_2, etc. You may paste a text from your clipboard which contains several parts separated by ';' characters into the last input field. The text will then be split by these separators and the single parts are added into dedicated input fields.",
        example=["NOTIFY_PARAMETER_1", "NOTIFY_PARAMETER_1"],
    )


# Spectrum ----------------------------------------------------------


class SpectrumPluginBase(BaseSchema):
    plugin_name = fields.Constant(
        "spectrum",
        required=True,
        description="The Spectrum plug-in.",
        example="spectrum",
    )
    destination_ip = IPField(
        ip_type_allowed="ipv4",
        required=True,
        description="IP address of the Spectrum server receiving the SNMP trap",
    )
    snmp_community = fields.String(
        required=True,
        example="",
        description="SNMP community for the SNMP trap. The password entered here is stored in plain text within the monitoring site. This usually needed because the monitoring process needs to have access to the unencrypted password because it needs to submit it to authenticate with remote systems",
    )
    base_oid = fields.String(
        load_default="1.3.6.1.4.1.1234",
        example="1.3.6.1.4.1.1234",
        description="The base OID for the trap content",
    )


# Victorops ---------------------------------------------------------


class SplunkStoreID(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST


class SplunkURLExplicit(ExplicitOrStoreOptions):
    url = _SplunkURLOrMaskedSecret(
        required=True,
        description="`******`, the masked value returned by the endpoints, keeps the saved value.",
    )


class SplunkRESTEndpointSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": SplunkURLExplicit,
        "store": SplunkStoreID,
    }


class VictoropsPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "victorops",
        required=True,
        description="The Victorops plug-in.",
        example="victorops",
    )
    splunk_on_call_rest_endpoint = fields.Nested(SplunkRESTEndpointSelector, required=True)
    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE
    disable_ssl_cert_verification = DISABLE_SSL_CERT_VERIFICATION
    http_proxy = HTTP_PROXY_CREATE


# MSteams -----------------------------------------------------------


class MSTeamsURLResponse(ExplicitOrStoreOptions):
    store_id = PASSWORD_STORE_ID_SHOULD_EXIST
    url = fields.String(example="http://example_webhook_url.com")


class MSTeamsExplicitWebhookUrl(ExplicitOrStoreOptions):
    url = _URLOrMaskedSecret(
        required=True,
        example="http://example_webhook_url.com",
        description="`******`, the masked value returned by the endpoints, keeps the saved value.",
    )


class MSTeamsUrlOrStoreSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "explicit": MSTeamsExplicitWebhookUrl,
        "store": MSTeamsURLResponse,
    }


class MSTeamsPluginCreate(BaseSchema):
    plugin_name = fields.Constant(
        "msteams",
        required=True,
        description="The MicrosoftTeams plug-in.",
        example="msteams",
    )
    affected_host_groups = fields.Nested(
        Checkbox,
        load_default=lambda: {"state": "disabled"},
        description="Enable/disable if we show affected host groups in the created message",
    )
    host_details = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Enable/disable the details for host notifications",
    )
    service_details = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Enable/disable the details for service notifications",
    )
    host_summary = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Enable/disable the summary for host notifications",
    )
    service_summary = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Enable/disable the summary for service notifications",
    )
    host_title = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Enable/disable the title for host notifications",
    )
    service_title = fields.Nested(
        StrValueOneOfSchema,
        load_default=lambda: {"state": "disabled"},
        description="Enable/disable the title for service notifications",
    )
    http_proxy = HTTP_PROXY_CREATE
    url_prefix_for_links_to_checkmk = URL_PREFIX_FOR_LINKS_TO_CHECKMK_CREATE
    webhook_url = fields.Nested(MSTeamsUrlOrStoreSelector, required=True)


# -------------------------------------------------------------------


class PluginSelector(OneOfSchema):
    type_field = "plugin_name"
    type_field_remove = False
    type_schemas = {  # type: ignore[mutable-override]
        "asciimail": AsciiMailPluginCreate,
        "mail": HTMLMailPluginCreate,
        "cisco_webex_teams": CiscoWebexPluginCreate,
        "mkeventd": MkEventDPluginCreate,
        "ilert": IlertPluginCreate,
        "jira_issues": JiraPluginCreate,
        "opsgenie_issues": OpsGeniePluginCreate,
        "jsm_operations": JsmOperationsPluginCreate,
        "pagerduty": PagerDutyPluginCreate,
        "pushover": PushOverPluginCreate,
        "servicenow": ServiceNowPluginCreate,
        "signl4": Signl4PluginCreate,
        "farazsms": FarazSmsPluginCreate,
        "slack": SlackPluginCreate,
        "sms_api": SMSAPIPluginCreate,
        "sms": SMSPluginBase,
        "spectrum": SpectrumPluginBase,
        "victorops": VictoropsPluginCreate,
        "msteams": MSTeamsPluginCreate,
    }


class PluginNameBuiltInOrCustom(BaseSchema):
    plugin_name = fields.String(
        required=True,
        description="The plug-in name.",
        example="mail",
    )


class CancelPreviousNotification(BaseSchema):
    option = fields.Constant(
        PluginOptions.CANCEL.value,
        required=True,
        description="Cancel previous notifications",
        example=PluginOptions.CANCEL.value,
    )

    plugin_params = fields.Nested(
        PluginNameBuiltInOrCustom,
        required=True,
    )


class CreateNotificationsWithParameters(BaseSchema):
    option = fields.Constant(
        PluginOptions.WITH_PARAMS.value,
        required=True,
        description="Create notifications with parameters",
        example=PluginOptions.WITH_PARAMS.value,
    )
    plugin_params = fields.Nested(
        PluginSelector,
        required=True,
    )


class NonRegisteredCustomPlugin(BaseSchema):
    params = fields.List(
        fields.String,
        required=True,
        example=["param1", "param2", "param2"],
    )


class CustomPlugin(BaseSchema):
    plugin_name = fields.String(
        required=True,
        description="The custom plug-in name",
        example="mail",
    )

    @pre_load
    def _pre_load(self, data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:  # type: ignore[misc]  # noqa: ARG002
        return {k: v for k, v in data.items() if k in self.fields}

    @post_load(pass_original=True)
    def _post_load(  # type: ignore[misc]
        self,
        data: dict[str, Any],
        original_data: dict[str, Any],
        **_unused_args: Any,
    ) -> dict[str, Any]:
        dif: dict[str, Any] = {k: v for k, v in original_data.items() if k not in data}
        plugin_name = data["plugin_name"]

        if plugin_name in PluginSelector.type_schemas:
            raise ValidationError(
                f"{plugin_name} is a built-in plug-in, use the option "
                f"'{PluginOptions.WITH_PARAMS.value}'",
                field_name="plugin_name",
            )

        if plugin_name not in [n for (n, _) in user_script_choices("notifications")]:
            raise ValidationError(f"{plugin_name} does not exist")

        if plugin_name in notification_parameter_registry:
            instance = notification_parameter_registry[data["plugin_name"]]
            if isinstance(instance, NotificationParameters):
                form_spec = instance.parameter_form()
            elif instance.form_spec is not None:
                form_spec = instance.form_spec()
            else:
                form_spec = cast(Dictionary, LegacyValueSpec.wrap(instance.spec()))

            visitor = get_visitor(form_spec, VisitorOptions(migrate_values=False, mask_values=True))
            if validation_errors := visitor.validate(RawDiskData(dif)):
                joined_messages = ", ".join(error.message for error in validation_errors)

                # Parsing of legacy valuespec validate_datatype
                message = (
                    joined_messages
                    if ": " not in joined_messages
                    else joined_messages.split(": ")[-1]
                )
                if re.search("The entry (.*)", joined_messages) is not None:
                    raise ValidationError(
                        message="A required (sub-)field is missing.", field_name="plugin_params"
                    )

                # Output generic message
                raise ValidationError(message=message, field_name="plugin_params")
        else:
            NonRegisteredCustomPlugin().load(dif)

        return original_data


class CreateNotificationsWithCustomParameters(BaseSchema):
    option = fields.Constant(
        PluginOptions.WITH_CUSTOM_PARAMS.value,
        required=True,
        description="Create notifications with custom parameters",
        example=PluginOptions.WITH_CUSTOM_PARAMS.value,
    )
    plugin_params = fields.Nested(
        CustomPlugin,
        required=True,
    )


class NotificationBulkingWhenToBulkSelector(OneOfSchema):
    type_field = "when_to_bulk"
    type_field_remove = False
    type_schemas = {  # type: ignore[mutable-override]
        "always": AlwaysBulk,
        "timeperiod": TimePeriod,
    }


class NotificationBulkingValue(Checkbox):
    value = fields.Nested(
        NotificationBulkingWhenToBulkSelector,
        required=True,
    )


class NotificationBulk(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": NotificationBulkingValue,
    }


class StringCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithStrValue,
    }


class ListOfStringCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfStr,
    }


class TheFollowingUsers(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfStr,
    }


class ListOfContactGroupsCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfContactGroups,
    }


class ExplicitEmailAddressesCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfEmailAddresses,
    }


class CustomMacrosCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": MatchCustomMacros,
    }


class MatchSitesCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfSites,
    }


class MatchFolderCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithFolderStr,
    }


class MatchHostTagsCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxMatchHostTags,
    }


class MatchHostsCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfHosts,
    }


class MatchServiceGroupsCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfServiceGroups,
    }


class MatchServicesCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfStr,
    }


class MatchHostGroupsCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfHostGroups,
    }


class MatchLabelsCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfLabels,
    }


class MatchServiceGroupRegexCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfServiceGroupsRegex,
    }


class MatchCheckTypesCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfCheckTypes,
    }


class MatchContactGroupsCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithListOfContactGroups,
    }


class MatchServiceLevelsCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithFromToServiceLevels,
    }


class MatchTimePeriodCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxWithTimePeriod,
    }


class MatchHostEventTypeCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxHostEventType,
    }


class MatchServiceEventTypeCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxServiceEventType,
    }


class RestrictNotificationNumCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxRestrictNotificationNumbers,
    }


class ThrottlePeriodicNotificationsCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxThrottlePeriodicNotifcations,
    }


class EventConsoleAlertCheckbox(CheckboxOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        "disabled": Checkbox,
        "enabled": CheckboxEventConsoleAlerts,
    }


class RuleProperties(BaseSchema):
    description = fields.String(
        description="A description or title of this rule.",
        example="Notify all contacts of a host/service via HTML email",
        required=True,
    )
    comment = fields.String(
        description="An optional comment that may be used to explain the purpose of this object.",
        example="An example comment",
    )
    documentation_url = fields.String(
        description="An optional URL pointing to documentation or any other page. This will be displayed as an icon and open a new page when clicked.",
        example="http://link/to/documentation",
    )
    do_not_apply_this_rule = fields.Nested(
        Checkbox,
        description="Disabled rules are kept in the configuration but are not applied.",
        example={"state": "enabled"},
        load_default=lambda: {"state": "disabled"},
    )
    allow_users_to_deactivate = fields.Nested(
        Checkbox,
        description="If you set this option then users are allowed to deactivate notifications that are created by this rule.",
        example={"state": "enabled"},
        load_default=lambda: {"state": "enabled"},
    )


class PluginOptionsSelector(OptionOneOfSchema):
    type_schemas = {  # type: ignore[mutable-override]
        PluginOptions.CANCEL.value: CancelPreviousNotification,
        PluginOptions.WITH_PARAMS.value: CreateNotificationsWithParameters,
        PluginOptions.WITH_CUSTOM_PARAMS.value: CreateNotificationsWithCustomParameters,
    }


class RuleNotificationMethod(BaseSchema):
    notify_plugin = fields.Nested(
        PluginOptionsSelector,
        required=True,
    )
    notification_bulking = fields.Nested(
        NotificationBulk,
        load_default=lambda: {"state": "disabled"},
    )


class ContactSelection(BaseSchema):
    all_contacts_of_the_notified_object = fields.Nested(
        Checkbox,
        load_default=lambda: {"state": "enabled"},
    )
    all_users = fields.Nested(
        Checkbox,
        load_default=lambda: {"state": "disabled"},
    )
    all_users_with_an_email_address = fields.Nested(
        Checkbox,
        load_default=lambda: {"state": "disabled"},
    )
    the_following_users = fields.Nested(
        TheFollowingUsers,
        load_default=lambda: {"state": "disabled"},
    )
    members_of_contact_groups = fields.Nested(
        ListOfContactGroupsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    explicit_email_addresses = fields.Nested(
        ExplicitEmailAddressesCheckbox,
        description="Send notifications to the following explicit email addresses (non-Cloud editions only).",
    )
    restrict_by_contact_groups = fields.Nested(
        ListOfContactGroupsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    restrict_by_custom_macros = fields.Nested(
        CustomMacrosCheckbox,
        load_default=lambda: {"state": "disabled"},
    )

    @pre_load
    def _require_explicit_email_addresses_when_allowed(  # type: ignore[misc]
        self, data: dict[str, Any], **_kwargs: Any
    ) -> dict[str, Any]:
        # manually load the default
        if (
            version.edition(paths.omd_root) != version.Edition.CLOUD
            and "explicit_email_addresses" not in data
        ):
            data["explicit_email_addresses"] = {"state": "disabled"}
        return data

    @post_load
    def _validate_explicit_email_addresses_not_in_cloud(  # type: ignore[misc]
        self, data: dict[str, Any], **_kwargs: Any
    ) -> dict[str, Any]:
        """Forbid explicit_email_addresses in Cloud edition"""
        if version.edition(paths.omd_root) == version.Edition.CLOUD and (
            "explicit_email_addresses" in data
            and data["explicit_email_addresses"].get("state") == "enabled"
        ):
            raise ValidationError(
                "The field 'explicit_email_addresses' is not allowed in the Cloud edition.",
                field_name="explicit_email_addresses",
            )
        return data


class RuleConditions(BaseSchema):
    match_sites = fields.Nested(
        MatchSitesCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_folder = fields.Nested(
        MatchFolderCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_host_tags = fields.Nested(
        MatchHostTagsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_host_labels = fields.Nested(
        MatchLabelsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_host_groups = fields.Nested(
        MatchHostGroupsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_hosts = fields.Nested(
        MatchHostsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_exclude_hosts = fields.Nested(
        MatchHostsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_service_labels = fields.Nested(
        MatchLabelsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_service_groups = fields.Nested(
        MatchServiceGroupsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_exclude_service_groups = fields.Nested(
        MatchServiceGroupsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_service_groups_regex = fields.Nested(
        MatchServiceGroupRegexCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_exclude_service_groups_regex = fields.Nested(
        MatchServiceGroupRegexCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_services = fields.Nested(
        MatchServicesCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_exclude_services = fields.Nested(
        MatchServicesCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_check_types = fields.Nested(
        MatchCheckTypesCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_plugin_output = fields.Nested(
        StringCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_contact_groups = fields.Nested(
        MatchContactGroupsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_service_levels = fields.Nested(
        MatchServiceLevelsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_only_during_time_period = fields.Nested(
        MatchTimePeriodCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_host_event_type = fields.Nested(
        MatchHostEventTypeCheckbox,
        load_default=lambda: {"state": "enabled", "value": HostEventType().load({})},
    )
    match_service_event_type = fields.Nested(
        MatchServiceEventTypeCheckbox,
        load_default=lambda: {"state": "enabled", "value": ServiceEventType().load({})},
    )
    restrict_to_notification_numbers = fields.Nested(
        RestrictNotificationNumCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    throttle_periodic_notifications = fields.Nested(
        ThrottlePeriodicNotificationsCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    match_notification_comment = fields.Nested(
        StringCheckbox,
        load_default=lambda: {"state": "disabled"},
    )
    event_console_alerts = fields.Nested(
        EventConsoleAlertCheckbox,
        load_default=lambda: {"state": "disabled"},
        description=EVENT_CONSOLE_ALERTS_DESCRIPTION,
    )


class RuleNotification(BaseSchema):
    rule_properties = fields.Nested(
        RuleProperties,
        required=True,
    )
    notification_method = fields.Nested(
        RuleNotificationMethod,
        required=True,
    )
    contact_selection = fields.Nested(
        ContactSelection,
        load_default=lambda: ContactSelection().load({}),
    )
    conditions = fields.Nested(
        RuleConditions,
        load_default=lambda: RuleConditions().load({}),
    )


class NotificationRuleRequest(BaseSchema):
    rule_config = fields.Nested(
        RuleNotification,
        required=True,
        description="",
        example=notification_rule_request_example(),
    )
