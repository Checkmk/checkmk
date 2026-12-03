#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
import re
import subprocess
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from cmk.ccc.hostaddress import HostName

from .config import (
    InvCleanupParams,
    InvCleanupParamsChoice,
    InvCleanupParamsDefaultCombined,
    InvCleanupParamsOfHosts,
)
from .host_names import HostNamesCollector
from .paths import parse_archive_timestamp, parse_delta_cache_timestamps


def matches(*, regex_or_name: str, host_name: HostName) -> bool:
    if regex_or_name.startswith("~"):
        return re.match(regex_or_name[1:], host_name) is not None
    return host_name == regex_or_name


def _filter_regex_or_explicit(
    *, regex_or_explicit: Sequence[str], host_names: Sequence[HostName]
) -> Iterator[str]:
    for regex_or_name in regex_or_explicit:
        for host_name in host_names:
            if matches(regex_or_name=regex_or_name, host_name=host_name):
                yield regex_or_name


def filter_inventory_cleanup_parameters(
    *,
    cleanup_parameters: InvCleanupParams,
    host_names: Sequence[HostName],
) -> InvCleanupParams:
    return InvCleanupParams(
        for_hosts=[
            InvCleanupParamsOfHosts(
                regex_or_explicit=regex_or_explicit,
                parameters=p["parameters"],
            )
            for p in cleanup_parameters["for_hosts"]
            if (
                regex_or_explicit := list(
                    _filter_regex_or_explicit(
                        regex_or_explicit=p["regex_or_explicit"],
                        host_names=host_names,
                    )
                )
            )
        ],
        default=cleanup_parameters["default"],
        abandoned_file_age=cleanup_parameters["abandoned_file_age"],
    )


@dataclass(frozen=True, kw_only=True)
class _File:
    path: Path
    timestamp: int


@dataclass(frozen=True, kw_only=True)
class _ArchiveBundle:
    previous: Path
    current: Path
    delta_cache: _File | None
    timestamp: int


class _CleanupParams(Protocol):
    def file_is_too_old(self, now: int, timestamp: int, /) -> bool: ...

    def compute_removable_bundles(
        self, now: int, bundles: Sequence[_File | _ArchiveBundle], /
    ) -> Sequence[_File | _ArchiveBundle]: ...


@dataclass(frozen=True)
class _ParamsFileAge:
    file_age: int

    def file_is_too_old(self, now: int, timestamp: int) -> bool:
        return now - self.file_age >= timestamp

    def compute_removable_bundles(
        self, now: int, bundles: Sequence[_File | _ArchiveBundle]
    ) -> Sequence[_File | _ArchiveBundle]:
        return [b for b in bundles if self.file_is_too_old(now, b.timestamp)]


@dataclass(frozen=True)
class _ParamsNumberHistoryEntries:
    number_of_history_entries: int

    def file_is_too_old(self, _now: int, _timestamp: int) -> bool:
        return False

    def compute_removable_bundles(
        self,
        _now: int,
        bundles: Sequence[_File | _ArchiveBundle],
    ) -> Sequence[_File | _ArchiveBundle]:
        return sorted(bundles, key=lambda b: b.timestamp, reverse=True)[
            self.number_of_history_entries :
        ]


@dataclass(frozen=True, kw_only=True)
class _ParamFileAgeNumberHistoryEntries:
    strategy: Literal["and", "or"]
    param_file_age: _ParamsFileAge
    param_number_of_history_entries: _ParamsNumberHistoryEntries

    def file_is_too_old(self, now: int, timestamp: int) -> bool:
        return self.param_file_age.file_is_too_old(now, timestamp)

    def compute_removable_bundles(
        self, now: int, bundles: Sequence[_File | _ArchiveBundle]
    ) -> Sequence[_File | _ArchiveBundle]:
        too_old_bundles = self.param_file_age.compute_removable_bundles(now, bundles)
        cut_off_bundles = self.param_number_of_history_entries.compute_removable_bundles(
            now, bundles
        )
        match self.strategy:
            case "and":
                return list(set(too_old_bundles).intersection(cut_off_bundles))
            case "or":
                return list(set(too_old_bundles).union(cut_off_bundles))


def _compute_params(
    params: InvCleanupParamsChoice,
) -> _CleanupParams:
    match params[0]:
        case "file_age":
            return _ParamsFileAge(params[1])
        case "number_of_history_entries":
            return _ParamsNumberHistoryEntries(params[1])
        case "combined":
            combined_params = params[1]
            return _ParamFileAgeNumberHistoryEntries(
                strategy=combined_params["strategy"],
                param_file_age=_ParamsFileAge(combined_params["file_age"]),
                param_number_of_history_entries=_ParamsNumberHistoryEntries(
                    combined_params["number_of_history_entries"]
                ),
            )


def _compute_host_params(
    hosts_params: Sequence[InvCleanupParamsOfHosts],
    default_params: InvCleanupParamsDefaultCombined | None,
    host_name: HostName,
) -> _CleanupParams | None:
    for host_params in hosts_params:
        for regex_or_name in host_params["regex_or_explicit"]:
            if matches(regex_or_name=regex_or_name, host_name=host_name):
                return _compute_params(host_params["parameters"])
    return (
        None
        if default_params is None
        else _ParamFileAgeNumberHistoryEntries(
            strategy=default_params["strategy"],
            param_file_age=_ParamsFileAge(default_params["file_age"]),
            param_number_of_history_entries=_ParamsNumberHistoryEntries(
                default_params["number_of_history_entries"]
            ),
        )
    )


class _TreeStoreProtocol(Protocol):
    def inventory_tree_mtime(self, *, host_name: HostName) -> int | None: ...

    def host_files(self, *, host_name: HostName) -> Sequence[Path]: ...

    def list_all_files(self) -> Sequence[Path]: ...

    def file_timestamp(self, file_path: Path) -> int | None: ...

    def remove_file(self, file_path: Path) -> None: ...


class _ArchiveStoreProtocol(Protocol):
    def list_files(self, *, host_name: HostName) -> Sequence[Path]: ...

    def list_all_files(self) -> Sequence[Path]: ...

    def remove_file(self, file_path: Path) -> None: ...

    def remove_directory(self, directory: Path) -> None: ...


class _DeltaCacheStoreProtocol(Protocol):
    def list_files(self, *, host_name: HostName) -> Sequence[Path]: ...

    def list_all_files(self) -> Sequence[Path]: ...

    def remove_file(self, file_path: Path) -> None: ...

    def remove_directory(self, directory: Path) -> None: ...


@dataclass(frozen=True, kw_only=True)
class _FilePathsOfHost:
    inventory_tree_timestamp: int | None
    tree_file_paths: Sequence[Path]
    archive_file_paths: Sequence[Path]
    delta_cache_file_paths: Sequence[Path]


def _compute_timestamp_from_archive_file_name(file_path: Path) -> int | None:
    try:
        return parse_archive_timestamp(file_path)
    except ValueError:
        return None


def _compute_timestamps_from_delta_cache_file_name(file_path: Path) -> tuple[int, int] | None:
    try:
        return parse_delta_cache_timestamps(file_path)
    except ValueError:
        return None


@dataclass(frozen=True, kw_only=True)
class _AbandonedFilesOfHost:
    host_name: str
    archive_folders_and_files: Mapping[Path, Sequence[_File]]
    delta_cache_folders_and_files: Mapping[Path, Sequence[_File]]
    files: Sequence[_File]

    def compute_youngest_timestamp(self) -> int | None:
        timestamps: set[int] = {f.timestamp for f in self.files}
        for folders_and_files in (
            self.archive_folders_and_files,
            self.delta_cache_folders_and_files,
        ):
            timestamps.update(f.timestamp for fs in folders_and_files.values() for f in fs)
        return max(timestamps) if timestamps else None


@dataclass(frozen=True, kw_only=True)
class _ClassifiedFilePaths:
    by_host: Mapping[HostName, _FilePathsOfHost]
    abandoned_host_files: Sequence[_AbandonedFilesOfHost]
    abandoned_files: Sequence[_File]


def _collect_file_paths_by_host(
    tree_store: _TreeStoreProtocol,
    archive_store: _ArchiveStoreProtocol,
    delta_cache_store: _DeltaCacheStoreProtocol,
    host_names: Sequence[HostName],
) -> Mapping[HostName, _FilePathsOfHost]:
    return {
        h: _FilePathsOfHost(
            inventory_tree_timestamp=tree_store.inventory_tree_mtime(host_name=h),
            tree_file_paths=tree_store.host_files(host_name=h),
            archive_file_paths=archive_store.list_files(host_name=h),
            delta_cache_file_paths=delta_cache_store.list_files(host_name=h),
        )
        for h in host_names
    }


def _collect_abandoned_archive_files_by_host(
    archive_store: _ArchiveStoreProtocol, file_paths_by_host: Mapping[HostName, _FilePathsOfHost]
) -> Mapping[str, Mapping[Path, Sequence[_File]]]:
    abandoned_folders_and_files_by_host: dict[str, dict[Path, list[_File]]] = {}
    for file_path in set(archive_store.list_all_files()).difference(
        fp for fps in file_paths_by_host.values() for fp in fps.archive_file_paths
    ):
        if (timestamp := _compute_timestamp_from_archive_file_name(file_path)) is not None:
            abandoned_folders_and_files_by_host.setdefault(file_path.parent.name, {}).setdefault(
                file_path.parent, []
            ).append(_File(path=file_path, timestamp=timestamp))
    return abandoned_folders_and_files_by_host


def _collect_abandoned_delta_cache_files_by_host(
    delta_cache_store: _DeltaCacheStoreProtocol,
    file_paths_by_host: Mapping[HostName, _FilePathsOfHost],
) -> Mapping[str, Mapping[Path, Sequence[_File]]]:
    abandoned_folders_and_files_by_host: dict[str, dict[Path, list[_File]]] = {}
    for file_path in set(delta_cache_store.list_all_files()).difference(
        fp for fps in file_paths_by_host.values() for fp in fps.delta_cache_file_paths
    ):
        if (timestamps := _compute_timestamps_from_delta_cache_file_name(file_path)) is not None:
            abandoned_folders_and_files_by_host.setdefault(file_path.parent.name, {}).setdefault(
                file_path.parent, []
            ).append(_File(path=file_path, timestamp=timestamps[-1]))
    return abandoned_folders_and_files_by_host


def _collect_abandoned_tree_files_by_host(
    tree_store: _TreeStoreProtocol, raw_host_names: Iterable[str]
) -> Mapping[str, Sequence[_File]]:
    abandoned_tree_files_by_host: dict[str, list[_File]] = {}
    for raw_host_name in raw_host_names:
        for file_path in tree_store.host_files(host_name=HostName(raw_host_name)):
            if (timestamp := tree_store.file_timestamp(file_path)) is not None:
                abandoned_tree_files_by_host.setdefault(raw_host_name, []).append(
                    _File(path=file_path, timestamp=timestamp)
                )
    return abandoned_tree_files_by_host


def _collect_remaining_abandoned_files(
    tree_store: _TreeStoreProtocol,
    file_paths_by_host: Mapping[HostName, _FilePathsOfHost],
    abandoned_tree_files_by_host: Mapping[str, Sequence[_File]],
) -> Sequence[_File]:
    return [
        _File(path=file_path, timestamp=timestamp)
        for file_path in (
            set(tree_store.list_all_files())
            .difference(fp for fps in file_paths_by_host.values() for fp in fps.tree_file_paths)
            .difference(f.path for fs in abandoned_tree_files_by_host.values() for f in fs)
        )
        if (timestamp := tree_store.file_timestamp(file_path)) is not None
    ]


def _compute_classified_file_paths(
    tree_store: _TreeStoreProtocol,
    archive_store: _ArchiveStoreProtocol,
    delta_cache_store: _DeltaCacheStoreProtocol,
    host_names: Sequence[HostName],
) -> _ClassifiedFilePaths:
    if not host_names:
        return _ClassifiedFilePaths(by_host={}, abandoned_files=[], abandoned_host_files=[])

    file_paths_by_host = _collect_file_paths_by_host(
        tree_store, archive_store, delta_cache_store, host_names
    )
    abandoned_archive_files_by_host = _collect_abandoned_archive_files_by_host(
        archive_store, file_paths_by_host
    )
    abandoned_delta_cache_files_by_host = _collect_abandoned_delta_cache_files_by_host(
        delta_cache_store, file_paths_by_host
    )
    abandoned_host_names = [
        *abandoned_archive_files_by_host,
        *(
            h
            for h in abandoned_delta_cache_files_by_host
            if h not in abandoned_archive_files_by_host
        ),
    ]
    abandoned_tree_files_by_host = _collect_abandoned_tree_files_by_host(
        tree_store, abandoned_host_names
    )
    return _ClassifiedFilePaths(
        by_host=file_paths_by_host,
        abandoned_host_files=[
            _AbandonedFilesOfHost(
                host_name=host_name,
                files=abandoned_tree_files_by_host.get(host_name, []),
                archive_folders_and_files=abandoned_archive_files_by_host.get(host_name, {}),
                delta_cache_folders_and_files=abandoned_delta_cache_files_by_host.get(
                    host_name, {}
                ),
            )
            for host_name in abandoned_host_names
        ],
        abandoned_files=_collect_remaining_abandoned_files(
            tree_store, file_paths_by_host, abandoned_tree_files_by_host
        ),
    )


@dataclass(frozen=True, kw_only=True)
class _ClassifiedHistoryFiles:
    delta_cache_from_inventory_tree: Path | None
    bundles: Sequence[_File | _ArchiveBundle]
    single_archive_files: Sequence[_File]


def _compute_classified_history_files(
    *,
    inventory_tree_timestamp: int | None,
    archive_file_paths: Sequence[Path],
    delta_cache_file_paths: Sequence[Path],
) -> _ClassifiedHistoryFiles:
    archive_file_paths_by_ts = {
        ts: fp
        for fp in archive_file_paths
        if (ts := _compute_timestamp_from_archive_file_name(fp)) is not None
    }

    delta_cache_from_inventory_tree: Path | None = None
    delta_cache_files_by_ts = {}
    for file_path in delta_cache_file_paths:
        if (
            delta_cache_timestamps := _compute_timestamps_from_delta_cache_file_name(file_path)
        ) is None:
            continue

        previous_timestamp, current_timestamp = delta_cache_timestamps
        if current_timestamp == inventory_tree_timestamp:
            delta_cache_from_inventory_tree = file_path
        else:
            delta_cache_files_by_ts[(previous_timestamp, current_timestamp)] = _File(
                path=file_path, timestamp=current_timestamp
            )

    sorted_archive_ts = sorted(archive_file_paths_by_ts)
    bundles: dict[tuple[int, int], _File | _ArchiveBundle] = {
        (previous_timestamp, current_timestamp): _ArchiveBundle(
            previous=archive_file_paths_by_ts[previous_timestamp],
            current=archive_file_paths_by_ts[current_timestamp],
            delta_cache=delta_cache_files_by_ts.pop((previous_timestamp, current_timestamp), None),
            timestamp=current_timestamp,
        )
        for previous_timestamp, current_timestamp in zip(sorted_archive_ts, sorted_archive_ts[1:])
    }
    bundles.update({k: f for k, f in delta_cache_files_by_ts.items() if k not in bundles})

    handled_ts = {ts for p_ts, c_ts in bundles for ts in (p_ts, c_ts)}
    return _ClassifiedHistoryFiles(
        delta_cache_from_inventory_tree=delta_cache_from_inventory_tree,
        bundles=list(bundles.values()),
        single_archive_files=[
            _File(path=fp, timestamp=ts)
            for ts, fp in archive_file_paths_by_ts.items()
            if ts not in handled_ts
        ],
    )


class InventoryCleanup:
    def __init__(
        self,
        *,
        tree_store: _TreeStoreProtocol,
        archive_store: _ArchiveStoreProtocol,
        delta_cache_store: _DeltaCacheStoreProtocol,
    ) -> None:
        self._tree_store = tree_store
        self._archive_store = archive_store
        self._delta_cache_store = delta_cache_store

    def _cleanup_bundle(self, bundle: _File | _ArchiveBundle, logger: logging.Logger) -> None:
        match bundle:
            case _File():
                logger.warning("Remove single delta cache file %(path)r", {"path": bundle.path})
                self._delta_cache_store.remove_file(bundle.path)
            case _ArchiveBundle():
                logger.warning("Remove archive file %(path)r", {"path": bundle.previous})
                self._archive_store.remove_file(bundle.previous)
                if bundle.delta_cache is not None:
                    logger.warning(
                        "Remove delta cache file of bundle %(path)r",
                        {"path": bundle.delta_cache.path},
                    )
                    self._delta_cache_store.remove_file(bundle.delta_cache.path)

    def _cleanup_abandoned_files_of_host(
        self, abandoned_files_of_host: _AbandonedFilesOfHost, logger: logging.Logger
    ) -> None:
        for folder, files in abandoned_files_of_host.archive_folders_and_files.items():
            for file in files:
                logger.warning("Remove abandoned host file %(path)r", {"path": file.path})
                self._archive_store.remove_file(file.path)
            self._archive_store.remove_directory(folder)

        for folder, files in abandoned_files_of_host.delta_cache_folders_and_files.items():
            for file in files:
                logger.warning("Remove abandoned host file %(path)r", {"path": file.path})
                self._delta_cache_store.remove_file(file.path)
            self._delta_cache_store.remove_directory(folder)

        for file in abandoned_files_of_host.files:
            logger.warning("Remove abandoned host file %(path)r", {"path": file.path})
            self._tree_store.remove_file(file.path)

    def run(
        self,
        cleanup_parameters: InvCleanupParams,
        *,
        collect_host_names: HostNamesCollector,
        now: int,
        logger: logging.Logger,
    ) -> None:
        try:
            host_names = [HostName(h) for h in collect_host_names()]
        except subprocess.CalledProcessError as e:
            logger.warning("Skip the cleanup, the host names are unknown: %(error)s", {"error": e})
            return

        hosts_params = cleanup_parameters["for_hosts"]
        default_params = cleanup_parameters["default"]
        abandoned_params = _ParamsFileAge(cleanup_parameters["abandoned_file_age"])

        classified_file_paths = _compute_classified_file_paths(
            self._tree_store, self._archive_store, self._delta_cache_store, host_names
        )

        for host_name, file_paths in classified_file_paths.by_host.items():
            if (params := _compute_host_params(hosts_params, default_params, host_name)) is None:
                continue

            classified_history_files = _compute_classified_history_files(
                inventory_tree_timestamp=file_paths.inventory_tree_timestamp,
                archive_file_paths=file_paths.archive_file_paths,
                delta_cache_file_paths=file_paths.delta_cache_file_paths,
            )

            if classified_history_files.delta_cache_from_inventory_tree is not None:
                self._delta_cache_store.remove_file(
                    classified_history_files.delta_cache_from_inventory_tree
                )

            for bundle in params.compute_removable_bundles(now, classified_history_files.bundles):
                self._cleanup_bundle(bundle, logger)

            for archive_file in classified_history_files.single_archive_files:
                if params.file_is_too_old(now, archive_file.timestamp):
                    logger.warning(
                        "Remove too old archive file %(path)r", {"path": archive_file.path}
                    )
                    self._archive_store.remove_file(archive_file.path)

        for abandoned_files_of_host in classified_file_paths.abandoned_host_files:
            if (
                timestamp := abandoned_files_of_host.compute_youngest_timestamp()
            ) is not None and abandoned_params.file_is_too_old(now, timestamp):
                self._cleanup_abandoned_files_of_host(abandoned_files_of_host, logger)

        for file in classified_file_paths.abandoned_files:
            if abandoned_params.file_is_too_old(now, file.timestamp):
                logger.warning("Remove abandoned file %(path)r", {"path": file.path})
                self._tree_store.remove_file(file.path)
