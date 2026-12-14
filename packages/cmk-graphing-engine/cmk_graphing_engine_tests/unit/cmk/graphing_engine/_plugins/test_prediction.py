#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence

import pytest

from cmk.graphing_engine import (
    build_prediction_graph,
    ConsolidationFunction,
    Direction,
    Graph,
    HostName,
    LineLayout,
    MetricName,
    prediction_window_of,
    PredictionCurveKind,
    PredictionGraphContext,
    PredictionMetric,
    PredictionTexts,
    QuantityProtocol,
    RRDMetric,
    ServiceName,
    SiteID,
)

_VALID_FROM = 1700000000
_VALID_UNTIL = _VALID_FROM + 86400


_KIND = "prediction"

_TEXTS = PredictionTexts(
    prediction="Prediction",
    ok_area="OK area",
    warning_area="Warning area",
    critical_area="Critical area",
    upper_area="%(area)s (upper)",
    lower_area="%(area)s (lower)",
)


def _context(*directions: Direction) -> PredictionGraphContext:
    return PredictionGraphContext(
        site_id=SiteID("heute"),
        host_name=HostName("h"),
        service_name=ServiceName("svc"),
        metric_name=MetricName("util"),
        period="wday",
        valid_from=_VALID_FROM,
        valid_until=_VALID_UNTIL,
        directions=directions,
    )


def _graph(*directions: Direction) -> Graph:
    return build_prediction_graph(
        _context(*directions),
        title="Prediction",
        kind=_KIND,
        metrics={},
        texts=_TEXTS,
        localizer=str,
    )


def _region_bounds(
    graph: Graph,
) -> Sequence[tuple[PredictionCurveKind | None, PredictionCurveKind | None]]:
    bounds = []
    for region in graph.regions:
        bounds.append((_kind_of(region.lower), _kind_of(region.upper)))
    return bounds


def _kind_of(bound: QuantityProtocol | None) -> PredictionCurveKind | None:
    if bound is None:
        return None
    assert isinstance(bound, PredictionMetric)
    return bound.curve_kind


def test_both_directions_shade_the_ok_zone_between_the_two_warning_levels() -> None:
    assert (
        PredictionCurveKind.LOWER_WARNING,
        PredictionCurveKind.UPPER_WARNING,
    ) in _region_bounds(_graph("upper", "lower"))


def test_the_critical_zone_above_is_open_at_the_top() -> None:
    assert (PredictionCurveKind.UPPER_CRITICAL, None) in _region_bounds(_graph("upper"))


def test_the_critical_zone_below_is_open_at_the_bottom() -> None:
    assert (None, PredictionCurveKind.LOWER_CRITICAL) in _region_bounds(_graph("lower"))


def test_without_lower_levels_the_ok_zone_is_open_at_the_bottom() -> None:
    assert (None, PredictionCurveKind.UPPER_WARNING) in _region_bounds(_graph("upper"))


def test_without_upper_levels_the_ok_zone_is_open_at_the_top() -> None:
    assert (PredictionCurveKind.LOWER_WARNING, None) in _region_bounds(_graph("lower"))


def test_a_single_direction_shades_the_ok_zone_and_one_warning_and_critical_zone() -> None:
    assert len(_graph("upper").regions) == 3


def test_the_prediction_is_drawn_once_even_when_both_directions_are_stored() -> None:
    references = [
        curve
        for curve in _graph("upper", "lower").curves
        if isinstance(curve.quantity, PredictionMetric)
        and curve.quantity.curve_kind
        in (PredictionCurveKind.UPPER_REFERENCE, PredictionCurveKind.LOWER_REFERENCE)
    ]

    assert len(references) == 1


def test_the_measurement_is_read_from_the_rrd_at_its_maximum() -> None:
    [observed] = [
        curve.quantity for curve in _graph("upper").curves if isinstance(curve.quantity, RRDMetric)
    ]

    assert observed.consolidation_function is ConsolidationFunction.MAX


def test_every_drawn_curve_carries_the_unit_of_the_predicted_metric() -> None:
    graph = _graph("upper", "lower")

    units = {curve.attributes.unit for curve in graph.curves}

    assert len(units) == 1


def test_the_graph_is_drawn_over_the_interval_its_prediction_is_valid_for() -> None:
    window = prediction_window_of(_graph("upper"))

    assert window is not None
    assert (window.start, window.end) == (_VALID_FROM, _VALID_UNTIL)


def test_a_graph_without_a_prediction_has_no_window_of_its_own() -> None:
    assert prediction_window_of(Graph(name="n", title="t", kind=_KIND)) is None


@pytest.mark.parametrize(
    "directions",
    [
        pytest.param(("upper",), id="upper"),
        pytest.param(("lower",), id="lower"),
        pytest.param(("upper", "lower"), id="both"),
    ],
)
def test_a_zone_shades_the_graph_without_adding_a_curve_to_it(
    directions: Sequence[Direction],
) -> None:
    assert all(isinstance(curve.layout, LineLayout) for curve in _graph(*directions).curves)


def _line_titles(graph: Graph) -> Sequence[str]:
    return [curve.attributes.title for curve in graph.curves]


def test_only_the_prediction_and_the_measurement_are_drawn_as_curves() -> None:
    assert _line_titles(_graph("upper", "lower")) == ["Prediction", "util"]


def test_no_level_is_drawn_even_when_both_directions_are_stored() -> None:
    drawn = [
        curve.quantity.curve_kind
        for curve in _graph("upper", "lower").curves
        if isinstance(curve.quantity, PredictionMetric)
    ]

    assert drawn == [PredictionCurveKind.UPPER_REFERENCE]


def test_a_zone_is_named_so_the_legend_can_key_its_colour() -> None:
    titles = {region.attributes.title for region in _graph("upper", "lower").regions}

    assert titles == {
        "Critical area (upper)",
        "Warning area (upper)",
        "OK area",
        "Warning area (lower)",
        "Critical area (lower)",
    }


def test_a_single_direction_needs_no_upper_lower_qualifier() -> None:
    titles = {region.attributes.title for region in _graph("upper").regions}

    assert titles == {"Critical area", "Warning area", "OK area"}
