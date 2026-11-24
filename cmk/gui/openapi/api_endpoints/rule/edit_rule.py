#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus
from typing import Annotated

from cmk.gui.logged_in import user
from cmk.gui.openapi.framework import (
    ApiContext,
    APIVersion,
    EndpointBehavior,
    EndpointDoc,
    EndpointHandler,
    EndpointMetadata,
    EndpointPermissions,
    PathParam,
    VersionedEndpoint,
)
from cmk.gui.openapi.framework.model.converter import folder_tree_of_request
from cmk.gui.openapi.framework.model.response import ApiResponse
from cmk.gui.openapi.restful_objects.constructors import object_href
from cmk.gui.openapi.utils import ProblemException
from cmk.gui.watolib.configuration_bundle_store import is_locked_by_config_bundle
from cmk.gui.watolib.configuration_bundles import prepare_bundle_sync
from cmk.gui.watolib.password_store import trusted_explicit_password_ids
from cmk.web.utils import permission_verification as permissions

from ._family import RULE_FAMILY
from ._utils import (
    create_rule_object,
    get_rule_by_id,
    make_pending_changes,
    need_may_edit_ruleset,
    rule_etag,
    RW_PERMISSIONS,
    serialize_rule,
    validate_value,
)
from .models.request_models import UpdateRuleModel
from .models.response_models import RuleObjectModel


def edit_rule_v1(
    api_context: ApiContext,
    body: UpdateRuleModel,
    rule_id: Annotated[
        str,
        PathParam(
            description="The ID of the rule.", example="0a168697-14a2-48d0-9c3c-ca65569a39e2"
        ),
    ],
) -> ApiResponse[RuleObjectModel]:
    """Modify a rule"""
    user.need_permission("wato.edit")
    user.need_permission("wato.rulesets")

    rule_entry = get_rule_by_id(folder_tree_of_request(api_context), rule_id)
    need_may_edit_ruleset(rule_entry.ruleset)

    folder = rule_entry.folder
    folder.permissions.need_permission("write", user)

    ruleset = rule_entry.ruleset
    rulesets = rule_entry.all_rulesets
    current_rule = rule_entry.rule

    validate_value(ruleset.rulespec, body.value_raw)
    # The value is stored as sent, apart from the IDs of explicit passwords
    value = trusted_explicit_password_ids(body.value_raw)

    new_rule = create_rule_object(folder, ruleset, body.conditions, body.properties, value, rule_id)
    # A rule of a Quick Setup bundle stays in the bundle
    new_rule.locked_by = current_rule.locked_by

    if (
        is_locked_by_config_bundle(rule_entry.rule.locked_by)
        and rule_entry.rule.conditions != new_rule.conditions
    ):
        raise ProblemException(
            status=HTTPStatus.BAD_REQUEST,
            title="Rule is managed by Quick setup",
            detail="Conditions cannot be modified for rules managed by Quick setup.",
        )

    sync_bundle = prepare_bundle_sync(new_rule, tree=folder_tree_of_request(api_context))
    pending_changes = make_pending_changes(api_context)
    ruleset.edit_rule(current_rule, new_rule, pending_changes=pending_changes)
    rulesets.save_folder(
        folder, pprint_value=api_context.config.wato_pprint_config, debug=api_context.config.debug
    )
    sync_bundle(
        pprint_value=api_context.config.wato_pprint_config,
        debug=api_context.config.debug,
        pending_changes=pending_changes,
    )

    new_rule_entry = get_rule_by_id(folder_tree_of_request(api_context), rule_id)
    return ApiResponse(
        body=serialize_rule(new_rule_entry, api_context),
        status_code=HTTPStatus.OK,
        etag=rule_etag(new_rule_entry.rule),
    )


ENDPOINT_EDIT_RULE = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=object_href("rule", "{rule_id}"),
        link_relation=".../update",
        method="put",
    ),
    permissions=EndpointPermissions(
        required=permissions.AllPerm(
            [
                RW_PERMISSIONS,
                # Checked if the edit changes the DCD connections of the rule's bundle. Only the
                # editions with the DCD register this permission.
                permissions.Optional(permissions.OkayToIgnorePerm("wato.dcd_connections")),
            ]
        )
    ),
    doc=EndpointDoc(family=RULE_FAMILY.name),
    behavior=EndpointBehavior(etag="output"),
    versions={APIVersion.V1: EndpointHandler(handler=edit_rule_v1)},
)
