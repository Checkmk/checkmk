#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import logging
from pathlib import Path

import pytest

import cmk.utils.paths
from cmk.flags.config import CONFIG_FILENAME, flag_names, read
from cmk.flags.descriptions import DeprecatedFeature, ExperimentalFeature
from cmk.flags.gui import global_config
from cmk.flags.gui.global_config import ConfigDomainFeatureFlags
from cmk.plugins.checkmk.update_config.migrate_snmp_backend_values import (
    update_action_migrate_snmp_backend_values,
)
from cmk.rulesets.v1 import Help, Title
from cmk.update_config.plugins.actions import (  # noqa: F401
    feature_flags,
    global_settings,
)
from cmk.update_config.registry import update_action_registry

LOGGER = logging.getLogger("test")


@pytest.fixture
def _feature_flags_config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(global_config, "FEATURE_FLAGS_CONFIG_DIR", tmp_path)


@pytest.mark.parametrize(
    "filename",
    [
        pytest.param(CONFIG_FILENAME, id="active"),
        pytest.param(global_config.FEATURE_FLAGS_STAGED_FILENAME, id="staged"),
    ],
)
@pytest.mark.usefixtures("request_context", "_feature_flags_config_dir")
def test_removes_flags_that_no_longer_exist(tmp_path: Path, filename: str) -> None:
    config_file = tmp_path / filename
    config_file.write_text(
        json.dumps({"already_removed_flag": True, **dict.fromkeys(flag_names(), True)})
    )

    update_action_registry["feature_flags"](LOGGER, debug=True)

    assert json.loads(config_file.read_text()) == dict.fromkeys(flag_names(), True)


@pytest.mark.usefixtures("request_context", "_feature_flags_config_dir")
def test_resets_unreadable_config_file_to_defaults(tmp_path: Path) -> None:
    config_file = tmp_path / CONFIG_FILENAME
    config_file.write_text("not json")

    update_action_registry["feature_flags"](LOGGER, debug=True)

    assert json.loads(config_file.read_text()) == dict.fromkeys(flag_names(), False)


@pytest.mark.usefixtures("request_context", "_feature_flags_config_dir")
def test_creates_the_active_file_with_all_flags(tmp_path: Path) -> None:
    update_action_registry["feature_flags"](LOGGER, debug=True)

    assert sorted(p.name for p in tmp_path.iterdir()) == [CONFIG_FILENAME]
    assert json.loads((tmp_path / CONFIG_FILENAME).read_text()) == dict.fromkeys(
        flag_names(), False
    )


@pytest.mark.usefixtures("request_context", "_feature_flags_config_dir")
def test_adds_newly_declared_flags(tmp_path: Path) -> None:
    (config_file := tmp_path / CONFIG_FILENAME).write_text("{}")

    update_action_registry["feature_flags"](LOGGER, debug=True)

    assert set(json.loads(config_file.read_text())) == flag_names()


@pytest.mark.parametrize(
    ("old_name", "new_name"),
    [
        pytest.param("release_flag.json", CONFIG_FILENAME, id="active"),
        pytest.param(
            "_pending_release_flag.json",
            global_config.FEATURE_FLAGS_STAGED_FILENAME,
            id="staged",
        ),
    ],
)
@pytest.mark.usefixtures("request_context", "_feature_flags_config_dir")
def test_moves_pre_3_0_files_to_their_new_names(
    tmp_path: Path, old_name: str, new_name: str
) -> None:
    (tmp_path / old_name).write_text('{"exp_ai_assistant": true}')

    update_action_registry["feature_flags"](LOGGER, debug=True)

    assert sorted(p.name for p in tmp_path.iterdir()) == sorted({new_name, CONFIG_FILENAME})
    assert json.loads((tmp_path / new_name).read_text()) == {
        **dict.fromkeys(flag_names(), False),
        "exp_ai_assistant": True,
    }


@pytest.mark.parametrize(
    ("old_name", "new_name"),
    [
        pytest.param("release_flag.json", CONFIG_FILENAME, id="active"),
        pytest.param(
            "_pending_release_flag.json",
            global_config.FEATURE_FLAGS_STAGED_FILENAME,
            id="staged",
        ),
    ],
)
@pytest.mark.usefixtures("request_context", "_feature_flags_config_dir")
def test_keeps_the_new_file_when_the_pre_3_0_file_also_exists(
    tmp_path: Path, old_name: str, new_name: str
) -> None:
    (tmp_path / old_name).write_text('{"exp_ai_assistant": true}')
    (tmp_path / new_name).write_text("{}")

    update_action_registry["feature_flags"](LOGGER, debug=True)

    assert sorted(p.name for p in tmp_path.iterdir()) == sorted({new_name, CONFIG_FILENAME})
    assert json.loads((tmp_path / new_name).read_text()) == dict.fromkeys(flag_names(), False)


@pytest.mark.usefixtures("request_context", "_feature_flags_config_dir")
def test_moved_files_survive_the_actions_resaving_all_config_domains(tmp_path: Path) -> None:
    # A legacy value, so that migrate_snmp_backend_values re-saves all config domains
    wato_dir = cmk.utils.paths.default_config_dir / "conf.d" / "wato"
    wato_dir.mkdir(parents=True, exist_ok=True)
    (wato_dir / "global.mk").write_text("snmp_backend_default = 'pysnmp'\n")
    (tmp_path / "release_flag.json").write_text('{"exp_ai_assistant": true}')
    (tmp_path / "_pending_release_flag.json").write_text('{"exp_ai_assistant": false}')
    actions = sorted(
        (
            update_action_migrate_snmp_backend_values,
            *(update_action_registry[name] for name in ("global_settings", "feature_flags")),
        ),
        key=lambda action: action.sort_index,
    )

    for action in actions:
        action(LOGGER, debug=True)

    assert json.loads((tmp_path / CONFIG_FILENAME).read_text()) == {
        **dict.fromkeys(flag_names(), False),
        "exp_ai_assistant": True,
    }
    assert json.loads(
        (tmp_path / global_config.FEATURE_FLAGS_STAGED_FILENAME).read_text()
    ) == dict.fromkeys(flag_names(), False)


# The tests below call update_declared_flags directly, not the update action:
# features() declares no deprecated feature yet.
_DEPRECATED = DeprecatedFeature(ticket="CMK-00000", title=Title("Old"), help=Help("Old."))
_EXPERIMENTAL = ExperimentalFeature(ticket="CMK-00000", title=Title("New"), help=Help("New."))


@pytest.mark.usefixtures("_feature_flags_config_dir")
def test_an_existing_site_keeps_a_newly_deprecated_feature(tmp_path: Path) -> None:
    (config_file := tmp_path / CONFIG_FILENAME).write_text("{}")

    ConfigDomainFeatureFlags().update_declared_flags({"exp_ai_assistant": _DEPRECATED})

    assert read(config_file).exp_ai_assistant


@pytest.mark.usefixtures("_feature_flags_config_dir")
def test_an_existing_site_without_flag_file_keeps_a_newly_deprecated_feature(
    tmp_path: Path,
) -> None:
    ConfigDomainFeatureFlags().update_declared_flags({"exp_ai_assistant": _DEPRECATED})

    assert read(tmp_path / CONFIG_FILENAME).exp_ai_assistant


@pytest.mark.usefixtures("_feature_flags_config_dir")
def test_a_deprecated_feature_switched_off_stays_off(tmp_path: Path) -> None:
    (config_file := tmp_path / CONFIG_FILENAME).write_text('{"exp_ai_assistant": false}')

    ConfigDomainFeatureFlags().update_declared_flags({"exp_ai_assistant": _DEPRECATED})

    assert not read(config_file).exp_ai_assistant


@pytest.mark.usefixtures("_feature_flags_config_dir")
def test_pending_changes_keep_a_newly_deprecated_feature(tmp_path: Path) -> None:
    (tmp_path / CONFIG_FILENAME).write_text("{}")
    (staged := tmp_path / global_config.FEATURE_FLAGS_STAGED_FILENAME).write_text("{}")

    ConfigDomainFeatureFlags().update_declared_flags({"exp_ai_assistant": _DEPRECATED})

    assert read(staged).exp_ai_assistant


@pytest.mark.usefixtures("_feature_flags_config_dir")
def test_a_newly_declared_flag_of_another_stage_is_off(tmp_path: Path) -> None:
    (config_file := tmp_path / CONFIG_FILENAME).write_text("{}")

    ConfigDomainFeatureFlags().update_declared_flags({"exp_ai_assistant": _EXPERIMENTAL})

    assert not read(config_file).exp_ai_assistant
