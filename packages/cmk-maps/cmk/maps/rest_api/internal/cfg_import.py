#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Import a legacy NagVis ``.cfg`` into a Maps map.

Parsing only: the answer is a draft the editor shows, which the operator then
saves through the Maps REST API like any other map. The parser lives in
:mod:`cmk.maps.gui._cfg_import`; the file rides base64-encoded in the body (see
``_base64_decoder``).
"""

from pathlib import Path

from cmk.gui.i18n import _
from cmk.gui.logged_in import user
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
from cmk.maps.gui._cfg_import import parse_cfg_upload
from cmk.maps.gui._image_security import ICON_SUFFIXES, is_valid_image_name, safe_image_stem
from cmk.maps.gui.nagvis_maps import read_nagvis_config
from cmk.maps.rest_api.internal.endpoint_family import MAPS_INTERNAL_FAMILY
from cmk.maps.rest_api.internal.models.request_models import MapsCfgImportRequest
from cmk.maps.rest_api.internal.models.response_models import MapsCfgImportResponse
from cmk.maps.rest_api.utils import NO_CONFIG_CHANGE
from cmk.maps.shared.map_payload import MapPayload
from cmk.web.utils import permission_verification as permissions


def parse_cfg_v1(api_context: ApiContext, body: MapsCfgImportRequest) -> MapsCfgImportResponse:
    """Parse a legacy NagVis map file into a map draft"""
    user.need_permission("maps.use")
    # Importing produces a map to save, so it needs the pagetype create grant.
    user.need_permission("general.edit_map")
    # A map naming no backend takes NagVis' default, as the migration does.
    nagvis = read_nagvis_config(api_context.config.sites)
    map_config, warnings = parse_cfg_upload(
        body.filename, body.content, nagvis.site, default_backend=nagvis.default_backend
    )
    # An upload is the map file alone; the update migration brings the image along.
    if background := map_config.get("background_image"):
        warnings.append(
            _(
                "The background image %(image)s is not part of the map file. After saving "
                "the map, upload it in the map's settings under Background image."
            )
            % {"image": background}
        )
        del map_config["background_image"]
    warnings.extend(_point_shapes_at_upload_names(map_config))
    return MapsCfgImportResponse(map_config=dict(map_config), warnings=warnings)


def _point_shapes_at_upload_names(map_config: MapPayload) -> list[str]:
    """Point each shape at the name the image library gives its file; returns the warnings."""
    uploads: set[str] = set()
    conversions: dict[str, str] = {}
    for obj in map_config["objects"]:
        # A shape NagVis loads from a URL needs nothing in the library.
        if (
            obj["type"] != "image"
            or not (src := obj.get("image_src"))
            or not is_valid_image_name(src)
        ):
            continue
        if (suffix := Path(src).suffix.lower()) in ICON_SUFFIXES:
            obj["image_src"] = name = safe_image_stem(src) + suffix
            uploads.add(name)
        else:
            obj["image_src"] = conversions[src] = safe_image_stem(src) + ".png"
    warnings = []
    if uploads:
        warnings.append(
            _(
                "The shape(s) %(shapes)s are not part of the map file. Unless the image "
                "library has them already, upload them there under these names."
            )
            % {"shapes": ", ".join(sorted(uploads))}
        )
    if conversions:
        warnings.append(
            _(
                "The shape(s) %(shapes)s are in a format the image library does not take. "
                "Convert them to PNG and upload them there as %(names)s."
            )
            % {
                "shapes": ", ".join(sorted(conversions)),
                "names": ", ".join(conversions[src] for src in sorted(conversions)),
            }
        )
    return warnings


ENDPOINT_PARSE_CFG = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=domain_type_action_href("map", "parse-cfg"),
        link_relation="cmk/parse_maps_cfg",
        method="post",
    ),
    permissions=EndpointPermissions(
        required=permissions.AllPerm(
            [permissions.Perm("maps.use"), permissions.Perm("general.edit_map")]
        )
    ),
    doc=EndpointDoc(family=MAPS_INTERNAL_FAMILY.name),
    behavior=NO_CONFIG_CHANGE,
    versions={APIVersion.INTERNAL: EndpointHandler(handler=parse_cfg_v1)},
)
