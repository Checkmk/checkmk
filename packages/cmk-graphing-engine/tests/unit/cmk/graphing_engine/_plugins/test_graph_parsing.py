#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.graphing.v1 import graphs as graphs_v1
from cmk.graphing.v1 import metrics as metrics_v1
from cmk.graphing.v1 import Title
from cmk.graphing.v2_unstable import graphs as graphs_v2_unstable
from cmk.graphing.v2_unstable import metrics as metrics_v2_unstable
from cmk.graphing_engine import (
    AreaLayout,
    AutoPrecision,
    Constant,
    Curve,
    CurveAttributes,
    CurveLayout,
    DecimalNotation,
    Difference,
    Fraction,
    Graph,
    HostName,
    IECNotation,
    LineLayout,
    MetricName,
    MinimalRange,
    Product,
    QuantityProtocol,
    RRDMetric,
    Rule,
    ScalarKind,
    ScalarOf,
    Service,
    ServiceName,
    SINotation,
    StrictPrecision,
    Sum,
    TimeNotation,
    Unit,
)
from cmk.graphing_engine._plugins._graph_parsing import parse_graph_from_api


def _id(s: str) -> str:
    return s


_SERVICE = Service(host_name=HostName("host"), service_name=ServiceName("svc"))

_KIND = "test"

# Every test metric is registered with title "Metric", a plain decimal unit and blue (#28a2f3).
_TITLE = Title("Metric")
_METRICS = {
    name: metrics_v1.Metric(
        name=name,
        title=_TITLE,
        unit=metrics_v1.Unit(metrics_v1.DecimalNotation("")),
        color=metrics_v1.Color.BLUE,
    )
    for name in ("a", "b", "c", "x", "y")
}

_DECIMAL = Unit(notation=DecimalNotation(""), precision=AutoPrecision(2))
# The attributes a registered test metric (or a threshold over one) resolves to.
_METRIC_ATTRS = CurveAttributes(title="Metric", unit=_DECIMAL, color="#28a2f3")
_WARN_COLOR = "#ffd000"
_CRIT_COLOR = "#ff3232"
_WARN_ATTRS = CurveAttributes(title="Warning of Metric", unit=_DECIMAL, color=_WARN_COLOR)
# astrein: disable=unused-private-name
_CRIT_ATTRS = CurveAttributes(title="Critical of Metric", unit=_DECIMAL, color=_CRIT_COLOR)


def _rrd(name: str) -> RRDMetric:
    return RRDMetric(
        host_name=HostName("host"),
        service_name=ServiceName("svc"),
        metric_name=MetricName(name),
    )


# --- Graph helpers (curves carry resolved attributes) -----------------------------------


_STACKED = AreaLayout(base="previous_area", inverse=False)
_STACKED_MIRRORED = AreaLayout(base="previous_area", inverse=True)
_LINE = LineLayout(inverse=False)


def _curve(
    quantity: QuantityProtocol,
    attributes: CurveAttributes = _METRIC_ATTRS,
    *,
    layout: CurveLayout,
) -> Curve:
    return Curve(quantity=quantity, attributes=attributes, layout=layout)


def _rule(quantity: QuantityProtocol, attributes: CurveAttributes = _METRIC_ATTRS) -> Rule:
    return Rule(quantity=quantity, attributes=attributes, inverse=False)


# --- parse_graph_from_api -> Graph (attributes resolved inline) ------------------------------


def test_parse_graph_from_api_collapses_compound_lines_into_single_stack_group() -> None:
    graph = graphs_v1.Graph(
        name="g",
        title=Title("Title"),
        minimal_range=graphs_v1.MinimalRange(0, 100),
        compound_lines=["a", "b"],
        simple_lines=["c", metrics_v1.WarningOf("a")],
        optional=["a"],
        conflicting=["d"],
    )
    assert parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND) == Graph(
        name="g",
        title="Title",
        kind=_KIND,
        vertical_range=MinimalRange(lower=0, upper=100),
        curves=[
            _curve(_rrd("a"), layout=_STACKED),
            _curve(_rrd("b"), layout=_STACKED),
            _curve(_rrd("c"), layout=_LINE),
        ],
        # The scalar threshold becomes a horizontal rule, not a drawn line.
        rules=[_rule(ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.WARNING), _WARN_ATTRS)],
    )


def test_parse_graph_from_api_without_compound_lines_yields_no_stacks() -> None:
    graph = graphs_v1.Graph(name="g", title=Title("t"), simple_lines=["a"])
    parsed = parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND)
    assert isinstance(parsed, Graph)
    assert all(isinstance(curve.layout, LineLayout) for curve in parsed.curves)
    assert parsed.vertical_range is None


def test_parse_graph_from_api_uses_localizer() -> None:
    graph = graphs_v1.Graph(name="g", title=Title("t"), simple_lines=["a"])
    parsed = parse_graph_from_api(graph, [_SERVICE], lambda s: f"<{s}>", _METRICS, kind=_KIND)
    assert parsed.title == "<t>"


def test_parse_graph_from_api_parses_a_metric_valued_minimal_range_bound() -> None:
    graph = graphs_v1.Graph(
        name="g",
        title=Title("t"),
        # The lower bound references a metric rather than a fixed value.
        minimal_range=graphs_v1.MinimalRange("a", 100),
        simple_lines=["a"],
    )
    parsed = parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND)
    assert parsed.vertical_range == MinimalRange(lower=_rrd("a"), upper=100)


def test_parse_graph_from_api_builds_the_rrd_metric_of_a_curve() -> None:
    # A line parses to a bare RRDMetric carrying the service's host/service; the consolidation
    # function is supplied later, not by parsing.
    graph = graphs_v1.Graph(name="g", title=Title("t"), simple_lines=["a"])
    parsed = parse_graph_from_api(
        graph,
        [Service(host_name=HostName("my-host"), service_name=ServiceName("my-service"))],
        _id,
        _METRICS,
        kind=_KIND,
    )
    assert [curve.quantity for curve in parsed.curves] == [
        RRDMetric(
            host_name=HostName("my-host"),
            service_name=ServiceName("my-service"),
            metric_name=MetricName("a"),
        )
    ]


def test_parse_graph_from_api_routes_scalars_to_rules() -> None:
    graph = graphs_v1.Graph(
        name="g",
        title=Title("t"),
        simple_lines=[
            metrics_v1.WarningOf("a"),
            metrics_v1.CriticalOf("a"),
            metrics_v1.MinimumOf("a", metrics_v1.Color.GREEN),
            metrics_v1.MaximumOf("a", metrics_v1.Color.RED),
        ],
    )
    parsed = parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND)
    assert parsed.curves == []
    assert [rule.quantity for rule in parsed.rules] == [
        ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.WARNING),
        ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.CRITICAL),
        ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.MINIMUM),
        ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.MAXIMUM),
    ]


def test_parse_graph_from_api_draws_an_operation_reading_a_metric_as_a_line() -> None:
    graph = graphs_v1.Graph(
        name="g",
        title=Title("t"),
        simple_lines=[
            metrics_v1.Sum(Title("s"), metrics_v1.Color.BLUE, [metrics_v1.WarningOf("a"), "b"])
        ],
    )
    parsed = parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND)
    assert [curve.quantity for curve in parsed.curves] == [
        Sum(summands=(ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.WARNING), _rrd("b")))
    ]


def test_parse_graph_from_api_draws_an_operation_of_scalars_alone_as_a_rule() -> None:
    graph = graphs_v1.Graph(
        name="g",
        title=Title("t"),
        simple_lines=[
            metrics_v1.Sum(
                Title("s"),
                metrics_v1.Color.BLUE,
                [
                    metrics_v1.WarningOf("a"),
                    metrics_v1.Constant(
                        Title("c"),
                        metrics_v1.Unit(metrics_v1.DecimalNotation("")),
                        metrics_v1.Color.RED,
                        1,
                    ),
                ],
            )
        ],
    )
    parsed = parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND)
    assert [rule.quantity for rule in parsed.rules] == [
        Sum(summands=(ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.WARNING), Constant(1)))
    ]


def test_parse_graph_from_api_maps_lower_warning_and_critical() -> None:
    graph = graphs_v2_unstable.Graph(
        name="g",
        title=Title("t"),
        simple_lines=[
            metrics_v2_unstable.LowerWarningOf("a"),
            metrics_v2_unstable.LowerCriticalOf("a"),
        ],
    )
    parsed = parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND)
    assert [rule.quantity for rule in parsed.rules] == [
        ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.LOWER_WARNING),
        ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.LOWER_CRITICAL),
    ]


def test_parse_graph_from_api_constants_carry_their_intrinsic_attributes() -> None:
    graph = graphs_v1.Graph(
        name="g",
        title=Title("t"),
        simple_lines=[
            metrics_v1.Constant(
                Title("c1"),
                metrics_v1.Unit(metrics_v1.SINotation("bytes")),
                metrics_v1.Color.BLUE,
                1,
            ),
            metrics_v1.Constant(
                Title("c2"),
                metrics_v1.Unit(metrics_v1.IECNotation("bits"), metrics_v1.StrictPrecision(3)),
                metrics_v1.Color.RED,
                2,
            ),
            metrics_v1.Constant(
                Title("c3"),
                metrics_v1.Unit(metrics_v1.TimeNotation()),
                metrics_v1.Color.GREEN,
                3,
            ),
        ],
    )
    parsed = parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND)
    # Constants are scalars, so they become horizontal rules; each carries its own intrinsic attributes.
    assert parsed.curves == []
    assert parsed.rules == [
        _rule(
            Constant(1),
            CurveAttributes(
                title="c1",
                unit=Unit(notation=SINotation("bytes"), precision=AutoPrecision(2)),
                color="#28a2f3",
            ),
        ),
        _rule(
            Constant(2),
            CurveAttributes(
                title="c2",
                unit=Unit(notation=IECNotation("bits"), precision=StrictPrecision(3)),
                color="#ed3b3b",
            ),
        ),
        _rule(
            Constant(3),
            CurveAttributes(
                title="c3",
                unit=Unit(notation=TimeNotation(), precision=AutoPrecision(2)),
                color="#15d1a0",
            ),
        ),
    ]


def test_parse_graph_from_api_operations_carry_their_intrinsic_attributes() -> None:
    graph = graphs_v1.Graph(
        name="g",
        title=Title("t"),
        simple_lines=[
            metrics_v1.Sum(Title("s"), metrics_v1.Color.BLUE, ["a", "b"]),
            metrics_v1.Product(
                Title("p"),
                metrics_v1.Unit(metrics_v1.DecimalNotation("")),
                metrics_v1.Color.RED,
                ["x", "y"],
            ),
            metrics_v1.Difference(Title("d"), metrics_v1.Color.GREEN, minuend="a", subtrahend="b"),
            metrics_v1.Fraction(
                Title("f"),
                metrics_v1.Unit(metrics_v1.DecimalNotation("")),
                metrics_v1.Color.YELLOW,
                dividend="a",
                divisor="b",
            ),
        ],
    )
    parsed = parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND)
    assert parsed.curves == [
        _curve(
            Sum(summands=(_rrd("a"), _rrd("b"))),
            CurveAttributes(title="s", unit=_DECIMAL, color="#28a2f3"),
            layout=_LINE,
        ),
        _curve(
            Product(factors=(_rrd("x"), _rrd("y"))),
            CurveAttributes(title="p", unit=_DECIMAL, color="#ed3b3b"),
            layout=_LINE,
        ),
        _curve(
            Difference(minuend=_rrd("a"), subtrahend=_rrd("b")),
            CurveAttributes(title="d", unit=_DECIMAL, color="#15d1a0"),
            layout=_LINE,
        ),
        _curve(
            Fraction(dividend=_rrd("a"), divisor=_rrd("b")),
            CurveAttributes(title="f", unit=_DECIMAL, color="#ffd703"),
            layout=_LINE,
        ),
    ]


def test_parse_graph_from_api_recurses_into_nested_quantities() -> None:
    nested = metrics_v1.Sum(
        Title("outer"),
        metrics_v1.Color.BLUE,
        [
            "a",
            metrics_v1.Product(
                Title("inner"),
                metrics_v1.Unit(metrics_v1.DecimalNotation("")),
                metrics_v1.Color.RED,
                ["b", "c"],
            ),
        ],
    )
    graph = graphs_v1.Graph(name="g", title=Title("t"), simple_lines=[nested])
    parsed = parse_graph_from_api(graph, [_SERVICE], _id, _METRICS, kind=_KIND)
    assert parsed.curves == [
        _curve(
            Sum(summands=(_rrd("a"), Product(factors=(_rrd("b"), _rrd("c"))))),
            CurveAttributes(title="outer", unit=_DECIMAL, color="#28a2f3"),
            layout=_LINE,
        ),
    ]


def test_parse_graph_from_api_bidirectional_range_is_the_envelope_of_both_halves() -> None:
    # The combined range spans the smallest lower and largest upper across both halves, not just one.
    bidir = graphs_v1.Bidirectional(
        name="b",
        title=Title("title"),
        upper=graphs_v1.Graph(
            name="up",
            title=Title("up"),
            compound_lines=["b"],
            minimal_range=graphs_v1.MinimalRange(0, 80),
        ),
        lower=graphs_v1.Graph(
            name="lo",
            title=Title("lo"),
            compound_lines=["a"],
            minimal_range=graphs_v1.MinimalRange(10, 100),
        ),
    )
    parsed = parse_graph_from_api(bidir, [_SERVICE], _id, _METRICS, kind=_KIND)
    assert parsed.vertical_range == MinimalRange(lower=0, upper=100)


def test_parse_graph_from_api_collapses_bidirectional_into_one_graph() -> None:
    # A bidirectional becomes a single graph: the upper half normal, the lower half inverse.
    bidir = graphs_v1.Bidirectional(
        name="b",
        title=Title("title"),
        lower=graphs_v1.Graph(name="lo", title=Title("lo"), compound_lines=["a"]),
        upper=graphs_v1.Graph(name="up", title=Title("up"), compound_lines=["b"]),
    )
    assert parse_graph_from_api(bidir, [_SERVICE], _id, _METRICS, kind=_KIND) == Graph(
        name="b",
        title="title",
        kind=_KIND,
        curves=[
            _curve(_rrd("b"), layout=_STACKED),
            _curve(_rrd("a"), layout=_STACKED_MIRRORED),
        ],
        rules=[],
    )


# --- parse_graph_from_api resolves attributes-----------------------------------------------------


def test_parse_resolves_resolves_metric_curves_from_the_registry() -> None:
    discovered = parse_graph_from_api(
        graphs_v1.Graph(
            name="g",
            title=Title("Title"),
            compound_lines=["a", "b"],
            simple_lines=["c"],
        ),
        [_SERVICE],
        _id,
        _METRICS,
        kind=_KIND,
    )
    assert discovered == Graph(
        name="g",
        title="Title",
        kind=_KIND,
        curves=[
            _curve(_rrd("a"), layout=_STACKED),
            _curve(_rrd("b"), layout=_STACKED),
            _curve(_rrd("c"), layout=_LINE),
        ],
        rules=[],
    )


def test_parse_resolves_resolves_threshold_rules_from_the_scalar_type() -> None:
    discovered = parse_graph_from_api(
        graphs_v1.Graph(
            name="g",
            title=Title("t"),
            simple_lines=[
                metrics_v1.WarningOf("a"),
                metrics_v1.CriticalOf("a"),
                metrics_v1.MinimumOf("a", metrics_v1.Color.GREEN),
                metrics_v1.MaximumOf("a", metrics_v1.Color.RED),
            ],
        ),
        [_SERVICE],
        _id,
        _METRICS,
        kind=_KIND,
    )
    concrete = discovered
    # warn / crit get their semantic label and the WARN / CRIT colour; min / max keep their
    # author-chosen colour (GREEN / RED), carried on the ScalarOf.
    assert concrete.rules == [
        _rule(
            ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.WARNING),
            CurveAttributes(title="Warning of Metric", unit=_DECIMAL, color=_WARN_COLOR),
        ),
        _rule(
            ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.CRITICAL),
            CurveAttributes(title="Critical of Metric", unit=_DECIMAL, color=_CRIT_COLOR),
        ),
        _rule(
            ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.MINIMUM),
            CurveAttributes(title="Minimum of Metric", unit=_DECIMAL, color="#15d1a0"),
        ),
        _rule(
            ScalarOf(metric=_rrd("a"), scalar_kind=ScalarKind.MAXIMUM),
            CurveAttributes(title="Maximum of Metric", unit=_DECIMAL, color="#ed3b3b"),
        ),
    ]


def test_parse_resolves_localizes_rule_labels() -> None:
    graphs = parse_graph_from_api(
        graphs_v1.Graph(name="g", title=Title("t"), simple_lines=[metrics_v1.WarningOf("a")]),
        [_SERVICE],
        lambda s: f"<{s}>",
        _METRICS,
        kind=_KIND,
    )
    assert [rule.attributes.title for rule in graphs.rules] == ["<Warning of <Metric>>"]


def test_parse_resolves_uses_the_fallback_colour_for_an_undefined_metric() -> None:
    discovered = parse_graph_from_api(
        graphs_v1.Graph(name="g", title=Title("t"), simple_lines=[metrics_v1.WarningOf("u")]),
        [_SERVICE],
        _id,
        {},
        kind=_KIND,
    )
    concrete = discovered
    # The WARN colour still applies; only the unit falls back to the dimensionless default.
    assert concrete.rules == [
        _rule(
            ScalarOf(metric=_rrd("u"), scalar_kind=ScalarKind.WARNING),
            CurveAttributes(title="Warning of u", unit=_DECIMAL, color=_WARN_COLOR),
        )
    ]


def test_parse_resolves_reads_operation_display_from_the_quantity() -> None:
    discovered = parse_graph_from_api(
        graphs_v1.Graph(
            name="g",
            title=Title("t"),
            simple_lines=[metrics_v1.Sum(Title("s"), metrics_v1.Color.BLUE, ["a", "b"])],
        ),
        [_SERVICE],
        _id,
        _METRICS,
        kind=_KIND,
    )
    concrete = discovered
    assert concrete.curves == [
        _curve(
            Sum(summands=(_rrd("a"), _rrd("b"))),
            CurveAttributes(title="s", unit=_DECIMAL, color="#28a2f3"),
            layout=_LINE,
        )
    ]


def test_parse_graph_from_api_bidirectional_range_widens_each_end_on_its_own() -> None:
    # A quantity bound at one end must not cost the other end its envelope: the qos class-traffic
    # graph states a numeric lower and a MaximumOf upper in both halves.
    bidir = graphs_v1.Bidirectional(
        name="b",
        title=Title("title"),
        upper=graphs_v1.Graph(
            name="up",
            title=Title("up"),
            compound_lines=["b"],
            minimal_range=graphs_v1.MinimalRange(
                5, metrics_v1.MaximumOf("b", metrics_v1.Color.GRAY)
            ),
        ),
        lower=graphs_v1.Graph(
            name="lo",
            title=Title("lo"),
            compound_lines=["a"],
            minimal_range=graphs_v1.MinimalRange(
                0, metrics_v1.MaximumOf("a", metrics_v1.Color.GRAY)
            ),
        ),
    )

    parsed = parse_graph_from_api(bidir, [_SERVICE], _id, _METRICS, kind=_KIND)

    assert parsed.vertical_range is not None
    # The comparable end is the envelope of both halves; the two quantity uppers cannot be compared
    # before evaluation, so the upper half's is kept.
    assert parsed.vertical_range.lower == 0
    assert parsed.vertical_range.upper == ScalarOf(metric=_rrd("b"), scalar_kind=ScalarKind.MAXIMUM)
