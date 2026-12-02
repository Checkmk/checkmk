#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import time
from collections.abc import Mapping
from http import HTTPStatus

import pytest
import time_machine

from cmk.ccc.user import UserId
from cmk.gui.config import Config
from cmk.gui.monitor.services._api._limits import MAX_SERVICE_LIMIT
from cmk.livestatus_client.testing import MockLiveStatusConnection, ResultEntry
from tests.testlib.unit.gui.openapi_monitoring import (
    roles_without_permission,
    site_configurations,
)
from tests.testlib.unit.gui.web_test_app import SetConfig
from tests.testlib.unit.rest_api_client import ClientRegistry


class TestMonitorHostServicesAuth:
    def test_invalid_credentials(self, clients: ClientRegistry) -> None:
        client = clients.MonitorHosts
        client.set_credentials("foouser", "barpassword")

        resp = client.list_host_services(
            hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, expect_ok=False
        )

        assert resp.status_code == HTTPStatus.UNAUTHORIZED
        assert "credentials" in resp.json["detail"]

    def test_normal_user_is_permitted(
        self,
        clients: ClientRegistry,
        with_user: tuple[UserId, str],
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        client = clients.MonitorHosts
        client.set_credentials(*with_user)

        mock_livestatus.add_table("hosts", [])
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                f"Filter: name = {_HOSTNAME}",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
            match_type="loose",
        )

        with mock_livestatus(expect_status_query=True):
            resp = client.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, expect_ok=False
            )

        assert resp.status_code == HTTPStatus.NOT_FOUND


class TestMonitorHostServicesQueryParamValidation:
    def test_unknown_site_is_rejected(self, clients: ClientRegistry) -> None:
        resp = clients.MonitorHosts.list_host_services(
            hostname=_HOSTNAME, site_id="no-such-site", limit=_LIMIT, expect_ok=False
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST

    @pytest.mark.parametrize(
        "sort",
        [
            pytest.param(["nameasc"], id="missing colon separator"),
            pytest.param(["invalid:asc"], id="invalid column"),
            pytest.param(["name:invalid"], id="invalid direction"),
            pytest.param(["address:asc"], id="host-only column"),
            pytest.param(["name:asc", "name:desc"], id="duplicated column"),
        ],
    )
    def test_invalid_sort_params(self, clients: ClientRegistry, sort: list[str]) -> None:
        resp = clients.MonitorHosts.list_host_services(
            hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, sort=sort, expect_ok=False
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST

    @pytest.mark.parametrize(
        "filters",
        [
            pytest.param({}, id="empty payload"),
            pytest.param(
                {"type": "condition", "field": "state", "op": "one_of", "value": []},
                id="min length of 'one_of' condition",
            ),
            pytest.param(
                {"type": "condition", "field": "state", "op": "one_of", "value": ["OK", "OK"]},
                id="uniqueness in 'one_of' condition",
            ),
            pytest.param(
                {"type": "condition", "field": "name", "op": "contains", "value": "x\n"},
                id="newline in string value",
            ),
            pytest.param(
                {
                    "type": "condition",
                    "field": "labels",
                    "op": "all_of",
                    "value": ["key:val\nue"],
                },
                id="newline in label choice value",
            ),
            pytest.param(
                {
                    "type": "and",
                    "children": [
                        {"type": "condition", "field": "state", "op": "one_of", "value": ["OK"]},
                    ],
                },
                id="min length of 'and' condition",
            ),
        ],
    )
    def test_filters_validation_errors(
        self,
        clients: ClientRegistry,
        filters: dict[str, object],
    ) -> None:
        resp = clients.MonitorHosts.list_host_services(
            hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, filters=filters, expect_ok=False
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST


class TestMonitorHostServicesFilters:
    @time_machine.travel("2026-07-13 11:39:00+00:00", tick=False)
    def test_single_filter(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "perf_data": "",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_name": _HOSTNAME,
                    "state": 1,
                    "has_been_checked": 1,
                    "plugin_output": "WARN - load average: 3.10, 2.05, 1.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time(),
                    "last_state_change": time.time(),
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                f"Filter: name = {_HOSTNAME}",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICES_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                "Filter: state = 1",
                "Filter: has_been_checked = 1",
                "And: 2",
                "Filter: state = 2",
                "Filter: has_been_checked = 1",
                "And: 2",
                "Or: 2",
                _DEFAULT_ORDER_BY,
                f"Limit: {_LIMIT}",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
                "Filter: state = 1",
                "Filter: has_been_checked = 1",
                "And: 2",
                "Filter: state = 2",
                "Filter: has_been_checked = 1",
                "And: 2",
                "Or: 2",
            ],
            sites=[_SITE_ID],
        )
        filters = {
            "type": "condition",
            "field": "state",
            "op": "one_of",
            "value": ["WARN", "CRIT"],
        }

        with mock_livestatus():
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, filters=filters
            )

        assert resp.json["services"] == [
            {
                "name": "CPU load",
                "state": "WARN",
                "is_flapping": False,
                "stale": False,
                "summary": "WARN - load average: 3.10, 2.05, 1.01",
                "last_check": 1783942740,
                "last_state_change": 1783942740,
                "reschedule": {
                    "label": "Reschedule 'Check_MK' service",
                    "tooltip": "Reschedule 'Check_MK' service",
                    "icon_name": "reload-cmk",
                    "target": "Check_MK",
                },
            }
        ]

    @time_machine.travel("2026-07-13 11:39:00+00:00", tick=False)
    def test_with_multiple_conditions(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "perf_data": "",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_name": _HOSTNAME,
                    "state": 1,
                    "has_been_checked": 1,
                    "plugin_output": "WARN - load average: 3.10, 2.05, 1.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time(),
                    "last_state_change": time.time(),
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                f"Filter: name = {_HOSTNAME}",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICES_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                "Filter: description ~~ CPU",
                "Filter: state = 1",
                "Filter: has_been_checked = 1",
                "And: 2",
                "And: 2",
                _DEFAULT_ORDER_BY,
                f"Limit: {_LIMIT}",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
                "Filter: description ~~ CPU",
                "Filter: state = 1",
                "Filter: has_been_checked = 1",
                "And: 2",
                "And: 2",
            ],
            sites=[_SITE_ID],
        )
        filters = {
            "type": "and",
            "children": [
                {"type": "condition", "field": "name", "op": "contains", "value": "CPU"},
                {"type": "condition", "field": "state", "op": "one_of", "value": ["WARN"]},
            ],
        }

        with mock_livestatus():
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, filters=filters
            )

        assert resp.json["services"] == [
            {
                "name": "CPU load",
                "state": "WARN",
                "is_flapping": False,
                "stale": False,
                "summary": "WARN - load average: 3.10, 2.05, 1.01",
                "last_check": 1783942740,
                "last_state_change": 1783942740,
                "reschedule": {
                    "label": "Reschedule 'Check_MK' service",
                    "tooltip": "Reschedule 'Check_MK' service",
                    "icon_name": "reload-cmk",
                    "target": "Check_MK",
                },
            }
        ]


class TestMonitorHostServices:
    def test_missing_host_returns_404(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [])
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                "Filter: name = no-such-host",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname="no-such-host", site_id=_SITE_ID, limit=_LIMIT, expect_ok=False
            )

        assert resp.status_code == HTTPStatus.NOT_FOUND

    @time_machine.travel("2026-07-13 11:39:00+00:00", tick=False)
    def test_services(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "perf_data": "",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                f"Filter: name = {_HOSTNAME}",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICES_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                _DEFAULT_ORDER_BY,
                f"Limit: {_LIMIT}",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT
            )

        assert resp.json == {
            "services": [
                {
                    "name": "CPU load",
                    "state": "OK",
                    "is_flapping": False,
                    "stale": False,
                    "summary": "OK - load average: 0.10, 0.05, 0.01",
                    "last_check": 1783942710,
                    "last_state_change": 1783942740,
                    "reschedule": {
                        "label": "Reschedule 'Check_MK' service",
                        "tooltip": "Reschedule 'Check_MK' service",
                        "icon_name": "reload-cmk",
                        "target": "Check_MK",
                    },
                }
            ],
            "meta": {
                "hostname": _HOSTNAME,
                "site_id": _SITE_ID,
                "limit": _LIMIT,
                "matched": 1,
                "total": 1,
                "unreachable_sites": [],
                "unsupported_sites": [],
            },
        }

    def test_service_labels_are_returned_with_their_source(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "labels": {"cmk/check_plugin": "cpu_load", "owner": "platform"},
                    "label_sources": {"cmk/check_plugin": "discovered", "owner": "explicit"},
                    "tags": {},
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus, extra_columns="labels label_sources")

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, fields=["labels"]
            )

        assert resp.json["services"][0]["labels"] == {
            "cmk/check_plugin": {"value": "cpu_load", "source": "discovered"},
            "owner": {"value": "platform", "source": "explicit"},
        }

    def test_service_tags_are_returned(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "labels": {},
                    "label_sources": {},
                    "tags": {"criticality": "prod", "networking": "lan"},
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus, extra_columns="tags")

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, fields=["tags"]
            )

        assert resp.json["services"][0]["tags"] == {
            "criticality": "prod",
            "networking": "lan",
        }

    def test_tags_are_omitted_unless_requested(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "labels": {"cmk/check_plugin": "cpu_load"},
                    "label_sources": {"cmk/check_plugin": "discovered"},
                    "tags": {"criticality": "prod"},
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus)

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT
            )

        assert "tags" not in resp.json["services"][0]

    def test_labels_are_omitted_unless_requested(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "labels": {"cmk/check_plugin": "cpu_load"},
                    "label_sources": {"cmk/check_plugin": "discovered"},
                    "tags": {"criticality": "prod"},
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus)

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT
            )

        assert "labels" not in resp.json["services"][0]

    def test_service_contacts_are_returned_when_requested(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "contacts": ["hh", "ops"],
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus, extra_columns="contacts")

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, fields=["contacts"]
            )

        assert resp.json["services"][0]["contacts"] == ["hh", "ops"]

    def test_contacts_are_omitted_unless_requested(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "contacts": ["hh"],
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus)

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT
            )

        assert "contacts" not in resp.json["services"][0]

    def test_service_contact_groups_are_returned_when_requested(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "contacts": [],
                    "contact_groups": ["all", "linux"],
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus, extra_columns="contact_groups")

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, fields=["contact_groups"]
            )

        assert resp.json["services"][0]["contact_groups"] == ["all", "linux"]

    def test_contact_groups_are_omitted_unless_requested(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "contacts": [],
                    "contact_groups": ["all", "linux"],
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus)

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT
            )

        assert "contact_groups" not in resp.json["services"][0]

    def test_service_with_performance_data_has_a_perfometer(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "fs_used_percent=42;;;0;100",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus)

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT
            )

        assert resp.json["services"][0]["perfometer"] == {
            "bars": [[{"share": 42.0, "color": "#1ee6e6"}, {"share": 58.0, "color": None}]],
            "formatted": "42 %",
        }

    def test_service_without_performance_data_has_no_perfometer(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus)

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT
            )

        assert "perfometer" not in resp.json["services"][0]

    def test_service_with_recorded_time_series_links_to_its_graphs(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "pnpgraph_present": 1,
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus, extra_columns="pnpgraph_present")

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, fields=["graphs_link"]
            )

        assert resp.json["services"][0]["graphs_link"] == (
            f"view.py?view_name=service_graphs&site={_SITE_ID}&host={_HOSTNAME}&service=CPU+load"
        )

    def test_performance_data_matching_no_perfometer_is_omitted(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time() - 30,
                    "last_state_change": time.time(),
                    "perf_data": "unknown_metric=42;;;0;100",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                }
            ],
        )
        _expect_list_services_queries(mock_livestatus)

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT
            )

        assert "perfometer" not in resp.json["services"][0]

    def test_pending_service_has_no_last_check(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "perf_data": "",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 0,
                    "plugin_output": "",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": 0,
                    "last_state_change": time.time(),
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                f"Filter: name = {_HOSTNAME}",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICES_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                _DEFAULT_ORDER_BY,
                f"Limit: {_LIMIT}",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT
            )

        assert resp.json["services"][0]["last_check"] is None
        assert resp.json["services"][0]["state"] == "PENDING"

    @pytest.mark.parametrize(
        "sort, expected_order_by",
        [
            pytest.param(["state:desc"], "OrderBy: state desc", id="state descending"),
            pytest.param(
                ["summary:asc"], "OrderBy: plugin_output asc natural", id="summary ascending"
            ),
            pytest.param(
                ["last_state_change:desc"],
                "OrderBy: last_state_change desc",
                id="last state change descending",
            ),
            pytest.param(
                ["state:desc", "name:asc"],
                "OrderBy: state desc",
                id="livestatus orders by the primary sorter only",
            ),
        ],
    )
    def test_requested_sort_reaches_livestatus(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        sort: list[str],
        expected_order_by: str,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table("services", [])
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                f"Filter: name = {_HOSTNAME}",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICES_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                expected_order_by,
                # The core reads a pending service as OK, so it cannot cut by state.
                *([] if expected_order_by.startswith("OrderBy: state") else [f"Limit: {_LIMIT}"]),
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=_LIMIT, sort=sort
            )

        assert resp.json["services"] == []

    def test_services_without_limit(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "perf_data": "",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time(),
                    "last_state_change": time.time(),
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                f"Filter: name = {_HOSTNAME}",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICES_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                _DEFAULT_ORDER_BY,
            ],
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_SITE_ID, limit=None
            )

        assert len(resp.json["services"]) == 1
        assert resp.json["meta"]["limit"] is None


class TestMonitorHostServicessLimitPermissions:
    def test_limit_removal_clamped_without_permission(
        self,
        clients: ClientRegistry,
        with_user: tuple[UserId, str],
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        client = clients.MonitorHosts
        client.set_credentials(*with_user)

        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "perf_data": "",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time(),
                    "last_state_change": time.time(),
                }
            ],
        )
        # see_all-less user → sites.live() adds an AuthUser line; match loosely to tolerate it.
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                f"Filter: name = {_HOSTNAME}",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
            match_type="loose",
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICES_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                _DEFAULT_ORDER_BY,
                f"Limit: {MAX_SERVICE_LIMIT}",
            ],
            sites=[_SITE_ID],
            match_type="loose",
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
            ],
            sites=[_SITE_ID],
            match_type="loose",
        )

        with mock_livestatus(expect_status_query=True):
            resp = client.list_host_services(hostname=_HOSTNAME, site_id=_SITE_ID, limit=None)

        assert resp.json["meta"]["limit"] == MAX_SERVICE_LIMIT

    def test_limit_removal_honored_with_permission(
        self,
        clients: ClientRegistry,
        with_admin: tuple[UserId, str],
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        client = clients.MonitorHosts
        client.set_credentials(*with_admin)

        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}])
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": "CPU load",
                    "perf_data": "",
                    "labels": {},
                    "label_sources": {},
                    "tags": {},
                    "check_command": "check_mk-test",
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "last_check": time.time(),
                    "last_state_change": time.time(),
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET hosts",
                "Columns: name",
                f"Filter: name = {_HOSTNAME}",
                "Limit: 1",
            ],
            sites=[_SITE_ID],
            match_type="loose",
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICES_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                _DEFAULT_ORDER_BY,
            ],
            sites=[_SITE_ID],
            match_type="loose",
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                "Stats: state >= 0",
                f"Filter: host_name = {_HOSTNAME}",
            ],
            sites=[_SITE_ID],
            match_type="loose",
        )

        with mock_livestatus(expect_status_query=True):
            resp = client.list_host_services(hostname=_HOSTNAME, site_id=_SITE_ID, limit=None)

        assert resp.json["meta"]["limit"] is None


class TestMonitorHostServicesMultiSite:
    def test_only_the_named_site_is_asked_for_a_host_name_two_sites_share(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        set_config: SetConfig,
    ) -> None:
        # Both sites monitor a host of this name, so only the site the page was opened for
        # decides which services come back. It is deliberately not the first site, which a
        # query without a site would reach.
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}], site=_SITE_ID)
        mock_livestatus.add_table("hosts", [{"name": _HOSTNAME}], site=_OTHER_SITE_ID)
        mock_livestatus.add_table("services", [_service_row("CPU load", state=0)], site=_SITE_ID)
        mock_livestatus.add_table(
            "services",
            [_service_row("Memory", state=2), _service_row("Filesystem /", state=0)],
            site=_OTHER_SITE_ID,
        )
        # Every query is expected on the named site alone; one reaching another site finds no
        # expectation waiting for it there and fails the test.
        _expect_list_services_queries(mock_livestatus, site=_OTHER_SITE_ID)

        with (
            set_config(sites=site_configurations([_SITE_ID, _OTHER_SITE_ID, "local"])),
            mock_livestatus(),
        ):
            resp = clients.MonitorHosts.list_host_services(
                hostname=_HOSTNAME, site_id=_OTHER_SITE_ID, limit=_LIMIT
            )

        assert [service["name"] for service in resp.json["services"]] == [
            "Filesystem /",
            "Memory",
        ]
        assert resp.json["meta"]["total"] == 2


class TestMonitorServiceOverview:
    @time_machine.travel("2026-07-13 11:39:00+00:00", tick=False)
    def test_returns_the_requested_service(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": _SERVICE_DESCRIPTION,
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "pnpgraph_present": 1,
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_name": _HOSTNAME,
                    "state": 1,
                    "has_been_checked": 1,
                    "plugin_output": "WARN - load average: 3.10, 2.05, 1.01",
                    "last_check": time.time(),
                    "last_state_change": time.time(),
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "host_alias": _HOST_ALIAS,
                    "host_filename": "/wato/hosts.mk",
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_acknowledged": 0,
                    "host_scheduled_downtime_depth": 0,
                    "contact_groups": ["all"],
                    "long_plugin_output": "15 min load: 0.01 (per core: 0.01)",
                    "current_attempt": 2,
                    "max_check_attempts": 4,
                    "next_check": time.time() + 60,
                    "contacts": ["hh"],
                    "tags": {"criticality": "prod"},
                    "labels": {"cmk/check_plugin": "cpu_load"},
                    "label_sources": {"cmk/check_plugin": "discovered"},
                    "host_labels": {},
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICE_OVERVIEW_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                f"Filter: description = {_SERVICE_DESCRIPTION}",
                "And: 2",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.get_service_overview(
                hostname=_HOSTNAME, site_id=_SITE_ID, service_name=_SERVICE_DESCRIPTION
            )

        assert resp.json["name"] == _SERVICE_DESCRIPTION
        assert resp.json["host_name"] == _HOSTNAME
        assert resp.json["site_id"] == _SITE_ID
        assert resp.json["state"] == "WARN"
        assert resp.json["modes"] == []
        assert resp.json["host_alias"] == _HOST_ALIAS
        assert resp.json["host_state"] == "UP"
        assert resp.json["contact_groups"] == ["all"]
        assert resp.json["summary"] == "WARN - load average: 3.10, 2.05, 1.01"
        assert resp.json["long_output"] == "15 min load: 0.01 (per core: 0.01)"
        assert resp.json["last_check"] == 1783942740
        assert resp.json["last_state_change"] == 1783942740
        assert resp.json["current_attempt"] == 2
        assert resp.json["max_check_attempts"] == 4
        assert resp.json["next_check"] == 1783942800
        assert resp.json["tags"] == {"criticality": "prod"}
        assert resp.json["labels"] == {
            "cmk/check_plugin": {"value": "cpu_load", "source": "discovered"}
        }
        assert resp.json["legacy_host_status_link"] == (
            f"view.py?view_name=hoststatus&site={_SITE_ID}&host={_HOSTNAME}"
        )
        assert resp.json["legacy_service_status_link"] == (
            f"view.py?view_name=service&site={_SITE_ID}&host={_HOSTNAME}&service=CPU+load"
        )
        assert resp.json["legacy_service_graphs_link"] == (
            f"view.py?view_name=service_graphs&site={_SITE_ID}&host={_HOSTNAME}&service=CPU+load"
        )

    @pytest.mark.parametrize(
        "columns, expected_icons",
        [
            pytest.param(
                {"scheduled_downtime_depth": 1},
                ["downtime"],
                id="in scheduled downtime",
            ),
            pytest.param({"acknowledged": 1}, ["ack"], id="problem acknowledged"),
            pytest.param(
                {"notifications_enabled": 0},
                ["notif-disabled"],
                id="notifications disabled",
            ),
            pytest.param(
                {"scheduled_downtime_depth": 2, "acknowledged": 1, "notifications_enabled": 0},
                ["downtime", "ack", "notif-disabled"],
                id="all modes at once",
            ),
        ],
    )
    @time_machine.travel("2026-07-13 11:39:00+00:00", tick=False)
    def test_modes_reflect_the_service_state(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        columns: dict[str, int],
        expected_icons: list[str],
    ) -> None:
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": _SERVICE_DESCRIPTION,
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "pnpgraph_present": 0,
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_name": _HOSTNAME,
                    "state": 2,
                    "has_been_checked": 1,
                    "plugin_output": "CRIT - load average: 9.10, 8.05, 7.01",
                    "last_check": time.time(),
                    "last_state_change": time.time(),
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "host_alias": _HOST_ALIAS,
                    "host_filename": "/wato/hosts.mk",
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_acknowledged": 0,
                    "host_scheduled_downtime_depth": 0,
                    "contact_groups": ["all"],
                    "long_plugin_output": "15 min load: 0.01 (per core: 0.01)",
                    "current_attempt": 2,
                    "max_check_attempts": 4,
                    "next_check": time.time() + 60,
                    "contacts": ["hh"],
                    "tags": {"criticality": "prod"},
                    "labels": {"cmk/check_plugin": "cpu_load"},
                    "label_sources": {"cmk/check_plugin": "discovered"},
                    "host_labels": {},
                    **columns,
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICE_OVERVIEW_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                f"Filter: description = {_SERVICE_DESCRIPTION}",
                "And: 2",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.get_service_overview(
                hostname=_HOSTNAME, site_id=_SITE_ID, service_name=_SERVICE_DESCRIPTION
            )

        assert [mode["icon_name"] for mode in resp.json["modes"]] == expected_icons

    @staticmethod
    def _get_overview_link(
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        field: str = "legacy_service_parameters_link",
        service_name: str | None = None,
        row_overrides: Mapping[str, object] | None = None,
    ) -> str | None:
        service_name = service_name or _SERVICE_DESCRIPTION
        mock_livestatus.add_table(
            "services",
            [{**_OVERVIEW_SERVICE_ROW, "description": service_name, **(row_overrides or {})}],
        )
        _expect_service_overview_query(mock_livestatus, service_name=service_name)
        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.get_service_overview(
                hostname=_HOSTNAME, site_id=_SITE_ID, service_name=service_name
            )
        link: str | None = resp.json[field]
        return link

    def test_no_graphs_link_for_a_service_without_recorded_time_series(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        assert (
            self._get_overview_link(
                clients,
                mock_livestatus,
                field="legacy_service_graphs_link",
                row_overrides={"pnpgraph_present": 0},
            )
            is None
        )

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_links_parameters_of_a_host_setup_grants(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")

        assert self._get_overview_link(clients, mock_livestatus) == (
            f"wato.py?mode=object_parameters&host={_HOSTNAME}&service=CPU+load"
        )

    def test_no_parameters_link_for_a_host_setup_does_not_grant(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        assert self._get_overview_link(clients, mock_livestatus) is None

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_no_parameters_link_while_setup_is_disabled(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        set_config: SetConfig,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")

        with set_config(wato_enabled=False):
            assert self._get_overview_link(clients, mock_livestatus) is None

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_no_parameters_link_for_a_user_who_may_not_see_rulesets(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        load_config: Config,
        set_config: SetConfig,
    ) -> None:
        # Setup grants the host, so only the missing permission withholds the link.
        clients.HostConfig.create(_HOSTNAME, folder="/")
        roles = roles_without_permission(load_config, "admin", "wato.rulesets")
        # Setup waives the rules permission for those who may see all of it.
        roles["admin"]["permissions"]["wato.seeall"] = False

        with set_config(roles=roles):
            assert self._get_overview_link(clients, mock_livestatus) is None

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_links_discovery_of_a_host_setup_grants(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")

        assert self._get_overview_link(
            clients,
            mock_livestatus,
            field="legacy_service_discovery_link",
            service_name="Check_MK Discovery",
        ) == (f"wato.py?mode=inventory&host={_HOSTNAME}")

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_no_discovery_link_for_other_services(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")

        assert (
            self._get_overview_link(clients, mock_livestatus, field="legacy_service_discovery_link")
            is None
        )

    def test_no_discovery_link_for_a_host_setup_does_not_grant(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        assert (
            self._get_overview_link(
                clients,
                mock_livestatus,
                field="legacy_service_discovery_link",
                service_name="Check_MK Discovery",
            )
            is None
        )

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_no_discovery_link_while_setup_is_disabled(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        set_config: SetConfig,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")

        with set_config(wato_enabled=False):
            assert (
                self._get_overview_link(
                    clients,
                    mock_livestatus,
                    field="legacy_service_discovery_link",
                    service_name="Check_MK Discovery",
                )
                is None
            )

    @pytest.mark.parametrize(
        "lacking",
        [
            pytest.param(("wato.use",), id="without Use Setup"),
            pytest.param(
                ("wato.hosts", "wato.seeall"),
                id="without Host management and Read access to all modules",
            ),
        ],
    )
    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_no_discovery_link_for_a_user_who_may_not_run_a_discovery(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        lacking: tuple[str, ...],
    ) -> None:
        # The host is in Setup, so only the missing permissions can hide the link.
        clients.HostConfig.create(_HOSTNAME, folder="/")
        _log_in_with_admin_role_lacking(clients, *lacking)

        assert (
            self._get_overview_link(
                clients,
                mock_livestatus,
                field="legacy_service_discovery_link",
                service_name="Check_MK Discovery",
            )
            is None
        )

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_links_discovery_for_a_host_manager_without_read_access_to_all_modules(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")
        _log_in_with_admin_role_lacking(clients, "wato.seeall")

        assert self._get_overview_link(
            clients,
            mock_livestatus,
            field="legacy_service_discovery_link",
            service_name="Check_MK Discovery",
        ) == (f"wato.py?mode=inventory&host={_HOSTNAME}")

    @time_machine.travel("2026-07-13 11:39:00+00:00", tick=False)
    def test_passive_service_has_no_next_check(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": _SERVICE_DESCRIPTION,
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "pnpgraph_present": 0,
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 1,
                    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
                    "last_check": time.time(),
                    "last_state_change": time.time(),
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "host_alias": _HOST_ALIAS,
                    "host_filename": "/wato/hosts.mk",
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_acknowledged": 0,
                    "host_scheduled_downtime_depth": 0,
                    "contact_groups": ["all"],
                    "long_plugin_output": "",
                    "current_attempt": 1,
                    "max_check_attempts": 1,
                    "next_check": 0,
                    "contacts": ["hh"],
                    "labels": {},
                    "label_sources": {},
                    "host_labels": {},
                    "tags": {},
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICE_OVERVIEW_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                f"Filter: description = {_SERVICE_DESCRIPTION}",
                "And: 2",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.get_service_overview(
                hostname=_HOSTNAME, site_id=_SITE_ID, service_name=_SERVICE_DESCRIPTION
            )

        assert resp.json["next_check"] is None

    @time_machine.travel("2026-07-13 11:39:00+00:00", tick=False)
    def test_pending_service_has_no_last_check(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": _SERVICE_DESCRIPTION,
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "pnpgraph_present": 0,
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_name": _HOSTNAME,
                    "state": 0,
                    "has_been_checked": 0,
                    "plugin_output": "",
                    "last_check": 0,
                    "last_state_change": time.time(),
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "host_alias": _HOST_ALIAS,
                    "host_filename": "/wato/hosts.mk",
                    "host_state": 0,
                    "host_has_been_checked": 1,
                    "host_acknowledged": 0,
                    "host_scheduled_downtime_depth": 0,
                    "contact_groups": ["all"],
                    "long_plugin_output": "",
                    "current_attempt": 1,
                    "max_check_attempts": 1,
                    "next_check": time.time() + 60,
                    "contacts": ["hh"],
                    "labels": {},
                    "label_sources": {},
                    "host_labels": {},
                    "tags": {},
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICE_OVERVIEW_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                f"Filter: description = {_SERVICE_DESCRIPTION}",
                "And: 2",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.get_service_overview(
                hostname=_HOSTNAME, site_id=_SITE_ID, service_name=_SERVICE_DESCRIPTION
            )

        assert resp.json["last_check"] is None
        assert resp.json["state"] == "PENDING"

    @time_machine.travel("2026-07-13 11:39:00+00:00", tick=False)
    def test_pending_host_state_on_a_never_checked_host(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table(
            "services",
            [
                {
                    "description": _SERVICE_DESCRIPTION,
                    "perf_data": "",
                    "check_command": "check_mk-test",
                    "pnpgraph_present": 0,
                    "check_type": 0,
                    "cached_at": 0,
                    "cache_interval": 0,
                    "host_name": _HOSTNAME,
                    "state": 1,
                    "has_been_checked": 1,
                    "plugin_output": "WARN - load average: 3.10, 2.05, 1.01",
                    "last_check": time.time(),
                    "last_state_change": time.time(),
                    "acknowledged": 0,
                    "scheduled_downtime_depth": 0,
                    "notifications_enabled": 1,
                    "comments": [],
                    "modified_attributes_list": [],
                    "active_checks_enabled": 1,
                    "accept_passive_checks": 1,
                    "in_notification_period": 1,
                    "in_service_period": 1,
                    "in_check_period": 1,
                    "in_passive_check_period": 1,
                    "is_flapping": 0,
                    "staleness": 0.0,
                    "host_alias": _HOST_ALIAS,
                    "host_filename": "/wato/hosts.mk",
                    "host_state": 0,
                    "host_has_been_checked": 0,
                    "host_acknowledged": 0,
                    "host_scheduled_downtime_depth": 0,
                    "contact_groups": ["all"],
                    "long_plugin_output": "",
                    "current_attempt": 1,
                    "max_check_attempts": 1,
                    "next_check": time.time() + 60,
                    "contacts": ["hh"],
                    "labels": {},
                    "label_sources": {},
                    "host_labels": {},
                    "tags": {},
                }
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICE_OVERVIEW_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                f"Filter: description = {_SERVICE_DESCRIPTION}",
                "And: 2",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.get_service_overview(
                hostname=_HOSTNAME, site_id=_SITE_ID, service_name=_SERVICE_DESCRIPTION
            )

        assert resp.json["host_state"] == "PENDING"

    def test_unknown_service_returns_404(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("services", [])
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Columns: {_SERVICE_OVERVIEW_COLUMNS}",
                f"Filter: host_name = {_HOSTNAME}",
                "Filter: description = not-a-service",
                "And: 2",
            ],
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.get_service_overview(
                hostname=_HOSTNAME,
                site_id=_SITE_ID,
                service_name="not-a-service",
                expect_ok=False,
            )

        assert resp.status_code == HTTPStatus.NOT_FOUND

    def test_the_overview_queries_only_the_services_the_user_may_see(
        self,
        clients: ClientRegistry,
        with_user: tuple[UserId, str],
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.MonitorHosts.set_credentials(*with_user)
        mock_livestatus.add_table("services", [_OVERVIEW_SERVICE_ROW])
        _expect_service_overview_query(mock_livestatus, auth_user=with_user[0])

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.get_service_overview(
                hostname=_HOSTNAME, site_id=_SITE_ID, service_name=_SERVICE_DESCRIPTION
            )

        assert resp.json["name"] == _SERVICE_DESCRIPTION

    def test_unknown_site_is_rejected(self, clients: ClientRegistry) -> None:
        resp = clients.MonitorHosts.get_service_overview(
            hostname=_HOSTNAME,
            site_id="no-such-site",
            service_name=_SERVICE_DESCRIPTION,
            expect_ok=False,
        )
        assert resp.status_code == HTTPStatus.BAD_REQUEST

    def test_invalid_credentials(self, clients: ClientRegistry) -> None:
        client = clients.MonitorHosts
        client.set_credentials("foouser", "barpassword")

        resp = client.get_service_overview(
            hostname=_HOSTNAME,
            site_id=_SITE_ID,
            service_name=_SERVICE_DESCRIPTION,
            expect_ok=False,
        )

        assert resp.status_code == HTTPStatus.UNAUTHORIZED
        assert "credentials" in resp.json["detail"]


class TestMonitorHostServicesReschedule:
    def test_reschedule_sends_forced_check_command(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        _expect_service_lookup(mock_livestatus, state=0)
        mock_livestatus.expect_query(
            f"COMMAND [...] SCHEDULE_FORCED_SVC_CHECK;{_HOSTNAME};{_SERVICE_DESCRIPTION};...",
            match_type="ellipsis",
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.reschedule_services(services=[_SERVICE_REF])

        assert resp.json["rescheduled"] == 1

    def test_reschedule_sends_one_command_per_service(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table(
            "services",
            [
                {"host_name": _HOSTNAME, "description": _SERVICE_DESCRIPTION, "state": 0},
                {"host_name": _HOSTNAME, "description": "Memory", "state": 0},
            ],
        )
        mock_livestatus.expect_query(
            f"GET services\nColumns: host_name description state\n"
            f"Filter: host_name = {_HOSTNAME}\nFilter: description = {_SERVICE_DESCRIPTION}\nAnd: 2\n"
            f"Filter: host_name = {_HOSTNAME}\nFilter: description = Memory\nAnd: 2\nOr: 2",
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            f"COMMAND [...] SCHEDULE_FORCED_SVC_CHECK;{_HOSTNAME};{_SERVICE_DESCRIPTION};...",
            match_type="ellipsis",
        )
        mock_livestatus.expect_query(
            f"COMMAND [...] SCHEDULE_FORCED_SVC_CHECK;{_HOSTNAME};Memory;...",
            match_type="ellipsis",
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.reschedule_services(
                services=[
                    _SERVICE_REF,
                    {"site_id": _SITE_ID, "host_name": _HOSTNAME, "name": "Memory"},
                ],
                spread_minutes=5,
            )

        assert resp.json["rescheduled"] == 2

    def test_reschedule_without_services_touches_no_site(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.reschedule_services(services=[])

        assert resp.json["rescheduled"] == 0

    def test_negative_spread_is_rejected(self, clients: ClientRegistry) -> None:
        resp = clients.MonitorHosts.reschedule_services(
            services=[_SERVICE_REF],
            spread_minutes=-1,
            expect_ok=False,
        )

        assert resp.status_code == HTTPStatus.BAD_REQUEST

    def test_invalid_credentials(self, clients: ClientRegistry) -> None:
        client = clients.MonitorHosts
        client.set_credentials("foouser", "barpassword")

        resp = client.reschedule_services(
            services=[_SERVICE_REF],
            expect_ok=False,
        )

        assert resp.status_code == HTTPStatus.UNAUTHORIZED
        assert "credentials" in resp.json["detail"]

    @pytest.mark.parametrize(
        "denied_permission, expected_reason",
        [
            pytest.param("action.reschedule", "Reschedule checks", id="the reschedule permission"),
            pytest.param(
                "general.act",
                "Perform commands in views",
                id="the general permission to act on monitored objects",
            ),
        ],
    )
    def test_reschedule_is_refused_without_a_required_permission(
        self,
        clients: ClientRegistry,
        with_user: tuple[UserId, str],
        load_config: Config,
        set_config: SetConfig,
        mock_livestatus: MockLiveStatusConnection,
        denied_permission: str,
        expected_reason: str,
    ) -> None:
        # The page only hides an action the user may not perform; the endpoint refuses it too,
        # and no command reaches the core (none is expected).
        clients.MonitorHosts.set_credentials(*with_user)
        roles = roles_without_permission(load_config, "user", denied_permission)

        with set_config(roles=roles), mock_livestatus(expect_status_query=False):
            resp = clients.MonitorHosts.reschedule_services(
                services=[_SERVICE_REF],
                expect_ok=False,
            )

        assert resp.status_code == HTTPStatus.FORBIDDEN
        assert expected_reason in resp.json["detail"]

    def test_reschedule_sends_each_command_to_the_site_named_for_its_service(
        self,
        clients: ClientRegistry,
        set_config: SetConfig,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        # The mock keeps one expectation queue per site, so a command sent to the wrong site
        # finds nothing waiting for it there and fails the test.
        mock_livestatus.add_table(
            "services", [{"host_name": _HOSTNAME, "description": _SERVICE_DESCRIPTION, "state": 0}]
        )
        mock_livestatus.add_table(
            "services",
            [{"host_name": "gestern", "description": "Memory", "state": 0}],
            site=_OTHER_SITE_ID,
        )
        mock_livestatus.expect_query(
            f"GET services\nColumns: host_name description state\n"
            f"Filter: host_name = {_HOSTNAME}\nFilter: description = {_SERVICE_DESCRIPTION}\nAnd: 2\n"
            "Filter: host_name = gestern\nFilter: description = Memory\nAnd: 2\nOr: 2",
            sites=[_SITE_ID, _OTHER_SITE_ID],
        )
        mock_livestatus.expect_query(
            f"COMMAND [...] SCHEDULE_FORCED_SVC_CHECK;{_HOSTNAME};{_SERVICE_DESCRIPTION};...",
            match_type="ellipsis",
            sites=[_SITE_ID],
        )
        mock_livestatus.expect_query(
            "COMMAND [...] SCHEDULE_FORCED_SVC_CHECK;gestern;Memory;...",
            match_type="ellipsis",
            sites=[_OTHER_SITE_ID],
        )

        with (
            set_config(sites=site_configurations([_SITE_ID, _OTHER_SITE_ID, "local"])),
            mock_livestatus(expect_status_query=True),
        ):
            resp = clients.MonitorHosts.reschedule_services(
                services=[
                    _SERVICE_REF,
                    {"site_id": _OTHER_SITE_ID, "host_name": "gestern", "name": "Memory"},
                ]
            )

        assert resp.json["rescheduled"] == 2


class TestMonitorServiceActionsAsAUser:
    """A normal user acts on a service they may see; each action looks it up as that user first."""

    def test_a_user_acknowledges_the_problem_of_a_service(
        self,
        clients: ClientRegistry,
        with_user: tuple[UserId, str],
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.MonitorHosts.set_credentials(*with_user)
        _expect_service_lookup(mock_livestatus, state=2, auth_user=with_user[0])
        mock_livestatus.expect_query(
            f"COMMAND [...] ACKNOWLEDGE_SVC_PROBLEM;{_HOSTNAME};{_SERVICE_DESCRIPTION};...",
            match_type="ellipsis",
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.acknowledge_services(
                services=[_SERVICE_REF], comment="Working on it"
            )

        assert resp.json["acknowledged"] == 1

    def test_a_user_schedules_a_downtime_for_a_service(
        self,
        clients: ClientRegistry,
        with_user: tuple[UserId, str],
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.MonitorHosts.set_credentials(*with_user)
        _expect_service_lookup(mock_livestatus, state=0, auth_user=with_user[0])
        mock_livestatus.expect_query(
            f"COMMAND [...] SCHEDULE_SVC_DOWNTIME;{_HOSTNAME};{_SERVICE_DESCRIPTION};...",
            match_type="ellipsis",
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.schedule_service_downtime(
                services=[_SERVICE_REF],
                comment="Maintenance",
                start_time="2026-07-21T17:00:00Z",
                end_time="2026-07-21T19:00:00Z",
            )

        assert resp.json["scheduled"] == 1


# The entries resolve their icons in the theme, which has no icon files here.
@pytest.mark.usefixtures("patch_theme")
class TestMonitorServiceActionMenu:
    def test_unknown_site_is_rejected(self, clients: ClientRegistry) -> None:
        resp = clients.MonitorHosts.service_action_menu(
            hostname=_HOSTNAME,
            site_id="no-such-site",
            service_name=_SERVICE_DESCRIPTION,
            expect_ok=False,
        )

        assert resp.status_code == HTTPStatus.BAD_REQUEST

    def test_missing_service_returns_404(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("services", [])
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Filter: host_name = {_HOSTNAME}",
                "Filter: service_description = No such service",
            ],
            match_type="loose",
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.service_action_menu(
                hostname=_HOSTNAME,
                site_id=_SITE_ID,
                service_name="No such service",
                expect_ok=False,
            )

        assert resp.status_code == HTTPStatus.NOT_FOUND

    def test_existing_service_lists_its_actions(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        mock_livestatus.add_table("services", [_ACTION_MENU_SERVICE_ROW])
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Filter: host_name = {_HOSTNAME}",
                f"Filter: service_description = {_SERVICE_DESCRIPTION}",
            ],
            match_type="loose",
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.service_action_menu(
                hostname=_HOSTNAME,
                site_id=_SITE_ID,
                service_name=_SERVICE_DESCRIPTION,
                expect_ok=False,
            )

        assert resp.status_code == HTTPStatus.OK
        assert resp.json["items"]

    def test_normal_user_sees_the_actions_of_an_existing_service(
        self,
        clients: ClientRegistry,
        with_user: tuple[UserId, str],
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        client = clients.MonitorHosts
        client.set_credentials(*with_user)
        mock_livestatus.add_table("services", [_ACTION_MENU_SERVICE_ROW])
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Filter: host_name = {_HOSTNAME}",
                f"Filter: service_description = {_SERVICE_DESCRIPTION}",
            ],
            match_type="loose",
            sites=[_SITE_ID],
        )

        with mock_livestatus(expect_status_query=True):
            resp = client.service_action_menu(
                hostname=_HOSTNAME,
                site_id=_SITE_ID,
                service_name=_SERVICE_DESCRIPTION,
                expect_ok=False,
            )

        assert resp.status_code == HTTPStatus.OK
        assert resp.json["items"]

    def test_invalid_credentials(self, clients: ClientRegistry) -> None:
        client = clients.MonitorHosts
        client.set_credentials("foouser", "barpassword")

        resp = client.service_action_menu(
            hostname=_HOSTNAME,
            site_id=_SITE_ID,
            service_name=_SERVICE_DESCRIPTION,
            expect_ok=False,
        )

        assert resp.status_code == HTTPStatus.UNAUTHORIZED
        assert "credentials" in resp.json["detail"]

    @staticmethod
    def _menu_urls(
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        include_setup_links: bool | None,
        row_overrides: Mapping[str, object] | None = None,
    ) -> list[str]:
        mock_livestatus.add_table(
            "services", [{**_ACTION_MENU_SERVICE_ROW, **(row_overrides or {})}]
        )
        mock_livestatus.expect_query(
            [
                "GET services",
                f"Filter: host_name = {_HOSTNAME}",
                f"Filter: service_description = {_SERVICE_DESCRIPTION}",
            ],
            match_type="loose",
            sites=[_SITE_ID],
        )
        with mock_livestatus(expect_status_query=True):
            resp = clients.MonitorHosts.service_action_menu(
                hostname=_HOSTNAME,
                site_id=_SITE_ID,
                service_name=_SERVICE_DESCRIPTION,
                include_setup_links=include_setup_links,
            )
        return [item["url"] for item in resp.json["items"]]

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_lists_the_parameters_of_a_host_setup_grants_when_asked(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")

        urls = self._menu_urls(clients, mock_livestatus, include_setup_links=True)

        assert f"wato.py?mode=object_parameters&host={_HOSTNAME}&service=CPU+load" in urls

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_lists_the_parameters_ahead_of_the_other_actions(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        # The row puts its reschedule ahead of the menu, so the parameters follow it right away.
        clients.HostConfig.create(_HOSTNAME, folder="/")

        urls = self._menu_urls(clients, mock_livestatus, include_setup_links=True)

        assert "mode=object_parameters" in urls[0]

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_no_parameters_for_a_shadow_service(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")

        urls = self._menu_urls(
            clients,
            mock_livestatus,
            include_setup_links=True,
            row_overrides={"service_check_type": 2},
        )

        assert not any("mode=object_parameters" in url for url in urls)

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_no_parameters_where_the_rule_editor_icon_is_hidden(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
        set_config: SetConfig,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")

        with set_config(multisite_draw_ruleicon=False):
            urls = self._menu_urls(clients, mock_livestatus, include_setup_links=True)

        assert not any("mode=object_parameters" in url for url in urls)

    def test_no_parameters_for_a_host_setup_does_not_grant(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        urls = self._menu_urls(clients, mock_livestatus, include_setup_links=True)

        assert not any("mode=object_parameters" in url for url in urls)

    @pytest.mark.usefixtures("suppress_remote_automation_calls")
    def test_no_parameters_unless_asked(
        self,
        clients: ClientRegistry,
        mock_livestatus: MockLiveStatusConnection,
    ) -> None:
        clients.HostConfig.create(_HOSTNAME, folder="/")

        urls = self._menu_urls(clients, mock_livestatus, include_setup_links=None)

        assert not any("mode=object_parameters" in url for url in urls)


_SITE_ID = "NO_SITE"
_HOSTNAME = "heute"
_SERVICE_DESCRIPTION = "CPU load"
_ACTION_MENU_SERVICE_ROW = {
    "host_name": _HOSTNAME,
    "host_address": "127.0.0.1",
    "host_alias": "heute",
    "host_filename": "/wato/hosts.mk",
    "host_check_type": 0,
    "host_check_command": "check-mk-host-smart",
    "host_custom_variable_names": [],
    "host_custom_variable_values": [],
    "service_host_name": _HOSTNAME,
    "service_description": _SERVICE_DESCRIPTION,
    "service_service_description": _SERVICE_DESCRIPTION,
    "service_check_type": 0,
    "service_check_command": "check_mk-cpu_loads",
    "service_active_checks_enabled": 1,
    "service_pnpgraph_present": 0,
    "service_action_url_expanded": "",
    "service_notes_url_expanded": "",
    "service_custom_variable_names": [],
    "service_custom_variable_values": [],
    "service_cached_at": 0,
    "service_cache_interval": 0,
}
_HOST_ALIAS = "Web Server"
_OVERVIEW_SERVICE_ROW = {
    "description": _SERVICE_DESCRIPTION,
    "perf_data": "",
    "check_command": "check_mk-test",
    "pnpgraph_present": 0,
    "check_type": 0,
    "cached_at": 0,
    "cache_interval": 0,
    "host_name": _HOSTNAME,
    "state": 0,
    "has_been_checked": 1,
    "plugin_output": "OK - load average: 0.10, 0.05, 0.01",
    "last_check": 0,
    "last_state_change": 0,
    "acknowledged": 0,
    "scheduled_downtime_depth": 0,
    "notifications_enabled": 1,
    "comments": [],
    "modified_attributes_list": [],
    "active_checks_enabled": 1,
    "accept_passive_checks": 1,
    "in_notification_period": 1,
    "in_service_period": 1,
    "in_check_period": 1,
    "in_passive_check_period": 1,
    "is_flapping": 0,
    "staleness": 0.0,
    "host_alias": _HOST_ALIAS,
    "host_filename": "/wato/hosts.mk",
    "host_state": 0,
    "host_has_been_checked": 1,
    "host_acknowledged": 0,
    "host_scheduled_downtime_depth": 0,
    "contact_groups": ["all"],
    "long_plugin_output": "",
    "current_attempt": 1,
    "max_check_attempts": 1,
    "next_check": 0,
    "contacts": [],
    "labels": {},
    "label_sources": {},
    "host_labels": {},
    "tags": {},
}
_SERVICE_OVERVIEW_COLUMNS = (
    "description host_name state has_been_checked plugin_output last_check last_state_change "
    "acknowledged "
    "scheduled_downtime_depth notifications_enabled comments modified_attributes_list active_checks_enabled accept_passive_checks in_notification_period in_service_period in_check_period in_passive_check_period is_flapping staleness host_alias host_state "
    "host_has_been_checked host_acknowledged host_scheduled_downtime_depth contact_groups "
    "long_plugin_output "
    "current_attempt max_check_attempts next_check tags labels label_sources perf_data "
    "check_command pnpgraph_present check_type cached_at cache_interval host_labels "
    "host_filename"
)
_SERVICE_REF = {"site_id": _SITE_ID, "host_name": _HOSTNAME, "name": _SERVICE_DESCRIPTION}
_LIMIT = 1000
_OTHER_SITE_ID = "remote"
_SERVICES_COLUMNS = (
    "description host_name state has_been_checked plugin_output acknowledged "
    "scheduled_downtime_depth "
    "notifications_enabled comments modified_attributes_list active_checks_enabled accept_passive_checks in_notification_period in_service_period in_check_period in_passive_check_period is_flapping staleness last_check last_state_change perf_data "
    "check_command check_type cached_at cache_interval host_state host_has_been_checked"
)
_DEFAULT_ORDER_BY = "OrderBy: description asc natural"


def _expect_list_services_queries(
    mock_livestatus: MockLiveStatusConnection, *, extra_columns: str = "", site: str = _SITE_ID
) -> None:
    mock_livestatus.expect_query(
        [
            "GET hosts",
            "Columns: name",
            f"Filter: name = {_HOSTNAME}",
            "Limit: 1",
        ],
        sites=[site],
    )
    mock_livestatus.expect_query(
        [
            "GET services",
            f"Columns: {_SERVICES_COLUMNS}{' ' + extra_columns if extra_columns else ''}",
            f"Filter: host_name = {_HOSTNAME}",
            _DEFAULT_ORDER_BY,
            f"Limit: {_LIMIT}",
        ],
        sites=[site],
    )
    mock_livestatus.expect_query(
        [
            "GET services",
            "Stats: state >= 0",
            f"Filter: host_name = {_HOSTNAME}",
        ],
        sites=[site],
    )


def _log_in_with_admin_role_lacking(clients: ClientRegistry, *permissions: str) -> None:
    # Not the built-in admin role, which always holds "Use Setup".
    clients.UserRole.clone(body={"role_id": "admin", "new_role_id": "restricted"})
    clients.UserRole.edit(
        role_id="restricted",
        body={"new_permissions": dict.fromkeys(permissions, "no")},
    )
    clients.User.create(
        username="restricted",
        fullname="restricted",
        roles=["restricted"],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )
    clients.MonitorHosts.set_credentials("restricted", "supersecretish")


def _expect_service_overview_query(
    mock_livestatus: MockLiveStatusConnection,
    *,
    service_name: str = _SERVICE_DESCRIPTION,
    auth_user: UserId | None = None,
) -> None:
    # A user who may not see everything queries with an AuthUser line.
    restriction = [] if auth_user is None else [f"AuthUser: {auth_user}"]
    mock_livestatus.expect_query(
        [
            "GET services",
            f"Columns: {_SERVICE_OVERVIEW_COLUMNS}",
            f"Filter: host_name = {_HOSTNAME}",
            f"Filter: description = {service_name}",
            "And: 2",
            *restriction,
        ],
        sites=[_SITE_ID],
    )


def _expect_service_lookup(
    mock_livestatus: MockLiveStatusConnection, *, state: int, auth_user: UserId | None = None
) -> None:
    mock_livestatus.add_table(
        "services",
        [{"host_name": _HOSTNAME, "description": _SERVICE_DESCRIPTION, "state": state}],
    )
    restriction = [] if auth_user is None else [f"AuthUser: {auth_user}"]
    mock_livestatus.expect_query(
        [
            "GET services",
            "Columns: host_name description state",
            f"Filter: host_name = {_HOSTNAME}",
            f"Filter: description = {_SERVICE_DESCRIPTION}",
            "And: 2",
            *restriction,
        ],
        sites=[_SITE_ID],
    )


def _service_row(name: str, *, state: int) -> ResultEntry:
    return {
        "description": name,
        "host_name": _HOSTNAME,
        "state": state,
        "plugin_output": "",
        "acknowledged": 0,
        "scheduled_downtime_depth": 0,
        "is_flapping": 0,
        "has_been_checked": 1,
        "staleness": 0.0,
        "notifications_enabled": 1,
        "comments": [],
        "modified_attributes_list": [],
        "active_checks_enabled": 1,
        "accept_passive_checks": 1,
        "in_notification_period": 1,
        "in_service_period": 1,
        "in_check_period": 1,
        "in_passive_check_period": 1,
        "last_check": 1700000000,
        "last_state_change": 1700000060,
        "perf_data": "",
        "check_command": "check_mk-test",
        "check_type": 0,
        "cached_at": 0,
        "cache_interval": 0,
        "host_state": 0,
        "host_has_been_checked": 1,
        "labels": {},
        "label_sources": {},
        "tags": {},
    }
