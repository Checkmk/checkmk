#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""End-to-end CRUD behavior tests for the Maps REST-API endpoints.

Exercises the endpoints through the real WSGI app + pagetype store (create →
show → list → update-with-ETag → delete), plus the error paths and a
discriminated-union round-trip, complementing the shape contract test
(``test_maps_map_contract``) which pins the schema against the daemon.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus

import pytest

from cmk.ccc.user import UserId
from cmk.maps.rest_api import utils
from cmk.maps.rest_api.internal import signed_maps
from cmk.maps.shared.map_payload import (
    BUNDLE_HOSTS_MAX,
    GRID_MAX_PER_MAP,
    MAP_BUNDLE_HOSTS_MAX,
    MAP_CONFIG_MAX_BYTES,
    MAP_OBJECTS_MAX,
)
from tests.testlib.unit.rest_api_client import ClientRegistry, Response


def _map(name: str, **overrides: object) -> dict[str, object]:
    """A complete map payload — the REST model requires the structural fields."""
    map_spec: dict[str, object] = {
        "name": name,
        "alias": name.title(),
        "connection_id": "live_1",
        "icon_size": None,
        "rotation_interval": 0,
        "sort_order": 0,
        "click_action": "link",
        "view": {"type": "static"},
        "objects": [],
    }
    map_spec.update(overrides)
    return map_spec


def _host_object(
    obj_id: str,
    *,
    obj_type: str = "host",
    x: object = 10,
    y: object = 20,
    url_target: str = "_blank",
    **groups: object,
) -> dict[str, object]:
    # The REST object model is grouped: identity + the required ``position`` and
    # ``link`` sub-objects, plus per-concern groups (``binding``, ``line``, …)
    # passed through ``groups``.
    obj: dict[str, object] = {
        "id": obj_id,
        "type": obj_type,
        "position": {"x": x, "y": y},
        "link": {"url_target": url_target},
    }
    obj.update(groups)
    return obj


def _element(kind: str, elem_id: str, **overrides: object) -> dict[str, object]:
    elem: dict[str, object] = {
        "kind": kind,
        "id": elem_id,
        "transform": {
            "x": 0,
            "y": 0,
            "w": 120,
            "h": 80,
            "rotation": 0,
            "z": 0,
            "opacity": 1.0,
            "locked": False,
            "hidden": False,
        },
    }
    elem.update(overrides)
    return elem


_STATIC_MAP = _map(
    "map1",
    alias="Map One",
    view={"type": "static", "problems_only": True},
    objects=[_host_object("o1", binding={"host_name": "srv1"})],
)

_PRESENTATION_MAP = _map(
    "slide1",
    view={
        "type": "presentation",
        "width": 1920,
        "height": 1080,
        "theme": "midnight",
        "elements": [
            _element(
                "shape",
                "s1",
                shape="rect",
                stroke_width=1,
                corner_radius=0,
                dash="solid",
                fill="#3b82f6",
            ),
            _element(
                "text",
                "t1",
                text="Title",
                font_size=16,
                font_weight="normal",
                font_style="normal",
                text_align="left",
                line_height=1.3,
                letter_spacing=0,
            ),
        ],
    },
)


def test_create_show_list_delete(clients: ClientRegistry) -> None:
    created = clients.Maps.create(config=_STATIC_MAP)
    assert created.json["extensions"]["config"]["name"] == "map1"

    shown = clients.Maps.get("map1")
    assert shown.json["extensions"]["config"]["alias"] == "Map One"
    assert shown.json["extensions"]["can_edit"] is True
    # The show response carries the GUI signature the SPA relays to the daemon.
    assert shown.json["extensions"]["config_b64"]
    assert shown.json["extensions"]["sig"]

    listed = clients.Maps.get_all()
    assert any(entry["id"] == "map1" for entry in listed.json["value"])

    clients.Maps.delete("map1", etag="valid_etag")
    clients.Maps.get("map1", expect_ok=False).assert_status_code(HTTPStatus.NOT_FOUND)


def test_create_duplicate_returns_409(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_STATIC_MAP)
    clients.Maps.create(config=_STATIC_MAP, expect_ok=False).assert_status_code(HTTPStatus.CONFLICT)


def test_create_with_a_reserved_name_returns_400(clients: ClientRegistry) -> None:
    response = clients.Maps.create(config=_map("other"), expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "reserved" in response.json["detail"]


def test_a_map_created_under_the_name_of_a_builtin_takes_its_place_for_its_owner(
    clients: ClientRegistry,
) -> None:
    clients.Maps.create(config=_map("all_hosts", alias="My radar"))

    shown = clients.Maps.get("all_hosts")
    assert shown.json["extensions"]["is_builtin"] is False
    assert shown.json["extensions"]["config"]["alias"] == "My radar"


def test_a_published_copy_of_a_builtin_leaves_others_the_builtin(
    clients: ClientRegistry,
    with_automation_user: tuple[UserId, str],
    with_automation_user_not_admin: tuple[UserId, str],
) -> None:
    with _acting_as(clients, with_automation_user_not_admin, with_automation_user):
        created = clients.Maps.create(
            config=_map("all_hosts", alias="Their radar"),
            visibility={"publish": "all", "hide_in_monitor_menu": False},
        )
    assert created.json["extensions"]["visibility"]["publish"] == "all"

    assert clients.Maps.get("all_hosts").json["extensions"]["is_builtin"] is True


def test_a_copy_of_a_builtin_published_by_who_may_modify_builtins_replaces_it_for_all(
    clients: ClientRegistry,
    with_automation_user: tuple[UserId, str],
    with_automation_user_not_admin: tuple[UserId, str],
) -> None:
    clients.Maps.create(
        config=_map("all_hosts", alias="Our radar"),
        visibility={"publish": "all", "hide_in_monitor_menu": False},
    )

    with _acting_as(clients, with_automation_user_not_admin, with_automation_user):
        shown = clients.Maps.get("all_hosts")
    assert shown.json["extensions"]["owner"] == str(with_automation_user[0])


def test_map_name_limit_served_to_the_spa_is_the_one_create_applies(
    clients: ClientRegistry,
) -> None:
    # The SPA checks a new map's name against this limit while the user types,
    # so it has to be exactly the one map creation enforces.
    max_length = clients.Maps.get_authoring_settings().json["map_name"]["max_length"]

    clients.Maps.create(config={**_STATIC_MAP, "name": "a" * max_length})
    clients.Maps.create(
        config={**_STATIC_MAP, "name": "a" * (max_length + 1)}, expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_update_roundtrip_with_valid_etag(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_STATIC_MAP)
    updated = {**_STATIC_MAP, "alias": "Renamed"}
    resp = clients.Maps.edit("map1", config=updated, etag="valid_etag")
    assert resp.json["extensions"]["config"]["alias"] == "Renamed"
    assert clients.Maps.get("map1").json["extensions"]["config"]["alias"] == "Renamed"


def test_update_with_stale_etag_returns_412(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_STATIC_MAP)
    clients.Maps.edit(
        "map1", config=_STATIC_MAP, etag="invalid_etag", expect_ok=False
    ).assert_status_code(HTTPStatus.PRECONDITION_FAILED)


def _edit(
    clients: ClientRegistry, config: dict[str, object], if_match: str, *, expect_ok: bool = True
) -> Response:
    return clients.Maps.request(
        "put",
        url=f"/objects/map/{config['name']}",
        body={"config": config},
        headers={"If-Match": if_match},
        expect_ok=expect_ok,
    )


def test_every_save_sets_a_later_version_than_the_one_sent(clients: ClientRegistry) -> None:
    sent = 2**53
    clients.Maps.create(config={**_STATIC_MAP, "version": sent})
    created = clients.Maps.get("map1").json["extensions"]["config"]["version"]

    clients.Maps.edit("map1", config={**_STATIC_MAP, "version": sent}, etag="star")
    saved = clients.Maps.get("map1").json["extensions"]["config"]["version"]

    assert created < saved < sent


def test_a_save_against_the_signed_map_opened_is_refused_once_another_landed(
    clients: ClientRegistry,
) -> None:
    clients.Maps.create(config=_STATIC_MAP)
    opened = clients.Maps.get_signed_map("map1").headers["ETag"]

    _edit(clients, {**_STATIC_MAP, "alias": "First"}, opened)
    _edit(clients, {**_STATIC_MAP, "alias": "Second"}, opened, expect_ok=False).assert_status_code(
        HTTPStatus.PRECONDITION_FAILED
    )
    assert clients.Maps.get("map1").json["extensions"]["config"]["alias"] == "First"


def test_a_save_against_a_builtin_is_refused_once_it_was_customized(
    clients: ClientRegistry,
) -> None:
    builtin = clients.Maps.get_signed_map("all_hosts").headers["ETag"]

    _edit(clients, _map("all_hosts", alias="First"), builtin)
    _edit(clients, _map("all_hosts", alias="Second"), builtin, expect_ok=False).assert_status_code(
        HTTPStatus.PRECONDITION_FAILED
    )


def test_update_missing_returns_404(clients: ClientRegistry) -> None:
    clients.Maps.edit(
        "does-not-exist", config=_map("does-not-exist"), etag="star", expect_ok=False
    ).assert_status_code(HTTPStatus.NOT_FOUND)


def test_delete_missing_returns_404(clients: ClientRegistry) -> None:
    clients.Maps.delete("does-not-exist", expect_ok=False).assert_status_code(HTTPStatus.NOT_FOUND)


def test_presentation_map_discriminated_union_roundtrips(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_PRESENTATION_MAP)
    elements = clients.Maps.get("slide1").json["extensions"]["config"]["view"]["elements"]
    assert {el["kind"] for el in elements} == {"shape", "text"}


def test_a_presentation_background_must_name_an_image_file(clients: ClientRegistry) -> None:
    slide = _map(
        "slide2",
        view={
            "type": "presentation",
            "width": 1920,
            "height": 1080,
            "theme": "midnight",
            "elements": [],
            "background_image": "/heute/check_mk/logout.py",
        },
    )
    clients.Maps.create(config=slide, expect_ok=False).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_show_map_with_unrepresentable_stored_spec_returns_clean_409(
    clients: ClientRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A stored spec that no longer fits the model must answer 409, not crash with
    # an unhandled 500 (the list tolerates the same shape via ``utils._list_view``).
    clients.Maps.create(config=_STATIC_MAP)

    def _raise_validation_error(_spec: object) -> object:
        return utils._MAP_ADAPTER.validate_python({"name": "broken"})  # noqa: SLF001

    monkeypatch.setattr(utils, "map_from_spec", _raise_validation_error)
    resp = clients.Maps.get("map1", expect_ok=False)
    resp.assert_status_code(HTTPStatus.CONFLICT)
    assert "cannot be represented" in resp.json["title"]


def test_new_map_is_private_by_default(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_STATIC_MAP)
    assert clients.Maps.get("map1").json["extensions"]["visibility"]["publish"] == "private"


def test_new_map_is_in_the_monitor_menu_by_default(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_STATIC_MAP)
    visibility = clients.Maps.get("map1").json["extensions"]["visibility"]
    assert visibility["hide_in_monitor_menu"] is False


def test_map_created_out_of_the_monitor_menu_is_listed_as_such(clients: ClientRegistry) -> None:
    clients.Maps.create(
        config=_STATIC_MAP, visibility={"publish": "private", "hide_in_monitor_menu": True}
    )

    assert clients.Maps.get("map1").json["extensions"]["visibility"]["hide_in_monitor_menu"]
    listed = {entry["id"]: entry for entry in clients.Maps.get_all().json["value"]}
    assert listed["map1"]["extensions"]["visibility"]["hide_in_monitor_menu"] is True


def test_update_keeps_the_menu_choice_unless_the_visibility_is_sent(
    clients: ClientRegistry,
) -> None:
    clients.Maps.create(
        config=_STATIC_MAP, visibility={"publish": "private", "hide_in_monitor_menu": True}
    )

    kept = clients.Maps.edit("map1", config={**_STATIC_MAP, "alias": "Renamed"})
    assert kept.json["extensions"]["visibility"]["hide_in_monitor_menu"] is True

    shown = clients.Maps.edit(
        "map1", config=_STATIC_MAP, visibility={"publish": "private", "hide_in_monitor_menu": False}
    )
    assert shown.json["extensions"]["visibility"]["hide_in_monitor_menu"] is False


@pytest.mark.parametrize(
    "name",
    ["all_hosts", "service_problems", "infrastructure", "monitoring_folders", "noc_wall"],
)
def test_builtin_maps_serialize_through_the_rest_model(clients: ClientRegistry, name: str) -> None:
    # The shipped built-ins must be complete maps: showing one round-trips the
    # stored spec through the full REST map model (guards against a built-in
    # that omits a structural field the daemon would otherwise default).
    shown = clients.Maps.get(name)
    assert shown.json["extensions"]["is_builtin"] is True
    assert shown.json["extensions"]["visibility"]["hide_in_monitor_menu"] is True
    assert shown.json["extensions"]["config"]["name"] == name


def test_customizing_a_builtin_creates_an_own_override(clients: ClientRegistry) -> None:
    # A shipped built-in map is customizable in place: the update resolves the
    # built-in by name and writes an own override, so operators can tailor the
    # built-in operator maps.
    shown = clients.Maps.get("all_hosts")
    assert shown.json["extensions"]["is_builtin"] is True

    updated = clients.Maps.edit(
        "all_hosts", config=_map("all_hosts", alias="My Hosts"), etag="star"
    )
    assert updated.json["extensions"]["config"]["alias"] == "My Hosts"
    assert updated.json["extensions"]["is_builtin"] is False
    # The override starts from the built-in's place outside the Monitor menu.
    assert updated.json["extensions"]["visibility"]["hide_in_monitor_menu"] is True

    reread = clients.Maps.get("all_hosts")
    assert reread.json["extensions"]["config"]["alias"] == "My Hosts"
    assert reread.json["extensions"]["is_builtin"] is False


def test_deleting_a_builtin_is_refused(clients: ClientRegistry) -> None:
    assert clients.Maps.get("all_hosts").json["extensions"]["is_builtin"] is True
    clients.Maps.delete("all_hosts", expect_ok=False).assert_status_code(HTTPStatus.FORBIDDEN)


def test_update_with_mismatched_config_name_returns_400(clients: ClientRegistry) -> None:
    # The map to write is the path map; a body naming a different map must be
    # rejected rather than stored under the path key with a divergent payload name
    # (which would also get GUI-signed under that wrong name for the daemon).
    clients.Maps.create(config=_STATIC_MAP)
    clients.Maps.edit("map1", config=_map("map2"), etag="star", expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


@pytest.mark.parametrize("scope", ["contact_groups", "sites"])
def test_publish_without_targets_returns_400(clients: ClientRegistry, scope: str) -> None:
    # Sharing to groups/sites with no targets would clamp silently to private;
    # it must be an explicit 400 instead.
    clients.Maps.create(
        config=_STATIC_MAP,
        visibility={"publish": scope, "hide_in_monitor_menu": False},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)
    clients.Maps.create(
        config=_STATIC_MAP,
        visibility={"publish": scope, "groups": [], "hide_in_monitor_menu": False},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def _dyngroup_map(object_filter: str, *, alias: str = "Map1") -> dict[str, object]:
    return _map(
        "map1",
        alias=alias,
        objects=[
            _host_object(
                "d1",
                obj_type="dyngroup",
                binding={"object_types": "host", "object_filter": object_filter},
            )
        ],
    )


def test_a_filter_livestatus_would_refuse_is_refused(clients: ClientRegistry) -> None:
    clients.Maps.create(
        config=_dyngroup_map("Filter: description ~ CPU\n"), expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_a_refused_filter_is_named_at_its_field(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_dyngroup_map("Filter: name ~ web\n"))

    resp = clients.Maps.edit(
        "map1", config=_dyngroup_map("Filter: nme ~ web\n"), etag="star", expect_ok=False
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["fields"]["body.config.objects.0.binding.object_filter"]["msg"] == (
        "unknown column 'nme'"
    )


def test_a_filter_the_map_already_had_is_not_checked_again(
    clients: ClientRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    clients.Maps.create(config=_dyngroup_map("Filter: name ~ web\n"))

    def _column_dropped(*_: object) -> None:
        raise ValueError("unknown column 'name'")

    # As if a later Checkmk version had dropped the column the stored filter names.
    monkeypatch.setattr(utils, "check_object_filter", _column_dropped)

    clients.Maps.edit(
        "map1", config=_dyngroup_map("Filter: name ~ web\n", alias="Moved"), etag="star"
    )


def _radar_map(object_filter: str, *, alias: str = "Map1") -> dict[str, object]:
    view = {
        "type": "radar",
        "filter": "all_services",
        "filter_value": "",
        "object_filter": object_filter,
    }
    return _map("map1", alias=alias, view=view)


def test_a_radar_filter_is_checked_against_the_services_table(clients: ClientRegistry) -> None:
    resp = clients.Maps.create(config=_radar_map("Filter: nme ~ web\n"), expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert resp.json["fields"]["body.config.view.object_filter"]["msg"] == ("unknown column 'nme'")


def test_a_radar_filter_the_map_already_had_is_not_checked_again(
    clients: ClientRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    clients.Maps.create(config=_radar_map("Filter: description ~ CPU\n"))

    def _column_dropped(*_: object) -> None:
        raise ValueError("unknown column 'description'")

    # As if a later Checkmk version had dropped the column the stored filter names.
    monkeypatch.setattr(utils, "check_object_filter", _column_dropped)

    clients.Maps.edit(
        "map1", config=_radar_map("Filter: description ~ CPU\n", alias="Moved"), etag="star"
    )


def test_a_blank_radar_filter_is_stored_as_none(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_radar_map("  \n"))

    view = clients.Maps.get("map1").json["extensions"]["config"]["view"]
    assert view.get("object_filter") is None


def test_an_object_id_the_daemon_generates_is_refused(clients: ClientRegistry) -> None:
    map_spec = _map("map1", objects=[_host_object("auto:web-1")])

    clients.Maps.create(config=map_spec, expect_ok=False).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_an_object_id_used_twice_is_refused(clients: ClientRegistry) -> None:
    map_spec = _map("map1", objects=[_host_object("h1"), _host_object("h1")])

    resp = clients.Maps.create(config=map_spec, expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "h1" in resp.json["detail"]


def _gridded_map(object_types: str, object_filter: str) -> dict[str, object]:
    grid = _host_object(
        "g",
        obj_type="grid",
        binding={"object_types": object_types, "object_filter": object_filter},
        grid={"per_row": 30, "offset_x": 30, "offset_y": 30, "sort": "name", "order": "asc"},
    )
    return _map("map1", objects=[grid])


def test_a_grid_filters_on_the_columns_of_its_table(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_gridded_map("service", "Filter: description ~ CPU\n"))


def test_a_grid_filter_livestatus_would_refuse_is_refused(clients: ClientRegistry) -> None:
    clients.Maps.create(
        config=_gridded_map("host", "Filter: name <> web\n"), expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_a_grid_filter_past_its_length_is_refused(clients: ClientRegistry) -> None:
    long_filter = "Filter: name ~ web\n" * 4000
    clients.Maps.create(
        config=_gridded_map("host", long_filter), expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_a_grid_of_services_that_counts_services_is_refused(clients: ClientRegistry) -> None:
    grid = _host_object(
        "g", obj_type="grid", binding={"object_types": "service", "recognize_services": True}
    )

    clients.Maps.create(config=_map("map1", objects=[grid]), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def test_a_grid_of_services_that_leaves_out_members_is_refused(clients: ClientRegistry) -> None:
    grid = _host_object(
        "g",
        obj_type="grid",
        binding={"object_types": "service"},
        filter={"exclude_members": "^Check_MK"},
    )

    clients.Maps.create(config=_map("map1", objects=[grid]), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def test_only_a_host_or_a_service_is_pinned_out_of_a_grid(clients: ClientRegistry) -> None:
    group = _host_object(
        "hg", obj_type="hostgroup", binding={"group_name": "linux", "grid_id": "grid_1"}
    )

    clients.Maps.create(config=_map("map1", objects=[group]), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def test_an_object_pinned_out_of_a_grid_the_map_lacks_is_refused(
    clients: ClientRegistry,
) -> None:
    host = _host_object("h1", binding={"host_name": "web", "grid_id": "grid_1"})

    resp = clients.Maps.create(config=_map("map1", objects=[host]), expect_ok=False)

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "grid_1" in resp.json["detail"]


def test_an_object_pinned_out_of_a_grid_of_the_map_is_stored(clients: ClientRegistry) -> None:
    grid = _host_object("grid_1", obj_type="grid", binding={"object_types": "host"})
    host = _host_object("h1", binding={"host_name": "web", "grid_id": "grid_1"})

    clients.Maps.create(config=_map("map1", objects=[grid, host]))


@pytest.mark.parametrize(
    "obj, counts",
    [
        pytest.param(_host_object("o", binding={"host_name": "web"}), True, id="host"),
        pytest.param(
            _host_object("o", obj_type="hostgroup", binding={"group_name": "linux"}),
            True,
            id="host group",
        ),
        pytest.param(
            _host_object("o", obj_type="grid", binding={"object_types": "host"}),
            True,
            id="grid of hosts",
        ),
        pytest.param(
            _host_object("o", obj_type="grid", binding={"object_types": "service"}),
            False,
            id="grid of services",
        ),
        pytest.param(
            _host_object("o", obj_type="service", binding={"host_name": "web"}),
            False,
            id="service",
        ),
    ],
)
def test_an_object_left_open_counts_the_services_of_its_hosts_as_in_nagvis(
    clients: ClientRegistry, obj: dict[str, object], counts: bool
) -> None:
    clients.Maps.create(config=_map("map1", objects=[obj]))

    binding = clients.Maps.get("map1").json["extensions"]["config"]["objects"][0]["binding"]

    assert binding.get("recognize_services", False) is counts


def test_a_save_that_leaves_it_open_counts_as_a_new_map_does(clients: ClientRegistry) -> None:
    told = _host_object("o", binding={"host_name": "web", "recognize_services": False})
    clients.Maps.create(config=_map("map1", objects=[told]))

    clients.Maps.edit(
        "map1", config=_map("map1", objects=[_host_object("o", binding={"host_name": "web"})])
    )

    binding = clients.Maps.get("map1").json["extensions"]["config"]["objects"][0]["binding"]
    assert binding["recognize_services"] is True


def test_an_object_told_not_to_count_services_keeps_that(clients: ClientRegistry) -> None:
    host = _host_object("o", binding={"host_name": "web", "recognize_services": False})
    clients.Maps.create(config=_map("map1", objects=[host]))

    binding = clients.Maps.get("map1").json["extensions"]["config"]["objects"][0]["binding"]

    assert binding["recognize_services"] is False


def test_a_map_with_more_grids_than_it_takes_is_refused(clients: ClientRegistry) -> None:
    grids = [
        _host_object(f"g{i}", obj_type="grid", binding={"object_types": "host"})
        for i in range(GRID_MAX_PER_MAP + 1)
    ]

    clients.Maps.create(config=_map("map1", objects=grids), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def test_a_map_with_a_grid_is_listed_as_one(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_gridded_map("host", "Filter: name ~ web\n"))

    listed = clients.Maps.get_all().json["value"]

    assert {m["id"]: m["extensions"]["summary"]["has_grid"] for m in listed}["map1"]


def test_a_map_with_more_objects_than_the_daemon_takes_is_refused(
    clients: ClientRegistry,
) -> None:
    objects = [_host_object(f"o{i}") for i in range(MAP_OBJECTS_MAX + 1)]

    clients.Maps.create(config=_map("map1", objects=objects), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def test_a_map_past_the_size_a_stored_one_takes_is_refused(clients: ClientRegistry) -> None:
    clients.Maps.create(
        config=_map("map1", alias="A" * MAP_CONFIG_MAX_BYTES), expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_a_save_past_the_size_a_stored_map_takes_is_refused(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_STATIC_MAP)

    _edit(
        clients, {**_STATIC_MAP, "alias": "A" * MAP_CONFIG_MAX_BYTES}, "*", expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_the_size_limit_counts_a_character_outside_ascii_as_escaped(
    clients: ClientRegistry,
) -> None:
    # The signed config holds a character outside ASCII in six bytes.
    clients.Maps.create(
        config=_map("map1", alias="\u00fc" * (MAP_CONFIG_MAX_BYTES // 6 + 1)), expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_a_map_with_text_that_is_not_utf8_is_refused(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_map("map1", alias="\ud800"), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def test_a_save_with_text_that_is_not_utf8_is_refused(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_STATIC_MAP)

    _edit(clients, {**_STATIC_MAP, "alias": "\ud800"}, "*", expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def _bundles(*hosts: list[str]) -> dict[str, object]:
    return _map(
        "map1",
        objects=[
            _host_object(f"b{i}", obj_type="dyngroup", bundle={"kind": "static", "hosts": members})
            for i, members in enumerate(hosts)
        ],
    )


def test_a_bundle_host_that_is_no_host_name_is_refused(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_bundles(["web 01"]), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def test_a_map_takes_a_limited_number_of_bundle_hosts_in_all(clients: ClientRegistry) -> None:
    full = [f"h{i}" for i in range(BUNDLE_HOSTS_MAX)]
    bundles = MAP_BUNDLE_HOSTS_MAX // BUNDLE_HOSTS_MAX + 1
    clients.Maps.create(config=_bundles(*[full] * bundles), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def test_a_bundle_takes_no_filter(clients: ClientRegistry) -> None:
    bundle = _host_object(
        "b",
        obj_type="dyngroup",
        bundle={"kind": "static", "hosts": ["web01"]},
        binding={"object_types": "host", "object_filter": "Filter: name = web01\n"},
    )
    clients.Maps.create(config=_map("map1", objects=[bundle]), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


def test_object_rejects_null_for_non_nullable_line_fields(clients: ClientRegistry) -> None:
    # ``line_perfdata_label``/``line_weather_color`` are non-nullable in the daemon
    # map schema; the REST mirror must not advertise them as nullable (an explicit
    # ``null`` would be stored and then rejected by the daemon on register).
    map_spec = _map(
        "map1",
        objects=[_host_object("o1", obj_type="line", line={"perfdata_label": None})],
    )
    clients.Maps.create(config=map_spec, expect_ok=False).assert_status_code(HTTPStatus.BAD_REQUEST)


def _geo_map(**view: object) -> dict[str, object]:
    return _map("map1", view={"type": "geo", "lat": 51.0, "lng": 10.0, "zoom": 5, **view})


def test_geo_view_accepts_its_bounds(clients: ClientRegistry) -> None:
    clients.Maps.create(config=_geo_map(lat=-90.0, lng=180.0, zoom=18))

    stored = clients.Maps.get("map1").json["extensions"]["config"]["view"]
    assert (stored["lat"], stored["lng"], stored["zoom"]) == (-90.0, 180.0, 18)


@pytest.mark.parametrize(
    "view",
    [
        pytest.param({"lat": 999.0}, id="lat"),
        pytest.param({"lng": -500.0}, id="lng"),
        pytest.param({"zoom": 25}, id="zoom"),
    ],
)
def test_geo_view_rejects_a_view_it_cannot_open_on(
    clients: ClientRegistry, view: dict[str, object]
) -> None:
    clients.Maps.create(config=_geo_map(**view), expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


# Pagetype permission model (own / foreign-in-place / built-in override) across
# the CRUD endpoints, exercised with distinct built-in roles:
#   * admin -> edit/delete own *and* foreign maps
#   * user  -> edit/delete own only (no edit_foreign_map / delete_foreign_map)
#   * guest -> view only (no edit_map)
# The default ``clients`` are authenticated as ``with_automation_user`` (admin); the
# helper below runs a block as another user and restores the admin afterwards.


@contextmanager
def _acting_as(
    clients: ClientRegistry,
    user: tuple[UserId, str],
    admin: tuple[UserId, str],
) -> Iterator[None]:
    clients.Maps.set_credentials(str(user[0]), user[1])
    try:
        yield
    finally:
        clients.Maps.set_credentials(str(admin[0]), admin[1])


@pytest.fixture(name="map_owned_by_user")
def fixture_map_owned_by_user(
    clients: ClientRegistry,
    with_automation_user: tuple[UserId, str],
    with_automation_user_not_admin: tuple[UserId, str],
) -> str:
    """A published map owned by a non-admin user — foreign from the admin's POV."""
    with _acting_as(clients, with_automation_user_not_admin, with_automation_user):
        clients.Maps.create(
            config=_map("umap"), visibility={"publish": "all", "hide_in_monitor_menu": False}
        )
    return "umap"


@pytest.fixture(name="admin_shared_map")
def fixture_admin_shared_map(clients: ClientRegistry) -> str:
    """A published map owned by the admin — foreign from a normal user's POV."""
    clients.Maps.create(
        config=_map("shared"), visibility={"publish": "all", "hide_in_monitor_menu": False}
    )
    return "shared"


def test_show_foreign_map_declares_delete_foreign_permission(
    clients: ClientRegistry,
    map_owned_by_user: str,
    with_automation_user_not_admin: tuple[UserId, str],
) -> None:
    # Serializing a foreign, non-built-in map runs ``MapPage.may_delete``, which
    # checks ``general.delete_foreign_map``. That permission must be declared on the
    # endpoint or the framework's permission tracker raises the moment a non-owner is
    # involved. The admin holds it, so ``can_delete`` is True.
    shown = clients.Maps.get(map_owned_by_user)
    assert shown.json["extensions"]["owner"] == str(with_automation_user_not_admin[0])
    assert shown.json["extensions"]["is_builtin"] is False
    assert shown.json["extensions"]["can_edit"] is True
    assert shown.json["extensions"]["can_delete"] is True


def test_list_includes_foreign_map(clients: ClientRegistry, map_owned_by_user: str) -> None:
    # Listing serializes every visible map, foreign ones included — same
    # ``may_delete`` permission check as show, across the whole collection.
    listed = clients.Maps.get_all()
    assert any(entry["id"] == map_owned_by_user for entry in listed.json["value"])


def test_admin_edits_foreign_map_in_place(
    clients: ClientRegistry,
    map_owned_by_user: str,
    with_automation_user_not_admin: tuple[UserId, str],
) -> None:
    # Editing a foreign map writes it back under its original owner (no fork to the
    # editor) — the same in-place behavior the GUI save uses.
    updated = clients.Maps.edit(map_owned_by_user, config=_map("umap", alias="Edited"), etag="star")
    assert updated.json["extensions"]["config"]["alias"] == "Edited"
    assert updated.json["extensions"]["owner"] == str(with_automation_user_not_admin[0])


def test_admin_deletes_foreign_map(clients: ClientRegistry, map_owned_by_user: str) -> None:
    clients.Maps.delete(map_owned_by_user, etag="star")
    clients.Maps.get(map_owned_by_user, expect_ok=False).assert_status_code(HTTPStatus.NOT_FOUND)


def test_normal_user_may_view_but_not_edit_or_delete_foreign_map(
    clients: ClientRegistry,
    admin_shared_map: str,
    with_automation_user: tuple[UserId, str],
    with_automation_user_not_admin: tuple[UserId, str],
) -> None:
    with _acting_as(clients, with_automation_user_not_admin, with_automation_user):
        shown = clients.Maps.get(admin_shared_map)
        # A published map is visible, but a normal user owns neither the edit-foreign
        # nor the delete-foreign permission.
        assert shown.json["extensions"]["can_edit"] is False
        assert shown.json["extensions"]["can_delete"] is False
        clients.Maps.edit(
            admin_shared_map, config=_map("shared", alias="X"), etag="star", expect_ok=False
        ).assert_status_code(HTTPStatus.FORBIDDEN)
        clients.Maps.delete(admin_shared_map, etag="star", expect_ok=False).assert_status_code(
            HTTPStatus.FORBIDDEN
        )


def test_signed_map_carries_the_signed_bytes_without_the_parsed_copy(
    clients: ClientRegistry,
) -> None:
    clients.Maps.create(config=_STATIC_MAP)
    shown = clients.Maps.get("map1").json["extensions"]

    signed = clients.Maps.get_signed_map("map1").json

    assert "config" not in signed
    assert {key: signed[key] for key in ("config_b64", "sig", "owner", "visibility")} == {
        key: shown[key] for key in ("config_b64", "sig", "owner", "visibility")
    }
    assert signed["can_edit"] is True


def test_signed_map_grants_a_viewer_no_rights_on_a_foreign_map(
    clients: ClientRegistry,
    admin_shared_map: str,
    with_automation_user: tuple[UserId, str],
    with_automation_user_not_admin: tuple[UserId, str],
) -> None:
    with _acting_as(clients, with_automation_user_not_admin, with_automation_user):
        signed = clients.Maps.get_signed_map(admin_shared_map).json

    assert signed["can_edit"] is False
    assert signed["can_delete"] is False


def test_signed_map_of_a_map_hidden_from_the_user_is_not_found(
    clients: ClientRegistry,
    with_automation_user: tuple[UserId, str],
    with_automation_user_not_admin: tuple[UserId, str],
) -> None:
    clients.Maps.create(config=_STATIC_MAP)

    with _acting_as(clients, with_automation_user_not_admin, with_automation_user):
        resp = clients.Maps.get_signed_map("map1", expect_ok=False)

    resp.assert_status_code(HTTPStatus.NOT_FOUND)


def test_signed_map_with_unrepresentable_stored_spec_returns_clean_409(
    clients: ClientRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    clients.Maps.create(config=_STATIC_MAP)

    def _raise_validation_error(_spec: object) -> object:
        return utils._MAP_ADAPTER.validate_python({"name": "broken"})  # noqa: SLF001

    monkeypatch.setattr(signed_maps, "map_from_spec", _raise_validation_error)
    clients.Maps.get_signed_map("map1", expect_ok=False).assert_status_code(HTTPStatus.CONFLICT)


def test_guest_may_not_create_map(
    clients: ClientRegistry,
    with_automation_user: tuple[UserId, str],
    with_automation_user_guest: tuple[UserId, str],
) -> None:
    # ``maps.use`` grants viewing; creating still needs the pagetype edit grant
    # (``general.edit_map``), which the guest role lacks.
    with _acting_as(clients, with_automation_user_guest, with_automation_user):
        clients.Maps.create(config=_map("g1"), expect_ok=False).assert_status_code(
            HTTPStatus.FORBIDDEN
        )


def test_authoring_settings_are_served_to_the_spa(clients: ClientRegistry) -> None:
    # The editor's defaults are GUI-owned globals; the SPA fetches them here
    # rather than receiving them as page props, so this endpoint is on its boot
    # path and its absence would leave the editor without defaults.
    read = clients.Maps.get_authoring_settings().json
    settings = read["settings"]
    # Spot-check across the two FormSpec globals this flattens: object appearance
    # from one, new-map defaults from the other.
    assert settings["icon_size"] == 30
    assert settings["label_show"] is True
    assert settings["default_map_type"] == "static"
    assert settings["default_render_mode"] == "default"
    # Site-aware: resolved from the local site's seeded connection, not a constant.
    assert settings["default_backend_id"].startswith("cmk_")
    # The geo maps' tile source rides along: the SPA draws no tiles of its own
    # choosing, and the page policy allows exactly what is named here.
    assert read["tiles"]["default_url"] == "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    assert "https://tile.openstreetmap.org/" in read["tiles"]["allowed_sources"]
