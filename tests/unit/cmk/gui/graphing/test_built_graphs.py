#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.graphing_engine import (
    AreaLayout,
    AutoPrecision,
    Curve,
    CurveAttributes,
    CurveLayout,
    DecimalNotation,
    Graph,
    HostName,
    LineLayout,
    MetricName,
    NonConvertibleUnit,
    RRDMetric,
    ServiceName,
    Unit,
)
from cmk.gui.graphing import BuiltGraph

_STACK_UNIT = Unit(notation=DecimalNotation("s"), precision=AutoPrecision(2))
_LINE_UNIT = Unit(notation=DecimalNotation("l"), precision=AutoPrecision(2))


def _curve(unit: Unit, layout: CurveLayout) -> Curve:
    return Curve(
        quantity=RRDMetric(
            host_name=HostName("h"), service_name=ServiceName("svc"), metric_name=MetricName("m")
        ),
        attributes=CurveAttributes(title="m", unit=unit, color="#111111"),
        layout=layout,
    )


def _graph(*curves: Curve) -> Graph:
    return Graph(name="g", title="g", kind="test", curves=list(curves))


def test_the_unit_the_graph_names_wins_over_its_curves() -> None:
    named = NonConvertibleUnit(notation=DecimalNotation("n"), precision=AutoPrecision(2))
    built = BuiltGraph(
        graph=_graph(_curve(_LINE_UNIT, LineLayout(inverse=False))),
        specification=None,
        y_axis_unit=named,
    )

    assert built.resolved_y_axis_unit() == named


def test_an_unnamed_unit_is_the_one_of_the_first_drawn_curve() -> None:
    built = BuiltGraph(
        graph=_graph(
            _curve(_LINE_UNIT, LineLayout(inverse=False)),
            _curve(_STACK_UNIT, AreaLayout(base="previous_area", inverse=False)),
        ),
        specification=None,
    )

    assert built.resolved_y_axis_unit() == _STACK_UNIT


def test_a_graph_without_curves_has_no_unit() -> None:
    built = BuiltGraph(graph=_graph(), specification=None)

    assert built.resolved_y_axis_unit() is None
