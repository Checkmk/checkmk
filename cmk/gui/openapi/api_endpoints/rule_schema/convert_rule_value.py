#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

from cmk.gui.openapi.framework import (
    ApiContext,
    APIVersion,
    EndpointBehavior,
    EndpointDoc,
    EndpointHandler,
    EndpointMetadata,
    EndpointPermissions,
    VersionedEndpoint,
)
from cmk.gui.openapi.restful_objects.constructors import object_action_href
from cmk.gui.openapi.utils import ProblemException

from ._catalog import editable_rulespec, language
from ._family import RULE_SCHEMA_FAMILY
from ._permissions import FORM_PERMISSIONS
from ._value import value_raw_of_form_value
from .models import ConvertedRuleValueModel, ConvertRuleValueModel, RuleValueConversion422
from .show_rule_schema import RulesetName


def convert_rule_value_unstable(
    api_context: ApiContext, ruleset_name: RulesetName, body: ConvertRuleValueModel
) -> ConvertedRuleValueModel:
    """Turn a value entered in the ruleset's form into value_raw

    Validates the value like the GUI's rule editor does; nothing is created or changed.
    The resulting `value_raw` can be sent to the rules endpoints.
    """
    api_context.user.need_permission("wato.rulesets")
    rulespec = editable_rulespec(ruleset_name)
    if not rulespec.has_form_spec:
        raise ProblemException(
            status=HTTPStatus.BAD_REQUEST,
            title="No form for this ruleset",
            detail=(
                f"The ruleset {ruleset_name!r} is not defined with a form spec. "
                "Send its value_raw to the validate action instead."
            ),
        )
    with language(api_context.user.language, api_context.config.user_localizations):
        value_raw = value_raw_of_form_value(rulespec, body.value)
    return ConvertedRuleValueModel(value_raw=value_raw)


ENDPOINT_CONVERT_RULE_VALUE = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=object_action_href("rule_schema", "{ruleset_name}", "convert"),
        link_relation="cmk/convert",
        method="post",
    ),
    permissions=EndpointPermissions(required=FORM_PERMISSIONS),
    doc=EndpointDoc(family=RULE_SCHEMA_FAMILY.name),
    behavior=EndpointBehavior(skip_locking=True, update_config_generation=False),
    versions={
        APIVersion.UNSTABLE: EndpointHandler(
            handler=convert_rule_value_unstable,
            error_schemas={HTTPStatus.UNPROCESSABLE_ENTITY: RuleValueConversion422},
        )
    },
)
