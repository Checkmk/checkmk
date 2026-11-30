#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping

import pytest

from cmk.ccc.site import SiteId
from cmk.gui.form_specs import (
    FormSpecValidationError,
    get_visitor,
    RawDiskData,
    RawFrontendData,
    VisitorOptions,
)
from cmk.gui.logged_in import LoggedInSuperUser
from cmk.gui.watolib.configuration_entity._rule_form_spec import (
    get_rule_form_spec_slidein_schema,
    save_rule_form_spec_from_slidein_schema,
)
from cmk.gui.watolib.hosts_and_folders import FolderTree
from cmk.gui.watolib.pending_changes import NoopPendingChangesStore, PendingChanges
from cmk.gui.watolib.rulesets import FolderRulesets, Rule
from cmk.livestatus_client import SiteConfigurations

RULESET_NAME = "only_hosts"


def _noop_pending_changes() -> PendingChanges:
    return PendingChanges(
        activation_sites=SiteConfigurations({}),
        local_site=SiteId("NO_SITE"),
        acting_user=None,
        store=NoopPendingChangesStore(),
        hooks=(),
    )


@pytest.mark.parametrize(
    "rule_data",
    [
        pytest.param(
            {},
            id="no properties",
        ),
        pytest.param(
            {"properties": "x"},
            id="properties not a dictionary",
        ),
    ],
)
@pytest.mark.usefixtures("with_admin_login")
def test_rule_data_without_properties_is_a_validation_error(
    tree: FolderTree, rule_data: Mapping[str, object]
) -> None:
    with pytest.raises(FormSpecValidationError) as excinfo:
        _save(tree, dict(rule_data))

    assert [message.location for message in excinfo.value.messages] == [["properties"]]


@pytest.mark.usefixtures("with_admin_login")
def test_rule_is_saved_under_a_server_generated_rule_id(tree: FolderTree) -> None:
    _save(tree, _valid_rule_data(tree, client_rule_id="client-chosen-id"))

    (rule,) = _saved_rules(tree)
    assert rule.id != "client-chosen-id"


@pytest.mark.usefixtures("with_admin_login")
def test_saving_the_same_rule_data_twice_saves_two_rules(tree: FolderTree) -> None:
    data = _valid_rule_data(tree, client_rule_id="client-chosen-id")

    _save(tree, data)
    _save(tree, data)

    first, second = _saved_rules(tree)
    assert first.id != second.id


@pytest.mark.usefixtures("with_admin_login")
def test_slidein_shows_no_rule_id(tree: FolderTree) -> None:
    assert "id" not in _slidein_data(tree)["properties"]


def _valid_rule_data(tree: FolderTree, *, client_rule_id: str) -> object:
    data = _slidein_data(tree)
    data["properties"]["id"] = client_rule_id
    return data


def _slidein_data(tree: FolderTree) -> dict[str, dict[str, object]]:
    visitor = get_visitor(
        get_rule_form_spec_slidein_schema(RULESET_NAME, tree, LoggedInSuperUser()),
        VisitorOptions(migrate_values=True, mask_values=False),
    )
    _, data = visitor.to_vue(
        RawDiskData(
            {
                "properties": {
                    "description": "",
                    "comment": "",
                    "docu_url": "",
                    "disabled": False,
                },
                "value": {"value": True},
                "conditions": {"type": ("explicit", {"folder_path": ""})},
            }
        )
    )
    assert isinstance(data, dict)
    return data


def _save(tree: FolderTree, data: object) -> None:
    save_rule_form_spec_from_slidein_schema(
        RULESET_NAME,
        RawFrontendData(data),
        tree,
        LoggedInSuperUser(),
        pending_changes=_noop_pending_changes(),
        pprint_value=False,
        debug=False,
    )


def _saved_rules(tree: FolderTree) -> list[Rule]:
    ruleset = FolderRulesets.load_folder_rulesets(tree.root_folder()).get(RULESET_NAME)
    return ruleset.get_folder_rules(tree.root_folder())
