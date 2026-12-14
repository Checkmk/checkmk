#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

import cmk.ccc.store
from cmk.ccc.hostaddress import HostName
from cmk.inventory.archive_store import ArchiveStore
from cmk.inventory.delta_cache_store import DeltaCacheStore
from cmk.inventory.history_store import HistoryStore
from cmk.inventory.serialization import SDRawTree
from cmk.inventory.transformation.tree_files import (
    count_legacy_trees,
    show_transformation_results,
    transform_inventory_trees,
    TransformationResult,
    TransformationResultsStore,
)
from cmk.inventory.tree_store import TreeStore
from cmk.inventory.trees import RetentionInterval, SDKey, SDRowIdent
from cmk_inventory_tests.component._fixtures import (
    file_names,
    gzipped_repr,
    raw_tree,
)


class FakeClock:
    def __init__(self, *times: float) -> None:
        self._times = list(times)

    def __call__(self) -> float:
        return self._times.pop(0) if len(self._times) > 1 else self._times[0]


def test_transform_replaces_the_legacy_inventory_trees(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    tree = raw_tree("val")
    gzipped = gzipped_repr(tree)
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", tree)
    cmk.ccc.store.save_bytes_to_file(tmp_path / "var/check_mk/inventory/hostname.gz", gzipped)

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert file_names(tmp_path / "var/check_mk/inventory") == ["hostname.json", "hostname.json.gz"]


def test_transform_replaces_the_legacy_status_data_tree(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    tree = raw_tree("val")
    cmk.ccc.store.save_object_to_file(tmp_path / "tmp/check_mk/status_data/hostname", tree)

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert file_names(tmp_path / "tmp/check_mk/status_data") == ["hostname.json"]


def test_transform_replaces_the_legacy_archive_tree(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    tree = raw_tree("val")
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_archive/hostname/123", tree
    )

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert file_names(tmp_path / "var/check_mk/inventory_archive/hostname") == ["123.json"]


def test_transform_replaces_the_legacy_delta_cache_tree(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    tree = raw_tree("val")
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_delta_cache/hostname/123_456", tree
    )

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert file_names(tmp_path / "var/check_mk/inventory_delta_cache/hostname") == ["123_456.json"]


def _transform_all_trees_of_hostname(omd_root: Path, *, logger: logging.Logger) -> None:
    transform_inventory_trees(
        logger=logger,
        omd_root=omd_root,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )


def test_transform_archive_tree_keeps_the_table_retentions(
    tmp_path: Path,
    null_logger: logging.Logger,
    tree_with_table_retentions: SDRawTree,
    table_retentions: Mapping[SDRowIdent, Mapping[SDKey, RetentionInterval]],
) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_archive/hostname/123", tree_with_table_retentions
    )
    _transform_all_trees_of_hostname(tmp_path, logger=null_logger)
    assert (
        TreeStore(tmp_path)
        .load_previous_inventory_tree(host_name=HostName("hostname"))
        .table.retentions
        == table_retentions
    )


def test_transform_delta_cache_tree_keeps_the_delta(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_delta_cache/hostname/123_456",
        (1, 0, 0, {"Attributes": {"Pairs": {"key": (None, "val")}}, "Table": {}, "Nodes": {}}),
    )
    _transform_all_trees_of_hostname(tmp_path, logger=null_logger)
    assert [
        (e.new, e.changed, e.removed)
        for e in HistoryStore(
            tmp_path,
            archive_store=ArchiveStore(tmp_path),
            delta_cache_store=DeltaCacheStore(tmp_path),
            tree_store=TreeStore(tmp_path),
        )
        .load(HostName("hostname"), delta_tree_filters=None)
        .entries
    ] == [(1, 0, 0)]


def test_transformation_results_store_is_empty_without_a_file(tmp_path: Path) -> None:
    assert not TransformationResultsStore(tmp_path).load()


def test_transformation_results_store_reads_back_what_it_saved(tmp_path: Path) -> None:
    results = [TransformationResult(host_name="hostname", path="a/path", duration=1.5, size=23)]
    store = TransformationResultsStore(tmp_path)
    store.save(results)
    assert list(store.load()) == results


def test_transformation_results_store_reads_the_legacy_file(tmp_path: Path) -> None:
    results = [TransformationResult(host_name="hostname", path="a/path", duration=1.5, size=23)]
    store = TransformationResultsStore(tmp_path)
    cmk.ccc.store.save_object_to_file(store.legacy_file_path, results)
    assert list(store.load()) == results


def test_transformation_results_store_removes_the_legacy_file_on_save(tmp_path: Path) -> None:
    store = TransformationResultsStore(tmp_path)
    cmk.ccc.store.save_object_to_file(store.legacy_file_path, [])
    store.save([])
    assert not store.legacy_file_path.exists()


def test_show_transformation_results_leaves_the_legacy_tree(tmp_path: Path) -> None:
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", raw_tree("val"))

    show_transformation_results(
        omd_root=tmp_path,
        all_host_names=["hostname"],
        show_details=False,
    )

    assert (tmp_path / "var/check_mk/inventory/hostname").exists()


def _save_legacy_inventory_trees(omd_root: Path, host_names: Sequence[str]) -> None:
    for host_name in host_names:
        cmk.ccc.store.save_object_to_file(
            omd_root / f"var/check_mk/inventory/{host_name}", raw_tree("val")
        )


def test_the_bundle_length_limits_the_transformed_trees(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    _save_legacy_inventory_trees(tmp_path, ["host1", "host2", "host3"])

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=2,
        filter_host_names=[],
        all_host_names=["host1", "host2", "host3"],
        clock=FakeClock(0.0),
    )

    assert len(list((tmp_path / "var/check_mk/inventory").glob("*.json"))) == 2


def test_without_a_bundle_length_at_least_one_tree_is_transformed(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    _save_legacy_inventory_trees(tmp_path, ["host1", "host2"])

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=[],
        all_host_names=["host1", "host2"],
        clock=FakeClock(0.0),
    )

    assert len(list((tmp_path / "var/check_mk/inventory").glob("*.json"))) == 1


def test_transform_leaves_the_legacy_trees_of_removed_hosts(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    _save_legacy_inventory_trees(tmp_path, ["hostname", "removed"])

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=2,
        filter_host_names=[],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert file_names(tmp_path / "var/check_mk/inventory") == ["hostname.json", "removed"]


def test_a_tree_failing_to_transform_leaves_its_slot_to_the_next_tree(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory/broken",
        {"not", "a", "tree"},
    )
    _save_legacy_inventory_trees(tmp_path, ["hostname"])

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=1,
        filter_host_names=[],
        all_host_names=["broken", "hostname"],
        clock=FakeClock(0.0),
    )

    assert (tmp_path / "var/check_mk/inventory/hostname.json").exists()


def test_a_tree_failing_to_transform_fails_the_run(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory/broken",
        {"not", "a", "tree"},
    )
    _save_legacy_inventory_trees(tmp_path, ["hostname"])

    assert (
        transform_inventory_trees(
            logger=null_logger,
            omd_root=tmp_path,
            bundle_length=0,
            filter_host_names=[],
            all_host_names=["broken", "hostname"],
            clock=FakeClock(0.0),
        )
        == 1
    )


def test_a_transformed_tree_is_not_overwritten_by_its_legacy_tree(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", raw_tree("old"))
    cmk.ccc.store.save_text_to_file(
        tmp_path / "var/check_mk/inventory/hostname.json", json.dumps(raw_tree("new"))
    )

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert json.loads((tmp_path / "var/check_mk/inventory/hostname.json").read_text()) == raw_tree(
        "new"
    )


def test_a_stray_file_in_the_archive_directory_is_skipped(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    (tmp_path / "var/check_mk/inventory_archive").mkdir(parents=True)
    (tmp_path / "var/check_mk/inventory_archive/stray-file").touch()
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_archive/hostname/123", raw_tree("val")
    )

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert (tmp_path / "var/check_mk/inventory_archive/hostname/123.json").exists()


@pytest.mark.parametrize(
    "size, rendered_size",
    [
        pytest.param(500, "500 B", id="bytes"),
        pytest.param(1_500, "1.50 KB", id="kilobytes"),
        pytest.param(1_500_000, "1.50 MB", id="megabytes"),
        pytest.param(1_500_000_000, "1.50 GB", id="gigabytes"),
    ],
)
def test_show_transformation_results_renders_the_size(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], size: int, rendered_size: str
) -> None:
    TransformationResultsStore(tmp_path).save(
        [TransformationResult(host_name="hostname", path="a/path", duration=1.5, size=size)]
    )

    show_transformation_results(omd_root=tmp_path, all_host_names=[], show_details=True)

    assert f"Size: {rendered_size}\n" in capsys.readouterr().out


def test_show_transformation_results_renders_the_total_duration_without_float_noise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    TransformationResultsStore(tmp_path).save(
        [
            TransformationResult(host_name="host1", path="a/path", duration=0.1, size=23),
            TransformationResult(host_name="host2", path="b/path", duration=0.2, size=23),
        ]
    )

    show_transformation_results(omd_root=tmp_path, all_host_names=[], show_details=False)

    assert "Total duration: 0.300000 seconds\n" in capsys.readouterr().out


def test_show_transformation_results_renders_no_duration_without_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    show_transformation_results(omd_root=tmp_path, all_host_names=[], show_details=False)

    assert "Total duration: -\n" in capsys.readouterr().out


def test_transform_records_the_precise_duration(
    tmp_path: Path, null_logger: logging.Logger
) -> None:
    _save_legacy_inventory_trees(tmp_path, ["hostname"])

    transform_inventory_trees(
        logger=null_logger,
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=[],
        all_host_names=["hostname"],
        clock=FakeClock(10.0, 10.25),
    )

    assert [r["duration"] for r in TransformationResultsStore(tmp_path).load()] == [0.25]


def _show_results(omd_root: Path, all_host_names: Sequence[str], *, show_details: bool) -> None:
    show_transformation_results(
        omd_root=omd_root,
        all_host_names=all_host_names,
        show_details=show_details,
    )


def test_show_transformation_results_lists_no_trees_for_hosts_without_tree_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _show_results(tmp_path, ["hostname"], show_details=False)
    assert str(tmp_path) not in capsys.readouterr().out


def test_show_transformation_results_lists_the_legacy_trees_of_removed_hosts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for file_path in [
        "var/check_mk/inventory/hostname",
        "var/check_mk/inventory/hostname.gz",
        "var/check_mk/inventory/removed",
        "var/check_mk/inventory/removed.gz",
        "var/check_mk/inventory/transformed.json",
        "var/check_mk/inventory/transformed.json.gz",
        "tmp/check_mk/status_data/hostname",
        "tmp/check_mk/status_data/removed",
        "var/check_mk/inventory_archive/hostname/100",
        "var/check_mk/inventory_archive/removed/100",
        "var/check_mk/inventory_archive/removed/200.json",
        "var/check_mk/inventory_delta_cache/hostname/None_100",
        "var/check_mk/inventory_delta_cache/removed/None_100",
        "var/check_mk/inventory_delta_cache/removed/100_200.json",
    ]:
        cmk.ccc.store.save_object_to_file(tmp_path / file_path, raw_tree("val"))

    _show_results(tmp_path, ["hostname"], show_details=False)

    assert (
        "=== Legacy trees of removed hosts ===\n"
        "These trees belong to no host and are not transformed. Ensure that they are not"
        " connected to any host; only then can they be deleted:\n"
        f"- {tmp_path}/tmp/check_mk/status_data/removed\n"
        f"- {tmp_path}/var/check_mk/inventory/removed\n"
        f"- {tmp_path}/var/check_mk/inventory/removed.gz\n"
        f"- {tmp_path}/var/check_mk/inventory_archive/removed/100\n"
        f"- {tmp_path}/var/check_mk/inventory_delta_cache/removed/None_100\n"
    ) in capsys.readouterr().out


def test_show_transformation_results_counts_only_the_legacy_history_trees_without_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for file_path in [
        "var/check_mk/inventory_archive/hostname/100",
        "var/check_mk/inventory_archive/hostname/200",
        "var/check_mk/inventory_archive/hostname/200.json",
        "var/check_mk/inventory_archive/hostname/300.json",
        "var/check_mk/inventory_delta_cache/hostname/None_100",
        "var/check_mk/inventory_delta_cache/hostname/100_200",
        "var/check_mk/inventory_delta_cache/hostname/100_200.json",
    ]:
        cmk.ccc.store.save_object_to_file(tmp_path / file_path, raw_tree("val"))

    _show_results(tmp_path, ["hostname"], show_details=False)

    assert "Total #legacy files to be transformed: 2\n" in capsys.readouterr().out


def _save_transformation_result(omd_root: Path) -> None:
    TransformationResultsStore(omd_root).save(
        [
            TransformationResult(
                host_name="hostname",
                path="/path/hostname",
                duration=0.001234,
                size=2000,
            )
        ]
    )


def test_show_transformation_results_ends_with_the_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for file_path in [
        "var/check_mk/inventory/hostname",
        "var/check_mk/inventory/removed",
        "var/check_mk/inventory_archive/hostname/100.json",
    ]:
        cmk.ccc.store.save_object_to_file(tmp_path / file_path, raw_tree("val"))
    _save_transformation_result(tmp_path)
    _show_results(tmp_path, ["hostname"], show_details=False)
    assert capsys.readouterr().out == (
        "=== Legacy trees of removed hosts ===\n"
        "These trees belong to no host and are not transformed. Ensure that they are not"
        " connected to any host; only then can they be deleted:\n"
        f"- {tmp_path}/var/check_mk/inventory/removed\n"
        "=== Transformation summary ===\n"
        "Total #files: 3\n"
        "Total #JSON files: 1\n"
        "Total #legacy files: 2\n"
        "Total #legacy files to be transformed: 1\n"
        "Total #legacy files of removed hosts: 1\n"
        "Total #transformed files: 1\n"
        "Total duration: 0.001234 seconds\n"
        "Average size: 2.00 KB\n"
    )


def test_show_transformation_results_shows_the_details_before_the_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _save_transformation_result(tmp_path)
    _show_results(tmp_path, ["hostname"], show_details=True)
    assert capsys.readouterr().out == (
        "------------------------------\n"
        "Host name: hostname\n"
        "Path: /path/hostname\n"
        "Duration: 0.001234 seconds\n"
        "Size: 2.00 KB\n"
        "=== Transformation summary ===\n"
        "Total #files: 0\n"
        "Total #JSON files: 0\n"
        "Total #legacy files: 0\n"
        "Total #legacy files to be transformed: 0\n"
        "Total #legacy files of removed hosts: 0\n"
        "Total #transformed files: 1\n"
        "Total duration: 0.001234 seconds\n"
        "Average size: 2.00 KB\n"
    )


def test_count_legacy_trees_skips_the_trees_of_removed_hosts(tmp_path: Path) -> None:
    _save_legacy_inventory_trees(tmp_path, ["hostname", "removed"])
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_archive/removed/100", raw_tree("val")
    )

    assert count_legacy_trees(omd_root=tmp_path, all_host_names=["hostname"]) == 1
