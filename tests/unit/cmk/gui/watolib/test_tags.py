#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from collections.abc import Iterator, Mapping

import pytest
from pytest_mock import MockerFixture

import cmk.gui.nagvis._hosttags
from cmk.ccc.site import SiteId
from cmk.gui.config import Config, get_default_config, make_config_object
from cmk.gui.logged_in import user
from cmk.gui.watolib.hosts_and_folders import FolderTree
from cmk.gui.watolib.pending_changes import NoopPendingChangesStore, PendingChanges
from cmk.gui.watolib.rulesets import (
    AllRulesets,
    FolderRulesets,
    Rule,
    RuleConditions,
    RuleOptions,
    Ruleset,
)
from cmk.gui.watolib.tags import (
    ABCTagGroupOperation,
    change_host_tags,
    OperationRemoveTagGroup,
    OperationReplaceGroupedTags,
    TagCleanupMode,
    TagConfigFile,
)
from cmk.gui.watolib.utils import multisite_dir
from cmk.livestatus_client import SiteConfigurations
from cmk.ruleset_matcher import tags
from cmk.ruleset_matcher.matcher import TagCondition
from cmk.ruleset_matcher.tags import TagGroupID, TagID


def _noop_pending_changes() -> PendingChanges:
    return PendingChanges(
        activation_sites=SiteConfigurations({}),
        local_site=SiteId("NO_SITE"),
        acting_user=None,
        store=NoopPendingChangesStore(),
        hooks=(),
    )


def _tag_test_cfg() -> Mapping[str, object]:
    return {
        "tag_groups": [
            {
                "id": "criticality",
                "title": "Criticality",
                "tags": [
                    {"id": "prod", "title": "Productive system", "aux_tags": ["bla"]},
                    {"id": "critical", "title": "Business critical", "aux_tags": []},
                    {"id": "test", "title": "Test system", "aux_tags": []},
                    {
                        "id": "offline",
                        "title": "Do not monitor this host",
                        "aux_tags": [],
                    },
                ],
            },
            {
                "id": "networking",
                "title": "Networking Segment",
                "tags": [
                    {
                        "id": "lan",
                        "title": "Local network (low latency)",
                        "aux_tags": [],
                    },
                    {"id": "wan", "title": "WAN (high latency)", "aux_tags": []},
                    {
                        "id": "dmz",
                        "title": "DMZ (low latency, secure access)",
                        "aux_tags": [],
                    },
                ],
            },
        ],
        "aux_tags": [{"id": "bla", "title": "bläää"}],
    }


@pytest.fixture()
def test_cfg() -> Iterator[tags.TagConfig]:
    multisite_dir().mkdir(parents=True, exist_ok=True)
    tags_mk = multisite_dir() / "tags.mk"
    hosttags_mk = multisite_dir() / "hosttags.mk"

    with tags_mk.open("w", encoding="utf-8") as f:
        f.write(
            """# Created by WATO
# encoding: utf-8

wato_tags = %s
"""
            % repr(_tag_test_cfg())
        )

    with hosttags_mk.open("w", encoding="utf-8") as f:
        f.write("")

    cfg = tags.TagConfig.from_config(TagConfigFile().load_for_reading())

    yield cfg

    if tags_mk.exists():
        tags_mk.unlink()


def test_tag_config_load(test_cfg: tags.TagConfig) -> None:
    assert len(test_cfg.tag_groups) == 2
    assert len(test_cfg.aux_tag_list.get_tags()) == 1


@pytest.mark.usefixtures("test_cfg")
def test_tag_config_save(mocker: MockerFixture) -> None:
    export_mock = mocker.patch.object(cmk.gui.nagvis._hosttags, "export_hosttags_to_php")  # noqa: SLF001

    config_file = TagConfigFile()
    base_config_mock = mocker.patch.object(config_file, "_save_base_config")

    cfg = tags.TagConfig()
    cfg.insert_tag_group(
        tags.TagGroup.from_config(
            {
                "id": TagGroupID("tgid2"),
                "topic": "Topics",
                "title": "titlor",
                "tags": [{"id": TagID("tgid2"), "title": "tagid2", "aux_tags": []}],
            }
        )
    )
    config_file.save(cfg.get_dict_format(), pprint_value=False)

    export_mock.assert_called_once()
    base_config_mock.assert_called_once()

    cfg = tags.TagConfig.from_config(config_file.load_for_reading())
    assert len(cfg.tag_groups) == 1
    assert cfg.tag_groups[0].id == "tgid2"


@pytest.fixture(name="config")
def fixture_config(test_cfg: tags.TagConfig) -> Config:
    raw_config = get_default_config()
    raw_config["wato_tags"] = test_cfg.get_dict_format()
    raw_config["tags"] = tags.get_effective_tag_config(raw_config["wato_tags"])
    return make_config_object(raw_config)


@pytest.mark.usefixtures("with_admin_login")
def test_change_host_tags_removes_tag_group_from_folder(tree: FolderTree) -> None:
    """A tag group explicitly set on a folder must be removable

    The removal has to be persisted, so the folder is re-read from disk here.
    """
    tree.root_folder().create_subfolder(
        "test_tag_group_removal",
        title="Test tag group removal",
        attributes={"tag_criticality": TagID("test")},
        pprint_value=False,
        pending_changes=_noop_pending_changes(),
        acting_user=user,
    )

    affected_folders, affected_hosts, _affected_rulesets = change_host_tags(
        tree,
        OperationRemoveTagGroup(TagGroupID("criticality")),
        TagCleanupMode.REMOVE,
        pprint_value=False,
        debug=False,
        pending_changes=_noop_pending_changes(),
    )

    assert [folder.name() for folder in affected_folders] == ["test_tag_group_removal"]
    assert not affected_hosts

    tree.invalidate_caches()
    assert "tag_criticality" not in tree.folder("test_tag_group_removal").attributes


def _save_networking_rule(tree: FolderTree, condition: TagCondition) -> None:
    folder = tree.root_folder()
    ruleset = Ruleset("only_hosts")
    ruleset.append_rule(
        folder,
        Rule(
            id_="1",
            folder=folder,
            ruleset=ruleset,
            conditions=RuleConditions(
                host_folder=folder.path(),
                host_tags={TagGroupID("networking"): condition},
                host_label_groups=None,
                host_name=None,
                service_description=None,
                service_label_groups=None,
            ),
            options=RuleOptions(disabled=None, description="", comment="", docu_url=""),
            value=True,
        ),
    )
    FolderRulesets({ruleset.name: ruleset}, folder=folder).save_folder(
        pprint_value=False, debug=False
    )


def _networking_conditions(tree: FolderTree) -> list[TagCondition | None]:
    return [
        rule.conditions.host_tags.get(TagGroupID("networking"))
        for _folder, _index, rule in AllRulesets.load_all_rulesets(tree)
        .get("only_hosts")
        .get_rules()
    ]


@pytest.mark.usefixtures("with_admin_login")
@pytest.mark.parametrize(
    "condition",
    [
        pytest.param({"$or": [TagID("lan"), TagID("wan")]}, id="one of"),
        pytest.param({"$nor": [TagID("lan"), TagID("wan")]}, id="none of"),
    ],
)
def test_change_host_tags_finds_tag_in_list_condition(
    tree: FolderTree, condition: TagCondition
) -> None:
    _save_networking_rule(tree, condition)

    _affected_folders, _affected_hosts, affected_rulesets = change_host_tags(
        tree,
        OperationReplaceGroupedTags(
            TagGroupID("networking"), remove_tag_ids=[TagID("lan")], replace_tag_ids={}
        ),
        TagCleanupMode.CHECK,
        pprint_value=False,
        debug=False,
        pending_changes=_noop_pending_changes(),
    )

    assert [ruleset.name for ruleset in affected_rulesets] == ["only_hosts"]


@pytest.mark.usefixtures("with_admin_login")
@pytest.mark.parametrize(
    "condition, replace_tag_ids, mode, expected",
    [
        pytest.param(
            {"$or": [TagID("lan"), TagID("wan")]},
            {},
            TagCleanupMode.DELETE,
            [{"$or": [TagID("wan")]}],
            id="remove from one of",
        ),
        pytest.param(
            {"$nor": [TagID("lan"), TagID("wan")]},
            {TagID("lan"): TagID("dmz")},
            TagCleanupMode.DELETE,
            [{"$nor": [TagID("dmz"), TagID("wan")]}],
            id="rename in none of",
        ),
        pytest.param(
            {"$or": [TagID("lan")]},
            {},
            TagCleanupMode.DELETE,
            [],
            id="emptied one of deletes rule",
        ),
        pytest.param(
            {"$or": [TagID("lan")]},
            {},
            TagCleanupMode.REMOVE,
            [None],
            id="emptied one of drops condition",
        ),
        pytest.param(
            {"$nor": [TagID("lan")]},
            {},
            TagCleanupMode.DELETE,
            [None],
            id="emptied none of drops condition",
        ),
    ],
)
def test_change_host_tags_updates_list_condition(
    tree: FolderTree,
    condition: TagCondition,
    replace_tag_ids: dict[TagID | None, TagID],
    mode: TagCleanupMode,
    expected: list[TagCondition | None],
) -> None:
    _save_networking_rule(tree, condition)

    change_host_tags(
        tree,
        OperationReplaceGroupedTags(
            TagGroupID("networking"),
            remove_tag_ids=[] if replace_tag_ids else [TagID("lan")],
            replace_tag_ids=replace_tag_ids,
        ),
        mode,
        pprint_value=False,
        debug=False,
        pending_changes=_noop_pending_changes(),
    )

    assert _networking_conditions(tree) == expected


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param(OperationRemoveTagGroup(TagGroupID("criticality")), id="tag group removed"),
        pytest.param(
            OperationReplaceGroupedTags(
                TagGroupID("criticality"),
                remove_tag_ids=[],
                replace_tag_ids={TagID("prod"): TagID("test")},
            ),
            id="tag replaced",
        ),
    ],
)
@pytest.mark.usefixtures("with_admin_login")
def test_change_host_tags_keeps_the_other_conditions_of_a_rule(
    tree: FolderTree,
    operation: ABCTagGroupOperation | OperationReplaceGroupedTags,
) -> None:
    """Rewriting the tag conditions of a rule must not drop its remaining conditions"""
    folder = tree.root_folder()
    ruleset = Ruleset("ignored_services")
    ruleset.append_rule(
        folder,
        Rule(
            id_="1",
            folder=folder,
            ruleset=ruleset,
            conditions=RuleConditions(
                host_folder=folder.path(),
                host_tags={TagGroupID("criticality"): TagID("prod")},
                service_id=[{"check_plugin_name": "uptime", "item": ("any", None)}],
            ),
            options=RuleOptions(disabled=None, description="", comment="", docu_url=""),
            value=True,
        ),
    )
    FolderRulesets({ruleset.name: ruleset}, folder=folder).save_folder(
        pprint_value=False, debug=False
    )

    change_host_tags(
        tree,
        operation,
        TagCleanupMode.REMOVE,
        pprint_value=False,
        debug=False,
        pending_changes=_noop_pending_changes(),
    )

    tree.invalidate_caches()
    (_folder, _index, rule) = (
        AllRulesets.load_all_rulesets(tree).get("ignored_services").get_rules()[0]
    )
    assert rule.conditions.service_id == [{"check_plugin_name": "uptime", "item": ("any", None)}]
