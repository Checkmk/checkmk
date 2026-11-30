#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# Skips itself on import on purpose, see test_doctest_runner.py.

import unittest

raise unittest.SkipTest("not on this system")
