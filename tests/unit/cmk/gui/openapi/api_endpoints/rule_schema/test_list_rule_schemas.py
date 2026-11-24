#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from tests.testlib.unit.rest_api_client import ClientRegistry

FORM_SPEC_RULESET = "checkgroup_parameters:azure_v2_databases_cpu"
LEGACY_RULESET = "active_checks:icmp"
EXECUTABLES_RULESET = "datasource_programs"


def _entry(entries: list[dict[str, object]], name: str) -> dict[str, object]:
    return next(entry for entry in entries if entry["ruleset_name"] == name)


def test_a_ruleset_is_listed_with_its_kind_and_english_title(clients: ClientRegistry) -> None:
    entries = clients.RuleSchema.list().json["value"]

    entry = _entry(entries, FORM_SPEC_RULESET)
    assert entry["kind"] == "service_parameters"
    assert entry["display_name_en"]
    assert entry["has_spec"] is True


def test_a_ruleset_without_form_spec_is_listed_as_such(clients: ClientRegistry) -> None:
    entries = clients.RuleSchema.list().json["value"]

    entry = _entry(entries, LEGACY_RULESET)
    assert entry["kind"] == "active_checks"
    assert entry["has_spec"] is False


def test_the_kind_filter_lists_only_rulesets_of_those_kinds(clients: ClientRegistry) -> None:
    entries = clients.RuleSchema.list(kind=["active_checks", "discovery"]).json["value"]

    assert {entry["kind"] for entry in entries} <= {"active_checks", "discovery"}
    assert LEGACY_RULESET in {entry["ruleset_name"] for entry in entries}


def test_an_english_user_gets_no_translated_titles(clients: ClientRegistry) -> None:
    entries = clients.RuleSchema.list().json["value"]

    assert not any("display_name" in entry for entry in entries)


def test_a_user_with_another_language_gets_the_titles_in_it_too(
    clients: ClientRegistry,
) -> None:
    clients.User.create(
        username="german",
        fullname="German",
        auth_option={"auth_type": "password", "password": "german-password"},
        roles=["admin"],
        language="de",
    )
    clients.RuleSchema.set_credentials("german", "german-password")

    entries = clients.RuleSchema.list().json["value"]

    assert all("display_name" in entry and "display_name_en" in entry for entry in entries)


def test_rulesets_the_user_may_not_edit_are_not_listed(clients: ClientRegistry) -> None:
    clients.User.create(
        username="no_executables",
        fullname="No executables",
        auth_option={"auth_type": "password", "password": "no-executables-password"},
        roles=["user"],
    )
    clients.RuleSchema.set_credentials("no_executables", "no-executables-password")

    entries = clients.RuleSchema.list().json["value"]

    assert EXECUTABLES_RULESET not in {entry["ruleset_name"] for entry in entries}
    assert FORM_SPEC_RULESET in {entry["ruleset_name"] for entry in entries}
