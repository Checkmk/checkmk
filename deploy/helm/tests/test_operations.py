#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import argparse
import copy
import io
import json
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import IO, override

import pytest
from deploy.helm.operations import Commands, deploy, Installation, Resource, validate_backup


class Cluster(Commands):
    def __init__(self) -> None:
        self.resource: Resource = {
            "spec": {
                "template": {
                    "spec": {
                        "containers": [
                            {
                                "image": "checkmk/check-mk-raw:2.4.0p42",
                                "env": [
                                    {"name": "CMK_SITE_ID", "value": "cmk"},
                                    {"name": "CMK_MONITORING_ENABLED", "value": "false"},
                                    {
                                        "name": "CMK_PASSWORD",
                                        "valueFrom": {
                                            "secretKeyRef": {
                                                "name": "checkmk-admin",
                                                "key": "password",
                                            }
                                        },
                                    },
                                ],
                            }
                        ],
                        "volumes": [
                            {"name": "sites", "persistentVolumeClaim": {"claimName": "data"}}
                        ],
                    }
                }
            }
        }
        self.desired = copy.deepcopy(self.resource)
        self.marker = "original"
        self.admin_secret_exists = True

    @override
    def run(self, arguments: Sequence[str], *, data: str | None = None, check: bool = True) -> str:
        if list(arguments[:2]) == ["helm", "template"]:
            return json.dumps(self.desired)
        if list(arguments[:2]) == ["kubectl", "create"] and "--validate=false" in arguments:
            return data or "{}"
        if list(arguments[:2]) == ["helm", "get"]:
            return "{}"
        if "get" in arguments and "statefulset" in arguments:
            return json.dumps(self.resource)
        if "get" in arguments and "secret" in arguments:
            return "secret/admin" if self.admin_secret_exists else ""
        if list(arguments[:2]) == ["helm", "upgrade"]:
            self.resource = copy.deepcopy(self.desired)
        return ""

    @override
    def stream(self, arguments: Sequence[str], output: IO[bytes]) -> None:
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            content = self.marker.encode()
            member = tarfile.TarInfo("cmk/etc/omd/site.conf")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))


def test_backup_records_exact_image_and_checked_archive(tmp_path: Path) -> None:
    installation = Installation("checkmk", "checkmk", Cluster())
    destination = tmp_path / "backup"

    installation.backup(destination)

    assert validate_backup(destination)["image"] == "checkmk/check-mk-raw:2.4.0p42"


def test_missing_existing_credentials_prevent_deployment() -> None:
    cluster = Cluster()
    cluster.admin_secret_exists = False
    arguments = argparse.Namespace(
        values=[], production=False, no_monitoring=True, admin_secret=None
    )

    with pytest.raises(ValueError, match="restore its credentials"):
        deploy(Installation("checkmk", "checkmk", cluster), arguments, [])


def test_corrupted_backup_is_rejected_before_restore(tmp_path: Path) -> None:
    destination = tmp_path / "backup"
    Installation("checkmk", "checkmk", Cluster()).backup(destination)
    (destination / "site.tar.gz").write_bytes(b"corrupt")

    with pytest.raises(ValueError, match="checksum"):
        validate_backup(destination)


def test_existing_backup_cannot_be_overwritten(tmp_path: Path) -> None:
    destination = tmp_path / "backup"
    installation = Installation("checkmk", "checkmk", Cluster())
    installation.backup(destination)

    with pytest.raises(FileExistsError):
        installation.backup(destination)


def test_image_change_requires_explicit_upgrade_and_backup(tmp_path: Path) -> None:
    cluster = Cluster()
    cluster.desired["spec"]["template"]["spec"]["containers"][0]["image"] = (
        "checkmk/check-mk-raw:2.4.0p43"
    )
    arguments = argparse.Namespace(
        values=[],
        production=False,
        no_monitoring=True,
        admin_secret=None,
        upgrade=False,
        backup_dir=tmp_path / "backup",
    )

    with pytest.raises(ValueError, match="--upgrade and --backup-dir"):
        deploy(Installation("checkmk", "checkmk", cluster), arguments, [])

    assert cluster.resource["spec"]["template"]["spec"]["containers"][0]["image"].endswith("p42")


def test_site_volume_cannot_change_during_upgrade() -> None:
    cluster = Cluster()
    cluster.desired["spec"]["template"]["spec"]["volumes"] = [
        {"name": "sites", "persistentVolumeClaim": {"claimName": "empty-volume"}}
    ]
    arguments = argparse.Namespace(
        values=[], production=False, no_monitoring=True, admin_secret=None
    )

    with pytest.raises(ValueError, match="separate migration"):
        deploy(Installation("checkmk", "checkmk", cluster), arguments, [])


def test_restore_rejects_different_image_before_touching_site(tmp_path: Path) -> None:
    cluster = Cluster()
    installation = Installation("checkmk", "checkmk", cluster)
    installation.backup(tmp_path / "backup")
    cluster.resource["spec"]["template"]["spec"]["containers"][0]["image"] = (
        "checkmk/check-mk-raw:2.4.0p43"
    )

    with pytest.raises(ValueError, match="exact image"):
        installation.restore(tmp_path / "backup", tmp_path / "safety")

    assert not (tmp_path / "safety").exists()


def test_upgrade_preserves_backup_of_original_image(tmp_path: Path) -> None:
    cluster = Cluster()
    cluster.desired["spec"]["template"]["spec"]["containers"][0]["image"] = (
        "checkmk/check-mk-raw:2.4.0p43"
    )
    arguments = argparse.Namespace(
        values=[],
        production=False,
        no_monitoring=True,
        admin_secret=None,
        upgrade=True,
        backup_dir=tmp_path / "backup",
        sync=False,
        skip_bootstrap=False,
    )

    deploy(Installation("checkmk", "checkmk", cluster), arguments, [])

    assert validate_backup(tmp_path / "backup")["image"] == "checkmk/check-mk-raw:2.4.0p42"
    assert cluster.resource["spec"]["template"]["spec"]["containers"][0]["image"].endswith("p43")
