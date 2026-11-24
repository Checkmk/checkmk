#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from typing import Annotated

from cmk.gui.openapi.framework import (
    ApiContext,
    APIVersion,
    EndpointDoc,
    EndpointHandler,
    EndpointMetadata,
    EndpointPermissions,
    QueryParam,
    VersionedEndpoint,
)
from cmk.gui.openapi.framework.endpoint_link import link_to_endpoint
from cmk.gui.openapi.framework.model import ApiOmitted
from cmk.gui.openapi.restful_objects.constructors import collection_href

from ._catalog import named, ruleset_kind, rulespecs
from ._family import RULE_SCHEMA_FAMILY
from ._permissions import PERMISSIONS
from .models import KIND_DESCRIPTION, RuleSchemaCollectionModel, RuleSchemaListEntryModel


def list_rule_schemas_unstable(
    api_context: ApiContext,
    kind: Annotated[
        list[str] | ApiOmitted,
        QueryParam(
            description=f"Only rulesets of these kinds; repeat for several. {KIND_DESCRIPTION}",
            example="service_parameters",
            is_list=True,
        ),
    ] = ApiOmitted(),
    include_deprecated: Annotated[
        bool,
        QueryParam(description="Also list deprecated rulesets.", example="false"),
    ] = False,
) -> RuleSchemaCollectionModel:
    """List rulesets"""
    api_context.user.need_permission("wato.rulesets")
    kinds = None if isinstance(kind, ApiOmitted) or not kind else frozenset(kind)
    entries = named(
        rulespecs(include_deprecated=include_deprecated, kinds=kinds),
        api_context.user.language,
        api_context.config.user_localizations,
    )
    entries.sort(key=lambda entry: (entry.rulespec.group_name, entry.english.title.lower()))
    return RuleSchemaCollectionModel(
        id="all",
        domainType="rule_schema",
        value=[
            RuleSchemaListEntryModel(
                ruleset_name=entry.rulespec.name,
                kind=ruleset_kind(entry.rulespec.name),
                display_name_en=entry.english.title,
                display_name=ApiOmitted() if entry.local is None else entry.local.title,
                group=entry.rulespec.group_name,
                group_display_name_en=entry.english.group_title,
                group_display_name=(
                    ApiOmitted() if entry.local is None else entry.local.group_title
                ),
                match_type=entry.rulespec.match_type,
                item_type=entry.rulespec.item_type,
                is_deprecated=entry.rulespec.is_deprecated,
                has_spec=entry.rulespec.has_form_spec,
            )
            for entry in entries
        ],
        links=[
            link_to_endpoint(
                family=RULE_SCHEMA_FAMILY.name,
                link_relation=".../collection",
                version=api_context.version,
                host_url=api_context.host_url,
                as_relation="self",
            )
        ],
    )


ENDPOINT_LIST_RULE_SCHEMAS = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=collection_href("rule_schema"),
        link_relation=".../collection",
        method="get",
    ),
    permissions=EndpointPermissions(required=PERMISSIONS),
    doc=EndpointDoc(family=RULE_SCHEMA_FAMILY.name),
    versions={APIVersion.UNSTABLE: EndpointHandler(handler=list_rule_schemas_unstable)},
)
