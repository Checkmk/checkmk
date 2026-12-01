#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import subprocess
from pathlib import Path

import pytest

from cmk.flags.config import CONFIG_FILENAME, flag_names, read, site_config_file
from cmk.flags.gui import global_config
from cmk.flags.gui.global_config import (
    ConfigDomainFeatureFlags,
    ConfigGeneratorFeatureFlags,
    FEATURE_FLAGS_STAGED_FILENAME,
)
from cmk.gui.watolib.config_domain_name import ActivationContext
from cmk.gui.watolib.hosts_and_folders import FolderTree
from cmk.utils import paths


@pytest.fixture(name="config_dir")
def fixture_config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(global_config, "FEATURE_FLAGS_CONFIG_DIR", tmp_path)
    return tmp_path


def test_saving_a_flag_does_not_change_the_active_flags(config_dir: Path) -> None:
    ConfigDomainFeatureFlags().save({"exp_ai_assistant": True})

    assert not read(config_dir / CONFIG_FILENAME).exp_ai_assistant


def test_saved_flags_are_applied_before_any_domain_activates(config_dir: Path) -> None:
    domain = ConfigDomainFeatureFlags()
    domain.save({"exp_ai_assistant": True})

    domain.create_artifacts()

    assert read(config_dir / CONFIG_FILENAME).exp_ai_assistant


def test_activation_removes_the_saved_flags(config_dir: Path) -> None:
    domain = ConfigDomainFeatureFlags()
    domain.save({"exp_ai_assistant": True})

    domain.create_artifacts()

    assert not (config_dir / FEATURE_FLAGS_STAGED_FILENAME).exists()


def test_activating_without_saved_flags_keeps_the_active_flags(config_dir: Path) -> None:
    (config_dir / CONFIG_FILENAME).write_text('{"exp_ai_assistant": true}')

    ConfigDomainFeatureFlags().create_artifacts()

    assert read(config_dir / CONFIG_FILENAME).exp_ai_assistant


def test_settings_show_the_saved_flags_before_activation(config_dir: Path) -> None:
    (config_dir / CONFIG_FILENAME).write_text('{"exp_ai_assistant": false}')
    domain = ConfigDomainFeatureFlags()
    domain.save({"exp_ai_assistant": True})

    assert domain.load_full_config() == {"exp_ai_assistant": True}


def test_settings_show_the_active_flags_when_nothing_is_saved(config_dir: Path) -> None:
    (config_dir / CONFIG_FILENAME).write_text('{"exp_ai_assistant": true}')

    assert ConfigDomainFeatureFlags().load_full_config() == {"exp_ai_assistant": True}


def test_settings_do_not_show_flags_that_are_off(config_dir: Path) -> None:
    (config_dir / CONFIG_FILENAME).write_text('{"exp_ai_assistant": false}')

    assert ConfigDomainFeatureFlags().load_full_config() == {}


def test_a_new_site_stores_all_flags_with_their_defaults(
    config_dir: Path, tree: FolderTree
) -> None:
    ConfigGeneratorFeatureFlags().generate(tree)

    assert json.loads((config_dir / CONFIG_FILENAME).read_text()) == dict.fromkeys(
        flag_names(), False
    )
    assert not (config_dir / FEATURE_FLAGS_STAGED_FILENAME).exists()


class _RecordingRun:
    def __init__(self, returncode: int = 0, stdout: str = "") -> None:
        self.commands: list[list[str]] = []
        self._returncode = returncode
        self._stdout = stdout

    def __call__(
        self,
        args: list[str],
        **kwargs: object,  # noqa: ARG002
    ) -> subprocess.CompletedProcess[str]:
        self.commands.append(args)
        return subprocess.CompletedProcess(args, self._returncode, stdout=self._stdout)


@pytest.fixture(name="run")
def fixture_run(monkeypatch: pytest.MonkeyPatch) -> _RecordingRun:
    run = _RecordingRun()
    monkeypatch.setattr(subprocess, "run", run)
    return run


def _activate(domain: ConfigDomainFeatureFlags) -> list[str]:
    domain.create_artifacts()
    return domain.activate(ctx=ActivationContext())


@pytest.mark.usefixtures("config_dir")
def test_activating_a_changed_flag_restarts_the_site(run: _RecordingRun) -> None:
    domain = ConfigDomainFeatureFlags()
    domain.save({"exp_ai_assistant": True})

    _activate(domain)

    assert run.commands == [["omd", "restart"]]


@pytest.mark.usefixtures("config_dir")
def test_activating_unchanged_flags_does_not_restart_the_site(run: _RecordingRun) -> None:
    domain = ConfigDomainFeatureFlags()
    domain.save({"exp_ai_assistant": True})
    _activate(domain)

    _activate(domain)

    assert run.commands == [["omd", "restart"]]


@pytest.mark.usefixtures("config_dir")
def test_activating_default_flags_on_a_site_without_flags_does_not_restart_the_site(
    run: _RecordingRun,
) -> None:
    domain = ConfigDomainFeatureFlags()
    domain.save({})

    _activate(domain)

    assert not run.commands


@pytest.mark.usefixtures("config_dir")
def test_switching_flags_explicitly_off_on_a_site_without_flags_does_not_restart_the_site(
    run: _RecordingRun,
) -> None:
    domain = ConfigDomainFeatureFlags()
    domain.save(dict.fromkeys(flag_names(), False))

    _activate(domain)

    assert not run.commands


@pytest.mark.usefixtures("config_dir")
def test_a_failed_restart_is_reported_as_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", _RecordingRun(returncode=1, stdout="restart failed"))
    domain = ConfigDomainFeatureFlags()
    domain.save({"exp_ai_assistant": True})

    assert _activate(domain) == ["restart failed"]


def test_the_site_flag_file_is_the_active_file_of_the_gui() -> None:
    assert site_config_file(paths.omd_root) == paths.default_config_dir / CONFIG_FILENAME
