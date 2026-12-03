#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from http import HTTPStatus
from typing import Annotated

from cmk.ccc.exceptions import MKGeneralException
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
from cmk.gui.openapi.framework.model import ApiOmitted
from cmk.gui.openapi.framework.model.response import ApiResponse
from cmk.gui.openapi.restful_objects.constructors import object_href
from cmk.gui.openapi.utils import ProblemException, RestAPIRequestGeneralException
from cmk.gui.type_defs import VisualPublic
from cmk.maps.gui._images import prune_backgrounds, rotate_background
from cmk.maps.gui._pages import _authorized_public
from cmk.maps.gui.pagetype import MapPage
from cmk.maps.gui.store import get_own_map, save_map
from cmk.maps.rest_api.endpoint_family import MAPS_FAMILY
from cmk.maps.rest_api.models.request_models import MapRequest
from cmk.maps.rest_api.models.response_models import MapObject
from cmk.maps.rest_api.utils import (
    adopt_map_background,
    count_host_services_by_default,
    map_etag,
    permitted_map_or_404,
    public_request_from_visibility,
    RW_PERMISSIONS,
    serialize_map,
    spec_from_map,
    validate_map_size,
    validate_object_filters,
    validate_object_ids,
    validate_pinned_grids,
    validate_visibility,
)


def update_map_v1(
    api_context: ApiContext,
    name: Annotated[
        str,
        PathParam(description="The unique name of the map.", example="datacenter-muc"),
    ],
    body: MapRequest,
) -> ApiResponse[MapObject]:
    """Update a map"""
    user.need_permission("maps.use")
    # The map to write is identified by the path; a body naming a different map
    # would otherwise be stored under the path key with a mismatched ``name`` in
    # its payload (and get GUI-signed under that mismatched name).
    if body.config.name != name:
        raise RestAPIRequestGeneralException(
            status=HTTPStatus.BAD_REQUEST,
            title="Map name mismatch",
            detail=f"The body's config.name {body.config.name!r} must match the path name {name!r}.",
        )
    validate_object_ids(body.config)
    validate_pinned_grids(body.config)
    # ``user.ident`` narrows to a guaranteed UserId and raises (not stripped
    # under ``python -O``) if the request is somehow unauthenticated.
    user_id = user.ident
    user_permissions = api_context.config.user_permissions()
    # Resolve the instance the user sees (an own map shadows a built-in / foreign
    # one of the same name), then apply the pagetype permission model: a foreign
    # map is edited in place (needs "edit foreign maps"); an own map or a built-in
    # is written under the session user, so customizing a built-in transparently
    # creates an own override.
    page = permitted_map_or_404(name, user_permissions)
    owner = page.config.owner
    if owner and str(owner) != str(user_id):
        if not page.may_edit():
            raise RestAPIRequestGeneralException(
                status=HTTPStatus.FORBIDDEN,
                title=f"You are not allowed to edit the map {name!r}",
                detail="Editing a foreign map requires the 'edit foreign maps' permission.",
            )
        target_owner = owner
    else:
        if not user.may("general.edit_map"):
            raise RestAPIRequestGeneralException(
                status=HTTPStatus.FORBIDDEN,
                title=f"You are not allowed to edit the map {name!r}",
                detail="Creating or customizing maps requires the edit permission.",
            )
        target_owner = user_id
    spec = spec_from_map(body.config)
    count_host_services_by_default(spec)
    validate_map_size(spec)
    validate_object_filters(spec, page.config.map_spec)

    # Preserve the stored visibility of the written instance when the request
    # omits it (routine autosaves), so an edit never silently resets sharing;
    # a brand-new own override defaults to private.
    existing_own = get_own_map(target_owner, name)
    if not isinstance(body.visibility, ApiOmitted):
        validate_visibility(body.visibility)
        public = _authorized_public(
            public_request_from_visibility(body.visibility), user_permissions
        )
    elif existing_own is not None and existing_own.config.public is not None:
        public = existing_own.config.public
    else:
        public = False
    # Kept the same way; a new own override stays out of the Monitor menu where
    # the instance it overrides is, so customizing a built-in does not add it.
    hidden = (
        (existing_own or page).config.hidden
        if isinstance(body.visibility, ApiOmitted)
        else body.visibility.hide_in_monitor_menu
    )

    previous_background: object = None

    def verify(stored: MapPage | None) -> None:
        nonlocal previous_background
        # Against what is stored now; with no own copy yet, the built-in it customizes.
        current = stored or page
        if api_context.etag.enabled:
            api_context.etag.verify(map_etag(current))
        previous_background = current.config.map_spec.get("background_image")
        adopt_map_background(
            spec, str(target_owner), name, current.config.map_spec, user_permissions
        )
        # Whoever no longer sees the map loses its background URL along with it.
        if (
            stored is not None
            and _narrows(stored.config.public, public)
            and isinstance(ref := spec.get("background_image"), str)
            and ref
        ):
            spec["background_image"] = rotate_background(str(target_owner), name, ref)

    def saved(stored: MapPage) -> None:
        # A file uploaded for a save still to come stays while the background is unchanged.
        if (ref := stored.config.map_spec.get("background_image")) != previous_background:
            prune_backgrounds(str(target_owner), name, ref)

    try:
        save_map(target_owner, name, spec, public, hidden, verify=verify, saved=saved)
    except MKGeneralException as exc:
        # A failed store write (disk full, unwritable profile) would otherwise
        # surface as an uncaught 500 with a crash report; answer a clean error.
        raise ProblemException(
            status=HTTPStatus.INTERNAL_SERVER_ERROR,
            title="The map could not be stored",
            detail=str(exc),
        ) from exc
    updated = get_own_map(target_owner, name)
    assert updated is not None
    return ApiResponse(
        status_code=HTTPStatus.OK,
        body=serialize_map(
            updated,
            user_permissions,
            can_edit=updated.may_edit(),
            can_delete=updated.may_delete(),
        ),
        etag=map_etag(updated),
    )


def _narrows(old: VisualPublic | None, new: VisualPublic) -> bool:
    """Whether someone the map was shown to under ``old`` no longer sees it."""
    if not old or new is True:
        return False
    if not isinstance(old, tuple) or not isinstance(new, tuple):
        return True
    (old_kind, old_ids), (new_kind, new_ids) = old, new
    return old_kind != new_kind or not set(new_ids) >= set(old_ids)


ENDPOINT_UPDATE_MAP = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=object_href("map", "{name}"),
        link_relation=".../update",
        method="put",
    ),
    behavior=EndpointBehavior(etag="both"),
    permissions=EndpointPermissions(required=RW_PERMISSIONS),
    doc=EndpointDoc(family=MAPS_FAMILY.name),
    versions={APIVersion.UNSTABLE: EndpointHandler(handler=update_map_v1)},
)
