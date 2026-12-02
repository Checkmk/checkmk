#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.flags.config import flag_names
from tests.testlib.system.feature_flags import FLAGS


# Type checking ensures that FLAGS has a property per declared flag, but not that the
# property returns the right name.
@pytest.mark.parametrize("name", sorted(flag_names()))
def test_flags_names_each_flag_by_its_own_name(name: str) -> None:
    assert getattr(FLAGS, name) == name
