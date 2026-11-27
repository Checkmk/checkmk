#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest


def test_reads_no_config_file(pytestconfig: pytest.Config) -> None:
    assert pytestconfig.inipath is None or not pytestconfig.inipath.is_file()
