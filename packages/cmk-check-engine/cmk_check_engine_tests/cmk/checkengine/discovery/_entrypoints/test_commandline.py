#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import override

import cmk.ccc.resulttype as result
from cmk.ccc.exceptions import OnError
from cmk.ccc.hostaddress import Cluster, HostAddress, HostName, MonitoredHost
from cmk.checkengine.discovery import AutochecksStore, commandline_discovery
from cmk.checkengine.fetcher_abc import FetcherFunction, FetchResult
from cmk.checkengine.helper_interface import FetcherType, SourceInfo, SourceType
from cmk.checkengine.parser import AgentRawDataSection, HostSections, ParserFunction
from cmk.checkengine.plugins import (
    AutocheckEntry,
    CheckPluginName,
    DiscoveryPlugin,
    ParsedSectionName,
    SectionName,
)
from cmk.checkengine.sectionparser import SectionPlugin
from cmk.utils.everythingtype import EVERYTHING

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


class _NoFetcher(FetcherFunction):
    @override
    def __call__(
        self, host: MonitoredHost, *, ip_address: HostAddress | None
    ) -> Sequence[FetchResult]:
        return ()


def _discover_items(
    check_plugin_name: CheckPluginName, section: Sequence[Sequence[str]]
) -> Iterable[AutocheckEntry]:
    for (item,) in section:
        yield AutocheckEntry(check_plugin_name, item, {}, {})


_DISCOVERY_PLUGINS = {
    _ITEMS_PLUGIN: DiscoveryPlugin(
        sections=[ParsedSectionName(str(_ITEMS_SECTION))],
        function=_discover_items,
        parameters=lambda host_name: None,  # noqa: ARG005
    )
}


def _parser_delivering(
    items: Mapping[HostName, Sequence[str]], *, failing: Sequence[HostName] = ()
) -> ParserFunction:
    """A parser that delivers the given items for each node, and an error for each failing one"""

    def parse(
        fetched: Iterable[FetchResult],  # noqa: ARG001
    ) -> Sequence[tuple[SourceInfo, result.Result[HostSections[AgentRawDataSection], Exception]]]:
        return [
            *(
                (
                    SourceInfo(host_name, None, "agent", FetcherType.PROGRAM, SourceType.HOST),
                    result.OK(
                        HostSections[AgentRawDataSection](
                            sections={_ITEMS_SECTION: [[item] for item in host_items]}
                        )
                    ),
                )
                for host_name, host_items in items.items()
            ),
            *(
                (
                    SourceInfo(host_name, None, "agent", FetcherType.PROGRAM, SourceType.HOST),
                    result.Error(Exception(f"{host_name} cannot be reached")),
                )
                for host_name in failing
            ),
        ]

    return parse


def _service(item: str) -> AutocheckEntry:
    return AutocheckEntry(_ITEMS_PLUGIN, item, {}, {})


def _autochecks_dir(tmp_path: Path) -> Path:
    (path := tmp_path / "autochecks").mkdir(exist_ok=True)
    return path


def _write_autochecks(tmp_path: Path, host_name: HostName, items: Sequence[str]) -> None:
    AutochecksStore(host_name, _autochecks_dir(tmp_path)).write([_service(i) for i in items])


def _read_items(tmp_path: Path, host_name: HostName) -> list[str]:
    entries = AutochecksStore(host_name, _autochecks_dir(tmp_path)).read(debug=True)
    return sorted(entry.item or "" for entry in entries)


def _discover_cluster(tmp_path: Path, parser: ParserFunction, *, only_new: bool) -> bool:
    return commandline_discovery(
        Cluster(_CLUSTER, (_NODE_1, _NODE_2)),
        parser=parser,
        fetcher=_NoFetcher(),
        clear_ruleset_matcher_caches=lambda: None,
        section_plugins={_ITEMS_SECTION: SectionPlugin.trivial(_ITEMS_SECTION)},
        section_error_handling=lambda section_name, raw_data: "",  # noqa: ARG005
        host_label_plugins={},
        plugins=_DISCOVERY_PLUGINS,
        run_plugin_names=EVERYTHING,
        autochecks_config=_AutochecksConfigByItemPrefix(),
        enforced_services=(),
        arg_only_new=only_new,
        on_error=OnError.RAISE,
        omd_root=tmp_path,
        autochecks_dir=_autochecks_dir(tmp_path),
        discovered_host_labels_dir=tmp_path / "discovered_host_labels",
        inventorized_host_labels_dir=tmp_path / "inventorized_host_labels",
        debug=True,
    )


def test_discovering_a_cluster_adds_a_new_clustered_service_to_the_node_that_reports_it(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, _NODE_1, ["cluster/Alpha"])

    _discover_cluster(
        tmp_path,
        _parser_delivering({_NODE_1: ["cluster/Alpha", "cluster/Gamma"], _NODE_2: []}),
        only_new=True,
    )

    assert _read_items(tmp_path, _NODE_1) == ["cluster/Alpha", "cluster/Gamma"]


def test_rediscovering_a_cluster_removes_a_vanished_clustered_service_from_the_nodes(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, _NODE_1, ["cluster/Alpha", "cluster/Beta"])
    _write_autochecks(tmp_path, _NODE_2, ["cluster/Beta"])

    _discover_cluster(
        tmp_path, _parser_delivering({_NODE_1: ["cluster/Alpha"], _NODE_2: []}), only_new=False
    )

    assert (_read_items(tmp_path, _NODE_1), _read_items(tmp_path, _NODE_2)) == (
        ["cluster/Alpha"],
        [],
    )


def test_rediscovering_a_cluster_leaves_the_services_of_the_nodes_alone(tmp_path: Path) -> None:
    _write_autochecks(tmp_path, _NODE_1, ["cluster/Alpha", "Own"])

    _discover_cluster(
        tmp_path,
        _parser_delivering({_NODE_1: ["cluster/Alpha", "Other"], _NODE_2: []}),
        only_new=False,
    )

    assert _read_items(tmp_path, _NODE_1) == ["Own", "cluster/Alpha"]


def test_rediscovering_a_cluster_keeps_its_vanished_services_when_a_node_cannot_be_reached(
    tmp_path: Path,
) -> None:
    _write_autochecks(tmp_path, _NODE_1, ["cluster/Alpha"])
    _write_autochecks(tmp_path, _NODE_2, ["cluster/Beta"])

    _discover_cluster(
        tmp_path,
        _parser_delivering({_NODE_1: ["cluster/Alpha"]}, failing=[_NODE_2]),
        only_new=False,
    )

    assert _read_items(tmp_path, _NODE_2) == ["cluster/Beta"]
