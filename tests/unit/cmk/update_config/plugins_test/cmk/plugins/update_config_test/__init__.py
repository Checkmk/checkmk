#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""A plug-in family for the cmk-update-config tests only.

Plug-in discovery loads it like any other family, as long as this target is in the
test's runfiles. The actions do nothing, the tests only look at how they are loaded."""
