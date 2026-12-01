#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import gzip
import io
import json
from pathlib import Path

import pytest

import cmk.ccc.store
from cmk.ccc.hostaddress import HostName
from cmk.inventory.structured_data import (
    deserialize_tree,
    HistoryStore,
    InventoryStore,
    load_history,
    make_meta,
    parse_from_gzipped,
    RawInventoryStore,
    rename,
    RetentionInterval,
    SDKey,
    SDMetaAndRawTree,
    SDNodeName,
    SDRawTree,
    serialize_tree,
)


def _raw_tree(value: str) -> SDRawTree:
    return SDRawTree(
        Attributes={"Pairs": {SDKey("key"): value}},
        Table={
            "KeyColumns": [SDKey("col1")],
            "Rows": [
                {SDKey("col1"): "val11", SDKey("col2"): "val12"},
                {SDKey("col1"): "val21", SDKey("col2"): "val22"},
            ],
        },
        Nodes={
            SDNodeName("node"): SDRawTree(
                Attributes={"Pairs": {SDKey("nkey"): "nval"}},
                Table={
                    "KeyColumns": [SDKey("ncol1")],
                    "Rows": [
                        {SDKey("ncol1"): "nval11", SDKey("ncol2"): "nval12"},
                        {SDKey("ncol1"): "nval21", SDKey("ncol2"): "nval22"},
                    ],
                },
                Nodes={},
            ),
        },
    )


def _gzipped_repr(raw_tree: SDRawTree) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as f:
        f.write(
            (
                repr(SDMetaAndRawTree(meta=make_meta(do_archive=False), raw_tree=raw_tree)) + "\n"
            ).encode("utf-8")
        )
    return buf.getvalue()


def _gzipped_json(raw_tree: SDRawTree) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as f:
        f.write(
            (
                json.dumps(SDMetaAndRawTree(meta=make_meta(do_archive=False), raw_tree=raw_tree))
                + "\n"
            ).encode("utf-8")
        )
    return buf.getvalue()


def _tree_with_table_retentions() -> SDRawTree:
    return SDRawTree(
        Attributes={},
        Table={
            "KeyColumns": [SDKey("kc")],
            "Rows": [{SDKey("kc"): "KC", SDKey("c1"): "C1"}],
            "Retentions": {("KC",): {SDKey("c1"): (1, 2, 3, "current")}},
        },
        Nodes={},
    )


_TABLE_RETENTIONS = {("KC",): {SDKey("c1"): RetentionInterval(1, 2, 3, "current")}}


def test_load_inventory_tree_legacy(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", raw_tree)

    inv_store = InventoryStore(tmp_path)
    assert inv_store.load_inventory_tree(host_name=host_name) == deserialize_tree(raw_tree)
    assert (tmp_path / "var/check_mk/inventory/hostname").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.json").exists()


def test_load_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    cmk.ccc.store.save_text_to_file(
        tmp_path / "var/check_mk/inventory/hostname.json", json.dumps(raw_tree)
    )

    inv_store = InventoryStore(tmp_path)
    assert inv_store.load_inventory_tree(host_name=host_name) == deserialize_tree(raw_tree)
    assert not (tmp_path / "var/check_mk/inventory/hostname").exists()
    assert (tmp_path / "var/check_mk/inventory/hostname.json").exists()


def test_save_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    gzipped = _gzipped_repr(raw_tree)
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", raw_tree)
    cmk.ccc.store.save_bytes_to_file(tmp_path / "var/check_mk/inventory/hostname.gz", gzipped)

    inv_store = InventoryStore(tmp_path)
    inv_store.save_inventory_tree(
        host_name=host_name,
        tree=deserialize_tree(raw_tree),
        meta=make_meta(do_archive=True),
    )
    assert not (tmp_path / "var/check_mk/inventory/hostname").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.gz").exists()
    assert (tmp_path / "var/check_mk/inventory/hostname.json").exists()
    assert (tmp_path / "var/check_mk/inventory/hostname.json.gz").exists()


def test_remove_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    gzipped_repr = _gzipped_repr(raw_tree)
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", raw_tree)
    cmk.ccc.store.save_bytes_to_file(tmp_path / "var/check_mk/inventory/hostname.gz", gzipped_repr)
    gzipped_json = _gzipped_json(raw_tree)
    cmk.ccc.store.save_text_to_file(
        tmp_path / "var/check_mk/inventory/hostname.json", json.dumps(raw_tree)
    )
    cmk.ccc.store.save_bytes_to_file(
        tmp_path / "var/check_mk/inventory/hostname.json.gz", gzipped_json
    )

    inv_store = InventoryStore(tmp_path)
    inv_store.remove_inventory_tree(host_name=host_name)
    assert not (tmp_path / "var/check_mk/inventory/hostname").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.gz").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.json").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.json.gz").exists()


def test_load_status_data_tree_legacy(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    cmk.ccc.store.save_object_to_file(tmp_path / "tmp/check_mk/status_data/hostname", raw_tree)

    inv_store = InventoryStore(tmp_path)
    assert inv_store.load_status_data_tree(host_name=host_name) == deserialize_tree(raw_tree)
    assert (tmp_path / "tmp/check_mk/status_data/hostname").exists()
    assert not (tmp_path / "tmp/check_mk/status_data/hostname.json").exists()


def test_load_status_data_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    cmk.ccc.store.save_text_to_file(
        tmp_path / "tmp/check_mk/status_data/hostname.json", json.dumps(raw_tree)
    )

    inv_store = InventoryStore(tmp_path)
    assert inv_store.load_status_data_tree(host_name=host_name) == deserialize_tree(raw_tree)
    assert not (tmp_path / "tmp/check_mk/status_data/hostname").exists()
    assert (tmp_path / "tmp/check_mk/status_data/hostname.json").exists()


def test_save_status_data_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    cmk.ccc.store.save_object_to_file(tmp_path / "tmp/check_mk/status_data/hostname", raw_tree)

    inv_store = InventoryStore(tmp_path)
    inv_store.save_status_data_tree(host_name=host_name, tree=deserialize_tree(raw_tree))
    assert not (tmp_path / "tmp/check_mk/status_data/hostname").exists()
    assert not (tmp_path / "tmp/check_mk/status_data/hostname.gz").exists()
    assert (tmp_path / "tmp/check_mk/status_data/hostname.json").exists()
    assert not (tmp_path / "tmp/check_mk/status_data/hostname.json.gz").exists()


def test_remove_status_data_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    cmk.ccc.store.save_object_to_file(tmp_path / "tmp/check_mk/status_data/hostname", raw_tree)
    cmk.ccc.store.save_text_to_file(
        tmp_path / "tmp/check_mk/status_data/hostname.json", json.dumps(raw_tree)
    )

    inv_store = InventoryStore(tmp_path)
    inv_store.remove_status_data_tree(host_name=host_name)
    assert not (tmp_path / "tmp/check_mk/status_data/hostname").exists()
    assert not (tmp_path / "tmp/check_mk/status_data/hostname.gz").exists()
    assert not (tmp_path / "tmp/check_mk/status_data/hostname.json").exists()
    assert not (tmp_path / "tmp/check_mk/status_data/hostname.json.gz").exists()


def test_load_previous_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_archive/hostname/123", raw_tree
    )

    inv_store = InventoryStore(tmp_path)
    assert inv_store.load_previous_inventory_tree(host_name=host_name) == deserialize_tree(raw_tree)
    assert (tmp_path / "var/check_mk/inventory_archive/hostname/123").exists()
    assert not (tmp_path / "var/check_mk/inventory_archive/hostname/123.json").exists()


def test_archive_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    raw_tree = _raw_tree("val")
    gzipped = _gzipped_repr(raw_tree)
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", raw_tree)
    cmk.ccc.store.save_bytes_to_file(tmp_path / "var/check_mk/inventory/hostname.gz", gzipped)

    inv_store = InventoryStore(tmp_path)
    inv_store.archive_inventory_tree(host_name=host_name)
    assert not (tmp_path / "var/check_mk/inventory/hostname").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.gz").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.json").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.json.gz").exists()

    archive_file_paths = list((tmp_path / "var/check_mk/inventory_archive/hostname").iterdir())
    assert archive_file_paths
    for archive_file_path in archive_file_paths:
        assert archive_file_path.suffixes == [".json"]


def test_load_history(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    for idx in range(5):
        raw_tree = _raw_tree(f"val-{idx}")
        cmk.ccc.store.save_object_to_file(
            tmp_path / f"var/check_mk/inventory_archive/hostname/{idx}", raw_tree
        )
    raw_tree = _raw_tree("val")
    gzipped = _gzipped_repr(raw_tree)
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", raw_tree)
    cmk.ccc.store.save_bytes_to_file(tmp_path / "var/check_mk/inventory/hostname.gz", gzipped)

    history = load_history(
        HistoryStore(tmp_path),
        host_name,
        history_paths_filter=lambda paths: paths,
        delta_tree_filters=None,
    )
    assert len(history.entries) == 6
    assert not history.corrupted
    assert (tmp_path / "var/check_mk/inventory/hostname").exists()
    assert (tmp_path / "var/check_mk/inventory/hostname.gz").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.json").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.json.gz").exists()

    archive_file_paths = list((tmp_path / "var/check_mk/inventory_archive/hostname").iterdir())
    assert archive_file_paths
    for archive_file_path in archive_file_paths:
        assert archive_file_path.suffixes == []

    delta_cache_file_paths = list(
        (tmp_path / "var/check_mk/inventory_delta_cache/hostname").iterdir()
    )
    assert delta_cache_file_paths
    for delta_cache_file_path in delta_cache_file_paths:
        assert delta_cache_file_path.suffixes == [".json"]


def test_rename_legacy(tmp_path: Path) -> None:
    old_host_name = HostName("old_host_name")
    raw_tree = _raw_tree("val")
    gzipped = _gzipped_repr(raw_tree)
    cmk.ccc.store.save_object_to_file(
        tmp_path / f"var/check_mk/inventory/{old_host_name}", raw_tree
    )
    cmk.ccc.store.save_bytes_to_file(
        tmp_path / f"var/check_mk/inventory/{old_host_name}.gz", gzipped
    )
    cmk.ccc.store.save_object_to_file(
        tmp_path / f"tmp/check_mk/status_data/{old_host_name}", raw_tree
    )
    timestamps = list(range(5))
    for idx in timestamps:
        raw_tree = _raw_tree(f"val-{idx}")
        cmk.ccc.store.save_object_to_file(
            tmp_path / f"var/check_mk/inventory_archive/{old_host_name}/{idx}", raw_tree
        )
    for prev, cur in zip(timestamps, timestamps[1:]):
        raw_tree = _raw_tree(f"val-{prev}-{cur}")
        cmk.ccc.store.save_object_to_file(
            tmp_path / f"var/check_mk/inventory_delta_cache/{old_host_name}/{prev}_{cur}", raw_tree
        )

    new_host_name = HostName("new_host_name")
    rename(tmp_path, old_host_name=old_host_name, new_host_name=new_host_name)

    assert not (tmp_path / f"var/check_mk/inventory/{old_host_name}").exists()
    assert (tmp_path / f"var/check_mk/inventory/{new_host_name}").exists()
    assert not (tmp_path / f"var/check_mk/inventory/{old_host_name}.gz").exists()
    assert (tmp_path / f"var/check_mk/inventory/{new_host_name}.gz").exists()
    assert not (tmp_path / f"tmp/check_mk/status_data/{old_host_name}").exists()
    assert (tmp_path / f"tmp/check_mk/status_data/{new_host_name}").exists()

    assert not (tmp_path / f"var/check_mk/inventory_archive/{old_host_name}").exists()
    for idx in timestamps:
        assert not (tmp_path / f"var/check_mk/inventory_archive/{old_host_name}/{idx}").exists()
        assert (tmp_path / f"var/check_mk/inventory_archive/{new_host_name}/{idx}").exists()

    assert not (tmp_path / f"var/check_mk/inventory_delta_cache/{old_host_name}").exists()
    for prev, cur in zip(timestamps, timestamps[1:]):
        assert not (
            tmp_path / f"var/check_mk/inventory_delta_cache/{old_host_name}/{prev}_{cur}"
        ).exists()
        assert (
            tmp_path / f"var/check_mk/inventory_delta_cache/{new_host_name}/{prev}_{cur}"
        ).exists()


def test_rename(tmp_path: Path) -> None:
    old_host_name = HostName("old_host_name")
    raw_tree = _raw_tree("val")
    gzipped = _gzipped_json(raw_tree)
    cmk.ccc.store.save_text_to_file(
        tmp_path / f"var/check_mk/inventory/{old_host_name}.json", json.dumps(raw_tree)
    )
    cmk.ccc.store.save_bytes_to_file(
        tmp_path / f"var/check_mk/inventory/{old_host_name}.json.gz", gzipped
    )
    cmk.ccc.store.save_text_to_file(
        tmp_path / f"tmp/check_mk/status_data/{old_host_name}.json", json.dumps(raw_tree)
    )
    timestamps = list(range(5))
    for idx in timestamps:
        raw_tree = _raw_tree(f"val-{idx}")
        cmk.ccc.store.save_text_to_file(
            tmp_path / f"var/check_mk/inventory_archive/{old_host_name}/{idx}.json",
            json.dumps(raw_tree),
        )
    for prev, cur in zip(timestamps, timestamps[1:]):
        raw_tree = _raw_tree(f"val-{prev}-{cur}")
        cmk.ccc.store.save_text_to_file(
            tmp_path / f"var/check_mk/inventory_delta_cache/{old_host_name}/{prev}_{cur}.json",
            json.dumps(raw_tree),
        )

    new_host_name = HostName("new_host_name")
    rename(tmp_path, old_host_name=old_host_name, new_host_name=new_host_name)

    assert not (tmp_path / f"var/check_mk/inventory/{old_host_name}.json").exists()
    assert (tmp_path / f"var/check_mk/inventory/{new_host_name}.json").exists()
    assert not (tmp_path / f"var/check_mk/inventory/{old_host_name}.json.gz").exists()
    assert (tmp_path / f"var/check_mk/inventory/{new_host_name}.json.gz").exists()
    assert not (tmp_path / f"tmp/check_mk/status_data/{old_host_name}.json").exists()
    assert (tmp_path / f"tmp/check_mk/status_data/{new_host_name}.json").exists()

    assert not (tmp_path / f"var/check_mk/inventory_archive/{old_host_name}").exists()
    for idx in timestamps:
        assert not (
            tmp_path / f"var/check_mk/inventory_archive/{old_host_name}/{idx}.json"
        ).exists()
        assert (tmp_path / f"var/check_mk/inventory_archive/{new_host_name}/{idx}.json").exists()

    assert not (tmp_path / f"var/check_mk/inventory_delta_cache/{old_host_name}").exists()
    for prev, cur in zip(timestamps, timestamps[1:]):
        assert not (
            tmp_path / f"var/check_mk/inventory_delta_cache/{old_host_name}/{prev}_{cur}.json"
        ).exists()
        assert (
            tmp_path / f"var/check_mk/inventory_delta_cache/{new_host_name}/{prev}_{cur}.json"
        ).exists()


def test_archive_inventory_tree_keeps_the_table_retentions_of_a_legacy_tree(
    tmp_path: Path,
) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory/hostname", _tree_with_table_retentions()
    )
    RawInventoryStore(tmp_path).archive_inventory_tree(host_name=HostName("hostname"))
    assert (
        InventoryStore(tmp_path)
        .load_previous_inventory_tree(host_name=HostName("hostname"))
        .table.retentions
        == _TABLE_RETENTIONS
    )


def test_save_meta_and_raw_inventory_tree_keeps_the_table_retentions_of_a_legacy_tree(
    tmp_path: Path,
) -> None:
    RawInventoryStore(tmp_path).save_meta_and_raw_inventory_tree(
        host_name=HostName("hostname"),
        meta_and_raw_tree=parse_from_gzipped(_gzipped_repr(_tree_with_table_retentions())),
        timestamp=123456,
    )
    assert (
        InventoryStore(tmp_path)
        .load_inventory_tree(host_name=HostName("hostname"))
        .table.retentions
        == _TABLE_RETENTIONS
    )


def test_save_inventory_tree_writes_the_gzipped_tree_before_the_tree(tmp_path: Path) -> None:
    (tmp_path / "var/check_mk/inventory/hostname.json").mkdir(parents=True)
    tree = deserialize_tree(_raw_tree("new"))

    with pytest.raises(OSError):
        InventoryStore(tmp_path).save_inventory_tree(
            host_name=HostName("hostname"), tree=tree, meta=make_meta(do_archive=False)
        )

    assert parse_from_gzipped(
        (tmp_path / "var/check_mk/inventory/hostname.json.gz").read_bytes()
    ) == SDMetaAndRawTree(meta=make_meta(do_archive=False), raw_tree=serialize_tree(tree))


def test_save_meta_and_raw_inventory_tree_writes_the_gzipped_tree_before_the_tree(
    tmp_path: Path,
) -> None:
    (tmp_path / "var/check_mk/inventory/hostname.json").mkdir(parents=True)
    meta_and_raw_tree = SDMetaAndRawTree(meta=make_meta(do_archive=True), raw_tree=_raw_tree("new"))

    with pytest.raises(OSError):
        RawInventoryStore(tmp_path).save_meta_and_raw_inventory_tree(
            host_name=HostName("hostname"), meta_and_raw_tree=meta_and_raw_tree, timestamp=123456
        )

    assert (
        parse_from_gzipped((tmp_path / "var/check_mk/inventory/hostname.json.gz").read_bytes())
        == meta_and_raw_tree
    )
