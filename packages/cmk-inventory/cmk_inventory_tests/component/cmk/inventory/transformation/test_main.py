#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

import cmk.ccc.store
from cmk.inventory.transformation.__main__ import run
from cmk_inventory_tests.component._fixtures import raw_tree


@dataclass(frozen=True)
class FakeCollectHosts:
    host_names: Sequence[str]

    def __call__(self) -> Sequence[str]:
        return self.host_names


def _save_legacy_inventory_trees(omd_root: Path, host_names: Sequence[str]) -> None:
    for host_name in host_names:
        cmk.ccc.store.save_object_to_file(
            omd_root / f"var/check_mk/inventory/{host_name}", raw_tree("val")
        )


def test_run_transforms_the_trees_of_the_given_host(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    _save_legacy_inventory_trees(tmp_path, ["hostname"])

    run(
        ["cmk-transform-inventory-trees", "--host-name", "hostname"],
        omd_root=tmp_path,
        logger=null_logger,
        clock=lambda: 0.0,
        collect_host_names=FakeCollectHosts(["hostname"]),
    )

    assert (tmp_path / "var/check_mk/inventory/hostname.json").exists()


def test_run_applies_the_bundle_length(tmp_path: Path, null_logger: logging.Logger) -> None:
    _save_legacy_inventory_trees(tmp_path, ["host1", "host2", "host3"])

    run(
        ["cmk-transform-inventory-trees", "--bundle-length", "2"],
        omd_root=tmp_path,
        logger=null_logger,
        clock=lambda: 0.0,
        collect_host_names=FakeCollectHosts(["host1", "host2", "host3"]),
    )

    assert len(list((tmp_path / "var/check_mk/inventory").glob("*.json"))) == 2


def test_run_transforms_all_trees_of_the_known_hosts(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    _save_legacy_inventory_trees(tmp_path, ["host1", "host2", "host3"])

    run(
        ["cmk-transform-inventory-trees", "--all"],
        omd_root=tmp_path,
        logger=null_logger,
        clock=lambda: 0.0,
        collect_host_names=FakeCollectHosts(["host1", "host2", "host3"]),
    )

    assert len(list((tmp_path / "var/check_mk/inventory").glob("*.json"))) == 3


def test_run_only_shows_the_results(tmp_path: Path, null_logger: logging.Logger) -> None:
    _save_legacy_inventory_trees(tmp_path, ["hostname"])

    run(
        ["cmk-transform-inventory-trees", "--show-results"],
        omd_root=tmp_path,
        logger=null_logger,
        clock=lambda: 0.0,
        collect_host_names=FakeCollectHosts(["hostname"]),
    )

    assert (tmp_path / "var/check_mk/inventory/hostname").exists()


def test_run_exits_with_1_when_the_transformation_fails(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    (tmp_path / "var/check_mk/inventory_transformation_results.json").mkdir(parents=True)

    assert (
        run(
            ["cmk-transform-inventory-trees"],
            omd_root=tmp_path,
            logger=null_logger,
            clock=lambda: 0.0,
            collect_host_names=FakeCollectHosts(["hostname"]),
        )
        == 1
    )


def _fail_to_collect_hosts() -> Sequence[str]:
    raise subprocess.CalledProcessError(1, "check_mk")


def test_run_reports_a_failure_to_collect_the_host_names(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        run(
            ["cmk-transform-inventory-trees", "--all"],
            omd_root=tmp_path,
            logger=logging.getLogger("test"),
            clock=lambda: 0.0,
            collect_host_names=_fail_to_collect_hosts,
        )

    assert caplog.messages == [
        "Failed to collect the host names: Command 'check_mk' returned non-zero exit status 1."
    ]
