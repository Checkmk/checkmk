#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from typing import Literal

from cmk.gui.openapi.api_endpoints.models.form_spec import FormSpecValidationErrorsModel
from cmk.gui.openapi.framework.model import api_field, api_model, ApiOmitted
from cmk.gui.openapi.framework.model.base_models import (
    DomainObjectCollectionModel,
    DomainObjectModel,
)
from cmk.gui.openapi.framework.model.response import ApiErrorDataclass

RULESET_NAME_DESCRIPTION = "The name of the ruleset, as the rules endpoints take it."
KIND_DESCRIPTION = (
    "What the ruleset is for, from the prefix of its name: `service_parameters`, "
    "`enforced_services`, `discovery`, `special_agents`, `active_checks`, `agent_config`, "
    "`host_monitoring`, `service_monitoring`, `notification_parameters`, `inventory`, "
    "`inventory_exports`, `otel_collector`, or `general` for a name without prefix."
)
_TRANSLATED = "Only present if the user's language is not English: the same, translated."


@api_model
class RuleSchemaListEntryModel:
    ruleset_name: str = api_field(
        description=RULESET_NAME_DESCRIPTION, example="checkgroup_parameters:filesystem"
    )
    kind: str = api_field(description=KIND_DESCRIPTION, example="service_parameters")
    display_name_en: str = api_field(
        description="The ruleset's title in English.",
        example="File systems (used space and growth)",
    )
    display_name: str | ApiOmitted = api_field(
        description=f"The ruleset's title. {_TRANSLATED}",
        example="Dateisysteme (genutzter Platz und Wachstum)",
        default_factory=ApiOmitted,
    )
    group: str = api_field(
        description="The Setup group the ruleset is listed in.", example="monconf/storage"
    )
    group_display_name_en: str = api_field(
        description="The title of the Setup group in English.",
        example="Storage, file systems and files",
    )
    group_display_name: str | ApiOmitted = api_field(
        description=f"The title of the Setup group. {_TRANSLATED}",
        example="Speicher, Dateisysteme und Dateien",
        default_factory=ApiOmitted,
    )
    match_type: str = api_field(
        description="How the values of matching rules combine: first, all, list, dict or varies.",
        example="dict",
    )
    item_type: str | None = api_field(
        description="`service` or `item` if the rules match on a service or item, else null.",
        example="item",
    )
    is_deprecated: bool = api_field(description="Whether the ruleset is deprecated.", example=False)
    has_spec: bool = api_field(
        description=(
            "Whether the ruleset is defined with a form spec. Only those have a `spec` and "
            "can convert a form value; the others can still validate a `value_raw`."
        ),
        example=True,
    )


@api_model
class RuleSchemaCollectionModel(DomainObjectCollectionModel):
    domainType: Literal["rule_schema"] = api_field(description="Domain type of this object.")
    value: list[RuleSchemaListEntryModel] = api_field(description="The rulesets.")


@api_model
class RuleSchemaExtensionsModel:
    ruleset_name: str = api_field(
        description=RULESET_NAME_DESCRIPTION, example="checkgroup_parameters:filesystem"
    )
    kind: str = api_field(description=KIND_DESCRIPTION, example="service_parameters")
    display_name_en: str = api_field(
        description="The ruleset's title in English.",
        example="File systems (used space and growth)",
    )
    display_name: str | ApiOmitted = api_field(
        description=f"The ruleset's title. {_TRANSLATED}",
        example="Dateisysteme (genutzter Platz und Wachstum)",
        default_factory=ApiOmitted,
    )
    help: str | None = api_field(
        description="The ruleset's help text.", example="This ruleset sets the levels for ..."
    )
    match_type: str = api_field(
        description="How the values of matching rules combine: first, all, list, dict or varies.",
        example="dict",
    )
    item_type: str | None = api_field(
        description="`service` or `item` if the rules match on a service or item, else null.",
        example="item",
    )
    spec: object | ApiOmitted = api_field(
        description=(
            "The form the GUI renders and edits a rule's value with. Choices that refer to "
            "configuration objects, e.g. stored passwords, list the ones existing at the time "
            "of the request. Omitted for rulesets not defined with a form spec."
        ),
        example={"type": "dictionary", "title": "File systems"},
        default_factory=ApiOmitted,
    )
    value: object | ApiOmitted = api_field(
        description=(
            "The value of a new rule, in the form the `spec` edits: a starting point for "
            "the convert action. Omitted together with `spec`."
        ),
        example={"levels": {"type": "fixed", "value": [80.0, 90.0]}},
        default_factory=ApiOmitted,
    )
    value_raw: str | None = api_field(
        description=(
            "The value of a new rule as the rules endpoints take it. It may still need "
            "values filled in (e.g. credentials) before the rules endpoints accept it. "
            "Null if the ruleset has no default value."
        ),
        example="{'levels': (80.0, 90.0)}",
    )


@api_model
class RuleSchemaObjectModel(DomainObjectModel):
    domainType: Literal["rule_schema"] = api_field(description="Domain type of this object.")
    extensions: RuleSchemaExtensionsModel = api_field(
        description="The ruleset and the schema of its value."
    )


@api_model
class ConvertRuleValueModel:
    value: object = api_field(
        description="A rule value in the form the ruleset's `spec` edits.",
        example={"levels": {"type": "fixed", "value": [80.0, 90.0]}},
    )


@api_model
class ConvertedRuleValueModel:
    value_raw: str = api_field(
        description="The value as the rules endpoints take it.",
        example="{'levels': (80.0, 90.0)}",
    )


@api_model
class RuleValueConversion422(ApiErrorDataclass):
    status: int = api_field(description="The HTTP status code.", example=422)
    title: str = api_field(description="A summary of the problem.")
    detail: str = api_field(description="Detailed information on what exactly went wrong.")
    ext: FormSpecValidationErrorsModel = api_field(
        description="The validation errors, located in the value."
    )


@api_model
class ValidateRuleValueModel:
    value_raw: str = api_field(
        description="A rule value as the rules endpoints take it: a Python literal.",
        example="{'levels': (80.0, 90.0)}",
    )


@api_model
class RuleValueProblemModel:
    title: str = api_field(
        description="The problem, as the rules endpoints report it.",
        example="Problem in field levels",
    )
    detail: str = api_field(
        description="The details, as the rules endpoints report them.",
        example="The value must be at least 0.",
    )


@api_model
class RuleValueValidationModel:
    valid: bool = api_field(
        description="Whether the rules endpoints accept this value for the ruleset.",
        example=False,
    )
    problems: list[RuleValueProblemModel] = api_field(
        description="Why not. Empty if the value is valid.",
    )
