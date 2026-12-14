#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

import cmk.ccc.store
from cmk.ccc.hostaddress import HostName
from cmk.inventory.archive_store import ArchiveStore
from cmk.inventory.config import RawIntervalFromConfig
from cmk.inventory.filtering import SDFilterChoice
from cmk.inventory.paths import has_archive, InventoryPaths
from cmk.inventory.retention import update_from_previous
from cmk.inventory.serialization import (
    deserialize_tree,
    make_meta,
    parse_from_gzipped,
    SDMeta,
    SDMetaAndRawTree,
    SDRawTree,
    serialize_tree,
)
from cmk.inventory.tree_store import TreeStore
from cmk.inventory.trees import (
    ImmutableAttributes,
    ImmutableTree,
    MutableTree,
    RetentionInterval,
    SDKey,
    SDNodeName,
    SDRowIdent,
)
from cmk_inventory_tests.component._fixtures import (
    file_names,
    gzipped_json,
    gzipped_repr,
    raw_tree,
)


def test_load_inventory_tree_legacy(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", tree)

    assert (
        TreeStore(tmp_path).load_inventory_tree(host_name=host_name),
        file_names(tmp_path / "var/check_mk/inventory"),
    ) == (deserialize_tree(tree), ["hostname"])


def test_load_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    cmk.ccc.store.save_text_to_file(
        tmp_path / "var/check_mk/inventory/hostname.json", json.dumps(tree)
    )

    assert (
        TreeStore(tmp_path).load_inventory_tree(host_name=host_name),
        file_names(tmp_path / "var/check_mk/inventory"),
    ) == (deserialize_tree(tree), ["hostname.json"])


def test_save_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    gzipped = gzipped_repr(tree)
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", tree)
    cmk.ccc.store.save_bytes_to_file(tmp_path / "var/check_mk/inventory/hostname.gz", gzipped)

    tree_store = TreeStore(tmp_path)
    tree_store.save_inventory_tree(
        host_name=host_name,
        tree=deserialize_tree(tree),
        meta=make_meta(do_archive=True),
    )
    assert file_names(tmp_path / "var/check_mk/inventory") == [
        ".last",
        "hostname.json",
        "hostname.json.gz",
    ]


def test_remove_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    gzipped_as_repr = gzipped_repr(tree)
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", tree)
    cmk.ccc.store.save_bytes_to_file(
        tmp_path / "var/check_mk/inventory/hostname.gz", gzipped_as_repr
    )
    gzipped_as_json = gzipped_json(tree)
    cmk.ccc.store.save_text_to_file(
        tmp_path / "var/check_mk/inventory/hostname.json", json.dumps(tree)
    )
    cmk.ccc.store.save_bytes_to_file(
        tmp_path / "var/check_mk/inventory/hostname.json.gz", gzipped_as_json
    )

    tree_store = TreeStore(tmp_path)
    tree_store.remove_inventory_tree(host_name=host_name)
    assert file_names(tmp_path / "var/check_mk/inventory") == []


def test_load_status_data_tree_legacy(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    cmk.ccc.store.save_object_to_file(tmp_path / "tmp/check_mk/status_data/hostname", tree)

    assert (
        TreeStore(tmp_path).load_status_data_tree(host_name=host_name),
        file_names(tmp_path / "tmp/check_mk/status_data"),
    ) == (deserialize_tree(tree), ["hostname"])


def test_load_status_data_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    cmk.ccc.store.save_text_to_file(
        tmp_path / "tmp/check_mk/status_data/hostname.json", json.dumps(tree)
    )

    assert (
        TreeStore(tmp_path).load_status_data_tree(host_name=host_name),
        file_names(tmp_path / "tmp/check_mk/status_data"),
    ) == (deserialize_tree(tree), ["hostname.json"])


def test_save_status_data_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    cmk.ccc.store.save_object_to_file(tmp_path / "tmp/check_mk/status_data/hostname", tree)

    tree_store = TreeStore(tmp_path)
    tree_store.save_status_data_tree(host_name=host_name, tree=deserialize_tree(tree))
    assert file_names(tmp_path / "tmp/check_mk/status_data") == [".last", "hostname.json"]


def test_remove_status_data_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    cmk.ccc.store.save_object_to_file(tmp_path / "tmp/check_mk/status_data/hostname", tree)
    cmk.ccc.store.save_text_to_file(
        tmp_path / "tmp/check_mk/status_data/hostname.json", json.dumps(tree)
    )

    tree_store = TreeStore(tmp_path)
    tree_store.remove_status_data_tree(host_name=host_name)
    assert file_names(tmp_path / "tmp/check_mk/status_data") == []


def test_load_previous_inventory_tree(tmp_path: Path) -> None:
    host_name = HostName("hostname")
    tree = raw_tree("val")
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_archive/hostname/123", tree
    )

    assert (
        TreeStore(tmp_path).load_previous_inventory_tree(host_name=host_name),
        file_names(tmp_path / "var/check_mk/inventory_archive/hostname"),
    ) == (deserialize_tree(tree), ["123"])


def test_save_inventory_tree_writes_the_gzipped_tree_before_the_tree(tmp_path: Path) -> None:
    (tmp_path / "var/check_mk/inventory/hostname.json").mkdir(parents=True)
    tree = deserialize_tree(raw_tree("new"))

    with pytest.raises(OSError):
        TreeStore(tmp_path).save_inventory_tree(
            host_name=HostName("hostname"), tree=tree, meta=make_meta(do_archive=False)
        )

    assert parse_from_gzipped(
        (tmp_path / "var/check_mk/inventory/hostname.json.gz").read_bytes()
    ) == SDMetaAndRawTree(meta=make_meta(do_archive=False), raw_tree=serialize_tree(tree))


@pytest.mark.parametrize(
    "do_archive",
    [
        pytest.param(True, id="do-archive"),
        pytest.param(False, id="do-not-archive"),
    ],
)
def test_save_inventory_tree_writes_the_meta(tmp_path: Path, do_archive: bool) -> None:
    host_name = HostName("heute")
    tree = MutableTree()
    tree.add(
        path=(SDNodeName("path-to"), SDNodeName("node")), pairs=[{SDKey("foo"): 1, SDKey("bär"): 2}]
    )
    tree_store = TreeStore(tmp_path)
    tree_store.save_inventory_tree(
        host_name=host_name,
        tree=tree,
        meta=make_meta(do_archive=do_archive),
    )

    assert parse_from_gzipped(
        (tmp_path / "var/check_mk/inventory/heute.json.gz").read_bytes()
    ) == SDMetaAndRawTree(
        meta=SDMeta(version="1", do_archive=do_archive), raw_tree=serialize_tree(tree)
    )


@pytest.mark.parametrize(
    "tree_name",
    [
        pytest.param(HostName("tree_addresses_ordered"), id="addresses_ordered"),
        pytest.param(HostName("tree_addresses_unordered"), id="addresses_unordered"),
        pytest.param(HostName("tree_inv"), id="inv"),
        pytest.param(HostName("tree_new_addresses"), id="new_addresses"),
        pytest.param(
            HostName("tree_new_addresses_arrays_memory"), id="new_addresses_arrays_memory"
        ),
        pytest.param(HostName("tree_new_arrays"), id="new_arrays"),
        pytest.param(HostName("tree_new_heute"), id="new_heute"),
        pytest.param(HostName("tree_new_interfaces"), id="new_interfaces"),
        pytest.param(
            HostName("tree_new_large_ora_tablespaces_fixed_len"),
            id="new_large_ora_tablespaces_fixed_len",
        ),
        pytest.param(
            HostName("tree_new_large_ora_tablespaces_variable_len"),
            id="new_large_ora_tablespaces_variable_len",
        ),
        pytest.param(HostName("tree_new_memory"), id="new_memory"),
        pytest.param(HostName("tree_old_addresses"), id="old_addresses"),
        pytest.param(
            HostName("tree_old_addresses_arrays_memory"), id="old_addresses_arrays_memory"
        ),
        pytest.param(HostName("tree_old_arrays"), id="old_arrays"),
        pytest.param(HostName("tree_old_heute"), id="old_heute"),
        pytest.param(HostName("tree_old_interfaces"), id="old_interfaces"),
        pytest.param(HostName("tree_old_large_ora_tablespaces"), id="old_large_ora_tablespaces"),
        pytest.param(HostName("tree_old_memory"), id="old_memory"),
        pytest.param(HostName("tree_status"), id="status"),
    ],
)
def test_save_and_load_real_tree(
    tree_name: HostName, tmp_path: Path, sample_tree_store: TreeStore
) -> None:
    orig_tree = sample_tree_store.load_inventory_tree(host_name=tree_name)
    tree_store = TreeStore(tmp_path)
    tree_store.save_inventory_tree(
        host_name=HostName("foo"),
        tree=orig_tree,
        meta=make_meta(do_archive=False),
    )
    assert tree_store.load_inventory_tree(host_name=HostName("foo")) == orig_tree


def test_load_previous_inventory_tree_prefers_the_current_tree(tmp_path: Path) -> None:
    cmk.ccc.store.save_text_to_file(
        tmp_path / "var/check_mk/inventory/hostname.json", json.dumps(raw_tree("current"))
    )
    cmk.ccc.store.save_text_to_file(
        tmp_path / "var/check_mk/inventory_archive/hostname/123.json",
        json.dumps(raw_tree("archived")),
    )

    tree = TreeStore(tmp_path).load_previous_inventory_tree(host_name=HostName("hostname"))

    assert tree == deserialize_tree(raw_tree("current"))


def test_load_previous_inventory_tree_without_any_tree_is_empty(tmp_path: Path) -> None:
    assert not TreeStore(tmp_path).load_previous_inventory_tree(host_name=HostName("hostname"))


def test_load_previous_inventory_tree_skips_archive_files_without_a_timestamp(
    tmp_path: Path,
) -> None:
    archive_dir = tmp_path / "var/check_mk/inventory_archive/hostname"
    cmk.ccc.store.save_text_to_file(archive_dir / "123.json", json.dumps(raw_tree("archived")))
    cmk.ccc.store.save_text_to_file(archive_dir / "foo", "")

    tree = TreeStore(tmp_path).load_previous_inventory_tree(host_name=HostName("hostname"))

    assert tree == deserialize_tree(raw_tree("archived"))


def _tree_with(key: str, value: str) -> SDRawTree:
    return SDRawTree(Attributes={"Pairs": {SDKey(key): value}}, Table={}, Nodes={})


def _save_inventory_and_status_data_trees(tree_store: TreeStore, host_name: HostName) -> None:
    tree_store.save_inventory_tree(
        host_name=host_name,
        tree=deserialize_tree(_tree_with("inv", "1")),
        meta=make_meta(do_archive=False),
    )
    tree_store.save_status_data_tree(
        host_name=host_name, tree=deserialize_tree(_tree_with("file", "2"))
    )


def test_load_merged_tree_merges_the_status_data_file(tmp_path: Path) -> None:
    tree_store = TreeStore(tmp_path)
    _save_inventory_and_status_data_trees(tree_store, HostName("hostname"))

    assert tree_store.load_merged_tree(
        host_name=HostName("hostname"), raw_status_data_tree=b"", tree_filters=None
    ) == deserialize_tree(
        SDRawTree(Attributes={"Pairs": {SDKey("inv"): "1", SDKey("file"): "2"}}, Table={}, Nodes={})
    )


def test_load_merged_tree_prefers_the_raw_status_data_to_the_file(tmp_path: Path) -> None:
    tree_store = TreeStore(tmp_path)
    _save_inventory_and_status_data_trees(tree_store, HostName("hostname"))

    assert tree_store.load_merged_tree(
        host_name=HostName("hostname"),
        raw_status_data_tree=json.dumps(_tree_with("raw", "3")).encode(),
        tree_filters=None,
    ) == deserialize_tree(
        SDRawTree(Attributes={"Pairs": {SDKey("inv"): "1", SDKey("raw"): "3"}}, Table={}, Nodes={})
    )


def test_load_merged_tree_keeps_only_the_filtered_keys(tmp_path: Path) -> None:
    tree_store = TreeStore(tmp_path)
    _save_inventory_and_status_data_trees(tree_store, HostName("hostname"))

    assert tree_store.load_merged_tree(
        host_name=HostName("hostname"),
        raw_status_data_tree=b"",
        tree_filters=[
            SDFilterChoice(path=(), pairs=[SDKey("file")], columns="nothing", nodes="nothing")
        ],
    ) == deserialize_tree(SDRawTree(Attributes={"Pairs": {SDKey("file"): "2"}}, Table={}, Nodes={}))


def _previous_tree(value: str) -> ImmutableTree:
    return ImmutableTree(attributes=ImmutableAttributes(pairs={SDKey("key"): value}))


def _current_tree(value: str) -> MutableTree:
    tree = MutableTree()
    tree.add(path=(), pairs=[{SDKey("key"): value}])
    return tree


def _retained_tree(value: str) -> MutableTree:
    tree = _current_tree(value)
    update_from_previous(
        tree,
        now=0,
        previous_tree=ImmutableTree(),
        raw_intervals_from_config=[
            RawIntervalFromConfig(interval=30, visible_raw_path="", attributes="all")
        ],
        pairs_cache_info={(): (10, 20)},
        columns_cache_info={},
    )
    return tree


def _save_if_changed(
    tmp_path: Path, previous_tree: ImmutableTree, tree: MutableTree
) -> Sequence[str]:
    tree_store = TreeStore(tmp_path)
    tree_store.save_inventory_tree(
        host_name=HostName("host"), tree=previous_tree, meta=make_meta(do_archive=False)
    )
    InventoryPaths(tmp_path).inventory_marker_file.unlink()
    return tree_store.save_if_changed(
        host_name=HostName("host"), previous_tree=previous_tree, tree=tree
    )


@pytest.mark.parametrize(
    "previous_tree, tree, archived_and_saved",
    [
        pytest.param(_previous_tree("old"), MutableTree(), (True, False), id="no-tree"),
        pytest.param(_previous_tree("old"), _current_tree("new"), (True, True), id="changed"),
        pytest.param(_previous_tree("same"), _current_tree("same"), (False, False), id="unchanged"),
        pytest.param(
            _previous_tree("same"),
            _retained_tree("same"),
            (False, True),
            id="unchanged-with-update-results",
        ),
    ],
)
def test_save_if_changed(
    tmp_path: Path,
    previous_tree: ImmutableTree,
    tree: MutableTree,
    archived_and_saved: tuple[bool, bool],
) -> None:
    _save_if_changed(tmp_path, previous_tree, tree)
    inv_paths = InventoryPaths(tmp_path)
    assert (
        has_archive(inv_paths, HostName("host")),
        inv_paths.inventory_marker_file.exists(),
    ) == archived_and_saved


def test_save_if_changed_saves_a_first_tree_without_archiving(tmp_path: Path) -> None:
    TreeStore(tmp_path).save_if_changed(
        host_name=HostName("host"), previous_tree=ImmutableTree(), tree=_current_tree("new")
    )

    inv_paths = InventoryPaths(tmp_path)
    assert (
        has_archive(inv_paths, HostName("host")),
        inv_paths.inventory_marker_file.exists(),
    ) == (False, True)


def test_save_if_changed_reports_the_update_results(tmp_path: Path) -> None:
    assert _save_if_changed(tmp_path, _previous_tree("same"), _retained_tree("same")) == [
        "Updated inventory tree:\n  Path '':\n    [Attributes] Keep until: key (60)",
        "Save new inventory tree.",
    ]


def _save_tree_at(tmp_path: Path, tree: ImmutableTree, timestamp: int) -> None:
    TreeStore(tmp_path).save_inventory_tree(
        host_name=HostName("host"), tree=tree, meta=make_meta(do_archive=False)
    )
    os.utime(InventoryPaths(tmp_path).inventory_tree(HostName("host")).path, (timestamp, timestamp))


def test_save_if_changed_caches_no_delta_of_the_first_archived_tree(tmp_path: Path) -> None:
    _save_tree_at(tmp_path, _previous_tree("old"), 100)

    TreeStore(tmp_path).save_if_changed(
        host_name=HostName("host"), previous_tree=_previous_tree("old"), tree=_current_tree("new")
    )

    assert not InventoryPaths(tmp_path).delta_cache_host(HostName("host")).exists()


def test_save_if_changed_caches_the_delta_to_the_previous_archived_tree(tmp_path: Path) -> None:
    tree_store = TreeStore(tmp_path)
    _save_tree_at(tmp_path, _previous_tree("older"), 50)
    tree_store.save_if_changed(
        host_name=HostName("host"),
        previous_tree=_previous_tree("older"),
        tree=_current_tree("old"),
    )
    _save_tree_at(tmp_path, _previous_tree("old"), 100)

    tree_store.save_if_changed(
        host_name=HostName("host"),
        previous_tree=_previous_tree("old"),
        tree=_current_tree("new"),
    )

    assert file_names(InventoryPaths(tmp_path).delta_cache_host(HostName("host"))) == [
        "50_100.json"
    ]


def test_save_if_changed_keeps_an_already_cached_delta(tmp_path: Path) -> None:
    tree_store = TreeStore(tmp_path)
    _save_tree_at(tmp_path, _previous_tree("older"), 50)
    tree_store.save_if_changed(
        host_name=HostName("host"), previous_tree=_previous_tree("older"), tree=_current_tree("old")
    )
    _save_tree_at(tmp_path, _previous_tree("old"), 100)
    cached_delta = InventoryPaths(tmp_path).delta_cache_tree(HostName("host"), 50, 100).path
    cmk.ccc.store.save_text_to_file(cached_delta, "cached")

    tree_store.save_if_changed(
        host_name=HostName("host"), previous_tree=_previous_tree("old"), tree=_current_tree("new")
    )

    assert cached_delta.read_text() == "cached"


def _save_new_tree_over_a_corrupt_archive(tree_store: TreeStore, tmp_path: Path) -> Sequence[str]:
    cmk.ccc.store.save_text_to_file(tmp_path / "var/check_mk/inventory_archive/host/50.json", "{")
    _save_tree_at(tmp_path, _previous_tree("old"), 100)
    return tree_store.save_if_changed(
        host_name=HostName("host"),
        previous_tree=_previous_tree("old"),
        tree=_current_tree("new"),
    )


def test_save_if_changed_saves_the_tree_despite_a_corrupt_archived_tree(tmp_path: Path) -> None:
    tree_store = TreeStore(tmp_path)

    _save_new_tree_over_a_corrupt_archive(tree_store, tmp_path)

    assert tree_store.load_inventory_tree(host_name=HostName("host")).attributes.pairs == {
        SDKey("key"): "new"
    }


def test_save_if_changed_reports_a_delta_it_cannot_cache(tmp_path: Path) -> None:
    assert _save_new_tree_over_a_corrupt_archive(TreeStore(tmp_path), tmp_path)[-1] == (
        "Cannot cache the delta of the unreadable archived tree"
        f" {tmp_path}/var/check_mk/inventory_archive/host/50.json."
    )


def _save_synced_inventory_tree(tmp_path: Path, timestamp: int) -> SDMetaAndRawTree:
    meta_and_raw_tree = SDMetaAndRawTree(meta=make_meta(do_archive=True), raw_tree=raw_tree("val"))
    TreeStore(tmp_path).save_synced_inventory_tree(
        host_name=HostName("hostname"),
        meta_and_raw_tree=meta_and_raw_tree,
        timestamp=timestamp,
    )
    return meta_and_raw_tree


def test_save_synced_inventory_tree_dates_the_tree(tmp_path: Path) -> None:
    _save_synced_inventory_tree(tmp_path, 123456)
    assert (tmp_path / "var/check_mk/inventory/hostname.json").stat().st_mtime == 123456


def test_save_synced_inventory_tree_dates_the_gzipped_tree(tmp_path: Path) -> None:
    _save_synced_inventory_tree(tmp_path, 123456)
    assert (tmp_path / "var/check_mk/inventory/hostname.json.gz").stat().st_mtime == 123456


def test_save_synced_inventory_tree_is_read_back_from_the_gzipped_tree(
    tmp_path: Path,
) -> None:
    meta_and_raw_tree = _save_synced_inventory_tree(tmp_path, 123456)
    assert (
        parse_from_gzipped((tmp_path / "var/check_mk/inventory/hostname.json.gz").read_bytes())
        == meta_and_raw_tree
    )


def test_save_synced_inventory_tree_writes_the_gzipped_tree_before_the_tree(
    tmp_path: Path,
) -> None:
    (tmp_path / "var/check_mk/inventory/hostname.json").mkdir(parents=True)

    with pytest.raises(OSError):
        _save_synced_inventory_tree(tmp_path, 123456)

    assert parse_from_gzipped(
        (tmp_path / "var/check_mk/inventory/hostname.json.gz").read_bytes()
    ) == SDMetaAndRawTree(meta=make_meta(do_archive=True), raw_tree=raw_tree("val"))


def test_synced_tree_is_archived_dated_by_its_remote_timestamp(tmp_path: Path) -> None:
    _save_synced_inventory_tree(tmp_path, 123)

    ArchiveStore(tmp_path).archive_inventory_tree(host_name=HostName("hostname"), debug=False)

    assert list((tmp_path / "var/check_mk/inventory_archive/hostname").iterdir()) == [
        tmp_path / "var/check_mk/inventory_archive/hostname/123.json"
    ]


def test_save_synced_inventory_tree_keeps_the_table_retentions_of_a_legacy_tree(
    tmp_path: Path,
    tree_with_table_retentions: SDRawTree,
    table_retentions: Mapping[SDRowIdent, Mapping[SDKey, RetentionInterval]],
) -> None:
    TreeStore(tmp_path).save_synced_inventory_tree(
        host_name=HostName("hostname"),
        meta_and_raw_tree=parse_from_gzipped(gzipped_repr(tree_with_table_retentions)),
        timestamp=123456,
    )
    assert (
        TreeStore(tmp_path).load_inventory_tree(host_name=HostName("hostname")).table.retentions
        == table_retentions
    )
