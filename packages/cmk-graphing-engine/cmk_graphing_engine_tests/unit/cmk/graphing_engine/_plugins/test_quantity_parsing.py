#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The quantity layer of the plug-in API, shared by graphs and perfometers."""

import pytest

from cmk.graphing.v1 import metrics as metrics_v1
from cmk.graphing.v2_unstable import metrics as metrics_v2_unstable
from cmk.graphing_engine import ScalarKind
from cmk.graphing_engine._plugins._quantity_parsing import scalar_kind_of
from cmk.graphing_engine._plugins._types import ApiScalar


@pytest.mark.parametrize(
    "scalar, expected",
    [
        pytest.param(metrics_v1.WarningOf("a"), ScalarKind.WARNING, id="warning"),
        pytest.param(metrics_v1.CriticalOf("a"), ScalarKind.CRITICAL, id="critical"),
        pytest.param(
            metrics_v2_unstable.LowerWarningOf("a"), ScalarKind.LOWER_WARNING, id="lower warning"
        ),
        pytest.param(
            metrics_v2_unstable.LowerCriticalOf("a"), ScalarKind.LOWER_CRITICAL, id="lower critical"
        ),
        pytest.param(
            metrics_v1.MinimumOf("a", color=metrics_v1.Color.BLUE), ScalarKind.MINIMUM, id="minimum"
        ),
        pytest.param(
            metrics_v1.MaximumOf("a", color=metrics_v1.Color.BLUE), ScalarKind.MAXIMUM, id="maximum"
        ),
    ],
)
def test_scalar_kind_of(scalar: ApiScalar, expected: ScalarKind) -> None:
    assert scalar_kind_of(scalar) == expected
