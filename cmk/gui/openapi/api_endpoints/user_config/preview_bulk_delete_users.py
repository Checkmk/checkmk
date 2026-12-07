#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from http import HTTPStatus

from cmk.gui import userdb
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
from cmk.gui.openapi.utils import ProblemException
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib.user_element_handover import (
    element_kinds,
    preview_handovers,
    published_elements_of,
    roles_to_check_for_instance_permissions,
    UnreadableElementFileError,
)
from cmk.gui.watolib.users import check_new_owners, refuse_own_account, user_features_registry

from ._utils import PERMISSIONS
from .models.request_models import BulkDeleteUsersModel
from .models.response_models import HandedOverElementModel, PlannedHandoversModel


def preview_bulk_delete_users(
    api_context: ApiContext, body: BulkDeleteUsersModel
) -> PlannedHandoversModel:
    """Show how the published elements on this site would be handed over to new owners"""
    api_context.user.need_permission("wato.users")
    refuse_own_account(api_context.user.id, [entry.username for entry in body.users])
    new_owners = {entry.username: entry.new_owner for entry in body.users if entry.new_owner}
    user_permissions = UserPermissions.from_config(api_context.config, all_permissions())
    check_new_owners(
        [entry.username for entry in body.users],
        new_owners,
        userdb.load_users(),
        user_permissions,
        user_features_registry.features().customer_site_handover(
            api_context.config.sites, api_context.config.debug
        ),
        {user_id: published_elements_of(user_id) for user_id in new_owners},
    )
    try:
        handed_over = preview_handovers(new_owners, user_permissions)
    except UnreadableElementFileError as e:
        raise ProblemException(
            status=HTTPStatus.BAD_REQUEST, title="Cannot hand over elements", detail=str(e)
        ) from e
    roles_to_check = roles_to_check_for_instance_permissions(
        handed_over, api_context.config.roles, all_permissions(), element_kinds()
    )
    return PlannedHandoversModel(
        planned=[HandedOverElementModel.from_internal(item, roles_to_check) for item in handed_over]
    )


ENDPOINT_PREVIEW_BULK_DELETE_USERS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=domain_type_action_href("user_config", "preview-bulk-delete"),
        link_relation="cmk/compute",
        method="post",
    ),
    permissions=EndpointPermissions(required=PERMISSIONS),
    doc=EndpointDoc(family=USER_CONFIG_FAMILY.name),
    versions={APIVersion.INTERNAL: EndpointHandler(handler=preview_bulk_delete_users)},
)
