#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path
from typing import Final

import pytest

from tests.testlib.system.site import Site

EXPECTED_EXECUTABLES: Final = ["msiinfo", "msibuild", "lcab"]


@pytest.mark.parametrize("executable", EXPECTED_EXECUTABLES)
def test_executables(site: Site, executable: Path) -> None:
    p = site.path("bin") / executable
    assert p.exists(), f"path: '{p}' exe: '{executable}'"
