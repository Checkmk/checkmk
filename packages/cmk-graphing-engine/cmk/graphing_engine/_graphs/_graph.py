#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import itertools
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from cmk.graphing_engine._data._units import CurveAttributes
from cmk.graphing_engine._layout._layout import (
    AreaLayout,
    AreaSeries,
    CurveLayout,
    LineLayout,
    stacks_of,
)
from cmk.graphing_engine._quantities._quantity import fetch_leaves, MetricProtocol, QuantityProtocol

type Bound = int | float | QuantityProtocol


@dataclass(frozen=True, kw_only=True)
class Curve:
    quantity: QuantityProtocol
    attributes: CurveAttributes
    layout: CurveLayout
    source_id: str | None = None


@dataclass(frozen=True)
class MinimalRange:
    lower: Bound | None
    upper: Bound | None


@dataclass(frozen=True)
class FixedRange:
    lower: Bound | None
    upper: Bound | None


type VerticalRange = MinimalRange | FixedRange


@dataclass(frozen=True)
class Region:
    lower: QuantityProtocol | None
    upper: QuantityProtocol | None
    attributes: CurveAttributes


@dataclass(frozen=True, kw_only=True)
class Rule:
    quantity: QuantityProtocol
    attributes: CurveAttributes
    inverse: bool


@dataclass(frozen=True, kw_only=True)
class Graph:
    name: str
    title: str
    kind: str
    vertical_range: VerticalRange | None = None
    omit_zero_curves: bool = False
    curves: Sequence[Curve] = ()
    rules: Sequence[Rule] = ()
    regions: Sequence[Region] = ()

    def _bound_quantities(self) -> Iterator[QuantityProtocol]:
        if self.vertical_range is None:
            return
        for bound in (self.vertical_range.lower, self.vertical_range.upper):
            if bound is not None and not isinstance(bound, int | float):
                yield bound

    def curves_in_draw_order(self) -> Iterator[Curve]:
        """The curves stack by stack, then the lines."""
        for stack in stacks_of(
            AreaSeries(layout=curve.layout, series=[curve], fans_out=False)
            for curve in self.curves
            if isinstance(curve.layout, AreaLayout)
        ):
            yield from stack.members
        yield from (curve for curve in self.curves if isinstance(curve.layout, LineLayout))

    def quantities(self) -> Iterator[QuantityProtocol]:
        yield from (curve.quantity for curve in self.curves_in_draw_order())
        for rule in self.rules:
            yield rule.quantity
        for region in self.regions:
            if region.lower is not None:
                yield region.lower
            if region.upper is not None:
                yield region.upper

    def metrics(self) -> Sequence[MetricProtocol]:
        return list(
            dict.fromkeys(
                metric
                for quantity in itertools.chain(self.quantities(), self._bound_quantities())
                for metric in fetch_leaves(quantity)
            )
        )
