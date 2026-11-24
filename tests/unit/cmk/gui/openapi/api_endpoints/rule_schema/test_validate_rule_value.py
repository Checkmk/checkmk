#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from tests.testlib.unit.rest_api_client import ClientRegistry

FORM_SPEC_RULESET = "checkgroup_parameters:azure_v2_databases_cpu"
LEGACY_RULESET = "active_checks:icmp"


@pytest.mark.parametrize("ruleset_name", [FORM_SPEC_RULESET, LEGACY_RULESET])
def test_the_value_raw_of_a_new_rule_is_valid(clients: ClientRegistry, ruleset_name: str) -> None:
    value_raw = clients.RuleSchema.get(ruleset_name).json["extensions"]["value_raw"]

    verdict = clients.RuleSchema.validate(ruleset_name, value_raw).json

    assert verdict == {"valid": True, "problems": []}


def test_a_value_the_rules_endpoints_reject_is_invalid_with_the_reason(
    clients: ClientRegistry,
) -> None:
    verdict = clients.RuleSchema.validate(FORM_SPEC_RULESET, "{'cpu_percent': 'x'}").json

    assert verdict["valid"] is False
    assert verdict["problems"][0]["title"]


@pytest.mark.parametrize(
    "value_raw",
    [
        pytest.param("{'cpu_percent':", id="syntax-error"),
        pytest.param("{[1]: 2}", id="unhashable-key"),
    ],
)
def test_a_value_raw_that_is_no_python_literal_is_invalid(
    clients: ClientRegistry, value_raw: str
) -> None:
    verdict = clients.RuleSchema.validate(FORM_SPEC_RULESET, value_raw).json

    assert verdict["problems"][0]["title"] == "value_raw is not a Python literal"
