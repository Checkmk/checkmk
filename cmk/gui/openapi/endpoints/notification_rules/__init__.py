#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

"""Notification Rules

The notification rules endpoints give you the flexibility to create, edit, delete, move and show
all notification rules configured.

* POST for creating new notification rules.
* PUT for updating current notification rules.
* LIST for listing all current notification rules.
* GET for getting a single notification rule.
* DELETE for deleting a single notification rule.
* MOVE for changing the position of a notification rule within the rule chain.

"""

import json
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any, cast

from cmk import fields
from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.user import UserId
from cmk.events.notify_types import (
    EventRule,
    NotificationParameterID,
    NotificationParameterItem,
    NotificationRuleID,
    NotifyPluginParamsDict,
    PluginNameWithParameters,
)
from cmk.gui.config import active_config
from cmk.gui.http import Response
from cmk.gui.i18n import _
from cmk.gui.logged_in import user
from cmk.gui.openapi.api_endpoints.notification_rule.masking import (
    contains_masked_password,
    masked_notify_plugin,
    MASKED_PASSWORD,
    MaskedPasswordWithoutStoredValue,
    restore_masked_passwords,
)
from cmk.gui.openapi.api_endpoints.notification_rule.utils import (
    need_rule_write_permissions,
    RO_PERMISSIONS,
    RW_PERMISSIONS,
)
from cmk.gui.openapi.endpoints.notification_rules.request_schemas import NotificationRuleRequest
from cmk.gui.openapi.endpoints.notification_rules.response_schemas import (
    NotificationRuleResponse,
    NotificationRuleResponseCollection,
)
from cmk.gui.openapi.restful_objects import constructors, Endpoint
from cmk.gui.openapi.restful_objects.constructors import domain_object
from cmk.gui.openapi.restful_objects.registry import EndpointRegistry
from cmk.gui.openapi.restful_objects.type_defs import DomainObject
from cmk.gui.openapi.shared_endpoint_families.notification_rules import NOTIFICATION_RULES_FAMILY
from cmk.gui.openapi.utils import ProblemException, serve_json
from cmk.gui.rest_api_types.notifications_rule_types import (
    APINotificationRule,
    SecretInUnknownFormat,
)
from cmk.gui.user_sites import activation_sites
from cmk.gui.watolib.audit_log import make_audit_log_change_hook
from cmk.gui.watolib.notification_parameter import with_secrets_as_passwords
from cmk.gui.watolib.notifications import (
    BulkNotAllowedException,
    may_use_notification_plugin,
    need_notification_plugin_permission,
    need_notification_read_permissions,
    NotificationParameterConfigFile,
    NotificationRule,
    NotificationRuleConfigFile,
    save_parameters_for_rule,
)
from cmk.gui.watolib.pending_changes import (
    index_update_change_hook,
    PendingChanges,
    PendingChangesStore,
)
from cmk.livestatus_client import SiteConfigurations
from cmk.utils.encoding import json_encode

RULE_ID = {
    "rule_id": fields.String(
        required=True,
        description="The notification rule ID.",
        example="5425d554-5741-4bbf-b907-1a391dfab5bb",
    )
}


@Endpoint(
    constructors.object_href("notification_rule", "{rule_id}"),
    "cmk/show",
    method="get",
    tag_group="Setup",
    path_params=[RULE_ID],
    response_schema=NotificationRuleResponse,
    additional_status_codes=[HTTPStatus.INTERNAL_SERVER_ERROR],
    permissions_required=RO_PERMISSIONS,
    family_name=NOTIFICATION_RULES_FAMILY.name,
)
def show_rule(params: Mapping[str, Any]) -> Response:
    """Show a notification rule

    Secrets are returned as `******`.
    """
    need_notification_read_permissions(user)

    notification_rules: list[EventRule] = NotificationRuleConfigFile().load_for_reading()
    for index, rule in enumerate(notification_rules):
        if rule["rule_id"] == params["rule_id"]:
            return serve_json(
                _serialize_notification_rule(
                    _masked_rule(rule, NotificationParameterConfigFile().load_for_reading()), index
                )
            )
    raise ProblemException(
        status=HTTPStatus.NOT_FOUND,
        title=_("The requested notification rule was not found"),
        detail=_("The rule_id %(rule_id)s does not exist.") % {"rule_id": params["rule_id"]},
    )


@Endpoint(
    constructors.collection_href("notification_rule"),
    ".../collection",
    method="get",
    tag_group="Setup",
    response_schema=NotificationRuleResponseCollection,
    additional_status_codes=[HTTPStatus.INTERNAL_SERVER_ERROR],
    permissions_required=RO_PERMISSIONS,
    family_name=NOTIFICATION_RULES_FAMILY.name,
)
def show_rules(params: Mapping[str, Any]) -> Response:  # noqa: ARG001
    """Show all notification rules

    The rules are returned in the order in which they are evaluated. Each rule exposes its
    current position in the chain as the `rule_index` extension. The plug-in parameters of a rule
    are only included if you have the permission for its notification method. Secrets are
    returned as `******`.
    """
    need_notification_read_permissions(user)
    parameters = NotificationParameterConfigFile().load_for_reading()
    return serve_json(
        constructors.collection_object(
            domain_type="notification_rule",
            value=[
                _serialize_notification_rule(_masked_rule(config, parameters), index)
                for index, config in enumerate(NotificationRuleConfigFile().load_for_reading())
            ],
        )
    )


@Endpoint(
    constructors.collection_href("notification_rule"),
    "cmk/create",
    method="post",
    tag_group="Setup",
    request_schema=NotificationRuleRequest,
    response_schema=NotificationRuleResponse,
    additional_status_codes=[HTTPStatus.INTERNAL_SERVER_ERROR],
    permissions_required=RW_PERMISSIONS,
    family_name=NOTIFICATION_RULES_FAMILY.name,
)
def post_rule(params: Mapping[str, Any]) -> Response:
    """Create a notification rule

    The new rule is appended to the end of the rule chain. Use the move endpoint to change its
    position afterwards. A secret must not be `******`, the masked value the endpoints return.
    """
    need_rule_write_permissions(user)

    notification_rules: list[EventRule] = NotificationRuleConfigFile().load_for_modification()
    rule_from_request = NotificationRule.from_api_request(params["body"]["rule_config"])
    need_notification_plugin_permission(
        user, rule_from_request.notification_method.notify_plugin.plugin_name
    )

    try:
        new_rule = _rule_with_saved_parameters(rule_from_request, saved_rule=None)
    except BulkNotAllowedException as exc:
        raise ProblemException(
            status=HTTPStatus.BAD_REQUEST,
            title=_("Building bulks is not allowed"),
            detail=str(exc),
        )
    except MaskedPasswordWithoutStoredValue:
        raise _masked_password_problem()

    notification_rules.append(new_rule)
    NotificationRuleConfigFile().rule_created(
        rules=notification_rules,
        pprint_value=active_config.wato_pprint_config,
        pending_changes=_pending_changes(
            active_config.sites,
            use_git=active_config.wato_use_git,
            local_site=omd_site(),
            user_id=user.id,
        ),
    )

    return serve_json(
        data=_serialize_notification_rule(
            _masked_rule(new_rule, NotificationParameterConfigFile().load_for_reading()),
            len(notification_rules) - 1,
        )
    )


@Endpoint(
    constructors.object_href("notification_rule", "{rule_id}"),
    "cmk/update",
    method="put",
    tag_group="Setup",
    path_params=[RULE_ID],
    request_schema=NotificationRuleRequest,
    response_schema=NotificationRuleResponse,
    additional_status_codes=[HTTPStatus.INTERNAL_SERVER_ERROR],
    permissions_required=RW_PERMISSIONS,
    family_name=NOTIFICATION_RULES_FAMILY.name,
)
def put_rule(params: Mapping[str, Any]) -> Response:
    """Update a notification rule

    The position of the rule within the rule chain is not changed. Use the move endpoint for that.
    A secret sent as `******`, the masked value the endpoints return, keeps the saved secret if
    the parameters of the notification method are unchanged. To change them, send the actual
    secrets.
    """
    need_rule_write_permissions(user)

    notification_rules: list[EventRule] = NotificationRuleConfigFile().load_for_modification()
    rule_id = NotificationRuleID(params["rule_id"])
    for n, rule in enumerate(notification_rules):
        if rule["rule_id"] == rule_id:
            need_notification_plugin_permission(user, rule["notify_plugin"][0])
            rule_from_request = NotificationRule.from_api_request(params["body"]["rule_config"])
            need_notification_plugin_permission(
                user, rule_from_request.notification_method.notify_plugin.plugin_name
            )
            rule_from_request.rule_id = rule_id
            if _has_masked_password_with_changed_parameters(
                rule_from_request,
                params["body"]["rule_config"]["notification_method"]["notify_plugin"][
                    "plugin_params"
                ],
                saved_rule=rule,
            ):
                raise ProblemException(
                    status=HTTPStatus.BAD_REQUEST,
                    title=_("Masked secret"),
                    detail=_(
                        '"%(masked)s" only keeps the saved secret if the parameters of the '
                        "notification method are unchanged. Send the actual secrets to change them."
                    )
                    % {"masked": MASKED_PASSWORD},
                )

            try:
                modified_rule = _rule_with_saved_parameters(rule_from_request, saved_rule=rule)
            except BulkNotAllowedException as exc:
                raise ProblemException(
                    status=HTTPStatus.BAD_REQUEST,
                    title=_("Building bulks is not allowed"),
                    detail=str(exc),
                )
            except MaskedPasswordWithoutStoredValue:
                raise _masked_password_problem()

            notification_rules[n] = modified_rule
            NotificationRuleConfigFile().rule_updated(
                rules=notification_rules,
                rule_number=str(n),
                pprint_value=active_config.wato_pprint_config,
                pending_changes=_pending_changes(
                    active_config.sites,
                    use_git=active_config.wato_use_git,
                    local_site=omd_site(),
                    user_id=user.id,
                ),
            )

            return serve_json(
                data=_serialize_notification_rule(
                    _masked_rule(
                        modified_rule, NotificationParameterConfigFile().load_for_reading()
                    ),
                    n,
                )
            )

    raise ProblemException(
        status=HTTPStatus.NOT_FOUND,
        title=_("Not found"),
        detail=_("The rule_id %(rule_id)s does not exist.") % {"rule_id": rule_id},
    )


@Endpoint(
    constructors.object_action_href("notification_rule", "{rule_id}", "delete"),
    ".../delete",
    method="post",
    tag_group="Setup",
    path_params=[RULE_ID],
    output_empty=True,
    permissions_required=RW_PERMISSIONS,
    family_name=NOTIFICATION_RULES_FAMILY.name,
)
def delete_rule(params: Mapping[str, Any]) -> Response:
    """Delete a notification rule"""
    need_rule_write_permissions(user)

    config_file = NotificationRuleConfigFile()
    notification_rules: list[EventRule] = []
    rule_number: str | None = None
    for n, rule in enumerate(config_file.load_for_modification()):
        if rule["rule_id"] == NotificationRuleID(params["rule_id"]):
            need_notification_plugin_permission(user, rule["notify_plugin"][0])
            rule_number = str(n)
        else:
            notification_rules.append(rule)

    if rule_number is not None:
        config_file.rule_deleted(
            rules=notification_rules,
            rule_number=rule_number,
            pprint_value=active_config.wato_pprint_config,
            pending_changes=_pending_changes(
                active_config.sites,
                use_git=active_config.wato_use_git,
                local_site=omd_site(),
                user_id=user.id,
            ),
        )
    return Response(status=HTTPStatus.NO_CONTENT)


def _masked_rule(
    rule: EventRule,
    parameters: Mapping[str, Mapping[NotificationParameterID, NotificationParameterItem]],
) -> NotificationRule:
    """The rule with its notification parameters, their passwords masked

    Raises:
        ProblemException: if a saved secret cannot be converted to a password
    """
    try:
        return NotificationRule.from_mk_file_format(
            rule,
            masked_notify_plugin(parameters, rule["notify_plugin"]),
        )
    except SecretInUnknownFormat:
        raise _unknown_secret_format_problem(rule) from None


def _has_masked_password_with_changed_parameters(
    rule_from_request: NotificationRule,
    plugin_params_from_request: Mapping[str, object],
    saved_rule: EventRule,
) -> bool:
    """Whether the rule of a request has a masked password and other plug-in parameters than
    the saved rule returns

    A masked password only keeps the saved password if the plug-in parameters are sent back
    unchanged, so the saved password is never sent to a destination it was not entered for. The
    parameters are compared as the endpoints return them, the passwords in the saved format
    differ by their IDs.
    """
    _plugin_name, parameters = rule_from_request.plugin_with_parameters()
    if parameters is None or not contains_masked_password(parameters):
        return False
    try:
        saved_rule_masked = NotificationRule.from_mk_file_format(
            saved_rule,
            masked_notify_plugin(
                NotificationParameterConfigFile().load_for_reading(), saved_rule["notify_plugin"]
            ),
        )
    except SecretInUnknownFormat:
        # There is no saved password to keep, which the restore of the passwords rejects
        return False
    return _as_json(plugin_params_from_request) != _as_json(
        saved_rule_masked.api_response()["notification_method"]["notify_plugin"]["plugin_params"]
    )


def _as_json(value: object) -> object:
    """The value as a client receives it, e.g. with lists instead of tuples"""
    return json.loads(json_encode(value))


def _rule_with_saved_parameters(rule: NotificationRule, saved_rule: EventRule | None) -> EventRule:
    """The rule to save, after its notification parameters are saved

    `saved_rule` is the rule that is edited, None for a new rule.

    Raises:
        BulkNotAllowedException: if the rule builds bulks with a method that cannot
        MaskedPasswordWithoutStoredValue: if there is no saved password for a masked password
    """
    return rule.to_mk_file_format(
        save_parameters_for_rule(
            _with_restored_passwords(rule.plugin_with_parameters(), saved_rule),
            pprint_value=active_config.wato_pprint_config,
        )
    )


def _with_restored_passwords(
    notify_plugin: PluginNameWithParameters, saved_rule: EventRule | None
) -> PluginNameWithParameters:
    """The parameters with the saved passwords of the rule for the passwords sent masked"""
    plugin_name, parameters = notify_plugin
    if parameters is None:
        return notify_plugin
    saved_properties: object = None
    if saved_rule is not None:
        saved_plugin_name, saved_parameter_id = saved_rule["notify_plugin"]
        if saved_plugin_name == plugin_name and saved_parameter_id is not None:
            saved = (
                NotificationParameterConfigFile()
                .load_for_reading()
                .get(plugin_name, {})
                .get(saved_parameter_id)
            )
            try:
                saved_properties = (
                    None
                    if saved is None
                    else with_secrets_as_passwords(plugin_name, saved)["parameter_properties"]
                )
            except SecretInUnknownFormat:
                # A saved secret that cannot be read cannot be kept, but the rule can be
                # repaired by sending the actual secret
                saved_properties = None
    return (
        plugin_name,
        cast(NotifyPluginParamsDict, restore_masked_passwords(parameters, saved_properties)),
    )


def _masked_password_problem() -> ProblemException:
    return ProblemException(
        status=HTTPStatus.BAD_REQUEST,
        title=_("Masked secret"),
        detail=_(
            '"%(masked)s" means "keep the saved secret", but there is no saved secret to keep '
            "here. Send the actual secret."
        )
        % {"masked": MASKED_PASSWORD},
    )


def _unknown_secret_format_problem(rule: EventRule) -> ProblemException:
    return ProblemException(
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
        title=_("Saved secret cannot be read"),
        detail=_(
            'The secret of the notification method "%(method)s" of the rule %(rule_id)s is saved '
            "in a format that cannot be converted to a password. Save the notification "
            "parameter of this rule again in the Setup."
        )
        % {"method": rule["notify_plugin"][0], "rule_id": rule["rule_id"]},
    )


def _with_plugin_params(
    rule_config: APINotificationRule,
    plugin_params: Mapping[str, object],
) -> dict[str, object]:
    """The rule with its plug-in parameters replaced by the given ones"""
    notification_method = rule_config["notification_method"]
    return {
        **rule_config,
        "notification_method": {
            **notification_method,
            "notify_plugin": {
                **notification_method["notify_plugin"],
                "plugin_params": plugin_params,
            },
        },
    }


def _api_rule_config(rule: NotificationRule) -> Mapping[str, object]:
    rule_config = rule.api_response()
    plugin_name = rule.notification_method.notify_plugin.plugin_name
    if may_use_notification_plugin(user, plugin_name):
        return rule_config
    return _with_plugin_params(rule_config, {"plugin_name": plugin_name})


def _serialize_notification_rule(rule: NotificationRule, rule_index: int) -> DomainObject:
    return domain_object(
        domain_type="notification_rule",
        identifier=str(rule.rule_id),
        title=rule.rule_properties.description,
        extensions={"rule_config": _api_rule_config(rule), "rule_index": rule_index},
        editable=True,
        deletable=True,
    )


def register(endpoint_registry: EndpointRegistry) -> None:
    endpoint_registry.register(show_rule)
    endpoint_registry.register(show_rules)
    endpoint_registry.register(post_rule)
    endpoint_registry.register(put_rule)
    endpoint_registry.register(delete_rule)


def _pending_changes(
    sites: SiteConfigurations,
    *,
    use_git: bool,
    local_site: SiteId,
    user_id: UserId | None,
) -> PendingChanges:
    return PendingChanges(
        activation_sites=activation_sites(sites),
        local_site=local_site,
        acting_user=user_id,
        store=PendingChangesStore(),
        hooks=(make_audit_log_change_hook(use_git=use_git), index_update_change_hook),
    )
