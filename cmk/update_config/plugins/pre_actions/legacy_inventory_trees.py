#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
from collections.abc import Sequence
from functools import partial
from logging import Logger
from typing import override, Protocol

from cmk.ccc.version import Version
from cmk.gui.utils.urls import werk_reference_url, WerkReference
from cmk.inventory.transformation import (
    collect_host_names,
    count_legacy_trees,
    TransformationResultsStore,
)
from cmk.update_config.lib import ExpiryVersion, format_warning
from cmk.update_config.plugins.pre_actions.utils import ConflictMode
from cmk.update_config.registry import pre_update_action_registry, PreUpdateAction
from cmk.utils.paths import omd_root
from cmk.utils.render import approx_age

_FIRST_RELEASE_WITH_THE_TRANSFORMATION = (2, 5)
_TRANSFORMATION_WERK = WerkReference.INVENTORY_TREE_TRANSFORMATION
_TRANSFORMATION_COMMAND_WERK = WerkReference.INVENTORY_TREE_TRANSFORMATION_COMMAND


class CountLegacyTrees(Protocol):
    def __call__(self) -> int: ...


class LoadTransformationResults(Protocol):
    def __call__(self) -> object: ...


class ReadFromVersion(Protocol):
    def __call__(self) -> str | None: ...


def _is_update_from_before_the_transformation(raw_from_version: str | None) -> bool:
    if raw_from_version is None:
        return False
    try:
        base = Version.from_str(raw_from_version.rsplit(".", 1)[0]).base
    except ValueError:
        return False
    return base is not None and (base.major, base.minor) < _FIRST_RELEASE_WITH_THE_TRANSFORMATION


def _parse_duration(raw_result: object) -> float | None:
    if not isinstance(raw_result, dict):
        return None
    match raw_result.get("duration"):
        case float() as duration:
            return duration
        case _:
            return None


def _parse_durations(raw_results: object) -> Sequence[float]:
    if not isinstance(raw_results, list):
        return []
    return [d for r in raw_results if (d := _parse_duration(r)) is not None]


def _render_estimate(durations: Sequence[float], legacy_tree_count: int) -> str:
    if not durations:
        return ""
    average = sum(durations) / len(durations)
    return (
        f" (based on the trees converted so far, about {approx_age(average * legacy_tree_count)})"
    )


def _render_werk_reference(werk: WerkReference) -> str:
    return f"{werk.ref()} ({werk_reference_url(werk)})"


def _render_warning(durations: Sequence[float], legacy_tree_count: int) -> str:
    return (
        f"HW/SW Inventory: {legacy_tree_count} inventory trees are still stored in the old"
        " file format. With Checkmk 3.1.0, this format can no longer be read. To prevent data"
        " loss, all trees must be converted before you update to it.\n"
        "A nightly job converts the remaining trees step by step, see"
        f" {_render_werk_reference(_TRANSFORMATION_WERK)}"
        f" and {_render_werk_reference(_TRANSFORMATION_COMMAND_WERK)}.\n"
        "To convert all remaining trees now, run as site user:\n"
        "    cmk-transform-inventory-trees --all\n"
        "Depending on the number of trees, this can take a long time"
        f"{_render_estimate(durations, legacy_tree_count)}."
        " Preferably run it outside business hours.\n"
        "To see which trees are left, run:\n"
        "    cmk-transform-inventory-trees --show-results\n"
        "Once all trees are converted, this warning no longer appears. The update continues."
    )


class LegacyInventoryTrees(PreUpdateAction):
    def __init__(
        self,
        *,
        name: str,
        title: str,
        sort_index: int,
        expiry_version: ExpiryVersion,
        count_legacy_trees: CountLegacyTrees,
        load_transformation_results: LoadTransformationResults,
        read_from_version: ReadFromVersion,
    ) -> None:
        super().__init__(
            name=name, title=title, sort_index=sort_index, expiry_version=expiry_version
        )
        self._count_legacy_trees = count_legacy_trees
        self._load_transformation_results = load_transformation_results
        self._read_from_version = read_from_version

    @override
    def __call__(self, logger: Logger, conflict_mode: ConflictMode) -> None:
        if _is_update_from_before_the_transformation(self._read_from_version()):
            return
        if legacy_tree_count := self._count_legacy_trees():
            logger.warning(
                format_warning(
                    _render_warning(
                        _parse_durations(self._load_transformation_results()), legacy_tree_count
                    )
                )
            )


pre_update_action_registry.register(
    LegacyInventoryTrees(
        name="legacy_inventory_trees",
        title="Check for HW/SW Inventory trees in the legacy file format",
        sort_index=100,
        expiry_version=ExpiryVersion.CMK_260,
        count_legacy_trees=lambda: count_legacy_trees(
            omd_root=omd_root, all_host_names=collect_host_names()
        ),
        load_transformation_results=TransformationResultsStore(omd_root).load_raw,
        read_from_version=partial(os.environ.get, "OMD_FROM_VERSION"),
    )
)
