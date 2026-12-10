#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Security validators added before the public release.

Covers the user-supplied-URL allowlist, map-object XSS rejection, dyngroup
Livestatus-filter injection, connection-URL SSRF mitigations, and secret
redaction. SVG safety is covered separately in the GUI's ``test_image_security``
(image handling is GUI-owned now).
"""

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest
from pydantic import ValidationError

from cmk.maps.backend.connections import livestatus
from cmk.maps.backend.connections.base import MonitoringScope
from cmk.maps.backend.core.config import settings
from cmk.maps.backend.integrations import checkmk_sites
from cmk.maps.backend.schemas.connection import (
    _validate_safe_url,
    _validate_socket_path,
    ConnectionConfig,
    REDACTED_SECRET,
    to_list_entry,
)
from cmk.maps.backend.schemas.map import (
    GeoView,
    MapElement,
    MapElementUpdate,
)
from cmk.maps.shared.validators import (
    coerce_asset_ref,
    coerce_url_target,
    coerce_user_url,
    is_valid_map_name,
    validate_graph_url,
    validate_image_url,
    validate_tile_url,
    validate_user_url,
)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("floorplan.png", id="library-filename"),
        pytest.param("logout.py", id="library-filename-of-any-kind"),
        pytest.param("https://example.com/logo.svg", id="image-url"),
    ],
)
def test_validate_image_url_accepts_images(value: str) -> None:
    assert validate_image_url(value) == value


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("/heute/check_mk/logout.py", id="page"),
        pytest.param("/heute/check_mk/images/logo.png", id="site-image"),
        pytest.param("http:logo.png", id="no-host"),
        pytest.param("../check_mk/logout.py", id="relative-page"),
        pytest.param("/logo.png?reload=1", id="query"),
        pytest.param("./logout.py#.png", id="fragment"),
        pytest.param(
            "https://mon.example/heute/check_mk/maps/backgrounds/0123456789abcdef__floor.png",
            id="map-background",
        ),
        pytest.param(
            "https://mon.example/heute/check_mk/maps/images/../%62ackgrounds/floor.png",
            id="map-background-encoded",
        ),
    ],
)
def test_validate_image_url_rejects_other_urls(value: str) -> None:
    with pytest.raises(ValueError):
        validate_image_url(value)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("https://{s}.tile.example/{z}/{x}/{y}.png", id="template"),
        pytest.param("http://tiles.internal:8080/{z}/{x}/{y}.png", id="http-with-port"),
        pytest.param("https://tile-{s}.example/{z}/{x}/{-y}{r}.png", id="every-placeholder"),
    ],
)
def test_validate_tile_url_accepts_absolute_urls(value: str) -> None:
    assert validate_tile_url(value) == value
    GeoView.model_validate({"tile_url": value})


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("/heute/check_mk/logout.py", id="site-path"),
        pytest.param("tiles/{z}/{x}/{y}.png", id="relative"),
        pytest.param("ftp://tiles.example/{z}/{x}/{y}.png", id="other-scheme"),
        pytest.param("https://tiles.example/{z}/{x}/{y}.png?key={apikey}", id="other-placeholder"),
        pytest.param("https://tiles.example/{ z}/{x}/{y}.png", id="spaced-placeholder"),
        pytest.param("https://tiles.example/{z/{x}/{y}.png", id="unclosed-placeholder"),
        pytest.param("https://tiles.example{r}/{z}/{x}/{y}.png", id="tile-placeholder-in-host"),
        pytest.param("https://user{z}@tiles.example/{z}/{x}/{y}.png", id="placeholder-in-userinfo"),
        pytest.param(
            "https://mon.example/heute/check_mk/maps/backgrounds/{z}_{x}_{y}.png",
            id="map-background",
        ),
        pytest.param(
            "https://mon.example/heute/check_mk/maps/backgrounds{r}/{z}_{x}_{y}.png",
            id="map-background-behind-placeholder",
        ),
        pytest.param(
            "https://mon.example/heute/check_mk\\maps\\backgrounds\\{z}_{x}_{y}.png",
            id="map-background-backslash",
        ),
    ],
)
def test_validate_tile_url_rejects_other_urls(value: str) -> None:
    with pytest.raises(ValueError):
        validate_tile_url(value)
    with pytest.raises(ValidationError):
        GeoView.model_validate({"tile_url": value})


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("https://grafana.example/render/d-solo/x?panelId=2", id="external"),
        pytest.param("/heute/check_mk/graph_image.py?request=x", id="site-graph"),
        pytest.param("view.py?view_name=allhosts", id="site-view"),
        pytest.param("../check_mk/dashboard.py?name=main", id="site-dashboard"),
    ],
)
def test_validate_graph_url_accepts_external_urls_and_read_only_site_pages(value: str) -> None:
    assert validate_graph_url(value) == value


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("/heute/check_mk/logout.py", id="site-page"),
        pytest.param("/heute/check_mk/view.py/../logout.py", id="dot-segments"),
        pytest.param("view.py\\..\\logout.py", id="backslash"),
        pytest.param("mailto:ops@example.com", id="other-scheme"),
        pytest.param(
            "https://mon.example/heute/check_mk/maps/backgrounds/0123456789abcdef__floor.png",
            id="map-background",
        ),
        pytest.param(
            "https://mon.example/heute/check_mk\\maps\\backgrounds\\0123456789abcdef__floor.png",
            id="map-background-backslash",
        ),
    ],
)
def test_validate_graph_url_rejects_other_urls(value: str) -> None:
    with pytest.raises(ValueError):
        validate_graph_url(value)


# --- validate_user_url: scheme allowlist + rejection ---


@pytest.mark.parametrize(
    "url",
    [
        pytest.param(None, id="none"),
        pytest.param("", id="empty"),
        pytest.param("https://example.com/x", id="https"),
        pytest.param("http://example.com/x", id="http"),
        pytest.param("mailto:ops@example.com", id="mailto"),
        pytest.param("tel:+491234567", id="tel"),
        pytest.param("ssh://switch01", id="ssh"),
        pytest.param("telnet://switch01", id="telnet"),
        pytest.param("rdp://winserver", id="rdp"),
        pytest.param("vnc://kvm01", id="vnc"),
        pytest.param("ftp://files.example.com", id="ftp"),
        pytest.param("/relative/path?x=1", id="relative-path"),
        pytest.param("view.py?view_name=host", id="scheme-less-relative"),
    ],
)
def test_validate_user_url_accepts_allowlisted(url: str | None) -> None:
    assert validate_user_url(url) == (url.strip() if url else url)


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("javascript:alert(1)", id="javascript"),
        pytest.param("JavaScript:alert(1)", id="javascript-mixed-case"),
        pytest.param("data:text/html,<script>", id="data"),
        pytest.param("vbscript:msgbox(1)", id="vbscript"),
        pytest.param("file:///etc/passwd", id="file"),
        pytest.param("blob:https://x/y", id="blob"),
        pytest.param("chrome://settings", id="chrome"),
        pytest.param("about:blank", id="about"),
        # Protocol-relative URLs inherit the page scheme and point off-site.
        pytest.param("//cdn.example.com/x", id="protocol-relative"),
        pytest.param("/\\cdn.example.com/x", id="protocol-relative-backslash"),
        # Browsers strip ASCII control chars when parsing, so these would still
        # execute on click — the validator must reject them outright.
        pytest.param("java\tscript:alert(1)", id="tab-in-scheme"),
        pytest.param("java\nscript:alert(1)", id="newline-in-scheme"),
        pytest.param("java\rscript:alert(1)", id="cr-in-scheme"),
        pytest.param("\x01javascript:alert(1)", id="leading-control"),
        pytest.param("http://example.com/" + "a" * 5000, id="overlong"),
    ],
)
def test_validate_user_url_rejects_dangerous(url: str) -> None:
    with pytest.raises(ValueError):
        validate_user_url(url)


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("ssh://-oProxyCommand=curl+evil@switch01", id="option-as-user"),
        pytest.param("ssh://-oProxyCommand=curl", id="option-as-host"),
        pytest.param("telnet://-evil@switch01", id="telnet-option-as-user"),
        pytest.param("rdp://ops@-evil", id="option-as-host-with-user"),
        pytest.param("vnc://kvm01%20-evil", id="escaped-space"),
        pytest.param("ssh://kvm01 -evil", id="literal-space"),
        pytest.param("ssh://", id="no-host"),
        pytest.param("ssh://switch01:-oProxyCommand=curl", id="option-as-port"),
        pytest.param("ssh:\\\\-oProxyCommand=curl", id="backslashes"),
        pytest.param("ssh://ops@switch01/x\\-o", id="backslash-in-path"),
    ],
)
def test_validate_user_url_rejects_remote_handler_arguments(url: str) -> None:
    # A local ssh/telnet/rdp/vnc handler turns the URL into command arguments, so
    # the authority must not be readable as an option or split into several.
    with pytest.raises(ValueError):
        validate_user_url(url)


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("ssh://ops@switch01", id="user-and-host"),
        pytest.param("ssh://ops@switch01:2222/-not-an-option", id="port-and-path"),
        pytest.param("vnc://kvm-01.example.com:1", id="hyphen-inside-host"),
    ],
)
def test_validate_user_url_keeps_ordinary_remote_handler_urls(url: str) -> None:
    assert validate_user_url(url) == url


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(None, None, id="none-passthrough"),
        pytest.param("", "", id="empty-passthrough"),
        pytest.param("https://example.com/x", "https://example.com/x", id="good-passthrough"),
        pytest.param("javascript:alert(1)", None, id="bad-dropped"),
        pytest.param(123, None, id="non-string-dropped"),
    ],
)
def test_coerce_user_url_drops_invalid(value: object, expected: object) -> None:
    assert coerce_user_url(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(None, None, id="none-passthrough"),
        pytest.param("", "", id="empty-passthrough"),
        pytest.param("_blank", "_blank", id="blank-kept"),
        pytest.param("_self", "_self", id="self-kept"),
        pytest.param("_top", "_blank", id="top-folded"),
        pytest.param("_parent", "_blank", id="parent-folded"),
        pytest.param("victimframe", "_blank", id="named-frame-folded"),
        pytest.param(123, "_blank", id="non-string-folded"),
    ],
)
def test_coerce_url_target_folds_unsafe(value: object, expected: object) -> None:
    assert coerce_url_target(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(None, None, id="none-passthrough"),
        pytest.param("", "", id="empty-passthrough"),
        pytest.param("logo.png", "logo.png", id="bare-filename-kept"),
        pytest.param("abcd__mymap.token123.svg", "abcd__mymap.token123.svg", id="upload-name-kept"),
        pytest.param("../../check_mk/logout.py", None, id="traversal-dropped"),
        pytest.param("sub/dir.png", None, id="separator-dropped"),
        pytest.param("a\\b.png", None, id="backslash-dropped"),
        pytest.param("https://evil.example/x.png", None, id="url-dropped"),
        pytest.param(123, None, id="non-string-dropped"),
    ],
)
def test_coerce_asset_ref_folds_non_filenames(value: object, expected: object) -> None:
    assert coerce_asset_ref(value) == expected


# --- map-object URL validation + XSS rejection ---


@pytest.mark.parametrize("field", ["url", "hover_url", "graph_url"])
@pytest.mark.parametrize(
    "scheme",
    [
        pytest.param("javascript:", id="javascript"),
        pytest.param("data:", id="data"),
        pytest.param("vbscript:", id="vbscript"),
        pytest.param("file:", id="file"),
        pytest.param("JavaScript:", id="javascript-mixed-case"),
        pytest.param("java\tscript:", id="tab-in-scheme"),
        pytest.param("java\nscript:", id="newline-in-scheme"),
        pytest.param("java\rscript:", id="cr-in-scheme"),
        pytest.param("\x01javascript:", id="leading-control"),
        pytest.param("blob:", id="blob"),
        pytest.param("chrome:", id="chrome"),
        pytest.param("about:", id="about"),
    ],
)
def test_map_element_rejects_xss_url_schemes(field: str, scheme: str) -> None:
    with pytest.raises(ValidationError):
        MapElement.model_validate({"id": "o1", "type": "image", field: scheme + "alert(1)"})
    with pytest.raises(ValidationError):
        MapElementUpdate.model_validate({field: scheme + "alert(1)"})


@pytest.mark.parametrize("field", ["url", "hover_url"])
@pytest.mark.parametrize(
    "url",
    [
        pytest.param("https://example.com/x", id="https"),
        pytest.param("http://example.com/x", id="http"),
        pytest.param("mailto:ops@example.com", id="mailto"),
        pytest.param("tel:+491234567", id="tel"),
        pytest.param("ssh://switch01", id="ssh"),
        pytest.param("rdp://winserver", id="rdp"),
        pytest.param("vnc://kvm01", id="vnc"),
        pytest.param("/relative/path?x=1", id="relative-path"),
        pytest.param("view.py?view_name=host", id="scheme-less-relative"),
    ],
)
def test_map_element_accepts_safe_urls(field: str, url: str) -> None:
    MapElement.model_validate({"id": "o1", "type": "image", field: url})


def test_map_element_rejects_protocol_relative_url() -> None:
    # ``//host`` is an off-site open-redirect vector, so the allowlist rejects it.
    with pytest.raises(ValidationError):
        MapElement.model_validate({"id": "o1", "type": "image", "url": "//cdn.example.com/x"})


# --- map-object color validation + CSS-injection rejection ---
# The colors are interpolated into hand-built marker HTML by the geo map
# renderer; the strict allowlist keeps attribute-breakout payloads out at the
# schema layer (the SPA additionally escapes them at the render sink).


@pytest.mark.parametrize(
    "field",
    ["line_color", "line_color_border", "label_border", "textbox_background", "textbox_border"],
)
def test_map_element_rejects_css_injection_colors(field: str) -> None:
    payload = '#fff" onmouseover="alert(1)'
    with pytest.raises(ValidationError):
        MapElement.model_validate({"id": "o1", "type": "image", field: payload})
    with pytest.raises(ValidationError):
        MapElementUpdate.model_validate({field: payload})


@pytest.mark.parametrize("field", ["color", "background"])
def test_label_config_rejects_css_injection_colors(field: str) -> None:
    with pytest.raises(ValidationError):
        MapElement.model_validate(
            {"id": "o1", "type": "image", "label": {field: '#000" onload="x'}}
        )


def test_display_config_rejects_a_css_injection_text_color() -> None:
    with pytest.raises(ValidationError):
        MapElement.model_validate(
            {"id": "o1", "type": "host", "display": {"mode": "text", "text_color": "red;x:y"}}
        )


@pytest.mark.parametrize("color", ["#fff", "#ffffff", "#ffffffff", "red", "transparent"])
def test_map_element_accepts_safe_colors(color: str) -> None:
    MapElement.model_validate({"id": "o1", "type": "image", "line_color": color})


# --- dyngroup filter injection (LQL / newline smuggling) ---
# The normalize_object_filter allowlist itself is pinned in the shared
# packages/cmk-maps/cmk_maps_tests/unit/test_filters.py; here we cover the map-validator
# wiring that runs it during schema validation.


def test_map_element_rejects_filter_injection() -> None:
    with pytest.raises(ValidationError):
        MapElement.model_validate(
            {"id": "d1", "type": "dyngroup", "object_filter": "Filter: a\\nStats: state = 0"}
        )


def test_map_element_update_normalises_filter() -> None:
    obj = MapElementUpdate.model_validate({"object_filter": "Filter: host_name ~ ^web"})
    assert obj.object_filter == "Filter: host_name ~ ^web\n"


@pytest.mark.parametrize("field", ["exclude_members", "exclude_member_states"])
@pytest.mark.parametrize(
    "pattern",
    [
        "x\nOr: 2",
        "x\\nOr: 2",  # literal backslash-n, a line break to dyngroup filters
        "x\rOr: 2",
        "x\x0bOr: 2",
        "x\x0cOr: 2",
        "x\u2028Or: 2",
        "x\x00",
    ],
)
def test_map_element_update_rejects_a_member_pattern_spanning_lines(
    field: str, pattern: str
) -> None:
    # A second line could add an ``Or:`` that makes the group condition optional.
    with pytest.raises(ValidationError):
        MapElementUpdate.model_validate({field: pattern})


@pytest.mark.parametrize(
    "element",
    [
        {"id": "h", "type": "host", "host_name": "web01", "exclude_members": "web01~~CPU"},
        {"id": "l", "type": "line", "host_name": "web01", "exclude_member_states": "~~CPU"},
    ],
)
def test_map_element_rejects_a_service_pattern_on_a_host(element: dict[str, object]) -> None:
    # NagVis ignores host~~service on a host; storing it would look like it works.
    with pytest.raises(ValidationError):
        MapElement.model_validate(element)


def test_bundle_hosts_are_escaped_in_the_query(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _automation_connection()
    queries: list[str] = []

    async def _query(query: str) -> list[list[object]]:
        queries.append(query)
        return []

    monkeypatch.setattr(conn, "_query", _query)

    asyncio.run(conn.get_hosts_bundle_state(["h1", "h2\nColumns: name"]))

    lines = queries[0].split("\n")
    assert r"Filter: name ~ ^(?:h1|h2Columns:\ name)$" in lines
    assert not any(line.startswith("Columns:") for line in lines)


def _bundle_payload(
    model: type[MapElement | MapElementUpdate], hosts: list[str]
) -> dict[str, object]:
    # MapElement requires id/type; MapElementUpdate is an all-optional patch model.
    base: dict[str, object] = {"bundle_hosts": hosts}
    if model is MapElement:
        base |= {"id": "o1", "type": "host"}
    return base


@pytest.mark.parametrize("model", [MapElement, MapElementUpdate])
@pytest.mark.parametrize(
    "bad",
    [
        pytest.param("host\rStats: state = 0", id="cr"),
        pytest.param("host\nFilter: x", id="lf"),
        pytest.param("host evil", id="space"),
        pytest.param("host\x00", id="nul"),
        pytest.param("host\\nFilter: x", id="backslash-n"),
        pytest.param("-host", id="leading-dash"),
        pytest.param("", id="empty"),
    ],
)
def test_bundle_hosts_reject_non_hostname_entries(
    model: type[MapElement | MapElementUpdate], bad: str
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(_bundle_payload(model, [bad]))


@pytest.mark.parametrize("model", [MapElement, MapElementUpdate])
def test_bundle_hosts_accept_plain_host_names(model: type[MapElement | MapElementUpdate]) -> None:
    hosts = ["web-01", "db_02.example.com", "2001:db8::1", "::1"]
    obj = model.model_validate(_bundle_payload(model, hosts))
    assert obj.bundle_hosts == hosts


# --- AuthUser header escaping (the one query value that reaches a header) ---


def test_authuser_header_is_lqencoded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Every Filter: value is lqencode'd; AuthUser flows straight into a header
    # line, so it must be escaped too — a newline-bearing value would otherwise
    # inject arbitrary Livestatus header/query lines.
    monkeypatch.setattr(settings, "checkmk_omd_root", str(tmp_path))
    monkeypatch.setattr(checkmk_sites, "sites_mk_mtime", lambda: 0.0)
    monkeypatch.setattr(checkmk_sites, "load_sites", lambda: None)
    conn = livestatus.LivestatusConnection(
        socket_path=str(tmp_path / "tmp" / "run" / "live"), host=None
    )

    captured: dict[str, str] = {}

    class _FakeClient:
        def query(self, _query: object, add_headers: str = "") -> list[object]:
            captured["headers"] = add_headers
            return []

        def disconnect(self) -> None: ...

    monkeypatch.setattr(conn, "_make_singlesite_connection", _FakeClient)

    async def _query_as_evil() -> None:
        async with conn.with_monitoring_scope(MonitoringScope("evil\nStats: state = 0")):
            await conn.get_all_hosts_states()

    asyncio.run(_query_as_evil())

    headers = captured["headers"]
    assert headers.startswith("AuthUser: ")
    # A single header line: the injected newline was neutralised by lqencode.
    assert headers.count("\n") == 1
    assert "\nStats:" not in headers


@pytest.mark.parametrize("line_break", ["\r", "\x0b", "\x0c", "\x1c", "\x85", " ", " "])
def test_query_keeps_a_value_with_a_line_break_in_its_header(line_break: str) -> None:
    lql = f"GET hosts\nColumns: name\nFilter: name = a{line_break}{line_break}GET status\n"
    assert str(livestatus._lql_to_query(lql)) == lql  # noqa: SLF001


def _automation_connection() -> livestatus.LivestatusConnection:
    return livestatus.LivestatusConnection(
        socket_path="/var/run/live",
        host=None,
        checkmk_url="http://localhost/heute",
        automation_user="automation",
        automation_secret="secret",
    )


async def _rest_must_not_run(*_args: object) -> list[str]:
    raise AssertionError("automation credentials used without the user's visibility")


def test_metric_history_rest_path_requires_auth_user_visibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The REST path uses the connection's automation credentials, which see every
    # object. An object the requesting user cannot see (AuthUser-scoped _query
    # returns nothing) must yield no metrics and must never reach the REST call.
    conn = _automation_connection()

    async def _empty(_query: str) -> Sequence[object]:
        return []

    monkeypatch.setattr(conn, "_query", _empty)
    monkeypatch.setattr(conn, "_get_cmk_metric_names", _rest_must_not_run)

    result = asyncio.run(conn.get_metric_history("secret-host", "CPU", 0, 100))
    assert result.series == {}


def test_metric_history_rest_path_proceeds_when_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A visible object without perf_data clears the gate and asks the REST API for
    # its metric names (none here, so no time-series request follows).
    conn = _automation_connection()
    asked: list[str] = []

    async def _one_row(_query: str) -> Sequence[object]:
        return [[""]]

    async def _metric_names(host: str, *_args: object) -> list[str]:
        asked.append(host)
        return []

    monkeypatch.setattr(conn, "_query", _one_row)
    monkeypatch.setattr(conn, "_get_cmk_metric_names", _metric_names)

    asyncio.run(conn.get_metric_history("secret-host", "CPU", 0, 100))
    assert asked == ["secret-host"]


def test_metric_history_rest_path_fails_closed_without_livestatus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Without an answer from Livestatus the user's visibility is unknown, so the
    # automation credentials must not be used to look the metrics up instead.
    conn = _automation_connection()

    async def _timeout(_query: str) -> Sequence[object]:
        raise TimeoutError

    monkeypatch.setattr(conn, "_query", _timeout)
    monkeypatch.setattr(conn, "_get_cmk_metric_names", _rest_must_not_run)

    result = asyncio.run(conn.get_metric_history("secret-host", "CPU", 0, 100))
    assert result.series == {}


# --- connection URL validation (SSRF mitigations) ---


@pytest.mark.parametrize(
    "url",
    [
        pytest.param(None, id="none"),
        pytest.param("", id="empty"),
        pytest.param("/CMC/check_mk", id="relative-path"),
        pytest.param("http://localhost/heute", id="http-localhost"),
        pytest.param("https://monitor.example.com/check_mk", id="https-host"),
    ],
)
def test_connection_accepts_safe_urls(url: str | None) -> None:
    ConnectionConfig(id="b1", socket_path="/omd/live", checkmk_url=url)


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("javascript:alert(1)", id="javascript"),
        pytest.param("file:///etc/passwd", id="file"),
        pytest.param("data:text/html,<script>", id="data"),
        pytest.param("ftp://example.com", id="ftp"),
        pytest.param("http://user:pass@example.com", id="userinfo"),
        pytest.param("http://169.254.169.254/latest/meta-data", id="cloud-metadata"),
        pytest.param("/CMC/../../etc/passwd", id="relative-traversal"),
        pytest.param("http://example.com/" + "a" * 3000, id="overlong"),
    ],
)
def test_connection_rejects_dangerous_urls(url: str) -> None:
    with pytest.raises(ValidationError):
        ConnectionConfig(id="b1", host="h", checkmk_url=url)


@pytest.mark.parametrize(
    ("host", "socket_path", "url"),
    [
        pytest.param(
            "Monitor.example.com", None, "https://monitor.example.com./cmk", id="own-host"
        ),
        pytest.param("monitor.example.com", None, "/remote/check_mk", id="site-path"),
        pytest.param(None, "/omd/live", "http://127.0.0.1/heute", id="socket-loopback"),
    ],
)
def test_rest_credentials_may_go_to_the_connection_itself(
    host: str | None, socket_path: str | None, url: str
) -> None:
    ConnectionConfig(
        id="b1",
        host=host,
        socket_path=socket_path,
        checkmk_url=url,
        automation_user="automation",
        automation_secret="s3cr3t",
    )


@pytest.mark.parametrize(
    ("host", "socket_path", "url"),
    [
        pytest.param("monitor.example.com", None, "https://other.example.com/cmk", id="other-host"),
        pytest.param("monitor.example.com", None, "//other.example.com/cmk", id="scheme-relative"),
        pytest.param(None, "/omd/live", "https://monitor.example.com/cmk", id="socket-remote"),
    ],
)
def test_rest_credentials_go_nowhere_else(
    host: str | None, socket_path: str | None, url: str
) -> None:
    with pytest.raises(ValidationError):
        ConnectionConfig(
            id="b1",
            host=host,
            socket_path=socket_path,
            checkmk_url=url,
            automation_user="automation",
            automation_secret="s3cr3t",
        )


def test_validate_safe_url_passes_through_safe_value() -> None:
    assert _validate_safe_url("/CMC/check_mk") == "/CMC/check_mk"


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("file:///etc/passwd", id="file"),
        pytest.param("http://metadata.google.internal/x", id="gcp-metadata-host"),
        pytest.param("/CMC/../etc", id="relative-traversal"),
    ],
)
def test_validate_safe_url_rejects_dangerous_value(url: str) -> None:
    with pytest.raises(ValueError):
        _validate_safe_url(url)


# --- connection secret redaction ---


def test_list_entry_replaces_automation_secret() -> None:
    cfg = ConnectionConfig(id="b1", socket_path="/omd/live", automation_secret="real-secret")
    assert to_list_entry(cfg, full=True).automation_secret == REDACTED_SECRET


def test_list_entry_keeps_none_secret() -> None:
    cfg = ConnectionConfig(id="b1", socket_path="/omd/live")
    assert to_list_entry(cfg, full=True).automation_secret is None


def test_list_entry_drops_transport_without_configure() -> None:
    cfg = ConnectionConfig(id="b1", socket_path="/omd/live", automation_user="automation")
    entry = to_list_entry(cfg, full=False)
    assert entry.socket_path is None
    assert entry.automation_user is None


# --- socket-path validation (defense-in-depth against arbitrary-file probing) ---


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(None, id="none"),
        pytest.param("", id="empty"),
        pytest.param("/omd/sites/heute/tmp/run/live", id="absolute"),
        pytest.param("/omd/sites/my.site-1/tmp/run/live", id="absolute-with-punctuation"),
    ],
)
def test_validate_socket_path_accepts_safe(path: str | None) -> None:
    assert _validate_socket_path(path) == path


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        pytest.param("relative/live", "absolute", id="relative"),
        pytest.param("./live", "absolute", id="dot-relative"),
        pytest.param("/omd/../../etc/shadow", "'..'", id="traversal"),
        pytest.param("/live\x00/etc/shadow", "NUL", id="nul-byte"),
    ],
)
def test_validate_socket_path_rejects_dangerous(path: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        _validate_socket_path(path)


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("relative/live", id="relative"),
        pytest.param("/omd/../../etc/shadow", id="traversal"),
        pytest.param("/live\x00/etc/shadow", id="nul-byte"),
    ],
)
def test_connection_rejects_dangerous_socket_path(path: str) -> None:
    # The same reject branches must fire through the schema's field validator.
    with pytest.raises(ValidationError):
        ConnectionConfig(id="b1", socket_path=path)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("ok_name-1", True),
        ("", False),
        ("../escape", False),
        ("with space", False),
        ("a" * 100, True),
        ("a" * 101, False),
    ],
)
def test_is_valid_map_name(name: str, expected: bool) -> None:
    assert is_valid_map_name(name) is expected
