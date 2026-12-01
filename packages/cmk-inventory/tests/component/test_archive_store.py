#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import os
from pathlib import Path

import cmk.ccc.store
from cmk.ccc.hostaddress import HostName
from cmk.inventory.archive_store import ArchiveStore
from cmk.inventory.store import InventoryStore

from ._fixtures import (
    file_names,
    gzipped_repr,
    raw_tree,
    TABLE_RETENTIONS,
    tree_with_table_retentions,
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
) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory/hostname", tree_with_table_retentions()
    )
    ArchiveStore(tmp_path).archive_inventory_tree(host_name=HostName("hostname"), debug=False)
    assert (
        InventoryStore(tmp_path)
        .load_previous_inventory_tree(host_name=HostName("hostname"))
        .table.retentions
        == TABLE_RETENTIONS
    )
