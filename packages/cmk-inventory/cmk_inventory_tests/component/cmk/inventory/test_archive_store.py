#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import os
from collections.abc import Mapping
from pathlib import Path

import cmk.ccc.store
from cmk.ccc.hostaddress import HostName
from cmk.inventory.archive_store import ArchiveStore
from cmk.inventory.paths import ArchivedTree, TreePath
from cmk.inventory.serialization import SDRawTree
from cmk.inventory.tree_store import TreeStore
from cmk.inventory.trees import RetentionInterval, SDKey, SDRowIdent
from cmk_inventory_tests.component._fixtures import (
    file_names,
    gzipped_repr,
    raw_tree,
)


def test_archive_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    gzipped = gzipped_repr(tree)
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", tree)
    cmk.ccc.store.save_bytes_to_file(tmp_path / "var/check_mk/inventory/hostname.gz", gzipped)

    ArchiveStore(tmp_path).archive_inventory_tree(host_name=host_name, debug=False)
    assert (
        {
            tuple(p.suffixes)
            for p in (tmp_path / "var/check_mk/inventory_archive/hostname").iterdir()
        },
        file_names(tmp_path / "var/check_mk/inventory"),
    ) == ({(".json",)}, [])


def test_archive_inventory_tree_without_a_tree_archives_nothing(tmp_path: Path) -> None:
    ArchiveStore(tmp_path).archive_inventory_tree(host_name=HostName("hostname"), debug=False)

    assert not (tmp_path / "var/check_mk/inventory_archive/hostname").exists()


def test_archive_inventory_tree_moves_the_tree_dated_by_its_mtime(tmp_path: Path) -> None:
    tree_file_path = tmp_path / "var/check_mk/inventory/hostname.json"
    cmk.ccc.store.save_text_to_file(tree_file_path, json.dumps(raw_tree("val")))
    os.utime(tree_file_path, (123, 123))

    ArchiveStore(tmp_path).archive_inventory_tree(host_name=HostName("hostname"), debug=False)

    assert list((tmp_path / "var/check_mk/inventory_archive/hostname").iterdir()) == [
        tmp_path / "var/check_mk/inventory_archive/hostname/123.json"
    ]


def test_archive_inventory_tree_keeps_the_table_retentions_of_a_legacy_tree(
    tmp_path: Path,
    tree_with_table_retentions: SDRawTree,
    table_retentions: Mapping[SDRowIdent, Mapping[SDKey, RetentionInterval]],
) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory/hostname", tree_with_table_retentions
    )
    ArchiveStore(tmp_path).archive_inventory_tree(host_name=HostName("hostname"), debug=False)
    assert (
        TreeStore(tmp_path)
        .load_previous_inventory_tree(host_name=HostName("hostname"))
        .table.retentions
        == table_retentions
    )


def _load_archived_tree(tmp_path: Path, content: str) -> bool:
    archive_file_path = tmp_path / "var/check_mk/inventory_archive/hostname/123.json"
    cmk.ccc.store.save_text_to_file(archive_file_path, content)
    return (
        ArchiveStore(tmp_path)
        .load(
            ArchivedTree(
                tree_path=TreePath.from_archive_or_delta_cache_file_path(archive_file_path),
                timestamp=123,
            )
        )
        .is_ok()
    )


def test_load_archived_tree(tmp_path: Path) -> None:
    assert _load_archived_tree(tmp_path, json.dumps(raw_tree("val")))


def test_load_corrupt_archived_tree_fails(tmp_path: Path) -> None:
    assert not _load_archived_tree(tmp_path, "{")


def test_load_empty_archived_tree_file_fails(tmp_path: Path) -> None:
    assert not _load_archived_tree(tmp_path, "")


def test_load_archived_tree_of_null_fails(tmp_path: Path) -> None:
    assert not _load_archived_tree(tmp_path, "null")


def test_load_archived_tree_of_a_list_fails(tmp_path: Path) -> None:
    assert not _load_archived_tree(tmp_path, "[]")
