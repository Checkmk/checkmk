#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import assert_never, Protocol

from cmk.graphing.v1 import graphs as graphs_v1
from cmk.graphing.v1 import metrics as metrics_v1
from cmk.graphing.v2_unstable import graphs as graphs_v2_unstable
from cmk.graphing_engine._data._naming import Service
from cmk.graphing_engine._graphs._graph import Bound, Curve, Graph, MinimalRange, Rule
from cmk.graphing_engine._layout._layout import AreaLayout, CurveLayout, LineLayout
from cmk.graphing_engine._quantities._quantity import QuantityProtocol

from ._quantity_parsing import attributes_of_quantity, parse_quantity
from ._types import ApiGraph, ApiQuantity, is_scalar, metric_names_in_quantity


class QuantityBuilderProtocol(Protocol):
    def __call__(self, per_object: Sequence[QuantityProtocol]) -> QuantityProtocol: ...


def build_single_quantity(per_object: Sequence[QuantityProtocol]) -> QuantityProtocol:
    (quantity,) = per_object
    return quantity


@dataclass(frozen=True)
class _ParseContext:
    services: Sequence[Service]
    quantity_builder: QuantityBuilderProtocol
    localizer: Callable[[str], str]
    registered_metrics: Mapping[str, metrics_v1.Metric]

    def single_object(self) -> Service | None:
        return self.services[0] if len(self.services) == 1 else None

    def object_for(self, bound: ApiQuantity) -> Service | None:
        if any(metric_names_in_quantity(bound)):
            return self.single_object()
        return self.services[0]

    def drawn(self, quantity: ApiQuantity) -> QuantityProtocol:
        return self.quantity_builder(
            [parse_quantity(quantity, service) for service in self.services]
        )


def _parse_bound(bound: int | float | ApiQuantity, context: _ParseContext) -> Bound | None:
    if isinstance(bound, int | float):
        return bound
    service = context.object_for(bound)
    return None if service is None else parse_quantity(bound, service)


def _parse_range(
    graph: graphs_v1.Graph | graphs_v2_unstable.Graph,
    context: _ParseContext,
) -> MinimalRange | None:
    if graph.minimal_range is None:
        return None
    lower = _parse_bound(graph.minimal_range.lower, context)
    upper = _parse_bound(graph.minimal_range.upper, context)
    if lower is None and upper is None:
        return None
    return MinimalRange(lower=lower, upper=upper)


def _widest_bound(
    of_upper: Bound | None,
    of_lower: Bound | None,
    pick: Callable[[float, float], float],
) -> Bound | None:
    if isinstance(of_upper, int | float) and isinstance(of_lower, int | float):
        return pick(of_upper, of_lower)
    return of_lower if of_upper is None else of_upper


def _bidirectional_range(
    graph: graphs_v1.Bidirectional | graphs_v2_unstable.Bidirectional,
    context: _ParseContext,
) -> MinimalRange | None:
    upper = _parse_range(graph.upper, context)
    lower = _parse_range(graph.lower, context)
    if upper is None:
        return lower
    if lower is None:
        return upper
    return MinimalRange(
        lower=_widest_bound(upper.lower, lower.lower, min),
        upper=_widest_bound(upper.upper, lower.upper, max),
    )


def _parse_lines(
    graph: graphs_v1.Graph | graphs_v2_unstable.Graph,
    context: _ParseContext,
    *,
    inverse: bool,
) -> tuple[Sequence[Curve], Sequence[Rule]]:
    def _curve(api_quantity: ApiQuantity, layout: CurveLayout) -> Curve:
        return Curve(
            quantity=context.drawn(api_quantity),
            attributes=attributes_of_quantity(
                api_quantity, context.localizer, context.registered_metrics
            ),
            layout=layout,
        )

    curves = [
        *(
            _curve(q, AreaLayout(base="previous_area", inverse=inverse))
            for q in graph.compound_lines
            if not is_scalar(q)
        ),
        *(_curve(q, LineLayout(inverse=inverse)) for q in graph.simple_lines if not is_scalar(q)),
    ]
    single_object = context.single_object()
    rules: Sequence[Rule] = (
        ()
        if single_object is None
        else [
            Rule(
                quantity=parse_quantity(q, single_object),
                attributes=attributes_of_quantity(q, context.localizer, context.registered_metrics),
                inverse=inverse,
            )
            for q in (*graph.compound_lines, *graph.simple_lines)
            if is_scalar(q)
        ]
    )
    return curves, rules


def parse_graph_from_api(
    graph: ApiGraph,
    services: Sequence[Service],
    localizer: Callable[[str], str],
    registered_metrics: Mapping[str, metrics_v1.Metric],
    *,
    kind: str,
    quantity_builder: QuantityBuilderProtocol = build_single_quantity,
) -> Graph:
    context = _ParseContext(
        services=services,
        quantity_builder=quantity_builder,
        localizer=localizer,
        registered_metrics=registered_metrics,
    )
    match graph:
        case graphs_v1.Graph() | graphs_v2_unstable.Graph():
            curves, rules = _parse_lines(graph, context, inverse=False)
            return Graph(
                name=graph.name,
                title=graph.title.localize(localizer),
                kind=kind,
                vertical_range=_parse_range(graph, context),
                curves=curves,
                rules=rules,
            )
        case graphs_v1.Bidirectional() | graphs_v2_unstable.Bidirectional():
            upper_curves, upper_rules = _parse_lines(graph.upper, context, inverse=False)
            lower_curves, lower_rules = _parse_lines(graph.lower, context, inverse=True)
            return Graph(
                name=graph.name,
                title=graph.title.localize(localizer),
                kind=kind,
                vertical_range=_bidirectional_range(graph, context),
                curves=[*upper_curves, *lower_curves],
                rules=[*upper_rules, *lower_rules],
            )
        case _:
            assert_never(graph)
