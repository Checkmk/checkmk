#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""A rule's value: in the form the GUI edits it, and as the rules endpoints take it.

The rules endpoints take ``value_raw``, the Python literal of the value as it is
stored. A ruleset defined with a form spec is edited in the GUI through the
form spec's frontend representation; the visitor converts between the two and
validates, exactly as for the rule editor (and the global settings endpoints).
"""

import ast
import dataclasses
from dataclasses import asdict
from http import HTTPStatus

from cmk.gui.form_specs import DEFAULT_VALUE, get_visitor, RawFrontendData, VisitorOptions
from cmk.gui.openapi.api_endpoints.models.form_spec import FormSpecValidationErrorsModel
from cmk.gui.openapi.api_endpoints.rule._utils import validate_value
from cmk.gui.openapi.utils import EXT, ProblemException
from cmk.gui.watolib.rulespecs import Rulespec


@dataclasses.dataclass(frozen=True)
class FormRepresentation:
    spec: dict[str, object]
    value: object


def form_representation(rulespec: Rulespec) -> FormRepresentation | None:
    """The form the GUI renders for a new rule, and its value; None without a form spec."""
    if not rulespec.has_form_spec:
        return None
    visitor = get_visitor(
        rulespec.form_spec, VisitorOptions(migrate_values=True, mask_values=False)
    )
    component, value = visitor.to_vue(DEFAULT_VALUE)
    return FormRepresentation(spec=asdict(component), value=value)


def default_value_raw(rulespec: Rulespec, form: FormRepresentation | None) -> str | None:
    """The value of a new rule as the rules endpoints take it, if the ruleset has one.

    None where the new rule's value is not complete yet: the form of a new rule may
    leave fields for the user to fill in (e.g. a number shown only as an input hint).
    """
    if form is not None:
        visitor = get_visitor(
            rulespec.form_spec, VisitorOptions(migrate_values=False, mask_values=False)
        )
        if visitor.validate(RawFrontendData(form.value)):
            return None
        return repr(visitor.to_disk(RawFrontendData(form.value)))
    if rulespec.has_valuespec:
        return repr(rulespec.valuespec.default_value())
    return None


def value_raw_of_form_value(rulespec: Rulespec, value: object) -> str:
    """Validate a value given in the form's representation and return its ``value_raw``."""
    visitor = get_visitor(
        rulespec.form_spec, VisitorOptions(migrate_values=False, mask_values=False)
    )
    if problems := visitor.validate(RawFrontendData(value)):
        raise ProblemException(
            status=HTTPStatus.UNPROCESSABLE_ENTITY,
            title="Validation error",
            detail="The value does not match the form of this ruleset.",
            ext=EXT(asdict(FormSpecValidationErrorsModel.from_messages(problems))),
        )
    return repr(visitor.to_disk(RawFrontendData(value)))


@dataclasses.dataclass(frozen=True)
class Problem:
    title: str
    detail: str


def problems_of_value_raw(rulespec: Rulespec, value_raw: str) -> list[Problem]:
    """What the rules endpoints would reject in this value; empty if they accept it.

    The same check ``POST /domain-types/rule/collections/all`` runs on a rule's value -
    the folder, conditions and permissions of a real rule are not part of it.
    """
    try:
        value = ast.literal_eval(value_raw)
    except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError) as exc:
        return [Problem(title="value_raw is not a Python literal", detail=str(exc))]
    try:
        validate_value(rulespec, value)
    except ProblemException as exc:
        return [Problem(title=exc.description, detail=exc.detail)]
    return []
