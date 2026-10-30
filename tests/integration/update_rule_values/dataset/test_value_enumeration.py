#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The value enumeration covers every structural alternative of a form, once."""

from typing import override

import pytest

from cmk.gui import valuespec
from cmk.gui.form_specs.registration import register_form_specs
from cmk.rulesets.v1 import Help, Title
from cmk.rulesets.v1.form_specs import (
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DefaultValue,
    DictElement,
    Dictionary,
    FixedValue,
    Integer,
    List,
    String,
    validators,
)
from tests.integration.update_rule_values.dataset.value_enumeration import (
    enumerate_values,
    MACRO,
    Report,
)


@pytest.fixture(scope="module", name="visitors")
def _visitors() -> None:
    register_form_specs()


def _form() -> Dictionary:
    return Dictionary(
        elements={
            "count": DictElement(
                parameter_form=Integer(prefill=DefaultValue(3)),
                required=True,
            ),
            "mode": DictElement(
                parameter_form=CascadingSingleChoice(
                    elements=[
                        CascadingSingleChoiceElement(
                            name="off", title=Title("Off"), parameter_form=FixedValue(value=None)
                        ),
                        CascadingSingleChoiceElement(
                            name="on",
                            title=Title("On"),
                            parameter_form=List(element_template=String(prefill=DefaultValue("x"))),
                        ),
                    ],
                    prefill=DefaultValue("off"),
                ),
            ),
        }
    )


@pytest.mark.usefixtures("visitors")
def test_one_value_per_structural_alternative_sorted_by_repr() -> None:
    assert enumerate_values(_form()) == [
        {"count": 3, "mode": ("off", None)},
        {"count": 3, "mode": ("on", ["x", "x"])},
        {"count": 3, "mode": ("on", ["x"])},
        {"count": 3, "mode": ("on", [])},
        {"count": 3},
    ]


def _cascading_form() -> CascadingSingleChoice:
    def limits() -> List[int]:
        return List(element_template=Integer(prefill=DefaultValue(1)))

    return CascadingSingleChoice(
        elements=[
            CascadingSingleChoiceElement(name="a", title=Title("A"), parameter_form=limits()),
            CascadingSingleChoiceElement(name="b", title=Title("B"), parameter_form=limits()),
            CascadingSingleChoiceElement(
                name="c",
                title=Title("C"),
                parameter_form=List(element_template=String(prefill=DefaultValue("x"))),
            ),
        ],
        prefill=DefaultValue("a"),
    )


@pytest.mark.usefixtures("visitors")
def test_cascading_choice_pairs_a_branch_shape_with_one_choice_only() -> None:
    """Every choice once; a branch yielding the same values as an earlier
    choice's (a form built in a loop over instance types, say) is not walked
    again under the later choice"""
    pairs = [v for v in enumerate_values(_cascading_form()) if isinstance(v, tuple)]
    by_name = {name: [v for n, v in pairs if n == name] for name in ("a", "b", "c")}
    assert by_name["b"] == [[]]
    assert sorted(by_name["a"], key=repr) == [[1, 1], [1], []]
    assert sorted(by_name["c"], key=repr) == [["x", "x"], ["x"], []]


@pytest.mark.usefixtures("visitors")
def test_legacy_cascading_dropdown_pairs_a_branch_shape_with_one_choice_only() -> None:
    def limits() -> valuespec.ListOf[int]:
        return valuespec.ListOf(valuespec=valuespec.Integer(default_value=1))

    dropdown = valuespec.CascadingDropdown(
        choices=[("a", "A", limits()), ("b", "B", limits()), ("c", "C", None)]
    )
    values = enumerate_values(dropdown)
    assert [v for v in values if isinstance(v, tuple) and v[0] == "b"] == [("b", [])]
    assert len([v for v in values if isinstance(v, tuple) and v[0] == "a"]) == 3
    assert "c" in values


@pytest.mark.usefixtures("visitors")
def test_required_element_without_a_valid_value_is_reported() -> None:
    report = Report()
    with report.scope("the form"):
        values = enumerate_values(
            Dictionary(
                elements={
                    "choice": DictElement(
                        parameter_form=CascadingSingleChoice(elements=[]), required=True
                    )
                }
            ),
            report,
        )
    assert values == []
    assert report.uncovered == {
        "the form": ["required element 'choice' (CascadingSingleChoice) has no valid value"]
    }


def test_legacy_list_of_strings_has_no_blank_entry() -> None:
    """The form drops blank entries before saving, so none is enumerated"""
    assert enumerate_values(valuespec.ListOfStrings(valuespec=valuespec.TextInput())) == [
        ["example"],
        [],
    ]


@pytest.mark.usefixtures("visitors")
def test_leaf_variants_keep_every_accepted_shape_after_the_representative() -> None:
    values = enumerate_values(
        String(custom_validate=[validators.LengthInRange(min_value=1, max_value=20)]),
        leaf_variants=True,
    )
    assert "example" in values and MACRO in values and "  padded  " in values
    assert "" not in values and "x" * 1000 not in values, "the validator still decides"


@pytest.mark.usefixtures("visitors")
def test_leaf_variants_are_off_by_default() -> None:
    assert enumerate_values(String()) == ["example"]


def test_leaf_variants_give_levels_an_equal_and_a_reversed_pair() -> None:
    values = enumerate_values(
        valuespec.Tuple(elements=[valuespec.Integer(), valuespec.Integer()]), leaf_variants=True
    )
    assert (0, 0) in values, "equal pair: the defaults stay the representatives"
    assert (2**31, 0) in values and (0, 2**31) in values, "a variant on either side"
    assert (2**31, 2**31) not in values, "one leaf at a time"


@pytest.mark.usefixtures("visitors")
def test_field_promising_macros_that_refuses_one_is_reported() -> None:
    report = Report()
    with report.scope("the ruleset"):
        enumerate_values(
            String(
                title=Title("Host name"),
                help_text=Help("Macros like $HOSTADDRESS$ are replaced."),
                custom_validate=[validators.MatchRegex(regex=r"^[a-z.]+$")],
            ),
            report,
            leaf_variants=True,
        )
        enumerate_values(
            String(
                title=Title("URL"),
                help_text=Help("You may use macros."),
                custom_validate=[validators.Url(protocols=[validators.UrlProtocol.HTTPS])],
            ),
            report,
            leaf_variants=True,
        )
        enumerate_values(String(title=Title("Macro free"), help_text=Help("Any text.")), report)
    assert report.as_literal()["macro_fields_without_macro"] == {"the ruleset": ["Host name"]}


class _CheckTypes(valuespec.ElementSelection):
    @override
    def get_elements(self) -> dict[str, str]:
        return {"zeta_check": "Zeta", "alpha_check": "Alpha"}


def test_every_element_of_an_element_selection_in_a_fixed_order() -> None:
    """Its default is the first element in load order, which must not decide alone"""
    assert enumerate_values(_CheckTypes()) == ["alpha_check", "zeta_check"]
