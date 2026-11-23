#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from cmk.bi.aggregation import BIAggregation
from cmk.bi.lib import SitesCallback
from cmk.bi.node_generator import BINodeGenerator
from cmk.bi.rule import BIRule
from cmk.bi.rule_interface import bi_rule_id_registry
from cmk.ccc.site import SiteId
from cmk.gui.bi._preview import aggregation_preview, rule_preview
from cmk.livestatus_client import LivestatusResponse, LivestatusRow, Query

_SITE = SiteId("heute")
_RULE_ID = "preview_rule"


@dataclass(frozen=True)
class _Host:
    name: str
    is_contact: bool
    services: Mapping[str, bool] = field(default_factory=dict)
    """Service description -> whether livestatus authorizes the user for the service"""
    children: Sequence[str] = ()


@dataclass(frozen=True)
class _FakeMonitoring:
    """Livestatus as BI queries it

    The fetch of the full structure data is unfiltered. Every other query
    runs with the user's BI authorization: it only returns what the user is
    a contact for, unless the user may see all objects in BI.
    """

    hosts: Sequence[_Host]
    user_sees_all: bool = False

    def sites_callback(self) -> SitesCallback:
        return SitesCallback(
            all_sites_with_id_and_online=lambda: [(_SITE, True)],
            query=self.query,
            translate=lambda s: s,
        )

    def query(
        self,
        query: Query,
        only_sites: list[SiteId] | None = None,  # noqa: ARG002
        fetch_full_data: bool = False,
    ) -> LivestatusResponse:
        table, columns = _table_and_columns(query)
        tables: Mapping[str, Sequence[Mapping[str, object]]] = {
            "status": [{"program_start": 1}],
            "hosts": [
                self._host_row(host, fetch_full_data)
                for host in self.hosts
                if self._visible(host.is_contact, fetch_full_data)
            ],
            "services": [
                {"host_name": host.name, "description": description, "tags": {}, "labels": {}}
                for host in self.hosts
                for description, is_contact in host.services.items()
                if self._visible(is_contact, fetch_full_data)
            ],
        }
        return LivestatusResponse(
            [LivestatusRow([_SITE, *(row[column] for column in columns)]) for row in tables[table]]
        )

    def _visible(self, is_contact: bool, fetch_full_data: bool) -> bool:
        return fetch_full_data or self.user_sees_all or is_contact

    def _host_row(self, host: _Host, fetch_full_data: bool) -> Mapping[str, object]:
        return {
            "host_name": host.name,
            "host_services": [
                description
                for description, is_contact in host.services.items()
                if self._visible(is_contact, fetch_full_data)
            ],
            "host_tags": {},
            "host_labels": {},
            "host_childs": list(host.children),
            "host_parents": [other.name for other in self.hosts if host.name in other.children],
            "host_alias": f"{host.name} alias",
            "host_filename": "/wato/hosts.mk",
        }


def _table_and_columns(query: Query) -> tuple[str, list[str]]:
    lines = str(query).splitlines()
    table = lines[0].removeprefix("GET ")
    columns = next(line for line in lines if line.startswith("Columns: ")).removeprefix("Columns: ")
    if table == "hosts":
        # Livestatus accepts host columns with and without the "host_" prefix
        return table, [c if c.startswith("host_") else f"host_{c}" for c in columns.split()]
    return table, columns.split()


def _host_search(refer_to: str) -> dict[str, object]:
    return {
        "type": "host_search",
        "conditions": {
            "host_folder": "",
            "host_label_groups": [],
            "host_tags": {},
            "host_choice": {"type": "all_hosts"},
        },
        "refer_to": {"type": refer_to},
    }


def _service_search(service_regex: str) -> dict[str, object]:
    return {
        "type": "service_search",
        "conditions": {
            "host_folder": "",
            "host_label_groups": [],
            "host_tags": {},
            "host_choice": {"type": "all_hosts"},
            "service_regex": service_regex,
            "service_label_groups": [],
        },
    }


def _rule(search: Mapping[str, object], arguments: Sequence[str] = ()) -> BIRule:
    node = BINodeGenerator.schema()().dump({})
    node["search"] = search
    config = BIRule.schema()().dump({"id": _RULE_ID})
    config["nodes"] = [node]
    config["params"] = {"arguments": list(arguments)}
    return BIRule(config)


def _aggregation(search: Mapping[str, object]) -> BIAggregation:
    config = BIAggregation.schema()().dump({"id": "preview_aggregation"})
    config["node"]["search"] = search
    return BIAggregation(config)


@pytest.fixture(name="rule_registry")
def fixture_rule_registry() -> Iterator[None]:
    yield
    # Loading the BI packs for the preview may already have reset the registry
    if _RULE_ID in bi_rule_id_registry:
        bi_rule_id_registry.unregister(_RULE_ID)


@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_sets_rule_arguments_to_the_examples_given(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[_Host("host", is_contact=True)])

    preview = rule_preview(
        _rule(_host_search("host"), arguments=["FIRST", "SECOND"]),
        ["first example"],
        monitoring.sites_callback(),
        tmp_path / "bi.mk",
    )

    assert [(row.get("$FIRST$"), row.get("$SECOND$")) for row in preview[0]] == [
        ("first example", None)
    ]


@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_reports_no_matches(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[])

    preview = rule_preview(
        _rule(_host_search("host")), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert preview == [[{"No matches": ""}]]


@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_reports_one_match_without_arguments(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[])

    preview = rule_preview(
        _rule({"type": "empty"}), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert preview == [[{"One match without arguments": ""}]]


@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_reports_search_errors(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[_Host("host", is_contact=True, services={"CPU": True})])

    preview = rule_preview(
        _rule(_service_search("(")), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert [list(row) for row in preview[0]] == [["Error"]]


@pytest.mark.usefixtures("allow_redis", "request_context")
def test_aggregation_preview_reports_no_matches(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[])

    preview = aggregation_preview(
        _aggregation(_host_search("host")), monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert preview == [[{"No matches": ""}]]


@pytest.mark.usefixtures("allow_redis", "request_context")
def test_aggregation_preview_reports_search_errors(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[_Host("host", is_contact=True, services={"CPU": True})])

    preview = aggregation_preview(
        _aggregation(_service_search("(")), monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert [list(row) for row in preview[0]] == [["Error"]]
