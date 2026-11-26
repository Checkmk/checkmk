#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="no-untyped-def"

import os
from pathlib import Path

import pytest

from cmk.ccc.exceptions import MKGeneralException
from cmk.utils.backup.targets import TargetId
from cmk.utils.backup.targets.local import LocalTarget
from cmk.utils.backup.utils import BACKUP_INFO_FILENAME


class TestLocalTarget:
    def test_check_ready_ok(self):
        LocalTarget(
            TargetId(""),
            {
                "path": "/",
                "is_mountpoint": False,
            },
        ).check_ready()

    @pytest.mark.parametrize(
        ["path", "expected_error_msg"],
        [
            ("/a", "not exist"),
            ("/a/", "not exist"),
            ("/a/b", "not exist"),
            ("a/b", "canonical"),
            ("/a//", "not exist"),
            ("/a//b", "not exist"),
            ("/a/.", "not exist"),
            ("/a/./b", "not exist"),
            ("/a/..", "canonical"),
            ("/a/b/../../etc/shadow", "canonical"),
        ],
    )
    def test_check_ready_error(
        self,
        monkeypatch: pytest.MonkeyPatch,
        path: Path,
        expected_error_msg: str,
    ) -> None:
        monkeypatch.setattr("os.getcwd", lambda: "/test")
        monkeypatch.setattr("os.path.islink", lambda x: False)
        with pytest.raises(
            MKGeneralException,
            match=expected_error_msg,
        ):
            LocalTarget(
                TargetId(""),
                {
                    "path": str(path),
                    "is_mountpoint": False,
                },
            ).check_ready()

    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
    def test_check_ready_inaccessible_path(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        (home / "backup").mkdir(parents=True)
        home.chmod(0o000)
        try:
            with pytest.raises(MKGeneralException, match="not accessible"):
                LocalTarget(
                    TargetId(""),
                    {
                        "path": str(home / "backup"),
                        "is_mountpoint": False,
                    },
                ).check_ready()
        finally:
            home.chmod(0o700)

    def test_check_ready_mountpoint_ok(self, tmp_path: Path) -> None:
        LocalTarget(
            TargetId(""), {"path": "/proc", "is_mountpoint": True}, site_root=tmp_path
        ).check_ready()

    def test_check_ready_mountpoint_rejects_root_filesystem(self, tmp_path: Path) -> None:
        with pytest.raises(MKGeneralException, match="root filesystem"):
            LocalTarget(
                TargetId(""), {"path": "/", "is_mountpoint": True}, site_root=tmp_path
            ).check_ready()

    def test_check_ready_mountpoint_rejects_site_filesystem(self) -> None:
        # Using procfs, as the root filesystem check would trigger first
        with pytest.raises(MKGeneralException, match="site's filesystem"):
            LocalTarget(
                TargetId(""), {"path": "/proc/sys", "is_mountpoint": True}, site_root=Path("/proc")
            ).check_ready()

    def test_list_backups_skips_unreadable_backup_info(self, tmp_path: Path) -> None:
        # Crash group 3971: an interrupted backup left an empty mkbackup.info behind
        (tmp_path / "broken").mkdir()
        (tmp_path / "broken" / BACKUP_INFO_FILENAME).write_text("")

        assert not list(
            LocalTarget(
                TargetId(""),
                {
                    "path": str(tmp_path),
                    "is_mountpoint": False,
                },
            ).list_backups()
        )
