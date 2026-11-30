#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Unit tests for the legacy .cfg map parser.

Covers the block tokenizer, NagVis coordinate parsing (incl. percent offsets and
two-segment line bends), and the full ``convert_cfg`` conversion: global block,
host/service/line/shape/textbox/aggregation handling, line_type → line_style
mapping with template/global inheritance, weathermap metric defaults, url_target
frameset rewriting, and the geographic (worldmap/geomap) + container variants.

The "all objects" coverage runs off the shared ``all_objects_map`` fixture (see
``conftest.py``), an inlined NagVis map exercising every object and line type.
"""

from collections.abc import Mapping

import pytest

from cmk.gui.exceptions import MKUserError
from cmk.maps.backend.schemas.map import MapConfig as DaemonMapConfig
from cmk.maps.gui import _cfg_import
from cmk.maps.gui._cfg_import import (
    _line_coords,
    _MAX_OBJECT_SETTINGS_CHARS,
    _parse_blocks,
    _parse_coord,
    convert_cfg,
    decode_cfg,
    drop_member_filters,
    drop_unusable_filters,
    drop_unusable_urls,
    grid_site_warnings,
    map_name_from_filename,
    resolve_connection_ids,
)
from cmk.maps.gui.nagvis_geo import GeoFiles, WorldmapTable
from cmk.maps.shared.map_payload import MAP_OBJECTS_MAX, MapDisplay, MapObject, MapPayload


def _coord(v: str) -> int:
    return _parse_coord(v).value


def cfg_to_map(content: str, map_name: str) -> MapPayload:
    return convert_cfg(content, map_name)[0]


def test_parse_blocks_strips_hash_comments() -> None:
    text = "# top comment\ndefine global {\n    alias = Test\n}\n"
    blocks = _parse_blocks(text)
    assert len(blocks) == 1
    assert blocks[0][0] == "global"
    assert blocks[0][1]["alias"] == "Test"


def test_parse_blocks_strips_semicolon_comments() -> None:
    text = "; semicolon comment\ndefine host {\n    host_name = srv\n}\n"
    blocks = _parse_blocks(text)
    assert blocks[0][1]["host_name"] == "srv"


def test_parse_blocks_multiple_blocks() -> None:
    text = "define global {\n    alias = Map\n}\ndefine host {\n    host_name = h1\n}\n"
    blocks = _parse_blocks(text)
    assert len(blocks) == 2
    assert blocks[0][0] == "global"
    assert blocks[1][0] == "host"


def test_cfg_to_map_keeps_a_closing_brace_inside_a_value() -> None:
    content = (
        "define textbox {\n    text = <b>a}b</b>\n    x = 40\n}\n"
        "define host {\n    host_name = h1\n}\n"
    )
    textbox, host = cfg_to_map(content, "test")["objects"]
    assert textbox["label"]["text"] == "a}b"
    assert textbox["x"] == 40
    assert host.get("host_name") == "h1"


def test_cfg_to_map_reads_a_long_textbox_of_unclosed_tags_in_linear_time() -> None:
    text = "<font size" * 50_000
    [textbox] = cfg_to_map(f"define textbox {{\n    text = {text}\n}}\n", "test")["objects"]
    assert textbox["label"]["text"] == text


def test_cfg_to_map_drops_a_block_that_a_define_cuts_short() -> None:
    content = "define host {\n    host_name = h1\ndefine host {\n    host_name = h2\n}\n"
    assert [o.get("host_name") for o in cfg_to_map(content, "test")["objects"]] == ["h2"]


def test_decode_cfg_reads_a_latin1_file() -> None:
    assert decode_cfg("alias = München".encode("iso-8859-1")) == "alias = München"


def test_decode_cfg_drops_a_byte_order_mark() -> None:
    content = decode_cfg(b"\xef\xbb\xbfdefine global {\n    alias = A\n}\n")
    assert cfg_to_map(content, "test")["alias"] == "A"


def test_decode_cfg_drops_a_byte_order_mark_of_a_latin1_file() -> None:
    content = decode_cfg(b"\xef\xbb\xbfdefine global {\n    alias = M\xfcnchen\n}\n")
    assert cfg_to_map(content, "test")["alias"] == "München"


def test_parse_blocks_unknown_type_included() -> None:
    text = "define futuretype {\n    key = value\n}\n"
    blocks = _parse_blocks(text)
    assert len(blocks) == 1
    assert blocks[0][0] == "futuretype"
    assert blocks[0][1]["key"] == "value"


def test_coord_integer() -> None:
    assert _coord("100") == 100
    assert _coord("  42  ") == 42


def test_coord_negative() -> None:
    assert _coord("-50") == -50


def test_coord_percent_is_resolved_against_the_nominal_canvas() -> None:
    # NagVis sizes a percent against the background image, which the text-only
    # import cannot measure, so it resolves against the SPA's nominal canvas
    # (1920x1080) — objects keep their relative layout instead of collapsing onto
    # the origin. The axis picks the dimension.
    assert _coord("50%") == 960
    assert _parse_coord("50%", "y").value == 540
    assert _coord("50%100") == 1060
    assert _coord("0%-50") == -50


def test_coord_bare_percent_is_not_read_as_a_reference() -> None:
    # Regression: a bare ``50%`` (NagVis writes it) matched neither the percent nor
    # the relative pattern and every such object stacked at the origin.
    assert _parse_coord("50%").ref is None
    assert _coord("50%") != 0


def test_coord_relative_starts_at_the_origin_until_resolved() -> None:
    # The offset is NOT the absolute value: an unresolvable reference (dangling or
    # cyclic) would otherwise place the object at x=-40, off the canvas.
    coord = _parse_coord("other%-40")
    assert (coord.ref, coord.offset, coord.value) == ("other", -40, 0)


def test_coord_invalid_returns_zero() -> None:
    assert _coord("invalid") == 0
    assert _coord("abc%def") == 0


def test_coord_multi_dash_does_not_raise() -> None:
    # A malformed coordinate must fall back to 0 rather than raise.
    assert _coord("--5") == 0
    assert _coord("---7") == 0


def test_line_coords_comma_separated() -> None:
    x, y, x2, y2, mid_x, mid_y = _line_coords({"x": "10,20", "y": "30,40"})
    assert (x.value, y.value, x2.value, y2.value) == (10, 30, 20, 40)
    assert mid_x is None and mid_y is None


def test_line_coords_separate_keys() -> None:
    x, y, x2, y2, mid_x, mid_y = _line_coords({"x": "10", "y": "30", "x2": "20", "y2": "40"})
    assert (x.value, y.value, x2.value, y2.value) == (10, 30, 20, 40)
    assert mid_x is None and mid_y is None


def test_line_coords_defaults_to_zero() -> None:
    x, y, x2, y2, mid_x, mid_y = _line_coords({})
    assert (x.value, y.value, x2.value, y2.value) == (0, 0, 0, 0)
    assert mid_x is None and mid_y is None


def test_line_coords_three_points_keeps_endpoints_and_bend() -> None:
    # NagVis two-segment line: first/last are endpoints, middle is the bend.
    x, y, x2, y2, mid_x, mid_y = _line_coords({"x": "100,300,500", "y": "50,200,90"})
    assert (x.value, y.value, x2.value, y2.value) == (100, 50, 500, 90)
    assert mid_x is not None and mid_y is not None
    assert (mid_x.value, mid_y.value) == (300, 200)


def test_cfg_to_map_defaults() -> None:
    parsed_map = cfg_to_map("", "mymap")
    assert parsed_map["name"] == "mymap"
    assert parsed_map["alias"] == "mymap"
    assert parsed_map["objects"] == []


def test_cfg_to_map_global_alias() -> None:
    content = "define global {\n    alias = My Map\n}\n"
    parsed_map = cfg_to_map(content, "mymap")
    assert parsed_map["alias"] == "My Map"


def test_cfg_to_map_global_map_image() -> None:
    content = "define global {\n    map_image = bg.png\n}\n"
    parsed_map = cfg_to_map(content, "x")
    assert parsed_map["background_image"] == "bg.png"


def test_cfg_to_map_global_map_image_none_means_no_background() -> None:
    content = "define global {\n    map_image = none\n}\n"
    assert cfg_to_map(content, "test")["background_image"] is None


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("data centre.cfg", "data_centre"),
        ("a" * 150 + ".cfg", "a" * 100),  # the daemon caps the name at 100
        ("***.cfg", "___"),
        ("", "imported_map"),
    ],
)
def test_map_name_from_filename(filename: str, expected: str) -> None:
    assert map_name_from_filename(filename) == expected


def test_cfg_to_map_global_background_color() -> None:
    content = "define global {\n    background_color = #202020\n}\n"
    assert cfg_to_map(content, "x")["background_color"] == "#202020"


def test_cfg_to_map_global_background_color_invalid_is_dropped() -> None:
    content = "define global {\n    background_color = expression(alert(1))\n}\n"
    assert "background_color" not in cfg_to_map(content, "x")


@pytest.mark.parametrize(
    ("css", "hex_color"),
    [("rgb(1,2,3)", "#010203"), ("rgba(255, 128, 0, 0.5)", "#ff800080")],
)
def test_cfg_to_map_global_background_rgb_color_becomes_hex(css: str, hex_color: str) -> None:
    content = f"define global {{\n    background_color = {css}\n}}\n"
    assert cfg_to_map(content, "x")["background_color"] == hex_color


def test_cfg_to_map_global_iconset() -> None:
    content = "define global {\n    iconset = std_big\n}\n"
    parsed_map = cfg_to_map(content, "x")
    assert parsed_map["icon_size"] == 32


def _first_obj(parsed_map: MapPayload) -> MapObject:
    return parsed_map["objects"][0]


def test_cfg_to_map_host() -> None:
    content = (
        "define host {\n"
        "    object_id = 1\n"
        "    host_name = server1\n"
        "    x = 100\n"
        "    y = 200\n"
        "    only_hard_states = 1\n"
        "    recognize_services = 1\n"
        "}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["id"] == "host_1"
    assert obj["type"] == "host"
    assert obj["host_name"] == "server1"
    assert obj["x"] == 100
    assert obj["y"] == 200
    assert obj["only_hard_states"] is True
    assert obj["recognize_services"] is True


_HOST_COUNTING_BLOCKS = [
    "host {\n    host_name = s",
    "hostgroup {\n    hostgroup_name = g",
    "dyngroup {\n    object_filter = Filter: name ~ ^web",
]


@pytest.mark.parametrize("block", _HOST_COUNTING_BLOCKS)
def test_cfg_to_map_counts_services_as_nagvis_does_by_default(block: str) -> None:
    obj = _first_obj(cfg_to_map(f"define {block}\n}}\n", "test"))
    assert obj["recognize_services"] is True


@pytest.mark.parametrize("block", _HOST_COUNTING_BLOCKS)
def test_cfg_to_map_keeps_services_out_where_the_map_says_so(block: str) -> None:
    content = f"define {block}\n    recognize_services = 0\n}}\n"
    assert _first_obj(cfg_to_map(content, "test"))["recognize_services"] is False


def test_cfg_to_map_dynamic_group_of_services_has_no_services_to_count() -> None:
    content = "define dyngroup {\n    object_types = service\n    object_filter = Filter: x\n}\n"
    assert "recognize_services" not in _first_obj(cfg_to_map(content, "test"))


@pytest.mark.parametrize(
    "block",
    [
        "servicegroup {\n    servicegroup_name = g",
        "dyngroup {\n    object_filter = Filter: name ~ ^web",
    ],
)
def test_cfg_to_map_group_keeps_hard_states(block: str) -> None:
    content = f"define {block}\n    only_hard_states = 1\n}}\n"
    assert _first_obj(cfg_to_map(content, "test"))["only_hard_states"] is True


def test_cfg_to_map_service() -> None:
    content = (
        "define service {\n"
        "    object_id = 3\n"
        "    host_name = server1\n"
        "    service_description = CPU Load\n"
        "    x = 50\n"
        "    y = 60\n"
        "}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["id"] == "service_3"
    assert obj["type"] == "service"
    assert obj["host_name"] == "server1"
    assert obj["service_description"] == "CPU Load"


def test_cfg_to_map_line_weathermap() -> None:
    # The legacy format encodes weathermap-style lines via line_type 13/14/15
    # on a stateful service block (view_type=line). Each variant decomposes
    # into shape (arrow_inward) + perfdata-label mode + weather-color flag.
    content = (
        "define service {\n"
        "    object_id = 4\n"
        "    x = 10,20\n"
        "    y = 30,40\n"
        "    line_type = 15\n"
        "    view_type = line\n"
        "    host_name = router1\n"
        "    service_description = Traffic\n"
        "}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["id"] == "line_4"
    assert obj["type"] == "line"
    assert obj["line_style"] == "arrow_inward"
    assert obj["line_perfdata_label"] == "bandwidth"
    assert obj["line_weather_color"] is True
    assert obj["host_name"] == "router1"
    assert obj["service_description"] == "Traffic"


def test_cfg_to_map_line_plain_no_host() -> None:
    # line_type=12 is the truly plain, no-arrow line.
    content = "define line {\n    x = 0,10\n    y = 0,10\n    line_type = 12\n}\n"
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["line_style"] == "plain"
    assert "host_name" not in obj


@pytest.mark.parametrize(
    "nagvis_width, expected",
    [
        ("0", 1),  # NagVis hairline; the daemon's minimum is 1
        ("3", 6),  # NagVis stores the half-width, Maps the full stroke
        ("10", 20),
        ("15", 20),  # would be 30 — the daemon's maximum is 20
    ],
)
def test_cfg_to_map_line_width_stays_within_the_daemons_range(
    nagvis_width: str, expected: int
) -> None:
    content = f"define line {{\n    x = 0,10\n    y = 0,10\n    line_width = {nagvis_width}\n}}\n"
    assert _first_obj(cfg_to_map(content, "test"))["line_width"] == expected


def test_cfg_to_map_line_without_state_keeps_its_color() -> None:
    content = "define line {\n    x = 0,10\n    y = 0,10\n    line_color = #ff0000\n}\n"
    assert _first_obj(cfg_to_map(content, "test"))["line_color"] == "#ff0000"


def test_cfg_to_map_line_without_state_or_color_takes_the_maps_color() -> None:
    content = "define line {\n    x = 0,10\n    y = 0,10\n}\n"
    assert "line_color" not in _first_obj(cfg_to_map(content, "test"))


def test_cfg_to_map_line_with_state_is_colored_by_it() -> None:
    content = (
        "define service {\n    view_type = line\n    host_name = h\n"
        "    service_description = s\n    x = 0,10\n    y = 0,10\n    line_color = #ff0000\n}\n"
    )
    assert "line_color" not in _first_obj(cfg_to_map(content, "test"))


@pytest.mark.parametrize(
    "block, binding",
    [
        pytest.param(
            "hostgroup {\n    hostgroup_name = web\n",
            {"line_object_type": "hostgroup", "group_name": "web", "recognize_services": True},
            id="hostgroup",
        ),
        pytest.param(
            "servicegroup {\n    servicegroup_name = db\n",
            {"line_object_type": "servicegroup", "group_name": "db"},
            id="servicegroup",
        ),
        pytest.param(
            "map {\n    map_name = site-b\n",
            {"line_object_type": "map", "map_name": "site-b"},
            id="map",
        ),
        pytest.param(
            "aggr {\n    name = Hosts\n",
            {"line_object_type": "aggregation", "aggregation_id": "Hosts"},
            id="aggregation",
        ),
    ],
)
def test_cfg_to_map_line_keeps_the_object_it_shows(block: str, binding: dict[str, object]) -> None:
    content = f"define {block}    view_type = line\n    x = 0,10\n    y = 0,10\n}}\n"
    obj: dict[str, object] = dict(_first_obj(cfg_to_map(content, "test")))
    assert obj["type"] == "line"
    assert {key: obj.get(key) for key in binding} == binding


@pytest.mark.parametrize(
    "block",
    [
        "host {\n    host_name = h\n",
        "hostgroup {\n    hostgroup_name = web\n",
        "line {\n    host_name = h\n",
        "line {\n    service_description = CPU\n",
    ],
)
def test_cfg_to_map_line_without_service_carries_no_perfdata(block: str) -> None:
    content = (
        f"define {block}    view_type = line\n    line_type = 14\n    x = 0,10\n    y = 0,10\n}}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert not {"line_perfdata_label", "line_weather_color", "weathermap_metric"} & obj.keys()


def test_cfg_to_map_turns_nagvis_label_macros_into_placeholders() -> None:
    content = (
        "define service {\n    host_name = web01\n    service_description = CPU\n"
        "    label_text = [name]/[service_description]: [output] [perfdata] [alias]\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test"))["label"].get("text") == (
        "{{host}}/{{service}}: {{output}} {{perf_data}} {{alias}}"
    )


def test_cfg_to_map_labels_a_service_by_its_host_for_name() -> None:
    content = (
        "define service {\n    host_name = web01\n    service_description = CPU\n"
        "    label_text = [name]\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test"))["label"].get("text") == "{{host}}"


def test_cfg_to_map_keeps_a_label_macro_nagvis_does_not_fill_in() -> None:
    content = (
        "define host {\n    host_name = web01\n    label_text = [host_name] on [map_name] [x]\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test"))["label"].get("text") == (
        "[host_name] on [map_name] [x]"
    )


def test_cfg_to_map_fills_in_the_link_macros_nagvis_fills_in() -> None:
    content = (
        "define service {\n    host_name = web 01\n    service_description = CPU/load\n"
        "    url = [htmlcgi]/view.py?host=[host_name]&service=[service_description]\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test")).get("url") == (
        "./view.py?host=web%2001&service=CPU%2Fload"
    )


def test_cfg_to_map_leaves_out_a_link_into_nagvis() -> None:
    content = (
        "define map {\n    map_name = dc\n"
        "    url = [htmlbase]/index.php?mod=Map&act=view&show=[map_name]\n}\n"
    )
    assert "url" not in _first_obj(cfg_to_map(content, "test"))


def test_cfg_to_map_fills_in_only_the_name_of_the_objects_own_type() -> None:
    content = (
        "define hostgroup {\n    hostgroup_name = web\n"
        "    url = view.py?hostgroup=[hostgroup_name]&host=[host_name]&b=[backend_id]\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test")).get("url") == (
        "view.py?hostgroup=web&host=[host_name]&b=[backend_id]"
    )


def test_cfg_to_map_takes_the_gui_path_the_object_names() -> None:
    content = (
        "define host {\n    host_name = web01\n    htmlcgi = https://central.example.com/c/check_mk/\n"
        "    url = [htmlcgi]/view.py?host=[host_name]\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test")).get("url") == (
        "https://central.example.com/c/check_mk/view.py?host=web01"
    )


def test_cfg_to_map_breaks_a_label_where_nagvis_does() -> None:
    content = (
        "define host {\n    host_name = web01\n"
        "    label_text = <b>[name]</b><br>Rack&nbsp;4 &amp; 5 <-> core\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test"))["label"].get("text") == (
        "{{host}}\nRack 4 & 5 <-> core"
    )


def test_cfg_to_map_labels_a_map_by_its_title() -> None:
    content = (
        "define map {\n    map_name = dc\n    x = 10\n    y = 10\n"
        "    label_text = Go to [name] ([alias])\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test"))["label"].get("text") == (
        "Go to {{name}} ({{name}})"
    )


def test_cfg_to_map_line_color_border_invalid_is_dropped() -> None:
    content = "define line {\n    x = 0,10\n    y = 0,10\n    line_color_border = expression(alert(1))\n}\n"
    assert "line_color_border" not in _first_obj(cfg_to_map(content, "test"))


def test_cfg_to_map_line_default_type_is_arrow_end() -> None:
    # Default line_type is 11 (arrow_end) when omitted in the .cfg.
    content = "define line {\n    x = 0,10\n    y = 0,10\n}\n"
    assert _first_obj(cfg_to_map(content, "test"))["line_style"] == "arrow_end"


def test_cfg_to_map_line_bend_kept_as_mid() -> None:
    # A three-coordinate line keeps its endpoints and stores the bend as mid_*.
    content = "define line {\n    x = 100,300,500\n    y = 50,200,90\n    line_type = 13\n}\n"
    obj = _first_obj(cfg_to_map(content, "test"))
    assert (obj["x"], obj["y"], obj["x2"], obj["y2"]) == (100, 50, 500, 90)
    assert (obj["mid_x"], obj["mid_y"]) == (300, 200)


def test_cfg_to_map_line_two_points_has_no_mid() -> None:
    content = "define line {\n    x = 0,10\n    y = 0,10\n}\n"
    obj = _first_obj(cfg_to_map(content, "test"))
    assert "mid_x" not in obj and "mid_y" not in obj


def test_cfg_to_map_line_type_inherited_from_template() -> None:
    # NagVis lines often carry no explicit line_type — it comes from a
    # referenced template. Without resolving template > object these lines
    # silently fall back to the built-in default (11 = plain arrow).
    content = (
        "define template {\n    name = wm\n    line_type = 13\n}\n"
        "define line {\n    object_id = l1\n    x = 10,20\n    y = 30,40\n"
        "    host_name = h\n    service_description = s\n    use = wm\n}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["line_style"] == "arrow_inward"
    assert obj["line_perfdata_label"] == "percent"
    assert obj["line_weather_color"] is True
    assert "name" not in obj
    assert "use" not in obj


def test_cfg_to_map_element_line_type_overrides_template() -> None:
    content = (
        "define template {\n    name = wm\n    line_type = 13\n}\n"
        "define line {\n    object_id = l1\n    x = 10,20\n    y = 30,40\n"
        "    use = wm\n    line_type = 12\n}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["line_style"] == "plain"
    assert obj.get("line_weather_color") in (None, False)


def test_cfg_to_map_line_type_inherited_from_global() -> None:
    content = (
        "define global {\n    line_type = 13\n}\n"
        "define line {\n    object_id = l1\n    x = 10,20\n    y = 30,40\n"
        "    host_name = h\n    service_description = s\n}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["line_style"] == "arrow_inward"
    assert obj["line_weather_color"] is True


def test_cfg_to_map_global_backend_not_inherited_by_objects() -> None:
    # backend_id stays map-level: a global backend must not become a
    # per-object connection_id override.
    content = (
        "define global {\n    backend_id = primary\n}\n"
        "define line {\n    object_id = l1\n    x = 10,20\n    y = 30,40\n}\n"
    )
    parsed_map = cfg_to_map(content, "test")
    assert parsed_map["connection_id"] == "primary"
    assert "connection_id" not in _first_obj(parsed_map)


def test_cfg_to_map_weathermap_metric_defaults_to_in_out() -> None:
    # NagVis weathermap lines need no metric config; in/out are matched against
    # the service perfdata by the implicit "in"/"out" labels.
    content = (
        "define service {\n    object_id = l1\n    x = 10,20\n    y = 30,40\n"
        "    view_type = line\n    line_type = 13\n"
        "    host_name = sw1\n    service_description = Interface WAN\n}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["line_weather_color"] is True
    assert obj["weathermap_metric"] == "in"
    assert obj["weathermap_metric_out"] == "out"


def test_cfg_to_map_weathermap_explicit_label_wins() -> None:
    content = (
        "define service {\n    object_id = l1\n    x = 10,20\n    y = 30,40\n"
        "    view_type = line\n    line_type = 13\n    line_label_in = if_in_octets\n"
        "    host_name = sw1\n    service_description = Interface WAN\n}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["weathermap_metric"] == "if_in_octets"
    assert obj["weathermap_metric_out"] == "out"


def test_cfg_to_map_plain_line_gets_no_weathermap_metric() -> None:
    content = (
        "define line {\n    object_id = l1\n    x = 10,20\n    y = 30,40\n    line_type = 11\n}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["line_style"] == "arrow_end"
    assert "weathermap_metric" not in obj
    assert "weathermap_metric_out" not in obj


def test_cfg_to_map_default_z_is_ten_and_objects_inherit() -> None:
    # NagVis' global default is z=10; objects without explicit z stay unset
    # so the renderer resolves them against the map's default_z.
    content = "define host {\n    object_id = 1\n    host_name = h\n    x = 5\n    y = 6\n}\n"
    parsed_map = cfg_to_map(content, "test")
    assert parsed_map["default_z"] == 10
    assert "z" not in _first_obj(parsed_map)


def test_cfg_to_map_explicit_z_is_kept() -> None:
    content = "define host {\n    object_id=1\n    host_name=h\n    x=5\n    y=6\n    z=42\n}\n"
    assert _first_obj(cfg_to_map(content, "test"))["z"] == 42


def test_cfg_to_map_shape() -> None:
    content = "define shape {\n    object_id = 5\n    x = 50\n    y = 60\n    icon = img.png\n}\n"
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["id"] == "image_5"
    assert obj["type"] == "image"
    assert obj["image_src"] == "img.png"


def test_cfg_to_map_shape_keeps_its_links() -> None:
    content = (
        "define shape {\n    icon = img.png\n    x = 50\n    y = 60\n"
        "    url = https://example.com\n    hover_url = https://example.com/hover\n}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["url"] == "https://example.com"
    assert obj["hover_url"] == "https://example.com/hover"


@pytest.mark.parametrize(
    "setting, expected",
    [
        pytest.param("", {"color": "#ffffff"}, id="maps-label"),
        pytest.param(
            "    label_background = #ffffff\n",
            {"color": "#000000", "background": "#ffffff"},
            id="light-background-keeps-nagvis-black",
        ),
        pytest.param(
            "    label_color = #ff0000\n    label_border = #00ff00\n",
            {"color": "#ff0000", "border": "#00ff00"},
            id="explicit",
        ),
    ],
)
def test_cfg_to_map_keeps_only_the_label_colors_a_map_sets(
    setting: str, expected: dict[str, str]
) -> None:
    obj = _first_obj(cfg_to_map(f"define host {{\n    host_name = web\n{setting}}}\n", "test"))
    colors = {
        "color": obj["label"]["color"],
        "background": obj["label"]["background"],
        "border": obj.get("label_border"),
    }
    assert colors == {"background": "transparent", "border": None, **expected}


def test_cfg_to_map_object_keeps_its_label_length() -> None:
    content = "define hostgroup {\n    hostgroup_name = web\n    label_maxlen = 12\n}\n"
    assert _first_obj(cfg_to_map(content, "test"))["label_maxlen"] == 12


@pytest.mark.parametrize(
    "label_x, expected",
    [
        pytest.param("+30", {"x": 30, "align": "left"}, id="relative"),
        pytest.param("-30", {"x": -30, "align": "left"}, id="relative-negative"),
        pytest.param("0", {"x": 0, "align": "left"}, id="object-edge"),
        pytest.param("700", {"x": 600, "align": "left"}, id="map-coordinate"),
    ],
)
def test_cfg_to_map_starts_a_numbered_label_at_its_left_edge(
    label_x: str, expected: dict[str, object]
) -> None:
    content = f"define host {{\n    host_name = web\n    x = 100\n    label_x = {label_x}\n}}\n"
    label = _first_obj(cfg_to_map(content, "test"))["label"]
    assert {"x": label["x"], "align": label.get("align")} == expected


def test_cfg_to_map_centers_a_label_by_default() -> None:
    content = "define host {\n    host_name = web\n    x = 100\n}\n"
    label = _first_obj(cfg_to_map(content, "test"))["label"]
    assert (label["x"], label.get("align")) == (0, None)


@pytest.mark.parametrize(
    "label_y, expected",
    [
        pytest.param("+40", 40, id="relative"),
        pytest.param("-15", -15, id="relative-negative"),
        pytest.param("0", 0, id="object-edge"),
        pytest.param("120", -180, id="map-coordinate"),
        pytest.param("bottom", 22, id="below-the-icon"),
        # NagVis' own check rejects any keyword but ``bottom``.
        pytest.param("top", 22, id="unknown-keyword-below-the-icon"),
    ],
)
def test_cfg_to_map_puts_a_label_at_label_y(label_y: str, expected: int) -> None:
    content = f"define host {{\n    host_name = web\n    y = 300\n    label_y = {label_y}\n}}\n"
    assert _first_obj(cfg_to_map(content, "test"))["label"]["y"] == expected


def test_cfg_to_map_sizes_an_object_by_its_own_iconset() -> None:
    content = "define host {\n    host_name = web\n    iconset = std_big\n}\n"
    obj = _first_obj(cfg_to_map(content, "test"))
    assert (obj["display"].get("image_size"), obj["label"]["y"]) == (32, 32)


def test_cfg_to_map_puts_a_label_below_the_map_iconset() -> None:
    content = "define global {\n    iconset = std_small\n}\ndefine host {\n    host_name = web\n}\n"
    obj = _first_obj(cfg_to_map(content, "test"))
    assert (obj["display"].get("image_size"), obj["label"]["y"]) == (None, 16)


def test_parse_keeps_a_group_with_the_members_it_leaves_out() -> None:
    content = (
        "define hostgroup {\n    hostgroup_name = web\n    exclude_members = ^test-~~^CPU\n"
        "    exclude_member_states = ^db-\n}\n"
        "define servicegroup {\n    servicegroup_name = http\n    exclude_members = ^test-\n"
        "    view_type = line\n    x = 0,10\n    y = 0,10\n}\n"
    )
    map_cfg = cfg_to_map(content, "test")

    assert drop_member_filters(map_cfg) == []
    group, line = map_cfg["objects"]
    assert group["type"] == "hostgroup"
    assert group["group_name"] == "web"
    assert group["exclude_members"] == "^test-~~^CPU"
    assert group["exclude_member_states"] == "^db-"
    assert line["line_object_type"] == "servicegroup"
    assert line["exclude_members"] == "^test-"


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("define map {\n    map_name = a\n    exclude_members = ^x\n}\n", id="map"),
        pytest.param(
            "define service {\n    host_name = h1\n    service_description = CPU\n"
            "    exclude_members = ^x\n}\n",
            id="service",
        ),
        pytest.param(
            "define host {\n    host_name = h1\n    exclude_members = h1~~CPU\n}\n",
            id="host-service-pattern",
        ),
        pytest.param(
            "define hostgroup {\n    hostgroup_name = web\n    exclude_members = x\\nOr: 2\n}\n",
            id="query-line",
        ),
    ],
)
def test_drop_member_filters_drops_what_maps_cannot_apply(content: str) -> None:
    map_cfg = cfg_to_map(content, "test")

    warnings = drop_member_filters(map_cfg)

    assert "exclude_members" not in _first_obj(map_cfg)
    assert warnings[0].startswith("1 object leaves out members")


def test_drop_unusable_filters_leaves_out_what_livestatus_would_refuse() -> None:
    map_cfg = cfg_to_map(
        "define dyngroup {\n    object_filter = Filter: description ~ CPU\n}\n"
        "define dyngroup {\n    object_types = service\n"
        "    object_filter = Filter: description ~ CPU\n}\n"
        "define dyngroup {\n    object_filter = Filter: name = a\\nOr: 2\n}\n",
        "test",
    )

    warnings = drop_unusable_filters(map_cfg)

    assert [obj["object_types"] for obj in map_cfg["objects"]] == ["service"]
    assert warnings[0].startswith("2 objects show what a Livestatus filter")


def test_drop_member_filters_names_what_it_dropped() -> None:
    map_cfg = cfg_to_map(
        "define host {\n    host_name = h1\n    exclude_members = ^CPU\n}\n"
        "define map {\n    map_name = a\n    exclude_members = ^x\n"
        "    exclude_member_states = ^y\n}\n"
        "define map {\n    map_name = b\n    exclude_members = ^x\n}\n",
        "test",
    )

    warnings = drop_member_filters(map_cfg)

    assert map_cfg["objects"][0]["exclude_members"] == "^CPU"
    assert len(warnings) == 3
    assert warnings[0].startswith("2 objects leave out members")
    assert warnings[1].startswith("1 object ignores the state")
    assert warnings[2].startswith("Maps applies such a pattern only to hosts")


@pytest.mark.parametrize(
    "block, key",
    [
        ("shape {\n    icon = i.png\n    url", "url"),
        ("shape {\n    icon = i.png\n    hover_url", "hover_url"),
        ("container {\n    url", "graph_url"),
    ],
)
@pytest.mark.parametrize("url", ["//evil.example/x", "javascript:alert(1)", "file:///etc/passwd"])
def test_drop_unusable_urls_drops_a_link_maps_refuses(block: str, key: str, url: str) -> None:
    map_cfg = cfg_to_map(f"define {block} = {url}\n}}\n", "test")

    assert len(drop_unusable_urls(map_cfg)) == 1
    assert key not in _first_obj(map_cfg)


def test_drop_unusable_urls_drops_a_container_of_a_site_page_maps_does_not_embed() -> None:
    map_cfg = cfg_to_map("define container {\n    url = /heute/check_mk/logout.py\n}\n", "test")

    assert len(drop_unusable_urls(map_cfg)) == 1
    assert "graph_url" not in _first_obj(map_cfg)


def test_drop_unusable_urls_keeps_a_link_maps_accepts() -> None:
    map_cfg = cfg_to_map("define shape {\n    icon = i.png\n    url = [htmlcgi]/x.cgi\n}\n", "test")

    assert drop_unusable_urls(map_cfg) == []
    assert _first_obj(map_cfg)["url"] == "[htmlcgi]/x.cgi"


def test_cfg_to_map_textbox_coordinates() -> None:
    # nagvis_classic anchors top-left, so raw NagVis coords are preserved
    content = (
        "define textbox {\n"
        "    object_id = 6\n"
        "    x = 100\n"
        "    y = 200\n"
        "    w = 200\n"
        "    h = 40\n"
        "    text = Hello\n"
        "}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["x"] == 100
    assert obj["y"] == 200


def test_cfg_to_map_textbox_br_to_newline() -> None:
    content = "define textbox {\n    x = 0\n    y = 0\n    text = Hello<br>World\n}\n"
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["label"]["text"] == "Hello\nWorld"


def test_cfg_to_map_textbox_html_stripped() -> None:
    content = "define textbox {\n    x = 0\n    y = 0\n    text = <b>Bold</b> text\n}\n"
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["label"]["text"] == "Bold text"


def test_cfg_to_map_textbox_html_rgb_color_becomes_hex() -> None:
    content = (
        "define textbox {\n"
        "    x = 0\n"
        "    y = 0\n"
        '    text = <span style="color: rgb(255,0,0)">Alert</span>\n'
        "}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["label"]["color"] == "#ff0000"


def test_cfg_to_map_textbox_background_color_is_not_text_color() -> None:
    # `background-color:` must not be picked up as the `color:` text color.
    content = (
        "define textbox {\n    x = 0\n    y = 0\n"
        '    text = <span style="background-color:#222222">Hi</span>\n}\n'
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["label"]["color"] == "#ffffff"


@pytest.mark.parametrize(
    "background, expected",
    [
        pytest.param("", "#ffffff", id="maps-surface"),
        pytest.param("    background_color = #ffff99\n", "#000000", id="light-keeps-nagvis-black"),
        pytest.param("    background_color = #222222\n", "#ffffff", id="dark"),
    ],
)
def test_cfg_to_map_textbox_text_color_follows_its_background(
    background: str, expected: str
) -> None:
    content = f"define textbox {{\n    x = 0\n    y = 0\n    text = Hi\n{background}}}\n"
    assert _first_obj(cfg_to_map(content, "test"))["label"]["color"] == expected


def test_cfg_to_map_textbox_explicit_color_after_background() -> None:
    content = (
        "define textbox {\n    x = 0\n    y = 0\n"
        '    text = <span style="background-color:#222;color:#0f0">Hi</span>\n}\n'
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["label"]["color"] == "#0f0"


@pytest.mark.parametrize("target", ["main", "frames", "main_window"])
def test_cfg_to_map_url_target_frameset_targets(target: str) -> None:
    content = (
        f"define host {{\n    host_name = s\n    x = 0\n    y = 0\n    url_target = {target}\n}}\n"
    )
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["url_target"] == "_blank", f"Expected _blank for {target}"


def test_cfg_to_map_url_target_custom() -> None:
    content = "define host {\n    host_name = s\n    x = 0\n    y = 0\n    url_target = _self\n}\n"
    obj = _first_obj(cfg_to_map(content, "test"))
    assert obj["url_target"] == "_self"


def test_cfg_to_map_counter_id_without_object_id() -> None:
    content = (
        "define host {\n    host_name = s1\n    x = 0\n    y = 0\n}\n"
        "define host {\n    host_name = s2\n    x = 10\n    y = 10\n}\n"
    )
    parsed_map = cfg_to_map(content, "test")
    assert [obj["id"] for obj in parsed_map["objects"]] == ["host_1", "host_2"]


def test_cfg_to_map_repeated_object_id_gets_its_own_id() -> None:
    content = (
        "define host {\n    object_id = a\n    host_name = s1\n    x = 0\n    y = 0\n}\n"
        "define host {\n    object_id = a\n    host_name = s2\n    x = 10\n    y = 10\n}\n"
    )
    parsed_map = cfg_to_map(content, "test")
    assert [obj["id"] for obj in parsed_map["objects"]] == ["host_a", "host_a_2"]


def test_cfg_to_map_object_id_matching_a_counter_id_gets_its_own_id() -> None:
    content = (
        "define host {\n    host_name = s1\n    x = 0\n    y = 0\n}\n"
        "define host {\n    object_id = 1\n    host_name = s2\n    x = 10\n    y = 10\n}\n"
    )
    parsed_map = cfg_to_map(content, "test")
    assert [obj["id"] for obj in parsed_map["objects"]] == ["host_1", "host_1_2"]


def test_cfg_to_map_unknown_block_skipped() -> None:
    content = (
        "define futuretype {\n    foo = bar\n}\n"
        "define host {\n    object_id = 99\n    host_name = s\n    x = 0\n    y = 0\n}\n"
    )
    parsed_map = cfg_to_map(content, "test")
    assert len(parsed_map["objects"]) == 1
    assert _first_obj(parsed_map)["host_name"] == "s"


def test_gadget_url_rawnumbers_maps_to_value() -> None:
    content = (
        "define global {\n    alias = Map\n}\n"
        "define service {\n    host_name = srv\n    service_description = CPU load\n"
        "    x = 10\n    y = 10\n    view_type = gadget\n    gadget_url = rawNumbers.php\n}\n"
    )
    obj = _first_obj(cfg_to_map(content, "m"))
    assert obj["display"] == {"mode": "gadget", "gadget_type": "value", "gadget_metric": None}


def test_view_type_gadget_without_url_defaults_to_gauge() -> None:
    # The legacy format defaults a gadget service without explicit gadget_url
    # to the speedometer; Maps follows suit so the icon doesn't silently
    # fall back to a plain icon.
    content = (
        "define service {\n"
        "    object_id = 9\n"
        "    host_name = h\n"
        "    service_description = CPU\n"
        "    x = 0\n"
        "    y = 0\n"
        "    view_type = gadget\n"
        "}\n"
    )
    obj = _first_obj(cfg_to_map(content, "x"))
    assert obj["display"] == {
        "mode": "gadget",
        "gadget_type": "gauge",
        "gadget_metric": None,
        "image_size": 220,
    }


def _gadget_display(gadget_options: str) -> MapDisplay:
    content = (
        "define service {\n    host_name = h\n    service_description = CPU\n"
        f"    x = 0\n    y = 0\n    view_type = gadget\n{gadget_options}}}\n"
    )
    return _first_obj(cfg_to_map(content, "x"))["display"]


def test_a_bar_gadget_is_as_high_as_nagvis_draws_it() -> None:
    assert _gadget_display("    gadget_url = std_bar.php\n") == {
        "mode": "gadget",
        "gadget_type": "bar",
        "gadget_metric": None,
        "image_size": 227,
    }


def test_a_gadget_scale_scales_the_gadget() -> None:
    assert (
        _gadget_display("    gadget_url = std_speedometer2.php\n    gadget_scale = 50\n").get(
            "image_size"
        )
        == 110
    )


@pytest.mark.parametrize(
    ("gadget_options", "size"),
    [
        pytest.param(
            "    gadget_url = std_speedometer.php\n    gadget_scale = 50\n", 220, id="speedometer"
        ),
        pytest.param(
            "    gadget_url = std_html_bar.php\n    gadget_scale = 50\n", 136, id="html bar"
        ),
        pytest.param("    gadget_url = std_bar.php\n    gadget_scale = 0\n", 227, id="no scale"),
    ],
)
def test_a_gadget_nagvis_draws_at_one_size_keeps_it(gadget_options: str, size: int) -> None:
    assert _gadget_display(gadget_options).get("image_size") == size


def test_a_gadget_scale_is_capped() -> None:
    assert (
        _gadget_display("    gadget_url = std_speedometer2.php\n    gadget_scale = 1000000\n").get(
            "image_size"
        )
        == 2200
    )


@pytest.mark.parametrize(
    "gadget_options, label_y",
    [
        pytest.param("", 155, id="gauge"),
        pytest.param("    gadget_url = std_bar.php\n", 98, id="bar"),
    ],
)
def test_a_gadget_label_stands_below_the_gadget(gadget_options: str, label_y: int) -> None:
    content = (
        "define service {\n    host_name = h\n    service_description = CPU\n"
        f"    x = 0\n    y = 0\n    view_type = gadget\n{gadget_options}    label_show = 1\n}}\n"
    )
    assert _first_obj(cfg_to_map(content, "x"))["label"]["y"] == label_y


def test_worldmap_global_becomes_geo_view() -> None:
    text = (
        "define global {\n object_id=0\n sources=worldmap\n"
        " worldmap_center=50.868,10.217\n worldmap_zoom=6\n worldmap_tiles_saturate=33\n}\n"
    )
    parsed_map = cfg_to_map(text, "wm")
    assert parsed_map["view"] == {
        "type": "geo",
        "lat": 50.868,
        "lng": 10.217,
        "zoom": 6,
        "tile_saturate": 33.0,
    }
    # NagVis keeps the objects outside the file.
    assert parsed_map["objects"] == []


def test_worldmap_view_out_of_range_is_brought_within_it() -> None:
    # Leaflet's centre past the antimeridian still shows the same spot.
    text = (
        "define global {\n object_id=0\n sources=worldmap\n"
        " worldmap_center=95,499.5\n worldmap_zoom=25\n}\n"
    )
    view = cfg_to_map(text, "wm")["view"]
    assert view["type"] == "geo"
    assert (view["lat"], view["lng"], view["zoom"]) == (90.0, 139.5, 18)


def test_worldmap_center_that_is_no_number_falls_back_to_the_default() -> None:
    text = "define global {\n object_id=0\n sources=worldmap\n worldmap_center=nan,inf\n}\n"
    view = cfg_to_map(text, "wm")["view"]
    assert view["type"] == "geo"
    assert (view["lat"], view["lng"]) == (51.0, 10.0)


def test_automap_layer_depths_stay_within_the_daemons_range() -> None:
    content = (
        "define global {\n    sources = automap\n    child_layers = 50\n    parent_layers = -3\n}\n"
    )
    view = cfg_to_map(content, "am")["view"]
    assert view["type"] == "flow"
    assert (view["child_layers"], view["parent_layers"]) == (20, -1)


def test_automap_unparseable_layer_depth_is_left_to_the_daemon_default() -> None:
    # -1 means "unlimited" to the daemon — too expensive to inherit from a typo.
    content = "define global {\n    sources = automap\n    child_layers = abc\n}\n"
    view = cfg_to_map(content, "am")["view"]
    assert view["type"] == "flow"
    assert "child_layers" not in view


def test_relative_coordinate_resolves_against_the_explicit_object_id() -> None:
    content = (
        "define host {\n    object_id = anchor\n    host_name = h1\n    x = 100\n    y = 50\n}\n"
        "define host {\n    host_name = h2\n    x = anchor%+40\n    y = anchor%-10\n}\n"
    )
    objects = cfg_to_map(content, "m")["objects"]
    assert (objects[1]["x"], objects[1]["y"]) == (140, 40)


def test_a_label_at_a_map_coordinate_stays_there_for_a_relative_object() -> None:
    content = (
        "define host {\n    object_id = anchor\n    host_name = h1\n    x = 100\n    y = 50\n}\n"
        "define host {\n    host_name = h2\n    x = anchor%+40\n    y = anchor%-10\n"
        "    label_x = 200\n    label_y = 100\n}\n"
    )
    label = cfg_to_map(content, "m")["objects"][1]["label"]
    assert (label["x"], label["y"]) == (60, 60)


def test_counter_derived_ids_are_not_referenceable() -> None:
    # Only an explicit object_id is indexed for reference resolution. The second
    # block gets the counter id "2"; a reference to it must NOT resolve to it (it
    # used to, because the index was derived from the generated object id).
    content = (
        "define host {\n    object_id = anchor\n    host_name = h1\n    x = 100\n    y = 100\n}\n"
        "define host {\n    host_name = h2\n    x = 700\n    y = 700\n}\n"
        "define host {\n    host_name = h3\n    x = two%+5\n    y = two%+5\n}\n"
    )
    objects = cfg_to_map(content, "m")["objects"]
    assert objects[1]["id"] == "host_2", "the second block is counter-derived"
    # Unresolvable reference: the object stays at the origin (visible, reachable)
    # instead of inheriting a foreign position.
    assert (objects[2]["x"], objects[2]["y"]) == (0, 0)


def test_object_count_is_capped() -> None:
    # The byte cap alone does not bound the response: tiny define blocks expand
    # into full map objects.
    content = "define host {\n    host_name = h\n}\n" * (_cfg_import._MAX_CFG_OBJECTS + 1)  # noqa: SLF001
    with pytest.raises(MKUserError):
        cfg_to_map(content, "big")


def test_inherited_parameters_are_capped() -> None:
    content = "".join(
        f"define template {{\n    name = t{i}\n    use = t{i - 1}\n    k{i} = v\n}}\n"
        for i in range(1000)
    )
    with pytest.raises(MKUserError):
        cfg_to_map(content, "chain")


def test_settings_passed_on_to_objects_are_capped() -> None:
    content = f"define global {{\n    label_text = {'a' * 100_000}\n}}\n" + (
        "define host {\n    host_name = h\n}\n" * 300
    )
    with pytest.raises(MKUserError):
        cfg_to_map(content, "wide")


def test_geomap_global_becomes_geo_view() -> None:
    parsed_map = cfg_to_map("define global {\n sources=geomap\n geomap_zoom=7\n}\n", "gm")
    view = parsed_map["view"]
    assert view["type"] == "geo"
    assert view["zoom"] == 7


_WORLDMAP = "define global {\n sources=worldmap\n}\n"
_GEOMAP = "define global {\n sources=geomap\n source_file=offices\n}\n"


def _host(object_id: str, lat: str, lng: str, **params: str) -> dict[str, str]:
    return {
        "object_id": object_id,
        "type": "host",
        "host_name": f"host-{object_id}",
        "x": lat,
        "y": lng,
        **params,
    }


def _convert_worldmap(
    text: str, *objects: Mapping[str, str], unreadable: int = 0
) -> tuple[MapPayload, list[str]]:
    table = WorldmapTable({obj["object_id"]: obj for obj in objects}, unreadable)
    return convert_cfg(text, "geo", geo_files=GeoFiles(table, {}))


def _worldmap_objects(text: str, *objects: Mapping[str, str]) -> list[MapObject]:
    return _convert_worldmap(text, *objects)[0]["objects"]


def _convert_geomap(text: str, locations: str) -> tuple[MapPayload, list[str]]:
    return convert_cfg(
        text, "gm", geo_files=GeoFiles(WorldmapTable(), {"offices": locations.encode()})
    )


def test_an_object_of_a_worldmap_sits_at_its_coordinates() -> None:
    (obj,) = _worldmap_objects(_WORLDMAP, _host("a1b2c3", "48.137", "11.575"))

    assert (obj["type"], obj["host_name"]) == ("host", "host-a1b2c3")
    assert (obj["lat"], obj["lng"]) == (48.137, 11.575)


def test_the_label_of_an_object_of_a_worldmap_stays_below_its_icon() -> None:
    (obj,) = _worldmap_objects(_WORLDMAP, _host("a1b2c3", "48.1", "11.5"))

    assert (obj["label"]["x"], obj["label"]["y"]) == (0, 0)


def test_the_label_of_a_gadget_of_a_worldmap_stays_below_the_gadget() -> None:
    (obj,) = _worldmap_objects(
        _WORLDMAP,
        _host("a1b2c3", "48.1", "11.5", view_type="gadget", gadget_url="std_speedometer.php"),
    )

    assert obj["display"]["mode"] == "gadget"
    assert obj["label"]["y"] == 0


def test_a_label_at_a_point_of_a_worldmap_stays_below_its_icon() -> None:
    (obj,) = _worldmap_objects(_WORLDMAP, _host("a1b2c3", "48.1", "11.5", label_y="150"))

    assert obj["label"]["y"] == 0


def test_an_object_of_a_worldmap_takes_over_the_maps_defaults() -> None:
    text = "define global {\n sources=worldmap\n label_show=1\n}\n"

    (obj,) = _worldmap_objects(text, _host("a1b2c3", "48.1", "11.5"))

    assert obj["label"]["show"] is True


def test_a_line_of_a_worldmap_runs_between_its_first_and_last_coordinates() -> None:
    (line,) = _worldmap_objects(
        _WORLDMAP,
        {
            "object_id": "l1",
            "type": "line",
            "line_type": "12",
            "x": "48.1,49,50.9",
            "y": "11.5,9,6.9",
        },
    )

    assert (line["type"], line["line_style"]) == ("line", "plain")
    assert (line["lat"], line["lng"], line["lat2"], line["lng2"]) == (48.1, 11.5, 50.9, 6.9)


def test_an_object_of_a_worldmap_drawn_as_a_line_by_its_template_is_one() -> None:
    text = _WORLDMAP + "define template {\n name=as_line\n view_type=line\n}\n"

    (line,) = _worldmap_objects(text, _host("a1b2c3", "48.1,50.9", "11.5,6.9", use="as_line"))

    assert line["type"] == "line"
    assert (line["lat"], line["lng"], line["lat2"], line["lng2"]) == (48.1, 11.5, 50.9, 6.9)


def test_a_line_end_of_a_worldmap_follows_its_object() -> None:
    host, line = _worldmap_objects(
        _WORLDMAP,
        _host("a1b2c3", "48.1", "11.5"),
        {"object_id": "l1", "type": "line", "x": "a1b2c3%+0,50.9", "y": "a1b2c3%+0,6.9"},
    )

    assert line["start_ref"] == host["id"]
    assert "end_ref" not in line


def test_a_line_end_of_a_worldmap_that_follows_a_line_is_named() -> None:
    line_type = {"type": "line", "x": "48.1,50.9", "y": "11.5,6.9"}

    parsed_map, warnings = _convert_worldmap(
        _WORLDMAP,
        {"object_id": "l1", **line_type},
        {"object_id": "l2", "type": "line", "x": "l1%+0,52.5", "y": "l1%+0,13.4"},
    )

    assert "start_ref" not in parsed_map["objects"][1]
    assert any("1 line end follows a line" in w for w in warnings), warnings


def test_an_object_of_a_worldmap_without_valid_coordinates_is_left_out_and_named() -> None:
    parsed_map, warnings = _convert_worldmap(
        _WORLDMAP, _host("a1b2c3", "north", "11.5"), _host("d4e5f6", "48.1", "11.5")
    )

    assert [obj["host_name"] for obj in parsed_map["objects"]] == ["host-d4e5f6"]
    assert any(
        "1 object has no valid coordinates and was left out: host host-a1b2c3" in w
        for w in warnings
    ), warnings


def test_unreadable_entries_of_the_worldmap_table_are_named() -> None:
    _parsed_map, warnings = _convert_worldmap(_WORLDMAP, unreadable=2)

    assert "2 entries of worldmap.db are unreadable and were left out." in warnings


def test_a_worldmap_table_that_cannot_be_read_fails_the_map() -> None:
    geo_files = GeoFiles(WorldmapTable(error="file is not a database"), {})

    with pytest.raises(MKUserError, match="worldmap.db cannot be read"):
        convert_cfg(_WORLDMAP, "geo", geo_files=geo_files)


def test_objects_of_unknown_types_in_the_worldmap_table_are_named() -> None:
    _parsed_map, warnings = _convert_worldmap(
        _WORLDMAP, {"object_id": "a1b2c3", "type": "widget", "x": "48.1", "y": "11.5"}
    )

    assert any("1 object of an unknown type was left out: widget." in w for w in warnings)


def test_objects_nagvis_shows_at_some_zoom_levels_only_are_named() -> None:
    _parsed_map, warnings = _convert_worldmap(
        _WORLDMAP, _host("a1b2c3", "48.1", "11.5", min_zoom="8"), _host("d4e5f6", "50.9", "6.9")
    )

    assert any("NagVis shows 1 object only at some zoom levels." in w for w in warnings)


def test_a_worldmap_holds_as_many_objects_as_a_map_and_names_the_rest() -> None:
    objects = [_host(f"h{i}", "48.1", "11.5") for i in range(MAP_OBJECTS_MAX + 1)]

    parsed_map, warnings = _convert_worldmap(_WORLDMAP, *objects)

    assert len(parsed_map["objects"]) == MAP_OBJECTS_MAX
    assert any("The last 1 were left out." in w for w in warnings), warnings


def test_a_worldmap_holds_as_many_settings_as_a_map_and_names_the_rest() -> None:
    long_text = "x" * _MAX_OBJECT_SETTINGS_CHARS

    parsed_map, warnings = _convert_worldmap(
        _WORLDMAP,
        _host("a1b2c3", "48.1", "11.5"),
        _host("d4e5f6", "48.1", "11.5", label_text=long_text),
    )

    assert [obj["host_name"] for obj in parsed_map["objects"]] == ["host-a1b2c3"]
    assert any("The last 1 were left out." in w for w in warnings), warnings


def test_the_objects_of_a_worldmap_file_are_shown_besides_those_of_the_table() -> None:
    text = _WORLDMAP + "define host {\n host_name=h1\n x=50.9\n y=6.9\n}\n"

    parsed_map, _warnings = _convert_worldmap(text, _host("a1b2c3", "48.1", "11.5"))

    assert [(obj["host_name"], obj["lat"], obj["lng"]) for obj in parsed_map["objects"]] == [
        ("h1", 50.9, 6.9),
        ("host-a1b2c3", 48.1, 11.5),
    ]


def test_an_object_of_the_worldmap_table_replaces_that_of_the_file_with_its_id() -> None:
    text = _WORLDMAP + "define host {\n object_id=a1b2c3\n host_name=h1\n x=50.9\n y=6.9\n}\n"

    parsed_map, _warnings = _convert_worldmap(text, _host("a1b2c3", "48.1", "11.5"))

    assert [obj["host_name"] for obj in parsed_map["objects"]] == ["host-a1b2c3"]


def test_an_object_of_a_worldmap_file_without_coordinates_is_named() -> None:
    text = _WORLDMAP + "define host {\n host_name=h1\n}\n"

    parsed_map, warnings = _convert_worldmap(text)

    assert parsed_map["objects"] == []
    assert any("left out: host h1" in w for w in warnings), warnings


def test_import_names_what_an_object_of_a_worldmap_loses() -> None:
    _parsed_map, warnings = _convert_worldmap(
        _WORLDMAP, _host("a1b2c3", "48.1", "11.5", hover_url="https://example.com/info")
    )

    assert any("1 object has a hover URL." in w for w in warnings), warnings


def test_a_map_of_a_worldmap_and_a_geomap_takes_the_objects_of_the_worldmap() -> None:
    text = "define global {\n sources=worldmap,geomap\n source_file=offices\n}\n"

    parsed_map, warnings = _convert_worldmap(text, _host("a1b2c3", "48.1", "11.5"))

    assert [obj["host_name"] for obj in parsed_map["objects"]] == ["host-a1b2c3"]
    assert any("Maps takes those of worldmap.db only." in w for w in warnings), warnings


def test_an_uploaded_worldmap_names_that_its_objects_are_not_part_of_the_file() -> None:
    parsed_map, warnings = convert_cfg(_WORLDMAP, "geo")

    assert parsed_map["objects"] == []
    assert any("worldmap.db, which is not part of the map file" in w for w in warnings)


def test_an_uploaded_worldmap_keeps_the_objects_of_its_file() -> None:
    text = _WORLDMAP + "define host {\n host_name=h1\n x=50.9\n y=6.9\n}\n"

    parsed_map, _warnings = convert_cfg(text, "geo")

    assert [obj["host_name"] for obj in parsed_map["objects"]] == ["h1"]


def test_a_geomap_has_a_host_for_each_line_of_its_location_file() -> None:
    parsed_map, warnings = _convert_geomap(
        _GEOMAP,
        "; name;alias;lat;long\nber-srv1;Berlin;52.52;13.405\ncgn-srv1;Cologne;50.94;6.96\n",
    )

    assert [(obj["host_name"], obj["lat"], obj["lng"]) for obj in parsed_map["objects"]] == [
        ("ber-srv1", 52.52, 13.405),
        ("cgn-srv1", 50.94, 6.96),
    ]
    assert warnings == []


def test_a_geomap_shows_the_section_around_its_locations() -> None:
    parsed_map, _warnings = _convert_geomap(
        _GEOMAP, "ham;Hamburg;53.55;10.0\nmuc;Munich;48.15;11.55\n"
    )

    view = parsed_map["view"]
    assert view["type"] == "geo"
    assert (view["lat"], view["lng"]) == pytest.approx((50.85, 10.775))
    assert view["zoom"] == 6


def test_a_geomap_shows_the_section_around_the_hosts_it_holds() -> None:
    locations = "".join(f"h{i};Hamburg;53.55;10.0\n" for i in range(MAP_OBJECTS_MAX))

    parsed_map, _warnings = _convert_geomap(_GEOMAP, locations + "far;Sydney;-33.87;151.21\n")

    view = parsed_map["view"]
    assert view["type"] == "geo"
    assert (view["lat"], view["lng"]) == (53.55, 10.0)


def test_a_geomap_with_a_zoom_level_of_its_own_keeps_it() -> None:
    text = "define global {\n sources=geomap\n source_file=offices\n geomap_zoom=9\n}\n"

    parsed_map, _warnings = _convert_geomap(text, "ham;Hamburg;53.55;10.0\n")

    view = parsed_map["view"]
    assert view["type"] == "geo"
    assert (view["lat"], view["lng"], view["zoom"]) == (53.55, 10.0, 9)


def test_a_geomap_entry_without_valid_coordinates_is_left_out_and_named() -> None:
    parsed_map, warnings = _convert_geomap(_GEOMAP, "lost;Lost;;\ncgn-srv1;Cologne;50.94;6.96\n")

    assert [obj["host_name"] for obj in parsed_map["objects"]] == ["cgn-srv1"]
    assert warnings == [
        "1 entry of geomap/offices.csv has no valid coordinates and was left out: lost"
    ]


def test_a_geomap_without_its_location_file_is_named() -> None:
    parsed_map, warnings = convert_cfg(_GEOMAP, "gm", geo_files=GeoFiles(WorldmapTable(), {}))

    assert parsed_map["objects"] == []
    assert warnings == [
        "The location file geomap/offices.csv is missing or unreadable, so the map has no hosts."
    ]


def test_a_geomap_that_names_no_location_file_is_named() -> None:
    _parsed_map, warnings = convert_cfg("define global {\n sources=geomap\n}\n", "gm")

    assert warnings == ["The map names no location file, so it has no hosts."]


def test_a_geomap_limited_to_a_host_group_is_named() -> None:
    text = "define global {\n sources=geomap\n source_file=offices\n filter_group=berlin\n}\n"

    _parsed_map, warnings = _convert_geomap(text, "ber-srv1;Berlin;52.52;13.405\n")

    assert warnings == [
        (
            "NagVis shows only the hosts of the host group berlin on the map. Maps shows "
            "every host of its location file."
        )
    ]


def test_an_uploaded_geomap_names_that_its_hosts_are_not_part_of_the_file() -> None:
    parsed_map, warnings = convert_cfg(_GEOMAP, "gm")

    assert parsed_map["objects"] == []
    assert any("geomap/offices.csv, which is not part of the map file" in w for w in warnings)


def test_a_geomap_of_the_hosts_in_the_monitoring_places_them_itself() -> None:
    view = cfg_to_map(
        "define global {\n sources=geomap\n source_type=backend\n filter_group=berlin\n}\n",
        "gm",
    )["view"]

    assert view["type"] == "geo"
    assert (view["auto_source"], view["auto_filter_value"]) == ("hostgroup", "berlin")


def test_a_geomap_of_an_unknown_source_type_is_named() -> None:
    _parsed_map, warnings = convert_cfg(
        "define global {\n sources=geomap\n source_type=csvfile\n}\n", "gm"
    )

    assert warnings == [
        "The map takes its hosts from the unknown source type csvfile. It has no hosts."
    ]


def test_a_geomap_of_the_hosts_in_the_monitoring_names_its_section() -> None:
    _parsed_map, warnings = convert_cfg(
        "define global {\n sources=geomap\n source_type=backend\n}\n", "gm"
    )

    assert any("NagVis fits the section of the map to the hosts it finds." in w for w in warnings)


def test_dynmap_is_not_converted_to_geo() -> None:
    parsed_map = cfg_to_map("define global {\n sources=dynmap\n}\n", "dm")
    assert parsed_map["view"]["type"] == "static"


def _dynmap(*lines: str, objects: str = "") -> str:
    return (
        "define global {\nsources=dynmap\n"
        + "".join(f"{line}\n" for line in lines)
        + "}\n"
        + objects
    )


def _grid(content: str) -> dict[str, object]:
    parsed_map = cfg_to_map(content, "dm")
    assert parsed_map["view"]["type"] == "static"
    grids = [dict(obj) for obj in parsed_map["objects"] if obj["type"] == "grid"]
    return grids[0] if grids else {}


def _hosts(parsed_map: MapPayload) -> list[str | None]:
    return [obj.get("host_name") for obj in parsed_map["objects"] if obj["type"] != "grid"]


def test_a_dynmap_without_a_filter_becomes_a_grid_of_every_host() -> None:
    grid = _grid(_dynmap("dynmap_object_types=host"))

    assert (grid["id"], grid["object_types"]) == ("dynmap", "host")
    assert "object_filter" not in grid
    assert (grid["x"], grid["y"], grid["grid_offset_x"], grid["grid_per_row"]) == (20, 700, 30, 30)


def test_a_dynmap_with_an_empty_filter_becomes_a_grid_of_every_host() -> None:
    grid = _grid(_dynmap("dynmap_object_types=host", "dynmap_object_filter= "))

    assert grid["id"] == "dynmap"
    assert "object_filter" not in grid


def test_a_dynmap_keeps_its_filter_and_grid() -> None:
    grid = _grid(
        _dynmap(
            "dynmap_object_types=service",
            "dynmap_object_filter=Filter: host_name ~ ^web\\nFilter: state > 0\\nAnd: 2",
            "dynmap_init_x=5",
            "dynmap_init_y=6",
            "dynmap_offset_x=40",
            "dynmap_offset_y=50",
            "dynmap_per_row=4",
            "dynmap_sort=s",
            "dynmap_order=desc",
        )
    )

    assert grid["object_filter"] == "Filter: host_name ~ ^web\nFilter: state > 0\nAnd: 2\n"
    assert (grid["x"], grid["y"], grid["grid_offset_x"], grid["grid_offset_y"]) == (5, 6, 40, 50)
    assert (grid["grid_per_row"], grid["grid_sort"], grid["grid_order"]) == (4, "state", "desc")


@pytest.mark.parametrize("sort", ["a", "k", "x"])
def test_a_dynmap_sorts_by_name_unless_by_state(sort: str) -> None:
    assert _grid(_dynmap("dynmap_object_types=host", f"dynmap_sort={sort}"))["grid_sort"] == "name"


def test_a_dynmap_never_lays_out_fewer_than_one_per_row() -> None:
    assert _grid(_dynmap("dynmap_object_types=host", "dynmap_per_row=0"))["grid_per_row"] == 1


def test_a_dynmap_limited_to_a_host_group_filters_by_it() -> None:
    content = (
        "define global {\nsources=dynmap,filter\ndynmap_object_types=service\n"
        "dynmap_object_filter=Filter: state > 0\nfilter_group=linux\n}\n"
    )

    assert _grid(content)["object_filter"] == "Filter: state > 0\nFilter: host_groups >= linux\n"


@pytest.mark.parametrize(
    "group",
    [
        pytest.param("lin\x01ux", id="control-character"),
        pytest.param("linux\\nOr: 2", id="literal-line-break"),
    ],
)
def test_a_dynmap_limited_to_a_host_group_maps_cannot_use_adds_nothing(group: str) -> None:
    content = (
        "define global {\nsources=dynmap,filter\ndynmap_object_types=host\n"
        f"filter_group={group}\n}}\n"
    )

    parsed_map, warnings = convert_cfg(content, "dm")

    assert parsed_map["objects"] == []
    assert any("a Livestatus filter Maps cannot use" in warning for warning in warnings)


@pytest.mark.parametrize(
    "object_types, setting",
    [
        pytest.param("host", "exclude_members=a\\nOr: 2", id="host-pattern-maps-rejects"),
        pytest.param("service", "exclude_members=^db-", id="service-pattern"),
        pytest.param("service", "exclude_member_states=^db-", id="service-state-pattern"),
    ],
)
def test_a_dynmap_warns_about_a_member_pattern_maps_cannot_apply(
    object_types: str, setting: str
) -> None:
    content = _dynmap(f"dynmap_object_types={object_types}", setting)

    _parsed_map, warnings = convert_cfg(content, "dm")

    assert not {"exclude_members", "exclude_member_states"} & _grid(content).keys()
    assert any("by a pattern Maps cannot apply" in warning for warning in warnings)


@pytest.mark.parametrize(
    "raw_filter", ["filter: state > 0", "Columns: name", "Or: 2", "Filter: nme = web"]
)
def test_a_dynmap_with_a_filter_maps_cannot_use_adds_nothing(raw_filter: str) -> None:
    content = _dynmap("dynmap_object_types=host", f"dynmap_object_filter={raw_filter}")

    parsed_map, warnings = convert_cfg(content, "dm")

    assert parsed_map["objects"] == []
    assert any(raw_filter in warning for warning in warnings)


@pytest.mark.parametrize(
    "sources, object_types",
    [
        pytest.param("dynmap,automap", "host", id="automap"),
        pytest.param("dynmap,worldmap", "host", id="worldmap"),
        pytest.param("dynmap", "hostgroup", id="groups"),
    ],
)
def test_a_dynmap_maps_cannot_lay_out_is_named(sources: str, object_types: str) -> None:
    content = f"define global {{\nsources={sources}\ndynmap_object_types={object_types}\n}}\n"

    parsed_map, warnings = convert_cfg(content, "dm")

    assert not [obj for obj in parsed_map["objects"] if obj["type"] == "grid"]
    assert warnings


def test_a_dynmap_without_an_object_type_is_a_plain_map() -> None:
    parsed_map, warnings = convert_cfg("define global {\nsources=dynmap\n}\n", "dm")

    assert parsed_map["view"] == {"type": "static"}
    assert parsed_map["objects"] == []
    assert warnings == []


def test_the_members_look_as_the_global_block_says() -> None:
    grid = _grid(
        _dynmap(
            "dynmap_object_types=host",
            "label_show=1",
            "label_text=[name]",
            "label_border=#ff0000",
            "label_maxlen=12",
            "only_hard_states=1",
            "recognize_services=0",
            "exclude_members=^test",
        )
    )

    assert grid["label"] == {
        "show": True,
        "text": "{{host}}",
        "x": 0,
        "y": 22,
        "size": 11,
        "color": "#ffffff",
        "background": "transparent",
        "width": None,
    }
    assert (grid["label_border"], grid["label_maxlen"]) == ("#ff0000", 12)
    assert (grid["only_hard_states"], grid["recognize_services"]) == (True, False)
    assert grid["exclude_members"] == "^test"


def test_a_member_label_is_hidden_unless_shown() -> None:
    label = _grid(_dynmap("dynmap_object_types=host"))["label"]

    assert isinstance(label, dict) and label["show"] is False


def test_a_service_member_is_labelled_with_its_service() -> None:
    grid = _grid(_dynmap("dynmap_object_types=service", "label_text=[name]"))

    assert isinstance(grid["label"], dict) and grid["label"]["text"] == "{{service}}"
    assert "recognize_services" not in grid


def test_a_member_label_at_a_point_of_the_map_is_put_at_its_object() -> None:
    content = _dynmap("dynmap_object_types=host", "label_x=300", "label_y=400")

    _parsed_map, warnings = convert_cfg(content, "dm")

    label = _grid(content)["label"]
    assert isinstance(label, dict) and (label["x"], label["y"]) == (0, 22)
    assert warnings


def test_dynmap_settings_are_not_pushed_onto_the_objects() -> None:
    content = _dynmap(
        "dynmap_object_types=service", objects="define host {\nhost_name=h\nx=1\ny=1\n}\n"
    )

    assert "dynmap_object_types" not in str(cfg_to_map(content, "dm")["objects"])


# NagVis names the objects a dynmap adds sha1("<backend>~~<host>")[:6].
_PINNED = "define host {\nobject_id=1c59e1\nhost_name=web01\nx=400\ny=100\n}\n"
_IN_GRID = "define host {\nobject_id=405571\nhost_name=web02\nx=50\ny=730\nlabel_show=1\n}\n"
_STALE = "define host {\nobject_id=abcdef\nhost_name=db01\nx=10\ny=10\n}\n"


def test_a_dynmap_keeps_only_the_members_moved_off_the_grid_as_pinned_out_of_it() -> None:
    content = _dynmap(
        "dynmap_object_types=host", "backend_id=s1", objects=_PINNED + _IN_GRID + _STALE
    )

    parsed_map, warnings = convert_cfg(content, "dm")

    assert [(o.get("host_name"), o.get("grid_id")) for o in parsed_map["objects"]] == [
        (None, None),
        ("web01", "dynmap"),
    ]
    assert len(warnings) == 2


def test_a_dynmap_starting_left_of_the_map_still_lays_its_members_out() -> None:
    on_grid = "define host {\nobject_id=405571\nhost_name=web02\nx=0\ny=730\n}\n"
    content = _dynmap(
        "dynmap_object_types=host", "dynmap_init_x=-30", "backend_id=s1", objects=on_grid
    )

    parsed_map, _warnings = convert_cfg(content, "dm")

    assert [o.get("host_name") for o in parsed_map["objects"]] == [None]


def test_a_dynmap_names_the_settings_a_member_on_the_grid_takes_from_a_template() -> None:
    template = "define template {\nname=big\nlabel_show=1\n}\n"
    in_grid = "define host {\nobject_id=405571\nuse=big\nhost_name=web02\nx=50\ny=730\n}\n"
    content = _dynmap("dynmap_object_types=host", "backend_id=s1", objects=template + in_grid)

    _parsed_map, warnings = convert_cfg(content, "dm")

    assert any("settings of its own" in warning for warning in warnings)


def test_a_map_limited_to_a_host_group_names_the_objects_maps_shows_besides() -> None:
    content = (
        "define global {\nsources=filter\nfilter_group=linux\n}\n"
        "define host {\nhost_name=web01\nx=1\ny=1\n}\n"
    )

    _parsed_map, warnings = convert_cfg(content, "hg")

    assert any("outside the host group linux" in warning for warning in warnings)


def test_a_worldmap_limited_to_a_host_group_names_the_objects_maps_shows_besides() -> None:
    text = "define global {\n sources=worldmap\n filter_group=linux\n}\n"

    _parsed_map, warnings = _convert_worldmap(text, _host("a1b2c3", "48.1", "11.5"))

    assert any("outside the host group linux" in warning for warning in warnings)


def test_a_map_without_a_source_taking_a_host_group_names_none() -> None:
    content = (
        "define global {\nfilter_group=linux\n}\ndefine host {\nhost_name=web01\nx=1\ny=1\n}\n"
    )

    _parsed_map, warnings = convert_cfg(content, "hg")

    assert not any("host group" in warning for warning in warnings)


def test_a_dynmap_limited_to_a_host_group_names_nothing_else_without_other_objects() -> None:
    content = (
        "define global {\nsources=dynmap,filter\ndynmap_object_types=host\nfilter_group=linux\n}\n"
    )

    _parsed_map, warnings = convert_cfg(content, "hg")

    assert warnings == []


def test_a_dynmap_limited_to_a_host_group_names_the_objects_pinned_out_of_its_grid() -> None:
    pinned = "define host {\nobject_id=1c59e1\nhost_name=web01\nx=20\ny=730\n}\n"
    content = (
        "define global {\nsources=dynmap,filter\ndynmap_object_types=host\n"
        "backend_id=s1\nfilter_group=linux\n}\n" + pinned
    )

    _parsed_map, warnings = convert_cfg(content, "hg")

    assert any("outside the host group linux" in warning for warning in warnings)


def test_a_member_on_the_first_column_is_pinned_as_in_nagvis() -> None:
    first_column = "define host {\nobject_id=1c59e1\nhost_name=web01\nx=20\ny=730\n}\n"
    content = _dynmap("dynmap_object_types=host", "backend_id=s1", objects=first_column)

    assert _hosts(cfg_to_map(content, "dm")) == ["web01"]


def test_a_dynmap_naming_no_backend_takes_the_one_nagvis_defaults_to() -> None:
    pinned = "define host {\nobject_id=74ffab\nhost_name=web01\nx=400\ny=100\n}\n"
    content = _dynmap("dynmap_object_types=host", objects=pinned)

    assert _hosts(cfg_to_map(content, "dm")) == ["web01"]


def test_a_member_id_skips_a_leading_0e() -> None:
    # sha1("s1~~h525") starts with "0e", which PHP would compare as a number.
    pinned = "define host {\nobject_id=eb9daf\nhost_name=h525\nx=400\ny=100\n}\n"
    content = _dynmap("dynmap_object_types=host", "backend_id=s1", objects=pinned)

    assert _hosts(cfg_to_map(content, "dm")) == ["h525"]


def test_a_member_of_any_backend_of_the_map_is_one() -> None:
    pinned = "define host {\nobject_id=1c59e1\nhost_name=web01\nx=400\ny=100\n}\n"
    content = _dynmap("dynmap_object_types=host", "backend_id=other,s1", objects=pinned)

    parsed_map, warnings = convert_cfg(content, "dm")

    assert _hosts(parsed_map) == ["web01"]
    assert parsed_map["connection_id"] == "other"
    assert any("several NagVis backends" in warning for warning in warnings)


def test_a_service_dynmap_names_its_members_by_host_and_service() -> None:
    # sha1("s1~~web01~~CPU load")[:6]
    pinned = (
        "define service {\nobject_id=39b656\nhost_name=web01\n"
        "service_description=CPU load\nx=400\ny=100\n}\n"
    )
    stale = (
        "define service {\nobject_id=abcdef\nhost_name=db01\n"
        "service_description=CPU load\nx=400\ny=200\n}\n"
    )
    content = _dynmap("dynmap_object_types=service", "backend_id=s1", objects=pinned + stale)

    parsed_map, _warnings = convert_cfg(content, "dm")

    assert [
        (o.get("host_name"), o.get("service_description"), o.get("grid_id"))
        for o in parsed_map["objects"]
    ] == [(None, None, None), ("web01", "CPU load", "dynmap")]


def test_objects_of_another_type_stay_as_they_are() -> None:
    content = _dynmap("dynmap_object_types=service", "backend_id=s1", objects=_STALE)

    parsed_map = cfg_to_map(content, "dm")

    assert [(o.get("host_name"), o.get("grid_id")) for o in parsed_map["objects"]] == [
        (None, None),
        ("db01", None),
    ]


def test_a_member_drawn_as_a_line_is_not_pinned_out_of_the_grid() -> None:
    line = (
        "define host {\nobject_id=1c59e1\nhost_name=web01\nview_type=line\n"
        "x=400,500\ny=100,200\n}\n"
    )
    content = _dynmap("dynmap_object_types=host", "backend_id=s1", objects=line)

    parsed_map, warnings = convert_cfg(content, "dm")

    assert [(o["type"], o.get("grid_id")) for o in parsed_map["objects"]] == [
        ("grid", None),
        ("line", None),
    ]
    assert len(warnings) == 1


def _site_map(*objects: MapObject) -> MapPayload:
    parsed_map = cfg_to_map("define global {\n}\n", "dm")
    parsed_map["connection_id"] = "cmk_central"
    parsed_map["objects"] = list(objects)
    return parsed_map


def test_a_grid_on_the_site_connection_of_a_distributed_setup_is_named() -> None:
    grid: MapObject = {"id": "dynmap", "type": "grid", "x": 0, "y": 0, "url_target": "_self"}

    assert grid_site_warnings(_site_map(grid), "cmk_central", distributed=True)


@pytest.mark.parametrize(
    "connection_id, distributed",
    [
        pytest.param(None, False, id="single-site"),
        pytest.param("live_1", True, id="other-connection"),
    ],
)
def test_a_grid_that_asks_one_site_is_not_named(
    connection_id: str | None, distributed: bool
) -> None:
    grid: MapObject = {
        "id": "dynmap",
        "type": "grid",
        "x": 0,
        "y": 0,
        "url_target": "_self",
        "connection_id": connection_id,
    }

    assert grid_site_warnings(_site_map(grid), "cmk_central", distributed=distributed) == []


def test_an_imported_dynmap_passes_the_daemon_schema() -> None:
    content = _dynmap(
        "dynmap_object_types=host",
        "dynmap_object_filter=Filter: name ~ web",
        "backend_id=s1",
        objects=_PINNED,
    )

    DaemonMapConfig.model_validate(cfg_to_map(content, "dm"))


def test_container_imports_as_graph_iframe() -> None:
    text = (
        "define container {\n object_id=c1\n x=100\n y=50\n"
        " url=http://example.com/dash\n w=300\n h=200\n}\n"
    )
    obj = _first_obj(cfg_to_map(text, "c"))
    assert obj["type"] == "graph"
    assert obj["graph_embed_type"] == "iframe"
    assert obj["graph_width"] == 300 and obj["graph_height"] == 200


# An inlined NagVis .cfg exercising every block type and view_type variant the
# parser supports. This pins the expected import shape so future parser changes
# can't silently regress (e.g. dropping aggregations or misclassifying a
# service-as-line as an icon).
def _by_id(parsed_map: MapPayload, obj_id: str) -> MapObject:
    matches = [o for o in parsed_map["objects"] if o["id"] == obj_id]
    assert len(matches) == 1, f"expected exactly one object with id {obj_id!r}, got {len(matches)}"
    return matches[0]


def test_fixture_global_settings(all_objects_map: MapPayload) -> None:
    assert all_objects_map["alias"] == "All Objects"
    assert all_objects_map["connection_id"] == "ZWEIFUENF"
    assert all_objects_map["icon_size"] == 32  # iconset=std_big
    assert all_objects_map["view"] == {"type": "static"}
    # cfg-import maps opt into the NagVis-classic renderer, in Maps' own colors
    assert all_objects_map["render_mode"] == "nagvis_classic"
    assert "background_color" not in all_objects_map


def test_fixture_object_count(all_objects_map: MapPayload) -> None:
    # 1 host + 4 services (icon/gadget/line-via-view_type/url) + 1 hg + 1 sg + 4 lines
    # (3 stateless: arrow_inward/arrow_end/plain + 1 service-bound weathermap) +
    # 1 textbox + 1 image (shape) + 1 map link + 1 aggregation = 15 objects.
    assert len(all_objects_map["objects"]) == 15


def test_fixture_host(all_objects_map: MapPayload) -> None:
    o = _by_id(all_objects_map, "host_h00001")
    assert o["type"] == "host"
    assert o["host_name"] == "localhost"
    assert (o["x"], o["y"]) == (200, 120)
    assert o["only_hard_states"] is True
    assert o["recognize_services"] is True


def test_fixture_service_icon(all_objects_map: MapPayload) -> None:
    o = _by_id(all_objects_map, "service_s00001")
    assert o["type"] == "service"
    assert o["service_description"] == "Memory"
    assert o["display"] == {"mode": "icon"}
    assert o["only_hard_states"] is True


def test_fixture_service_gadget(all_objects_map: MapPayload) -> None:
    o = _by_id(all_objects_map, "service_s00002")
    # gadget_url=std_speedometer.php must map to Maps gadget_type=gauge
    # (otherwise the gauge renders empty because no metric is selected).
    assert o["display"] == {
        "mode": "gadget",
        "gadget_type": "gauge",
        "gadget_metric": None,
        "image_size": 220,
    }


def test_fixture_service_with_view_type_line_becomes_line(
    all_objects_map: MapPayload,
) -> None:
    # The legacy format encodes lines as service blocks with view_type=line.
    o = _by_id(all_objects_map, "line_s00003")
    assert o["type"] == "line"
    assert (o["x"], o["y"], o["x2"], o["y2"]) == (200, 320, 800, 320)
    assert o["host_name"] == "localhost"
    assert o["service_description"] == "Interface 2"
    # No explicit line_type → default (11 → arrow_end)
    assert o["line_style"] == "arrow_end"


def test_fixture_hostgroup(all_objects_map: MapPayload) -> None:
    o = _by_id(all_objects_map, "hostgroup_hg0001")
    assert o["type"] == "hostgroup"
    assert o["group_name"] == "linux-servers"


def test_fixture_servicegroup(all_objects_map: MapPayload) -> None:
    o = _by_id(all_objects_map, "servicegroup_sg0001")
    assert o["type"] == "servicegroup"
    assert o["group_name"] == "disk-services"


@pytest.mark.parametrize(
    ("obj_id", "expected_style"),
    [
        pytest.param("line_l00001", "arrow_inward", id="type-10-bidirectional"),
        pytest.param("line_l00002", "arrow_end", id="type-11"),
        pytest.param("line_l00003", "plain", id="type-12"),
    ],
)
def test_fixture_line_styles(all_objects_map: MapPayload, obj_id: str, expected_style: str) -> None:
    o = _by_id(all_objects_map, obj_id)
    assert o["type"] == "line"
    assert o["line_style"] == expected_style


def test_fixture_service_bound_weathermap_line_carries_metrics(
    all_objects_map: MapPayload,
) -> None:
    # A bandwidth-labelled weathermap line decomposes into arrow_inward shape +
    # perfdata_label='bandwidth' + weather_color=True with both metrics resolved.
    o = _by_id(all_objects_map, "line_l00004")
    assert o["type"] == "line"
    assert o["line_style"] == "arrow_inward"
    assert o["line_perfdata_label"] == "bandwidth"
    assert o["line_weather_color"] is True
    assert o["host_name"] == "localhost"
    assert o["service_description"] == "Interface 2"
    assert o["weathermap_metric"] == "in"
    assert o["weathermap_metric_out"] == "out"
    # cfg's line_width=5 is NagVis half-width; doubled on import.
    assert o["line_width"] == 10


def test_fixture_textbox_html_stripped(all_objects_map: MapPayload) -> None:
    o = _by_id(all_objects_map, "textbox_tb0001")
    assert o["type"] == "textbox"
    # <b>…</b> and other tags stripped, <br> → \n, &nbsp; → real space
    assert o["label"]["text"] == "Hello World\nsecond line"
    # nagvis_classic anchors top-left, so x/y are the raw NagVis coords
    assert (o["x"], o["y"]) == (200, 820)


def test_fixture_shape_imports_as_image(all_objects_map: MapPayload) -> None:
    o = _by_id(all_objects_map, "image_sh0001")
    assert o["type"] == "image"
    assert o["image_src"] == "std_nagvis.png"


def test_fixture_map_link(all_objects_map: MapPayload) -> None:
    o = _by_id(all_objects_map, "map_m00001")
    assert o["type"] == "map"
    assert o["map_name"] == "other-map"


def test_fixture_aggregation(all_objects_map: MapPayload) -> None:
    # `define aggr { name=… }` must import as type=aggregation, not be dropped.
    o = _by_id(all_objects_map, "aggregation_ag0001")
    assert o["type"] == "aggregation"
    assert o["aggregation_id"] == "Host localhost"


def test_fixture_url_target_frameset_rewritten_to_blank(
    all_objects_map: MapPayload,
) -> None:
    o = _by_id(all_objects_map, "service_s00004")
    assert o["url"] == "https://example.com/dashboard"
    # url_target=main is a legacy frameset target → rewritten to _blank
    assert o["url_target"] == "_blank"


def test_cfg_to_map_out_of_range_values_still_validate() -> None:
    """A .cfg carrying values the daemon rejects must not cost the whole map.

    The daemon validates the map as one document, so a single out-of-range
    number or unsupported color used to 422 the import and leave every object
    without live state — not just the offending one.
    """
    objects_cfg = (
        "define global {\n"
        "    background_color = rgb(1,2,3)\n"
        "}\n"
        "define line {\n"
        "    x = 0,10\n"
        "    y = 0,10\n"
        "    line_width = 99\n"
        "    line_color_border = expression(alert(1))\n"
        "}\n"
        "define textbox {\n"
        "    x = 0\n"
        "    y = 0\n"
        '    text = <span style="color: rgb(255,0,0)">Alert</span>\n'
        "    border_color = rgb(9,9,9)\n"
        "}\n"
    )
    parsed_map = cfg_to_map(objects_cfg, map_name_from_filename("x" * 150 + ".cfg"))
    assert len(parsed_map["objects"]) == 2
    resolve_connection_ids(parsed_map, ["live_1"], "live_1")
    DaemonMapConfig.model_validate(parsed_map)

    # An automap has no objects of its own; its layer depths are the risk.
    automap_cfg = (
        "define global {\n    sources = automap\n    child_layers = 50\n    parent_layers = -3\n}\n"
    )
    automap = cfg_to_map(automap_cfg, "am")
    resolve_connection_ids(automap, ["live_1"], "live_1")
    DaemonMapConfig.model_validate(automap)


# ---------------------------------------------------------------------------
# Per-object monitoring connection (NagVis ``backend_id`` per object)
# ---------------------------------------------------------------------------


def test_cfg_to_map_object_backend_becomes_a_connection_override() -> None:
    # NagVis allows one map to mix monitoring sources; the daemon groups its
    # state fetch by connection, so the override has to survive the import.
    content = (
        "define global {\n    backend_id = primary\n}\n"
        "define host {\n    host_name = h1\n    backend_id = other_site\n"
        "    x = 10\n    y = 20\n    object_id = o1\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test"))["connection_id"] == "other_site"


def test_cfg_to_map_object_backend_inherited_from_its_template() -> None:
    content = (
        "define template {\n    name = t1\n    backend_id = other_site\n}\n"
        "define host {\n    host_name = h1\n    use = t1\n"
        "    x = 10\n    y = 20\n    object_id = o1\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test"))["connection_id"] == "other_site"


def test_cfg_to_map_object_takes_the_last_template_it_uses_that_exists() -> None:
    content = (
        "define template {\n    name = a\n    backend_id = site_a\n}\n"
        "define template {\n    name = b\n    backend_id = site_b\n}\n"
        "define host {\n    host_name = h1\n    use = a,b,missing\n"
        "    x = 10\n    y = 20\n    object_id = o1\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test"))["connection_id"] == "site_b"


def test_cfg_to_map_template_takes_what_its_own_template_sets() -> None:
    content = (
        "define template {\n    name = base\n    backend_id = site_a\n}\n"
        "define template {\n    name = t1\n    use = base\n}\n"
        "define host {\n    host_name = h1\n    use = t1\n"
        "    x = 10\n    y = 20\n    object_id = o1\n}\n"
    )
    assert _first_obj(cfg_to_map(content, "test"))["connection_id"] == "site_a"


def test_resolve_keeps_an_object_override_that_names_a_configured_connection() -> None:
    map_cfg = cfg_to_map(
        "define global {\n    backend_id = primary\n}\n"
        "define host {\n    host_name = h1\n    backend_id = secondary\n"
        "    x = 10\n    y = 20\n    object_id = o1\n}\n",
        "test",
    )

    assert resolve_connection_ids(map_cfg, ["primary", "secondary"], "primary") == []

    assert map_cfg["connection_id"] == "primary"
    assert _first_obj(map_cfg)["connection_id"] == "secondary"


def test_resolve_drops_an_object_override_equal_to_the_maps_connection() -> None:
    # Redundant: the object would resolve against the map's connection anyway.
    map_cfg = cfg_to_map(
        "define global {\n    backend_id = primary\n}\n"
        "define host {\n    host_name = h1\n    backend_id = primary\n"
        "    x = 10\n    y = 20\n    object_id = o1\n}\n",
        "test",
    )

    assert resolve_connection_ids(map_cfg, ["primary"], "primary") == []

    assert "connection_id" not in _first_obj(map_cfg)


def test_resolve_drops_an_unconfigured_object_override_and_says_so() -> None:
    """An unknown connection must not be silently swapped for a different one.

    Pointing the object at another connection would resolve it against a
    same-named host on the wrong site and report that host's state as if it were
    the right one — so the override is dropped and the operator told.
    """
    map_cfg = cfg_to_map(
        "define global {\n    backend_id = primary\n}\n"
        "define host {\n    host_name = h1\n    backend_id = gone\n"
        "    x = 10\n    y = 20\n    object_id = o1\n}\n"
        "define host {\n    host_name = h2\n    backend_id = gone\n"
        "    x = 30\n    y = 40\n    object_id = o2\n}\n",
        "test",
    )

    warnings = resolve_connection_ids(map_cfg, ["primary"], "primary")

    assert all("connection_id" not in obj for obj in map_cfg["objects"])
    assert len(warnings) == 1
    assert "'gone'" in warnings[0]
    assert "2 objects" in warnings[0]


def test_resolve_reports_the_map_level_fallback() -> None:
    map_cfg = cfg_to_map("define global {\n    backend_id = gone\n}\n", "test")

    warnings = resolve_connection_ids(map_cfg, ["primary"], "primary")

    assert map_cfg["connection_id"] == "primary"
    assert len(warnings) == 1
    assert "'gone'" in warnings[0] and "'primary'" in warnings[0]


def test_resolve_follows_the_map_when_object_and_map_share_a_gone_backend() -> None:
    # Both named the same source installation's backend: the map is remapped and
    # the object simply follows it, so this is not worth a second warning.
    map_cfg = cfg_to_map(
        "define global {\n    backend_id = gone\n}\n"
        "define host {\n    host_name = h1\n    backend_id = gone\n"
        "    x = 10\n    y = 20\n    object_id = o1\n}\n",
        "test",
    )

    warnings = resolve_connection_ids(map_cfg, ["primary"], "primary")

    assert map_cfg["connection_id"] == "primary"
    assert "connection_id" not in _first_obj(map_cfg)
    assert len(warnings) == 1  # only the map-level fallback


def test_resolve_gives_a_map_without_backend_the_default_silently() -> None:
    map_cfg = cfg_to_map("define host {\n    host_name = h1\n}\n", "test")

    assert resolve_connection_ids(map_cfg, ["primary", "cmk_mysite"], "cmk_mysite") == []

    assert map_cfg["connection_id"] == "cmk_mysite"


@pytest.mark.parametrize("backend", ["mysite", "mysite_bi"])
def test_resolve_maps_a_checkmk_nagvis_backend_to_the_sites_connection(backend: str) -> None:
    # NagVis on a Checkmk site names its backends after the site.
    map_cfg = cfg_to_map(
        f"define global {{\n    backend_id = {backend}\n}}\n"
        f"define aggr {{\n    name = bi1\n    backend_id = {backend}\n}}\n",
        "test",
    )

    assert resolve_connection_ids(map_cfg, ["primary", "cmk_mysite"], "primary") == []

    assert map_cfg["connection_id"] == "cmk_mysite"
    assert "connection_id" not in _first_obj(map_cfg)


def test_resolve_prefers_a_site_named_like_a_bi_backend() -> None:
    map_cfg = cfg_to_map("define global {\n    backend_id = foo_bi\n}\n", "test")

    assert resolve_connection_ids(map_cfg, ["cmk_foo", "cmk_foo_bi"], "cmk_foo") == []

    assert map_cfg["connection_id"] == "cmk_foo_bi"


def test_resolve_maps_an_object_backend_of_another_checkmk_site() -> None:
    map_cfg = cfg_to_map(
        "define host {\n    host_name = h1\n    backend_id = remote\n}\n",
        "test",
    )

    assert resolve_connection_ids(map_cfg, ["cmk_central", "cmk_remote"], "cmk_central") == []

    assert _first_obj(map_cfg)["connection_id"] == "cmk_remote"


def test_resolve_does_not_report_a_default_the_site_lacks() -> None:
    map_cfg = cfg_to_map("define host {\n    host_name = h1\n}\n", "test")

    assert resolve_connection_ids(map_cfg, ["primary"], "cmk_mysite") == []

    assert map_cfg["connection_id"] == "primary"


@pytest.mark.parametrize(
    "content, warning",
    [
        pytest.param(
            "define host {\n host_name=h1\n view_type=gadget\n gadget_url=my_gadget.php\n}\n"
            "define host {\n host_name=h2\n view_type=gadget\n gadget_url=other.php\n}\n",
            "2 custom gadgets are shown as icons. Choose a gadget type in the editor.",
            id="custom-gadgets",
        ),
        pytest.param(
            "define textbox {\n text=<b>Core</b> <a href='/x'>switches</a>\n}\n",
            "1 HTML textbox keeps its text, bold, color, size and alignment, but loses",
            id="html-textbox",
        ),
        pytest.param(
            "define textbox {\n text=<span style='background-color:red'>Down</span>\n}\n",
            "1 HTML textbox keeps its text, bold, color, size and alignment, but loses",
            id="html-textbox-style",
        ),
        pytest.param(
            "define map {\n map_name=dc\n url=[htmlbase]/index.php?show=[map_name]\n}\n",
            "1 link led to NagVis and was left out.",
            id="nagvis-link",
        ),
        pytest.param(
            "define host {\n host_name=h1\n hover_url=https://example.com/info\n}\n",
            "1 object has a hover URL. Maps keeps it, but does not show it on hover.",
            id="hover-url",
        ),
        pytest.param(
            "define host {\n host_name=h1\n url=status.cgi?host=[name]&backend=[backend_id]\n}\n",
            "1 link uses NagVis macros that Maps does not fill in.",
            id="macros-in-links",
        ),
        pytest.param(
            "define global {\n hover_template=custom\n}\ndefine host {\n host_name=h1\n}\n",
            "1 object uses a NagVis hover template file, which Maps does not have: custom.",
            id="hover-template-file",
        ),
        pytest.param(
            "define host {\n host_name=h1\n context_template=ops\n}\n",
            "1 object uses a NagVis context template file, which Maps does not have: ops.",
            id="context-template-file",
        ),
        pytest.param(
            "define global {\n header_template=on-demand-filter\n}\n",
            "The map uses the NagVis header template file 'on-demand-filter'.",
            id="header-template-file",
        ),
        pytest.param(
            "define global {\n iconset=traffic\n}\n",
            "The map uses the custom icon set 'traffic'",
            id="custom-iconset-of-the-map",
        ),
        pytest.param(
            "define host {\n host_name=h1\n iconset=traffic\n}\n",
            "1 object uses a custom icon set and shows the state icon of Maps: traffic.",
            id="custom-iconset-of-an-object",
        ),
        pytest.param(
            "define line {\n x=10,100\n y=10,100\n line_type=10\n line_cut=0.3\n}\n",
            "1 line is split elsewhere than in its middle (line_cut).",
            id="line-cut",
        ),
        pytest.param(
            "define global {\n event_sound=1\n}\n",
            "The map plays a sound or keeps an event log",
            id="event-sound",
        ),
        pytest.param(
            "define global {\n sources=automap\n rankdir=TB\n}\ndefine host {\n host_name=h1\n}\n",
            "does not carry over these automap layout options: rankdir",
            id="automap-settings",
        ),
        pytest.param(
            "define global {\n sources=automap\n}\ndefine host {\n host_name=h1\n}\n",
            "1 object of the automap file was left out, as Maps lays out a flow map itself.",
            id="automap-objects",
        ),
        pytest.param(
            "define global {\n sources=my_cmdb\n}\n",
            "The map takes objects from NagVis sources Maps does not have: my_cmdb.",
            id="unknown-source",
        ),
        pytest.param(
            "define widget {\n x=1\n}\n",
            "1 object of an unknown type was left out: widget.",
            id="unknown-object-type",
        ),
    ],
)
def test_import_names_what_maps_does_not_carry_over(content: str, warning: str) -> None:
    _parsed_map, warnings = convert_cfg(content, "m")

    assert any(warning in w for w in warnings), warnings


def test_import_does_not_warn_about_what_maps_carries_over() -> None:
    content = (
        "define global {\n iconset=std_small\n hover_template=default\n}\n"
        "define template {\n name=t\n}\n"
        "define host {\n host_name=h1\n view_type=gadget\n gadget_url=std_bar.php\n use=t\n}\n"
        "define host {\n host_name=h2\n url=/check_mk/view.py?host=h2\n}\n"
        "define textbox {\n text=<font color='red'><b>Core</b><br>switches</font>\n}\n"
        "define textbox {\n text=<div style='text-align:center'>Core</div>\n}\n"
        "define line {\n x=10,100\n y=10,100\n line_cut=0.5\n}\n"
        "define line {\n x=10,50,100\n y=10,50,100\n line_type=10\n line_cut=0.3\n}\n"
        "define line {\n x=10,100\n y=10,100\n line_type=11\n line_cut=0.3\n}\n"
        "define host {\n host_name=h3\n iconset=std_geo\n}\n"
    )

    _parsed_map, warnings = convert_cfg(content, "m")

    assert warnings == []


def test_import_does_not_warn_about_automap_settings_at_their_defaults() -> None:
    content = "define global {\n sources=automap\n render_mode=undirected\n filter_by_state=0\n}\n"

    _parsed_map, warnings = convert_cfg(content, "m")

    assert warnings == []
