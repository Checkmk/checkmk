#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from omdlib.update_check import (
    check_update_possible,
    ConfirmEdition,
    ConfirmVersion,
    ConflictResolution,
    IgnoreVersionsIncompatible,
)


@pytest.mark.parametrize(
    "from_version",
    [
        pytest.param("3.0.0-beta.1.ultimate", id="known newer version"),
        pytest.param("3.0.0-alpha.1.ultimate", id="unknown newer version"),
    ],
)
def test_downgrade_refused(from_version: str) -> None:
    with pytest.raises(SystemExit, match="which is not supported"):
        check_update_possible(
            "ultimate",
            "ultimate",
            from_version,
            "2.5.0p1.ultimate",
            "site",
            ConflictResolution(
                confirm_version=ConfirmVersion.INSTALL,
                confirm_edition=ConfirmEdition.INSTALL,
            ),
        )


@pytest.mark.parametrize(
    "from_version",
    [
        pytest.param("3.0.0-beta.1.ultimate", id="known newer version"),
        pytest.param("3.0.0-alpha.1.ultimate", id="unknown newer version"),
    ],
)
def test_downgrade_forced(from_version: str) -> None:
    check_update_possible(
        "ultimate",
        "ultimate",
        from_version,
        "2.5.0p1.ultimate",
        "site",
        ConflictResolution(
            confirm_version=ConfirmVersion.INSTALL,
            confirm_edition=ConfirmEdition.INSTALL,
            ignore_versions_incompatible=IgnoreVersionsIncompatible.INSTALL,
        ),
    )
