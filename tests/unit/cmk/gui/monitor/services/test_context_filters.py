#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.ccc.site import SiteId
from cmk.gui.monitor.services._api._filters import (
    SERVICE_FILTER_NODE,
    ServiceAndNode,
    ServiceBooleanCondition,
    ServiceFilterNode,
    ServiceHostStateChoiceCondition,
    ServiceNameChoiceCondition,
    ServiceNotNode,
    ServiceOrNode,
    ServiceStateChoiceCondition,
    ServiceStringCondition,
)
from cmk.gui.monitor.services.context_filters import (
    remove_host_picking_filters,
    translate_filters,
    translate_filters_for_all_services_link,
    translate_filters_for_host_services_link,
)
from cmk.gui.monitor.site_scope import SiteScopedFilter
from cmk.gui.type_defs import VisualContext

from ..legacy_context.testlib import label_group_variables


def _host_node(child: object) -> ServiceFilterNode:
    return SERVICE_FILTER_NODE.validate_python({"type": "host", "child": child})


def _node(node: object) -> ServiceFilterNode:
    return SERVICE_FILTER_NODE.validate_python(node)


def _condition(field: str, op: str, value: object) -> dict[str, object]:
    return {"type": "condition", "field": field, "op": op, "value": value}


def _on_all_sites(node: ServiceFilterNode) -> SiteScopedFilter[ServiceFilterNode]:
    return SiteScopedFilter(node=node, sites=None, exclude_sites=False)


@pytest.mark.parametrize(
    "context, expected",
    [
        pytest.param(
            {"serviceregex": {"service_regex": "CPU"}},
            ServiceStringCondition(type="condition", field="name", op="contains", value="CPU"),
            id="service name regex",
        ),
        pytest.param(
            {"serviceregex": {"service_regex": "CPU", "neg_service_regex": "on"}},
            ServiceNotNode(type="not", child=ServiceStringCondition(type="condition", field="name", op="contains", value="CPU")),
            id="negated service name regex",
        ),
        pytest.param(
            {"service": {"service": "CPU load"}},
            ServiceStringCondition(type="condition", field="name", op="matches", value="^CPU\\ load$"),
            id="exact service name",
        ),
        pytest.param(
            {"output": {"service_output": "timeout"}},
            ServiceStringCondition(type="condition", field="summary", op="contains", value="timeout"),
            id="summary",
        ),
        pytest.param(
            {"output": {"service_output": "timeout", "neg_service_output": "on"}},
            ServiceNotNode(type="not", child=ServiceStringCondition(type="condition", field="summary", op="contains", value="timeout")),
            id="negated summary",
        ),
        pytest.param(
            {"svcstate": {"st0": "", "st1": "on", "st2": "on", "st3": "", "stp": ""}},
            ServiceStateChoiceCondition(type="condition", field="state", op="one_of", value=["WARN", "CRIT"]),
            id="service states",
        ),
        pytest.param(
            {"svcstate": {"st0": "", "st1": "", "st2": "", "st3": "on", "stp": "on"}},
            ServiceStateChoiceCondition(type="condition", field="state", op="one_of", value=["UNKNOWN", "PENDING"]),
            id="unknown and pending",
        ),
        pytest.param(
            {"service_staleness": {"is_service_staleness": "1"}},
            ServiceBooleanCondition(type="condition", field="stale", op="eq", value=True),
            id="stale",
        ),
        pytest.param(
            {"service_acknowledged": {"is_service_acknowledged": "0"}},
            ServiceBooleanCondition(type="condition", field="acknowledged", op="eq", value=False),
            id="not acknowledged",
        ),
        pytest.param(
            {"service_scheduled_downtime_depth": {"is_service_scheduled_downtime_depth": "1"}},
            ServiceBooleanCondition(type="condition", field="in_downtime", op="eq", value=True),
            id="in downtime",
        ),
        pytest.param(
            {"in_downtime": {"is_in_downtime": "0"}},
            ServiceAndNode(type="and", children=[
                ServiceBooleanCondition(type="condition", field="in_downtime", op="eq", value=False),
                ServiceBooleanCondition(type="condition", field="host_in_downtime", op="eq", value=False),
            ]),
            id="neither service nor host in downtime",
        ),
        pytest.param(
            {"in_downtime": {"is_in_downtime": "1"}},
            ServiceOrNode(type="or", children=[
                ServiceBooleanCondition(type="condition", field="in_downtime", op="eq", value=True),
                ServiceBooleanCondition(type="condition", field="host_in_downtime", op="eq", value=True),
            ]),
            id="service or host in downtime",
        ),
        pytest.param(
            {"service_is_flapping": {"is_service_is_flapping": "1"}},
            ServiceBooleanCondition(type="condition", field="is_flapping", op="eq", value=True),
            id="flapping",
        ),
        pytest.param(
            {"service_notifications_enabled": {"is_service_notifications_enabled": "0"}},
            ServiceBooleanCondition(type="condition", field="notifications_enabled", op="eq", value=False),
            id="notifications disabled",
        ),
        pytest.param(
            {"service_in_notification_period": {"is_service_in_notification_period": "1"}},
            ServiceBooleanCondition(type="condition", field="in_notification_period", op="eq", value=True),
            id="in notification period",
        ),
        pytest.param(
            {"service_in_service_period": {"is_service_in_service_period": "1"}},
            ServiceBooleanCondition(type="condition", field="in_service_period", op="eq", value=True),
            id="in service period",
        ),
        pytest.param(
            {"service_ctc": {"service_ctc": "admin"}},
            ServiceNameChoiceCondition(type="condition", field="contacts", op="one_of", value=["admin"]),
            id="contact",
        ),
        pytest.param(
            {"service_ctc_regex": {"service_ctc_regex": "adm"}},
            ServiceStringCondition(type="condition", field="contacts", op="contains", value="adm"),
            id="contact regex",
        ),
        pytest.param(
            {"service_ctc_regex": {"service_ctc_regex": "adm", "neg_service_ctc_regex": "on"}},
            ServiceStringCondition(type="condition", field="contacts", op="contains", value="adm"),
            id="contact regex is never negated",
        ),
        pytest.param(
            {"optservice_contactgroup": {"optservice_contact_group": "all|admins"}},
            ServiceNameChoiceCondition(type="condition", field="contact_groups", op="one_of", value=["all", "admins"]),
            id="contact groups",
        ),
        pytest.param(
            {"optservice_contactgroup": {"optservice_contact_group": "all", "neg_optservice_contact_group": "on"}},
            ServiceNotNode(type="not", child=ServiceNameChoiceCondition(type="condition", field="contact_groups", op="one_of", value=["all"])),
            id="negated contact groups",
        ),
        pytest.param(
            {"servicegroups": {"servicegroups": "web|db"}},
            ServiceNameChoiceCondition(type="condition", field="groups", op="one_of", value=["web", "db"]),
            id="service groups",
        ),
        pytest.param(
            {"servicegroups": {"servicegroups": "web", "neg_servicegroups": "on"}},
            ServiceNotNode(type="not", child=ServiceNameChoiceCondition(type="condition", field="groups", op="one_of", value=["web"])),
            id="negated service groups",
        ),
        pytest.param(
            {"host": {"host": "web-01"}},
            _host_node({"type": "condition", "field": "name", "op": "matches", "value": "^web\\-01$"}),
            id="exact host name",
        ),
        pytest.param(
            {"hostregex": {"host_regex": "web", "neg_host_regex": "on"}},
            _host_node({"type": "not", "child": {"type": "condition", "field": "name", "op": "contains", "value": "web"}}),
            id="negated host name regex",
        ),
        pytest.param(
            {"hostalias": {"hostalias": "Web"}},
            _host_node({"type": "condition", "field": "alias", "op": "contains", "value": "Web"}),
            id="host alias",
        ),
        pytest.param(
            {"host_address": {"host_address": "10.0.", "host_address_prefix": "yes"}},
            _host_node({"type": "condition", "field": "address", "op": "matches", "value": "^10\\.0\\."}),
            id="host address prefix",
        ),
        pytest.param(
            {"host_ctc": {"host_ctc": "admin"}},
            _host_node({"type": "condition", "field": "contacts", "op": "one_of", "value": ["admin"]}),
            id="host contact",
        ),
        pytest.param(
            {"opthost_contactgroup": {"opthost_contact_group": "all|admins"}},
            _host_node({"type": "condition", "field": "contact_groups", "op": "one_of", "value": ["all", "admins"]}),
            id="host contact groups",
        ),
        pytest.param(
            {"hoststate": {"hst0": "", "hst1": "on", "hst2": "", "hstp": ""}},
            _host_node({"type": "condition", "field": "state", "op": "one_of", "value": ["DOWN"]}),
            id="host states",
        ),
        pytest.param(
            {"host_staleness": {"is_host_staleness": "1"}},
            _host_node({"type": "condition", "field": "stale", "op": "eq", "value": True}),
            id="host stale",
        ),
        pytest.param(
            {"host_acknowledged": {"is_host_acknowledged": "0"}},
            _host_node({"type": "condition", "field": "acknowledged", "op": "eq", "value": False}),
            id="host not acknowledged",
        ),
        pytest.param(
            {"host_notifications_enabled": {"is_host_notifications_enabled": "1"}},
            _host_node({"type": "condition", "field": "notifications_enabled", "op": "eq", "value": True}),
            id="host notifications enabled",
        ),
        pytest.param(
            {"host_in_notification_period": {"is_host_in_notification_period": "1"}},
            _host_node({"type": "condition", "field": "in_notification_period", "op": "eq", "value": True}),
            id="host in notification period",
        ),
        pytest.param(
            {"host_in_service_period": {"is_host_in_service_period": "1"}},
            _host_node({"type": "condition", "field": "in_service_period", "op": "eq", "value": True}),
            id="host in service period",
        ),
        pytest.param(
            {"host_scheduled_downtime_depth": {"is_host_scheduled_downtime_depth": "1"}},
            _host_node({"type": "condition", "field": "in_downtime", "op": "eq", "value": True}),
            id="host in downtime",
        ),
        pytest.param(
            {"host_num_services": {"host_num_services_from": "1", "host_num_services_until": "9"}},
            _host_node({"type": "and", "children": [
                {"type": "condition", "field": "num_services", "op": "gte", "value": 1},
                {"type": "condition", "field": "num_services", "op": "lte", "value": 9},
            ]}),
            id="host service count range",
        ),
        pytest.param(
            {"wato_folder": {"wato_folder": "dc/muc"}},
            _host_node({"type": "condition", "field": "folder_path", "op": "within", "value": "dc/muc"}),
            id="host folder with its subfolders",
        ),
        pytest.param(
            {"wato_folders": {"wato_folders": "dc/muc/|dc/ber"}},
            _host_node({"type": "or", "children": [
                {"type": "condition", "field": "folder_path", "op": "eq", "value": "dc/muc"},
                {"type": "condition", "field": "folder_path", "op": "within", "value": "dc/ber"},
            ]}),
            id="host folders",
        ),
        pytest.param(
            {"optservicegroup": {"optservice_group": "web"}},
            _node(_condition("groups", "one_of", ["web"])),
            id="optional service group",
        ),
        pytest.param(
            {"service_labels": label_group_variables([("and", [("and", "os:linux")])], "service_labels")},
            _node(_condition("labels", "all_of", ["os:linux"])),
            id="service labels",
        ),
        pytest.param(
            {"svc_last_check": {"svc_last_check_from": "1700000000", "svc_last_check_from_range": "unix"}},
            _node(_condition("last_check", "gte", 1700000000)),
            id="service last check",
        ),
        pytest.param(
            {"svc_last_state_change": {"svc_last_state_change_until": "1700000000", "svc_last_state_change_until_range": "unix"}},
            _node(_condition("last_state_change", "lte", 1700000000)),
            id="service last state change",
        ),
        pytest.param(
            {"hostnameoralias": {"hostnameoralias": "web"}},
            _host_node({"type": "or", "children": [
                _condition("name", "contains", "web"),
                _condition("alias", "contains", "web"),
            ]}),
            id="host name or alias",
        ),
        pytest.param(
            {"opthostgroup": {"opthost_group": "linux"}},
            _host_node(_condition("groups", "one_of", ["linux"])),
            id="optional host group",
        ),
        pytest.param(
            {"hostgroups": {"hostgroups": "linux|windows"}},
            _host_node(_condition("groups", "one_of", ["linux", "windows"])),
            id="several host groups",
        ),
        pytest.param(
            {"host_ctc_regex": {"host_ctc_regex": "adm"}},
            _host_node(_condition("contacts", "contains", "adm")),
            id="host contact regex",
        ),
        pytest.param(
            {"hosts_having_service_problems": {"hosts_having_services_crit": "on"}},
            _host_node(_condition("num_services_crit", "gt", 0)),
            id="host having service problems",
        ),
        pytest.param(
            {"host_last_check": {"host_last_check_from": "1700000000", "host_last_check_from_range": "unix"}},
            _host_node(_condition("last_check", "gte", 1700000000)),
            id="host last check",
        ),
        pytest.param(
            {"host_last_state_change": {"host_last_state_change_from": "1700000000", "host_last_state_change_from_range": "unix"}},
            _host_node(_condition("last_state_change", "gte", 1700000000)),
            id="host last state change",
        ),
        pytest.param(
            {"address_family": {"address_family": "4"}},
            _host_node(_condition("tags", "all_of", ["address_family:ip-v4-only"])),
            id="host address family",
        ),
        pytest.param(
            {"address_families": {"address_families": "both"}},
            _host_node(_condition("tags", "one_of", ["ip-v4:ip-v4", "ip-v6:ip-v6"])),
            id="host address families",
        ),
        pytest.param(
            {"host_auxtags": {"host_auxtags_0": "snmp"}},
            _host_node(_condition("tags", "all_of", ["snmp:snmp"])),
            id="host auxiliary tag",
        ),
        pytest.param(
            {"host_labels": label_group_variables([("and", [("and", "os:linux")])])},
            _host_node(_condition("labels", "all_of", ["os:linux"])),
            id="host labels",
        ),
        pytest.param(
            {"kubernetes_cluster": {"kubernetes_cluster": "prod"}},
            _host_node(_condition("labels", "all_of", ["cmk/kubernetes/cluster:prod"])),
            id="kubernetes cluster",
        ),
    ],
)  # fmt: skip
def test_a_dashboard_filter_becomes_its_monitoring_page_condition(
    context: VisualContext, expected: ServiceFilterNode
) -> None:
    translation = translate_filters(context)

    assert (translation.filter, translation.unapplied) == (_on_all_sites(expected), [])


@pytest.mark.parametrize(
    "context, expected",
    [
        pytest.param(
            {"service_tags": {"service_tag_0_grp": "criticality", "service_tag_0_op": "is", "service_tag_0_val": "prod"}},
            _node(_condition("tags", "all_of", ["criticality:prod"])),
            id="service tag",
        ),
        pytest.param(
            {"host_tags": {"host_tag_0_grp": "criticality", "host_tag_0_op": "isnot", "host_tag_0_val": "prod"}},
            _host_node({"type": "not", "child": _condition("tags", "all_of", ["criticality:prod"])}),
            id="host tag",
        ),
    ],
)  # fmt: skip
def test_a_dashboard_tag_filter_becomes_its_monitoring_page_condition(
    context: VisualContext, expected: ServiceFilterNode
) -> None:
    translation = translate_filters(context, tag_groups=frozenset({"criticality"}))

    assert (translation.filter, translation.unapplied) == (_on_all_sites(expected), [])


def test_a_dashboard_tag_filter_is_reported_without_the_tag_groups() -> None:
    context: VisualContext = {
        "service_tags": {
            "service_tag_0_grp": "criticality",
            "service_tag_0_op": "is",
            "service_tag_0_val": "prod",
        }
    }

    translation = translate_filters(context)

    assert (translation.filter, translation.unapplied) == (None, ["service_tags"])


@pytest.mark.parametrize(
    "context",
    [
        pytest.param({"serviceregex": {"service_regex": ""}}, id="empty text"),
        pytest.param(
            {"servicegroups": {"servicegroups": "|", "neg_servicegroups": "on"}},
            id="no group excluded",
        ),
        pytest.param({"service_is_flapping": {"is_service_is_flapping": "-1"}}, id="ignored flag"),
        pytest.param({"wato_folder": {"wato_folder": ""}}, id="main folder"),
        pytest.param({"in_downtime": {"is_in_downtime": "-1"}}, id="ignored downtime flag"),
        pytest.param(
            {"svcstate": {"st0": "on", "st1": "on", "st2": "on", "st3": "on", "stp": "on"}},
            id="every state",
        ),
        pytest.param(
            {"svcstate": {"st0": "", "st1": "", "st2": "", "st3": "", "stp": ""}},
            id="no state",
        ),
    ],
)
def test_a_dashboard_filter_that_selects_everything_adds_no_condition(
    context: VisualContext,
) -> None:
    translation = translate_filters(context)

    assert (translation.filter, translation.unapplied) == (None, [])


def test_several_dashboard_filters_must_all_match() -> None:
    translation = translate_filters(
        {
            "serviceregex": {"service_regex": "CPU"},
            "service_acknowledged": {"is_service_acknowledged": "1"},
        }
    )

    assert translation.filter == _on_all_sites(
        ServiceAndNode(
            type="and",
            children=[
                ServiceStringCondition(type="condition", field="name", op="contains", value="CPU"),
                ServiceBooleanCondition(
                    type="condition", field="acknowledged", op="eq", value=True
                ),
            ],
        )
    )


def test_service_and_host_filters_must_all_match() -> None:
    translation = translate_filters(
        {
            "hoststate": {"hst0": "", "hst1": "on", "hst2": "", "hstp": ""},
            "svcstate": {"st0": "", "st1": "", "st2": "on", "st3": "", "stp": ""},
        }
    )

    assert translation.filter == _on_all_sites(
        ServiceAndNode(
            type="and",
            children=[
                ServiceStateChoiceCondition(
                    type="condition", field="state", op="one_of", value=["CRIT"]
                ),
                _host_node(
                    {"type": "condition", "field": "state", "op": "one_of", "value": ["DOWN"]}
                ),
            ],
        )
    )


def test_a_site_filter_scopes_the_sites_instead_of_adding_a_condition() -> None:
    translation = translate_filters(
        {"siteopt": {"site": "NO_SITE"}, "service": {"service": "CPU load"}}
    )

    assert translation.filter == SiteScopedFilter(
        node=ServiceStringCondition(
            type="condition", field="name", op="matches", value="^CPU\\ load$"
        ),
        sites=frozenset({SiteId("NO_SITE")}),
        exclude_sites=False,
    )


@pytest.mark.parametrize(
    "context",
    [
        pytest.param({"service_display_name": {"service_display_name": "CPU"}}, id="no equivalent"),
        pytest.param({"host_ctc": {"host_ctc": "adm*"}}, id="host contact pattern"),
        pytest.param({"hostregex": {"host_regex": "web["}}, id="invalid host regex"),
        pytest.param({"servicegroups": {"servicegroups": "web*"}}, id="group pattern"),
        pytest.param({"servicegroups": {"servicegroups": "|"}}, id="no group named"),
        pytest.param({"service_ctc": {"service_ctc": "adm*"}}, id="contact pattern"),
        pytest.param({"serviceregex": {"service_regex": "CPU\nGET status"}}, id="line break"),
        pytest.param(
            {"service": {"service": "CPU\nGET status"}}, id="line break in the exact name"
        ),
        pytest.param(
            {"optservice_contactgroup": {"optservice_contact_group": "all|adm\nGET status"}},
            id="line break in a contact group",
        ),
        pytest.param({"serviceregex": {"service_regex": "CPU["}}, id="invalid regex"),
        # The page only knows active checks switched off manually, not the plain setting.
        pytest.param(
            {"service_active_checks_enabled": {"is_service_active_checks_enabled": "1"}},
            id="service active checks enabled",
        ),
        pytest.param(
            {"host_active_checks_enabled": {"is_host_active_checks_enabled": "0"}},
            id="host active checks enabled",
        ),
        pytest.param({"output": {"service_output": "(timeout"}}, id="invalid summary regex"),
    ],
)
def test_a_dashboard_filter_the_table_cannot_apply_is_reported(context: VisualContext) -> None:
    translation = translate_filters(context)

    assert (translation.filter, translation.unapplied) == (None, list(context))


@pytest.mark.parametrize(
    "context, expected",
    [
        pytest.param(
            {"hostregex": {"host_regex": "web"}},
            ServiceStringCondition(type="condition", field="host_name", op="contains", value="web"),
            id="host name regex",
        ),
        pytest.param(
            {"host": {"host": "web-01"}},
            ServiceStringCondition(
                type="condition", field="host_name", op="matches", value="^web\\-01$"
            ),
            id="exact host name",
        ),
    ],
)
def test_a_link_to_all_services_filters_on_the_name_of_the_host_of_the_service(
    context: VisualContext, expected: ServiceFilterNode
) -> None:
    translation = translate_filters_for_all_services_link(context)

    assert (translation.filter, translation.unapplied) == (expected, [])


def test_a_link_to_all_services_filters_on_the_state_of_the_host_of_the_service() -> None:
    context: VisualContext = {"hoststate": {"hst0": "", "hst1": "on", "hst2": "on", "hstp": ""}}

    translation = translate_filters_for_all_services_link(context)

    assert (translation.filter, translation.unapplied) == (
        ServiceHostStateChoiceCondition(
            type="condition", field="host_state", op="one_of", value=["DOWN", "UNREACHABLE"]
        ),
        [],
    )


def test_a_link_to_all_services_filters_on_the_downtime_of_the_host_of_the_service() -> None:
    context: VisualContext = {
        "host_scheduled_downtime_depth": {"is_host_scheduled_downtime_depth": "0"}
    }

    translation = translate_filters_for_all_services_link(context)

    assert (translation.filter, translation.unapplied) == (
        ServiceBooleanCondition(type="condition", field="host_in_downtime", op="eq", value=False),
        [],
    )


def test_a_link_to_all_services_takes_over_neither_service_nor_host_in_downtime() -> None:
    context: VisualContext = {"in_downtime": {"is_in_downtime": "0"}}

    translation = translate_filters_for_all_services_link(context)

    assert (translation.filter, translation.unapplied) == (
        ServiceAndNode(
            type="and",
            children=[
                ServiceBooleanCondition(
                    type="condition", field="in_downtime", op="eq", value=False
                ),
                ServiceBooleanCondition(
                    type="condition", field="host_in_downtime", op="eq", value=False
                ),
            ],
        ),
        [],
    )


def test_a_link_to_all_services_takes_over_two_filters_meaning_the_same_downtime() -> None:
    context: VisualContext = {
        "service_scheduled_downtime_depth": {"is_service_scheduled_downtime_depth": "0"},
        "in_downtime": {"is_in_downtime": "0"},
    }

    translation = translate_filters_for_all_services_link(context)

    assert (translation.filter, translation.unapplied) == (
        ServiceAndNode(
            type="and",
            children=[
                ServiceBooleanCondition(
                    type="condition", field="in_downtime", op="eq", value=False
                ),
                ServiceBooleanCondition(
                    type="condition", field="host_in_downtime", op="eq", value=False
                ),
            ],
        ),
        [],
    )


def test_a_link_to_all_services_reports_service_or_host_in_downtime() -> None:
    # Its column filters combine the two flags with AND alone, so they cannot show the "or".
    context: VisualContext = {"in_downtime": {"is_in_downtime": "1"}}

    translation = translate_filters_for_all_services_link(context)

    assert (translation.filter, translation.unapplied) == (None, ["in_downtime"])


def test_a_link_to_all_services_reports_a_filter_on_the_host_its_columns_lack() -> None:
    context: VisualContext = {"hostalias": {"hostalias": "web"}}

    translation = translate_filters_for_all_services_link(context)

    assert (translation.filter, translation.unapplied) == (None, ["hostalias"])


def test_a_link_to_services_of_host_reports_a_filter_on_the_state_of_the_host() -> None:
    context: VisualContext = {"hoststate": {"hst0": "", "hst1": "on", "hst2": "on", "hstp": ""}}

    translation = translate_filters_for_host_services_link(context)

    assert (translation.filter, translation.unapplied) == (None, ["hoststate"])


@pytest.mark.parametrize(
    "context",
    [
        pytest.param(
            {"host_scheduled_downtime_depth": {"is_host_scheduled_downtime_depth": "0"}},
            id="host not in downtime",
        ),
        pytest.param(
            {"in_downtime": {"is_in_downtime": "0"}}, id="neither service nor host in downtime"
        ),
    ],
)
def test_a_link_to_services_of_host_reports_a_filter_on_the_downtime_of_the_host(
    context: VisualContext,
) -> None:
    translation = translate_filters_for_host_services_link(context)

    assert (translation.filter, translation.unapplied) == (None, list(context))


def test_a_link_to_services_of_host_leaves_the_host_it_shows_to_the_page() -> None:
    context: VisualContext = {
        "host": {"host": "web-01"},
        "siteopt": {"site": "remote"},
        "serviceregex": {"service_regex": "CPU"},
    }

    translation = translate_filters_for_host_services_link(context)

    assert (translation.filter, translation.unapplied) == (
        ServiceStringCondition(type="condition", field="name", op="contains", value="CPU"),
        [],
    )


def test_a_link_to_services_of_host_drops_the_filters_picking_the_host() -> None:
    # The button builds its link from what is left, also when taking over the filters fails.
    context: VisualContext = {
        "host": {"host": "web-01"},
        "site": {"site": "remote"},
        "serviceregex": {"service_regex": "CPU"},
    }

    assert remove_host_picking_filters(context) == {"serviceregex": {"service_regex": "CPU"}}


def test_a_link_to_services_of_host_reports_a_host_name_pattern() -> None:
    context: VisualContext = {"hostregex": {"host_regex": "web"}}

    translation = translate_filters_for_host_services_link(context)

    assert (translation.filter, translation.unapplied) == (None, ["hostregex"])


def test_a_link_to_all_services_reports_a_downtime_filter_on_the_service_or_its_host() -> None:
    context: VisualContext = {"in_downtime": {"is_in_downtime": "1"}}

    translation = translate_filters_for_all_services_link(context)

    assert (translation.filter, translation.unapplied) == (None, ["in_downtime"])
