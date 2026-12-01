#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import itertools
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from cmk.graphing_engine._data._units import CurveAttributes
from cmk.graphing_engine._quantities._quantity import fetch_leaves, MetricProtocol, QuantityProtocol

type Bound = int | float | QuantityProtocol


@dataclass(frozen=True, kw_only=True)
class Curve:
    quantity: QuantityProtocol
    attributes: CurveAttributes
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
class Stack:
    members: Sequence[Curve]
    inverse: bool


@dataclass(frozen=True)
class Region:
    lower: QuantityProtocol | None
    upper: QuantityProtocol | None
    attributes: CurveAttributes


@dataclass(frozen=True)
class Line:
    curve: Curve
    inverse: bool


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
    stacks: Sequence[Stack] = ()
    lines: Sequence[Line] = ()
    rules: Sequence[Rule] = ()
    regions: Sequence[Region] = ()

    def _bound_quantities(self) -> Iterator[QuantityProtocol]:
        if self.vertical_range is None:
            return
        for bound in (self.vertical_range.lower, self.vertical_range.upper):
            if bound is not None and not isinstance(bound, int | float):
                yield bound

    def quantities(self) -> Iterator[QuantityProtocol]:
        for stack in self.stacks:
            yield from (member.quantity for member in stack.members)
        for line in self.lines:
            yield line.curve.quantity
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
