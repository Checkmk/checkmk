#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import logging
import os
import sqlite3
import struct
import zlib
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from cmk.ccc import store
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.user import UserId
from cmk.gui.config import Config
from cmk.gui.logged_in import save_user_file
from cmk.gui.userdb import UserRolesConfigFile
from cmk.gui.watolib.groups_io import load_group_information, save_group_information
from cmk.maps.gui.pagetype import MapPage
from cmk.maps.gui.store import get_own_map, user_maps_path
from cmk.maps.migration.nagvis_maps import migrate_nagvis_maps
from cmk.maps.shared.map_payload import IMAGE_SIZE_MAX
from cmk.utils import paths
from tests.testlib.unit.gui.users import create_and_destroy_user

_LOGGER = logging.getLogger("test-nagvis-maps-migration")

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    pixels = zlib.compress(b"\x00" * (width + 1) * height)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", pixels)
        + chunk(b"IEND", b"")
    )


def _record_path() -> Path:
    return paths.omd_root / "var" / "maps" / "nagvis_maps_migration.mk"


_NOT_ROOT = pytest.mark.skipif(os.getuid() == 0, reason="root reads and writes through file modes")


@pytest.fixture(name="admin")
def fixture_admin(with_admin: tuple[UserId, str]) -> UserId:
    return with_admin[0]


def _migrate() -> None:
    # As every site sets it up; ``nagvis.ini.php``, read after it, may override it.
    _write_nagvis_file(
        "conf.d/authorisation.ini.php",
        '[global]\nauthorisationmodule="CoreAuthorisationModMultisite"\n',
    )
    migrate_nagvis_maps(_LOGGER)


def _write_nagvis_file(relative: str, text: str) -> Path:
    path = paths.omd_root / "etc" / "nagvis" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _write_map(name: str, *blocks: str) -> Path:
    return _write_nagvis_file(f"maps/{name}.cfg", "\n".join(blocks))


_HOST = "define host {\nhost_name=web01\nx=10\ny=20\n}"


def _write_nagvis_image(kind: str, name: str, contents: bytes = _PNG) -> None:
    path = paths.omd_root / "local/share/nagvis/htdocs/userfiles/images" / kind / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)


def _migrated(admin: UserId, name: str, *blocks: str) -> MapPage:
    _write_map(name, *blocks)
    _migrate()
    page = get_own_map(admin, name)
    assert page is not None
    return page


@contextmanager
def _maps_unwritable(admin: UserId) -> Iterator[None]:
    profile = paths.profile_dir / admin
    profile.chmod(0o500)
    try:
        yield
    finally:
        profile.chmod(0o770)


def _objects(page: MapPage) -> list[dict[str, object]]:
    objects = page.config.map_spec["objects"]
    assert isinstance(objects, list)
    for obj in objects:
        assert isinstance(obj, dict)
    return objects


def _outcomes() -> Mapping[str, str]:
    record: Mapping[str, Mapping[str, str]] = store.load_object_from_file(
        _record_path(), default={}, debug=True
    )
    return record.get("maps", {})


def _role_permissions(role_id: str) -> Mapping[str, bool]:
    return UserRolesConfigFile().load_for_reading()[role_id]["permissions"]


def _set_role_permissions(role_id: str, permissions: Mapping[str, bool]) -> None:
    roles_file = UserRolesConfigFile()
    roles = roles_file.load_for_modification()
    roles[role_id]["permissions"].update(permissions)
    roles_file.save(roles, pprint_value=False)


@pytest.fixture(name="ops_group")
def fixture_ops_group() -> Iterator[None]:
    """A contact group whose members NagVis shows the map ``listed``."""
    groups = load_group_information()
    groups["contact"]["ops"] = {"alias": "Ops", "nagvis_maps": ["listed"]}
    save_group_information(groups, pprint_value=False)
    yield
    del groups["contact"]["ops"]
    save_group_information(groups, pprint_value=False)


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]


# --- what a map becomes -----------------------------------------------------


def test_a_nagvis_map_becomes_a_map_of_the_admin_with_its_objects(admin: UserId) -> None:
    page = _migrated(admin, "office", "define global {\nalias=Office\n}", _HOST)

    assert page.config.map_spec["alias"] == "Office"
    assert [obj["host_name"] for obj in _objects(page)] == ["web01"]


def test_the_background_is_copied_into_maps(admin: UserId) -> None:
    _write_nagvis_image("maps", "office.png")

    page = _migrated(admin, "office", "define global {\nmap_image=office.png\n}")

    stored = page.config.map_spec["background_image"]
    assert isinstance(stored, str)
    assert (paths.omd_root / "var" / "maps" / "backgrounds" / stored).read_bytes() == _PNG


def test_a_shape_is_copied_into_the_image_library(admin: UserId) -> None:
    _write_nagvis_image("shapes", "cloud.png")

    page = _migrated(admin, "office", "define shape {\nicon=cloud.png\nx=1\ny=1\n}")

    (shape,) = _objects(page)
    assert isinstance(stored := shape["image_src"], str)
    assert (paths.omd_root / "var" / "maps" / "images" / stored).read_bytes() == _PNG


def test_a_shape_keeps_the_size_nagvis_shows_it_at(admin: UserId) -> None:
    _write_nagvis_image("shapes", "cloud.png", _png(200, 83))

    page = _migrated(admin, "office", "define shape {\nicon=cloud.png\nx=1\ny=1\n}")

    (shape,) = _objects(page)
    assert shape["display"] == {"mode": "icon", "image_size": 200}


def test_a_shape_larger_than_maps_shows_one_keeps_the_largest_size(admin: UserId) -> None:
    _write_nagvis_image("shapes", "plan.png", _png(IMAGE_SIZE_MAX + 1, 83))

    page = _migrated(admin, "office", "define shape {\nicon=plan.png\nx=1\ny=1\n}")

    (shape,) = _objects(page)
    assert shape["display"] == {"mode": "icon", "image_size": IMAGE_SIZE_MAX}


def test_a_missing_shape_is_named(admin: UserId, caplog: pytest.LogCaptureFixture) -> None:
    _migrated(admin, "office", "define shape {\nicon=gone.png\nx=1\ny=1\n}")

    assert any("gone.png" in warning for warning in _warnings(caplog))


@_NOT_ROOT
def test_a_shape_is_removed_when_its_map_cannot_be_stored(admin: UserId) -> None:
    _write_nagvis_image("shapes", "cloud.png")
    _write_map("office", "define shape {\nicon=cloud.png\nx=1\ny=1\n}")
    # An existing store file: the store lock opens it, only writing it fails.
    save_user_file("user_maps", {}, admin)
    with _maps_unwritable(admin), pytest.raises(MKGeneralException):
        _migrate()

    assert not (paths.omd_root / "var" / "maps" / "images" / "cloud.png").exists()


@_NOT_ROOT
def test_a_shape_in_the_library_before_stays_when_its_map_cannot_be_stored(
    admin: UserId,
) -> None:
    library_image = paths.omd_root / "var" / "maps" / "images" / "cloud.png"
    library_image.parent.mkdir(parents=True, exist_ok=True)
    library_image.write_bytes(_PNG)
    _write_nagvis_image("shapes", "cloud.png")
    _write_map("office", "define shape {\nicon=cloud.png\nx=1\ny=1\n}")
    save_user_file("user_maps", {}, admin)
    with _maps_unwritable(admin), pytest.raises(MKGeneralException):
        _migrate()

    assert library_image.read_bytes() == _PNG


def test_a_gif_shape_is_named_for_conversion(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    _write_nagvis_image("shapes", "router.gif", b"GIF89a" + b"\x00" * 16)

    _migrated(admin, "office", "define shape {\nicon=router.gif\nx=1\ny=1\n}")

    assert any("router.gif" in w and "Convert them to PNG" in w for w in _warnings(caplog))


def _write_worldmap_objects(*objects: Mapping[str, str]) -> None:
    with closing(sqlite3.connect(_write_nagvis_file("worldmap.db", ""))) as db:
        db.execute("CREATE TABLE objects (object_id VARCHAR(20), object TEXT)")
        db.executemany(
            "INSERT INTO objects VALUES (?, ?)",
            [(obj["object_id"], json.dumps(obj)) for obj in objects],
        )
        db.commit()


def test_a_worldmap_is_stored_with_its_objects_at_their_positions(admin: UserId) -> None:
    _write_worldmap_objects(
        {"object_id": "a1b2c3", "type": "host", "host_name": "web01", "x": "48.1", "y": "11.5"},
        {"object_id": "d4e5f6", "type": "line", "x": "a1b2c3%+0,50.9", "y": "a1b2c3%+0,6.9"},
    )

    page = _migrated(admin, "world", "define global {\nsources=worldmap\n}")

    host, line = _objects(page)
    assert (host["host_name"], host["lat"], host["lng"]) == ("web01", 48.1, 11.5)
    assert (line["start_ref"], line["lat2"], line["lng2"]) == (host["id"], 50.9, 6.9)


def test_a_geomap_entry_without_valid_coordinates_is_named_in_the_output(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    _write_nagvis_file("geomap/offices.csv", "ber-srv1;Berlin;52.52;13.405\nlost;Lost;;\n")

    page = _migrated(admin, "offices", "define global {\nsources=geomap\nsource_file=offices\n}")

    assert [obj["host_name"] for obj in _objects(page)] == ["ber-srv1"]
    assert any("geomap/offices.csv" in w and "lost" in w for w in _warnings(caplog))


def test_what_maps_does_not_carry_over_is_named_with_its_map(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    _migrated(
        admin,
        "office",
        "define host {\nhost_name=web01\nview_type=gadget\ngadget_url=my_gadget.php\n}",
    )

    assert any(
        warning.startswith("NagVis map 'office': 1 custom gadget is shown as an icon.")
        for warning in _warnings(caplog)
    )


def test_a_dynamic_map_becomes_a_grid_keeping_the_members_moved_off_it(
    admin: UserId,
) -> None:
    # NagVis names a member sha1("<backend>~~<host>")[:6]; abcdef names none.
    page = _migrated(
        admin,
        "dynamic",
        "define global {\nsources=dynmap\nbackend_id=s1\ndynmap_object_types=host\n"
        "dynmap_object_filter=Filter: name ~ ^web\n}",
        "define host {\nobject_id=1c59e1\nhost_name=web01\nx=400\ny=100\n}",
        "define host {\nobject_id=405571\nhost_name=web02\nx=50\ny=730\n}",
        "define host {\nobject_id=abcdef\nhost_name=db01\nx=10\ny=10\n}",
    )

    grid, pinned = _objects(page)
    assert (grid["type"], grid["object_filter"]) == ("grid", "Filter: name ~ ^web\n")
    assert (pinned["host_name"], pinned["grid_id"]) == ("web01", grid["id"])


def test_a_dynamic_map_naming_no_backend_drops_what_the_default_backends_name_none(
    admin: UserId,
) -> None:
    _write_nagvis_file("conf.d/omd.ini.php", '[defaults]\nbackend="s0,s1"\n')

    page = _migrated(
        admin,
        "dynamic",
        "define global {\nsources=dynmap\ndynmap_object_types=host\n}",
        "define host {\nobject_id=1c59e1\nhost_name=web01\nx=400\ny=100\n}",
        "define host {\nobject_id=abcdef\nhost_name=db01\nx=10\ny=10\n}",
    )

    assert [obj.get("host_name") for obj in _objects(page)] == [None, "web01"]


# --- runs -------------------------------------------------------------------


def test_a_migrated_map_is_not_overwritten_later(admin: UserId) -> None:
    _migrated(admin, "office", "define global {\nalias=First\n}")
    _write_map("office", "define global {\nalias=Second\n}")

    _migrate()

    page = get_own_map(admin, "office")
    assert page is not None
    assert page.config.map_spec["alias"] == "First"


def test_a_map_named_like_one_of_the_admin_gets_the_fallback_name(admin: UserId) -> None:
    _write_map("office", "define global {\nalias=First\n}")
    _migrate()
    store.save_object_to_file(_record_path(), {})
    _write_map("office", "define global {\nalias=Second\n}")

    _migrate()

    page = get_own_map(admin, "office_legacy")
    assert page is not None
    assert page.config.map_spec["alias"] == "Second"


def test_a_map_named_other_gets_the_fallback_name(admin: UserId) -> None:
    _write_map("other", _HOST)

    _migrate()

    assert get_own_map(admin, "other") is None
    assert get_own_map(admin, "other_legacy") is not None


def test_a_map_whose_fallback_name_is_taken_too_gets_the_next_one(admin: UserId) -> None:
    _write_map("office", _HOST)
    _write_map("office_legacy", _HOST)
    _migrate()
    store.save_object_to_file(_record_path(), {})

    _migrate()

    assert get_own_map(admin, "office_legacy2") is not None


def test_a_map_name_maps_does_not_take_is_cleaned(admin: UserId) -> None:
    _write_map("core.switches", _HOST)

    _migrate()

    assert get_own_map(admin, "core_switches") is not None
    assert _outcomes() == {"core.switches": "migrated"}


def test_a_cleaned_name_that_is_taken_names_each_step(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    save_user_file("user_maps", {"core_switches": {"title": "Own"}}, admin)
    _write_map("core.switches", _HOST)

    _migrate()

    assert get_own_map(admin, "core_switches_legacy") is not None
    warnings = _warnings(caplog)
    assert any("Its name becomes 'core_switches'" in warning for warning in warnings)
    assert any("migrated as 'core_switches_legacy'" in warning for warning in warnings)


def test_a_link_follows_its_map_to_the_fallback_name(admin: UserId) -> None:
    save_user_file("user_maps", {"office": {"title": "Own"}}, admin)
    _write_map("office", _HOST)

    page = _migrated(admin, "overview", "define map {\nmap_name=office\nx=10\ny=20\n}")

    assert [obj["map_name"] for obj in _objects(page)] == ["office_legacy"]


def test_a_link_follows_its_map_to_the_cleaned_name(admin: UserId) -> None:
    _write_map("core.switches", _HOST)

    page = _migrated(admin, "overview", "define map {\nmap_name=core.switches\nx=10\ny=20\n}")

    assert [obj["map_name"] for obj in _objects(page)] == ["core_switches"]


def test_a_link_follows_its_map_to_the_name_an_earlier_run_gave_it(admin: UserId) -> None:
    save_user_file("user_maps", {"office": {"title": "Own"}}, admin)
    _write_map("office", _HOST)
    _migrate()

    page = _migrated(admin, "overview", "define map {\nmap_name=office\nx=10\ny=20\n}")

    assert [obj["map_name"] for obj in _objects(page)] == ["office_legacy"]


def test_a_forced_run_of_a_single_map_keeps_its_link_to_the_fallback_name(
    admin: UserId,
) -> None:
    save_user_file("user_maps", {"office": {"title": "Own"}}, admin)
    _write_map("office", _HOST)
    _write_map("overview", "define map {\nmap_name=office\nx=10\ny=20\n}")
    _migrate()

    migrate_nagvis_maps(_LOGGER, only=["overview"], force=True)

    own = store.load_object_from_file(user_maps_path(admin), default={}, debug=True)
    assert [obj["map_name"] for obj in own["overview"]["map_spec"]["objects"]] == ["office_legacy"]


def test_a_long_name_is_shortened_for_its_fallback(admin: UserId) -> None:
    name = "a" * 100
    save_user_file("user_maps", {name: {"title": "Own"}}, admin)
    _write_map(name, _HOST)

    _migrate()

    assert _outcomes() == {name: "migrated"}
    assert get_own_map(admin, "a" * 93 + "_legacy") is not None


@_NOT_ROOT
@pytest.mark.usefixtures("with_admin")
def test_an_unreadable_map_is_left_for_a_later_run() -> None:
    locked = _write_map("locked", _HOST)
    locked.chmod(0o000)
    try:
        _write_map("office", _HOST)
        _migrate()
    finally:
        locked.chmod(0o600)

    assert _outcomes() == {"office": "migrated"}


def test_a_map_stored_by_a_stopped_run_is_recorded_as_migrated(admin: UserId) -> None:
    _migrated(admin, "office", _HOST)
    store.save_object_to_file(_record_path(), {"maps": {}, "pending": {"office": "office"}})

    _migrate()

    assert _outcomes() == {"office": "migrated"}
    assert get_own_map(admin, "office_legacy") is None


def test_a_map_a_stopped_run_did_not_store_is_migrated_again(admin: UserId) -> None:
    store.save_object_to_file(_record_path(), {"maps": {}, "pending": {"office": "office"}})

    _migrated(admin, "office", _HOST)

    assert _outcomes() == {"office": "migrated"}


# --- running it again ------------------------------------------------------


def test_a_forced_run_replaces_the_earlier_migration(admin: UserId) -> None:
    _write_map("office", "define global {\nalias=First\n}")
    _migrate()
    _write_map("office", "define global {\nalias=Second\n}")

    assert migrate_nagvis_maps(_LOGGER, force=True).complete

    page = get_own_map(admin, "office")
    assert page is not None
    assert page.config.map_spec["alias"] == "Second"
    assert get_own_map(admin, "office_legacy") is None


def test_a_forced_run_never_replaces_a_map_created_otherwise(admin: UserId) -> None:
    save_user_file("user_maps", {"office": {"title": "Own"}}, admin)
    _write_map("office", "define global {\nalias=First\n}")
    _migrate()
    _write_map("office", "define global {\nalias=Second\n}")

    migrate_nagvis_maps(_LOGGER, force=True)

    assert store.load_object_from_file(user_maps_path(admin), default={}, debug=True)["office"] == {
        "title": "Own"
    }
    legacy = get_own_map(admin, "office_legacy")
    assert legacy is not None
    assert legacy.config.map_spec["alias"] == "Second"


def test_a_forced_run_replaces_the_earlier_migration_changed_in_maps(admin: UserId) -> None:
    _migrated(admin, "office", "define global {\nalias=First\n}")
    own = store.load_object_from_file(user_maps_path(admin), default={}, debug=True)
    own["office"]["title"] = "Edited in Maps"
    save_user_file("user_maps", own, admin)
    _write_map("office", "define global {\nalias=Second\n}")

    migrate_nagvis_maps(_LOGGER, force=True)

    own = store.load_object_from_file(user_maps_path(admin), default={}, debug=True)
    assert own["office"]["map_spec"]["alias"] == "Second"
    assert "office_legacy" not in own


def test_a_forced_run_of_a_map_stored_for_another_admin_gets_a_free_name(
    admin: UserId,
) -> None:
    _write_map("office", _HOST)
    save_user_file("user_maps", {"office": {}, "office_legacy": {}}, admin)
    store.save_object_to_file(
        _record_path(),
        {"maps": {"office": "migrated"}, "migrated_as": {"office": ("bob", "office")}},
    )

    migrate_nagvis_maps(_LOGGER, force=True)

    assert get_own_map(admin, "office_legacy2") is not None
    assert _outcomes() == {"office": "migrated"}


@_NOT_ROOT
def test_a_forced_run_that_fails_keeps_the_earlier_background(admin: UserId) -> None:
    _write_nagvis_image("maps", "office.png")
    page = _migrated(admin, "office", "define global {\nmap_image=office.png\n}")
    background = (
        paths.omd_root / "var/maps/backgrounds" / str(page.config.map_spec["background_image"])
    )
    locked = _write_map("office", "")
    locked.chmod(0o000)
    try:
        result = migrate_nagvis_maps(_LOGGER, force=True)
    finally:
        locked.chmod(0o600)

    assert not result.complete
    assert background.read_bytes() == _PNG


@_NOT_ROOT
def test_a_forced_run_that_cannot_store_keeps_only_the_earlier_background(
    admin: UserId,
) -> None:
    _write_nagvis_image("maps", "office.png")
    page = _migrated(admin, "office", "define global {\nmap_image=office.png\n}")
    background = (
        paths.omd_root / "var/maps/backgrounds" / str(page.config.map_spec["background_image"])
    )
    with _maps_unwritable(admin), pytest.raises(MKGeneralException):
        migrate_nagvis_maps(_LOGGER, force=True)

    assert list(background.parent.iterdir()) == [background]


@_NOT_ROOT
def test_a_forced_run_after_one_that_could_not_store_replaces_the_earlier_migration(
    admin: UserId,
) -> None:
    _migrated(admin, "office", "define global {\nalias=First\n}")
    _write_map("office", "define global {\nalias=Second\n}")
    with _maps_unwritable(admin), pytest.raises(MKGeneralException):
        migrate_nagvis_maps(_LOGGER, force=True)

    migrate_nagvis_maps(_LOGGER, force=True)

    own = store.load_object_from_file(user_maps_path(admin), default={}, debug=True)
    assert own["office"]["map_spec"]["alias"] == "Second"
    assert "office_legacy" not in own


def test_a_forced_run_drops_a_background_the_map_no_longer_has(admin: UserId) -> None:
    _write_nagvis_image("maps", "office.png")
    page = _migrated(admin, "office", "define global {\nmap_image=office.png\n}")
    background = (
        paths.omd_root / "var/maps/backgrounds" / str(page.config.map_spec["background_image"])
    )
    _write_map("office", _HOST)

    migrate_nagvis_maps(_LOGGER, force=True)

    assert not background.exists()


def test_a_forced_run_keeps_only_the_new_background(admin: UserId) -> None:
    _write_nagvis_image("maps", "office.png")
    _migrated(admin, "office", "define global {\nmap_image=office.png\n}")

    migrate_nagvis_maps(_LOGGER, force=True)

    stored = store.load_object_from_file(user_maps_path(admin), default={}, debug=True)["office"]
    backgrounds = paths.omd_root / "var/maps/backgrounds"
    assert list(backgrounds.iterdir()) == [backgrounds / stored["map_spec"]["background_image"]]


@pytest.mark.usefixtures("with_admin")
def test_only_the_given_maps_are_migrated() -> None:
    _write_map("office", _HOST)
    _write_map("lab", _HOST)

    migrate_nagvis_maps(_LOGGER, only=["office"])

    assert _outcomes() == {"office": "migrated"}


def test_a_given_migrated_map_is_left_untouched(admin: UserId) -> None:
    _write_map("office", "define global {\nalias=First\n}")
    _migrate()
    _write_map("office", "define global {\nalias=Second\n}")

    assert migrate_nagvis_maps(_LOGGER, only=["office"]).complete

    page = get_own_map(admin, "office")
    assert page is not None
    assert page.config.map_spec["alias"] == "First"


@pytest.mark.usefixtures("with_admin")
def test_a_run_given_an_unknown_map_fails() -> None:
    _write_map("office", _HOST)

    assert not migrate_nagvis_maps(_LOGGER, only=["office", "gone"]).complete


# --- who sees it ------------------------------------------------------------


def test_a_map_no_contact_group_lists_is_published_to_all(admin: UserId) -> None:
    page = _migrated(admin, "office", _HOST)

    assert page.config.public is True


def test_a_role_seeing_maps_only_by_contact_group_does_not_see_an_unlisted_map(
    admin: UserId,
) -> None:
    _migrated(admin, "office", _HOST)

    # ``user`` has ``nagvis.Map_view`` only.
    assert _role_permissions("user")["map.office"] is False
    assert "map.office" not in _role_permissions("guest")


@pytest.mark.usefixtures("ops_group")
def test_a_map_a_contact_group_lists_is_published_to_that_group(admin: UserId) -> None:
    page = _migrated(admin, "listed", _HOST)

    assert page.config.public == ("contact_groups", ["ops"])
    assert "map.listed" not in _role_permissions("user")


@pytest.mark.usefixtures("ops_group")
def test_roles_seeing_every_map_outside_the_group_are_named(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    _migrated(admin, "listed", _HOST)

    assert any("admin, guest" in warning and "ops" in warning for warning in _warnings(caplog))


def test_maps_stay_private_without_the_checkmk_authorisation(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    _write_nagvis_file(
        "nagvis.ini.php", '[global]\nauthorisationmodule="CoreAuthorisationModSQLite"\n'
    )

    page = _migrated(admin, "office", _HOST)

    assert page.config.public is False
    assert "map.office" not in _role_permissions("user")
    assert any("visible only to" in warning for warning in _warnings(caplog))


def test_a_private_map_drops_a_stale_entry_of_its_name(admin: UserId) -> None:
    _set_role_permissions("guest", {"map.office": True})
    _write_nagvis_file(
        "nagvis.ini.php", '[global]\nauthorisationmodule="CoreAuthorisationModSQLite"\n'
    )

    _migrated(admin, "office", _HOST)

    assert "map.office" not in _role_permissions("guest")


def test_a_role_without_maps_access_is_named(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    _set_role_permissions("guest", {"maps.use": False})

    _migrated(admin, "office", _HOST)

    assert any(
        "guest" in warning and "Use Checkmk Maps" in warning for warning in _warnings(caplog)
    )


def test_roles_that_could_change_nagvis_maps_without_editing_foreign_maps_are_named(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    _set_role_permissions("guest", {"nagvis.Map_edit_*": True})

    _migrated(admin, "office", _HOST)

    (warning,) = [w for w in _warnings(caplog) if "could edit or delete NagVis maps" in w]
    assert warning.startswith("These roles could edit or delete NagVis maps")
    assert ": guest." in warning


def test_a_role_that_may_edit_foreign_maps_is_not_named_for_editing_nagvis_maps(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    _set_role_permissions("guest", {"nagvis.Map_edit_*": True, "general.edit_foreign_map": True})

    _migrated(admin, "office", _HOST)

    assert not any("could edit or delete NagVis maps" in w for w in _warnings(caplog))


def test_the_maps_of_another_admin_are_named(
    load_config: Config, caplog: pytest.LogCaptureFixture
) -> None:
    with create_and_destroy_user(username="bob", role="admin", config=load_config):
        _write_map("office", _HOST)
        _migrate()

        assert get_own_map(UserId("bob"), "office") is not None
    assert any("Deleting bob" in warning for warning in _warnings(caplog))


# --- rotation pools ---------------------------------------------------------


def test_a_map_takes_part_in_the_pools_that_list_it(admin: UserId) -> None:
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="Office:office,other"\n')

    page = _migrated(admin, "office", _HOST)

    assert page.config.map_spec["rotation_pools"] == ["wall"]


def test_a_map_rotates_at_the_interval_of_its_pool(admin: UserId) -> None:
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="office"\ninterval=15\n')

    page = _migrated(admin, "office", _HOST)

    assert page.config.map_spec["rotation_interval"] == 15


def test_a_pool_without_an_interval_rotates_at_the_refresh_time(admin: UserId) -> None:
    _write_nagvis_file(
        "nagvis.ini.php", '[global]\nrefreshtime=20\n[rotation_wall]\nmaps="office"\n'
    )

    page = _migrated(admin, "office", _HOST)

    assert page.config.map_spec["rotation_interval"] == 20


def test_a_pool_at_the_maps_default_interval_leaves_the_map_still_outside_it(
    admin: UserId,
) -> None:
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="office"\ninterval=60\n')

    page = _migrated(admin, "office", _HOST)

    assert page.config.map_spec["rotation_interval"] == 0


def test_differing_pool_intervals_take_the_shortest_and_are_named(
    admin: UserId, caplog: pytest.LogCaptureFixture
) -> None:
    _write_nagvis_file(
        "nagvis.ini.php",
        '[rotation_a]\nmaps="office"\ninterval=30\n[rotation_b]\nmaps="office"\ninterval=10\n',
    )

    page = _migrated(admin, "office", _HOST)

    assert page.config.map_spec["rotation_interval"] == 10
    assert any("10, 30 seconds" in warning for warning in _warnings(caplog))


def _sort_orders(admin: UserId, *names: str) -> dict[str, int]:
    # From the file: the request's maps stay as first read, and a run writes the file.
    own = store.load_object_from_file(user_maps_path(admin), default={}, debug=True)
    orders = {}
    for name in names:
        order = own[name]["map_spec"]["sort_order"]
        assert isinstance(order, int)
        orders[name] = order
    return orders


def test_the_maps_of_a_pool_are_ordered_as_nagvis_rotates_them(admin: UserId) -> None:
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="c,Alpha:a,b"\n')
    for name in ("a", "b", "c"):
        _write_map(name, _HOST)

    _migrate()

    orders = _sort_orders(admin, "a", "b", "c")
    assert sorted(orders, key=orders.__getitem__) == ["c", "a", "b"]


def test_a_map_in_two_pools_keeps_the_order_of_both(admin: UserId) -> None:
    _write_nagvis_file(
        "nagvis.ini.php", '[rotation_noc]\nmaps="c,b,a"\n[rotation_ops]\nmaps="d,a"\n'
    )
    for name in ("a", "b", "c", "d"):
        _write_map(name, _HOST)

    _migrate()

    orders = _sort_orders(admin, "a", "b", "c", "d")
    assert orders["c"] < orders["b"] < orders["a"]
    assert orders["d"] < orders["a"]


@pytest.mark.usefixtures("with_admin")
def test_a_pool_in_an_order_opposing_another_is_named(caplog: pytest.LogCaptureFixture) -> None:
    _write_nagvis_file("nagvis.ini.php", '[rotation_noc]\nmaps="a,b"\n[rotation_ops]\nmaps="b,a"\n')
    for name in ("a", "b"):
        _write_map(name, _HOST)

    _migrate()

    assert [warning for warning in _warnings(caplog) if "differs from" in warning] == [
        (
            "Maps rotates the NagVis rotation pool 'ops' in the order of the map list, "
            "which differs from its order in NagVis: a, b."
        )
    ]


@pytest.mark.usefixtures("with_admin")
def test_a_pool_spread_over_two_runs_is_named_with_the_order_maps_rotates_it_in(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="a,b"\n')
    for name in ("a", "b"):
        _write_map(name, _HOST)
    _migrate()
    caplog.clear()
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="c,a,b"\n')
    _write_map("c", _HOST)

    _migrate()

    assert [warning for warning in _warnings(caplog) if "differs from" in warning] == [
        (
            "Maps rotates the NagVis rotation pool 'wall' in the order of the map list, "
            "which differs from its order in NagVis: a, b, c."
        )
    ]


@pytest.mark.usefixtures("with_admin")
def test_a_pool_maps_does_not_take_is_not_named_for_its_order(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _write_nagvis_file(
        "nagvis.ini.php", '[rotation_noc]\nmaps="a,b"\n[rotation_bad.name]\nmaps="b,a"\n'
    )
    for name in ("a", "b"):
        _write_map(name, _HOST)

    _migrate()

    assert not [warning for warning in _warnings(caplog) if "differs from" in warning]


@pytest.mark.usefixtures("with_admin")
def test_a_pool_in_its_nagvis_order_is_not_named(caplog: pytest.LogCaptureFixture) -> None:
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="c,a,b"\n')
    for name in ("a", "b", "c"):
        _write_map(name, _HOST)

    _migrate()

    assert not [warning for warning in _warnings(caplog) if "differs from" in warning]


def test_pools_in_opposing_orders_leave_the_order_of_the_others(admin: UserId) -> None:
    _write_nagvis_file(
        "nagvis.ini.php",
        '[rotation_p1]\nmaps="a,b"\n[rotation_p2]\nmaps="b,a"\n[rotation_p3]\nmaps="c,a"\n',
    )
    for name in ("a", "b", "c"):
        _write_map(name, _HOST)

    _migrate()

    orders = _sort_orders(admin, "a", "b", "c")
    assert orders["a"] < orders["b"]
    assert orders["c"] < orders["a"]


def test_a_pool_whose_name_maps_does_not_take_orders_nothing(admin: UserId) -> None:
    _write_nagvis_file(
        "nagvis.ini.php", '[rotation_noc]\nmaps="a,b"\n[rotation_bad.name]\nmaps="b,a"\n'
    )
    for name in ("a", "b"):
        _write_map(name, _HOST)

    _migrate()

    orders = _sort_orders(admin, "a", "b")
    assert orders["a"] < orders["b"]


def test_migrated_maps_follow_the_maps_of_the_admin_pools_first(admin: UserId) -> None:
    save_user_file("user_maps", {"mine": {"title": "Own", "map_spec": {"sort_order": 4}}}, admin)
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="b,a"\n')
    for name in ("a", "b", "c"):
        _write_map(name, _HOST)

    _migrate()

    orders = _sort_orders(admin, "a", "b", "c")
    assert 4 < orders["b"] < orders["a"] < orders["c"]


def test_a_forced_run_keeps_the_place_of_a_map_in_the_list(admin: UserId) -> None:
    _migrated(admin, "office", _HOST)
    own = store.load_object_from_file(user_maps_path(admin), default={}, debug=True)
    own["office"]["map_spec"]["sort_order"] = 7
    save_user_file("user_maps", own, admin)

    migrate_nagvis_maps(_LOGGER, force=True)

    assert _sort_orders(admin, "office") == {"office": 7}


def test_a_forced_run_puts_a_new_map_behind_the_maps_it_replaces(admin: UserId) -> None:
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="a,b"\n')
    for name in ("a", "b"):
        _write_map(name, _HOST)
    _migrate()
    before = _sort_orders(admin, "a", "b")
    _write_nagvis_file("nagvis.ini.php", '[rotation_wall]\nmaps="a,c,b"\n')
    _write_map("c", _HOST)

    migrate_nagvis_maps(_LOGGER, force=True)

    orders = _sort_orders(admin, "a", "b", "c")
    assert {name: orders[name] for name in before} == before
    assert orders["c"] > max(before.values())


def test_a_url_in_a_pool_is_named(admin: UserId, caplog: pytest.LogCaptureFixture) -> None:
    _write_nagvis_file(
        "nagvis.ini.php", '[rotation_wall]\nmaps="office,Status:[https://status.example]"\n'
    )

    _migrated(admin, "office", _HOST)

    assert any("https://status.example" in warning for warning in _warnings(caplog))


def test_conf_d_pools_are_read_before_the_main_file(admin: UserId) -> None:
    _write_nagvis_file("conf.d/pools.ini.php", '[rotation_wall]\nmaps="office"\ninterval=15\n')
    _write_nagvis_file("nagvis.ini.php", "[rotation_wall]\ninterval=25\n")

    page = _migrated(admin, "office", _HOST)

    assert page.config.map_spec["rotation_interval"] == 25
