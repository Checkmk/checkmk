#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import logging
import math
import os
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

import cmk.ccc.fileio
import cmk.ccc.store
from cmk.ccc.hostaddress import HostName
from cmk.inventory.paths import InventoryPaths, TreePath, TreePathGz
from cmk.inventory.serialization import normalize_raw_tree, parse_from_gzipped
from cmk.inventory.tree_files import save_raw_tree, save_raw_tree_gz

_KILO = 1000
_NUMBER_OF_BUNDLES = 50


class _DeltaCachePath(TreePath):
    pass


def _transform_tree_path(tree_path: TreePath, mtime: float) -> None:
    with cmk.ccc.fileio.locked(tree_path.path), cmk.ccc.fileio.locked(tree_path.legacy):
        if raw_tree := cmk.ccc.store.load_object_from_file(
            tree_path.legacy, default=None, debug=False
        ):
            save_raw_tree(tree_path, normalize_raw_tree(raw_tree))
            os.utime(tree_path.path, (mtime, mtime))
    tree_path.legacy.unlink(missing_ok=True)


def _transform_delta_cache_path(delta_cache_path: _DeltaCachePath, mtime: float) -> None:
    with (
        cmk.ccc.fileio.locked(delta_cache_path.path),
        cmk.ccc.fileio.locked(delta_cache_path.legacy),
    ):
        if raw_delta := cmk.ccc.store.load_object_from_file(
            delta_cache_path.legacy, default=None, debug=False
        ):
            cmk.ccc.store.save_text_to_file(delta_cache_path.path, json.dumps(raw_delta))
            os.utime(delta_cache_path.path, (mtime, mtime))
    delta_cache_path.legacy.unlink(missing_ok=True)


def _transform_tree_path_gz(tree_path_gz: TreePathGz, mtime: float) -> None:
    with cmk.ccc.fileio.locked(tree_path_gz.path), cmk.ccc.fileio.locked(tree_path_gz.legacy):
        if gzipped := cmk.ccc.store.load_bytes_from_file(
            tree_path_gz.legacy, default=b"", debug=False
        ):
            save_raw_tree_gz(tree_path_gz, parse_from_gzipped(gzipped))
            os.utime(tree_path_gz.path, (mtime, mtime))
    tree_path_gz.legacy.unlink(missing_ok=True)


def transform(tree_path: TreePath | TreePathGz | _DeltaCachePath, mtime: float) -> None:
    match tree_path:
        case _DeltaCachePath():
            _transform_delta_cache_path(tree_path, mtime)
        case TreePath():
            _transform_tree_path(tree_path, mtime)
        case TreePathGz():
            _transform_tree_path_gz(tree_path, mtime)


@dataclass(frozen=True)
class _HostTreePath:
    host_name: str
    tree_path: TreePath | TreePathGz | _DeltaCachePath
    stat: os.stat_result


_HIDDEN_FILE_PREFIX = "."
_JSON_SUFFIXES = (".json", ".json.gz")


def _collect_file_paths(directory: Path) -> Set[Path]:
    try:
        return frozenset(
            fp for fp in directory.iterdir() if not fp.name.startswith(_HIDDEN_FILE_PREFIX)
        )
    except FileNotFoundError, NotADirectoryError:
        return frozenset()


def _sort_legacy_file_paths(file_paths: Set[Path]) -> Sequence[Path]:
    return sorted(fp for fp in file_paths if not fp.name.endswith(_JSON_SUFFIXES))


def _compute_file_path_stat(file_path: Path) -> os.stat_result | None:
    try:
        return file_path.stat()
    except FileNotFoundError:
        return None


def _make_host_tree_path(
    raw_host_name: str,
    tree_path: TreePath | TreePathGz | _DeltaCachePath,
    file_paths: Set[Path],
) -> _HostTreePath | None:
    if tree_path.path in file_paths:
        return None
    if stat := _compute_file_path_stat(tree_path.legacy):
        return _HostTreePath(raw_host_name, tree_path, stat)
    return None


def _iter_current_tree_paths(
    inv_paths: InventoryPaths, host_name: HostName
) -> Iterator[TreePath | TreePathGz]:
    yield inv_paths.inventory_tree(host_name)
    yield inv_paths.inventory_tree_gz(host_name)
    yield inv_paths.status_data_tree(host_name)


def _map_legacy_file_paths_to_host_tree_paths(
    inv_paths: InventoryPaths, all_host_names: Set[str]
) -> Mapping[Path, tuple[str, TreePath | TreePathGz]]:
    return {
        tree_path.legacy: (raw_host_name, tree_path)
        for raw_host_name in all_host_names
        for tree_path in _iter_current_tree_paths(inv_paths, HostName(raw_host_name))
    }


def _iter_current_host_tree_paths_or_unknown_file_paths(
    inv_paths: InventoryPaths, all_host_names: Set[str]
) -> Iterator[_HostTreePath | Path]:
    host_tree_paths_by_legacy_file_path = _map_legacy_file_paths_to_host_tree_paths(
        inv_paths, all_host_names
    )
    file_paths = _collect_file_paths(inv_paths.inventory_dir) | _collect_file_paths(
        inv_paths.status_data_dir
    )
    for legacy_file_path in _sort_legacy_file_paths(file_paths):
        if (host_tree_path := host_tree_paths_by_legacy_file_path.get(legacy_file_path)) is None:
            yield legacy_file_path
        elif found := _make_host_tree_path(*host_tree_path, file_paths):
            yield found


def _iter_history_host_tree_paths_or_unknown_file_paths(
    directory: Path, tree_path_type: type[TreePath], all_host_names: Set[str]
) -> Iterator[_HostTreePath | Path]:
    for host_dir in sorted(_collect_file_paths(directory)):
        file_paths = _collect_file_paths(host_dir)
        for legacy_file_path in _sort_legacy_file_paths(file_paths):
            if host_dir.name not in all_host_names:
                yield legacy_file_path
            elif found := _make_host_tree_path(
                host_dir.name,
                tree_path_type.from_archive_or_delta_cache_file_path(legacy_file_path),
                file_paths,
            ):
                yield found


def _iter_host_tree_paths_or_unknown_file_paths(
    omd_root: Path, all_host_names: Sequence[str]
) -> Iterator[_HostTreePath | Path]:
    inv_paths = InventoryPaths(omd_root)
    host_names = frozenset(all_host_names)
    yield from _iter_current_host_tree_paths_or_unknown_file_paths(inv_paths, host_names)
    yield from _iter_history_host_tree_paths_or_unknown_file_paths(
        inv_paths.archive_dir, TreePath, host_names
    )
    yield from _iter_history_host_tree_paths_or_unknown_file_paths(
        inv_paths.delta_cache_dir, _DeltaCachePath, host_names
    )


def _collect_host_tree_paths_or_unknown_file_paths(
    omd_root: Path, all_host_names: Sequence[str]
) -> tuple[Sequence[_HostTreePath], Sequence[Path]]:
    host_tree_paths = []
    unknown_file_paths = []
    for host_tree_path_or_unknown_file_path in _iter_host_tree_paths_or_unknown_file_paths(
        omd_root, all_host_names
    ):
        match host_tree_path_or_unknown_file_path:
            case _HostTreePath():
                host_tree_paths.append(host_tree_path_or_unknown_file_path)
            case Path():
                unknown_file_paths.append(host_tree_path_or_unknown_file_path)
    return host_tree_paths, unknown_file_paths


def _collect_tree_file_paths(inv_paths: InventoryPaths) -> Set[Path]:
    return frozenset[Path]().union(
        _collect_file_paths(inv_paths.inventory_dir),
        _collect_file_paths(inv_paths.status_data_dir),
        *(
            _collect_file_paths(host_dir)
            for history_dir in (inv_paths.archive_dir, inv_paths.delta_cache_dir)
            for host_dir in _collect_file_paths(history_dir)
        ),
    )


class TransformationResult(TypedDict):
    host_name: str
    path: str
    duration: float
    size: int | float


class TransformationResultsStore:
    def __init__(self, omd_root: Path) -> None:
        self.file_path = omd_root / "var/check_mk/inventory_transformation_results.json"
        self.legacy_file_path = omd_root / "var/check_mk/inventory_transformation_results"

    def load_raw(self) -> object:
        if raw := cmk.ccc.store.load_text_from_file(self.file_path):
            return json.loads(raw)
        return cmk.ccc.store.load_object_from_file(self.legacy_file_path, default=[], debug=False)

    def load(self) -> Sequence[TransformationResult]:
        match self.load_raw():
            case list() as raw_results:
                return [
                    TransformationResult(
                        host_name=r["host_name"],
                        path=r["path"],
                        duration=r["duration"],
                        size=r["size"],
                    )
                    for r in raw_results
                ]
            case _:
                return []

    def save(self, transformation_results: Sequence[TransformationResult]) -> None:
        cmk.ccc.store.save_text_to_file(self.file_path, json.dumps(transformation_results))
        self.legacy_file_path.unlink(missing_ok=True)


def _render_duration(duration: int | float) -> str:
    return f"{duration:.6f} seconds"


def _render_size(size: int | float) -> str:
    if size > _KILO**3:
        return f"{size / _KILO**3:.2f} GB"
    if size > _KILO**2:
        return f"{size / _KILO**2:.2f} MB"
    if size > _KILO:
        return f"{size / _KILO:.2f} KB"
    return f"{size} B"


def _show_details(transformation_results: Sequence[TransformationResult]) -> None:
    for result in transformation_results:
        sys.stdout.write("------------------------------\n")
        sys.stdout.write(f"Host name: {result['host_name']}\n")
        sys.stdout.write(f"Path: {result['path']}\n")
        sys.stdout.write(f"Duration: {_render_duration(result['duration'])}\n")
        sys.stdout.write(f"Size: {_render_size(result['size'])}\n")


def _show_unknown_file_paths(unknown_file_paths: Sequence[Path]) -> None:
    sys.stdout.write("=== Legacy trees of removed hosts ===\n")
    sys.stdout.write(
        "These trees belong to no host and are not transformed. Ensure that they are not"
        " connected to any host; only then can they be deleted:\n"
    )
    for unknown_file_path in unknown_file_paths:
        sys.stdout.write(f"- {unknown_file_path}\n")


def _show_summary(
    tree_file_paths: Set[Path],
    host_tree_paths: Sequence[_HostTreePath],
    unknown_file_paths: Sequence[Path],
    transformation_results: Sequence[TransformationResult],
) -> None:
    json_file_count = sum(1 for fp in tree_file_paths if fp.name.endswith(_JSON_SUFFIXES))
    sys.stdout.write("=== Transformation summary ===\n")
    sys.stdout.write(f"Total #files: {len(tree_file_paths)}\n")
    sys.stdout.write(f"Total #JSON files: {json_file_count}\n")
    sys.stdout.write(f"Total #legacy files: {len(tree_file_paths) - json_file_count}\n")
    sys.stdout.write(f"Total #legacy files to be transformed: {len(host_tree_paths)}\n")
    sys.stdout.write(f"Total #legacy files of removed hosts: {len(unknown_file_paths)}\n")
    sys.stdout.write(f"Total #transformed files: {len(transformation_results)}\n")

    if transformation_results:
        overall_duration = sum(r["duration"] for r in transformation_results)
        sys.stdout.write(f"Total duration: {_render_duration(overall_duration)}\n")
        overall_size = sum(r["size"] for r in transformation_results)
        sys.stdout.write(
            f"Average size: {_render_size(overall_size / len(transformation_results))}\n"
        )
    else:
        sys.stdout.write("Total duration: -\n")


def _show_results(
    tree_file_paths: Set[Path],
    host_tree_paths: Sequence[_HostTreePath],
    unknown_file_paths: Sequence[Path],
    transformation_results: Sequence[TransformationResult],
    *,
    show_details: bool,
) -> None:
    if show_details:
        _show_details(transformation_results)
    if unknown_file_paths:
        _show_unknown_file_paths(unknown_file_paths)
    _show_summary(tree_file_paths, host_tree_paths, unknown_file_paths, transformation_results)


def _compute_bundle_size(bundle_length: int, pending_count: int, transformed_count: int) -> int:
    if bundle_length > 0:
        return bundle_length
    return math.ceil((pending_count + transformed_count) / _NUMBER_OF_BUNDLES)


def _transform_host_tree_path(
    host_tree_path: _HostTreePath, clock: Callable[[], float]
) -> TransformationResult:
    start = clock()
    transform(host_tree_path.tree_path, host_tree_path.stat.st_mtime)
    return TransformationResult(
        host_name=host_tree_path.host_name,
        path=str(host_tree_path.tree_path.legacy),
        duration=clock() - start,
        size=host_tree_path.stat.st_size,
    )


def _transform_bundle(
    logger: logging.Logger,
    host_tree_paths: Sequence[_HostTreePath],
    bundle_size: int,
    clock: Callable[[], float],
) -> tuple[Sequence[TransformationResult], int]:
    transformation_results: list[TransformationResult] = []
    failure_count = 0
    for host_tree_path in host_tree_paths:
        if len(transformation_results) >= bundle_size:
            break
        try:
            transformation_results.append(_transform_host_tree_path(host_tree_path, clock))
        except Exception:
            failure_count += 1
            logger.exception(
                "Failed to transform %(path)s", {"path": host_tree_path.tree_path.legacy}
            )
    return transformation_results, failure_count


def _collect_selected_host_tree_paths_or_unknown_file_paths(
    omd_root: Path, filter_host_names: Sequence[str], all_host_names: Sequence[str]
) -> tuple[Sequence[_HostTreePath], Sequence[Path]]:
    host_tree_paths, unknown_file_paths = _collect_host_tree_paths_or_unknown_file_paths(
        omd_root, all_host_names
    )
    if filter_host_names:
        host_tree_paths = [htp for htp in host_tree_paths if htp.host_name in filter_host_names]
    return host_tree_paths, unknown_file_paths


def count_legacy_trees(*, omd_root: Path, all_host_names: Sequence[str]) -> int:
    host_tree_paths, _unknown_file_paths = _collect_host_tree_paths_or_unknown_file_paths(
        omd_root, all_host_names
    )
    return len(host_tree_paths)


def show_transformation_results(
    *,
    omd_root: Path,
    all_host_names: Sequence[str],
    show_details: bool,
) -> int:
    host_tree_paths, unknown_file_paths = _collect_host_tree_paths_or_unknown_file_paths(
        omd_root, all_host_names
    )
    _show_results(
        _collect_tree_file_paths(InventoryPaths(omd_root)),
        host_tree_paths,
        unknown_file_paths,
        TransformationResultsStore(omd_root).load(),
        show_details=show_details,
    )
    return 0


def transform_inventory_trees(
    *,
    logger: logging.Logger,
    omd_root: Path,
    bundle_length: int,
    filter_host_names: Sequence[str],
    all_host_names: Sequence[str],
    clock: Callable[[], float],
) -> int:
    host_tree_paths, _unknown_file_paths = _collect_selected_host_tree_paths_or_unknown_file_paths(
        omd_root, filter_host_names, all_host_names
    )

    transformation_results_store = TransformationResultsStore(omd_root)
    transformation_results = transformation_results_store.load()

    bundle_size = (
        len(host_tree_paths)
        if filter_host_names
        else _compute_bundle_size(bundle_length, len(host_tree_paths), len(transformation_results))
    )
    new_transformation_results, failure_count = _transform_bundle(
        logger, host_tree_paths, bundle_size, clock
    )

    logger.info(
        "Transformed %(tree_count)s inventory trees",
        {"tree_count": len(new_transformation_results)},
    )
    transformation_results_store.save([*transformation_results, *new_transformation_results])

    return 1 if failure_count else 0
