#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from cmk.ccc.hostaddress import HostName
from cmk.inventory.cleanup import (
    filter_inventory_cleanup_parameters,
    InventoryCleanup,
    matches,
)
from cmk.inventory.config import (
    InvCleanupParams,
    InvCleanupParamsChoice,
    InvCleanupParamsCombined,
    InvCleanupParamsDefaultCombined,
    InvCleanupParamsOfHosts,
)
from cmk.inventory.host_names import HostNamesCollector


def test_matches_the_host_name() -> None:
    assert matches(regex_or_name="hostname", host_name=HostName("hostname"))


def test_does_not_match_another_host_name() -> None:
    assert not matches(regex_or_name="hostname", host_name=HostName("other-hostname"))


def test_matches_a_regex() -> None:
    assert matches(regex_or_name="~host.*", host_name=HostName("hostname"))


def test_matches_a_regex_that_covers_the_beginning() -> None:
    assert matches(regex_or_name="~host", host_name=HostName("hostname"))


def test_does_not_match_a_regex_that_covers_the_end() -> None:
    assert not matches(regex_or_name="~name", host_name=HostName("hostname"))


def _cleanup_parameters(*regexes_or_explicits: Sequence[str]) -> InvCleanupParams:
    return InvCleanupParams(
        for_hosts=[
            InvCleanupParamsOfHosts(
                regex_or_explicit=regex_or_explicit,
                parameters=(
                    "combined",
                    InvCleanupParamsCombined(
                        strategy="and", file_age=1, number_of_history_entries=2
                    ),
                ),
            )
            for regex_or_explicit in regexes_or_explicits
        ],
        default=InvCleanupParamsDefaultCombined(
            strategy="and", file_age=123, number_of_history_entries=456
        ),
        abandoned_file_age=100,
    )


@pytest.mark.parametrize(
    "cleanup_parameters, host_names, expected",
    [
        pytest.param(_cleanup_parameters(), [], _cleanup_parameters(), id="no-hosts-at-all"),
        pytest.param(
            _cleanup_parameters(["hostname"]), [], _cleanup_parameters(), id="no-hosts-of-site"
        ),
        pytest.param(
            _cleanup_parameters(),
            [HostName("hostname")],
            _cleanup_parameters(),
            id="no-parameters-of-hosts",
        ),
        pytest.param(
            _cleanup_parameters(["hostname1"]),
            [HostName("hostname2")],
            _cleanup_parameters(),
            id="no-match",
        ),
        pytest.param(
            _cleanup_parameters(["hostname"]),
            [HostName("hostname")],
            _cleanup_parameters(["hostname"]),
            id="match",
        ),
        pytest.param(
            _cleanup_parameters(["~h", "~g", "hostname"]),
            [HostName("hostname")],
            _cleanup_parameters(["~h", "hostname"]),
            id="regex-match",
        ),
        pytest.param(
            _cleanup_parameters(["~g"]),
            [HostName("hostname")],
            _cleanup_parameters(),
            id="no-regex-match",
        ),
    ],
)
def test_filter_inventory_cleanup_parameters_keeps_the_matching_hosts(
    cleanup_parameters: InvCleanupParams,
    host_names: Sequence[HostName],
    expected: InvCleanupParams,
) -> None:
    assert (
        filter_inventory_cleanup_parameters(
            cleanup_parameters=cleanup_parameters,
            host_names=host_names,
        )
        == expected
    )


class FakeTreeStore:
    def inventory_tree_mtime(
        self,
        *,
        host_name: HostName,  # noqa: ARG002 - keyword of the protocol
    ) -> int | None:
        return None

    def host_files(
        self,
        *,
        host_name: HostName,  # noqa: ARG002 - keyword of the protocol
    ) -> Sequence[Path]:
        return []

    def list_all_files(self) -> Sequence[Path]:
        return []

    def file_timestamp(self, file_path: Path) -> int | None:
        raise AssertionError(file_path)

    def remove_file(self, file_path: Path) -> None:
        raise AssertionError(file_path)


class FakeArchiveStore:
    def __init__(self, files_by_host: dict[str, Sequence[Path]]) -> None:
        self._files_by_host = files_by_host
        self.removed: list[Path] = []

    def list_files(self, *, host_name: HostName) -> Sequence[Path]:
        return self._files_by_host.get(host_name, [])

    def list_all_files(self) -> Sequence[Path]:
        return [*files for files in self._files_by_host.values()]

    def remove_file(self, file_path: Path) -> None:
        self.removed.append(file_path)

    def remove_directory(self, directory: Path) -> None:
        self.removed.append(directory)


class FakeDeltaCacheStore:
    def list_files(
        self,
        *,
        host_name: HostName,  # noqa: ARG002 - keyword of the protocol
    ) -> Sequence[Path]:
        return []

    def list_all_files(self) -> Sequence[Path]:
        return []

    def remove_file(self, file_path: Path) -> None:
        raise AssertionError(file_path)

    def remove_directory(self, directory: Path) -> None:
        raise AssertionError(directory)


def _collect_the_host() -> Sequence[str]:
    return ["host"]


def _fail_to_collect_host_names() -> Sequence[str]:
    raise subprocess.CalledProcessError(1, "check_mk")


def _run_cleanup(
    archive_store: FakeArchiveStore,
    parameters: InvCleanupParamsChoice,
    collect_host_names: HostNamesCollector = _collect_the_host,
    *,
    logger: logging.Logger,
) -> Sequence[Path]:
    InventoryCleanup(
        tree_store=FakeTreeStore(),
        archive_store=archive_store,
        delta_cache_store=FakeDeltaCacheStore(),
    ).run(
        InvCleanupParams(
            for_hosts=[InvCleanupParamsOfHosts(regex_or_explicit=["host"], parameters=parameters)],
            default=None,
            abandoned_file_age=1,
        ),
        collect_host_names=collect_host_names,
        now=101,
        logger=logger,
    )
    return archive_store.removed


def test_run_removes_the_previous_archive_file_of_a_too_old_bundle(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    archive_dir = tmp_path / "inventory_archive/host"
    assert _run_cleanup(
        FakeArchiveStore({"host": [archive_dir / "1.json", archive_dir / "2.json"]}),
        ("file_age", 10),
        logger=null_logger,
    ) == [archive_dir / "1.json"]


def test_run_removes_the_archive_of_an_abandoned_host(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    archive_dir = tmp_path / "inventory_archive/gone"
    assert _run_cleanup(
        FakeArchiveStore({"gone": [archive_dir / "5.json"]}), ("file_age", 10), logger=null_logger
    ) == [
        archive_dir / "5.json",
        archive_dir,
    ]


def test_run_removes_nothing_if_the_host_names_cannot_be_collected(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    archive_dir = tmp_path / "inventory_archive/gone"
    assert not _run_cleanup(
        FakeArchiveStore({"gone": [archive_dir / "5.json"]}),
        ("file_age", 10),
        _fail_to_collect_host_names,
        logger=null_logger,
    )
