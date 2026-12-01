#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The GUI↔daemon contract of the object defaults' templates, pinned end to end.

The GUI's config domain saves the object defaults to ``maps.d/wato/global.mk``;
the daemon reads their templates back to know whether states have to carry
labels. Both sides go through ``ObjectDefaultTemplates``, and this test writes
with the real domain and reads with the real daemon loader.
"""

from pathlib import Path

import pytest

import cmk.utils.paths
from cmk.maps.backend.core.config import settings as daemon_settings
from cmk.maps.backend.integrations import checkmk_globals
from cmk.maps.gui._config_domain import CONFIG_VAR_OBJECT_DEFAULTS, ConfigDomainMaps
from cmk.maps.shared.config_vars import ObjectDefaultTemplates


@pytest.fixture(name="shared_omd_root")
def fixture_shared_omd_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the GUI's config domain and the daemon reader at the same files."""
    monkeypatch.setattr(cmk.utils.paths, "default_config_dir", tmp_path / "etc" / "check_mk")
    monkeypatch.setattr(daemon_settings, "checkmk_omd_root", str(tmp_path))


@pytest.mark.usefixtures("shared_omd_root")
def test_the_daemon_reads_the_templates_the_gui_saved() -> None:
    ConfigDomainMaps().save(
        {
            CONFIG_VAR_OBJECT_DEFAULTS: {
                "icon_size": 30,
                "label_template": "{{label:cmk/site}}",
                "hover_template": "",
            }
        }
    )

    assert checkmk_globals.global_templates() == ObjectDefaultTemplates(
        label_template="{{label:cmk/site}}"
    )


@pytest.mark.usefixtures("shared_omd_root")
def test_a_site_without_object_defaults_has_no_templates() -> None:
    assert checkmk_globals.global_templates() == ObjectDefaultTemplates()
