#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

from tests.testlib.unit.rest_api_client import ClientRegistry

FORM_SPEC_RULESET = "checkgroup_parameters:azure_v2_databases_cpu"
LEGACY_RULESET = "active_checks:icmp"
EXECUTABLES_RULESET = "datasource_programs"


def test_a_form_spec_ruleset_has_the_form_and_the_value_of_a_new_rule(
    clients: ClientRegistry,
) -> None:
    schema = clients.RuleSchema.get(FORM_SPEC_RULESET).json["extensions"]

    assert schema["spec"]["type"] == "time_specific"
    assert "value" in schema
    assert schema["value_raw"] == "{'cpu_percent': ('fixed', (85.0, 95.0))}"


def test_a_ruleset_without_form_spec_has_no_form_but_a_value_raw(
    clients: ClientRegistry,
) -> None:
    schema = clients.RuleSchema.get(LEGACY_RULESET).json["extensions"]

    assert "spec" not in schema
    assert "value" not in schema
    assert isinstance(schema["value_raw"], str)


def test_an_unknown_ruleset_is_not_found(clients: ClientRegistry) -> None:
    response = clients.RuleSchema.get("no_such_ruleset", expect_ok=False)

    response.assert_status_code(HTTPStatus.NOT_FOUND)


def test_a_ruleset_the_user_may_not_edit_is_forbidden(clients: ClientRegistry) -> None:
    clients.User.create(
        username="no_executables",
        fullname="No executables",
        auth_option={"auth_type": "password", "password": "no-executables-password"},
        roles=["user"],
    )
    clients.RuleSchema.set_credentials("no_executables", "no-executables-password")

    response = clients.RuleSchema.get(EXECUTABLES_RULESET, expect_ok=False)

    response.assert_status_code(HTTPStatus.FORBIDDEN)
