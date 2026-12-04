#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.graphing_engine import (
    AreaLayout,
    AutoPrecision,
    Constant,
    Curve,
    CurveAttributes,
    CurveLayout,
    DecimalNotation,
    Graph,
    LineLayout,
    Unit,
)

_UNIT = Unit(notation=DecimalNotation(""), precision=AutoPrecision(2))


def _curve(title: str, layout: CurveLayout) -> Curve:
    return Curve(
        quantity=Constant(1.0),
        attributes=CurveAttributes(title=title, unit=_UNIT, color="#000000"),
        layout=layout,
    )


def test_the_draw_order_lists_the_stacks_as_they_open_and_then_the_lines() -> None:
    graph = Graph(
        name="g",
        title="g",
        kind="test",
        curves=[
            _curve("line", LineLayout(inverse=False)),
            _curve("up", AreaLayout(base="previous_area", inverse=False)),
            _curve("down", AreaLayout(base="previous_area", inverse=True)),
            _curve("up2", AreaLayout(base="previous_area", inverse=False)),
        ],
    )

    assert [curve.attributes.title for curve in graph.curves_in_draw_order()] == [
        "up",
        "up2",
        "down",
        "line",
    ]
