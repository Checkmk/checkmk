#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# ported by (c) Andreas Doehler <andreas.doehler@bechtle.com/andreas.doehler@gmail.com>

# mypy: disable-error-code="explicit-any"

from collections.abc import Mapping
from contextlib import suppress
from typing import Any

from cmk.agent_based.v2 import (
    AgentSection,
    CheckPlugin,
    CheckResult,
    DiscoveryResult,
    get_value_store,
    GetRateError,
    Metric,
    Result,
    Service,
    State,
    StringTable,
)
from cmk.plugins.lib.df import df_check_filesystem_single, FILESYSTEM_DEFAULT_PARAMS
from cmk.plugins.prism.lib import load_json
from cmk.plugins.prism.v4_models import (
    newest,
    StorageContainerStats,
    StorageContainersWithStats,
    StorageContainerWithStats,
)

Section = Mapping[str, Mapping[str, Any]]


def parse_prism_container(string_table: StringTable) -> Section:
    parsed: dict[str, dict[str, Any]] = {}
    data = load_json(string_table)
    for element in data.get("entities", {}):
        parsed.setdefault(element.get("name", "unknown"), element)
    return parsed


agent_section_prism_containers = AgentSection(
    name="prism_containers",
    parse_function=parse_prism_container,
)


def _usage_stats_v4(stats: StorageContainerStats) -> dict[str, str]:
    # v4 counts every replica, the legacy API only what is usable
    replication_factor = newest(stats.storage_replication_factor)
    dedup = newest(stats.data_reduction_dedup_saving_ratio_ppm)
    # -1 is how the legacy API reports an unknown ratio, the check then leaves it out
    usage_stats = {"data_reduction.dedup.saving_ratio_ppm": str(-1 if dedup is None else dedup)}
    for legacy_key, samples in (
        ("storage.user_capacity_bytes", stats.storage_capacity_bytes),
        ("storage.user_free_bytes", stats.storage_free_bytes),
    ):
        if (value := newest(samples)) is not None and replication_factor:
            usage_stats[legacy_key] = str(value // replication_factor)
    return usage_stats


def _container_v4(container: StorageContainerWithStats) -> dict[str, object]:
    # The check shows the dedup ratio if fingerPrintOnWrite is on. In the legacy API that is
    # cache deduplication only; with v4, on-disk deduplication counts too, as in Prism.
    dedup = container.cache_deduplication == "ON" or container.on_disk_dedup == "POST_PROCESS"
    parsed: dict[str, object] = {
        "usageStats": _usage_stats_v4(container.stats),
        "fingerPrintOnWrite": "on" if dedup else "off",
    }
    # Only v4 sets this key, so the legacy services keep their ratios
    reduction = dedup or container.is_compression_enabled or container.erasure_code == "ON"
    if reduction and (ratio := newest(container.stats.data_reduction_saving_ratio_ppm)) is not None:
        parsed["dataReductionRatioPpm"] = ratio
    return parsed


def parse_prism_containers_v4(string_table: StringTable) -> Section:
    if not string_table:
        return {}
    # Nutanix keeps container names unique within a cluster, and each cluster has its own host
    return {
        container.name: _container_v4(container)
        for container in StorageContainersWithStats.model_validate_json(string_table[0][0]).root
    }


agent_section_prism_containers_v4 = AgentSection(
    name="prism_containers_v4",
    parsed_section_name="prism_containers",
    parse_function=parse_prism_containers_v4,
)


def discovery_prism_container(section: Section) -> DiscoveryResult:
    for item in section:
        yield Service(item=item)


def check_prism_container(item: str, params: Mapping[str, Any], section: Section) -> CheckResult:
    value_store = get_value_store()
    data = section.get(item)
    if not data:
        return

    capacity, freebytes, dedupratio = map(
        int,
        (
            data["usageStats"].get("storage.user_capacity_bytes", 0),
            data["usageStats"].get("storage.user_free_bytes", 0),
            data["usageStats"].get("data_reduction.dedup.saving_ratio_ppm", 0),
        ),
    )

    with suppress(GetRateError):
        yield from df_check_filesystem_single(
            value_store,
            item,
            capacity / 1024**2,
            freebytes / 1024**2,
            0,
            None,
            None,
            params=params,
        )

    if data.get("fingerPrintOnWrite") == "on" and dedupratio != -1:
        dedup_rate = float(dedupratio) / 1000000.0
        summary = f"Dedup Ratio: {dedup_rate:.2f}"
        yield Metric("dedup_ratio", dedup_rate)
        yield Result(state=State.OK, summary=summary)

    if (reduction_ppm := data.get("dataReductionRatioPpm")) is not None:
        reduction_rate = reduction_ppm / 1000000.0
        # Defined by the Pure Storage plug-ins, which report the same ratio
        yield Metric("data_reduction", reduction_rate)
        yield Result(state=State.OK, summary=f"Data Reduction Ratio: {reduction_rate:.2f}")


check_plugin_prism_containers = CheckPlugin(
    name="prism_containers",
    service_name="NTNX Container %s",
    sections=["prism_containers"],
    check_default_parameters=FILESYSTEM_DEFAULT_PARAMS,
    discovery_function=discovery_prism_container,
    check_function=check_prism_container,
    check_ruleset_name="filesystem",
)
