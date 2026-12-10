#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Unit tests for the daemon's map schema (validation/migration)."""

from collections.abc import Callable

import pytest
from pydantic import ValidationError

from cmk.maps.backend.schemas.map import GeoView, MapConfig, MapElement
from cmk.maps.shared.map_payload import (
    BUNDLE_HOSTS_MAX,
    FLOW_POSITIONS_MAX,
    GRID_MAX_PER_MAP,
    MAP_BUNDLE_HOSTS_MAX,
    MAP_OBJECTS_MAX,
    PRESENTATION_ELEMENTS_MAX,
)


def test_object_filter_without_filter_header_is_rejected() -> None:
    # A dyngroup filter must be safe ``Filter:`` combinator lines. Raw livestatus
    # column syntax (no header) is rejected so it can never reach the query path.
    with pytest.raises(ValidationError):
        MapElement.model_validate(
            {"id": "dg", "type": "dyngroup", "object_filter": "host_name ~ srv"}
        )


def test_object_filter_normalises_and_empty_becomes_none() -> None:
    obj = MapElement.model_validate(
        {"id": "dg", "type": "dyngroup", "object_filter": "Filter: host_name ~ srv"}
    )
    assert obj.object_filter == "Filter: host_name ~ srv\n"
    empty = MapElement.model_validate({"id": "dg2", "type": "dyngroup", "object_filter": "  "})
    assert empty.object_filter is None


def test_url_target_folds_unsafe_targets_to_blank() -> None:
    # _top / _parent (or a named frame) would let a click-through URL replace the
    # whole Checkmk UI with an external page, so anything but _blank/_self folds.
    for unsafe in ("_top", "_parent", "victimframe"):
        obj = MapElement.model_validate({"id": "o", "type": "host", "url_target": unsafe})
        assert obj.url_target == "_blank"


def test_url_target_keeps_safe_targets() -> None:
    for safe in ("_blank", "_self"):
        obj = MapElement.model_validate({"id": "o", "type": "host", "url_target": safe})
        assert obj.url_target == safe


def test_background_image_traversal_is_dropped() -> None:
    # background_image is a bare uploaded filename the SPA expands into an asset
    # URL; a path-traversal value must not survive to become a same-origin GET.
    cfg = MapConfig.model_validate({"name": "m", "background_image": "../../check_mk/logout.py"})
    assert cfg.background_image is None
    kept = MapConfig.model_validate({"name": "m", "background_image": "photo.png"})
    assert kept.background_image == "photo.png"


def test_image_src_bare_filename_is_kept() -> None:
    obj = MapElement.model_validate({"id": "o", "type": "host", "image_src": "icon.svg"})
    assert obj.image_src == "icon.svg"
    bad = MapElement.model_validate({"id": "o", "type": "host", "image_src": "../evil.svg"})
    assert bad.image_src is None


def test_custom_icon_traversal_is_dropped() -> None:
    # The custom icon wins over image_src in the SPA, so it needs the same guard.
    obj = MapElement.model_validate(
        {"id": "o", "type": "host", "display": {"image": "../../check_mk/logout.py"}}
    )
    assert obj.display is not None
    assert obj.display.image is None


def test_legacy_weathermap_style_migrates_to_arrow_inward() -> None:
    # A stored map with line_style='weathermap' must keep loading by
    # rewriting transparently to the orthogonal model on validation.
    obj = MapElement.model_validate(
        {
            "id": "line_legacy",
            "type": "line",
            "line_style": "weathermap",
            "host_name": "h",
            "service_description": "s",
        }
    )
    assert obj.line_style == "arrow_inward"
    assert obj.line_perfdata_label == "bandwidth"
    assert obj.line_weather_color is True


@pytest.mark.parametrize(
    "view",
    [
        pytest.param({"lat": 95.0}, id="lat"),
        pytest.param({"lng": -181.0}, id="lng"),
        pytest.param({"zoom": 19}, id="zoom"),
    ],
)
def test_geo_map_view_rejects_a_view_it_cannot_open_on(view: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        GeoView.model_validate({"type": "geo", **view})


@pytest.mark.parametrize("pool", ["noc wall", "a" * 101])
def test_rotation_pool_must_be_usable_in_a_url(pool: str) -> None:
    with pytest.raises(ValidationError):
        MapConfig.model_validate({"name": "m", "rotation_pools": [pool]})


@pytest.mark.parametrize("pool", ["noc", "a" * 100])
def test_rotation_pools_are_kept(pool: str) -> None:
    assert MapConfig.model_validate({"name": "m", "rotation_pools": [pool]}).rotation_pools == [
        pool
    ]


def test_background_defaults_to_its_own_size_at_the_top_left() -> None:
    cfg = MapConfig.model_validate({"name": "m"})
    assert (cfg.background_style, cfg.background_position) == ("single", "top_left")


@pytest.mark.parametrize(
    "field, value", [("background_style", "cover"), ("background_position", "bottom")]
)
def test_unknown_background_layout_is_rejected(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        MapConfig.model_validate({"name": "m", field: value})


def test_background_color_that_is_no_color_is_rejected() -> None:
    # It ends up in the canvas' inline style.
    with pytest.raises(ValidationError):
        MapConfig.model_validate({"name": "m", "background_color": "red; background: url(x)"})


@pytest.mark.parametrize(
    "host_setting",
    [
        pytest.param({"recognize_services": True}, id="counting-services"),
        pytest.param({"exclude_members": "^db-"}, id="leaving-out-members"),
        pytest.param({"exclude_member_states": "^db-"}, id="ignoring-states"),
    ],
)
def test_a_grid_of_services_takes_no_setting_of_a_host(host_setting: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        MapElement.model_validate(
            {"id": "g", "type": "grid", "object_types": "service", **host_setting}
        )


def test_a_grid_of_hosts_takes_no_service_pattern() -> None:
    with pytest.raises(ValidationError):
        MapElement.model_validate({"id": "g", "type": "grid", "exclude_members": "web~~CPU"})


def _grids(count: int) -> list[dict[str, object]]:
    return [{"id": f"g{i}", "type": "grid"} for i in range(count)]


def test_a_map_takes_a_limited_number_of_grids() -> None:
    MapConfig.model_validate({"name": "m", "objects": _grids(GRID_MAX_PER_MAP)})

    with pytest.raises(ValidationError):
        MapConfig.model_validate({"name": "m", "objects": _grids(GRID_MAX_PER_MAP + 1)})


def test_only_a_static_map_takes_a_grid() -> None:
    with pytest.raises(ValidationError):
        MapConfig.model_validate({"name": "m", "view": {"type": "flow"}, "objects": _grids(1)})


def test_a_grid_id_is_one_its_members_ids_can_carry() -> None:
    with pytest.raises(ValidationError):
        MapElement.model_validate({"id": "a:b", "type": "grid"})


def test_only_a_host_or_a_service_is_pinned_out_of_a_grid() -> None:
    with pytest.raises(ValidationError):
        MapElement.model_validate({"id": "t", "type": "textbox", "grid_id": "g"})


def test_a_geo_bundle_takes_no_filter() -> None:
    with pytest.raises(ValidationError, match="bound by its hosts"):
        MapElement.model_validate(
            {
                "id": "b",
                "type": "dyngroup",
                "bundle_kind": "static",
                "bundle_hosts": ["web01"],
                "object_filter": "Filter: name = web01",
            }
        )


def _hosts(count: int) -> dict[str, object]:
    return {"objects": [{"id": f"h{i}", "type": "host"} for i in range(count)]}


def _positions(count: int) -> dict[str, object]:
    return {
        "view": {"type": "flow", "positions": {f"h{i}": {"x": 0, "y": 0} for i in range(count)}}
    }


def _bundle(count: int) -> dict[str, object]:
    bundle = {"id": "b", "type": "dyngroup", "bundle_kind": "static"}
    return {"objects": [{**bundle, "bundle_hosts": [f"h{i}" for i in range(count)]}]}


def _slide(count: int) -> dict[str, object]:
    elements = [{"kind": "shape", "id": f"s{i}"} for i in range(count)]
    return {"view": {"type": "presentation", "elements": elements}}


@pytest.mark.parametrize(
    ("entries", "limit"),
    [
        pytest.param(_hosts, MAP_OBJECTS_MAX, id="objects"),
        pytest.param(_positions, FLOW_POSITIONS_MAX, id="flow-positions"),
        pytest.param(_bundle, BUNDLE_HOSTS_MAX, id="bundle-hosts"),
        pytest.param(_slide, PRESENTATION_ELEMENTS_MAX, id="slide-elements"),
    ],
)
def test_a_map_takes_a_limited_number_of_entries(
    entries: Callable[[int], dict[str, object]], limit: int
) -> None:
    MapConfig.model_validate({"name": "m", **entries(limit)})

    with pytest.raises(ValidationError):
        MapConfig.model_validate({"name": "m", **entries(limit + 1)})


def _bundles(count: int) -> dict[str, object]:
    full = [f"h{i}" for i in range(BUNDLE_HOSTS_MAX)]
    return {
        "objects": [
            {"id": f"b{i}", "type": "dyngroup", "bundle_kind": "static", "bundle_hosts": full}
            for i in range(count)
        ]
    }


def test_a_map_takes_a_limited_number_of_bundle_hosts_in_all() -> None:
    bundles = MAP_BUNDLE_HOSTS_MAX // BUNDLE_HOSTS_MAX
    MapConfig.model_validate({"name": "m", **_bundles(bundles)})

    with pytest.raises(ValidationError):
        MapConfig.model_validate({"name": "m", **_bundles(bundles + 1)})


@pytest.mark.parametrize("host", ["", "web 01", "$(id)"])
def test_a_bundle_host_must_be_a_host_name(host: str) -> None:
    with pytest.raises(ValidationError):
        MapElement.model_validate(
            {"id": "b", "type": "dyngroup", "bundle_kind": "static", "bundle_hosts": [host]}
        )
