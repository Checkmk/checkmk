#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from cmk.ccc.hostaddress import HostName

from .archive_store import ArchiveStore
from .delta_cache_store import DeltaCacheStore
from .filtering import filter_tree, SDFilterChoice
from .history_store import cache_delta_of_newest_archived_trees
from .merging import merge_trees
from .paths import InventoryPaths, tree_mtime
from .serialization import (
    make_meta,
    parse_from_raw_status_data_tree,
    SDMeta,
    SDMetaAndRawTree,
    serialize_tree,
)
from .tree_files import (
    load_tree_from_tree_path,
    save_raw_tree,
    save_raw_tree_gz,
)
from .trees import ImmutableTree, MutableTree, SDPath


def _render_update_results(update_results: Mapping[SDPath, Sequence[str]]) -> str:
    lines = ["Updated inventory tree:"]
    for path, messages in update_results.items():
        lines.append(f"  Path '{' > '.join(path)}':")
        lines.extend(f"    {r}" for r in sorted(messages))
    return "\n".join(lines)


@dataclass(frozen=True, kw_only=True)
class _SaveTreeActions:
    do_archive: bool
    do_save: bool
    messages: Sequence[str]


def _get_save_tree_actions(
    *, previous_tree: ImmutableTree, inventory_tree: MutableTree
) -> _SaveTreeActions:
    if not inventory_tree:
        return _SaveTreeActions(do_archive=True, do_save=False, messages=["No inventory tree."])

    if not previous_tree:
        return _SaveTreeActions(do_archive=False, do_save=True, messages=["New inventory tree."])

    messages = []
    if has_changed := previous_tree != inventory_tree:
        messages.append("Inventory tree has changed.")

    if update_results := inventory_tree.get_update_results():
        messages.append(_render_update_results(update_results))

    return _SaveTreeActions(
        do_archive=has_changed,
        do_save=(has_changed or len(update_results) > 0),
        messages=messages,
    )


class TreeStore:
    def __init__(self, omd_root: Path) -> None:
        self._inv_paths = InventoryPaths(omd_root)
        self._archive_store = ArchiveStore(omd_root)
        self._delta_cache_store = DeltaCacheStore(omd_root)

    def load_inventory_tree(self, *, host_name: HostName) -> ImmutableTree:
        return load_tree_from_tree_path(self._inv_paths.inventory_tree(host_name))

    def inventory_tree_mtime(self, *, host_name: HostName) -> int | None:
        return tree_mtime(self._inv_paths.inventory_tree(host_name))

    def save_inventory_tree(
        self, *, host_name: HostName, tree: MutableTree | ImmutableTree, meta: SDMeta
    ) -> None:
        raw_tree = serialize_tree(tree)

        tree_path_gz = self._inv_paths.inventory_tree_gz(host_name)
        save_raw_tree_gz(tree_path_gz, SDMetaAndRawTree(meta=meta, raw_tree=raw_tree))
        tree_path_gz.legacy.unlink(missing_ok=True)

        tree_path = self._inv_paths.inventory_tree(host_name)
        save_raw_tree(tree_path, raw_tree)
        tree_path.legacy.unlink(missing_ok=True)

        self._inv_paths.inventory_marker_file.touch()

    def save_synced_inventory_tree(
        self, *, host_name: HostName, meta_and_raw_tree: SDMetaAndRawTree, timestamp: int
    ) -> None:
        tree_path_gz = self._inv_paths.inventory_tree_gz(host_name)
        save_raw_tree_gz(tree_path_gz, meta_and_raw_tree)
        tree_path_gz.legacy.unlink(missing_ok=True)
        os.utime(tree_path_gz.path, (timestamp, timestamp))

        tree_path = self._inv_paths.inventory_tree(host_name)
        save_raw_tree(tree_path, meta_and_raw_tree["raw_tree"])
        tree_path.legacy.unlink(missing_ok=True)
        os.utime(tree_path.path, (timestamp, timestamp))

    def remove_inventory_tree(self, *, host_name: HostName) -> None:
        tree_path = self._inv_paths.inventory_tree(host_name)
        tree_path.path.unlink(missing_ok=True)
        tree_path.legacy.unlink(missing_ok=True)

        tree_path_gz = self._inv_paths.inventory_tree_gz(host_name)
        tree_path_gz.path.unlink(missing_ok=True)
        tree_path_gz.legacy.unlink(missing_ok=True)

    def load_status_data_tree(self, *, host_name: HostName) -> ImmutableTree:
        return load_tree_from_tree_path(self._inv_paths.status_data_tree(host_name))

    def save_status_data_tree(
        self, *, host_name: HostName, tree: MutableTree | ImmutableTree
    ) -> None:
        tree_path = self._inv_paths.status_data_tree(host_name)
        save_raw_tree(tree_path, serialize_tree(tree))
        tree_path.legacy.unlink(missing_ok=True)

        self._inv_paths.status_data_marker_file.touch()

    def remove_status_data_tree(self, *, host_name: HostName) -> None:
        tree_path = self._inv_paths.status_data_tree(host_name)
        tree_path.path.unlink(missing_ok=True)
        tree_path.legacy.unlink(missing_ok=True)

    def load_merged_tree(
        self,
        *,
        host_name: HostName,
        raw_status_data_tree: bytes,
        tree_filters: Sequence[SDFilterChoice] | None,
    ) -> ImmutableTree:
        merged_tree = merge_trees(
            self.load_inventory_tree(host_name=host_name),
            (
                parse_from_raw_status_data_tree(raw_status_data_tree)
                if raw_status_data_tree
                else self.load_status_data_tree(host_name=host_name)
            ),
        )
        return merged_tree if tree_filters is None else filter_tree(merged_tree, tree_filters)

    def load_previous_inventory_tree(self, *, host_name: HostName) -> ImmutableTree:
        if tree := load_tree_from_tree_path(self._inv_paths.inventory_tree(host_name)):
            return tree

        latest_archived_tree = max(
            (r.ok for r in self._archive_store.collect(host_name=host_name) if r.is_ok()),
            key=lambda t: t.timestamp,
            default=None,
        )
        return (
            ImmutableTree()
            if latest_archived_tree is None
            else load_tree_from_tree_path(latest_archived_tree.tree_path)
        )

    def save_if_changed(
        self,
        *,
        host_name: HostName,
        previous_tree: ImmutableTree,
        tree: MutableTree,
    ) -> Sequence[str]:
        actions = _get_save_tree_actions(previous_tree=previous_tree, inventory_tree=tree)
        messages = list(actions.messages)
        if actions.do_archive:
            messages.append("Archive current inventory tree.")
            self._archive_store.archive_inventory_tree(host_name=host_name, debug=False)
        if actions.do_save:
            messages.append("Save new inventory tree.")
            self.save_inventory_tree(
                host_name=host_name,
                tree=tree,
                meta=make_meta(do_archive=actions.do_archive),
            )
        # Cache the delta only after saving the new tree, so that a failure while
        # caching cannot prevent the new tree from being saved.
        if actions.do_archive:
            messages.extend(
                f"Cannot cache the delta of the unreadable archived tree {t.path}."
                for t in cache_delta_of_newest_archived_trees(
                    self._archive_store, self._delta_cache_store, host_name=host_name
                ).iter_error()
            )
        return messages

    def host_files(self, *, host_name: HostName) -> Sequence[Path]:
        return self._inv_paths.host_tree_files(host_name)

    def list_all_files(self) -> Sequence[Path]:
        return [
            *self._inv_paths.inventory_dir.glob("[!.]*"),
            *self._inv_paths.status_data_dir.glob("*"),
        ]

    def file_timestamp(self, file_path: Path) -> int | None:
        try:
            return int(file_path.stat().st_mtime)
        except FileNotFoundError:
            return None

    def remove_file(self, file_path: Path) -> None:
        file_path.unlink(missing_ok=True)
