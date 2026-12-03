#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import gzip
import io
import logging
from collections.abc import Sequence
from pathlib import Path

import pytest

import cmk.ccc.store
from cmk.ccc.hostaddress import HostName
from cmk.inventory.structured_data import (
    HistoryStore,
    InventoryStore,
    load_history,
    make_meta,
    RetentionInterval,
    SDKey,
    SDMetaAndRawTree,
    SDNodeName,
    SDRawTree,
)
from cmk.inventory.transformation import (
    _compute_bundle_size,
    _parse_host_names,
    count_legacy_trees,
    show_transformation_results,
    transform_inventory_trees,
    TransformationResult,
    TransformationResultsStore,
)


class FakeClock:
    def __init__(self, *times: float) -> None:
        self._times = list(times)

    def __call__(self) -> float:
        return self._times.pop(0) if len(self._times) > 1 else self._times[0]


def _logger() -> logging.Logger:
    logger = logging.getLogger(__name__)
    logger.addHandler(logging.NullHandler())
    return logger


def test_transformation_nothing_to_do(tmp_path: Path) -> None:
    transform_inventory_trees(
        logger=_logger(),
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=[],
        all_host_names=[],
        clock=FakeClock(0.0),
    )


def _raw_tree() -> SDRawTree:
    return SDRawTree(
        Attributes={"Pairs": {SDKey("key"): "val"}},
        Table={
            "KeyColumns": [SDKey("col1")],
            "Rows": [
                {SDKey("col1"): "val11", SDKey("col2"): "val12"},
                {SDKey("col1"): "val21", SDKey("col2"): "val22"},
            ],
        },
        Nodes={
            SDNodeName("node"): SDRawTree(
                Attributes={"Pairs": {SDKey("nkey"): "nval"}},
                Table={
                    "KeyColumns": [SDKey("ncol1")],
                    "Rows": [
                        {SDKey("ncol1"): "nval11", SDKey("ncol2"): "nval12"},
                        {SDKey("ncol1"): "nval21", SDKey("ncol2"): "nval22"},
                    ],
                },
                Nodes={},
            ),
        },
    )


def _gzipped_repr(raw_tree: SDRawTree) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as f:
        f.write(
            (
                repr(SDMetaAndRawTree(meta=make_meta(do_archive=False), raw_tree=raw_tree)) + "\n"
            ).encode("utf-8")
        )
    return buf.getvalue()


def test_transform_inventory_tree(tmp_path: Path) -> None:
    raw_tree = _raw_tree()
    gzipped = _gzipped_repr(raw_tree)
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", raw_tree)
    cmk.ccc.store.save_bytes_to_file(tmp_path / "var/check_mk/inventory/hostname.gz", gzipped)

    transform_inventory_trees(
        logger=_logger(),
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert not (tmp_path / "var/check_mk/inventory/hostname").exists()
    assert not (tmp_path / "var/check_mk/inventory/hostname.gz").exists()
    assert (tmp_path / "var/check_mk/inventory/hostname.json").exists()
    assert (tmp_path / "var/check_mk/inventory/hostname.json.gz").exists()


def test_transform_status_data_tree(tmp_path: Path) -> None:
    raw_tree = _raw_tree()
    cmk.ccc.store.save_object_to_file(tmp_path / "tmp/check_mk/status_data/hostname", raw_tree)

    transform_inventory_trees(
        logger=_logger(),
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert not (tmp_path / "tmp/check_mk/status_data/hostname").exists()
    assert (tmp_path / "tmp/check_mk/status_data/hostname.json").exists()


def test_transform_archive_tree(tmp_path: Path) -> None:
    raw_tree = _raw_tree()
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_archive/hostname/123", raw_tree
    )

    transform_inventory_trees(
        logger=_logger(),
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert not (tmp_path / "var/check_mk/inventory_archive/hostname/123").exists()
    assert (tmp_path / "var/check_mk/inventory_archive/hostname/123.json").exists()


def test_transform_delta_cache_tree(tmp_path: Path) -> None:
    raw_tree = _raw_tree()
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_delta_cache/hostname/123_456", raw_tree
    )

    transform_inventory_trees(
        logger=_logger(),
        omd_root=tmp_path,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert not (tmp_path / "var/check_mk/inventory_delta_cache/hostname/123_456").exists()
    assert (tmp_path / "var/check_mk/inventory_delta_cache/hostname/123_456.json").exists()


def _transform_all_trees_of_hostname(omd_root: Path) -> None:
    transform_inventory_trees(
        logger=_logger(),
        omd_root=omd_root,
        bundle_length=0,
        filter_host_names=["hostname"],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )


def test_transform_archive_tree_keeps_the_table_retentions(tmp_path: Path) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_archive/hostname/123",
        SDRawTree(
            Attributes={},
            Table={
                "KeyColumns": [SDKey("kc")],
                "Rows": [{SDKey("kc"): "KC", SDKey("c1"): "C1"}],
                "Retentions": {("KC",): {SDKey("c1"): (1, 2, 3, "current")}},
            },
            Nodes={},
        ),
    )
    _transform_all_trees_of_hostname(tmp_path)
    assert InventoryStore(tmp_path).load_previous_inventory_tree(
        host_name=HostName("hostname")
    ).table.retentions == {("KC",): {SDKey("c1"): RetentionInterval(1, 2, 3, "current")}}


def test_transform_delta_cache_tree_keeps_the_delta(tmp_path: Path) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_delta_cache/hostname/123_456",
        (1, 0, 0, {"Attributes": {"Pairs": {"key": (None, "val")}}, "Table": {}, "Nodes": {}}),
    )
    _transform_all_trees_of_hostname(tmp_path)
    assert [
        (e.new, e.changed, e.removed)
        for e in load_history(
            HistoryStore(tmp_path),
            HostName("hostname"),
            history_paths_filter=lambda paths: paths,
            delta_tree_filters=None,
        ).entries
    ] == [(1, 0, 0)]


def test_the_bundle_spreads_all_trees_including_the_transformed_ones() -> None:
    assert _compute_bundle_size(0, 400, 600) == 20


def test_transform_leaves_the_legacy_trees_of_removed_hosts(tmp_path: Path) -> None:
    for host_name in ("hostname", "removed"):
        cmk.ccc.store.save_object_to_file(
            tmp_path / f"var/check_mk/inventory/{host_name}", _raw_tree()
        )

    transform_inventory_trees(
        logger=_logger(),
        omd_root=tmp_path,
        bundle_length=2,
        filter_host_names=[],
        all_host_names=["hostname"],
        clock=FakeClock(0.0),
    )

    assert sorted(p.name for p in (tmp_path / "var/check_mk/inventory").iterdir()) == [
        "hostname.json",
        "removed",
    ]


def test_a_tree_failing_to_transform_leaves_its_slot_to_the_next_tree(tmp_path: Path) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory/broken",
        {"not", "a", "tree"},
    )
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", _raw_tree())

    transform_inventory_trees(
        logger=_logger(),
        omd_root=tmp_path,
        bundle_length=1,
        filter_host_names=[],
        all_host_names=["broken", "hostname"],
        clock=FakeClock(0.0),
    )

    assert (tmp_path / "var/check_mk/inventory/hostname.json").exists()


def test_a_tree_failing_to_transform_fails_the_run(tmp_path: Path) -> None:
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory/broken",
        {"not", "a", "tree"},
    )
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", _raw_tree())

    assert (
        transform_inventory_trees(
            logger=_logger(),
            omd_root=tmp_path,
            bundle_length=0,
            filter_host_names=[],
            all_host_names=["broken", "hostname"],
            clock=FakeClock(0.0),
        )
        == 1
    )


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


def test_transform_records_the_precise_duration(tmp_path: Path) -> None:
    cmk.ccc.store.save_object_to_file(tmp_path / "var/check_mk/inventory/hostname", _raw_tree())

    transform_inventory_trees(
        logger=_logger(),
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


def test_show_transformation_results_renders_no_duration_without_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    show_transformation_results(omd_root=tmp_path, all_host_names=[], show_details=False)
    assert "Total duration: -\n" in capsys.readouterr().out


def test_show_results_lists_no_trees_for_hosts_without_tree_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _show_results(tmp_path, ["hostname"], show_details=False)
    assert str(tmp_path) not in capsys.readouterr().out


def test_show_results_lists_the_legacy_trees_of_removed_hosts(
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
        cmk.ccc.store.save_object_to_file(tmp_path / file_path, _raw_tree())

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


def test_show_results_counts_only_the_legacy_history_trees_without_json(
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
        cmk.ccc.store.save_object_to_file(tmp_path / file_path, _raw_tree())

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


def test_show_results_ends_with_the_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for file_path in [
        "var/check_mk/inventory/hostname",
        "var/check_mk/inventory/removed",
        "var/check_mk/inventory_archive/hostname/100.json",
    ]:
        cmk.ccc.store.save_object_to_file(tmp_path / file_path, _raw_tree())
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


def test_show_results_shows_the_details_before_the_summary(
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


def test_show_results_renders_the_total_duration_without_float_noise(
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


def test_count_legacy_trees_skips_the_trees_of_removed_hosts(tmp_path: Path) -> None:
    for host_name in ("hostname", "removed"):
        cmk.ccc.store.save_object_to_file(
            tmp_path / f"var/check_mk/inventory/{host_name}", _raw_tree()
        )
    cmk.ccc.store.save_object_to_file(
        tmp_path / "var/check_mk/inventory_archive/removed/100", _raw_tree()
    )

    assert count_legacy_trees(omd_root=tmp_path, all_host_names=["hostname"]) == 1


def test_a_site_without_hosts_has_no_host_names() -> None:
    assert not _parse_host_names("\n")
