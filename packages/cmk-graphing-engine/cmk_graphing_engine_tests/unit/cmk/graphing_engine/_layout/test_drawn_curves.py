#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterable

from cmk.graphing_engine import (
    AutoPrecision,
    CurveAttributes,
    DecimalNotation,
    drawn_curves,
    DrawnCurve,
    EvaluatedCurve,
    EvaluatedLine,
    EvaluatedStack,
    TimeRange,
    TimeSeries,
    Unit,
)

_UNIT = Unit(notation=DecimalNotation(""), precision=AutoPrecision(2))


def _curve(name: str) -> EvaluatedCurve:
    return EvaluatedCurve(
        id=name,
        attributes=CurveAttributes(title=name, unit=_UNIT, color="#111111"),
        value=None,
        time_series=TimeSeries(time_range=TimeRange(start=0, end=10, step=10), values=[None]),
    )


def _drawn(
    curves: Iterable[DrawnCurve[EvaluatedCurve]],
) -> list[tuple[str, str, bool, str | None]]:
    return [
        (
            drawn.curve.attributes.title,
            drawn.line_type,
            drawn.inverse,
            drawn.stack,
        )
        for drawn in curves
    ]


def test_the_curve_that_opens_a_stack_is_the_area_and_the_rest_pile_onto_it() -> None:
    stacks = [EvaluatedStack(members=[_curve("a"), _curve("b")], inverse=False)]
    lines = [EvaluatedLine(curve=_curve("c"), inverse=False)]

    assert _drawn(drawn_curves(stacks, lines)) == [
        ("a", "area", False, "stack-0"),
        ("b", "stack", False, "stack-0"),
        ("c", "line", False, None),
    ]


def test_a_mirrored_stack_and_line_report_their_mirroring() -> None:
    stacks = [EvaluatedStack(members=[_curve("a")], inverse=True)]
    lines = [EvaluatedLine(curve=_curve("b"), inverse=True)]

    assert _drawn(drawn_curves(stacks, lines)) == [
        ("a", "area", True, "stack-0"),
        ("b", "line", True, None),
    ]


def test_every_stack_gets_its_own_identifier() -> None:
    stacks = [
        EvaluatedStack(members=[_curve("a")], inverse=False),
        EvaluatedStack(members=[_curve("b")], inverse=False),
    ]

    assert [drawn.stack for drawn in drawn_curves(stacks, [])] == ["stack-0", "stack-1"]
