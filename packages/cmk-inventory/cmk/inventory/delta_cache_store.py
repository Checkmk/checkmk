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

from .paths import collect_files, HistoryDeltaPath, InventoryPaths, parse_delta_cache_timestamps
from .serialization import SDRawDeltaCacheEntry


class DeltaCacheStore:
    def __init__(self, omd_root: Path) -> None:
        self._inv_paths = InventoryPaths(omd_root)

    def collect(self, *, host_name: HostName) -> Sequence[Result[HistoryDeltaPath, Path]]:
        results: list[Result[HistoryDeltaPath, Path]] = []
        for file_path in collect_files(self._inv_paths.delta_cache_host(host_name)):
            try:
                previous_timestamp, current_timestamp = parse_delta_cache_timestamps(file_path)
            except ValueError:
                results.append(Error(file_path))
                continue
            results.append(
                OK(
                    HistoryDeltaPath(
                        file_path=file_path,
                        previous_timestamp=previous_timestamp,
                        current_timestamp=current_timestamp,
                    )
                )
            )
        return results

    def load(self, delta_path: HistoryDeltaPath) -> Result[SDRawDeltaCacheEntry, Path]:
        try:
            raw_entry: SDRawDeltaCacheEntry | None = (
                json.loads(store.load_text_from_file(delta_path.file_path))
                if delta_path.file_path.suffix == ".json"
                else store.load_object_from_file(delta_path.file_path, default=None, debug=False)
            )
        except MKGeneralException, ValueError:
            return Error(delta_path.file_path)
        return (
            OK(raw_entry)
            if isinstance(raw_entry, (list, tuple)) and len(raw_entry) == 4
            else Error(delta_path.file_path)
        )

    def save(
        self,
        *,
        host_name: HostName,
        previous_timestamp: int,
        current_timestamp: int,
        raw_entry: SDRawDeltaCacheEntry,
    ) -> None:
        delta_cache_tree = self._inv_paths.delta_cache_tree(
            host_name, previous_timestamp, current_timestamp
        )
        self._inv_paths.delta_cache_host(host_name).mkdir(parents=True, exist_ok=True)
        store.save_text_to_file(delta_cache_tree.path, json.dumps(raw_entry))
        delta_cache_tree.legacy.unlink(missing_ok=True)

    def exists(self, *, host_name: HostName, first_timestamp: int, second_timestamp: int) -> bool:
        delta_cache_tree = self._inv_paths.delta_cache_tree(
            host_name, first_timestamp, second_timestamp
        )
        return delta_cache_tree.path.exists() or delta_cache_tree.legacy.exists()

    def list_files(self, *, host_name: HostName) -> Sequence[Path]:
        return collect_files(self._inv_paths.delta_cache_host(host_name))

    def list_all_files(self) -> Sequence[Path]:
        return list(self._inv_paths.delta_cache_dir.glob("*/*"))

    def remove_file(self, file_path: Path) -> None:
        file_path.unlink(missing_ok=True)

    def remove_directory(self, directory: Path) -> None:
        with contextlib.suppress(OSError):
            directory.rmdir()
