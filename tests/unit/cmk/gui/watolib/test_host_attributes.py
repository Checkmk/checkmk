#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator, Mapping

import pytest

import cmk.gui.watolib.host_attributes as attrs
from cmk.ccc.hostaddress import HostAddress, HostName
from cmk.ccc.site import omd_site
from cmk.gui.config import active_config, Config
from cmk.gui.http import request
from cmk.gui.type_defs import CustomHostAttrSpec
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.watolib.builtin_attributes import HostAttributeLabels, HostAttributeLockedBy
from cmk.gui.watolib.host_attributes import all_host_attributes
from cmk.ruleset_matcher.tags import TagGroup, TagGroupID, TagID
from cmk.rulesets.v1 import Help, Title
from tests.unit.cmk.gui.compare_html import click_handling, ts_function_call
from tests.unit.cmk.gui.helpers.host_attributes_test_helper import BASE_EXPECTED_ATTRIBUTES


@pytest.mark.usefixtures("load_config")
def test_registered_host_attributes() -> None:
    names = all_host_attributes(
        active_config.wato_host_attrs, active_config.tags.get_tag_groups_by_topic()
    ).keys()

    expected_attributes = {
        **BASE_EXPECTED_ATTRIBUTES,
    }

    assert sorted(expected_attributes.keys()) == sorted(names)

    for attr in all_host_attributes(
        active_config.wato_host_attrs, active_config.tags.get_tag_groups_by_topic()
    ).values():
        spec = expected_attributes[attr.name()]

        # assert spec["class_name"] == attr_class.__name__

        attr_topic = attr.topic()
        assert spec["topic"] == attr_topic.title, attr.name()
        assert spec["show_in_table"] == attr.show_in_table()
        assert spec["show_in_folder"] == attr.show_in_folder()
        assert spec["show_in_host_search"] == attr.show_in_host_search()
        assert spec["show_in_form"] == attr.show_in_form()
        assert spec["show_inherited_value"] == attr.show_inherited_value()
        assert spec["depends_on_tags"] == attr.depends_on_tags()
        assert spec["depends_on_roles"] == attr.depends_on_roles()
        assert spec["editable"] == attr.editable()
        assert spec["from_config"] == attr.from_config()
        # Both default to something derivable, so only an attribute that opts out has to say so.
        assert spec.get("show_in_bulk_edit", True) == attr.show_in_bulk_edit(), attr.name()
        assert spec.get("show_in_host_cleanup", spec["editable"]) == attr.show_in_host_cleanup(), (
            attr.name()
        )


def test_legacy_register_rulegroup_with_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(attrs, "host_attribute_registry", attrs.HostAttributeRegistry())

    config = Config()
    assert "lat" not in all_host_attributes(
        config.wato_host_attrs, config.tags.get_tag_groups_by_topic()
    )

    attrs.declare_host_attribute(
        attrs.NagiosTextAttribute(
            "lat",
            "_LAT",
            "Latitude",
            "Latitude",
        ),
    )

    attr = all_host_attributes(config.wato_host_attrs, config.tags.get_tag_groups_by_topic())["lat"]
    assert isinstance(attr, attrs.ABCHostAttributeNagiosText)
    assert attr.show_in_table() is True
    assert attr.show_in_folder() is True
    assert attr.show_in_host_search() is True
    assert attr.show_in_form() is True
    assert attr.topic().ident == attrs.HOST_ATTRIBUTE_TOPIC_BASIC_SETTINGS.ident
    assert attr.depends_on_tags() == []
    assert attr.depends_on_roles() == []
    assert attr.editable() is True
    assert attr.show_inherited_value() is True
    assert attr.may_edit() is True
    assert attr.from_config() is False


def test_legacy_register_rulegroup_without_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(attrs, "host_attribute_registry", attrs.HostAttributeRegistry())

    config = Config()
    assert "lat" not in all_host_attributes(
        config.wato_host_attrs, config.tags.get_tag_groups_by_topic()
    )

    attrs.declare_host_attribute(
        attrs.NagiosTextAttribute(
            "lat",
            "_LAT",
            "Latitude",
            "Latitude",
        ),
        show_in_table=False,
        show_in_folder=False,
        show_in_host_search=False,
        topic="Xyz",
        show_in_form=False,
        depends_on_tags=["xxx"],
        depends_on_roles=["guest"],
        editable=False,
        show_inherited_value=False,
        may_edit=lambda: False,
        from_config=True,
    )

    topic = attrs.host_attribute_topic_registry["xyz"]
    assert topic.title == "Xyz"
    assert topic.sort_index == 80

    attr = all_host_attributes(config.wato_host_attrs, config.tags.get_tag_groups_by_topic())["lat"]
    assert isinstance(attr, attrs.ABCHostAttributeNagiosText)
    assert attr.show_in_table() is False
    assert attr.show_in_folder() is False
    assert attr.show_in_host_search() is False
    assert attr.show_in_form() is False

    assert attr.topic().title == "Xyz"
    assert attr.depends_on_tags() == ["xxx"]
    assert attr.depends_on_roles() == ["guest"]
    assert attr.editable() is False
    assert attr.show_inherited_value() is False
    assert attr.may_edit() is False
    assert attr.from_config() is True


@pytest.mark.usefixtures("load_config")
@pytest.mark.parametrize(
    "for_what",
    [
        "host",
        "cluster",
        "host_search",
        "bulk",
    ],
)
def test_host_attribute_topics(for_what: str) -> None:
    expected = [
        ("basic", "Basic settings"),
        ("address", "Network address"),
        ("monitoring_agents", "Monitoring agents"),
        ("custom_attributes", "Custom attributes"),
        ("management_board", "Management board"),
    ]
    if for_what in ("host", "cluster"):
        expected.append(("relations", "Related hosts"))
    expected.append(("meta_data", "Creation / Locking"))

    assert (
        attrs.sorted_host_attribute_topics(
            all_host_attributes(
                active_config.wato_host_attrs, active_config.tags.get_tag_groups_by_topic()
            ),
            for_what=for_what,
            new=False,
        )
        == expected
    )


@pytest.mark.usefixtures("load_config")
def test_host_attribute_topics_for_folders() -> None:
    assert attrs.sorted_host_attribute_topics(
        all_host_attributes(
            active_config.wato_host_attrs, active_config.tags.get_tag_groups_by_topic()
        ),
        "folder",
        new=False,
    ) == [
        ("basic", "Basic settings"),
        ("address", "Network address"),
        ("monitoring_agents", "Monitoring agents"),
        ("custom_attributes", "Custom attributes"),
        ("network_scan", "Network scan"),
        ("management_board", "Management board"),
        ("meta_data", "Creation / Locking"),
    ]


@pytest.mark.usefixtures("load_config")
@pytest.mark.parametrize(
    "for_what",
    [
        "host",
        "cluster",
        "folder",
        "host_search",
        "bulk",
    ],
)
@pytest.mark.parametrize("new", [True, False])
def test_host_attributes(for_what: str, new: bool) -> None:
    topics = {
        "basic": [
            "alias",
            "site",
            "contactgroups",
            "parents",
        ],
        "address": [
            "tag_address_family",
            "ipaddress",
            "ipv6address",
            "additional_ipv4addresses",
            "additional_ipv6addresses",
        ],
        "monitoring_agents": [
            "tag_agent",
            "tag_snmp_ds",
            "snmp_community",
            "tag_piggyback",
        ],
        "management_board": [
            "management_protocol",
            "management_address",
            "management_snmp_community",
            "management_ipmi_credentials",
        ],
        "meta_data": [
            "meta_data",
            "locked_by",
            "locked_attributes",
            "inventory_failed",
        ],
        "custom_attributes": [
            "labels",
            "waiting_for_discovery",
        ],
    }

    if for_what in ("host", "cluster"):
        topics["relations"] = ["relations"]

    if for_what == "folder":
        topics["network_scan"] = [
            "network_scan",
            "network_scan_result",
        ]

    if new:
        del topics["meta_data"]

    host_attributes = all_host_attributes(
        active_config.wato_host_attrs, active_config.tags.get_tag_groups_by_topic()
    )
    current_topics = attrs.sorted_host_attribute_topics(host_attributes, for_what, new)

    assert sorted(topics.keys()) == sorted(dict(current_topics).keys())

    for topic_id, _title in current_topics:
        names = [a.name() for a in attrs.sorted_host_attributes_by_topic(host_attributes, topic_id)]
        assert names == topics.get(topic_id, []), (
            "Expected attributes not specified for topic %r" % topic_id
        )


def test_custom_host_attribute_has_form_spec() -> None:
    custom_host_attribute = CustomHostAttrSpec(
        type="TextAscii",
        name="custom_attr",
        title="Custom Attribute",
        help="Custom attribute for testing",
        topic="Custom topic",
        add_custom_macro=False,
        show_in_table=None,
    )

    all_attributes = all_host_attributes([custom_host_attribute], [])

    attr = all_attributes["custom_attr"]
    assert isinstance(attr, attrs.ABCHostAttributeValueSpec)
    fs = attr.form_spec()
    assert fs.title == Title("Custom Attribute")
    assert fs.help_text == Help("Custom attribute for testing")


@pytest.mark.usefixtures("load_config")
@pytest.mark.parametrize(
    "name, expected",
    [
        pytest.param("customer", True, id="macro set in ultimatemt"),
        pytest.param("Customer", True, id="macros are case insensitive"),
        pytest.param("tags", True, id="macro"),
        pytest.param("address_family", True, id="macro"),
        pytest.param("addresses_4_1", True, id="numbered macro"),
        pytest.param("_TAG_foo", True, id="tag macro prefix"),
        pytest.param("_label_foo", True, id="label macro prefix"),
        pytest.param("nodeips", True, id="cluster macro"),
        pytest.param("alias", True, id="registered built-in attribute"),
        pytest.param("meta_data", True, id="unregistered built-in attribute"),
        pytest.param("tag_agent", True, id="built-in tag group"),
        pytest.param("tag_criticality", True, id="configured tag group"),
        pytest.param("my_customer", False, id="not reserved"),
        pytest.param("serial", False, id="not reserved"),
        pytest.param("ALIAS", False, id="attribute names are case sensitive"),
    ],
)
def test_is_reserved_custom_host_attribute_name(name: str, expected: bool) -> None:
    assert (
        attrs.is_reserved_custom_host_attribute_name(
            name, active_config.tags.get_tag_groups_by_topic()
        )
        is expected
    )


def test_registered_host_attributes_are_reserved_in_all_editions() -> None:
    """Custom host attribute names must be reserved independent of the edition

    Attributes that are only registered in some editions have to be part of BuiltInHostAttributes.
    Otherwise a custom host attribute could be created in one edition that clashes with a built-in
    attribute of another edition.
    """
    assert set(attrs.host_attribute_registry) <= set(attrs.BuiltInHostAttributes.__annotations__)


@pytest.mark.parametrize(
    "show_in_table, expected",
    [
        pytest.param(True, True, id="enabled"),
        pytest.param(False, False, id="disabled"),
        pytest.param(None, False, id="unset defaults to hidden"),
    ],
)
def test_custom_host_attribute_threads_show_in_table(
    show_in_table: bool | None, expected: bool
) -> None:
    custom_host_attribute = CustomHostAttrSpec(
        type="TextAscii",
        name="custom_attr",
        title="Custom Attribute",
        help="Custom attribute for testing",
        topic="custom_attributes",
        add_custom_macro=False,
        show_in_table=show_in_table,
    )

    attr = all_host_attributes([custom_host_attribute], [])["custom_attr"]

    assert attr.show_in_table() is expected


@pytest.mark.parametrize(
    "crit, value, expected",
    [
        pytest.param({"dc": "MM"}, {"dc": "MM"}, True, id="exact match"),
        pytest.param({"dc": "MM"}, {"dc": "MG"}, False, id="same key, different value"),
        pytest.param({"dc": "MM"}, {"dc": "MM", "os": "linux"}, True, id="superset matches"),
        pytest.param({"dc": "MM"}, {}, False, id="missing key"),
        pytest.param({}, {"dc": "MM"}, True, id="empty criteria matches all"),
    ],
)
def test_host_attribute_labels_filter_matches(
    crit: dict[str, str], value: dict[str, str], expected: bool
) -> None:
    assert HostAttributeLabels().filter_matches(crit, value, HostName("host")) is expected


def _collect_host_attributes(stored: attrs.HostAttributes | None) -> attrs.HostAttributes:
    return attrs.collect_attributes(
        all_host_attributes(
            active_config.wato_host_attrs, active_config.tags.get_tag_groups_by_topic()
        ),
        "host",
        new=False,
        validation_config=Config(),
        stored=stored,
    )


@pytest.mark.usefixtures("request_context", "load_config")
def test_collect_attributes_keeps_a_stored_attribute_the_form_does_not_offer() -> None:
    """The dialog forces the entry of an attribute nobody may edit, so its checkbox is submitted
    and the collected attributes - which replace the stored ones whole - have to carry it on."""
    request.set_var("host_change_inventory_failed", "on")

    collected = _collect_host_attributes(attrs.HostAttributes(inventory_failed=True))

    assert collected["inventory_failed"] is True


@pytest.mark.usefixtures("request_context", "load_config")
def test_collect_attributes_does_not_let_the_request_set_what_the_form_does_not_offer() -> None:
    request.set_var("host_change_inventory_failed", "on")
    request.set_var("inventory_failed", "on")

    collected = _collect_host_attributes(attrs.HostAttributes())

    assert "inventory_failed" not in collected


@pytest.mark.usefixtures("request_context", "load_config")
def test_collect_attributes_reads_an_offered_attribute_from_the_request() -> None:
    request.set_var("host_change_alias", "on")
    request.set_var("attr_alias", "the new alias")

    collected = _collect_host_attributes(attrs.HostAttributes(alias="the stored alias"))

    assert collected["alias"] == "the new alias"


@pytest.mark.usefixtures("request_context", "load_config")
def test_collect_attributes_does_not_set_a_deprecated_attribute_anew() -> None:
    request.set_var("host_change_management_address", "on")
    request.set_var("management_address", "10.0.0.1")

    collected = _collect_host_attributes(attrs.HostAttributes())

    assert "management_address" not in collected


@pytest.mark.usefixtures("request_context", "load_config")
def test_collect_attributes_keeps_a_deprecated_attribute_editable_where_it_is_set() -> None:
    request.set_var("host_change_management_address", "on")
    request.set_var("management_address", "10.0.0.2")

    collected = _collect_host_attributes(
        attrs.HostAttributes(management_address=HostAddress("10.0.0.1"))
    )

    assert collected["management_address"] == "10.0.0.2"


@pytest.mark.usefixtures("request_context", "load_config")
def test_collect_attributes_keeps_a_stored_no_management_board() -> None:
    request.set_var("host_change_management_protocol", "on")

    collected = _collect_host_attributes(attrs.HostAttributes(management_protocol=None))

    assert collected["management_protocol"] is None


@pytest.mark.usefixtures("request_context", "load_config")
def test_collect_attributes_lets_a_deprecated_attribute_be_removed() -> None:
    collected = _collect_host_attributes(
        attrs.HostAttributes(management_address=HostAddress("10.0.0.1"))
    )

    assert "management_address" not in collected


@pytest.mark.parametrize(
    "stored, attributes, expected",
    [
        pytest.param({}, {"management_protocol": "snmp"}, ["management_protocol"], id="set anew"),
        pytest.param(
            {"management_protocol": "snmp"}, {"management_protocol": "ipmi"}, [], id="changed"
        ),
        pytest.param(
            {"management_protocol": "snmp"},
            {"management_snmp_community": "public"},
            [],
            id="completes a configured board",
        ),
        pytest.param({}, {"alias": "new"}, [], id="not deprecated"),
        pytest.param({}, {"management_protocol": None}, [], id="set to no board"),
        pytest.param(
            {"management_protocol": None},
            {"management_protocol": "snmp"},
            ["management_protocol"],
            id="stored no board",
        ),
    ],
)
def test_deprecated_attributes_set_anew(
    stored: Mapping[str, object], attributes: Mapping[str, object], expected: list[str]
) -> None:
    assert attrs.deprecated_attributes_set_anew(stored, attributes) == expected


@pytest.mark.usefixtures("request_context")
def test_locked_by_accepts_connection_id_with_dot() -> None:
    """A dynamic host management connection id is free text.

    Every host the connection creates carries that id in its "Locked by"
    attribute, and the attribute is validated when the host form is saved,
    although it is read only. See SUP-30636.
    """
    valuespec = HostAttributeLockedBy().valuespec()
    value = [str(omd_site()), "dcd", "esxi.example.com"]

    valuespec.validate_datatype(value, "locked_by")
    valuespec.validate_value(value, "locked_by")


def _rendered_tag_attribute(tags: list[tuple[str, str]]) -> str:
    tag_group = TagGroup.from_config(
        {
            "id": TagGroupID("my_group"),
            "title": "My group",
            "tags": [
                {"id": TagID(tag_id), "title": title, "aux_tags": []} for tag_id, title in tags
            ],
        }
    )
    attribute = all_host_attributes([], [("Custom", [tag_group])])["tag_my_group"]
    assert isinstance(attribute, attrs.ABCHostAttributeTag)
    with output_funnel.plugged():
        attribute.valuespec().render_input("vp", attribute.default_value())
        return output_funnel.drain()


@pytest.mark.usefixtures("request_context")
def test_tag_dropdown_fixes_the_visibility_on_change() -> None:
    code = _rendered_tag_attribute([("a", "A"), ("b", "B")])

    assert ts_function_call(code, "select") == ("wato_fix_visibility_on_change", {})


@pytest.mark.usefixtures("request_context")
def test_tag_checkbox_fixes_the_visibility_by_click_action() -> None:
    code = _rendered_tag_attribute([("a", "A")])

    assert click_handling(code, "input[type=checkbox]") == (None, "wato_fix_visibility", None)


def _tag_group(group_id: str) -> TagGroup:
    return TagGroup.from_config(
        {
            "id": TagGroupID(group_id),
            "title": group_id,
            "tags": [{"id": TagID(f"{group_id}_tag"), "title": "Tag", "aux_tags": []}],
        }
    )


def _custom_host_attr(topic: str) -> CustomHostAttrSpec:
    return CustomHostAttrSpec(
        type="TextAscii",
        name="cha",
        title="CHA",
        help="",
        topic=topic,
        add_custom_macro=False,
        show_in_table=None,
    )


@pytest.fixture(name="plugin_topic")
def fixture_plugin_topic() -> Iterator[attrs.HostAttributeTopic]:
    topic = attrs.HostAttributeTopic(ident="plugin_topic", title="Plugin topic", sort_index=80)
    attrs.host_attribute_topic_registry.register(topic)
    yield topic
    attrs.host_attribute_topic_registry.unregister(topic.ident)


def test_custom_host_attribute_topic_choices_offer_a_tag_group_topic_by_its_topic_id() -> None:
    choices = attrs.custom_host_attribute_topic_choices([("TG Topic", [_tag_group("tg")])], [])

    assert ("tg_topic", "TG Topic") in choices


def test_custom_host_attribute_topic_choices_offer_registered_topics_first(
    plugin_topic: attrs.HostAttributeTopic,
) -> None:
    choices = attrs.custom_host_attribute_topic_choices([("TG Topic", [_tag_group("tg")])], [])

    registered = attrs.host_attribute_topic_registry.get_choices()
    assert (plugin_topic.ident, plugin_topic.title) in registered
    assert choices[: len(registered)] == registered


@pytest.mark.parametrize(
    "topic_title, topic_id",
    [
        pytest.param("Network scan", "network_scan", id="builtin title"),
        pytest.param("Tags", "custom_attributes", id="title mapped to a builtin"),
    ],
)
def test_custom_host_attribute_topic_choices_lists_a_builtin_topic_once(
    topic_title: str, topic_id: str
) -> None:
    choices = attrs.custom_host_attribute_topic_choices([(topic_title, [_tag_group("tg")])], [])

    assert [ident for ident, _title in choices].count(topic_id) == 1


def test_custom_host_attribute_topic_choices_leave_out_a_topic_no_longer_configured() -> None:
    all_host_attributes(
        [_custom_host_attr("gone_cha_topic")], [("Gone Topic", [_tag_group("gone")])]
    )

    choices = attrs.custom_host_attribute_topic_choices([], [])

    assert not {"gone_topic", "gone_cha_topic"} & {ident for ident, _title in choices}


def test_custom_host_attribute_topic_choices_keep_a_topic_no_tag_group_holds() -> None:
    choices = attrs.custom_host_attribute_topic_choices([], [_custom_host_attr("gone_topic")])

    assert ("gone_topic", "Gone topic") in choices


def test_custom_host_attribute_of_a_topic_no_tag_group_holds_titles_it_from_the_id() -> None:
    attr = all_host_attributes([_custom_host_attr("gone_topic")], [])["cha"]

    assert attr.topic().title == "Gone topic"


def test_custom_host_attribute_topic_choices_keep_the_title_of_a_builtin_topic() -> None:
    choices = attrs.custom_host_attribute_topic_choices([], [_custom_host_attr("network_scan")])

    assert ("network_scan", attrs.HOST_ATTRIBUTE_TOPIC_NETWORK_SCAN.title) in choices


def test_custom_host_attribute_topic_choices_keep_the_title_of_a_tag_group_topic() -> None:
    choices = attrs.custom_host_attribute_topic_choices(
        [("TG Topic", [_tag_group("tg")])], [_custom_host_attr("tg_topic")]
    )

    assert ("tg_topic", "TG Topic") in choices
