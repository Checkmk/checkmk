#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import subprocess
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from pathlib import Path
from typing import Literal
from unittest.mock import MagicMock

import pytest

from livestatus import MKLivestatusSocketError

import cmk.utils.paths
from cmk.ccc.site import SiteId
from cmk.graphing_engine import (
    AutoPrecision,
    ConsolidationFunction,
    Curve,
    CurveAttributes,
    DecimalNotation,
    EvaluatedCurve,
    EvaluatedGraph,
    EvaluatedLine,
    EvaluatedRegion,
    FetchedData,
    Graph,
    HostName,
    Line,
    MetricName,
    MetricProtocol,
    PerformanceData,
    RRDMetric,
    Rule,
    ScalarKind,
    ScalarOf,
    Service,
    ServiceName,
    SiteID,
    TimeRange,
    TimeSeries,
    Unit,
)
from cmk.gui.graphing import (
    EvaluatedGraphs,
    EvaluateGraph,
    EvaluationOptions,
    FetchDiagnostics,
    QueryLimitReached,
    requested_window,
)
from cmk.gui.graphing._graph_dispatch import serialize_graphs
from cmk.gui.graphing._user_specific_unit import user_unit_format
from cmk.gui.graphing.openapi import fetch_graph_data as fetch_graph_data_module
from cmk.gui.graphing.openapi._serialize import (
    api_consolidation_to_engine,
    evaluated_to_response,
)
from cmk.gui.graphing.openapi.fetch_graph_data import fetch_graph_data_v1
from cmk.gui.graphing.openapi.models import (
    ApiCurveOrigin,
    ApiTimeRange,
    ApiUnitFormat,
    GraphFetchRequest,
)
from cmk.gui.logged_in import LoggedInNobody
from cmk.gui.openapi.framework import ApiContext
from cmk.gui.openapi.utils import ProblemException
from cmk.gui.utils.temperature_unit import TemperatureUnit
from tests.testlib.unit.gui.web_test_app import SetConfig, WebTestAppForCMK


@pytest.mark.parametrize(
    "value, expected",
    [
        ("min", ConsolidationFunction.MIN),
        ("max", ConsolidationFunction.MAX),
        ("avg", ConsolidationFunction.AVERAGE),
    ],
)
def test_consolidation_function_mapping(
    value: Literal["min", "max", "avg"], expected: ConsolidationFunction
) -> None:
    assert api_consolidation_to_engine(value) == expected


def _api_context(temperature_unit: str = "celsius") -> ApiContext:
    """Only the user and the configured default the temperature unit resolves from matter here."""
    context = MagicMock(spec=ApiContext)
    context.user = LoggedInNobody()
    context.config.default_temperature_unit = temperature_unit
    return context


def test_evaluated_to_response_surfaces_fetch_diagnostics() -> None:
    # A hit series cap becomes a warning; a per-query fetch error becomes an error entry.
    response = evaluated_to_response(
        EvaluatedGraph(
            name="g",
            title="t",
            time_range=TimeRange(start=0, end=30, step=10),
            vertical_range=None,
            stacks=[],
            lines=[],
        ),
        diagnostics=FetchDiagnostics(
            limits_reached=[QueryLimitReached(metric_name="cpu", max_series=100)],
            errors=["telemetry metrics unavailable"],
        ),
        temperature_unit=TemperatureUnit.CELSIUS,
    )
    assert response.errors == ["telemetry metrics unavailable"]
    assert len(response.warnings) == 1
    assert "cpu" in response.warnings[0]


def test_evaluated_to_response_names_the_sites_without_data_of_each_query() -> None:
    response = evaluated_to_response(
        EvaluatedGraph(
            name="g",
            title="t",
            time_range=TimeRange(start=0, end=30, step=10),
            vertical_range=None,
            stacks=[],
            lines=[],
        ),
        diagnostics=FetchDiagnostics(
            sites_without_data={
                "mem": frozenset({SiteId("remote1")}),
                "cpu": frozenset({SiteId("remote2"), SiteId("remote1")}),
            }
        ),
        temperature_unit=TemperatureUnit.CELSIUS,
    )
    assert response.warnings == [
        (
            "The query for 'cpu' returned no data from the sites remote1, remote2. They may hold"
            " no matching data or be unreachable."
        ),
        (
            "The query for 'mem' returned no data from the sites remote1. They may hold no"
            " matching data or be unreachable."
        ),
    ]


def test_evaluated_to_response_has_no_diagnostics_by_default() -> None:
    response = evaluated_to_response(
        EvaluatedGraph(
            name="g",
            title="t",
            time_range=TimeRange(start=0, end=30, step=10),
            vertical_range=None,
            stacks=[],
            lines=[],
        ),
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.CELSIUS,
    )
    assert response.warnings == []
    assert response.errors == []


def _region(lower: TimeSeries | None, upper: TimeSeries | None) -> EvaluatedRegion:
    return EvaluatedRegion(
        id="region-0",
        attributes=CurveAttributes(
            title="OK area",
            unit=Unit(notation=DecimalNotation(""), precision=AutoPrecision(2)),
            color="#15d1a0",
        ),
        lower=lower,
        upper=upper,
    )


def test_a_shaded_region_is_served_beside_the_metrics_not_among_them() -> None:
    series = TimeSeries(time_range=TimeRange(start=0, end=30, step=10), values=[1.0, 2.0, 3.0])

    response = evaluated_to_response(
        EvaluatedGraph(
            name="g",
            title="t",
            time_range=TimeRange(start=0, end=30, step=10),
            vertical_range=None,
            stacks=[],
            lines=[],
            regions=(_region(series, series),),
        ),
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.CELSIUS,
    )

    assert (len(response.shaded_regions), len(response.metrics)) == (1, 0)


def test_a_region_open_at_the_top_is_served_without_an_upper_bound() -> None:
    series = TimeSeries(time_range=TimeRange(start=0, end=30, step=10), values=[1.0, 2.0, 3.0])

    response = evaluated_to_response(
        EvaluatedGraph(
            name="g",
            title="t",
            time_range=TimeRange(start=0, end=30, step=10),
            vertical_range=None,
            stacks=[],
            lines=[],
            regions=(_region(series, None),),
        ),
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.CELSIUS,
    )

    assert response.shaded_regions[0].data_points.upper is None


@pytest.mark.usefixtures("load_config")
def test_fetch_graph_data_empty_graph_runs_end_to_end() -> None:
    # An empty graph has no metrics, so the livestatus-backed RRD source is never queried. The handler
    # therefore runs end to end (evaluate_graphs -> EvaluateGraph -> evaluated_to_response)
    # and returns an empty, fallback-ranged response -- guarding the real wiring without a livestatus
    # fixture.
    graph = Graph(name="g", title="t", kind="template")
    request = GraphFetchRequest(
        internal=serialize_graphs([graph]),
        requested_time_range=ApiTimeRange(start=0, end=60, step=10),
        consolidation_function="avg",
    )
    response = fetch_graph_data_v1(_api_context(), request)
    assert response.metrics == []
    assert response.horizontal_lines == []
    assert response.time_range == ApiTimeRange(start=0, end=60, step=10)


@pytest.mark.usefixtures("load_config")
def test_fetch_graph_data_invalid_internal_raises_500() -> None:
    request = GraphFetchRequest(
        internal={"garbage": "data"},
        requested_time_range=ApiTimeRange(start=0, end=60, step=10),
        consolidation_function="avg",
    )
    with pytest.raises(ProblemException) as exc_info:
        fetch_graph_data_v1(_api_context(), request)
    assert exc_info.value.code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert "Failed to evaluate graph" in exc_info.value.detail


@pytest.mark.usefixtures("load_config")
def test_fetch_graph_data_unknown_graph_kind_raises_500() -> None:
    # Routing is by the graph's own kind; an unregistered kind has no dispatcher and fails evaluation.
    request = GraphFetchRequest(
        internal={"graphs": [{"kind": "does-not-exist"}]},
        requested_time_range=ApiTimeRange(start=0, end=60, step=10),
        consolidation_function="avg",
    )
    with pytest.raises(ProblemException) as exc_info:
        fetch_graph_data_v1(_api_context(), request)
    assert exc_info.value.code == HTTPStatus.INTERNAL_SERVER_ERROR


@pytest.mark.usefixtures("load_config")
def test_fetch_graph_data_livestatus_failure_raises_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise(_graphs: object, _options: object) -> None:
        raise MKLivestatusSocketError("connection refused")

    monkeypatch.setattr(fetch_graph_data_module, "evaluate_graphs", _raise)
    request = GraphFetchRequest(
        internal=serialize_graphs([Graph(name="g", title="t", kind="template")]),
        requested_time_range=ApiTimeRange(start=0, end=60, step=10),
        consolidation_function="avg",
    )
    with pytest.raises(ProblemException) as exc_info:
        fetch_graph_data_v1(_api_context(), request)
    assert exc_info.value.code == HTTPStatus.SERVICE_UNAVAILABLE
    assert "connection refused" in exc_info.value.detail


@pytest.mark.usefixtures("load_config")
def test_fetch_graph_data_multiple_internal_graphs_raises_500() -> None:
    graphs = [
        Graph(name="g1", title="t1", kind="template"),
        Graph(name="g2", title="t2", kind="template"),
    ]
    request = GraphFetchRequest(
        internal=serialize_graphs(graphs),
        requested_time_range=ApiTimeRange(start=0, end=60, step=10),
        consolidation_function="avg",
    )
    with pytest.raises(ProblemException) as exc_info:
        fetch_graph_data_v1(_api_context(), request)
    assert exc_info.value.code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert "Expected exactly one graph" in exc_info.value.detail
    assert "got 2" in exc_info.value.detail


def _capture_request(
    monkeypatch: pytest.MonkeyPatch, captured: dict[str, EvaluationOptions]
) -> None:
    def _capture(
        _graphs: Sequence[Mapping[str, object]], options: EvaluationOptions
    ) -> EvaluatedGraphs:
        captured["options"] = options
        return EvaluatedGraphs(
            graphs=[
                EvaluatedGraph(
                    name="g",
                    title="t",
                    time_range=TimeRange(start=0, end=30, step=10),
                    vertical_range=None,
                    stacks=[],
                    lines=[],
                )
            ],
            diagnostics=FetchDiagnostics(),
        )

    monkeypatch.setattr(fetch_graph_data_module, "evaluate_graphs", _capture)


@pytest.mark.usefixtures("load_config")
def test_fetch_graph_data_passes_combination_mode_into_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, EvaluationOptions] = {}
    _capture_request(monkeypatch, captured)
    fetch_graph_data_v1(
        _api_context(),
        GraphFetchRequest(
            internal=serialize_graphs([Graph(name="g", title="t", kind="template")]),
            requested_time_range=ApiTimeRange(start=0, end=60, step=10),
            consolidation_function="avg",
            combination_mode="stacked",
        ),
    )
    assert captured["options"].combination_mode == "stacked"


@pytest.mark.usefixtures("load_config")
def test_fetch_graph_data_asks_each_rrd_for_the_neighbours_of_the_archive_serving_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, EvaluationOptions] = {}
    _capture_request(monkeypatch, captured)

    fetch_graph_data_v1(
        _api_context(),
        GraphFetchRequest(
            internal=serialize_graphs([Graph(name="g", title="t", kind="template")]),
            requested_time_range=ApiTimeRange(start=100, end=160, step=10),
            consolidation_function="avg",
        ),
    )

    assert captured["options"].include_edge_neighbours


@pytest.mark.usefixtures("load_config")
def test_fetch_graph_data_omits_combination_mode_when_not_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, EvaluationOptions] = {}
    _capture_request(monkeypatch, captured)
    fetch_graph_data_v1(
        _api_context(),
        GraphFetchRequest(
            internal=serialize_graphs([Graph(name="g", title="t", kind="template")]),
            requested_time_range=ApiTimeRange(start=0, end=60, step=10),
            consolidation_function="avg",
        ),
    )
    assert captured["options"].combination_mode is None


def test_evaluated_to_response_carries_the_lines_and_the_scalars() -> None:
    unit = Unit(notation=DecimalNotation("X"), precision=AutoPrecision(2))
    metric = RRDMetric(
        host_name=HostName("h"), service_name=ServiceName("svc"), metric_name=MetricName("m")
    )
    graph = Graph(
        name="g",
        title="My Graph",
        kind="template",
        lines=[
            Line(
                curve=Curve(
                    quantity=metric,
                    attributes=CurveAttributes(title="Line", unit=unit, color="#0000ff"),
                ),
                inverse=False,
            )
        ],
        rules=[
            Rule(
                curve=Curve(
                    quantity=ScalarOf(metric=metric, scalar_kind=ScalarKind.WARNING),
                    attributes=CurveAttributes(title="Warning", unit=unit, color="#ffcc00"),
                ),
                inverse=False,
            )
        ],
    )
    time_range = TimeRange(start=0, end=30, step=10)

    class _FetchData:
        diagnostics = FetchDiagnostics()

        def __call__(
            self,
            metrics: Sequence[MetricProtocol],
            *,
            time_range: TimeRange,
        ) -> Mapping[MetricProtocol, Sequence[FetchedData]]:
            return {
                rrd_metric: [
                    FetchedData(
                        performance_data=PerformanceData(value=5.0, warning=80.0),
                        time_series=TimeSeries(time_range=time_range, values=[1.0, None, 3.0]),
                    )
                ]
                for rrd_metric in metrics
                if isinstance(rrd_metric, RRDMetric)
            }

    [evaluated] = EvaluateGraph(
        time_range,
        _FetchData(),
        window_of=requested_window,
        diagnostics=FetchDiagnostics(),
    )(graph).graphs
    response = evaluated_to_response(
        evaluated,
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.CELSIUS,
    )

    # The header reads this title, so the fetch is what substitutes a plug-in's title expression.
    assert response.title == "My Graph"
    [line] = response.metrics
    assert line.metadata.title == "Line"
    assert line.metadata.color == "#0000ff"
    assert line.data_points == [1.0, None, 3.0]
    [horizontal_line] = response.horizontal_lines
    # The legend labels a threshold line with this title; its name is the structural id the
    # show/hide toggle keys on, which is no label a user should read.
    assert horizontal_line.title == "Warning"
    assert (horizontal_line.value, horizontal_line.color) == (80.0, "#ffcc00")
    # The legend renders the value with the unit of the metric the line bounds, as it does a
    # metric's own values - without it the raw number is all it can show.
    assert horizontal_line.unit == ApiUnitFormat.from_shared(
        user_unit_format(unit, TemperatureUnit.CELSIUS)[0]
    )


def test_evaluated_to_response_keeps_a_metric_whose_rrd_holds_no_series() -> None:
    """A metric with performance data but no time series serializes with null-valued points.

    Dropping it instead would be indistinguishable from a graph with fewer metrics.
    """
    unit = Unit(notation=DecimalNotation("X"), precision=AutoPrecision(2))
    metric = RRDMetric(
        host_name=HostName("h"), service_name=ServiceName("svc"), metric_name=MetricName("m")
    )
    graph = Graph(
        name="g",
        title="My Graph",
        kind="template",
        lines=[
            Line(
                curve=Curve(
                    quantity=metric,
                    attributes=CurveAttributes(title="Line", unit=unit, color="#0000ff"),
                ),
                inverse=False,
            )
        ],
    )
    time_range = TimeRange(start=0, end=30, step=10)

    class _FetchData:
        diagnostics = FetchDiagnostics()

        def __call__(
            self,
            metrics: Sequence[MetricProtocol],
            *,
            time_range: TimeRange,  # noqa: ARG002
        ) -> Mapping[MetricProtocol, Sequence[FetchedData]]:
            return {
                rrd_metric: [
                    FetchedData(
                        performance_data=PerformanceData(value=5.0),
                        time_series=None,
                    )
                ]
                for rrd_metric in metrics
                if isinstance(rrd_metric, RRDMetric)
            }

    [evaluated] = EvaluateGraph(
        time_range,
        _FetchData(),
        window_of=requested_window,
        diagnostics=FetchDiagnostics(),
    )(graph).graphs
    response = evaluated_to_response(
        evaluated,
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.CELSIUS,
    )

    [line] = response.metrics
    assert line.data_points == [None, None, None]


def test_evaluated_to_response_converts_the_values_to_the_users_temperature_unit() -> None:
    unit = Unit(notation=DecimalNotation("°C"), precision=AutoPrecision(2))
    metric = RRDMetric(
        host_name=HostName("h"), service_name=ServiceName("svc"), metric_name=MetricName("temp")
    )
    graph = Graph(
        name="g",
        title="Temperature",
        kind="template",
        lines=[
            Line(
                curve=Curve(
                    quantity=metric,
                    attributes=CurveAttributes(title="Temperature", unit=unit, color="#0000ff"),
                ),
                inverse=False,
            )
        ],
        rules=[
            Rule(
                curve=Curve(
                    quantity=ScalarOf(metric=metric, scalar_kind=ScalarKind.WARNING),
                    attributes=CurveAttributes(
                        title="Warning of Temperature", unit=unit, color="#ffcc00"
                    ),
                ),
                inverse=False,
            )
        ],
    )
    time_range = TimeRange(start=0, end=30, step=10)

    class _FetchData:
        diagnostics = FetchDiagnostics()

        def __call__(
            self,
            metrics: Sequence[MetricProtocol],
            *,
            time_range: TimeRange,
        ) -> Mapping[MetricProtocol, Sequence[FetchedData]]:
            return {
                rrd_metric: [
                    FetchedData(
                        performance_data=PerformanceData(value=20.0, warning=70.0),
                        time_series=TimeSeries(time_range=time_range, values=[20.0, None, 70.0]),
                    )
                ]
                for rrd_metric in metrics
                if isinstance(rrd_metric, RRDMetric)
            }

    [evaluated] = EvaluateGraph(
        time_range,
        _FetchData(),
        window_of=requested_window,
        diagnostics=FetchDiagnostics(),
    )(graph).graphs
    response = evaluated_to_response(
        evaluated,
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.FAHRENHEIT,
    )

    [line] = response.metrics
    assert line.data_points == [68.0, None, 158.0]
    assert line.metadata.unit.symbol == "°F"
    # Already converted, so the frontend's own conversion must leave the numbers alone.
    assert line.metadata.unit.convertible is False
    [horizontal_line] = response.horizontal_lines
    assert horizontal_line.value == 158.0
    assert horizontal_line.unit.symbol == "°F"


def test_evaluated_to_response_leaves_a_non_temperature_unit_alone() -> None:
    unit = Unit(notation=DecimalNotation("X"), precision=AutoPrecision(2))
    metric = RRDMetric(
        host_name=HostName("h"), service_name=ServiceName("svc"), metric_name=MetricName("m")
    )
    graph = Graph(
        name="g",
        title="t",
        kind="template",
        lines=[
            Line(
                curve=Curve(
                    quantity=metric,
                    attributes=CurveAttributes(title="Line", unit=unit, color="#0000ff"),
                ),
                inverse=False,
            )
        ],
    )
    time_range = TimeRange(start=0, end=10, step=10)

    class _FetchData:
        diagnostics = FetchDiagnostics()

        def __call__(
            self,
            metrics: Sequence[MetricProtocol],
            *,
            time_range: TimeRange,
        ) -> Mapping[MetricProtocol, Sequence[FetchedData]]:
            return {
                rrd_metric: [
                    FetchedData(
                        performance_data=PerformanceData(value=20.0),
                        time_series=TimeSeries(time_range=time_range, values=[20.0]),
                    )
                ]
                for rrd_metric in metrics
                if isinstance(rrd_metric, RRDMetric)
            }

    [evaluated] = EvaluateGraph(
        time_range,
        _FetchData(),
        window_of=requested_window,
        diagnostics=FetchDiagnostics(),
    )(graph).graphs
    response = evaluated_to_response(
        evaluated,
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.FAHRENHEIT,
    )

    [line] = response.metrics
    assert line.data_points == [20.0]
    assert line.metadata.unit.symbol == "X"


def test_evaluated_to_response_carries_the_attributes_of_the_fetched_series() -> None:
    # A metric fetched from a backend carries the attributes of its series; the legend shows them, so
    # the response has to spell them out - flattened, with the name of the kind each belongs to.
    unit = Unit(notation=DecimalNotation("X"), precision=AutoPrecision(2))
    time_range = TimeRange(start=0, end=30, step=10)
    evaluated = EvaluatedGraph(
        name="g",
        title="t",
        time_range=TimeRange(start=0, end=30, step=10),
        vertical_range=None,
        stacks=[],
        lines=[
            EvaluatedLine(
                curve=EvaluatedCurve(
                    id="c",
                    attributes=CurveAttributes(title="Line", unit=unit, color="#0000ff"),
                    value=1.0,
                    time_series=TimeSeries(time_range=time_range, values=[1.0]),
                    series_attributes={
                        "resource": {"service.name": "checkout", "host.name": "h0"},
                        "scope": {"name": "otel"},
                    },
                ),
                inverse=False,
            )
        ],
    )

    response = evaluated_to_response(
        evaluated,
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.CELSIUS,
    )

    [metric] = response.metrics
    assert [
        (attribute.kind, attribute.name, attribute.value)
        for attribute in metric.metadata.attributes
    ] == [
        ("resource", "host.name", "h0"),
        ("resource", "service.name", "checkout"),
        ("scope", "name", "otel"),
    ]


def test_evaluated_to_response_leaves_an_rrd_metric_without_attributes() -> None:
    unit = Unit(notation=DecimalNotation("X"), precision=AutoPrecision(2))
    time_range = TimeRange(start=0, end=30, step=10)
    evaluated = EvaluatedGraph(
        name="g",
        title="t",
        time_range=TimeRange(start=0, end=30, step=10),
        vertical_range=None,
        stacks=[],
        lines=[
            EvaluatedLine(
                curve=EvaluatedCurve(
                    id="c",
                    attributes=CurveAttributes(title="Line", unit=unit, color="#0000ff"),
                    value=1.0,
                    time_series=TimeSeries(time_range=time_range, values=[1.0]),
                ),
                inverse=False,
            )
        ],
    )

    response = evaluated_to_response(
        evaluated,
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.CELSIUS,
    )

    [metric] = response.metrics
    assert metric.metadata.attributes == []


def test_evaluated_to_response_names_the_service_a_curve_draws() -> None:
    unit = Unit(notation=DecimalNotation("X"), precision=AutoPrecision(2))
    time_range = TimeRange(start=0, end=30, step=10)
    evaluated = EvaluatedGraph(
        name="g",
        title="t",
        time_range=time_range,
        vertical_range=None,
        stacks=[],
        lines=[
            EvaluatedLine(
                curve=EvaluatedCurve(
                    id="c",
                    attributes=CurveAttributes(title="Line", unit=unit, color="#0000ff"),
                    value=1.0,
                    time_series=TimeSeries(time_range=time_range, values=[1.0]),
                    origin=Service(
                        site_id=SiteID("s1"),
                        host_name=HostName("h0"),
                        service_name=ServiceName("CPU load"),
                    ),
                ),
                inverse=False,
            )
        ],
    )

    response = evaluated_to_response(
        evaluated,
        diagnostics=FetchDiagnostics(),
        temperature_unit=TemperatureUnit.CELSIUS,
    )

    [metric] = response.metrics
    assert metric.metadata.origin == ApiCurveOrigin(
        site_id="s1", host_name="h0", service_description="CPU load"
    )


def _init_setup_git_repo(config_dir: Path) -> None:
    """Initialize a Setup GIT repo, then rewrite a tracked file to leave the tree dirty."""
    tracked = config_dir / "multisite.d" / "wato" / "global.mk"
    tracked.parent.mkdir(parents=True, exist_ok=True)
    tracked.write_text("# committed\n")

    def _git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=config_dir, check=True, capture_output=True)

    _git("init", "-q")
    _git("config", "user.email", "check_mk")
    _git("config", "user.name", "check_mk")
    _git("add", "-A")
    _git("commit", "-q", "-m", "Initialized GIT for Checkmk")
    tracked.write_text("# rewritten by cmk-update-config\n")


@pytest.mark.usefixtures("with_admin_login")
def test_fetch_graph_data_does_not_commit_the_setup_git_repo(
    aut_user_auth_wsgi_app: WebTestAppForCMK,
    set_config: SetConfig,
) -> None:
    config_dir = cmk.utils.paths.default_config_dir
    _init_setup_git_repo(config_dir)
    body = json.dumps(
        {
            "internal": json.dumps(serialize_graphs([Graph(name="g", title="t", kind="template")])),
            "requested_time_range": {"start": 0, "end": 60, "step": 10},
            "consolidation_function": "avg",
        }
    )

    with set_config(wato_use_git=True):
        resp = aut_user_auth_wsgi_app.post(
            "/NO_SITE/check_mk/api/internal/domain-types/graph/actions/fetch_data/invoke",
            params=body,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )

    assert resp.status_code == HTTPStatus.OK, resp.text
    log = subprocess.run(
        ["git", "log", "--format=%s"], cwd=config_dir, check=True, capture_output=True, text=True
    ).stdout.splitlines()
    assert log == ["Initialized GIT for Checkmk"]
