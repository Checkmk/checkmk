#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

import sys
from collections.abc import Mapping, Sequence
from io import StringIO

import pytest

from cmk.automations.internal import AutomationResult
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName
from cmk.ccc.site import SiteId
from cmk.checkengine.plugins import CheckPluginName
from cmk.gui.config import active_config
from cmk.gui.form_specs import get_visitor, RawDiskData, VisitorOptions
from cmk.gui.logged_in import user
from cmk.gui.watolib import rulesets
from cmk.gui.watolib.hosts_and_folders import Folder, FolderTree, HostsAndFoldersConfig
from cmk.gui.watolib.pending_changes import NoopPendingChangesStore, PendingChanges
from cmk.gui.watolib.predefined_conditions import PredefinedConditionStore
from cmk.gui.watolib.rulesets import FolderRulesets, Rule, RuleConditions, RuleOptions, Ruleset
from cmk.livestatus_client import SiteConfigurations
from cmk.plugins.checkmk.automations.checkmk import (
    automation_analyze_host_rulesets,
    automation_analyze_service_rule_matches,
)
from cmk.ruleset_matcher.conditions import ServiceID, ServiceIDConditions
from cmk.ruleset_matcher.labels import Labels
from cmk.ruleset_matcher.matcher import RulesetName, RuleSpec
from cmk.utils.paths import default_config_dir
from tests.testlib.unit.automations import make_common_state
from tests.testlib.unit.base_configuration_scenario import Scenario


def _noop_pending_changes() -> PendingChanges:
    return PendingChanges(
        activation_sites=SiteConfigurations({}),
        local_site=SiteId("NO_SITE"),
        acting_user=None,
        store=NoopPendingChangesStore(),
        hooks=(),
    )


@pytest.fixture(name="mock_analyze_host_rulesets_automation")
def fixture_mock_analyze_host_rulesets_automation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace rule matching via automation call, which does not work in unit test context,
    with a direct call to the automation"""

    def analyze_with_matcher(
        h: HostName,
        r: Mapping[RulesetName, Sequence[RuleSpec]],
        *,
        debug: bool,  # noqa: ARG001
    ) -> AutomationResult:
        ts = Scenario()
        ts.add_host(HostName("ding"))
        ts.add_host(HostName("dong"))
        loading_result = ts.apply(monkeypatch)

        with monkeypatch.context() as m:
            m.setattr(sys, "stdin", StringIO(repr(r)))
            return automation_analyze_host_rulesets.handler(make_common_state(loading_result), [h])

    monkeypatch.setattr(rulesets, "analyze_host_rulesets", analyze_with_matcher)


@pytest.mark.usefixtures(
    "request_context", "with_admin_login", "mock_analyze_host_rulesets_automation"
)
def test_analyse_host_ruleset() -> None:
    ruleset = _test_host_ruleset(
        folder := FolderTree(config=HostsAndFoldersConfig.from_config(active_config)).root_folder()
    )
    _test_hosts(folder)
    (default_config_dir / "main.mk").touch()
    FolderRulesets({ruleset.name: ruleset}, folder=folder).save_folder(
        pprint_value=False, debug=False
    )

    result = ruleset.analyse_ruleset(HostName("ding"), None, None, {}, debug=False)
    assert isinstance(result, tuple)
    assert len(result) == 2

    assert result[0] is False

    assert len(result[1]) == 1
    entry = result[1][0]
    assert entry[0] == folder
    assert entry[1] == 1  # index of rule in folder
    assert isinstance(entry[2], Rule)

    result = ruleset.analyse_ruleset(HostName("dong"), None, None, {}, debug=False)
    assert isinstance(result, tuple)
    assert len(result) == 2

    assert result[0] is True

    assert len(result[1]) == 1
    entry = result[1][0]
    assert entry[0] == folder
    assert entry[1] == 0  # index of rule in folder
    assert isinstance(entry[2], Rule)


@pytest.mark.parametrize(
    ("ruleset_name", "value"),
    [
        pytest.param("snmp_exclude_sections", {"sections_disabled": ["if64"], "sections_enabled": []}, id="disabled or enabled sections"),
        pytest.param("snmp_check_interval", (["if64"], ("cached", 300.0)), id="fetch intervals"),
        pytest.param("snmpv3_contexts", ("if64", [""], "stop_on_timeout"), id="SNMPv3 contexts"),
    ],
)  # fmt: skip
@pytest.mark.usefixtures(
    "request_context", "with_admin_login", "mock_analyze_host_rulesets_automation"
)
def test_every_matching_snmp_section_rule_is_effective(ruleset_name: str, value: object) -> None:
    # The fetcher applies all matching rules of these rule sets, decided per section.
    folder = FolderTree(config=HostsAndFoldersConfig.from_config(active_config)).root_folder()
    _test_hosts(folder)
    ruleset = Ruleset(ruleset_name)
    first = Rule.from_ruleset(folder, ruleset, value)
    second = Rule.from_ruleset(folder, ruleset, value)
    ruleset.append_rule(folder, first)
    ruleset.append_rule(folder, second)

    _value, effective_rules = ruleset.analyse_ruleset(HostName("ding"), None, None, {}, debug=False)

    assert [rule.id for _folder, _index, rule in effective_rules] == [first.id, second.id]


def _test_hosts(folder: Folder) -> None:
    folder.create_hosts(
        [
            (HostName("ding"), {}, None),
            (HostName("dong"), {}, None),
        ],
        pprint_value=False,
        pending_changes=_noop_pending_changes(),
        acting_user=user,
    )


def _test_host_ruleset(folder: Folder) -> Ruleset:
    ruleset = Ruleset("only_hosts")
    ruleset.append_rule(
        folder,
        Rule(
            id_="1",
            folder=folder,
            ruleset=ruleset,
            conditions=RuleConditions(
                host_folder=folder.path(),
                host_tags=None,
                host_label_groups=None,
                host_name=["dong"],
                service_description=None,
                service_label_groups=None,
            ),
            options=RuleOptions(
                disabled=None,
                description="",
                comment="",
                docu_url="",
            ),
            value=True,
        ),
    )
    ruleset.append_rule(
        folder,
        Rule(
            id_="2",
            folder=folder,
            ruleset=ruleset,
            conditions=RuleConditions(
                host_folder=folder.path(),
                host_tags=None,
                host_label_groups=None,
                host_name=["ding"],
                service_description=None,
                service_label_groups=None,
            ),
            options=RuleOptions(
                disabled=None,
                description="",
                comment="",
                docu_url="",
            ),
            value=False,
        ),
    )
    return ruleset


@pytest.fixture(name="mock_analyze_service_rule_matches_automation")
def fixture_mock_analyze_service_rule_matches_automation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace rule matching via automation call, which does not work in unit test context,
    with a direct call to the automation"""

    def analyze_with_matcher(
        host_name: HostName,
        service_or_item: str,
        service_labels: Labels,
        rules: Sequence[Sequence[RuleSpec]],
        *,
        service_id: ServiceID | None,
        debug: bool,  # noqa: ARG001
    ) -> AutomationResult:
        ts = Scenario()
        ts.add_host(HostName("ding"))
        loading_result = ts.apply(monkeypatch)

        with monkeypatch.context() as m:
            m.setattr(sys, "stdin", StringIO(repr((rules, service_labels, service_id))))
            return automation_analyze_service_rule_matches.handler(
                make_common_state(loading_result), [host_name, service_or_item]
            )

    monkeypatch.setattr(rulesets, "analyze_service_rule_matches", analyze_with_matcher)


@pytest.mark.usefixtures(
    "request_context", "with_admin_login", "mock_analyze_service_rule_matches_automation"
)
def test_analyse_service_ruleset() -> None:
    ruleset = _test_service_ruleset(
        folder := FolderTree(config=HostsAndFoldersConfig.from_config(active_config)).root_folder()
    )
    _test_hosts(folder)
    (default_config_dir / "main.mk").touch()
    FolderRulesets({ruleset.name: ruleset}, folder=folder).save_folder(
        pprint_value=False, debug=False
    )

    result = ruleset.analyse_ruleset(HostName("ding"), "Ding", "Ding", {}, debug=False)
    assert isinstance(result, tuple)
    assert len(result) == 2

    assert result[0] is True

    assert len(result[1]) == 1
    entry = result[1][0]
    assert entry[0] == folder
    assert entry[1] == 0  # index of rule in folder
    assert isinstance(entry[2], Rule)

    result = ruleset.analyse_ruleset(
        HostName("ding"), "Not matching", "Not matching", {}, debug=False
    )
    assert result == (None, [])


def _test_service_ruleset(folder: Folder) -> Ruleset:
    ruleset = Ruleset("ignored_services")
    ruleset.append_rule(
        folder,
        Rule(
            id_="1",
            folder=folder,
            ruleset=ruleset,
            conditions=RuleConditions(
                host_folder=folder.path(),
                host_tags=None,
                host_label_groups=None,
                host_name=["ding"],
                service_description=["Ding"],
                service_label_groups=None,
            ),
            options=RuleOptions(
                disabled=None,
                description="",
                comment="",
                docu_url="",
            ),
            value=True,
        ),
    )
    return ruleset


def test_get_rule_options_from_catalog_value_predefined() -> None:
    disk_value = {
        "properties": {"description": "", "comment": "", "docu_url": "", "disabled": False},
        "conditions": {"type": ("predefined", "my_predef_id")},
    }
    options = rulesets.get_rule_options_from_catalog_value(disk_value)
    assert options.predefined_condition_id == "my_predef_id"


def test_get_rule_options_from_catalog_value_explicit() -> None:
    disk_value = {
        "properties": {"description": "", "comment": "", "docu_url": "", "disabled": False},
        "conditions": {"type": ("explicit", {"folder_path": ""})},
    }
    options = rulesets.get_rule_options_from_catalog_value(disk_value)
    assert options.predefined_condition_id is None


def test_get_rule_options_from_catalog_value_not_a_dict() -> None:
    with pytest.raises(TypeError):
        rulesets.get_rule_options_from_catalog_value("not a dict")


def test_get_rule_options_from_catalog_value_malformed_type_tuple() -> None:
    disk_value = {
        "properties": {"description": "", "comment": "", "docu_url": "", "disabled": False},
        "conditions": {"type": "not-a-tuple"},
    }
    with pytest.raises(TypeError):
        rulesets.get_rule_options_from_catalog_value(disk_value)


def test_get_rule_options_from_catalog_value_unknown_type() -> None:
    disk_value = {
        "properties": {"description": "", "comment": "", "docu_url": "", "disabled": False},
        "conditions": {"type": ("bogus", None)},
    }
    with pytest.raises(TypeError):
        rulesets.get_rule_options_from_catalog_value(disk_value)


@pytest.mark.usefixtures("request_context")
def test_predefined_conditions_allows_id_with_dash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        PredefinedConditionStore,
        "choices",
        lambda self: [("my-condition-1", "My condition")],  # noqa: ARG005
    )

    rulesets._create_rule_conditions_catalog_topic(  # noqa: SLF001
        locked_conditions=None,
        tree=FolderTree(config=HostsAndFoldersConfig.from_config(active_config)),
        rule_spec_name="only_hosts",
        rule_spec_item=None,
        is_service_rule=False,
    )


@pytest.mark.parametrize(
    "service_ids, expected",
    [
        pytest.param(None, None, id="condition not enabled"),
        pytest.param(
            {"value": [{"check_plugin_name": "df", "item": ("exact", "/var")}], "negate": False},
            [{"check_plugin_name": "df", "item": ("exact", "/var")}],
            id="one identity with an item",
        ),
        pytest.param(
            {"value": [{"check_plugin_name": "uptime", "item": ("any", None)}], "negate": False},
            [{"check_plugin_name": "uptime", "item": ("any", None)}],
            id="one identity without an item",
        ),
        pytest.param(
            {"value": [{"check_plugin_name": "df", "item": ("exact", "/var")}], "negate": True},
            {"$nor": [{"check_plugin_name": "df", "item": ("exact", "/var")}]},
            id="negated identity",
        ),
    ],
)
def test_get_rule_conditions_from_catalog_value_service_ids(
    service_ids: object, expected: object
) -> None:
    disk_value = {
        "properties": {"description": "", "comment": "", "docu_url": "", "disabled": False},
        "conditions": {
            "type": ("explicit", {"folder_path": "", "service_ids": service_ids}),
        },
    }
    assert rulesets.get_rule_conditions_from_catalog_value(disk_value).service_id == expected


@pytest.mark.parametrize(
    "service_id",
    [
        pytest.param(None, id="no identity condition"),
        pytest.param([{"check_plugin_name": "df", "item": ("exact", "/var")}], id="one identity"),
        pytest.param(
            {"$nor": [{"check_plugin_name": "uptime", "item": ("any", None)}]},
            id="negated identity",
        ),
    ],
)
def test_rule_conditions_service_id_survives_the_config(service_id: object) -> None:
    config = {"host_folder": "", **({} if service_id is None else {"service_id": service_id})}
    assert (
        RuleConditions.from_config("", config).to_config(rulesets.UseHostFolder.HOST_FOLDER_FOR_UI)
        == config
    )


@pytest.mark.parametrize(
    "rule_spec_name, expected",
    [
        pytest.param("ignored_services", True, id="matched with the identity at hand"),
        pytest.param("clustered_services", False, id="matched without it"),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_service_ids_are_only_offered_where_they_match(rule_spec_name: str, expected: bool) -> None:
    conditions = rulesets.create_explicit_rule_conditions_dict(
        tree=FolderTree(config=HostsAndFoldersConfig.from_config(active_config)),
        rule_spec_name=rule_spec_name,
        rule_spec_item=None,
        is_service_rule=True,
    )
    assert ("service_ids" in conditions.elements) is expected


@pytest.mark.parametrize(
    "service_id",
    [
        pytest.param([{"check_plugin_name": "df", "item": ("exact", "/var")}], id="one identity"),
        pytest.param(
            [
                {"check_plugin_name": "df", "item": ("exact", "/var")},
                {"check_plugin_name": "uptime", "item": ("any", None)},
            ],
            id="two identities, one without an item",
        ),
        pytest.param(
            {"$nor": [{"check_plugin_name": "df", "item": ("exact", "/var")}]},
            id="negated identity",
        ),
    ],
)
@pytest.mark.usefixtures("request_context", "with_admin_login")
def test_the_editor_hands_back_the_identity_condition_it_was_given(
    service_id: ServiceIDConditions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rule has to survive being opened in the editor and saved unchanged"""
    monkeypatch.setattr(
        rulesets,
        "get_check_information_cached",
        lambda debug: {  # noqa: ARG005
            CheckPluginName("df"): {"title": "Filesystem"},
            CheckPluginName("uptime"): {"title": "Uptime"},
        },
    )
    catalog = rulesets.create_rule_conditions_catalog(
        locked_conditions=None,
        tree=FolderTree(config=HostsAndFoldersConfig.from_config(active_config)),
        rule_spec_name="ignored_services",
        rule_spec_item=None,
        is_service_rule=True,
    )

    rendered = RawDiskData(
        {
            "conditions": {
                "type": (
                    "explicit",
                    {
                        "folder_path": "",
                        "service_ids": rulesets.parse_service_ids_for_vue(service_id),
                    },
                )
            }
        }
    )
    saved = get_visitor(catalog, VisitorOptions(migrate_values=False, mask_values=False)).to_disk(
        rendered
    )

    assert rulesets.get_rule_conditions_from_catalog_value(saved).service_id == service_id


@pytest.mark.usefixtures("request_context", "with_admin_login")
def test_a_rule_naming_a_check_plugin_that_is_not_installed_stays_editable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Such a rule has to be saveable, or not even its comment could be changed

    The choices come from an automation.  They are empty when it fails, and they miss a
    plug-in whose extension package was removed.  The editor offers the plug-ins the
    rule already names beside the installed ones, so the rule validates and is written
    back naming the same services.
    """
    monkeypatch.setattr(
        rulesets,
        "get_check_information_cached",
        lambda debug: {},  # noqa: ARG005
    )
    service_id: ServiceIDConditions = [{"check_plugin_name": "df", "item": ("exact", "/var")}]
    catalog = rulesets.create_rule_conditions_catalog(
        locked_conditions=None,
        tree=FolderTree(config=HostsAndFoldersConfig.from_config(active_config)),
        rule_spec_name="ignored_services",
        rule_spec_item=None,
        is_service_rule=True,
        named_identities=service_id,
    )

    rendered = RawDiskData(
        {
            "conditions": {
                "type": (
                    "explicit",
                    {
                        "folder_path": "",
                        "service_ids": rulesets.parse_service_ids_for_vue(service_id),
                    },
                )
            }
        }
    )
    visitor = get_visitor(catalog, VisitorOptions(migrate_values=False, mask_values=False))

    assert visitor.validate(rendered) == []
    assert (
        rulesets.get_rule_conditions_from_catalog_value(visitor.to_disk(rendered)).service_id
        == service_id
    )


@pytest.mark.parametrize(
    "service_id, expected",
    [
        pytest.param(None, False, id="no identity condition"),
        pytest.param([], False, id="empty list names no identity"),
        pytest.param({"$nor": []}, False, id="negated empty list names no identity"),
        pytest.param(
            [{"check_plugin_name": "df", "item": ("exact", "/var")}], True, id="one identity"
        ),
        pytest.param(
            {"$nor": [{"check_plugin_name": "df", "item": ("exact", "/var")}]},
            True,
            id="negated identity",
        ),
    ],
)
def test_rule_conditions_names_a_service_id(
    service_id: ServiceIDConditions | None, expected: bool
) -> None:
    assert RuleConditions(host_folder="", service_id=service_id).names_a_service_id() is expected


@pytest.mark.usefixtures("request_context")
def test_a_management_board_service_can_be_named_by_its_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discovery derives those plug-in names, so no registry lists them"""
    monkeypatch.setattr(
        rulesets,
        "get_check_information_cached",
        lambda debug: {CheckPluginName("df"): {"title": "Filesystem"}},  # noqa: ARG005
    )

    assert [choice.name for choice in rulesets._installed_check_plugin_choices()] == [  # noqa: SLF001
        "df",
        "mgmt_df",
    ]


@pytest.mark.usefixtures("request_context")
def test_a_management_board_plug_in_is_offered_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rulesets,
        "get_check_information_cached",
        lambda debug: {CheckPluginName("mgmt_df"): {"title": "Filesystem"}},  # noqa: ARG005
    )

    assert [choice.name for choice in rulesets._installed_check_plugin_choices()] == ["mgmt_df"]  # noqa: SLF001


@pytest.mark.usefixtures("request_context")
def test_check_plugins_that_cannot_be_read_leave_the_rule_editor_usable(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The automation behind the choices may be broken; the editor still has to render"""

    def raise_(debug: bool) -> Mapping[CheckPluginName, Mapping[str, object]]:  # noqa: ARG001
        raise MKGeneralException("no check information")

    monkeypatch.setattr(rulesets, "get_check_information_cached", raise_)

    assert rulesets._installed_check_plugin_choices() == []  # noqa: SLF001
    assert "no check information" in caplog.text


def _test_service_id_ruleset(folder: Folder) -> Ruleset:
    """A "Disabled services" rule that names one identity and no description"""
    ruleset = Ruleset("ignored_services")
    ruleset.append_rule(
        folder,
        Rule(
            id_="1",
            folder=folder,
            ruleset=ruleset,
            conditions=RuleConditions(
                host_folder=folder.path(),
                host_name=["ding"],
                service_id=[{"check_plugin_name": "df", "item": ("exact", "/var")}],
            ),
            options=RuleOptions(disabled=None, description="", comment="", docu_url=""),
            value=True,
        ),
    )
    return ruleset


@pytest.mark.usefixtures(
    "request_context", "with_admin_login", "mock_analyze_service_rule_matches_automation"
)
def test_analyse_service_ruleset_matches_the_identity_it_is_given() -> None:
    """Setup has to report the rule the monitoring applies, which needs the identity"""
    ruleset = _test_service_id_ruleset(
        folder := FolderTree(config=HostsAndFoldersConfig.from_config(active_config)).root_folder()
    )
    _test_hosts(folder)
    FolderRulesets({ruleset.name: ruleset}, folder=folder).save_folder(
        pprint_value=False, debug=False
    )

    setting, rules = ruleset.analyse_ruleset(
        HostName("ding"),
        "Filesystem /var",
        "Filesystem /var",
        {},
        service_id=("df", "/var"),
        debug=False,
    )
    assert setting is True
    assert [rule.id for _folder, _index, rule in rules] == ["1"]


@pytest.mark.usefixtures(
    "request_context", "with_admin_login", "mock_analyze_service_rule_matches_automation"
)
@pytest.mark.parametrize(
    "service_id",
    [
        pytest.param(None, id="service without an identity"),
        pytest.param(("df", "/home"), id="another item"),
        pytest.param(("mem_linux", "/var"), id="another check plug-in"),
    ],
)
def test_analyse_service_ruleset_does_not_match_another_identity(
    service_id: ServiceID | None,
) -> None:
    ruleset = _test_service_id_ruleset(
        folder := FolderTree(config=HostsAndFoldersConfig.from_config(active_config)).root_folder()
    )
    _test_hosts(folder)
    FolderRulesets({ruleset.name: ruleset}, folder=folder).save_folder(
        pprint_value=False, debug=False
    )

    assert ruleset.analyse_ruleset(
        HostName("ding"),
        "Filesystem /var",
        "Filesystem /var",
        {},
        service_id=service_id,
        debug=False,
    ) == (None, [])
