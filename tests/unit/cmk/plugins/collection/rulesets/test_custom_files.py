#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

import pytest

from cmk.plugins.collection.rulesets.custom_files import custom_folder_choices, migrate


@pytest.mark.parametrize(
    "value, expected",
    [
        (["pkg_1", "pkg_2"], {"folders": ["pkg_1", "pkg_2"]}),
        ([], {"folders": []}),
        ({"folders": ["pkg_1"]}, {"folders": ["pkg_1"]}),
        ({"folders": []}, {"folders": []}),
    ],
)
def test_migrate(value: object, expected: object) -> None:
    assert migrate(value) == expected


def test_migrate_invalid() -> None:
    with pytest.raises(ValueError):
        migrate("invalid")


def test_custom_folder_choices_offers_existing_folders(tmp_path: Path) -> None:
    (tmp_path / "windows").mkdir()
    (tmp_path / "linux-local").mkdir()
    (tmp_path / "not_a_folder").touch()

    assert [choice.name for choice in custom_folder_choices(tmp_path)] == [
        "linux-local",
        "windows",
    ]


def test_custom_folder_choices_without_custom_dir(tmp_path: Path) -> None:
    assert not custom_folder_choices(tmp_path / "custom")
