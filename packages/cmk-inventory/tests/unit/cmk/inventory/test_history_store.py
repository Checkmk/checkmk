#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence
from pathlib import Path

from cmk.ccc.hostaddress import HostName
from cmk.ccc.resulttype import Error, OK, Result
from cmk.inventory.history_store import (
    _pair_history_paths,
    cache_delta_of_newest_archived_trees,
    HistoryArchivePath,
    HistoryStore,
)
from cmk.inventory.paths import ArchivedTree, HistoryDeltaPath, InventoryPaths, TreePath
from cmk.inventory.serialization import SDRawDeltaCacheEntry, SDRawDeltaTree
from cmk.inventory.trees import ImmutableAttributes, ImmutableTree, SDKey

_HOST_NAME = HostName("host")


def _tree(value: str) -> ImmutableTree:
    return ImmutableTree(attributes=ImmutableAttributes(pairs={SDKey("key"): value}))


class FakeArchiveStore:
    def __init__(
        self,
        root: Path,
        trees: Mapping[int, ImmutableTree],
        *,
        unreadable: Sequence[int] = (),
    ) -> None:
        self._inv_paths = InventoryPaths(root)
        self._trees = trees
        self._unreadable = unreadable

    def collect(self, *, host_name: HostName) -> Sequence[Result[ArchivedTree, Path]]:
        return [
            OK(
                ArchivedTree(
                    tree_path=self._inv_paths.archive_tree(host_name, timestamp),
                    timestamp=timestamp,
                )
            )
            for timestamp in [*self._trees, *self._unreadable]
        ]

    def load(self, archived_tree: ArchivedTree) -> Result[ImmutableTree, TreePath]:
        if archived_tree.timestamp in self._unreadable:
            return Error(archived_tree.tree_path)
        return OK(self._trees[archived_tree.timestamp])


class FakeDeltaCacheStore:
    def __init__(
        self,
        root: Path,
        entries: Mapping[tuple[int, int], SDRawDeltaCacheEntry],
        *,
        unreadable: Sequence[tuple[int, int]] = (),
    ) -> None:
        self._inv_paths = InventoryPaths(root)
        self._entries = entries
        self._unreadable = unreadable
        self.saved: dict[tuple[int, int], SDRawDeltaCacheEntry] = {}

    def collect(self, *, host_name: HostName) -> Sequence[Result[HistoryDeltaPath, Path]]:
        return [
            OK(
                HistoryDeltaPath(
                    file_path=self._inv_paths.delta_cache_tree(host_name, previous, current).path,
                    previous_timestamp=previous,
                    current_timestamp=current,
                )
            )
            for previous, current in [*self._entries, *self._unreadable]
        ]

    def load(self, delta_path: HistoryDeltaPath) -> Result[SDRawDeltaCacheEntry, Path]:
        key = (delta_path.previous_timestamp, delta_path.current_timestamp)
        if key in self._unreadable:
            return Error(delta_path.file_path)
        return OK(self._entries[key])

    def save(
        self,
        *,
        host_name: HostName,  # noqa: ARG002 - keyword of the protocol
        previous_timestamp: int,
        current_timestamp: int,
        raw_entry: SDRawDeltaCacheEntry,
    ) -> None:
        self.saved[(previous_timestamp, current_timestamp)] = raw_entry

    def exists(
        self,
        *,
        host_name: HostName,  # noqa: ARG002 - keyword of the protocol
        first_timestamp: int,
        second_timestamp: int,
    ) -> bool:
        return (first_timestamp, second_timestamp) in self._entries


class FakeTreeStore:
    def __init__(self, tree: ImmutableTree, mtime: int | None) -> None:
        self._tree = tree
        self._mtime = mtime

    def load_inventory_tree(
        self,
        *,
        host_name: HostName,  # noqa: ARG002 - keyword of the protocol
    ) -> ImmutableTree:
        return self._tree

    def inventory_tree_mtime(
        self,
        *,
        host_name: HostName,  # noqa: ARG002 - keyword of the protocol
    ) -> int | None:
        return self._mtime


def test_load_history_compares_each_tree_with_its_predecessor(tmp_path: Path) -> None:
    history_store = HistoryStore(
        tmp_path,
        archive_store=FakeArchiveStore(tmp_path, {1: _tree("a"), 2: _tree("b")}),
        delta_cache_store=FakeDeltaCacheStore(tmp_path, {}),
        tree_store=FakeTreeStore(_tree("c"), 3),
    )

    history = history_store.load(_HOST_NAME, delta_tree_filters=None)

    assert [(e.previous_timestamp, e.current_timestamp) for e in history.entries] == [
        (-1, 1),
        (1, 2),
        (2, 3),
    ]


def test_load_history_caches_the_deltas_between_archived_trees_only(tmp_path: Path) -> None:
    delta_cache = FakeDeltaCacheStore(tmp_path, {})

    HistoryStore(
        tmp_path,
        archive_store=FakeArchiveStore(tmp_path, {1: _tree("a"), 2: _tree("b")}),
        delta_cache_store=delta_cache,
        tree_store=FakeTreeStore(_tree("c"), 3),
    ).load(_HOST_NAME, delta_tree_filters=None)

    assert set(delta_cache.saved) == {(-1, 1), (1, 2)}


def test_load_history_prefers_the_cached_delta(tmp_path: Path) -> None:
    history_store = HistoryStore(
        tmp_path,
        archive_store=FakeArchiveStore(tmp_path, {1: _tree("a")}),
        delta_cache_store=FakeDeltaCacheStore(
            tmp_path, {(-1, 1): (7, 8, 9, SDRawDeltaTree(Attributes={}, Table={}, Nodes={}))}
        ),
        tree_store=FakeTreeStore(ImmutableTree(), None),
    )

    history = history_store.load(_HOST_NAME, delta_tree_filters=None)

    assert [(e.new, e.changed, e.removed) for e in history.entries] == [(7, 8, 9)]


def test_load_history_without_an_archive_ignores_the_inventory_tree(tmp_path: Path) -> None:
    history_store = HistoryStore(
        tmp_path,
        archive_store=FakeArchiveStore(tmp_path, {}),
        delta_cache_store=FakeDeltaCacheStore(tmp_path, {}),
        tree_store=FakeTreeStore(_tree("c"), 3),
    )

    assert not history_store.load(_HOST_NAME, delta_tree_filters=None).entries


def test_load_history_reports_an_unreadable_archived_tree(tmp_path: Path) -> None:
    history_store = HistoryStore(
        tmp_path,
        archive_store=FakeArchiveStore(tmp_path, {1: _tree("a")}, unreadable=[2]),
        delta_cache_store=FakeDeltaCacheStore(tmp_path, {}),
        tree_store=FakeTreeStore(ImmutableTree(), None),
    )

    assert history_store.load(_HOST_NAME, delta_tree_filters=None).corrupted == [
        "inventory_archive/host/2",
        "inventory_archive/host/2.json",
    ]


def test_load_history_reports_an_unreadable_cached_delta(tmp_path: Path) -> None:
    history_store = HistoryStore(
        tmp_path,
        archive_store=FakeArchiveStore(tmp_path, {}),
        delta_cache_store=FakeDeltaCacheStore(tmp_path, {}, unreadable=[(-1, 1)]),
        tree_store=FakeTreeStore(ImmutableTree(), None),
    )

    assert history_store.load(_HOST_NAME, delta_tree_filters=None).corrupted == [
        "inventory_delta_cache/host/None_1.json"
    ]


def _archived(root: Path, timestamp: int) -> ArchivedTree:
    return ArchivedTree(
        tree_path=TreePath(
            path=root / f"archive/{timestamp}.json", legacy=root / f"archive/{timestamp}"
        ),
        timestamp=timestamp,
    )


def _delta_path(root: Path, previous: int, current: int) -> HistoryDeltaPath:
    return HistoryDeltaPath(
        file_path=root / f"delta_cache/{previous}_{current}.json",
        previous_timestamp=previous,
        current_timestamp=current,
    )


def test_pair_history_paths_pairs_each_tree_with_its_predecessor(tmp_path: Path) -> None:
    assert _pair_history_paths([], [_archived(tmp_path, 2), _archived(tmp_path, 1)]) == [
        HistoryArchivePath(previous=None, current=_archived(tmp_path, 1)),
        HistoryArchivePath(previous=_archived(tmp_path, 1), current=_archived(tmp_path, 2)),
    ]


def test_pair_history_paths_prefers_the_cached_delta(tmp_path: Path) -> None:
    assert _pair_history_paths(
        [_delta_path(tmp_path, 1, 2)], [_archived(tmp_path, 1), _archived(tmp_path, 2)]
    ) == [
        HistoryArchivePath(previous=None, current=_archived(tmp_path, 1)),
        _delta_path(tmp_path, 1, 2),
    ]


def test_pair_history_paths_keeps_cached_deltas_without_trees(tmp_path: Path) -> None:
    assert _pair_history_paths([_delta_path(tmp_path, -1, 5)], []) == [_delta_path(tmp_path, -1, 5)]


def _cache_delta(
    root: Path,
    trees: Mapping[int, ImmutableTree],
    cached: Mapping[tuple[int, int], SDRawDeltaCacheEntry] | None = None,
) -> FakeDeltaCacheStore:
    delta_cache = FakeDeltaCacheStore(root, cached or {})
    cache_delta_of_newest_archived_trees(
        FakeArchiveStore(root, trees), delta_cache, host_name=_HOST_NAME
    )
    return delta_cache


def test_cache_delta_of_a_single_tree_caches_nothing(tmp_path: Path) -> None:
    assert not _cache_delta(tmp_path, {3: _tree("c")}).saved


def test_cache_delta_compares_the_two_newest_trees(tmp_path: Path) -> None:
    assert list(_cache_delta(tmp_path, {1: _tree("a"), 2: _tree("b"), 3: _tree("c")}).saved) == [
        (2, 3)
    ]


def test_cache_delta_counts_the_changes(tmp_path: Path) -> None:
    assert _cache_delta(tmp_path, {2: _tree("b"), 3: _tree("c")}).saved[(2, 3)][:3] == (0, 1, 0)


def test_cache_delta_without_changes_caches_nothing(tmp_path: Path) -> None:
    assert not _cache_delta(tmp_path, {2: _tree("b"), 3: _tree("b")}).saved


def test_cache_delta_keeps_an_already_cached_delta(tmp_path: Path) -> None:
    assert not _cache_delta(
        tmp_path,
        {2: _tree("b"), 3: _tree("c")},
        {(2, 3): (0, 0, 0, SDRawDeltaTree(Attributes={}, Table={}, Nodes={}))},
    ).saved


def test_cache_delta_of_an_unreadable_previous_tree_fails(tmp_path: Path) -> None:
    assert cache_delta_of_newest_archived_trees(
        FakeArchiveStore(tmp_path, {3: _tree("c")}, unreadable=[2]),
        FakeDeltaCacheStore(tmp_path, {}),
        host_name=_HOST_NAME,
    ) == Error(InventoryPaths(tmp_path).archive_tree(_HOST_NAME, 2))
