#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from collections.abc import Iterable, Iterator

import pytest
from pytest import MonkeyPatch
from pytest_mock import MockerFixture

from cmk.ccc.version import Edition
from cmk.gui.config import active_config, Config
from cmk.gui.rule_specs.loader import LoadedRuleSpec
from cmk.gui.rule_specs.registering import register_plugin
from cmk.gui.wato.pages.rulesets import ModeNewRule, RuleConditionRenderer
from cmk.gui.watolib.hosts_and_folders import FolderTree, make_folder_tree
from cmk.gui.watolib.rulesets import RuleConditions
from cmk.gui.watolib.rulespecs import rulespec_group_registry, rulespec_registry
from cmk.ruleset_matcher.conditions import HostOrServiceConditions, ServiceIDConditions
from cmk.ruleset_matcher.matcher import TagConditionNE
from cmk.ruleset_matcher.tags import TagConfig, TagGroupID, TagID
from cmk.rulesets.v1 import Help, Title
from cmk.rulesets.v1.form_specs import Dictionary
from cmk.rulesets.v1.rule_specs import SpecialAgent, Topic
from cmk.web.utils.html import HTML
from tests.testlib.common.utils import reset_registries
from tests.unit.cmk.gui.helpers.setup_mode_test_helper import (
    page_context,
    render_page,
    set_request_vars,
)


@pytest.fixture(name="tag_config")
def fixture_tag_config() -> TagConfig:
    return TagConfig.from_config(
        {
            "aux_tags": [
                {
                    "id": TagID("aux_tag_1"),
                    "topic": "Auxiliary tags",
                    "title": "Auxiliary tag 1",
                }
            ],
            "tag_groups": [
                {
                    "id": TagGroupID("tag_grp_1"),
                    "topic": "Topic 1",
                    "title": "Tag group 1",
                    "tags": [
                        {
                            "aux_tags": [],
                            "id": TagID("grp_1_tg_1"),
                            "title": "Tag 1.1",
                        },
                        {
                            "aux_tags": [],
                            "id": TagID("grp_1_tg_2"),
                            "title": "Tag 1.2",
                        },
                    ],
                },
                {
                    "id": TagGroupID("tag_grp_2"),
                    "topic": "Topic 2",
                    "title": "Tag group 2",
                    "tags": [
                        {
                            "aux_tags": [],
                            "id": TagID("grp_2_tg_1"),
                            "title": "Tag 2.1",
                        },
                        {
                            "aux_tags": [],
                            "id": TagID("grp_2_tg_2"),
                            "title": "Tag 2.2",
                        },
                    ],
                },
                {
                    "id": TagGroupID("tag_grp_3"),
                    "topic": "Topic 3",
                    "title": "Tag group 3",
                    "tags": [
                        {
                            "aux_tags": [],
                            "id": TagID("grp_3_tg_1"),
                            "title": "Tag 3.1",
                        },
                    ],
                },
            ],
        }
    )


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def patch_tag_config(
    request_context: None,  # noqa: ARG001  # Unused fixtures are needed for setup side effects
    monkeypatch: MonkeyPatch,
    tag_config: TagConfig,
) -> Iterable[None]:
    with monkeypatch.context() as m:
        m.setattr(active_config, "tags", tag_config)
        yield


@pytest.fixture(name="tree")
def fixture_tree() -> FolderTree:
    return make_folder_tree(Config())


@pytest.fixture(name="folder_lookup")
def fixture_folder_lookup(mocker: MockerFixture) -> None:
    class MockHost:
        def edit_url(self) -> str:
            return "cached_host_url"

    mocker.patch.object(
        FolderTree,
        "host_cached",
        side_effect=lambda host_name: MockHost() if host_name == "cached_host" else None,
    )


class TestRuleConditionRenderer:
    @pytest.mark.parametrize(
        "taggroup_id, tag_spec, rendered_condition",
        [
            pytest.param(
                "tag_grp_1",
                "grp_1_tg_1",
                HTML.without_escaping("Host tag: Tag group 1 is <b>Tag 1.1</b>"),
                id="grouped tag",
            ),
            pytest.param(
                "tag_grp_1",
                {"$ne": "grp_1_tg_1"},
                HTML.without_escaping("Host tag: Tag group 1 is <b>not</b> <b>Tag 1.1</b>"),
                id="negated grouped tag",
            ),
            pytest.param(
                "aux_tag_1",
                "aux_tag_1",
                HTML.without_escaping("Host has tag <b>Auxiliary tag 1</b>"),
                id="auxiliary tag",
            ),
            pytest.param(
                "aux_tag_1",
                {"$ne": "aux_tag_1"},
                HTML.without_escaping("Host does not have tag <b>Auxiliary tag 1</b>"),
                id="negated auxiliary tag",
            ),
            pytest.param(
                "xyz",
                "a",
                HTML.without_escaping("Unknown tag: Host has the tag <tt>a</tt>"),
                id="unknown tag group",
            ),
            pytest.param(
                "xyz",
                "grp_1_tg_1",
                HTML.without_escaping("Unknown tag: Host has the tag <tt>grp_1_tg_1</tt>"),
                id="unknown tag",
            ),
        ],
    )
    def test_single_tag_condition(
        self,
        taggroup_id: TagGroupID,
        tag_spec: TagID | None | TagConditionNE,
        rendered_condition: HTML,
        tree: FolderTree,
    ) -> None:
        assert (
            RuleConditionRenderer(tree)._single_tag_condition(  # noqa: SLF001
                taggroup_id,
                tag_spec,
            )
            == rendered_condition
        )

    def test_tag_condition(self, tree: FolderTree) -> None:
        assert list(
            RuleConditionRenderer(tree)._tag_conditions(  # noqa: SLF001
                {
                    TagGroupID("tag_grp_1"): {
                        "$or": [
                            TagID("grp_1_tg_1"),
                            TagID("grp_1_tg_2"),
                        ]
                    },
                    TagGroupID("tag_grp_2"): {
                        "$nor": [
                            TagID("grp_2_tg_1"),
                            TagID("grp_2_tg_2"),
                        ]
                    },
                    TagGroupID("tag_grp_3"): TagID("grp_3_tg_1"),
                    TagGroupID("aux_tag_1"): {"$ne": TagID("aux_tag_1")},
                }
            )
        ) == [
            HTML.without_escaping(
                "Host tag: Tag group 1 is <b>Tag 1.1</b> <i>or</i> Host tag: Tag group 1 is <b>Tag 1.2</b>"
            ),
            HTML.without_escaping(
                "Neither Host tag: Tag group 2 is <b>Tag 2.1</b> <i>nor</i> Host tag: Tag group 2 is <b>Tag 2.2</b>"
            ),
            HTML.without_escaping("Host tag: Tag group 3 is <b>Tag 3.1</b>"),
            HTML.without_escaping("Host does not have tag <b>Auxiliary tag 1</b>"),
        ]

    # FIXME: add special case if only one regex is given
    @pytest.mark.parametrize(
        "conditions, expected",
        [
            pytest.param(
                [],
                "This rule does <b>never</b> apply due to an empty list of explicit hosts!",
                id="No conditions",
            ),
            pytest.param(
                ["foo"],
                "Host name is <b>foo</b>",
                id="Single host",
            ),
            pytest.param(
                ["foo", "bar"],
                "Host name is <b>foo</b> or <b>bar</b>",
                id="Two hosts names",
            ),
            pytest.param(
                ["foo", "bar", "baz"],
                "Host name is <b>foo</b>, <b>bar</b> or <b>baz</b>",
                id="Three host names",
            ),
            pytest.param(
                [{"$regex": "f?o"}],
                "Host name matches one of regex <b>f?o</b>",
                id="Single regex",
            ),
            pytest.param(
                [{"$regex": "f?o"}, {"$regex": "b.*r"}],
                "Host name matches one of regex <b>f?o</b> or <b>b.*r</b>",
                id="Two regexes",
            ),
            pytest.param(
                [{"$regex": "f?o"}, "bar"],
                "Host name matches regex <b>f?o</b> or is <b>bar</b>",
                id="Regex and host name",
            ),
            pytest.param(
                [{"$regex": "f?o"}, "bar", {"$regex": "ba.*r"}],
                "Host name matches regex <b>f?o</b>, is <b>bar</b> or matches regex <b>ba.*r</b>",
                id="Regex, host name and regex",
            ),
            pytest.param(
                {"$nor": ["foo"]},
                "Host name is not one of <b>foo</b>",
                id="Negation with single host name",
            ),
            pytest.param(
                {"$nor": ["foo", "bar"]},
                "Host name is not one of <b>foo</b> or <b>bar</b>",
                id="Negation with two host names",
            ),
            pytest.param(
                {"$nor": [{"$regex": "f?o"}]},
                "Host name is not one of regex <b>f?o</b>",
                id="Negation with one regex",
            ),
            pytest.param(
                {"$nor": [{"$regex": "f?o"}, {"$regex": "b.*r"}]},
                "Host name is not one of regex <b>f?o</b> or <b>b.*r</b>",
                id="Negation with two regexes",
            ),
            pytest.param(
                {"$nor": [{"$regex": "f?o"}, "bar", {"$regex": "b.*r"}, "foo"]},
                "Host name does not match regex <b>f?o</b>, is not <b>bar</b>, does not match regex <b>b.*r</b> or is not <b>foo</b>",
                id="Negation with regex, host name and regex",
            ),
            pytest.param(
                ["cached_host"],
                'Host name is <b><a href="cached_host_url">cached_host</a></b>',
                id="Host with folder hint",
            ),
            pytest.param(
                [{"$regex": "f?o"}, "cached_host"],
                'Host name matches regex <b>f?o</b> or is <b><a href="cached_host_url">cached_host</a></b>',
                id="Regex and host with folder hint",
            ),
        ],
    )
    @pytest.mark.usefixtures("folder_lookup")
    def test_render_host_condition_text(
        self, conditions: HostOrServiceConditions, expected: str, tree: FolderTree
    ) -> None:
        assert RuleConditionRenderer(tree)._render_host_condition_text(  # noqa: SLF001
            conditions
        ) == HTML.without_escaping(expected)

    @pytest.mark.parametrize(
        "conditions, exception",
        [
            pytest.param(
                {"$nor": []},
                IndexError,
                id="FIXME: Negation expects at least one condition",
            ),
            pytest.param(
                {"$nor": [{"foo": "bar"}]},
                ValueError,
                id="Unsupported key in nested dict (mypy should warn)",
            ),
            pytest.param(
                {"foo": []},
                ValueError,
                id="Unsupported key in dict (mypy should warn)",
            ),
        ],
    )
    @pytest.mark.usefixtures("folder_lookup")
    def test_render_host_condition_text_raises(
        self, conditions: HostOrServiceConditions, exception: type[Exception], tree: FolderTree
    ) -> None:
        with pytest.raises(exception):
            assert RuleConditionRenderer(tree)._render_host_condition_text(conditions)  # noqa: SLF001

    @pytest.mark.usefixtures("folder_lookup")
    def test_render_host_condition_text_wildcard_host_spec(self, tree: FolderTree) -> None:
        # Host specs in rule conditions can contain wildcards (e.g. "AP-SEDE-TCOTILLAS*"),
        # but HostName() rejects them. Ensure this is rendered gracefully instead of crashing.
        result = RuleConditionRenderer(tree)._render_host_condition_text(["AP-SEDE-TCOTILLAS*"])  # noqa: SLF001
        assert result == HTML.without_escaping("Host name is <b>AP-SEDE-TCOTILLAS*</b>")

    @pytest.mark.parametrize(
        "item_type, item_name, conditions, expected",
        [
            pytest.param(
                "foo",
                "bar",
                None,
                [],
                id="conditions is None",
            ),
            pytest.param(
                None,
                "foo",
                [],
                [],
                id="item_type is None",
            ),
            pytest.param(
                "",
                "foo",
                [],
                [],
                id="item_type is empty",
            ),
            pytest.param(
                "service",
                "foo",
                [],
                [HTML.without_escaping("Does not match any service")],
                id="item_type and item_name without conditions",
            ),
            pytest.param(
                "service",
                "foo",
                ["bar"],
                [HTML.without_escaping("Service name is <b>bar</b>")],
                id="item_type and item_name without conditions",
            ),
            pytest.param(
                "item",
                "foo",
                ["bar"],
                [HTML.without_escaping("foo is <b>bar</b>")],
                id="item with one name",
            ),
            pytest.param(
                "item",
                "foo",
                ["bar", "baz"],
                [HTML.without_escaping("foo is <b>bar</b> or <b>baz</b>")],
                id="item with two names",
            ),
            pytest.param(
                "service",
                "foo",
                [{"$regex": "b?r"}, "baz"],
                [
                    HTML.without_escaping(
                        "Service name begins with <b>b?r</b> or begins with <b>baz</b>"
                    )
                ],
                id="service with one regex and one name",
            ),
            pytest.param(
                "service",
                "foo",
                [{"$regex": "b?r"}, {"$regex": "b.*z"}],
                [HTML.without_escaping("Service name begins with <b>b?r</b> or <b>b.*z</b>")],
                id="service with two regexes",
            ),
            pytest.param(
                "item",
                "foo",
                {"$nor": ["bar"]},
                [HTML.without_escaping("foo is not <b>bar</b>")],
                id="negated item with one name",
            ),
            pytest.param(
                "item",
                "foo",
                {"$nor": [{"$regex": "b?z"}]},
                [HTML.without_escaping("foo does not begin with <b>b?z</b>")],
                id="negated item with one regex",
            ),
            pytest.param(
                "item",
                "foo",
                {"$nor": ["bar", "baz"]},
                [HTML.without_escaping("foo is not <b>bar</b> or <b>baz</b>")],
                id="negated item with two names",
            ),
            pytest.param(
                "item",
                "foo",
                {"$nor": ["bar", {"$regex": "b?z"}, "bam"]},
                [
                    HTML.without_escaping(
                        "foo begins not with <b>bar</b>, begins not with <b>b?z</b> or begins not with <b>bam</b>"
                    )
                ],
                id="negated item with two names and one regex",
            ),
            pytest.param(
                "item",
                "foo",
                {"$nor": [{"$regex": "f.*o"}, {"$regex": "b?z"}]},
                [HTML.without_escaping("foo does not begin with <b>f.*o</b> or <b>b?z</b>")],
                id="negated item with two regexes",
            ),
            pytest.param(
                "service",
                "foo",
                [{"$regex": r"^foo.*$"}],
                [HTML.without_escaping("Service name is <b>^foo.*</b>")],
                id="service regex with plain end anchor",
            ),
            pytest.param(
                "service",
                "foo",
                [{"$regex": r"^File permissions.*\$$"}],
                [HTML.without_escaping(r"Service name is <b>^File permissions.*\$</b>")],
                id="service regex with escaped dollar before end anchor",
            ),
            pytest.param(
                "service",
                "foo",
                [{"$regex": r"^File permissions.*\$"}],
                [HTML.without_escaping(r"Service name begins with <b>^File permissions.*\$</b>")],
                id="service regex with escaped dollar and no end anchor",
            ),
            pytest.param(
                "service",
                "foo",
                [{"$regex": "^foo$"}, {"$regex": "^bar$"}],
                [HTML.without_escaping("Service name is <b>^foo</b> or <b>^bar</b>")],
                id="service with two anchored regexes",
            ),
            pytest.param(
                "service",
                "foo",
                [{"$regex": "^foo$"}, {"$regex": "^bar"}],
                [HTML.without_escaping("Service name is <b>^foo</b> or begins with <b>^bar</b>")],
                id="service with mixed anchored and unanchored regexes",
            ),
            pytest.param(
                "service",
                "foo",
                {"$nor": [{"$regex": "^foo$"}, {"$regex": "^bar"}]},
                [
                    HTML.without_escaping(
                        "Service name is not <b>^foo</b> or begins not with <b>^bar</b>"
                    )
                ],
                id="negated service with mixed anchored and unanchored regexes",
            ),
        ],
    )
    def test_service_conditions(
        self,
        item_type: str | None,
        item_name: str | None,
        conditions: HostOrServiceConditions | None,
        expected: list[HTML],
        tree: FolderTree,
    ) -> None:
        assert (
            list(RuleConditionRenderer(tree)._service_conditions(item_type, item_name, conditions))  # noqa: SLF001
            == expected
        )

    @pytest.mark.parametrize(
        "pattern, expected",
        [
            pytest.param("foo$", True, id="plain end anchor"),
            pytest.param("^foo.*$", True, id="regex with end anchor"),
            pytest.param("foo", False, id="no dollar"),
            pytest.param("", False, id="empty string"),
            pytest.param("$", True, id="only dollar"),
            pytest.param(r"foo\$", False, id="escaped dollar"),
            pytest.param(r"foo\\$", True, id="double backslash then anchor"),
            pytest.param(r"foo\\\$", False, id="triple backslash then escaped dollar"),
            pytest.param(r"\$$", True, id="escaped dollar followed by anchor"),
        ],
    )
    def test_has_regex_end_anchor(self, pattern: str, expected: bool) -> None:
        assert RuleConditionRenderer._has_regex_end_anchor(pattern) == expected  # noqa: SLF001

    @pytest.mark.parametrize(
        "pattern, expected",
        [
            pytest.param("foo$", "foo", id="strips plain end anchor"),
            pytest.param("^foo.*$", "^foo.*", id="strips anchor from full regex"),
            pytest.param("foo", "foo", id="no dollar unchanged"),
            pytest.param("", "", id="empty string unchanged"),
            pytest.param("$", "", id="only dollar stripped"),
            pytest.param(r"foo\$", r"foo\$", id="escaped dollar not stripped"),
            pytest.param(r"foo\\$", r"foo\\", id="double backslash then anchor stripped"),
            pytest.param(r"foo\\\$", r"foo\\\$", id="triple backslash escaped dollar not stripped"),
            pytest.param(r"\$$", r"\$", id="escaped dollar before anchor: only anchor stripped"),
        ],
    )
    def test_strip_regex_end_anchor(self, pattern: str, expected: str) -> None:
        assert RuleConditionRenderer._strip_regex_end_anchor(pattern) == expected  # noqa: SLF001

    @pytest.mark.parametrize(
        "conditions, expected",
        [
            pytest.param(None, [], id="no identity condition"),
            pytest.param([], [], id="empty list names no identity"),
            pytest.param({"$nor": []}, [], id="negated empty list names no identity"),
            pytest.param(
                [{"check_plugin_name": "df", "item": ("exact", "/var")}],
                [HTML.without_escaping("Service identity is <b>df</b> with item <b>/var</b>")],
                id="one identity with an item",
            ),
            pytest.param(
                [{"check_plugin_name": "uptime", "item": ("any", None)}],
                [HTML.without_escaping("Service identity is <b>uptime</b> with any item")],
                id="one identity naming any item",
            ),
            pytest.param(
                [
                    {"check_plugin_name": "df", "item": ("exact", "/var")},
                    {"check_plugin_name": "df", "item": ("exact", "/home")},
                    {"check_plugin_name": "uptime", "item": ("any", None)},
                ],
                [
                    HTML.without_escaping(
                        "Service identity is <b>df</b> with item <b>/var</b>,"
                        " <b>df</b> with item <b>/home</b>"
                        " or <b>uptime</b> with any item"
                    )
                ],
                id="three identities",
            ),
            pytest.param(
                {"$nor": [{"check_plugin_name": "df", "item": ("exact", "/var")}]},
                [HTML.without_escaping("Service identity is not <b>df</b> with item <b>/var</b>")],
                id="negated identity",
            ),
        ],
    )
    def test_service_id_conditions(
        self,
        conditions: ServiceIDConditions | None,
        expected: list[HTML],
        tree: FolderTree,
    ) -> None:
        assert list(RuleConditionRenderer(tree)._service_id_conditions(conditions)) == expected  # noqa: SLF001

    def test_disabled_services_renders_its_identity_conditions(self, tree: FolderTree) -> None:
        assert list(
            RuleConditionRenderer(tree).render(
                rulespec_registry["ignored_services"],
                RuleConditions(
                    host_folder="",
                    service_id=[{"check_plugin_name": "uptime", "item": ("any", None)}],
                ),
            )
        ) == [HTML.without_escaping("Service identity is <b>uptime</b> with any item")]


@pytest.fixture(name="special_agent_with_form_help")
def fixture_special_agent_with_form_help() -> Iterator[str]:
    with reset_registries([rulespec_registry]), reset_registries([rulespec_group_registry]):
        register_plugin(
            rulespec_registry,
            LoadedRuleSpec(
                rule_spec=SpecialAgent(
                    name="form_help_test",
                    title=Title("Form help test"),
                    topic=Topic.GENERAL,
                    parameter_form=lambda: Dictionary(
                        elements={}, help_text=Help("Help of the rule set value")
                    ),
                ),
                edition_only=Edition.COMMUNITY,
            ),
            debug=True,
        )
        yield "special_agents:form_help_test"


@pytest.mark.usefixtures("with_admin_login", "frontend_vue_manifest", "patch_theme")
def test_new_rule_page_shows_the_help_of_the_value_only_once(
    test_edition: Edition, special_agent_with_form_help: str
) -> None:
    set_request_vars(varname=special_agent_with_form_help, _new_dflt_rule="SET")
    mode = ModeNewRule(test_edition, page_context(active_config))

    page = render_page(mode, active_config)

    assert page.count("Help of the rule set value") == 1
