#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from tests.testlib.system.site import Site

# Undeclared on purpose, so that the test does not change as flags come and go.
_UNDECLARED_FLAG = "exp_not_declared"


def test_cmk_flags_reports_an_undeclared_flag(site: Site) -> None:
    # Init scripts call the command by name, so it has to be on the PATH of the site.
    p = site.run(["cmk-flags", "enabled", _UNDECLARED_FLAG], check=False)

    assert p.returncode == 2
    assert _UNDECLARED_FLAG in p.stderr
