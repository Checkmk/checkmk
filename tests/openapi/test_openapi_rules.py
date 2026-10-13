#!/usr/bin/env python3
# Copyright (C) 2020 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

import ast
import typing
import urllib
from collections.abc import Callable, Iterable
from http import HTTPStatus
from typing import Any

import pytest
from pytest_mock import MockerFixture

from cmk.ccc.site import omd_site
from cmk.ccc.store import load_mk_file, save_mk_file, save_to_mk_file
from cmk.gui.config import active_config
from cmk.gui.exceptions import MKAuthException
from cmk.gui.logged_in import user
from cmk.gui.user_sites import activation_sites
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib import rulesets
from cmk.gui.watolib.audit_log import make_audit_log_change_hook
from cmk.gui.watolib.configuration_bundle_store import BundleId, ConfigBundleStore
from cmk.gui.watolib.configuration_bundles import (
    bundle_rule_edit_sync,
    create_config_bundle,
    CreateBundleEntities,
    SyncBundle,
)
from cmk.gui.watolib.hosts_and_folders import make_folder_tree
from cmk.gui.watolib.pending_changes import (
    index_update_change_hook,
    PendingChanges,
    PendingChangesStore,
)
from cmk.gui.watolib.sidebar_reload import sidebar_reload_change_hook
from cmk.plugins.openapi_test.rulesets.sample import (
    ACTIVE_CHECK_RULESET,
    ACTIVE_CHECK_VALUE_RAW,
    LEVELS_RULESET,
    LEVELS_VALUE_RAW,
    SPECIAL_AGENT_RULESET,
)
from cmk.ruleset_matcher.definition import RuleGroup
from cmk.utils import paths
from cmk.utils.global_ident_type import PROGRAM_ID_QUICK_SETUP
from cmk.utils.password_store import is_ad_hoc_password_id
from tests.testlib.unit.gui.common_fixtures import make_default_config
from tests.testlib.unit.gui.web_test_app import SetConfig
from tests.testlib.unit.rest_api_client import (
    ClientRegistry,
    ExactItem,
    Response,
    RestApiClient,
    RuleClient,
    RuleConditions,
    RuleProperties,
    ServiceIdentity,
)

# Some core ruleset that is always registered, so this does not pull in the check_parameters
# plugins. It serialises as a plain ``periodic_discovery = [...]`` assignment, which the
# on-disk format check in test_openapi_create_rule relies on.
DEFAULT_RULESET = "periodic_discovery"
DEFAULT_VALUE_RAW = """{
    "severity_unmonitored": 1,
    "severity_changed_service_labels": 0,
    "severity_changed_service_params": 0,
    "severity_vanished": 0,
    "severity_new_host_label": 1,
    "check_interval": 120.0,
}"""

DEFAULT_CONDITIONS: RuleConditions = {
    "host_tags": [
        {
            "key": "criticality",
            "operator": "is",
            "value": "prod",
        },
        {
            "key": "networking",
            "operator": "is_not",
            "value": "wan",
        },
    ],
    "host_label_groups": [
        {
            "operator": "and",
            "label_group": [
                {
                    "operator": "and",
                    "label": "os:windows",
                }
            ],
        },
    ],
}


@pytest.fixture(scope="function", name="new_rule")
def new_rule_fixture(clients: ClientRegistry) -> tuple[Response, dict[str, Any]]:
    return _create_rule(
        clients,
        folder="/",
        comment="They made me do it!",
        description="This is my title for this very important rule.",
        documentation_url="http://example.com/",
    )


def _create_rule(
    clients: ClientRegistry,
    folder: str,
    comment: str = "",
    description: str = "",
    documentation_url: str = "",
    disabled: bool = False,
    ruleset: str = DEFAULT_RULESET,
    value_raw: str | None = DEFAULT_VALUE_RAW,
    conditions: RuleConditions | None = None,
    expect_ok: bool = True,
) -> tuple[Response, dict[str, Any]]:
    properties: RuleProperties = {
        "description": description,
        "comment": comment,
        "disabled": disabled,
    }
    if documentation_url:
        properties["documentation_url"] = documentation_url

    if conditions is None:
        conditions = DEFAULT_CONDITIONS

    values = {
        "ruleset": ruleset,
        "folder": folder,
        "properties": properties,
        "value_raw": value_raw,
        "conditions": conditions,
    }
    resp = clients.Rule.create(
        ruleset=ruleset,
        folder=folder,
        properties=properties,
        value_raw=value_raw,
        conditions=conditions,
        expect_ok=expect_ok,
    )
    return resp, values


@pytest.fixture(scope="function", name="test_folders")
def site_with_test_folders(clients: ClientRegistry) -> tuple[str, str]:
    test_folder_name_one = "test_folder_1"
    test_folder_name_two = "test_folder_2"
    clients.Folder.create(
        folder_name=test_folder_name_one,
        title=test_folder_name_one,
        parent="/",
        expect_ok=True,
    )
    clients.Folder.create(
        folder_name=test_folder_name_two,
        title=test_folder_name_two,
        parent="/",
        expect_ok=True,
    )
    return test_folder_name_one, test_folder_name_two


def test_openapi_get_non_existing_rule(clients: ClientRegistry) -> None:
    clients.Rule.get(rule_id="non_existing_rule_id", expect_ok=False).assert_status_code(
        HTTPStatus.NOT_FOUND
    )


def test_openapi_create_rule_regression(clients: ClientRegistry) -> None:
    # Regression guard: a value_raw containing Python tuples must be accepted and parsed.
    value_raw = """{
        "name": "API2I",
        "host": {"address": ("direct", "mimi.ch"), "virthost": "mimi.ch"},
        "mode": ("url", {"uri": "/lala/misite.html", "ssl": "auto", "urlize": True}),
    }"""
    clients.Rule.create(
        ruleset=ACTIVE_CHECK_RULESET,
        value_raw=value_raw,
        conditions={},
        folder="~",
        properties={"disabled": False, "description": "API2I"},
    )


def test_openapi_value_raw_is_unaltered(clients: ClientRegistry) -> None:
    value_raw = LEVELS_VALUE_RAW
    resp = clients.Rule.create(
        ruleset=LEVELS_RULESET,
        value_raw=value_raw,
        conditions={},
        folder="~",
        properties={"disabled": False},
    )
    resp2 = clients.Rule.get(rule_id=resp.json["id"])
    assert value_raw == resp2.json["extensions"]["value_raw"]


@pytest.mark.parametrize(
    "password_id, kept",
    [
        pytest.param("uuid067408f0-d390-4dcc-ae3c-966f278ace7d", True, id="generated ID"),
        pytest.param("admin_secret", False, id="ID of the client's choice"),
    ],
)
def test_openapi_explicit_password_keeps_only_generated_ids(
    clients: ClientRegistry, monkeypatch: pytest.MonkeyPatch, password_id: str, kept: bool
) -> None:
    # Saving a rule with secrets updates the merged password file through the cmk binary
    monkeypatch.setattr(rulesets, "update_merged_password_file", lambda **_: None)
    value = {
        "username": "user",
        "password": ("cmk_postprocessed", "explicit_password", (password_id, "my_secret")),
    }
    resp = clients.Rule.create(
        ruleset=SPECIAL_AGENT_RULESET,
        value_raw=repr(value),
        conditions={},
        folder="~",
        properties={"disabled": False},
    )

    saved = ast.literal_eval(
        clients.Rule.get(rule_id=resp.json["id"]).json["extensions"]["value_raw"]
    )
    saved_id = saved["password"][2][0]
    assert (saved_id == password_id) is kept
    assert is_ad_hoc_password_id(saved_id)


def test_openapi_rules_href_escaped(clients: ClientRegistry) -> None:
    resp = clients.Ruleset.list(used=False)
    ruleset = next(r for r in resp.json["value"] if RuleGroup.SpecialAgents("gcp") == r["id"])
    assert (
        ruleset["links"][0]["href"]
        == "http://localhost/NO_SITE/check_mk/api/1.0/objects/ruleset/special_agents%253Agcp"
    )


def test_ruleset_search_by_name_lists_only_the_matching_rulesets(
    clients: ClientRegistry,
) -> None:
    resp = clients.Ruleset.list(name=f"^{DEFAULT_RULESET}$", used=False)

    assert [r["id"] for r in resp.json["value"]] == [DEFAULT_RULESET]


def test_ruleset_search_for_used_rulesets_omits_the_ruleset_without_rules(
    clients: ClientRegistry,
) -> None:
    resp = clients.Ruleset.list(name=f"^{DEFAULT_RULESET}$", used=True)

    assert resp.json["value"] == []


@pytest.mark.usefixtures("new_rule")
def test_ruleset_search_for_used_rulesets_lists_the_ruleset_with_a_rule(
    clients: ClientRegistry,
) -> None:
    resp = clients.Ruleset.list(name=f"^{DEFAULT_RULESET}$", used=True)

    assert [r["id"] for r in resp.json["value"]] == [DEFAULT_RULESET]


def test_openapi_create_rule_failure(clients: ClientRegistry) -> None:
    resp = clients.Rule.create(
        ruleset="host_groups",
        folder="~",
        properties={
            "description": "This is my title for this very important rule.",
            "comment": "They made me do it!",
            "documentation_url": "http://example.com/",
            "disabled": False,
        },
        value_raw="{}",
        conditions={},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    # Its not really important that this text is in the response, just that this call failed.
    # assert "You have not defined any host group yet" in resp.json["detail"]


def test_openapi_create_rule(
    clients: ClientRegistry,
    new_rule: tuple[Response, dict[str, typing.Any]],
) -> None:
    new_resp, values = new_rule
    resp = clients.Ruleset.get(ruleset_id=values["ruleset"])
    assert resp.json["extensions"]["number_of_rules"] == 1
    # Also fetch the newly created rule and check if it's actually persisted.
    resp2 = clients.Rule.get(new_resp.json["id"])
    ext = resp2.json["extensions"]
    assert ext["ruleset"] == values["ruleset"]
    assert ext["folder"] == values["folder"]
    assert ext["properties"] == values["properties"]
    assert ext["conditions"].items() >= values["conditions"].items()
    # Check that the format on disk is as expected. Bundled rulesets are stored as
    # `<parent>['<name>'] = [...]` so we index through the parent dict; the emitted
    # source self-bootstraps the parent and loads against `default={}`.
    rules_mk = paths.omd_root / "etc/check_mk/conf.d/wato/rules.mk"
    parent, _, subkey = values["ruleset"].partition(":")
    environ = load_mk_file(rules_mk, default={}, lock=False)
    stored = environ[parent][subkey] if subkey else environ[parent]  # type: ignore[index]
    stored_condition = stored[0]["condition"]  # type: ignore[index]
    expected_condition = {
        "host_tags": {"criticality": "prod", "networking": {"$ne": "wan"}},
        "host_label_groups": [("and", [("and", "os:windows")])],
    }
    assert stored_condition == expected_condition


def test_create_rule_with_string_value(clients: ClientRegistry) -> None:
    resp = clients.Rule.create(
        ruleset=RuleGroup.ExtraHostConf("notification_options"),
        folder="/",
        properties={"description": "Test", "disabled": False},
        value_raw="'d,u,r,f,s'",
        conditions={},
    )
    assert resp.json["extensions"]["value_raw"] == "'d,u,r,f,s'"


def test_create_rule_rejects_outdated_form_spec_value(clients: ClientRegistry) -> None:
    # A form spec value in an outdated format is validated without migration
    # (migrate_values=False) and therefore rejected instead of migrated silently (Werk 22104).
    ruleset = "diskstat_inventory"
    resp = clients.Rule.create(
        ruleset=ruleset,
        folder="/",
        properties={"description": "Test", "disabled": False},
        value_raw="{'summary': True}",
        conditions={},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


# A "Periodic service discovery" value using the ancient integer rediscovery mode (0). The
# ruleset would migrate this to a full 'custom' settings dict. The REST API must not persist
# such a migrated value silently (unlike the GUI, the client never sees the migration), so
# it rejects the outdated format instead (Werk 22104).
LEGACY_VALUE_RAW = """{
    'check_interval': 120.0,
    'severity_unmonitored': 1,
    'severity_vanished': 0,
    'severity_changed_service_labels': 0,
    'severity_new_host_label': 1,
    'inventory_rediscovery': {
        'group_time': 900,
        'excluded_time': [],
        'activation': True,
        'mode': 0,
    },
}"""


def test_create_rule_rejects_outdated_legacy_value(clients: ClientRegistry) -> None:
    # A legacy value that only passes validation after migration must be rejected on create,
    # not persisted in migrated form (Werk 22104).
    resp = clients.Rule.create(
        ruleset="periodic_discovery",
        folder="/",
        properties={"description": "legacy mode", "disabled": False},
        value_raw=LEGACY_VALUE_RAW,
        conditions={},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)

    ruleset = clients.Ruleset.get(ruleset_id="periodic_discovery")
    assert ruleset.json["extensions"]["number_of_rules"] == 0


def test_edit_rule_rejects_outdated_legacy_value(clients: ClientRegistry) -> None:
    # Like test_create_rule_rejects_outdated_legacy_value, but for the edit (PUT) code path:
    # editing a rule to a legacy value that only passes validation after migration must be
    # rejected, and must leave the stored value untouched (Werk 22104).
    created = clients.Rule.create(
        ruleset="periodic_discovery",
        folder="/",
        properties={"description": "current value", "disabled": False},
        value_raw=DEFAULT_VALUE_RAW,
        conditions={},
    )

    resp = clients.Rule.edit(
        rule_id=created.json["id"],
        value_raw=LEGACY_VALUE_RAW,
        properties={"description": "legacy mode", "disabled": False},
        conditions={},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)

    # The stored value must be unchanged: still the current-format value, not migrated.
    rules_mk = paths.omd_root / "etc/check_mk/conf.d/wato/rules.mk"
    environ = load_mk_file(rules_mk, default={}, lock=False)
    value = environ["periodic_discovery"][0]["value"]  # type: ignore[index]
    assert "inventory_rediscovery" not in value


def test_create_rule_rejects_a_value_its_migration_cannot_read(clients: ClientRegistry) -> None:
    resp = clients.Rule.create(
        ruleset="piggybacked_host_files",
        folder="/",
        properties={"description": "unknown entry key", "disabled": False},
        value_raw=repr(
            {
                "global_max_cache_age": 7200,
                "global_validity": {"period": 1800, "check_mk_state": 0},
                "per_piggybacked_host": [
                    {"piggybacked_host_name": "opnsense", "keep_hosts_for": 300},
                ],
            }
        ),
        conditions={},
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


def test_create_rule_rejects_a_value_its_transform_cannot_read(clients: ClientRegistry) -> None:
    resp = clients.Rule.create(
        ruleset="extra_host_conf:notification_options",
        folder="/",
        properties={"description": "list instead of string", "disabled": False},
        value_raw="[]",
        conditions={},
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.fixture(name="no_snmp_sections")
def fixture_no_snmp_sections(mocker: MockerFixture) -> None:
    # Tech debt: validating the section choice of "snmpv3_contexts" runs the
    # get-section-information automation, which needs a check_mk binary.
    mocker.patch(
        "cmk.gui.wato._check_mk_configuration.get_section_information_cached",
        return_value={},
    )


@pytest.mark.usefixtures("no_snmp_sections")
def test_create_rule_accepts_the_default_snmpv3_context_as_first_context(
    clients: ClientRegistry,
) -> None:
    resp = clients.Rule.create(
        ruleset="snmpv3_contexts",
        folder="/",
        properties={"description": "default and vrf1", "disabled": False},
        value_raw="(None, ['', 'vrf1'], 'stop_on_timeout')",
        conditions={},
    )

    assert resp.json["extensions"]["value_raw"] == "(None, ['', 'vrf1'], 'stop_on_timeout')"


@pytest.mark.usefixtures("no_snmp_sections")
@pytest.mark.parametrize(
    "contexts",
    [
        pytest.param("['vrf1', '']", id="default context not first"),
        pytest.param("['', 'vrf1', '']", id="default context twice"),
    ],
)
def test_create_rule_rejects_the_default_snmpv3_context_out_of_place(
    clients: ClientRegistry, contexts: str
) -> None:
    resp = clients.Rule.create(
        ruleset="snmpv3_contexts",
        folder="/",
        properties={"description": "misplaced default context", "disabled": False},
        value_raw=f"(None, {contexts}, 'stop_on_timeout')",
        conditions={},
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


def test_openapi_list_rules(
    clients: ClientRegistry,
    new_rule: tuple[Response, dict[str, typing.Any]],
) -> None:
    _, values = new_rule
    rule_set = values["ruleset"]
    resp = clients.Rule.list(ruleset=rule_set)
    for entry in resp.json["value"]:
        assert entry["domainType"] == "rule"
    stored = resp.json["value"][0]["extensions"]
    assert stored["properties"]["disabled"] == values["properties"]["disabled"]
    assert stored["properties"]["comment"] == values["properties"]["comment"]
    # Do the complete round-trip check. Everything stored is also retrieved.
    assert stored["conditions"]["host_label_groups"] == values["conditions"]["host_label_groups"]
    assert stored["conditions"]["host_tags"] == values["conditions"]["host_tags"]


def test_openapi_delete_rule(
    api_client: RestApiClient,
    clients: ClientRegistry,
    new_rule: tuple[Response, dict[str, typing.Any]],
) -> None:
    resp, values = new_rule
    _resp = clients.Ruleset.get(ruleset_id=values["ruleset"])
    assert _resp.json["extensions"]["number_of_rules"] == 1
    api_client.follow_link(
        resp.json,
        ".../delete",
        headers={"If-Match": _resp.headers["ETag"]},
    ).assert_status_code(HTTPStatus.NO_CONTENT)
    list_resp = clients.Ruleset.get(ruleset_id=values["ruleset"])
    assert list_resp.json["extensions"]["number_of_rules"] == 0
    api_client.follow_link(
        resp.json,
        ".../delete",
        expect_ok=False,
    ).assert_status_code(HTTPStatus.NOT_FOUND)


@pytest.mark.parametrize("ruleset", ["host_groups", RuleGroup.SpecialAgents("gcp")])
def test_openapi_show_ruleset(clients: ClientRegistry, ruleset: str) -> None:
    resp = clients.Ruleset.get(ruleset_id=urllib.parse.quote(ruleset))
    assert resp.json["extensions"]["name"] == ruleset


def test_openapi_show_non_existing_ruleset(clients: ClientRegistry) -> None:
    # Request a ruleset that doesn't exist should return a 400 Bad Request.
    resp = clients.Ruleset.get(ruleset_id="non_existing_ruleset", expect_ok=False)
    resp.assert_status_code(HTTPStatus.NOT_FOUND)


def test_openapi_list_rulesets(clients: ClientRegistry) -> None:
    resp = clients.Ruleset.list(fulltext="notification_options", used=False)
    assert {r["id"] for r in resp.json["value"]} == {
        RuleGroup.ExtraHostConf("notification_options"),
        RuleGroup.ExtraServiceConf("notification_options"),
    }


def test_create_rule_old_label_format(
    clients: ClientRegistry,
    new_rule: tuple[Response, dict[str, typing.Any]],
) -> None:
    """This test can be removed when the old "host_labels" field is eventually removed."""

    # Create rule - new format
    _, values = new_rule

    # add field "host_labels" with the old format & remove the new field "host_label_groups"
    conditions: RuleConditions = {
        "host_tags": [
            {
                "key": "criticality",
                "operator": "is",
                "value": "prod",
            },
            {
                "key": "networking",
                "operator": "is_not",
                "value": "wan",
            },
        ],
        "host_labels": [{"key": "os", "operator": "is", "value": "windows"}],
    }

    clients.Rule.create(
        ruleset=values["ruleset"],
        folder=values["folder"],
        properties=values["properties"],
        value_raw=values["value_raw"],
        conditions=conditions,
    )


def test_create_rule_old_and_new_label_formats(
    clients: ClientRegistry,
    new_rule: tuple[Response, dict[str, typing.Any]],
) -> None:
    """This test can be removed when the old "host_labels" field is eventually removed."""
    # Create rule - new format
    _, values = new_rule

    # add field "host_labels" - Sending old format + new format
    conditions: RuleConditions = {
        "host_tags": [
            {
                "key": "criticality",
                "operator": "is",
                "value": "prod",
            },
            {
                "key": "networking",
                "operator": "is_not",
                "value": "wan",
            },
        ],
        "host_labels": [{"key": "os", "operator": "is", "value": "windows"}],
        "host_label_groups": [
            {"operator": "and", "label_group": [{"operator": "and", "label": "os:windows"}]}
        ],
    }

    resp = clients.Rule.create(
        ruleset=values["ruleset"],
        folder=values["folder"],
        properties=values["properties"],
        value_raw=values["value_raw"],
        conditions=conditions,
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert (
        resp.json["fields"]["body.conditions"]["msg"]
        == "Value error, Please provide the field 'host_labels' OR 'host_label_groups', not both."
    )


def test_create_rule_missing_operator(clients: ClientRegistry) -> None:
    conditions: RuleConditions = {"service_description": {"operator": "one_of"}}
    resp, _ = _create_rule(
        clients=clients,
        folder="/",
        comment="They made me do it!",
        description="This is my title for this very important rule.",
        documentation_url="http://example.com/",
        conditions=conditions,
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


def test_create_rule_missing_match_on(clients: ClientRegistry) -> None:
    conditions: RuleConditions = {"service_description": {"match_on": []}}
    resp, _ = _create_rule(
        clients=clients,
        folder="/",
        comment="They made me do it!",
        description="This is my title for this very important rule.",
        documentation_url="http://example.com/",
        conditions=conditions,
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


def test_create_rule_empty_match_on_str(clients: ClientRegistry) -> None:
    conditions: RuleConditions = {
        "host_name": {
            "operator": "one_of",
            "match_on": [""],
        }
    }
    resp, _ = _create_rule(
        clients=clients,
        folder="/",
        comment="They made me do it!",
        description="This is my title for this very important rule.",
        documentation_url="http://example.com/",
        conditions=conditions,
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)


def test_create_rule_empty_match_on_list_host_name(clients: ClientRegistry) -> None:
    conditions: RuleConditions = {
        "host_name": {
            "operator": "one_of",
            "match_on": [],
        }
    }
    resp, _ = _create_rule(
        clients=clients,
        folder="/",
        comment="They made me do it!",
        description="This is my title for this very important rule.",
        documentation_url="http://example.com/",
        conditions=conditions,
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert (
        resp.json["fields"]["body.conditions"]["msg"]
        == "Value error, Please add at least one host."
    )


def test_create_rule_empty_match_on_list_service_description(clients: ClientRegistry) -> None:
    conditions: RuleConditions = {
        "service_description": {
            "operator": "one_of",
            "match_on": [],
        }
    }
    resp, _ = _create_rule(
        clients=clients,
        folder="/",
        comment="They made me do it!",
        description="This is my title for this very important rule.",
        documentation_url="http://example.com/",
        conditions=conditions,
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert (
        resp.json["fields"]["body.conditions"]["msg"]
        == "Value error, Please add at least one service pattern."
    )


def test_create_rule_no_conditions_nor_properties(clients: ClientRegistry) -> None:
    resp = clients.Rule.create(
        ruleset=ACTIVE_CHECK_RULESET,
        folder="/",
        value_raw=ACTIVE_CHECK_VALUE_RAW,
    )

    clients.Rule.get(rule_id=resp.json["id"])


def test_create_rule_no_conditions(clients: ClientRegistry) -> None:
    resp = clients.Rule.create(
        ruleset=ACTIVE_CHECK_RULESET,
        folder="/",
        properties={},
        value_raw=ACTIVE_CHECK_VALUE_RAW,
    )

    clients.Rule.get(rule_id=resp.json["id"])


def test_create_rule_no_properties(clients: ClientRegistry) -> None:
    resp = clients.Rule.create(
        ruleset=ACTIVE_CHECK_RULESET,
        folder="/",
        conditions={},
        value_raw=ACTIVE_CHECK_VALUE_RAW,
    )

    clients.Rule.get(rule_id=resp.json["id"])


def test_openapi_create_rule_reject_incompatible_value_raw(clients: ClientRegistry) -> None:
    clients.Rule.create(
        ruleset="checkgroup_parameters:memory_linux",
        folder="/",
        conditions={},
        value_raw='{"memory": {"horizon": 90, "levels_upper": ("absolute", (0.5, 1.0)), "period": "24x7"}}',
        expect_ok=False,
    )


def test_openapi_edit_rule_reject_incompatible_value_raw(clients: ClientRegistry) -> None:
    resp = clients.Rule.create(
        ruleset=ACTIVE_CHECK_RULESET,
        folder="/",
        conditions={},
        value_raw=ACTIVE_CHECK_VALUE_RAW,
    )

    clients.Rule.edit(
        rule_id=resp.json["id"],
        value_raw='{"memory": {"horizon": 90, "levels_upper": ("absolute", (0.5, 1.0)), "period": "24x7"}}',
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_openapi_create_rule_label_groups_no_operator(clients: ClientRegistry) -> None:
    clients.Rule.create(
        ruleset=ACTIVE_CHECK_RULESET,
        folder="/",
        conditions={
            "host_label_groups": [{"label_group": [{"operator": "and", "label": "os:windows"}]}]
        },
        value_raw=ACTIVE_CHECK_VALUE_RAW,
    )


@pytest.fixture(name="locked_rule_id")
def fixture_locked_rule_id() -> Iterable[str]:
    bundle_id = BundleId("bundle_id")
    program_id = PROGRAM_ID_QUICK_SETUP
    create_config_bundle(
        make_folder_tree(make_default_config()),
        acting_user=user,
        bundle_id=bundle_id,
        bundle={
            "title": "bundle_title",
            "comment": "bundle_comment",
            "owned_by": "user_id",
            "group": "bundle_group",
            "program_id": program_id,
        },
        entities=CreateBundleEntities(),
        user_permissions=UserPermissions({}, {}, {}, []),
        pprint_value=False,
        debug=False,
        pending_changes=PendingChanges(
            activation_sites=activation_sites(active_config.sites),
            local_site=omd_site(),
            acting_user=user.id,
            store=PendingChangesStore(),
            hooks=(
                make_audit_log_change_hook(use_git=False),
                sidebar_reload_change_hook,
                index_update_change_hook,
            ),
        ),
    )

    rules_mk = paths.omd_root / "etc/check_mk/conf.d/wato/rules.mk"
    content: str | None = None
    if rules_mk.exists():
        with open(rules_mk) as f:
            content = f.read()
    id_ = "f893cdfc-00c8-4d93-943b-05c4edc52068"
    save_to_mk_file(
        rules_mk,
        key="host_label_rules",
        value=[
            {
                "id": id_,
                "value": {"custom": "label"},
                "condition": {"host_name": ["heute"]},
                "options": {"disabled": False},
                "locked_by": {
                    "site_id": "heute",
                    "program_id": program_id,
                    "instance_id": bundle_id,
                },
            },
        ],
    )
    yield id_

    # remove Quick setup config bundle
    store = ConfigBundleStore()
    all_bundles = store.load_for_modification()
    all_bundles.pop(bundle_id)
    store.save(all_bundles, pprint_value=False)

    if content is None:
        rules_mk.unlink()
    else:
        save_mk_file(rules_mk, content)


def test_openapi_cannot_delete_locked_rule(clients: ClientRegistry, locked_rule_id: str) -> None:
    resp = clients.Rule.delete(locked_rule_id, expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )
    assert resp.json["detail"] == "Rules managed by Quick setup cannot be deleted."


def test_openapi_cannot_move_locked_rule(clients: ClientRegistry, locked_rule_id: str) -> None:
    resp = clients.Rule.move(
        locked_rule_id, {"position": "top_of_folder", "folder": "/"}, expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["detail"] == "Rules managed by Quick setup cannot be moved."


def test_openapi_cannot_move_rule_before_locked_rule(
    clients: ClientRegistry, locked_rule_id: str
) -> None:
    clients.Ruleset.list()
    rule_resp = clients.Rule.create("host_label_rules", value_raw='{"foo": "bar"}')
    move_resp = clients.Rule.move(
        rule_resp.json["id"],
        {"position": "before_specific_rule", "rule_id": locked_rule_id},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)
    assert move_resp.json["detail"] == "Cannot move before a rule managed by Quick setup."


def test_openapi_cannot_change_locked_rule_conditions(
    clients: ClientRegistry, locked_rule_id: str
) -> None:
    get_resp = clients.Rule.get(locked_rule_id)
    resp = clients.Rule.edit(
        locked_rule_id,
        value_raw=get_resp.json["extensions"]["value_raw"],
        conditions=DEFAULT_CONDITIONS,
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["detail"] == "Conditions cannot be modified for rules managed by Quick setup."


def test_openapi_edited_locked_rule_stays_locked(
    clients: ClientRegistry, locked_rule_id: str
) -> None:
    get_resp = clients.Rule.get(locked_rule_id)
    clients.Rule.edit(
        locked_rule_id,
        value_raw='{"custom": "edited"}',
        conditions=get_resp.json["extensions"]["conditions"],
    )

    resp = clients.Rule.delete(locked_rule_id, expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )
    assert resp.json["detail"] == "Rules managed by Quick setup cannot be deleted."


def test_openapi_edit_of_a_bundle_rule_syncs_the_bundle_with_the_edited_rule(
    clients: ClientRegistry, monkeypatch: pytest.MonkeyPatch, locked_rule_id: str
) -> None:
    synced_rules: list[tuple[str, object]] = []

    def _prepare_sync(rule: rulesets.Rule, **_kwargs: object) -> SyncBundle:
        def _sync(**_kwargs: object) -> None:
            synced_rules.append((rule.id, rule.value))

        return _sync

    monkeypatch.setitem(bundle_rule_edit_sync, "bundle_group", _prepare_sync)
    get_resp = clients.Rule.get(locked_rule_id)

    clients.Rule.edit(
        locked_rule_id,
        value_raw='{"custom": "edited"}',
        conditions=get_resp.json["extensions"]["conditions"],
    )

    assert synced_rules == [(locked_rule_id, {"custom": "edited"})]


def test_openapi_edit_of_a_rule_outside_a_bundle_syncs_no_bundle(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
    locked_rule_id: str,  # noqa: ARG001  # A bundle with a sync exists
) -> None:
    synced_rules: list[str] = []

    def _prepare_sync(rule: rulesets.Rule, **_kwargs: object) -> SyncBundle:
        def _sync(**_kwargs: object) -> None:
            synced_rules.append(rule.id)

        return _sync

    monkeypatch.setitem(bundle_rule_edit_sync, "bundle_group", _prepare_sync)
    rule_id = clients.Rule.create("host_label_rules", value_raw='{"foo": "bar"}').json["id"]

    clients.Rule.edit(rule_id, value_raw='{"foo": "edited"}')

    assert synced_rules == []


def test_openapi_edit_of_a_bundle_rule_whose_sync_the_user_may_not_do_is_not_saved(
    clients: ClientRegistry, monkeypatch: pytest.MonkeyPatch, locked_rule_id: str
) -> None:
    def _refuse_sync(_rule: rulesets.Rule, **_kwargs: object) -> SyncBundle:
        raise MKAuthException("You are not permitted to change the bundle.")

    monkeypatch.setitem(bundle_rule_edit_sync, "bundle_group", _refuse_sync)
    get_resp = clients.Rule.get(locked_rule_id)

    clients.Rule.edit(
        locked_rule_id,
        value_raw='{"custom": "edited"}',
        conditions=get_resp.json["extensions"]["conditions"],
        expect_ok=False,
    ).assert_status_code(HTTPStatus.FORBIDDEN)

    assert (
        clients.Rule.get(locked_rule_id).json["extensions"]["value_raw"]
        == get_resp.json["extensions"]["value_raw"]
    )


def test_openapi_edit_conditions(clients: ClientRegistry) -> None:
    # test that for rules that are not locked by Quick setup, the conditions can be edited
    resp = clients.Rule.create(
        ruleset=ACTIVE_CHECK_RULESET,
        folder="/",
        conditions=RuleConditions(
            host_name={
                "operator": "one_of",
                "match_on": ["example.com"],
            }
        ),
        value_raw=ACTIVE_CHECK_VALUE_RAW,
    )

    clients.Rule.edit(
        rule_id=resp.json["id"],
        conditions=RuleConditions(
            host_name={
                "operator": "one_of",
                "match_on": ["example.com", "localhost"],
            }
        ),
        value_raw=resp.json["extensions"]["value_raw"],
    )


def _rule_order(clients: ClientRegistry, ruleset: str) -> list[str]:
    """Return rule IDs in their current folder order."""
    return [entry["id"] for entry in clients.Rule.list(ruleset).json["value"]]


def test_move_rule_to_top_of_folder(clients: ClientRegistry) -> None:
    rule_1 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    rule_2 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    rule_3 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]

    assert _rule_order(clients, DEFAULT_RULESET) == [rule_1, rule_2, rule_3]

    resp = clients.Rule.move(rule_3, {"position": "top_of_folder", "folder": "/"})
    assert resp.json["extensions"]["folder_index"] == 0
    assert _rule_order(clients, DEFAULT_RULESET) == [rule_3, rule_1, rule_2]


def test_move_rule_to_bottom_of_folder(clients: ClientRegistry) -> None:
    rule_1 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    rule_2 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    rule_3 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]

    assert _rule_order(clients, DEFAULT_RULESET) == [rule_1, rule_2, rule_3]

    resp = clients.Rule.move(rule_1, {"position": "bottom_of_folder", "folder": "/"})
    assert resp.json["extensions"]["folder_index"] == 2
    assert _rule_order(clients, DEFAULT_RULESET) == [rule_2, rule_3, rule_1]


def test_move_rule_before_specific_rule(clients: ClientRegistry) -> None:
    rule_1 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    rule_2 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    rule_3 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]

    assert _rule_order(clients, DEFAULT_RULESET) == [rule_1, rule_2, rule_3]

    resp = clients.Rule.move(rule_3, {"position": "before_specific_rule", "rule_id": rule_1})
    assert resp.json["extensions"]["folder_index"] == 0
    assert _rule_order(clients, DEFAULT_RULESET) == [rule_3, rule_1, rule_2]


def test_move_rule_after_specific_rule(clients: ClientRegistry) -> None:
    rule_1 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    rule_2 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    rule_3 = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]

    assert _rule_order(clients, DEFAULT_RULESET) == [rule_1, rule_2, rule_3]

    resp = clients.Rule.move(rule_1, {"position": "after_specific_rule", "rule_id": rule_3})
    assert resp.json["extensions"]["folder_index"] == 2
    assert _rule_order(clients, DEFAULT_RULESET) == [rule_2, rule_3, rule_1]


def test_move_rule_to_different_folder(
    clients: ClientRegistry, test_folders: tuple[str, str]
) -> None:
    folder_1, folder_2 = test_folders
    rule = clients.Rule.create(
        DEFAULT_RULESET, folder=f"~{folder_1}", value_raw=DEFAULT_VALUE_RAW
    ).json["id"]

    resp = clients.Rule.move(rule, {"position": "top_of_folder", "folder": f"~{folder_2}"})
    assert resp.json["extensions"]["folder_index"] == 0
    assert folder_2 in resp.json["extensions"]["folder"]


def test_move_rule_to_top_of_folder_with_locked_rule(
    clients: ClientRegistry, locked_rule_id: str
) -> None:
    """top_of_folder places a regular rule after all Quick Setup rules, not at true index 0."""
    rule_1 = clients.Rule.create("host_label_rules", value_raw='{"foo": "bar"}').json["id"]
    rule_2 = clients.Rule.create("host_label_rules", value_raw='{"baz": "qux"}').json["id"]

    assert _rule_order(clients, "host_label_rules") == [locked_rule_id, rule_1, rule_2]

    resp = clients.Rule.move(rule_2, {"position": "top_of_folder", "folder": "/"})
    assert resp.json["extensions"]["folder_index"] == 1
    assert _rule_order(clients, "host_label_rules") == [locked_rule_id, rule_2, rule_1]


def test_move_rule_after_last_locked_rule(clients: ClientRegistry, locked_rule_id: str) -> None:
    """Moving after the only Quick Setup rule succeeds — it places the rule right after it."""
    rule_1 = clients.Rule.create("host_label_rules", value_raw='{"foo": "bar"}').json["id"]
    rule_2 = clients.Rule.create("host_label_rules", value_raw='{"baz": "qux"}').json["id"]

    assert _rule_order(clients, "host_label_rules") == [locked_rule_id, rule_1, rule_2]

    resp = clients.Rule.move(rule_2, {"position": "after_specific_rule", "rule_id": locked_rule_id})
    assert resp.json["extensions"]["folder_index"] == 1
    assert _rule_order(clients, "host_label_rules") == [locked_rule_id, rule_2, rule_1]


def test_move_rule_before_locked_rule(clients: ClientRegistry, locked_rule_id: str) -> None:
    """Moving before the only Quick Setup rule fails — it is not allowed."""
    rule_1 = clients.Rule.create("host_label_rules", value_raw='{"foo": "bar"}').json["id"]
    rule_2 = clients.Rule.create("host_label_rules", value_raw='{"baz": "qux"}').json["id"]

    assert _rule_order(clients, "host_label_rules") == [locked_rule_id, rule_1, rule_2]

    resp = clients.Rule.move(
        rule_2,
        {"position": "before_specific_rule", "rule_id": locked_rule_id},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["detail"] == "Cannot move before a rule managed by Quick setup."


def test_move_rule_before_itself_fails(clients: ClientRegistry) -> None:
    rule = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json["id"]

    resp = clients.Rule.move(
        rule, {"position": "before_specific_rule", "rule_id": rule}, expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["detail"] == "You cannot move a rule before/after itself."


def test_edit_rule_does_not_verify_etag(
    clients: ClientRegistry,
    new_rule: tuple[Response, dict[str, typing.Any]],
    set_config: SetConfig,
) -> None:
    resp, values = new_rule
    rule_id = resp.json["id"]
    body = {
        "value_raw": values["value_raw"],
        "properties": values["properties"],
        "conditions": values["conditions"],
    }
    with set_config(rest_api_etag_locking=True):
        clients.Rule.request(
            "put", url=f"/objects/rule/{rule_id}", body=body, expect_ok=False
        ).assert_status_code(HTTPStatus.OK)
        clients.Rule.request(
            "put",
            url=f"/objects/rule/{rule_id}",
            body=body,
            headers={"If-Match": "invalid-etag"},
            expect_ok=False,
        ).assert_status_code(HTTPStatus.OK)


def test_move_rule_does_not_verify_etag(
    clients: ClientRegistry,
    new_rule: tuple[Response, dict[str, typing.Any]],
    set_config: SetConfig,
) -> None:
    resp, _ = new_rule
    rule_id = resp.json["id"]
    options = {"position": "top_of_folder", "folder": "/"}
    with set_config(rest_api_etag_locking=True):
        clients.Rule.request(
            "post",
            url=f"/objects/rule/{rule_id}/actions/move/invoke",
            body=options,
            expect_ok=False,
        ).assert_status_code(HTTPStatus.OK)
        clients.Rule.request(
            "post",
            url=f"/objects/rule/{rule_id}/actions/move/invoke",
            body=options,
            headers={"If-Match": "invalid-etag"},
            expect_ok=False,
        ).assert_status_code(HTTPStatus.OK)


def test_delete_rule_does_not_require_or_verify_etag(
    clients: ClientRegistry,
    set_config: SetConfig,
) -> None:
    missing = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    invalid = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    with set_config(rest_api_etag_locking=True):
        clients.Rule.request(
            "delete",
            url=f"/objects/rule/{missing}",
            headers={"Accept": "application/json"},
            expect_ok=False,
        ).assert_status_code(HTTPStatus.NO_CONTENT)
        clients.Rule.request(
            "delete",
            url=f"/objects/rule/{invalid}",
            headers={"If-Match": "invalid-etag", "Accept": "application/json"},
            expect_ok=False,
        ).assert_status_code(HTTPStatus.NO_CONTENT)


@pytest.fixture(name="folder_writable_by_user_role")
def fixture_folder_writable_by_user_role(clients: ClientRegistry) -> str:
    clients.ContactGroup.create(name="all", alias="all_alias")
    folder_id: str = clients.Folder.create(
        folder_name="writable_for_all",
        title="Writable for all",
        parent="/",
        attributes={"contactgroups": {"groups": ["all"]}},
    ).json["id"]
    return folder_id


def test_creating_executable_rule_is_forbidden_without_executables_permission(
    clients: ClientRegistry,
    folder_writable_by_user_role: str,
    with_automation_user: tuple[str, str],
    with_automation_user_not_admin: tuple[str, str],
) -> None:
    clients.Rule.set_credentials(*with_automation_user_not_admin)

    resp = clients.Rule.create(
        "datasource_programs",
        folder=folder_writable_by_user_role,
        value_raw="'echo executed'",
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.FORBIDDEN)
    clients.Rule.set_credentials(*with_automation_user)
    assert clients.Rule.list("datasource_programs").json["value"] == []


@pytest.fixture(name="admin_executable_rule_in_writable_folder")
def fixture_admin_executable_rule_in_writable_folder(
    clients: ClientRegistry, folder_writable_by_user_role: str
) -> str:
    rule_id: str = clients.Rule.create(
        "datasource_programs", folder=folder_writable_by_user_role, value_raw="'echo executed'"
    ).json["id"]
    return rule_id


def _delete_rule(rule_client: RuleClient, rule_id: str, _writable_folder: str) -> Response:
    return rule_client.request(
        "delete",
        url=f"/objects/rule/{rule_id}",
        headers={"Accept": "application/json"},
        expect_ok=False,
    )


def _move_rule_to_writable_folder(
    rule_client: RuleClient, rule_id: str, writable_folder: str
) -> Response:
    return rule_client.move(
        rule_id, {"position": "top_of_folder", "folder": writable_folder}, expect_ok=False
    )


@pytest.mark.parametrize(
    "access_rule",
    [
        pytest.param(
            lambda rule_client, rule_id, _writable_folder: rule_client.edit(
                rule_id, value_raw="'echo edited'", expect_ok=False
            ),
            id="edit",
        ),
        pytest.param(_delete_rule, id="delete"),
        pytest.param(_move_rule_to_writable_folder, id="move"),
        pytest.param(
            lambda rule_client, rule_id, _writable_folder: rule_client.get(
                rule_id, expect_ok=False
            ),
            id="show",
        ),
        pytest.param(
            lambda rule_client, _rule_id, _writable_folder: rule_client.list(
                "datasource_programs", expect_ok=False
            ),
            id="list",
        ),
    ],
)
def test_accessing_admin_executable_rule_is_forbidden_without_executables_permission(
    clients: ClientRegistry,
    folder_writable_by_user_role: str,
    admin_executable_rule_in_writable_folder: str,
    with_automation_user_not_admin: tuple[str, str],
    access_rule: Callable[[RuleClient, str, str], Response],
) -> None:
    clients.Rule.set_credentials(*with_automation_user_not_admin)

    resp = access_rule(
        clients.Rule, admin_executable_rule_in_writable_folder, folder_writable_by_user_role
    )

    resp.assert_status_code(HTTPStatus.FORBIDDEN)


@pytest.mark.parametrize(
    "change_rule",
    [
        pytest.param(_delete_rule, id="delete"),
        pytest.param(_move_rule_to_writable_folder, id="move"),
    ],
)
def test_changing_rule_is_forbidden_without_write_permission_on_its_folder(
    clients: ClientRegistry,
    folder_writable_by_user_role: str,
    with_automation_user_not_admin: tuple[str, str],
    change_rule: Callable[[RuleClient, str, str], Response],
) -> None:
    rule_id = clients.Rule.create(DEFAULT_RULESET, folder="/", value_raw=DEFAULT_VALUE_RAW).json[
        "id"
    ]
    clients.Rule.set_credentials(*with_automation_user_not_admin)

    resp = change_rule(clients.Rule, rule_id, folder_writable_by_user_role)

    resp.assert_status_code(HTTPStatus.FORBIDDEN)


def test_user_role_lists_and_deletes_ordinary_rule_in_writable_folder(
    clients: ClientRegistry,
    folder_writable_by_user_role: str,
    with_automation_user_not_admin: tuple[str, str],
) -> None:
    clients.Rule.set_credentials(*with_automation_user_not_admin)
    rule_id = clients.Rule.create(
        DEFAULT_RULESET, folder=folder_writable_by_user_role, value_raw=DEFAULT_VALUE_RAW
    ).json["id"]

    list_resp = clients.Rule.list(DEFAULT_RULESET, expect_ok=False)

    list_resp.assert_status_code(HTTPStatus.OK)
    assert rule_id in [entry["id"] for entry in list_resp.json["value"]]

    delete_resp = clients.Rule.delete(rule_id, expect_ok=False)

    delete_resp.assert_status_code(HTTPStatus.NO_CONTENT)


_DISABLED_SERVICES_IDENTITY: RuleConditions = {
    "service_id": {
        "match_on": [
            {"check_plugin_name": "df", "item": {"match": "exact", "value": "/var"}},
            {"check_plugin_name": "uptime", "item": {"match": "any"}},
        ],
        "operator": "one_of",
    }
}


def test_openapi_rule_reports_the_service_identity_it_was_given(
    clients: ClientRegistry,
) -> None:
    resp = clients.Rule.create(
        ruleset="ignored_services",
        folder="~",
        properties={"disabled": False},
        value_raw="True",
        conditions=_DISABLED_SERVICES_IDENTITY,
    )

    assert clients.Rule.get(rule_id=resp.json["id"]).json["extensions"]["conditions"][
        "service_id"
    ] == {
        "match_on": [
            {"check_plugin_name": "df", "item": {"match": "exact", "value": "/var"}},
            {"check_plugin_name": "uptime", "item": {"match": "any"}},
        ],
        "operator": "one_of",
    }


def test_openapi_editing_a_rule_keeps_its_service_identity(clients: ClientRegistry) -> None:
    """A client reads a rule, changes something else and writes it back"""
    rule_id = clients.Rule.create(
        ruleset="ignored_services",
        folder="~",
        properties={"disabled": False},
        value_raw="True",
        conditions=_DISABLED_SERVICES_IDENTITY,
    ).json["id"]
    conditions = clients.Rule.get(rule_id=rule_id).json["extensions"]["conditions"]

    clients.Rule.edit(
        rule_id=rule_id,
        value_raw="True",
        conditions=conditions,
        properties={"disabled": False, "description": "Changed something else"},
    )

    assert (
        clients.Rule.get(rule_id=rule_id).json["extensions"]["conditions"]["service_id"]
        == conditions["service_id"]
    )


def test_openapi_rejects_a_service_identity_where_it_could_never_match(
    clients: ClientRegistry,
) -> None:
    clients.Rule.create(
        ruleset=DEFAULT_RULESET,
        folder="~",
        properties={"disabled": False},
        value_raw=DEFAULT_VALUE_RAW,
        conditions=_DISABLED_SERVICES_IDENTITY,
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_openapi_the_etag_of_a_rule_covers_its_service_identity(
    clients: ClientRegistry,
) -> None:
    """A client has to be able to tell that the rule it holds has changed"""
    rule_id = clients.Rule.create(
        ruleset="ignored_services",
        folder="~",
        properties={"disabled": False},
        value_raw="True",
        conditions=_DISABLED_SERVICES_IDENTITY,
    ).json["id"]
    before = clients.Rule.get(rule_id=rule_id).headers["ETag"]

    clients.Rule.edit(
        rule_id=rule_id,
        value_raw="True",
        properties={"disabled": False},
        conditions={
            "service_id": {
                "match_on": [
                    {"check_plugin_name": "df", "item": {"match": "exact", "value": "/home"}}
                ],
                "operator": "one_of",
            }
        },
    )

    assert clients.Rule.get(rule_id=rule_id).headers["ETag"] != before


def test_openapi_rule_reports_a_negated_service_identity(clients: ClientRegistry) -> None:
    conditions: RuleConditions = {
        "service_id": {
            "match_on": [{"check_plugin_name": "df", "item": {"match": "exact", "value": "/var"}}],
            "operator": "none_of",
        }
    }
    resp = clients.Rule.create(
        ruleset="ignored_services",
        folder="~",
        properties={"disabled": False},
        value_raw="True",
        conditions=conditions,
    )

    assert (
        clients.Rule.get(rule_id=resp.json["id"]).json["extensions"]["conditions"]["service_id"]
        == conditions["service_id"]
    )


@pytest.mark.parametrize(
    "match_on",
    [
        pytest.param([], id="no identity at all"),
        pytest.param(
            [ServiceIdentity(check_plugin_name="df", item=ExactItem(match="exact", value=""))],
            id="an empty string is not an item",
        ),
        pytest.param(
            [ServiceIdentity(check_plugin_name="", item=ExactItem(match="exact", value="/var"))],
            id="no check plug-in",
        ),
    ],
)
def test_openapi_rejects_an_identity_that_names_no_service(
    match_on: list[ServiceIdentity], clients: ClientRegistry
) -> None:
    conditions: RuleConditions = {"service_id": {"match_on": match_on, "operator": "one_of"}}
    clients.Rule.create(
        ruleset="ignored_services",
        folder="~",
        properties={"disabled": False},
        value_raw="True",
        conditions=conditions,
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)
