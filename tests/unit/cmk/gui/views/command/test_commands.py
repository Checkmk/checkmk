#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import pytest

from cmk.ccc.hostaddress import HostName
from cmk.ccc.site import SiteId
from cmk.ccc.user import UserId
from cmk.gui.http import request
from cmk.gui.utils.html import HTML
from cmk.gui.views.command import commands
from cmk.gui.views.command.commands import (
    _acknowledgement_needs_removal,
    _query_downtime_ids_for_leaf,
    CommandScheduleDowntimesForm,
    NoRecurringDowntimes,
)
from cmk.livestatus_client import DeleteServiceDowntime
from cmk.livestatus_client.testing import MockLiveStatusConnection
from cmk.utils.servicename import ServiceName
from tests.unit.cmk.web_test_app import SetConfig

ACK_COMMENT_TABLE = [
    {"host_name": "myhost", "service_description": "", "id": 11, "entry_type": 4},
    {"host_name": "myhost", "service_description": "", "id": 13, "entry_type": 1},
    {"host_name": "otherhost", "service_description": "", "id": 14, "entry_type": 4},
    {"host_name": "myhost", "service_description": "CPU load", "id": 21, "entry_type": 4},
    {"host_name": "myhost", "service_description": "CPU load", "id": 22, "entry_type": 4},
    {"host_name": "myhost", "service_description": "CPU load", "id": 23, "entry_type": 1},
    {"host_name": "myhost", "service_description": "Memory", "id": 24, "entry_type": 4},
]
REMOTE_ACK_COMMENT_TABLE = [
    {"host_name": "myhost", "service_description": "", "id": 31, "entry_type": 4},
    {"host_name": "myhost", "service_description": "CPU load", "id": 32, "entry_type": 4},
]


@pytest.mark.parametrize(
    "service_description, comment_ids, removal_expected",
    [
        pytest.param("CPU load", [21, 22], True, id="all ack comments of a service"),
        pytest.param("", [11], True, id="all ack comments of a host"),
        pytest.param("CPU load", [21], False, id="one of several ack comments"),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_acknowledgement_needs_removal(
    mock_livestatus: MockLiveStatusConnection,
    service_description: str,
    comment_ids: list[int],
    removal_expected: bool,
) -> None:
    rows = [
        {
            "site": "local",
            "host_name": "myhost",
            "service_description": service_description,
            "comment_id": comment_id,
        }
        for comment_id in comment_ids
    ]
    mock_livestatus.add_table("comments", ACK_COMMENT_TABLE, site="local")
    mock_livestatus.add_table("comments", REMOTE_ACK_COMMENT_TABLE, site="remote")
    mock_livestatus.expect_query(
        [
            "GET comments",
            "Columns: host_name service_description id",
            "Filter: entry_type = 4",
        ],
        match_type="ellipsis",
    )

    with mock_livestatus():
        assert _acknowledgement_needs_removal(rows[0], rows) == removal_expected


@pytest.mark.usefixtures("request_context")
class TestRemoveDowntimesBI:
    def test_host(self, mock_livestatus: MockLiveStatusConnection) -> None:
        mock_livestatus.add_table(
            "downtimes",
            [
                {"id": 1, "host_name": "heute", "is_service": 0},
                {"id": 2, "host_name": "gestern", "is_service": 0},
                {"id": 3, "host_name": "zukunft", "is_service": 0},
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET downtimes",
                "Columns: id",
                "Filter: host_name = heute",
                "Filter: is_service = 0",
                "And: 2",
            ],
        )
        with mock_livestatus():
            assert _query_downtime_ids_for_leaf(None, HostName("heute"), service=None) == [1]

    def test_host_and_service(self, mock_livestatus: MockLiveStatusConnection) -> None:
        mock_livestatus.add_table(
            "downtimes",
            [
                {"id": 1, "host_name": "heute", "service_description": "CPU", "is_service": 1},
                {"id": 2, "host_name": "gestern", "service_description": "CPU", "is_service": 1},
                {"id": 3, "host_name": "zukunft", "service_description": "CPU", "is_service": 1},
            ],
        )
        mock_livestatus.expect_query(
            [
                "GET downtimes",
                "Columns: id",
                "Filter: host_name = heute",
                "Filter: service_description = CPU",
                "Filter: is_service = 1",
                "And: 3",
            ],
        )
        with mock_livestatus():
            assert _query_downtime_ids_for_leaf(None, HostName("heute"), ServiceName("CPU")) == [1]

    def test_not_found(self, mock_livestatus: MockLiveStatusConnection) -> None:
        mock_livestatus.expect_query(
            [
                "GET downtimes",
                "Columns: id",
                "Filter: host_name = heute",
                "Filter: is_service = 0",
                "And: 2",
            ],
        )
        with mock_livestatus():
            assert not _query_downtime_ids_for_leaf(None, HostName("heute"), service=None)


class TestRemoveDowntimeFromHostOrServiceDatasource:
    """A view whose painters do not fetch the downtime column.

    The rows of a user-defined host/service view only carry the columns its painters
    ask for, so ``service_downtimes`` / ``host_downtimes`` can be absent entirely.
    The ids are then looked up from the downtimes table instead; that lookup itself is
    covered by TestQueryDowntimeIdsForLeaf.
    """

    def test_service_row_without_the_downtimes_column(
        self,
        request_context: None,
        with_admin_login: UserId,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        queried_for: list[tuple[str | None, str, str | None]] = []

        def _fake_query(
            site: SiteId | None, host: HostName, service: ServiceName | None
        ) -> list[int]:
            queried_for.append((site, host, service))
            return [7]

        monkeypatch.setattr(commands, "_query_downtime_ids_for_leaf", _fake_query)

        result = commands._rm_downtime_from_hst_or_svc_datasource(
            commands.CommandRemoveDowntimesHostServicesTable,
            "SVC",
            {"site": "heute", "host_name": "heute", "service_description": "CPU"},
            [],
        )

        assert result is not None
        downtime_commands, _dialog = result
        assert list(downtime_commands) == [DeleteServiceDowntime(7)]
        assert queried_for == [("heute", "heute", "CPU")]

    def test_service_row_with_the_downtimes_column_does_not_query(
        self,
        request_context: None,
        with_admin_login: UserId,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _must_not_query(*_args: object) -> list[int]:
            raise AssertionError("the downtime ids are already in the row")

        monkeypatch.setattr(commands, "_query_downtime_ids_for_leaf", _must_not_query)

        result = commands._rm_downtime_from_hst_or_svc_datasource(
            commands.CommandRemoveDowntimesHostServicesTable,
            "SVC",
            {"host_name": "heute", "service_description": "CPU", "service_downtimes": ["7", ""]},
            [],
        )

        assert result is not None
        downtime_commands, _dialog = result
        assert list(downtime_commands) == [DeleteServiceDowntime(7)]


class TestDowntimeDurationPresets:
    """Downtime duration presets are admin configured, so their end can be absurd.

    ``user_downtime_timeranges`` entries carry a duration in seconds; a large enough
    one puts the resulting end timestamp outside the platform's time_t range.
    """

    @staticmethod
    def _form(monkeypatch: pytest.MonkeyPatch) -> CommandScheduleDowntimesForm:
        form = CommandScheduleDowntimesForm(NoRecurringDowntimes())
        monkeypatch.setattr(form, "_current_local_time", lambda: 0.0)
        return form

    def test_renders_a_button_for_a_usable_preset(
        self,
        request_context: None,
        set_config: SetConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        form = self._form(monkeypatch)

        with set_config(user_downtime_timeranges=[{"title": "2 hours", "end": 7200}]):
            assert "_downrange__7200" in str(form._get_duration_options())

    def test_skips_a_preset_whose_end_is_not_representable(
        self,
        request_context: None,
        set_config: SetConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        form = self._form(monkeypatch)

        with set_config(user_downtime_timeranges=[{"title": "far future", "end": 10**18}]):
            assert form._get_duration_options() == HTML.empty()


class TestDowntimeSpecsForHosts:
    """Scheduling host downtime from a service view.

    ``action_rows`` are the rows of whichever view the user selected in, so they only
    carry the columns that view's painters ask for -- ``host_name`` can be absent.
    The rows are used to count the affected hosts; the commands themselves come from
    ``spec``, so a missing column must not take the page down.
    """

    @staticmethod
    def _specs(action_rows: list[dict[str, str]]) -> tuple[str, list[str], list[dict[str, str]]]:
        form = CommandScheduleDowntimesForm(NoRecurringDowntimes())
        request.set_var("_down_host", "1")
        return form._downtime_specs("SVC", {"site": "heute"}, action_rows, "myhost;CPU")

    def test_counts_one_row_per_affected_host(
        self, request_context: None, with_admin_login: UserId
    ) -> None:
        cmdtag, specs, action_rows = self._specs(
            [
                {"site": "heute", "host_name": "myhost"},
                {"site": "heute", "host_name": "myhost"},
                {"site": "heute", "host_name": "otherhost"},
            ]
        )

        assert cmdtag == "HOST"
        assert specs == ["myhost"]
        assert [r["host_name"] for r in action_rows] == ["myhost", "otherhost"]

    def test_tolerates_rows_without_the_host_name_column(
        self, request_context: None, with_admin_login: UserId
    ) -> None:
        cmdtag, specs, action_rows = self._specs([{"site": "heute"}, {"site": "heute"}])

        assert cmdtag == "HOST"
        assert specs == ["myhost"]
        assert len(action_rows) == 1


class TestDowntimeSpecsForAggregations:
    """Scheduling host downtime from the BI aggregation views.

    BI rows carry their sites in ``aggr_hosts`` only -- there is no ``site`` column.
    """

    @pytest.mark.usefixtures("request_context")
    def test_host_downtime_checks_visibility_on_each_leaf_site(
        self, with_user_login: UserId, mock_livestatus: MockLiveStatusConnection
    ) -> None:
        row = {"aggr_hosts": [("local", "myhost"), ("remote", "otherhost")]}
        other_aggregation = {"aggr_hosts": [("remote", "otherhost"), ("NO_SITE", "thirdhost")]}
        mock_livestatus.add_table("hosts", [{"name": "myhost"}], site="local")
        mock_livestatus.add_table("hosts", [{"name": "otherhost"}], site="remote")
        mock_livestatus.add_table("hosts", [{"name": "thirdhost"}], site="NO_SITE")
        mock_livestatus.expect_query(
            ["GET hosts", "Columns: name", f"AuthUser: {with_user_login}"],
            sites=["local", "remote", "NO_SITE"],
        )
        request.set_var("_down_host", "1")

        with mock_livestatus():
            CommandScheduleDowntimesForm(NoRecurringDowntimes())._downtime_specs(
                "SVC", row, [row, other_aggregation], "myhost;CPU"
            )
