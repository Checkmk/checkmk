#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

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

from ._catalog import editable_rulespec
from ._family import RULE_SCHEMA_FAMILY
from ._permissions import FORM_PERMISSIONS
from ._value import problems_of_value_raw
from .models import RuleValueProblemModel, RuleValueValidationModel, ValidateRuleValueModel
from .show_rule_schema import RulesetName


def validate_rule_value_unstable(
    api_context: ApiContext, ruleset_name: RulesetName, body: ValidateRuleValueModel
) -> RuleValueValidationModel:
    """Check a value_raw without creating a rule

    Runs the check the rules endpoints run on a rule's value and reports its verdict.
    Nothing is created or changed. The folder, conditions and permissions of a real rule
    are not part of the check.
    """
    api_context.user.need_permission("wato.rulesets")
    problems = problems_of_value_raw(editable_rulespec(ruleset_name), body.value_raw)
    return RuleValueValidationModel(
        valid=not problems,
        problems=[RuleValueProblemModel(title=p.title, detail=p.detail) for p in problems],
    )


ENDPOINT_VALIDATE_RULE_VALUE = VersionedEndpoint(
    metadata=EndpointMetadata(
        path=object_action_href("rule_schema", "{ruleset_name}", "validate"),
        link_relation="cmk/validate",
        method="post",
    ),
    permissions=EndpointPermissions(required=FORM_PERMISSIONS),
    doc=EndpointDoc(family=RULE_SCHEMA_FAMILY.name),
    behavior=EndpointBehavior(skip_locking=True, update_config_generation=False),
    versions={APIVersion.UNSTABLE: EndpointHandler(handler=validate_rule_value_unstable)},
)
