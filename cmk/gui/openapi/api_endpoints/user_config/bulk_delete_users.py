#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from cmk.gui.openapi.framework import (
    ApiContext,
    APIVersion,
    EndpointDoc,
    EndpointHandler,
    EndpointMetadata,
    EndpointPermissions,
    VersionedEndpoint,
)
from cmk.gui.openapi.restful_objects.constructors import domain_type_action_href
from cmk.gui.openapi.shared_endpoint_families.user_config import USER_CONFIG_FAMILY
from cmk.gui.permissions import all_permissions
from cmk.gui.userdb import get_user_attributes
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib.user_element_handover import (
    element_kinds,
    roles_to_check_for_instance_permissions,
)
from cmk.gui.watolib.users import delete_users, user_features_registry

from ._utils import make_pending_changes, RW_PERMISSIONS
from .models.request_models import BulkDeleteUsersModel
from .models.response_models import (
    DeletedUsersModel,
    HandedOverElementModel,
    OrphanedElementModel,
)


def bulk_delete_users(api_context: ApiContext, body: BulkDeleteUsersModel) -> DeletedUsersModel:
    """Delete users and hand their published elements over to new owners"""
    result = delete_users(
        [entry.username for entry in body.users],
        user_features_registry.features().sites,
        user_attributes=get_user_attributes(api_context.config.wato_user_attrs),
        user_connections=api_context.config.user_connections,
        pending_changes=make_pending_changes(api_context),
        use_git=api_context.config.wato_use_git,
        acting_user=api_context.user,
        pprint_value=api_context.config.wato_pprint_config,
        user_permissions=UserPermissions.from_config(api_context.config, all_permissions()),
        customer_site_handover=user_features_registry.features().customer_site_handover(
            api_context.config.sites, api_context.config.debug
        ),
        new_owners={entry.username: entry.new_owner for entry in body.users if entry.new_owner},
    )
    roles_to_check = roles_to_check_for_instance_permissions(
        result.handed_over, api_context.config.roles, all_permissions(), element_kinds()
    )
    return DeletedUsersModel(
        deleted=list(result.deleted),
        handed_over=[
            HandedOverElementModel.from_internal(item, roles_to_check)
            for item in result.handed_over
        ],
        used_in_notification_rule=list(result.used_in_notification_rule),
        orphaned=[OrphanedElementModel.from_internal(item) for item in result.orphaned],
    )


ENDPOINT_BULK_DELETE_USERS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=domain_type_action_href("user_config", "bulk-delete"),
        link_relation="cmk/bulk_delete",
        method="post",
    ),
    permissions=EndpointPermissions(required=RW_PERMISSIONS),
    doc=EndpointDoc(family=USER_CONFIG_FAMILY.name),
    versions={APIVersion.INTERNAL: EndpointHandler(handler=bulk_delete_users)},
)
