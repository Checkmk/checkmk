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
    PathParam,
    VersionedEndpoint,
)
from cmk.gui.openapi.framework.endpoint_link import link_to_endpoint
from cmk.gui.openapi.framework.model import ApiOmitted
from cmk.gui.openapi.restful_objects.constructors import object_href
from cmk.web.utils.escaping import strip_tags

from ._catalog import editable_rulespec, language, named, ruleset_kind
from ._family import RULE_SCHEMA_FAMILY
from ._permissions import FORM_PERMISSIONS
from ._value import default_value_raw, form_representation
from .models import RuleSchemaExtensionsModel, RuleSchemaObjectModel, RULESET_NAME_DESCRIPTION

RulesetName = Annotated[
    str,
    PathParam(description=RULESET_NAME_DESCRIPTION, example="checkgroup_parameters:filesystem"),
]


def show_rule_schema_unstable(
    api_context: ApiContext, ruleset_name: RulesetName
) -> RuleSchemaObjectModel:
    """Show the schema of a ruleset's value"""
    api_context.user.need_permission("wato.rulesets")
    rulespec = editable_rulespec(ruleset_name)
    lang = api_context.user.language
    localizations = api_context.config.user_localizations
    (entry,) = named([rulespec], lang, localizations)
    with language(lang, localizations):
        form = form_representation(rulespec)
        help_text = rulespec.help
    return RuleSchemaObjectModel(
        domainType="rule_schema",
        id=rulespec.name,
        title=entry.english.title,
        extensions=RuleSchemaExtensionsModel(
            ruleset_name=rulespec.name,
            kind=ruleset_kind(rulespec.name),
            display_name_en=entry.english.title,
            display_name=ApiOmitted() if entry.local is None else entry.local.title,
            help=None if help_text is None else strip_tags(str(help_text)),
            match_type=rulespec.match_type,
            item_type=rulespec.item_type,
            spec=ApiOmitted() if form is None else form.spec,
            value=ApiOmitted() if form is None else form.value,
            value_raw=default_value_raw(rulespec, form),
        ),
        links=[
            link_to_endpoint(
                family=RULE_SCHEMA_FAMILY.name,
                link_relation="cmk/show",
                version=api_context.version,
                host_url=api_context.host_url,
                parameters={"ruleset_name": rulespec.name},
                as_relation="self",
            )
        ],
    )


ENDPOINT_SHOW_RULE_SCHEMA = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=object_href("rule_schema", "{ruleset_name}"),
        link_relation="cmk/show",
        method="get",
    ),
    permissions=EndpointPermissions(required=FORM_PERMISSIONS),
    doc=EndpointDoc(family=RULE_SCHEMA_FAMILY.name),
    versions={APIVersion.UNSTABLE: EndpointHandler(handler=show_rule_schema_unstable)},
)
