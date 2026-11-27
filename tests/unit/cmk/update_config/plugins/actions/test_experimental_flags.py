#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import logging
from pathlib import Path

import pytest

from cmk.flags.config import CONFIG_FILENAME, flag_names
from cmk.flags.gui import global_config
from cmk.update_config.plugins.actions import experimental_flags  # noqa: F401
from cmk.update_config.registry import update_action_registry

LOGGER = logging.getLogger("test")


@pytest.fixture
def _experimental_flags_config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(global_config, "EXPERIMENTAL_FLAGS_CONFIG_DIR", tmp_path)


@pytest.mark.parametrize(
    "filename",
    [
        pytest.param(CONFIG_FILENAME, id="active"),
        pytest.param(global_config.EXPERIMENTAL_FLAGS_STAGED_FILENAME, id="staged"),
    ],
)
@pytest.mark.usefixtures("request_context", "_experimental_flags_config_dir")
def test_removes_flags_that_no_longer_exist(tmp_path: Path, filename: str) -> None:
    config_file = tmp_path / filename
    config_file.write_text(
        json.dumps({"already_removed_flag": True, **dict.fromkeys(flag_names(), True)})
    )

    update_action_registry["experimental_flags"](LOGGER, debug=True)

    assert json.loads(config_file.read_text()) == dict.fromkeys(flag_names(), True)


@pytest.mark.usefixtures("request_context", "_experimental_flags_config_dir")
def test_resets_unreadable_config_file_to_defaults(tmp_path: Path) -> None:
    config_file = tmp_path / CONFIG_FILENAME
    config_file.write_text("not json")

    update_action_registry["experimental_flags"](LOGGER, debug=True)

    assert json.loads(config_file.read_text()) == dict.fromkeys(flag_names(), False)


@pytest.mark.usefixtures("request_context", "_experimental_flags_config_dir")
def test_does_not_create_config_files_when_missing(tmp_path: Path) -> None:
    update_action_registry["experimental_flags"](LOGGER, debug=True)

    assert not list(tmp_path.iterdir())
