#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from collections.abc import Mapping, Sequence

import pytest

from cmk.graphing_engine import (
    AutoPrecision,
    ConsolidationFunction,
    Constant,
    Curve,
    CurveAttributes,
    DecimalNotation,
    Difference,
    EngineeringScientificNotation,
    FixedRange,
    Fraction,
    Graph,
    HostName,
    IECNotation,
    Line,
    MetricName,
    MinimalRange,
    PredictionCurveKind,
    PredictionMetric,
    Product,
    QuantityProtocol,
    Region,
    RRDMetric,
    Rule,
    ScalarKind,
    ScalarOf,
    ServiceName,
    SINotation,
    SiteID,
    Stack,
    StandardScientificNotation,
    StrictPrecision,
    Sum,
    TimeNotation,
    Unit,
)
from cmk.gui.graphing import COMMUNITY_QUANTITY_SPECS, QuantityCodec, QuantitySpec
from cmk.gui.graphing._graph_codec import COMMUNITY_GRAPH_CODEC

_METRIC = RRDMetric(
    host_name=HostName("h"), service_name=ServiceName("svc"), metric_name=MetricName("m")
)
_METRIC_CF = RRDMetric(
    host_name=HostName("h"),
    service_name=ServiceName("svc"),
    metric_name=MetricName("m2"),
    consolidation_function=ConsolidationFunction.MAX,
)


_Notation = (
    DecimalNotation
    | SINotation
    | IECNotation
    | StandardScientificNotation
    | EngineeringScientificNotation
    | TimeNotation
)
_Precision = AutoPrecision | StrictPrecision


def _attributes(notation: _Notation, precision: _Precision) -> CurveAttributes:
    return CurveAttributes(
        title="t", unit=Unit(notation=notation, precision=precision), color="#abcdef"
    )


def _rich_graphs() -> Sequence[Graph]:
    # One graph exercising every engine quantity, vertical range and a value-type spread. Discovery
    # resolves display, so every curve carries its own CurveAttributes alongside the quantity.
    decimal = _attributes(DecimalNotation(symbol="B"), AutoPrecision(digits=2))
    scientific = _attributes(StandardScientificNotation(symbol=""), StrictPrecision(digits=3))
    si = _attributes(SINotation(symbol="W"), AutoPrecision(digits=1))
    iec = _attributes(IECNotation(symbol="B"), StrictPrecision(digits=0))
    time = _attributes(TimeNotation(symbol="s"), AutoPrecision(digits=2))
    engineering = _attributes(EngineeringScientificNotation(symbol=""), AutoPrecision(digits=2))
    return [
        Graph(
            name="g1",
            title="G1",
            kind="template",
            vertical_range=FixedRange(lower=0, upper=100),
            stacks=[
                Stack(
                    members=[
                        Curve(quantity=_METRIC, attributes=decimal, source_id="A"),
                        Curve(quantity=Sum((_METRIC, _METRIC_CF)), attributes=decimal),
                    ],
                    inverse=True,
                )
            ],
            lines=[
                Line(
                    curve=Curve(
                        quantity=Fraction(dividend=_METRIC, divisor=Constant(2)),
                        attributes=decimal,
                    ),
                    inverse=False,
                ),
                Line(
                    curve=Curve(
                        quantity=Product((_METRIC, Constant(3.5))),
                        attributes=scientific,
                    ),
                    inverse=True,
                ),
            ],
            rules=[
                Rule(
                    curve=Curve(
                        quantity=ScalarOf(metric=_METRIC, scalar_kind=ScalarKind.WARNING),
                        attributes=si,
                    ),
                    inverse=False,
                ),
                Rule(
                    curve=Curve(
                        quantity=ScalarOf(metric=_METRIC, scalar_kind=ScalarKind.MAXIMUM),
                        attributes=iec,
                    ),
                    inverse=False,
                ),
            ],
        ),
        Graph(
            name="g2",
            title="G2",
            kind="template",
            # A Bound that is itself a quantity, plus the remaining notation / precision variants.
            vertical_range=MinimalRange(lower=Constant(0), upper=_METRIC),
            lines=[
                Line(
                    curve=Curve(
                        quantity=Difference(minuend=_METRIC, subtrahend=_METRIC_CF),
                        attributes=si,
                    ),
                    inverse=False,
                ),
                Line(
                    curve=Curve(quantity=Sum((_METRIC,)), attributes=iec),
                    inverse=False,
                ),
                Line(
                    curve=Curve(quantity=Constant(1), attributes=time),
                    inverse=False,
                ),
                Line(
                    curve=Curve(quantity=Constant(2), attributes=engineering),
                    inverse=False,
                ),
            ],
        ),
    ]


def test_rrd_metric_site_id_round_trips() -> None:
    # A resolved site must survive the self-contained graph JSON, so a same host/service on two sites
    # stays distinct after a round-trip.
    metric = RRDMetric(
        site_id=SiteID("mysite"),
        host_name=HostName("h"),
        service_name=ServiceName("svc"),
        metric_name=MetricName("m"),
    )
    attributes = CurveAttributes(
        title="t",
        unit=Unit(notation=DecimalNotation(""), precision=AutoPrecision(2)),
        color="#abcdef",
    )
    graph = Graph(
        name="g",
        title="G",
        kind="template",
        lines=[Line(curve=Curve(quantity=metric, attributes=attributes), inverse=False)],
    )
    codec = COMMUNITY_GRAPH_CODEC
    restored = codec.deserialize_graph(codec.serialize_graph(graph))
    [line] = restored.lines
    assert line.curve.quantity == metric


def test_curve_short_title_round_trips() -> None:
    attributes = CurveAttributes(
        title="t",
        unit=Unit(notation=DecimalNotation(""), precision=AutoPrecision(2)),
        color="#abcdef",
        short_title="short",
    )
    graph = Graph(
        name="g",
        title="G",
        kind="template",
        lines=[
            Line(
                curve=Curve(quantity=_ROUND_TRIP_METRIC, attributes=attributes),
                inverse=False,
            )
        ],
    )
    codec = COMMUNITY_GRAPH_CODEC
    [line] = codec.deserialize_graph(codec.serialize_graph(graph)).lines
    assert line.curve.attributes.short_title == "short"


def test_omit_zero_curves_round_trips() -> None:
    # The option rides on the graph, not on the request, so losing it here would silently drop it
    # for every graph rendered from the posted wire form.
    graph = Graph(name="g", title="G", kind="custom", omit_zero_curves=True)
    codec = COMMUNITY_GRAPH_CODEC
    restored = codec.deserialize_graph(codec.serialize_graph(graph))
    assert restored.omit_zero_curves is True


def _serialized_templates() -> Sequence[Mapping[str, object]]:
    return [COMMUNITY_GRAPH_CODEC.serialize_graph(graph) for graph in _rich_graphs()]


def test_serialized_templates_are_plain_json() -> None:
    serialized = _serialized_templates()
    assert json.loads(json.dumps(serialized)) == serialized


def test_serialized_templates_carry_their_kind() -> None:
    assert {graph["kind"] for graph in _serialized_templates()} == {"template"}


def test_template_round_trip_is_lossless() -> None:
    serialized = _serialized_templates()
    restored = [COMMUNITY_GRAPH_CODEC.deserialize_graph(graph) for graph in serialized]
    assert [COMMUNITY_GRAPH_CODEC.serialize_graph(graph) for graph in restored] == serialized


def test_source_ids_survive_the_round_trip() -> None:
    [restored, *_rest] = [
        COMMUNITY_GRAPH_CODEC.deserialize_graph(graph) for graph in _serialized_templates()
    ]
    assert [member.source_id for member in restored.stacks[0].members[:2]] == ["A", None]


_ROUND_TRIP_METRIC = RRDMetric(
    site_id=SiteID("mysite"),
    host_name=HostName("h"),
    service_name=ServiceName("svc"),
    metric_name=MetricName("m"),
    consolidation_function=ConsolidationFunction.MIN,
)
_ROUND_TRIP_DISPLAY = CurveAttributes(
    title="display",
    unit=Unit(notation=IECNotation("B"), precision=StrictPrecision(3)),
    color="#010203",
)
# One sample per quantity kind the engine codec registers, with EVERY field set to a non-default
# value: a field dropped from either direction of the codec comes back as its default and fails the
# equality assertion. test_every_engine_quantity_kind_is_covered keeps this in step with the codec.
_ENGINE_QUANTITY_SAMPLES: Mapping[str, QuantityProtocol] = {
    "rrd_metric": _ROUND_TRIP_METRIC,
    "prediction_metric": PredictionMetric(
        site_id=SiteID("heute"),
        host_name=HostName("round-trip-host"),
        service_name=ServiceName("round-trip-service"),
        metric_name=MetricName("round_trip_metric"),
        period="wday",
        valid_from=1700000000,
        valid_until=1700086400,
        curve_kind=PredictionCurveKind.LOWER_CRITICAL,
    ),
    "constant": Constant(23.5),
    "scalar_of": ScalarOf(metric=_ROUND_TRIP_METRIC, scalar_kind=ScalarKind.LOWER_CRITICAL),
    "sum": Sum((_ROUND_TRIP_METRIC, Constant(1.0))),
    "product": Product((_ROUND_TRIP_METRIC, Constant(2.0))),
    "difference": Difference(minuend=_ROUND_TRIP_METRIC, subtrahend=Constant(3.0)),
    "fraction": Fraction(dividend=_ROUND_TRIP_METRIC, divisor=Constant(4.0)),
}


@pytest.mark.parametrize("kind", sorted(_ENGINE_QUANTITY_SAMPLES))
def test_engine_quantity_round_trips_every_field(kind: str) -> None:
    quantity = _ENGINE_QUANTITY_SAMPLES[kind]
    codec = QuantityCodec(COMMUNITY_QUANTITY_SPECS)
    serialized = json.loads(json.dumps(codec.serialize(quantity)))
    assert serialized["kind"] == kind
    assert codec.deserialize(serialized) == quantity


def test_every_engine_quantity_kind_is_covered() -> None:
    # The engine stays de/serialization-free, so a quantity's fields are mirrored by hand in the
    # codec. A new quantity kind must arrive with a round-trip sample above, or this fails.
    assert set(_ENGINE_QUANTITY_SAMPLES) == {spec.kind for spec in COMMUNITY_QUANTITY_SPECS}


def test_a_codec_refuses_two_quantities_claiming_one_kind() -> None:
    duplicate = QuantitySpec(
        "constant",
        lambda quantity, codec: {},  # noqa: ARG005
        lambda data, codec: Constant(0.0),  # noqa: ARG005
    )
    with pytest.raises(ValueError, match="duplicate quantity kind: constant"):
        QuantityCodec((*COMMUNITY_QUANTITY_SPECS, duplicate))


def test_a_region_round_trips_both_of_its_bounds() -> None:
    codec = COMMUNITY_GRAPH_CODEC
    region = Region(
        lower=Curve(quantity=Constant(1.0), attributes=_ROUND_TRIP_DISPLAY),
        upper=Curve(quantity=Constant(2.0), attributes=_ROUND_TRIP_DISPLAY),
        attributes=_ROUND_TRIP_DISPLAY,
    )
    graph = Graph(name="n", title="t", kind="template", regions=[region])

    restored = codec.deserialize_graph(json.loads(json.dumps(codec.serialize_graph(graph))))

    assert restored.regions == (region,)


def test_a_region_open_at_one_side_round_trips_as_open() -> None:
    codec = COMMUNITY_GRAPH_CODEC
    region = Region(
        lower=Curve(quantity=Constant(1.0), attributes=_ROUND_TRIP_DISPLAY),
        upper=None,
        attributes=_ROUND_TRIP_DISPLAY,
    )
    graph = Graph(name="n", title="t", kind="template", regions=[region])

    restored = codec.deserialize_graph(json.loads(json.dumps(codec.serialize_graph(graph))))

    assert restored.regions[0].upper is None
