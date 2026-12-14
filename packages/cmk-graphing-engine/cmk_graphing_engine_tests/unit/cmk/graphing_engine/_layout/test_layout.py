#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence
from dataclasses import dataclass

import pytest

from cmk.graphing_engine import (
    AreaLayout,
    AutoPrecision,
    Curve,
    CurveAttributes,
    CurveLayout,
    DecimalNotation,
    evaluate_graphs,
    EvaluatedGraph,
    EvaluatedQuantity,
    EvaluationContext,
    Graph,
    LineLayout,
    QuantityProtocol,
    Unit,
)
from cmk_graphing_engine_tests.unit._fixtures import _TR, FakeRRDFetchData, make_time_series

_UNIT = Unit(notation=DecimalNotation(""), precision=AutoPrecision(2))


@dataclass(frozen=True)
class _Series:
    """A source that yields one series per given label, as a query over several services does."""

    labels: Sequence[str]
    fanned: bool

    def kind(self) -> str:
        return "series"

    def ident(self) -> str:
        return f"series({','.join(self.labels)})"

    def children(self) -> Sequence[QuantityProtocol]:
        return ()

    def evaluate(self, _context: EvaluationContext) -> Sequence[EvaluatedQuantity]:
        return [
            EvaluatedQuantity(
                value=1.0,
                time_series=make_time_series(1.0, 1.0, 1.0),
                label_macros={"$SERIES_ID$": label},
                fanned=self.fanned,
            )
            for label in self.labels
        ]


def _curve(layout: CurveLayout, *labels: str) -> Curve:
    return Curve(
        quantity=_Series(labels, fanned=True),
        attributes=CurveAttributes(title="", unit=_UNIT, color="#000000"),
        layout=layout,
    )


def _single_line_curve(layout: CurveLayout, label: str) -> Curve:
    return Curve(
        quantity=_Series((label,), fanned=False),
        attributes=CurveAttributes(title=label, unit=_UNIT, color="#000000"),
        layout=layout,
    )


def _evaluated(*curves: Curve) -> EvaluatedGraph:
    [evaluated] = evaluate_graphs(
        time_range=_TR,
        graphs=[Graph(name="g", title="g", kind="test", curves=curves)],
        fetch_data=FakeRRDFetchData(),
    )
    return evaluated


def _stacks(evaluated: EvaluatedGraph) -> list[tuple[list[str], bool]]:
    return [
        ([member.attributes.title for member in stack.members], stack.inverse)
        for stack in evaluated.stacks
    ]


_ON_PREVIOUS = AreaLayout(base="previous_area", inverse=False)
_ON_PREVIOUS_MIRRORED = AreaLayout(base="previous_area", inverse=True)
_FROM_ZERO = AreaLayout(base="zero", inverse=False)
_LINE = LineLayout(inverse=False)


def test_the_series_of_a_curve_built_on_the_previous_area_stack_on_each_other() -> None:
    evaluated = _evaluated(_curve(_ON_PREVIOUS, "a1", "a2"))

    assert _stacks(evaluated) == [(["a1", "a2"], False)]


def test_a_curve_built_on_the_previous_area_stacks_onto_the_curve_before_it() -> None:
    evaluated = _evaluated(_curve(_ON_PREVIOUS, "a"), _curve(_ON_PREVIOUS, "b"))

    assert _stacks(evaluated) == [(["a", "b"], False)]


def test_each_side_builds_on_its_own_previous_area() -> None:
    evaluated = _evaluated(
        _curve(_ON_PREVIOUS, "up"),
        _curve(_ON_PREVIOUS_MIRRORED, "down"),
        _curve(_ON_PREVIOUS, "up2"),
    )

    assert _stacks(evaluated) == [(["up", "up2"], False), (["down"], True)]


def test_a_line_is_never_the_base_of_an_area() -> None:
    evaluated = _evaluated(_curve(_ON_PREVIOUS, "a"), _curve(_LINE, "l"), _curve(_ON_PREVIOUS, "b"))

    assert _stacks(evaluated) == [(["a", "b"], False)]
    assert [line.curve.attributes.title for line in evaluated.lines] == ["l"]


def test_each_series_of_a_curve_that_starts_at_zero_fills_from_zero() -> None:
    evaluated = _evaluated(_curve(_ON_PREVIOUS, "a"), _curve(_FROM_ZERO, "b1", "b2"))

    assert _stacks(evaluated) == [(["a"], False), (["b1"], False), (["b2"], False)]


@pytest.mark.parametrize(
    "labels", [pytest.param(["a1"], id="one series"), pytest.param(["a1", "a2"], id="two series")]
)
def test_an_area_built_on_the_previous_area_starts_at_zero_after_a_fanned_out_area(
    labels: Sequence[str],
) -> None:
    evaluated = _evaluated(
        _curve(_FROM_ZERO, *labels), _curve(_ON_PREVIOUS, "b"), _curve(_ON_PREVIOUS, "c")
    )

    assert _stacks(evaluated) == [*(([label], False) for label in labels), (["b", "c"], False)]


def test_an_area_built_on_the_previous_area_stacks_onto_a_single_line_area() -> None:
    evaluated = _evaluated(_single_line_curve(_FROM_ZERO, "a"), _curve(_ON_PREVIOUS, "b"))

    assert _stacks(evaluated) == [(["a", "b"], False)]


def test_a_curve_without_series_leaves_the_previous_area_as_it_is() -> None:
    evaluated = _evaluated(_curve(_ON_PREVIOUS, "a"), _curve(_FROM_ZERO), _curve(_ON_PREVIOUS, "c"))

    assert _stacks(evaluated) == [(["a", "c"], False)]


def test_the_stacks_keep_the_order_they_open_in() -> None:
    evaluated = _evaluated(_curve(_ON_PREVIOUS_MIRRORED, "down"), _curve(_ON_PREVIOUS, "up"))

    assert _stacks(evaluated) == [(["down"], True), (["up"], False)]
