#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path

import cmk.ccc.resulttype as result
from cmk.agent_based.v1 import HostLabel
from cmk.ccc.hostaddress import Cluster, HostName
from cmk.checkengine.auto_queue import AutoQueue
from cmk.checkengine.discovery import (
    DiscoveryCheckParameters,
    DiscoverySettingFlags,
    execute_check_discovery,
    HostLabelPlugin,
    RediscoveryParameters,
)
from cmk.checkengine.fetcher_abc import FetchResult
from cmk.checkengine.helper_interface import FetcherType, SourceInfo, SourceType
from cmk.checkengine.parser import AgentRawDataSection, HostSections
from cmk.checkengine.plugins import (
    AutocheckEntry,
    CheckPluginName,
    DiscoveryPlugin,
    ParsedSectionName,
    SectionName,
)
from cmk.checkengine.sectionparser import SectionPlugin
from cmk.checkengine.specs.checkresults import ActiveCheckResult

_CLUSTER = HostName("cluster")
_NODE_1 = HostName("node1")
_NODE_2 = HostName("node2")
_ITEMS_SECTION = SectionName("items")
_ITEMS_PLUGIN = CheckPluginName("items")


class _AutochecksConfigByItemPrefix:
    """Assigns a service to the host its item names before a slash

    "cluster/Alpha" belongs to the cluster. An item without a slash stays on the node.
    """

    def ignore_plugin(self, host_name: HostName, plugin_name: CheckPluginName) -> bool:  # noqa: ARG002
        return False

    def ignore_service(self, host_name: HostName, entry: AutocheckEntry) -> bool:  # noqa: ARG002
        return False

    def effective_host(self, host_name: HostName, entry: AutocheckEntry) -> HostName:
        owner, slash, _name = (entry.item or "").partition("/")
        return HostName(owner) if slash else host_name

    def service_description(self, host_name: HostName, entry: AutocheckEntry) -> str:  # noqa: ARG002
        return f"{entry.check_plugin_name} {entry.item}"

    def service_labels(self, host_name: HostName, entry: AutocheckEntry) -> Mapping[str, str]:  # noqa: ARG002
        return {}


def _discover_items(
    check_plugin_name: CheckPluginName, section: Sequence[Sequence[str]]
) -> Iterable[AutocheckEntry]:
    for (item,) in section:
        yield AutocheckEntry(check_plugin_name, item, {}, {})


def _label_role_db(section: Sequence[Sequence[str]]) -> Iterator[HostLabel]:  # noqa: ARG001
    yield HostLabel("role", "db")


def _check_cluster(
    tmp_path: Path,
    *,
    items: Mapping[HostName, Sequence[str]],
    stored: Mapping[HostName, Sequence[str]],
    settings: DiscoverySettingFlags,
    host_label_plugin: HostLabelPlugin,
) -> Sequence[ActiveCheckResult]:
    def parse(
        fetched: Iterable[FetchResult],  # noqa: ARG001
    ) -> Sequence[tuple[SourceInfo, result.Result[HostSections[AgentRawDataSection], Exception]]]:
        return [
            (
                SourceInfo(host_name, None, "agent", FetcherType.PROGRAM, SourceType.HOST),
                result.OK(
                    HostSections[AgentRawDataSection](
                        sections={_ITEMS_SECTION: [[item] for item in host_items]}
                    )
                ),
            )
            for host_name, host_items in items.items()
        ]

    return execute_check_discovery(
        Cluster(_CLUSTER, (_NODE_1, _NODE_2)),
        omd_root=tmp_path,
        autodiscovery_dir=tmp_path / "autodiscovery",
        params=DiscoveryCheckParameters(
            commandline_only=False,
            check_interval=120,
            severity_new_services=1,
            severity_vanished_services=0,
            severity_changed_service_labels=0,
            severity_changed_service_params=0,
            severity_new_host_labels=1,
            rediscovery=RediscoveryParameters(
                activation=True, excluded_time=[], group_time=0, mode=("custom", settings)
            ),
        ),
        fetched=(),
        parser=parse,
        summarizer=lambda host_sections: [],  # noqa: ARG005
        section_plugins={_ITEMS_SECTION: SectionPlugin.trivial(_ITEMS_SECTION)},
        host_label_plugins={_ITEMS_SECTION: host_label_plugin},
        plugins={
            _ITEMS_PLUGIN: DiscoveryPlugin(
                sections=[ParsedSectionName(str(_ITEMS_SECTION))],
                function=_discover_items,
                parameters=lambda host_name: None,  # noqa: ARG005
            )
        },
        autochecks_config=_AutochecksConfigByItemPrefix(),
        section_error_handling=lambda section_name, raw_data: "",  # noqa: ARG005
        enforced_services=frozenset(),
        read_autochecks=lambda host_name: [
            AutocheckEntry(_ITEMS_PLUGIN, item, {}, {}) for item in stored.get(host_name, ())
        ],
        read_discovered_host_labels=lambda host_name: [],  # noqa: ARG005
        debug=True,
    )


def test_the_discovery_check_of_a_cluster_queues_the_cluster_for_a_new_service(
    tmp_path: Path,
) -> None:
    _check_cluster(
        tmp_path,
        items={_NODE_1: ["cluster/Alpha", "cluster/Gamma"], _NODE_2: []},
        stored={_NODE_1: ["cluster/Alpha"]},
        settings=DiscoverySettingFlags(
            add_new_services=True,
            remove_vanished_services=False,
            update_host_labels=False,
            update_changed_service_labels=False,
            update_changed_service_parameters=False,
        ),
        host_label_plugin=HostLabelPlugin.trivial(),
    )

    assert list(AutoQueue(tmp_path / "autodiscovery")) == [_CLUSTER]


def test_the_discovery_check_of_a_cluster_does_not_queue_for_new_host_labels(
    tmp_path: Path,
) -> None:
    results = _check_cluster(
        tmp_path,
        items={_NODE_1: ["cluster/Alpha"], _NODE_2: []},
        stored={_NODE_1: ["cluster/Alpha"]},
        settings=DiscoverySettingFlags(
            add_new_services=False,
            remove_vanished_services=False,
            update_host_labels=True,
            update_changed_service_labels=False,
            update_changed_service_parameters=False,
        ),
        host_label_plugin=HostLabelPlugin(function=_label_role_db, parameters=lambda _: None),
    )

    assert [r.summary for r in results if r.summary.startswith("New host labels")] == [
        "New host labels: 1 (items: 1)"
    ]
    assert list(AutoQueue(tmp_path / "autodiscovery")) == []
