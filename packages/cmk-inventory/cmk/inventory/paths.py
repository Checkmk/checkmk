#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from cmk.ccc.hostaddress import HostName, HostNameValidationError


# TODO CMK-23408
@dataclass(frozen=True, kw_only=True)
class TreePath:
    path: Path
    legacy: Path

    def __post_init__(self) -> None:
        if self.path.suffix != ".json":
            raise ValueError(self.path)

    @classmethod
    def from_archive_or_delta_cache_file_path(cls, file_path: Path) -> Self:
        return (
            cls(path=file_path, legacy=file_path.with_suffix(""))
            if file_path.suffix == ".json"
            else cls(path=Path(f"{file_path}.json"), legacy=file_path)
        )


@dataclass(frozen=True)
class ArchivedTree:
    tree_path: TreePath
    timestamp: int


@dataclass(frozen=True)
class HistoryDeltaPath:
    file_path: Path
    previous_timestamp: int
    current_timestamp: int


# TODO CMK-23408
@dataclass(frozen=True, kw_only=True)
class TreePathGz:
    path: Path
    legacy: Path

    def __post_init__(self) -> None:
        if self.path.suffixes[-2:] != [".json", ".gz"]:
            raise ValueError(self.path)
        if self.legacy.suffix != ".gz":
            raise ValueError(self.legacy)


def _file_name(host_name: HostName) -> str:
    if not host_name:
        raise HostNameValidationError("empty host name", raw=str(host_name))
    return str(HostName(host_name))


class InventoryPaths:
    def __init__(self, omd_root: Path) -> None:
        self.inventory_dir = omd_root / "var/check_mk/inventory"
        self.status_data_dir = omd_root / "tmp/check_mk/status_data"
        self.archive_dir = omd_root / "var/check_mk/inventory_archive"
        self.delta_cache_dir = omd_root / "var/check_mk/inventory_delta_cache"
        self.auto_dir = omd_root / "var/check_mk/autoinventory"

    @property
    def inventory_marker_file(self) -> Path:
        return self.inventory_dir / ".last"

    def inventory_tree(self, host_name: HostName) -> TreePath:
        return TreePath(
            path=self.inventory_dir / f"{_file_name(host_name)}.json",
            legacy=self.inventory_dir / _file_name(host_name),
        )

    def inventory_tree_gz(self, host_name: HostName) -> TreePathGz:
        return TreePathGz(
            path=self.inventory_dir / f"{_file_name(host_name)}.json.gz",
            legacy=self.inventory_dir / f"{_file_name(host_name)}.gz",
        )

    @property
    def status_data_marker_file(self) -> Path:
        return self.status_data_dir / ".last"

    def status_data_tree(self, host_name: HostName) -> TreePath:
        return TreePath(
            path=self.status_data_dir / f"{_file_name(host_name)}.json",
            legacy=self.status_data_dir / _file_name(host_name),
        )

    def host_tree_files(self, host_name: HostName) -> Sequence[Path]:
        inventory_tree = self.inventory_tree(host_name)
        inventory_tree_gz = self.inventory_tree_gz(host_name)
        status_data_tree = self.status_data_tree(host_name)
        return [
            inventory_tree.path,
            inventory_tree.legacy,
            inventory_tree_gz.path,
            inventory_tree_gz.legacy,
            status_data_tree.path,
            status_data_tree.legacy,
        ]

    def archive_host(self, host_name: HostName) -> Path:
        return self.archive_dir / _file_name(host_name)

    def archive_tree(self, host_name: HostName, timestamp: int) -> TreePath:
        return TreePath(
            path=self.archive_host(host_name) / f"{timestamp}.json",
            legacy=self.archive_host(host_name) / str(timestamp),
        )

    def delta_cache_host(self, host_name: HostName) -> Path:
        return self.delta_cache_dir / _file_name(host_name)

    def delta_cache_tree(self, host_name: HostName, previous: int, current: int) -> TreePath:
        if previous < -1 or previous >= current:
            raise ValueError(previous)
        previous_name = "None" if previous == -1 else str(previous)
        return TreePath(
            path=self.delta_cache_host(host_name) / f"{previous_name}_{current}.json",
            legacy=self.delta_cache_host(host_name) / f"{previous_name}_{current}",
        )


def collect_files(directory: Path) -> Sequence[Path]:
    try:
        return list(directory.iterdir())
    except FileNotFoundError:
        return []


def tree_mtime(tree_path: TreePath) -> int | None:
    for file_path in (tree_path.path, tree_path.legacy):
        try:
            return int(file_path.stat().st_mtime)
        except FileNotFoundError:
            continue
    return None


def has_inventory_tree(inv_paths: InventoryPaths, host_name: HostName) -> bool:
    tree_path = inv_paths.inventory_tree(host_name)
    return tree_path.path.exists() or tree_path.legacy.exists()


def has_status_data_tree(inv_paths: InventoryPaths, host_name: HostName) -> bool:
    tree_path = inv_paths.status_data_tree(host_name)
    return tree_path.path.exists() or tree_path.legacy.exists()


def _has_files(directory: Path) -> bool:
    try:
        return any(directory.iterdir())
    except FileNotFoundError:
        return False


def has_archive(inv_paths: InventoryPaths, host_name: HostName) -> bool:
    return _has_files(inv_paths.archive_host(host_name))


def has_history(inv_paths: InventoryPaths, host_name: HostName) -> bool:
    return has_archive(inv_paths, host_name) or _has_files(inv_paths.delta_cache_host(host_name))


def parse_archive_timestamp(file_path: Path) -> int:
    return int(file_path.with_suffix("").name)


def parse_delta_cache_timestamps(file_path: Path) -> tuple[int, int]:
    previous_name, current_name = file_path.with_suffix("").name.split("_")
    return -1 if previous_name == "None" else int(previous_name), int(current_name)
