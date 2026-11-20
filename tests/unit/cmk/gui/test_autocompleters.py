#!/usr/bin/env python3
# Copyright (C) 2021 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from http import HTTPStatus

from tests.testlib.common.repo import is_cloud_repo, is_enterprise_repo

from tests.unit.cmk.web_test_app import WebTestAppForCMK

from cmk.utils.livestatus_helpers.testing import MockLiveStatusConnection
from cmk.utils.user import UserId

from cmk.gui.valuespec import autocompleter_registry


def test_builtin_autocompleters_registered() -> None:
    registered = autocompleter_registry.keys()
    expected = [
        "add_to_dashboard_choices",
        "allgroups",
        "available_graph_templates",
        "bi_aggregation_groups",
        "check_cmd",
        "check_types",
        "config_hostname",
        "kubernetes_labels",
        "label",
        "monitored_hostname",
        "monitored_metrics",
        "monitored_service_description",
        "service_levels",
        "sites",
        "syslog_facilities",
        "tag_groups",
        "tag_groups_opt",
        "wato_folder_choices",
    ]

    if is_enterprise_repo():
        expected += [
            "add_to_report_choices",
            "graph_template_for_combined_graph",
            "combined_graphs",
        ]

    if is_cloud_repo():
        expected += [
            "otel_host_name_computation",
            "otel_metric_name_autocompleter",
        ]

    assert sorted(registered) == sorted(expected)


def test_the_label_autocompleter_asks_the_core_only_for_the_labels_a_user_may_see(
    logged_in_wsgi_app: WebTestAppForCMK,
    with_user: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.set_sites(["NO_SITE"])
    mock_livestatus.add_table("labels", [])
    mock_livestatus.expect_query(f"GET labels\nColumns: name value\nAuthUser: {with_user[0]}")
    request = json.dumps({"ident": "label", "value": "", "params": {"world": "core"}})

    with mock_livestatus(expect_status_query=True):
        logged_in_wsgi_app.post(
            "/NO_SITE/check_mk/ajax_vs_autocomplete.py",
            params={"request": request},
            status=HTTPStatus.OK,
        )
