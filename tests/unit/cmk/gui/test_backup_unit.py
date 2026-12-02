#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import subprocess
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import pytest
import time_machine

import cmk.utils.paths
from cmk.backup.gui.handler import BackupConfig, BackupTargetLocal, Job, ModeEditBackupJob
from cmk.backup.gui.pages import ModeBackupEditKey, ModeBackupRestore
from cmk.backup.utils.config import CMASystemConfig, Config, SiteConfig
from cmk.backup.utils.job import JobConfig, JobState
from cmk.backup.utils.targets import TargetId
from cmk.backup.utils.targets.config import LocalTargetConfig, TargetConfig
from cmk.ccc.user import UserId
from cmk.ccc.version import Edition
from cmk.crypto.password import Password
from cmk.gui.config import Config as GUIConfig
from cmk.gui.exceptions import MKUserError
from cmk.gui.http import request
from cmk.gui.logged_in import user
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions


@pytest.mark.usefixtures("request_context")
def test_backup_key_create_web(monkeypatch: pytest.MonkeyPatch, test_edition: Edition) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "id", UserId("dingdöng"))
        store_path = cmk.utils.paths.default_config_dir / "backup_keys.mk"

        assert not store_path.exists()
        mode = ModeBackupEditKey(
            test_edition,
            PageContext(
                config=GUIConfig(),
                request=request,
                transactions=transactions,
                session=session,
                user_permissions=UserPermissions.from_config(GUIConfig(), all_permissions()),
            ),
        )

        # First create a backup key
        mode._create_key(  # noqa: SLF001
            alias="älias", passphrase=Password("passphra$e"), use_git=False, default_key_size=1024
        )

        assert store_path.exists()

        # Then test key existence
        test_mode = ModeBackupEditKey(
            test_edition,
            PageContext(
                config=GUIConfig(),
                request=request,
                transactions=transactions,
                session=session,
                user_permissions=UserPermissions.from_config(GUIConfig(), all_permissions()),
            ),
        )
        keys = test_mode.key_store.load()
        assert len(keys) == 1

        assert store_path.exists()
        store_path.unlink()


def test_backup_target_choices_with_hyphenated_ident(tmp_path: Path) -> None:
    """Regression test for CMK-32749: backup target IDs with hyphens must not raise ValueError.

    Before the fix, SingleChoiceElement validated that 'name' was a valid Python identifier,
    causing a crash when editing jobs whose target ident contained a hyphen (e.g. 'backup-local').
    """
    remote: LocalTargetConfig = ("local", {"path": "foo", "is_mountpoint": False})
    target_config: TargetConfig = {
        "title": "Local backup",
        "remote": remote,
    }
    raw_config = Config(
        site=SiteConfig(
            targets={TargetId("backup-local"): target_config},
            jobs={},
        ),
        cma_system=CMASystemConfig(targets={}),
        path_site=tmp_path / "backup.mk",
    )
    backup_config = BackupConfig(raw_config)

    # Must not raise ValueError
    choices = ModeEditBackupJob.backup_target_choices(backup_config)

    assert len(choices) == 1
    assert choices[0].name == "backup-local"


@pytest.fixture(name="backup_config")
def fixture_backup_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackupConfig:
    def fake_run(args: Sequence[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    (cmk.utils.paths.omd_root / "etc/cron.d").mkdir(parents=True, exist_ok=True)
    return BackupConfig(
        Config(
            site=SiteConfig(targets={}, jobs={}),
            cma_system=CMASystemConfig(targets={}),
            path_site=tmp_path / "backup.mk",
        )
    )


def _daily_job_config(disabled: bool) -> JobConfig:
    return {
        "title": "My job",
        "encrypt": None,
        "target": TargetId("local"),
        "compress": False,
        "schedule": {"disabled": disabled, "period": "day", "timeofday": [(2, 0)]},
        "no_history": False,
    }


def test_add_job_updates_next_schedule_of_reenabled_job(backup_config: BackupConfig) -> None:
    job = Job("myjob", _daily_job_config(disabled=False))
    state_path = job.state_file_path()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        JobState(
            state="finished", started=0.0, output="", success=True, next_schedule="disabled"
        ).model_dump_json()
    )

    with time_machine.travel(datetime(2026, 1, 1, 12, 0).astimezone(), tick=False):
        backup_config.add_job(job)

    assert job.state().next_schedule == datetime(2026, 1, 2, 2, 0).timestamp()


def test_add_new_job_creates_no_state_file(backup_config: BackupConfig) -> None:
    job = Job("myjob", _daily_job_config(disabled=False))

    backup_config.add_job(job)

    assert not job.state_file_path().exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_local_target_without_search_permission_reports_write_error(tmp_path: Path) -> None:
    target_dir = tmp_path / "backup"
    target_dir.mkdir()
    target_dir.chmod(0o600)
    try:
        with pytest.raises(MKUserError, match="Failed to write to the configured directory"):
            BackupTargetLocal({"path": str(target_dir), "is_mountpoint": False}).validate()
    finally:
        target_dir.chmod(0o700)


@pytest.mark.usefixtures("request_context")
@pytest.mark.parametrize(
    "edition, mentions_data_backend",
    [
        pytest.param(Edition.ULTIMATE, True, id="ultimate"),
        pytest.param(Edition.PRO, False, id="pro"),
        pytest.param(Edition.COMMUNITY, False, id="community"),
    ],
)
def test_site_restore_page_mentions_data_backend_where_shipped(
    edition: Edition, mentions_data_backend: bool
) -> None:
    config = GUIConfig()
    mode = ModeBackupRestore(
        edition,
        PageContext(
            config=config,
            request=request,
            transactions=transactions,
            session=session,
            user_permissions=UserPermissions.from_config(config, all_permissions()),
        ),
    )

    with output_funnel.plugged():
        mode.page(config)
        page = output_funnel.drain()

    assert ("data backend" in page) is mentions_data_backend
