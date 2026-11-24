#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

from tests.testlib.unit.rest_api_client import ClientRegistry

FORM_SPEC_RULESET = "checkgroup_parameters:azure_v2_databases_cpu"
LEGACY_RULESET = "active_checks:icmp"


def test_the_value_of_a_new_rule_converts_to_its_value_raw(clients: ClientRegistry) -> None:
    schema = clients.RuleSchema.get(FORM_SPEC_RULESET).json["extensions"]

    converted = clients.RuleSchema.convert(FORM_SPEC_RULESET, schema["value"]).json

    assert converted["value_raw"] == schema["value_raw"]


def test_a_value_the_form_rejects_is_reported_per_field(clients: ClientRegistry) -> None:
    response = clients.RuleSchema.convert(
        FORM_SPEC_RULESET, {"cpu_percent": "not levels"}, expect_ok=False
    )

    response.assert_status_code(HTTPStatus.UNPROCESSABLE_ENTITY)
    assert response.json["ext"]["validation_errors"]


def test_a_ruleset_without_form_spec_cannot_convert(clients: ClientRegistry) -> None:
    response = clients.RuleSchema.convert(LEGACY_RULESET, {}, expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)
