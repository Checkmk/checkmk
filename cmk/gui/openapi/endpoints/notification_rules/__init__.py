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

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any, cast

from cmk import fields
from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.user import UserId
from cmk.events.notify_types import EventRule, NotificationRuleID
from cmk.gui.config import active_config
from cmk.gui.http import Response
from cmk.gui.i18n import _
from cmk.gui.logged_in import user
from cmk.gui.openapi.api_endpoints.notification_rule.utils import (
    need_rule_write_permissions,
    RO_PERMISSIONS,
    RW_PERMISSIONS,
)
from cmk.gui.openapi.endpoints.notification_rules._masking import (
    contains_masked_secret,
    mask_secrets,
    MASKED_PASSWORD,
    MaskedSecretWithoutSavedValue,
    restore_masked_secrets,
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
from cmk.gui.rest_api_types.notifications_rule_types import APINotificationRule
from cmk.gui.user_sites import activation_sites
from cmk.gui.watolib.audit_log import make_audit_log_change_hook
from cmk.gui.watolib.notifications import (
    BulkNotAllowedException,
    may_use_notification_plugin,
    need_notification_plugin_permission,
    need_notification_read_permissions,
    NotificationParameterConfigFile,
    NotificationRule,
    NotificationRuleConfigFile,
    plugin_with_parameters_of_rule,
    save_parameters_for_rule,
)
from cmk.gui.watolib.pending_changes import (
    index_update_change_hook,
    PendingChanges,
    PendingChangesStore,
)
from cmk.livestatus_client import SiteConfigurations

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
            return serve_json(_serialize_notification_rule(_rule_from_file(rule), index))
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
                _serialize_notification_rule(
                    NotificationRule.from_mk_file_format(
                        config, plugin_with_parameters_of_rule(parameters, config["notify_plugin"])
                    ),
                    index,
                )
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
    rule_from_request = NotificationRule.from_api_request(
        _with_restored_secrets(params["body"]["rule_config"], rule_from_file=None)
    )
    need_notification_plugin_permission(
        user, rule_from_request.notification_method.notify_plugin.plugin_name
    )

    try:
        new_rule = _rule_with_saved_parameters(rule_from_request)
    except BulkNotAllowedException as exc:
        raise ProblemException(
            status=HTTPStatus.BAD_REQUEST,
            title=_("Building bulks is not allowed"),
            detail=str(exc),
        )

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
        data=_serialize_notification_rule(rule_from_request, len(notification_rules) - 1)
    )


@Endpoint(
    constructors.object_href("notification_rule", "{rule_id}"),
    "cmk/update",
    method="put",
    tag_group="Setup",
    path_params=[RULE_ID],
    request_schema=NotificationRuleRequest,
    response_schema=NotificationRuleResponse,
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
            rule_from_request = NotificationRule.from_api_request(
                _with_restored_secrets(params["body"]["rule_config"], rule_from_file=rule)
            )
            need_notification_plugin_permission(
                user, rule_from_request.notification_method.notify_plugin.plugin_name
            )
            rule_from_request.rule_id = rule_id

            try:
                modified_rule = _rule_with_saved_parameters(rule_from_request)
            except BulkNotAllowedException as exc:
                raise ProblemException(
                    status=HTTPStatus.BAD_REQUEST,
                    title=_("Building bulks is not allowed"),
                    detail=str(exc),
                )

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

            return serve_json(data=_serialize_notification_rule(rule_from_request, n))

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
    return _with_plugin_params(
        rule_config,
        mask_secrets(rule_config["notification_method"]["notify_plugin"]["plugin_params"])
        if may_use_notification_plugin(user, plugin_name)
        else {"plugin_name": plugin_name},
    )


def _rule_from_file(rule: EventRule) -> NotificationRule:
    return NotificationRule.from_mk_file_format(
        rule,
        plugin_with_parameters_of_rule(
            NotificationParameterConfigFile().load_for_reading(), rule["notify_plugin"]
        ),
    )


def _rule_with_saved_parameters(rule: NotificationRule) -> EventRule:
    """The rule to save, after its notification parameters are saved

    Raises:
        BulkNotAllowedException: if the rule builds bulks with a method that cannot
    """
    return rule.to_mk_file_format(
        save_parameters_for_rule(
            rule.plugin_with_parameters(), pprint_value=active_config.wato_pprint_config
        )
    )


def _with_restored_secrets(
    rule_config_from_request: APINotificationRule,
    rule_from_file: EventRule | None,
) -> APINotificationRule:
    """The rule of a request with the masked secrets replaced by the saved ones

    `rule_from_file` is the rule that is edited, None for a new rule. A masked secret only keeps
    the saved secret if the plug-in parameters are sent back unchanged, so the saved secret is
    never sent to a destination it was not entered for.

    Raises:
        ProblemException: if there is no saved secret for a masked secret, or if the plug-in
            parameters with a masked secret are changed
    """
    plugin_params_from_request = rule_config_from_request["notification_method"]["notify_plugin"][
        "plugin_params"
    ]
    saved_plugin_params = (
        None
        if rule_from_file is None
        else _rule_from_file(rule_from_file).api_response()["notification_method"]["notify_plugin"][
            "plugin_params"
        ]
    )
    if (
        saved_plugin_params is not None
        and contains_masked_secret(plugin_params_from_request)
        and plugin_params_from_request != mask_secrets(saved_plugin_params)
    ):
        raise ProblemException(
            status=HTTPStatus.BAD_REQUEST,
            title=_("Masked secret"),
            detail=_(
                '"%(masked)s" only keeps the saved secret if the parameters of the notification '
                "method are unchanged. Send the actual secrets to change them."
            )
            % {"masked": MASKED_PASSWORD},
        )
    try:
        plugin_params = restore_masked_secrets(plugin_params_from_request, saved_plugin_params)
    except MaskedSecretWithoutSavedValue:
        raise ProblemException(
            status=HTTPStatus.BAD_REQUEST,
            title=_("Masked secret"),
            detail=_(
                '"%(masked)s" means "keep the saved secret", but there is no saved secret to keep '
                "here. Send the actual secret."
            )
            % {"masked": MASKED_PASSWORD},
        )
    # Only each "******" was replaced by the saved secret at the same position, so the rule
    # is still the validated rule of the request
    return cast(APINotificationRule, _with_plugin_params(rule_config_from_request, plugin_params))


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
