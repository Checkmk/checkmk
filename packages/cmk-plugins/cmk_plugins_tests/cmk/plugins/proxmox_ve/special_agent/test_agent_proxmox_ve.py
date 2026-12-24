#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import os
from collections.abc import Iterator, Mapping
from contextlib import ExitStack
from itertools import pairwise
from pathlib import Path

import pytest
import responses

from cmk.plugins.proxmox_ve.special_agent.agent_proxmox_ve import (
    _backup_timezone,
    _create_vm_sections,
    _disk_config,
    agent_proxmox_ve_main,
    hostname_matches_node,
    node_piggyback_host,
    parse_arguments,
)
from cmk.plugins.proxmox_ve.special_agent.libbackups import (
    BackupInfo,
    BackupTask,
    collect_vm_backup_info,
    JsonCachedData,
)
from cmk.server_side_programs.v1 import Storage


@pytest.mark.parametrize(
    "logfile, expected_results, expected_exception",
    (
        (
            "proxmox_ve-backup-2020-12-30.log",
            {
                "105": {
                    "started_time": "2020-12-30 22:15:02",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-105-2020_12_30-22_15_02.vma.lzo",
                    "transfer_size": 32212254720,
                    "transfer_time": 137,
                    "archive_size": 5740000000,
                    "total_duration": 173,
                },
                "110": {
                    "started_time": "2020-12-30 22:17:55",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-lxc-110-2020_12_30-22_17_55.tar.lzo",
                    "bytes_written_size": 18494433280,
                    "bytes_written_bandwidth": 102760448,
                    "archive_size": 7480000000,
                    "total_duration": 205,
                },
                "114": {
                    "started_time": "2020-12-30 22:21:20",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-114-2020_12_30-22_21_20.vma.lzo",
                    "transfer_size": 42949672960,
                    "transfer_time": 198,
                    "archive_size": 24510000000,
                    "total_duration": 278,
                },
                "115": {
                    "started_time": "2020-12-30 22:25:58",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-115-2020_12_30-22_25_58.vma.lzo",
                    "transfer_size": 85899345920,
                    "transfer_time": 221,
                    "archive_size": 4690000000,
                    "total_duration": 223,
                },
                "117": {
                    "started_time": "2020-12-30 22:29:41",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-117-2020_12_30-22_29_41.vma.lzo",
                    "transfer_size": 268435456000,
                    "transfer_time": 1570,
                    "archive_size": 148100000000,
                    "total_duration": 1631,
                },
                "126": {
                    "started_time": "2020-12-30 22:56:52",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-126-2020_12_30-22_56_52.vma.lzo",
                    "transfer_size": 88261577933,
                    "transfer_time": 225,
                    "archive_size": 4410000000,
                    "total_duration": 227,
                },
                "130": {
                    "started_time": "2020-12-30 23:00:39",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-130-2020_12_30-23_00_39.vma.lzo",
                    "transfer_size": 68719476736,
                    "transfer_time": 326,
                    "archive_size": 15840000000,
                    "total_duration": 331,
                },
                "131": {
                    "started_time": "2020-12-30 23:06:10",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-131-2020_12_30-23_06_10.vma.lzo",
                    "transfer_size": 85899345920,
                    "transfer_time": 318,
                    "archive_size": 8210000000,
                    "total_duration": 328,
                },
                "132": {
                    "started_time": "2020-12-30 23:11:38",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-132-2020_12_30-23_11_38.vma.lzo",
                    "transfer_size": 111669149696,
                    "transfer_time": 188,
                    "archive_size": 1070000000,
                    "total_duration": 194,
                },
                "135": {
                    "started_time": "2020-12-30 23:14:52",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-135-2020_12_30-23_14_52.vma.lzo",
                    "transfer_size": 45311904973,
                    "transfer_time": 147,
                    "archive_size": 5050000000,
                    "total_duration": 149,
                },
                "138": {
                    "started_time": "2020-12-30 23:17:21",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-138-2020_12_30-23_17_21.vma.lzo",
                    "transfer_size": 45311904973,
                    "transfer_time": 128,
                    "archive_size": 3380000000,
                    "total_duration": 131,
                },
                "139": {
                    "started_time": "2020-12-30 23:19:32",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-139-2020_12_30-23_19_32.vma.lzo",
                    "transfer_size": 23837068493,
                    "transfer_time": 108,
                    "archive_size": 4210000000,
                    "total_duration": 112,
                },
                "141": {
                    "started_time": "2020-12-30 23:21:24",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-qemu-141-2020_12_30-23_21_24.vma.lzo",
                    "transfer_size": 36721970381,
                    "transfer_time": 177,
                    "archive_size": 7620000000,
                    "total_duration": 180,
                },
                "142": {
                    "started_time": "2020-12-30 23:24:24",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-lxc-142-2020_12_30-23_24_24.tar.lzo",
                    "bytes_written_size": 14282844160,
                    "bytes_written_bandwidth": 143654912,
                    "archive_size": 6540000000,
                    "total_duration": 110,
                },
                "144": {
                    "started_time": "2020-12-30 23:26:14",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-lxc-144-2020_12_30-23_26_14.tar.lzo",
                    "bytes_written_size": 3571548160,
                    "bytes_written_bandwidth": 87031808,
                    "archive_size": 1300000000,
                    "total_duration": 46,
                },
            },
            None,
        ),
        (
            "proxmox_ve-backup-2021-01-17.log",
            {
                "119": {
                    "started_time": "2021-01-17 02:30:02",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-lxc-119-2021_01_17-02_30_02.tar.zst",
                    "bytes_written_size": 62757529600,
                    "bytes_written_bandwidth": 82837504,
                    "error": "command 'set -o pipefail && lxc-usernsexec -m u:0:100000:65536 -m g:0:100000:65536 -- tar cpf - --totals --one-file-system -p --sparse --numeric-owner --acls --xattrs '--xattrs-include=user.*' '--xattrs-include=security.capability' '--warning=no-file-ignored' '--warning=no-xattr-write' --one-file-system '--warning=no-file-ignored' '--directory=/var/tmp/vzdumptmp112226_119' ./etc/vzdump/pct.conf ./etc/vzdump/pct.fw '--directory=/mnt/vzsnap0' --no-anchored '--exclude=lost+found' --anchored '--exclude=./tmp/?*' '--exclude=./var/tmp/?*' '--exclude=./var/run/?*.pid' ./ | zstd --rsyncable '--threads=1' >/mnt/pve/StorageBox-219063/dump/vzdump-lxc-119-2021_01_17-02_30_02.tar.dat' failed: exit code 1",
                },
                "120": {
                    "started_time": "2021-01-17 02:45:53",
                    "archive_name": "/mnt/pve/StorageBox-219063/dump/vzdump-lxc-120-2021_01_17-02_45_53.tar.zst",
                    "bytes_written_size": 399821598720,
                    "bytes_written_bandwidth": 56623104,
                    "error": "command 'set -o pipefail && lxc-usernsexec -m u:0:100000:65536 -m g:0:100000:65536 -- tar cpf - --totals --one-file-system -p --sparse --numeric-owner --acls --xattrs '--xattrs-include=user.*' '--xattrs-include=security.capability' '--warning=no-file-ignored' '--warning=no-xattr-write' --one-file-system '--warning=no-file-ignored' '--directory=/var/tmp/vzdumptmp112226_120' ./etc/vzdump/pct.conf ./etc/vzdump/pct.fw '--directory=/mnt/vzsnap0' --no-anchored '--exclude=lost+found' --anchored '--exclude=./tmp/?*' '--exclude=./var/tmp/?*' '--exclude=./var/run/?*.pid' ./ ./opt/sonatype/sonatype-work/ | zstd --rsyncable '--threads=1' >/mnt/pve/StorageBox-219063/dump/vzdump-lxc-120-2021_01_17-02_45_53.tar.dat' failed: exit code 1",
                },
            },
            None,
        ),
        (
            "proxmox_ve-backup-2021-02-11.log",
            {},
            BackupTask.LogParseWarning,
        ),
        (
            "proxmox_ve-backup-2021-04-11.log",
            {
                "101": {
                    "started_time": "2021-04-11 12:15:02",
                    "transfer_size": 5970004541,
                    "transfer_time": 537,
                    "total_duration": 547,
                },
                "102": {
                    "started_time": "2021-04-11 12:24:10",
                    "transfer_size": 1056964608,
                    "transfer_time": 79,
                    "total_duration": 109,
                },
                "105": {
                    "started_time": "2021-04-11 12:25:59",
                    "transfer_size": 1932735283,
                    "transfer_time": 307,
                    "total_duration": 339,
                },
                "110": {
                    "started_time": "2021-04-11 12:31:38",
                    "upload_amount": 877165281,
                    "upload_total": 19166291558,
                    "upload_time": 229.0,
                    "total_duration": 288,
                },
                "117": {
                    "started_time": "2021-04-11 12:36:26",
                    "error": "VM 117 qmp command 'backup' failed - got timeout",
                },
                "126": {
                    "started_time": "2021-04-11 12:37:27",
                    "error": "VM 126 qmp command 'backup' failed - got timeout",
                },
                "130": {
                    "started_time": "2021-04-11 12:38:33",
                    "transfer_size": 2652142305,
                    "transfer_time": 534,
                    "total_duration": 573,
                },
                "131": {
                    "started_time": "2021-04-11 12:48:06",
                    "transfer_size": 2050846884,
                    "transfer_time": 255,
                    "total_duration": 291,
                },
                "132": {
                    "started_time": "2021-04-11 12:52:57",
                    "transfer_size": 3629247365,
                    "transfer_time": 453,
                    "total_duration": 491,
                },
                "135": {
                    "started_time": "2021-04-11 13:01:08",
                    "transfer_size": 2695091978,
                    "transfer_time": 224,
                    "total_duration": 250,
                },
                "136": {
                    "started_time": "2021-04-11 13:05:19",
                    "transfer_size": 41875931136,
                    "transfer_time": 1474,
                    "total_duration": 1510,
                },
                "137": {
                    "started_time": "2021-04-11 13:30:29",
                    "transfer_size": 16417512489,
                    "transfer_time": 2260,
                    "total_duration": 2302,
                },
                "141": {
                    "started_time": "2021-04-11 14:08:51",
                    "transfer_size": 1728724337,
                    "transfer_time": 201,
                    "total_duration": 234,
                },
                "142": {
                    "started_time": "2021-04-11 14:12:45",
                    "upload_amount": 517723914,
                    "upload_total": 16589311181,
                    "upload_time": 128.7,
                    "total_duration": 158,
                },
                "144": {
                    "started_time": "2021-04-11 14:15:23",
                    "upload_amount": 247589765,
                    "upload_total": 6088116142,
                    "upload_time": 50.35,
                    "total_duration": 72,
                },
                "145": {
                    "started_time": "2021-04-11 14:16:35",
                    "transfer_size": 13035225743,
                    "transfer_time": 1167,
                    "total_duration": 1193,
                },
                "150": {
                    "started_time": "2021-04-11 14:36:28",
                    "transfer_size": 1385126953,
                    "transfer_time": 126,
                    "total_duration": 149,
                },
                "156": {
                    "started_time": "2021-04-11 14:38:57",
                    "transfer_size": 1245540516,
                    "transfer_time": 65,
                    "total_duration": 82,
                },
                "157": {"started_time": "2021-04-11 14:40:19", "error": "interrupted by signal"},
            },
            None,
        ),
        (
            "proxmox_ve-backup-2021-04-15.log",
            {
                "101": {
                    "started_time": "2021-04-15 20:00:02",
                    "transfer_size": 5712306504,
                    "transfer_time": 81,
                    "total_duration": 86,
                },
                "102": {
                    "started_time": "2021-04-15 20:01:28",
                    "transfer_size": 884998144,
                    "transfer_time": 21,
                    "total_duration": 26,
                },
                "105": {
                    "started_time": "2021-04-15 20:01:54",
                    "transfer_size": 1513975972,
                    "transfer_time": 41,
                    "total_duration": 47,
                },
                "110": {
                    "started_time": "2021-04-15 20:02:41",
                    "upload_amount": 197425889,
                    "upload_total": 19230716068,
                    "upload_time": 60.98,
                    "total_duration": 68,
                },
                "117": {
                    "started_time": "2021-04-15 20:03:49",
                    "transfer_size": 12659416105,
                    "transfer_time": 279,
                    "total_duration": 286,
                },
                "126": {
                    "started_time": "2021-04-15 20:08:35",
                    "transfer_size": 1632087572,
                    "transfer_time": 47,
                    "total_duration": 56,
                },
                "130": {
                    "started_time": "2021-04-15 20:09:32",
                    "transfer_size": 1352914698,
                    "transfer_time": 23,
                    "total_duration": 33,
                },
                "131": {
                    "started_time": "2021-04-15 20:10:05",
                    "transfer_size": 1513975972,
                    "transfer_time": 44,
                    "total_duration": 54,
                },
                "132": {
                    "started_time": "2021-04-15 20:10:59",
                    "transfer_size": 3532610601,
                    "transfer_time": 86,
                    "total_duration": 94,
                },
                "135": {
                    "started_time": "2021-04-15 20:12:33",
                    "transfer_size": 3060164198,
                    "transfer_time": 86,
                    "total_duration": 97,
                },
                "136": {
                    "started_time": "2021-04-15 20:14:10",
                    "transfer_size": 2072321720,
                    "transfer_time": 42,
                    "total_duration": 48,
                },
                "137": {
                    "started_time": "2021-04-15 20:14:58",
                    "transfer_size": 5293547192,
                    "transfer_time": 119,
                    "total_duration": 125,
                },
                "141": {
                    "started_time": "2021-04-15 20:17:03",
                    "transfer_size": 847249408,
                    "transfer_time": 17,
                    "total_duration": 21,
                },
                "142": {
                    "started_time": "2021-04-15 20:17:24",
                    "upload_amount": 880866755,
                    "upload_total": 16567836344,
                    "upload_time": 58.32,
                    "total_duration": 63,
                },
                "144": {
                    "started_time": "2021-04-15 20:18:28",
                    "upload_amount": 601012306,
                    "upload_total": 6378026435,
                    "upload_time": 29.79,
                    "total_duration": 36,
                },
                "145": {
                    "started_time": "2021-04-15 20:19:04",
                    "transfer_size": 12927851561,
                    "transfer_time": 278,
                    "total_duration": 286,
                },
                "150": {
                    "started_time": "2021-04-15 20:23:51",
                    "transfer_size": 784334848,
                    "transfer_time": 7,
                    "total_duration": 8,
                },
                "156": {
                    "started_time": "2021-04-15 20:23:59",
                    "transfer_size": 771751936,
                    "transfer_time": 16,
                    "total_duration": 18,
                },
                "157": {
                    "started_time": "2021-04-15 20:24:17",
                    "transfer_size": 1836098519,
                    "transfer_time": 45,
                    "total_duration": 52,
                },
                "158": {
                    "started_time": "2021-04-15 20:25:09",
                    "transfer_size": 180355072,
                    "transfer_time": 8,
                    "total_duration": 14,
                },
            },
            None,
        ),
        (
            "proxmox_ve-backup-2021-04-10.log",
            {
                "100": {
                    "error": "There is a max backup limit of 1 enforced by the target storage or the vzdump parameters. Either increase the limit or delete old backup(s).",
                    "started_time": "2021-04-10 12:19:30",
                },
            },
            None,
        ),
        (
            "proxmox_ve-backup-2021-05-17.log",
            {
                "103": {
                    "started_time": "2021-05-17 20:15:02",
                    "backup_amount": 28248637,
                    "backup_total": 2695091978,
                    "backup_time": 24.72,
                    "total_duration": 34,
                },
            },
            None,
        ),
        (
            "proxmox_ve-backup-2023-09-23.log",
            {
                "255": {
                    "archive_name": "/mnt/pve/backup/dump/vzdump-qemu-255-2023_09_23-04_35_29.vma.zst",
                    "archive_size": 2000,
                    "started_time": "2023-09-23 04:35:29",
                    "total_duration": 0.0,
                    "transfer_size": 131072,
                    "transfer_time": 1,
                }
            },
            None,
        ),
        (
            "proxmox_ve-backup-2023-10-01.log",
            {
                "9001": {
                    "archive_name": "/mnt/pve/backup/dump/vzdump-qemu-9001-2023_10_01-07_00_01.vma.zst",
                    "archive_size": 1050000000,
                    "started_time": "2023-10-01 07:00:01",
                    "total_duration": 46.0,
                },
            },
            None,
        ),
    ),
)
def test_parse_backup_logs(
    logfile: str,
    expected_results: Mapping[str, BackupInfo],
    expected_exception: None | type[BackupTask.LogParseWarning],
) -> None:
    file_path = Path(os.path.dirname(__file__)) / "files" / logfile
    log = ({"n": i, "t": line} for i, line in enumerate(file_path.open().readlines()))
    with ExitStack() as exit_stack:
        if expected_exception:
            exit_stack.enter_context(pytest.raises(expected_exception))
        results = collect_vm_backup_info(
            [
                BackupTask(
                    {},
                    log,
                    Storage("proxmox_ve", "myhost"),
                    strict=True,
                    dump_logs=False,
                    dump_erroneous_logs=False,
                )
            ]
        )
        assert results == expected_results


@pytest.mark.parametrize(
    "log, expected_backup_amount, expected_backup_total, expected_backup_time",
    [
        pytest.param(
            "INFO: root.pxar: had to backup 962.93 MiB of 5.444 GiB (compressed 200.638 MiB) in 37.10s",
            1009705288,
            5845450490,
            37.1,
            id="old log format",
        ),
        pytest.param(
            "INFO: root.pxar: had to backup 1004.756 MiB of 5.434 GiB (compressed 221.297 MiB) in 58.86 s (average 17.07 MiB/s)",
            1053563027,
            5834713072,
            58.86,
            id="new log format",
        ),
    ],
)
def test_parsing_backuped_log_formats(
    log: str, expected_backup_amount: int, expected_backup_total: int, expected_backup_time: int
) -> None:
    backup_task = BackupTask(
        {},
        [
            {"n": 1, "t": "INFO: Starting Backup of VM 1"},
            {"n": 2, "t": "INFO: Backup started at 2024-07-02 01:00:00"},
            {"n": 3, "t": log},
            {"n": 4, "t": "INFO: Finished Backup of VM 1 (01:05:00)"},
        ],
        storage=Storage("proxmox_ve", "myhost"),
        strict=True,
        dump_logs=False,
        dump_erroneous_logs=False,
    )

    assert backup_task.backup_data["1"]["backup_amount"] == expected_backup_amount
    assert backup_task.backup_data["1"]["backup_total"] == expected_backup_total
    assert backup_task.backup_data["1"]["backup_time"] == expected_backup_time


@pytest.mark.parametrize(
    "hostname, node, expected",
    [
        pytest.param("pve1", "pve1", True, id="exact_match"),
        pytest.param("pve1.example.com", "pve1", True, id="fqdn_match"),
        pytest.param("dummypve", "pve1", False, id="no_match"),
        pytest.param("192.168.1.1", "pve1", False, id="ip_no_match"),
        pytest.param("pve10", "pve1", False, id="partial_no_match"),
    ],
)
def test_hostname_matches_node(hostname: str, node: str, expected: bool) -> None:
    assert hostname_matches_node(hostname, node) is expected


@pytest.mark.parametrize(
    "hostname, node, nodes, expected",
    [
        pytest.param("pve1", "pve1", ["pve1"], "", id="exact_match_returns_empty"),
        pytest.param("pve1.example.com", "pve1", ["pve1"], "", id="fqdn_match_returns_empty"),
        pytest.param("192.168.1.1", "pve1", ["pve1"], "", id="single_node_ip_returns_empty"),
        pytest.param(
            "dummypve", "pve1", ["pve1"], "", id="single_node_custom_hostname_returns_empty"
        ),
        pytest.param(
            "pve1.example.com", "pve1", ["pve1", "pve2", "pve3"], "", id="multi_node_matching_self"
        ),
        pytest.param(
            "pve1.example.com",
            "pve2",
            ["pve1", "pve2", "pve3"],
            "pve2",
            id="multi_node_matching_other_pve2",
        ),
        pytest.param(
            "pve1.example.com",
            "pve3",
            ["pve1", "pve2", "pve3"],
            "pve3",
            id="multi_node_matching_other_pve3",
        ),
        pytest.param(
            "192.168.1.1", "pve1", ["pve1", "pve2"], "pve1", id="multi_node_ip_piggyback_pve1"
        ),
        pytest.param(
            "192.168.1.1", "pve2", ["pve1", "pve2"], "pve2", id="multi_node_ip_piggyback_pve2"
        ),
        pytest.param("pve1", "pve1", ["pve1", "pve2"], "", id="multi_node_exact_match_self"),
        pytest.param("pve1", "pve2", ["pve1", "pve2"], "pve2", id="multi_node_exact_match_other"),
    ],
)
def test_node_piggyback_host(hostname: str, node: str, nodes: list[str], expected: str) -> None:
    assert node_piggyback_host(hostname, node, nodes) == expected


def test_parse_arguments_connection_test_flag() -> None:
    assert parse_arguments(["--connection-test", "myhost"]).connection_test is True
    assert parse_arguments(["myhost"]).connection_test is False


@pytest.mark.parametrize(
    "lock",
    [
        pytest.param("import", id="import_lock"),
        pytest.param("some-future-lock", id="unknown_lock"),
    ],
)
def test_create_vm_sections_reports_lock(lock: str) -> None:
    section_name, section = next(
        iter(
            _create_vm_sections(
                vmid="100",
                vm={
                    "node": "pve1",
                    "type": "qemu",
                    "status": "stopped",
                    "name": "vm1",
                    "uptime": 0,
                },
                config_lock_data={"100": {"lock": lock}},
                logged_backup_data={},
                snapshot_data={},
                node_cluster_mapping={},
            )
        )
    )

    assert section_name == "proxmox_ve_vm_info"
    assert isinstance(section, dict)
    assert section["lock"] == lock


def test_backup_timezone_of_the_vms_node() -> None:
    assert (
        _backup_timezone(
            "100",
            {"100": {"node": "pve2"}},
            {"pve1": "Europe/Berlin", "pve2": "America/New_York"},
        )
        == "America/New_York"
    )


def test_backup_timezone_of_vm_not_in_all_vms_falls_back_to_first_node() -> None:
    assert (
        _backup_timezone(
            "100",
            {},
            {"pve1": "Europe/Berlin", "pve2": "America/New_York"},
        )
        == "Europe/Berlin"
    )


def test_backup_timezone_without_any_node_timezone() -> None:
    assert _backup_timezone("100", {"100": {"node": "pve1"}}, {}) == "UTC"


def test_json_cached_data_starts_over_on_truncated_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SERVER_SIDE_PROGRAM_STORAGE_PATH", str(tmp_path))
    storage = Storage("proxmox_ve", "myhost")
    storage.write("backup_logs", '{\n  "task-1": [\n    {')

    with JsonCachedData(storage, "backup_logs", lambda _key, _data: False) as setdefault:
        assert setdefault("task-1", lambda: ["log line"]) == ["log line"]

    assert json.loads(storage.read("backup_logs", "")) == {"task-1": ["log line"]}


def test_create_vm_sections_unknown_uptime() -> None:
    section_name, section = next(
        iter(
            _create_vm_sections(
                vmid="100",
                vm={
                    "node": "pve1",
                    "type": "lxc",
                    "status": "running",
                    "name": "ct1",
                    "uptime": -1,
                },
                config_lock_data={},
                logged_backup_data={},
                snapshot_data={},
                node_cluster_mapping={},
            )
        )
    )

    assert section_name == "proxmox_ve_vm_info"
    assert isinstance(section, dict)
    assert section["uptime"] is None


@pytest.mark.parametrize(
    "vm_type, config, expected",
    [
        pytest.param(
            "qemu",
            {
                "scsi0": "local-zfs:vm-100-disk-0,size=16G",
                "virtio1": "local:vm-100-disk-1,size=8G",
                "cores": 2,
                "onboot": 1,
                "description": "free text",
                "cipassword": "secret",
                "sshkeys": "ssh-rsa AAAA",
            },
            {
                "scsi0": "local-zfs:vm-100-disk-0,size=16G",
                "virtio1": "local:vm-100-disk-1,size=8G",
            },
            id="qemu_keeps_only_disks",
        ),
        pytest.param(
            "lxc",
            {
                "rootfs": "local:vm-137-disk-0,size=8G",
                "mp0": "local:vm-137-disk-1,size=4G",
                "scsi0": "local:vm-137-disk-2,size=2G",
                "memory": 512,
            },
            {
                "rootfs": "local:vm-137-disk-0,size=8G",
                "mp0": "local:vm-137-disk-1,size=4G",
            },
            id="lxc_keeps_only_mountpoints",
        ),
        pytest.param("qemu", {"scsi0": 1}, {}, id="non_string_disk_value_is_dropped"),
    ],
)
def test_vm_config_forwards_only_disk_entries(
    vm_type: str, config: Mapping[str, object], expected: Mapping[str, str]
) -> None:
    assert _disk_config(vm_type, config) == expected


_API = "https://pve1:8006/api2/json"


@pytest.fixture(name="cluster")
def fixture_cluster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[responses.RequestsMock]:
    monkeypatch.setenv("SERVER_SIDE_PROGRAM_STORAGE_PATH", str(tmp_path))
    with responses.RequestsMock() as api:
        api.post(
            f"{_API}/access/ticket",
            json={"data": {"ticket": "test", "CSRFPreventionToken": "test"}},
        )
        api.get(f"{_API}/", json={"data": [{"subdir": "cluster"}, {"subdir": "nodes"}]})
        subdirs = ("backup", "resources", "replication", "status", "ha")
        api.get(f"{_API}/cluster", json={"data": [{"subdir": key} for key in subdirs]})
        for key in ("backup", "resources", "replication"):
            api.get(f"{_API}/cluster/{key}", json={"data": []})
        api.get(
            f"{_API}/cluster/status",
            json={"data": [{"type": "cluster", "name": "test"}, {"type": "node", "name": "pve2"}]},
        )
        api.get(f"{_API}/cluster/ha", json={"data": [{"subdir": "status"}]})
        api.get(f"{_API}/cluster/ha/status", json={"data": [{"subdir": "current"}]})
        api.get(f"{_API}/cluster/ha/status/current", json={"data": []})
        yield api


@pytest.mark.parametrize(
    "status",
    [
        pytest.param("online", id="online"),
        pytest.param("unknown", id="unknown"),
    ],
)
def test_offline_peer_keeps_its_piggyback_data_without_blocking_other_nodes(
    cluster: responses.RequestsMock, capsys: pytest.CaptureFixture[str], status: str
) -> None:
    cluster.get(
        f"{_API}/nodes",
        json={
            "data": [
                {"type": "node", "node": "pve2", "status": "offline"},
                {"type": "node", "node": "pve1", "status": status},
            ]
        },
    )
    cluster.get(
        f"{_API}/nodes/pve1",
        json={"data": [{"subdir": key} for key in ("version", "time", "subscription", "tasks")]},
    )
    cluster.get(f"{_API}/nodes/pve1/version", json={"data": {"version": "8.0"}})
    cluster.get(f"{_API}/nodes/pve1/time", json={"data": {"timezone": "UTC"}})
    cluster.get(f"{_API}/nodes/pve1/subscription", json={"data": {}})
    cluster.get(f"{_API}/nodes/pve1/tasks", json={"data": []})

    agent_proxmox_ve_main(parse_arguments(["pve1"]))

    output = capsys.readouterr().out.splitlines()
    assert "<<<<pve2>>>>" in output
    peer, own_node = [
        json.loads(content)
        for header, content in pairwise(output)
        if header == "<<<proxmox_ve_node_info:sep(0)>>>"
    ]
    assert peer == {
        "status": "offline",
        "version": {},
        "subscription": {},
        "vms": [],
    }
    assert own_node["version"] == {"version": "8.0"}
