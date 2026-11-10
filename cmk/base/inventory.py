#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path

from cmk.base.errorhandling import (
    create_section_crash_dump,
    RecordingFetcher,
)
from cmk.ccc.hostaddress import HostName
from cmk.checkengine import inventory
from cmk.checkengine.auto_queue import AutoQueue
from cmk.checkengine.discovery import DiscoverySettings, is_inventorized
from cmk.checkengine.fetcher_abc import FetcherFunction
from cmk.checkengine.inventory import CheckInventoryTreeResult, HWSWInventoryParameters
from cmk.checkengine.parser import (
    ParserFunction,
)
from cmk.checkengine.plugins import (
    InventoryPlugin,
    InventoryPluginName,
    SectionName,
)
from cmk.checkengine.sectionparser import SectionPlugin
from cmk.checkengine.specs.checkresults import ActiveCheckResult
from cmk.checkengine.summarize import SummarizerFunction
from cmk.inventory.config import LabelPickerConfig, RawIntervalFromConfig
from cmk.inventory.host_labels import InventorizedHostLabelsStore
from cmk.inventory.label_picker import pick_labels
from cmk.inventory.paths import InventoryPaths
from cmk.inventory.tree_store import TreeStore
from cmk.inventory.trees import ImmutableTree
from cmk.ruleset_matcher.labels import DiscoveredHostLabelsStore
from cmk.utils.everythingtype import EVERYTHING
from cmk.utils.log import console


def _schedule_host_labels_rediscovery(
    host_name: HostName,
    *,
    labels_differ: bool,
    rediscovery: DiscoverySettings,
    autodiscovery_dir: Path,
) -> Iterator[ActiveCheckResult]:
    if labels_differ and rediscovery.update_host_labels:
        AutoQueue(autodiscovery_dir).add(host_name)
        yield ActiveCheckResult(state=0, summary="Rediscovery scheduled")


def _store_inventory_tree(
    host_name: HostName,
    *,
    omd_root: Path,
    tree_store: TreeStore,
    previous_tree: ImmutableTree,
    result: CheckInventoryTreeResult,
) -> None:
    auto_queue = AutoQueue(InventoryPaths(omd_root).auto_dir)
    if result.no_data_or_files:
        auto_queue.add(host_name)
    else:
        auto_queue.remove(host_name)

    if not (result.processing_failed or result.no_data_or_files):
        for message in tree_store.save_if_changed(
            host_name=host_name,
            previous_tree=previous_tree,
            tree=result.inventory_tree,
        ):
            console.verbose(message)


def execute_active_check_inventory_of_cluster(
    host_name: HostName,
    *,
    omd_root: Path,
    nodes: Sequence[HostName],
    parameters: HWSWInventoryParameters,
) -> Sequence[ActiveCheckResult]:
    tree_store = TreeStore(omd_root)
    previous_tree = tree_store.load_previous_inventory_tree(host_name=host_name)
    result = inventory.inventorize_cluster(
        nodes,
        parameters=parameters,
        previous_tree=previous_tree,
    )
    _store_inventory_tree(
        host_name,
        omd_root=omd_root,
        tree_store=tree_store,
        previous_tree=previous_tree,
        result=result,
    )
    return result.check_results


def execute_active_check_inventory(
    host_name: HostName,
    *,
    omd_root: Path,
    fetcher: FetcherFunction,
    parser: ParserFunction,
    summarizer: SummarizerFunction,
    section_plugins: Mapping[SectionName, SectionPlugin],
    inventory_plugins: Mapping[InventoryPluginName, InventoryPlugin],
    inventory_parameters: Callable[[HostName, InventoryPlugin], Mapping[str, object]],
    parameters: HWSWInventoryParameters,
    raw_intervals_from_config: Sequence[RawIntervalFromConfig],
    label_picker_configs: Sequence[LabelPickerConfig],
    rediscovery: DiscoverySettings,
    inventorized_host_labels_dir: Path,
    discovered_host_labels_dir: Path,
    autodiscovery_dir: Path,
    debug: bool,
) -> Sequence[ActiveCheckResult]:
    tree_store = TreeStore(omd_root)
    previous_tree = tree_store.load_previous_inventory_tree(host_name=host_name)
    recording_fetcher = RecordingFetcher(fetcher)
    result = inventory.inventorize_host(
        host_name,
        omd_root=omd_root,
        fetcher=recording_fetcher,
        parser=parser,
        summarizer=summarizer,
        inventory_parameters=inventory_parameters,
        section_plugins=section_plugins,
        section_error_handling=lambda section_name, raw_data: create_section_crash_dump(
            operation="parsing",
            section_name=section_name,
            section_content=raw_data,
            host_name=host_name,
            get_agent_output=lambda: recording_fetcher.serialized(host_name),
        ),
        inventory_plugins=inventory_plugins,
        run_plugin_names=EVERYTHING,
        parameters=parameters,
        raw_intervals_from_config=raw_intervals_from_config,
        previous_tree=previous_tree,
        debug=debug,
    )
    _store_inventory_tree(
        host_name,
        omd_root=omd_root,
        tree_store=tree_store,
        previous_tree=previous_tree,
        result=result,
    )

    labels_store = InventorizedHostLabelsStore(host_name, inventorized_host_labels_dir)
    if not (result.processing_failed or result.no_data_or_files):
        labels_store.save(pick_labels(result.inventory_tree, label_picker_configs))
    label_results = inventory.check_inventorized_host_labels(
        parameters=parameters,
        picked=labels_store.load(),
        accepted={
            label.name: label.value
            for label in DiscoveredHostLabelsStore(host_name, discovered_host_labels_dir).load(
                debug=debug
            )
            if is_inventorized(label)
        },
    )
    return [
        *result.check_results,
        *label_results,
        *_schedule_host_labels_rediscovery(
            host_name,
            labels_differ=bool(label_results),
            rediscovery=rediscovery,
            autodiscovery_dir=autodiscovery_dir,
        ),
    ]
