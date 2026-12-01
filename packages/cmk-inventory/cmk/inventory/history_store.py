#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from cmk.ccc.hostaddress import HostName
from cmk.ccc.resulttype import Error, OK, Result

from .delta import compare_trees, ImmutableDeltaTree
from .filtering import filter_delta_tree, SDFilterChoice
from .paths import ArchivedTree, HistoryDeltaPath, InventoryPaths, TreePath
from .serialization import (
    deserialize_delta_cache_entry,
    SDRawDeltaCacheEntry,
    serialize_delta_cache_entry,
)
from .trees import ImmutableTree


class _ArchiveStoreProtocol(Protocol):
    def collect(self, *, host_name: HostName) -> Sequence[Result[ArchivedTree, Path]]: ...

    def load(self, archived_tree: ArchivedTree) -> Result[ImmutableTree, TreePath]: ...


class _DeltaCacheStoreProtocol(Protocol):
    def collect(self, *, host_name: HostName) -> Sequence[Result[HistoryDeltaPath, Path]]: ...

    def load(self, delta_path: HistoryDeltaPath) -> Result[SDRawDeltaCacheEntry, Path]: ...

    def save(
        self,
        *,
        host_name: HostName,
        previous_timestamp: int,
        current_timestamp: int,
        raw_entry: SDRawDeltaCacheEntry,
    ) -> None: ...

    def exists(
        self, *, host_name: HostName, first_timestamp: int, second_timestamp: int
    ) -> bool: ...


class _TreeStoreProtocol(Protocol):
    def load_inventory_tree(self, *, host_name: HostName) -> ImmutableTree: ...

    def inventory_tree_mtime(self, *, host_name: HostName) -> int | None: ...


@dataclass(frozen=True)
class _InventoryTree:
    tree_path: TreePath
    timestamp: int


@dataclass(frozen=True, kw_only=True)
class HistoryArchivePath:
    previous: ArchivedTree | _InventoryTree | None
    current: ArchivedTree | _InventoryTree

    @property
    def previous_timestamp(self) -> int:
        return -1 if self.previous is None else self.previous.timestamp

    @property
    def current_timestamp(self) -> int:
        return self.current.timestamp


@dataclass(frozen=True, kw_only=True)
class HistoryEntry:
    previous_timestamp: int
    current_timestamp: int
    new: int
    changed: int
    removed: int
    delta_tree: ImmutableDeltaTree

    @classmethod
    def from_raw(
        cls,
        *,
        previous_timestamp: int,
        current_timestamp: int,
        raw: SDRawDeltaCacheEntry,
    ) -> HistoryEntry:
        new, changed, removed, delta_tree = deserialize_delta_cache_entry(raw)
        return cls(
            previous_timestamp=previous_timestamp,
            current_timestamp=current_timestamp,
            new=new,
            changed=changed,
            removed=removed,
            delta_tree=delta_tree,
        )

    @classmethod
    def from_delta_tree(
        cls,
        *,
        previous_timestamp: int,
        current_timestamp: int,
        delta_tree: ImmutableDeltaTree,
    ) -> HistoryEntry:
        delta_stats = delta_tree.get_stats()
        return cls(
            previous_timestamp=previous_timestamp,
            current_timestamp=current_timestamp,
            new=delta_stats["new"],
            changed=delta_stats["changed"],
            removed=delta_stats["removed"],
            delta_tree=delta_tree,
        )

    @property
    def has_changes(self) -> bool:
        return bool(self.new or self.changed or self.removed)


@dataclass(frozen=True)
class History:
    entries: Sequence[HistoryEntry]
    corrupted: Sequence[str]


def _pair_history_paths(
    delta_paths: Sequence[HistoryDeltaPath], trees: Sequence[ArchivedTree | _InventoryTree]
) -> Sequence[HistoryDeltaPath | HistoryArchivePath]:
    known_paths: dict[tuple[int, int], HistoryDeltaPath | HistoryArchivePath] = {
        (p.previous_timestamp, p.current_timestamp): p for p in delta_paths
    }
    sorted_trees = sorted(trees, key=lambda t: t.timestamp)
    previous_trees: Sequence[ArchivedTree | _InventoryTree | None] = [None, *sorted_trees]
    for previous, current in zip(previous_trees, sorted_trees):
        path = HistoryArchivePath(previous=previous, current=current)
        known_paths.setdefault((path.previous_timestamp, path.current_timestamp), path)
    return [known_paths[key] for key in sorted(known_paths, key=lambda k: k[1])]


def _save_history_entry(
    delta_cache_store: _DeltaCacheStoreProtocol, host_name: HostName, history_entry: HistoryEntry
) -> None:
    delta_cache_store.save(
        host_name=host_name,
        previous_timestamp=history_entry.previous_timestamp,
        current_timestamp=history_entry.current_timestamp,
        raw_entry=serialize_delta_cache_entry(
            new=history_entry.new,
            changed=history_entry.changed,
            removed=history_entry.removed,
            delta_tree=history_entry.delta_tree,
        ),
    )


def cache_delta_of_newest_archived_trees(
    archive_store: _ArchiveStoreProtocol,
    delta_cache_store: _DeltaCacheStoreProtocol,
    *,
    host_name: HostName,
) -> Result[None, TreePath]:
    archived_trees = sorted(
        (r.ok for r in archive_store.collect(host_name=host_name) if r.is_ok()),
        key=lambda t: t.timestamp,
    )
    if len(archived_trees) < 2:
        return OK(None)

    second_last, last = archived_trees[-2:]
    if delta_cache_store.exists(
        host_name=host_name,
        first_timestamp=second_last.timestamp,
        second_timestamp=last.timestamp,
    ):
        return OK(None)

    second_last_tree = archive_store.load(second_last)
    last_tree = archive_store.load(last)
    if unreadable := [t for tree in (last_tree, second_last_tree) for t in tree.iter_error()]:
        return Error(unreadable[0])

    entry = HistoryEntry.from_delta_tree(
        previous_timestamp=second_last.timestamp,
        current_timestamp=last.timestamp,
        delta_tree=compare_trees(last_tree.ok, second_last_tree.ok),
    )
    if entry.has_changes:
        _save_history_entry(delta_cache_store, host_name, entry)
    return OK(None)


class HistoryStore:
    def __init__(
        self,
        omd_root: Path,
        *,
        archive_store: _ArchiveStoreProtocol,
        delta_cache_store: _DeltaCacheStoreProtocol,
        tree_store: _TreeStoreProtocol,
    ) -> None:
        self._inv_paths = InventoryPaths(omd_root)
        self._archive_store = archive_store
        self._delta_cache_store = delta_cache_store
        self._tree_store = tree_store
        self._lookup: dict[tuple[Path, Path], Result[ImmutableTree, TreePath]] = {}

    def _collect_paths_from_archive(
        self, host_name: HostName
    ) -> Iterator[Result[ArchivedTree | _InventoryTree, Path]]:
        if not (results := self._archive_store.collect(host_name=host_name)):
            return

        yield from results

        if (timestamp := self._tree_store.inventory_tree_mtime(host_name=host_name)) is not None:
            yield OK(
                _InventoryTree(
                    tree_path=self._inv_paths.inventory_tree(host_name), timestamp=timestamp
                )
            )

    def _collect_paths(
        self, host_name: HostName
    ) -> tuple[Sequence[HistoryDeltaPath | HistoryArchivePath], set[Path]]:
        delta_results = self._delta_cache_store.collect(host_name=host_name)
        tree_results = list(self._collect_paths_from_archive(host_name))
        corrupted = {r.error for r in delta_results if r.is_error()}
        corrupted.update(r.error for r in tree_results if r.is_error())
        return (
            _pair_history_paths(
                [r.ok for r in delta_results if r.is_ok()],
                [r.ok for r in tree_results if r.is_ok()],
            ),
            corrupted,
        )

    def _lookup_tree(
        self, host_name: HostName, path: ArchivedTree | _InventoryTree | None
    ) -> Result[ImmutableTree, TreePath]:
        if path is None:
            return OK(ImmutableTree())

        key = (path.tree_path.path, path.tree_path.legacy)
        if key not in self._lookup:
            match path:
                case ArchivedTree():
                    self._lookup[key] = self._archive_store.load(path)
                case _InventoryTree():
                    self._lookup[key] = OK(
                        self._tree_store.load_inventory_tree(host_name=host_name)
                    )
        return self._lookup[key]

    def _load_history_entry(
        self, *, host_name: HostName, path: HistoryDeltaPath | HistoryArchivePath
    ) -> Result[HistoryEntry, Sequence[Path]]:
        match path:
            case HistoryDeltaPath():
                if (raw := self._delta_cache_store.load(path)).is_error():
                    return Error([raw.error])

                return OK(
                    HistoryEntry.from_raw(
                        previous_timestamp=path.previous_timestamp,
                        current_timestamp=path.current_timestamp,
                        raw=raw.ok,
                    )
                )

            case HistoryArchivePath():
                current_tree = self._lookup_tree(host_name, path.current)
                previous_tree = self._lookup_tree(host_name, path.previous)
                if unreadable := [
                    tree_path
                    for tree in (current_tree, previous_tree)
                    for tree_path in tree.iter_error()
                ]:
                    return Error([p for t in unreadable for p in (t.path, t.legacy)])

                entry = HistoryEntry.from_delta_tree(
                    previous_timestamp=path.previous_timestamp,
                    current_timestamp=path.current_timestamp,
                    delta_tree=compare_trees(current_tree.ok, previous_tree.ok),
                )

                if entry.has_changes:
                    if isinstance(path.current, ArchivedTree):
                        _save_history_entry(self._delta_cache_store, host_name, entry)
                    return OK(entry)

                return Error(
                    [
                        path.current.tree_path.path,
                        path.current.tree_path.legacy,
                        path.current.tree_path.path,
                        path.current.tree_path.legacy,
                    ]
                )

    def _load_entries(
        self,
        host_name: HostName,
        paths: Sequence[HistoryDeltaPath | HistoryArchivePath],
        corrupted_paths: set[Path],
        delta_tree_filters: Sequence[SDFilterChoice] | None,
    ) -> History:
        entries = []
        corrupted = set(corrupted_paths)
        for path in paths:
            if (entry_result := self._load_history_entry(host_name=host_name, path=path)).is_ok():
                entries.append(entry_result.ok)
            else:
                corrupted.update(entry_result.error)

        sorted_corrupted = sorted(
            str(fp.relative_to(self._inv_paths.archive_dir.parent)) for fp in corrupted
        )
        if delta_tree_filters is None:
            return History(entries=entries, corrupted=sorted_corrupted)

        return History(
            entries=[
                HistoryEntry.from_delta_tree(
                    previous_timestamp=e.previous_timestamp,
                    current_timestamp=e.current_timestamp,
                    delta_tree=d,
                )
                for e in entries
                if (d := filter_delta_tree(e.delta_tree, delta_tree_filters))
            ],
            corrupted=sorted_corrupted,
        )

    def load(
        self, host_name: HostName, *, delta_tree_filters: Sequence[SDFilterChoice] | None
    ) -> History:
        paths, corrupted = self._collect_paths(host_name)
        return self._load_entries(host_name, paths, corrupted, delta_tree_filters)

    def load_latest_delta_tree(
        self, host_name: HostName, *, delta_tree_filters: Sequence[SDFilterChoice] | None
    ) -> ImmutableDeltaTree:
        paths, corrupted = self._collect_paths(host_name)
        history = self._load_entries(host_name, paths[-1:], corrupted, delta_tree_filters)
        return history.entries[0].delta_tree if history.entries else ImmutableDeltaTree()

    def load_delta_tree_at(
        self,
        host_name: HostName,
        timestamp: int,
        *,
        delta_tree_filters: Sequence[SDFilterChoice] | None,
    ) -> tuple[ImmutableDeltaTree, Sequence[str]] | None:
        paths, corrupted = self._collect_paths(host_name)
        if not (found := [p for p in paths if p.current_timestamp == timestamp]):
            return None
        history = self._load_entries(host_name, found[:1], corrupted, delta_tree_filters)
        return (
            history.entries[0].delta_tree if history.entries else ImmutableDeltaTree(),
            history.corrupted,
        )
