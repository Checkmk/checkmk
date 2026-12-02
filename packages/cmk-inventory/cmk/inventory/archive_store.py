#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import contextlib
import json
from collections.abc import Sequence
from pathlib import Path

from cmk.ccc import store
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName
from cmk.ccc.resulttype import Error, OK, Result

from .paths import (
    ArchivedTree,
    collect_files,
    InventoryPaths,
    parse_archive_timestamp,
    tree_mtime,
    TreePath,
)
from .serialization import deserialize_tree, normalize_raw_tree
from .tree_files import save_raw_tree
from .trees import ImmutableTree


class ArchiveStore:
    def __init__(self, omd_root: Path) -> None:
        self._inv_paths = InventoryPaths(omd_root)

    def archive_inventory_tree(self, *, host_name: HostName, debug: bool) -> None:
        tree_path = self._inv_paths.inventory_tree(host_name)
        if (mtime := tree_mtime(tree_path)) is None:
            return

        tree_path_gz = self._inv_paths.inventory_tree_gz(host_name)
        archive_tree = self._inv_paths.archive_tree(host_name, mtime)

        if tree_path.path.exists():
            self._inv_paths.archive_host(host_name).mkdir(parents=True, exist_ok=True)
            tree_path.path.rename(archive_tree.path)
            tree_path_gz.path.unlink(missing_ok=True)
            tree_path.legacy.unlink(missing_ok=True)
            tree_path_gz.legacy.unlink(missing_ok=True)
            return

        if raw_tree := store.load_object_from_file(tree_path.legacy, default=None, debug=debug):
            save_raw_tree(archive_tree, normalize_raw_tree(raw_tree))
            tree_path.legacy.unlink(missing_ok=True)
            tree_path_gz.legacy.unlink(missing_ok=True)

    def collect(self, *, host_name: HostName) -> Sequence[Result[ArchivedTree, Path]]:
        results: list[Result[ArchivedTree, Path]] = []
        for file_path in collect_files(self._inv_paths.archive_host(host_name)):
            try:
                results.append(
                    OK(
                        ArchivedTree(
                            tree_path=TreePath.from_archive_or_delta_cache_file_path(file_path),
                            timestamp=parse_archive_timestamp(file_path),
                        )
                    )
                )
            except ValueError:
                results.append(Error(file_path))
        return results

    def load(self, archived_tree: ArchivedTree) -> Result[ImmutableTree, TreePath]:
        tree_path = archived_tree.tree_path
        try:
            raw_tree: object = (
                json.loads(raw_text)
                if (raw_text := store.load_text_from_file(tree_path.path))
                else store.load_object_from_file(tree_path.legacy, default=None, debug=False)
            )
        except MKGeneralException, ValueError:
            return Error(tree_path)
        return OK(deserialize_tree(raw_tree)) if isinstance(raw_tree, dict) else Error(tree_path)

    def list_files(self, *, host_name: HostName) -> Sequence[Path]:
        return collect_files(self._inv_paths.archive_host(host_name))

    def list_all_files(self) -> Sequence[Path]:
        return list(self._inv_paths.archive_dir.glob("*/*"))

    def remove_file(self, file_path: Path) -> None:
        file_path.unlink(missing_ok=True)

    def remove_directory(self, directory: Path) -> None:
        with contextlib.suppress(OSError):
            directory.rmdir()
