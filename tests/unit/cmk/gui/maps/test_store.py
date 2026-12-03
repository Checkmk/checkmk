#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Tests for the maps-as-pagetypes storage (standard per-user pagetype store)."""

import copy

import pytest

import cmk.utils.paths
from cmk.ccc.user import UserId
from cmk.gui.config import active_config, Config
from cmk.gui.permissions import all_permissions
from cmk.gui.session_context import UserContext
from cmk.gui.utils.roles import UserPermissions
from cmk.maps.gui import store
from cmk.maps.gui.pagetype import MapPage
from cmk.maps.gui.type_defs import map_config_from_spec
from tests.testlib.unit.gui.web_test_app import SetConfig


def _user_permissions() -> UserPermissions:
    return UserPermissions.from_config(active_config, all_permissions())


def _map(name: str, alias: str = "My map") -> dict[str, object]:
    return {
        "name": name,
        "alias": alias,
        "connection_id": "cmk_heute",
        "objects": [{"id": "o1"}, {"id": "o2"}],
        "view": {"type": "flow"},
    }


def test_save_and_reload_round_trip(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
) -> None:
    owner = with_admin_login
    store.save_map(owner, "map1", _map("map1"), public=False)

    # A fresh load reads it back from disk (bypassing the request-memoized
    # instances).
    reloaded = MapPage.load()
    assert reloaded.has_instance((owner, "map1"))
    page = reloaded.instance((owner, "map1"))
    assert page.config.map_spec["objects"] == [{"id": "o1"}, {"id": "o2"}]
    # The owner sees it via the permission path.
    assert any(p.name() == "map1" for p in reloaded.pages(_user_permissions()))


@pytest.mark.parametrize("mutate", ["save", "delete"])
def test_write_does_not_drop_a_map_stored_after_the_memoized_load(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
    mutate: str,
) -> None:
    """A write must not rewrite the store from this request's stale instance set.

    ``save_user_instances`` rewrites the owner's whole ``user_maps.mk``, so a write
    built on the request-memoized load would silently drop everything another
    request stored in between. Simulated deterministically: memoize the load, then
    write a map behind its back.
    """
    owner = with_admin_login
    store.save_map(owner, "first", _map("first"), public=False)
    # Memoize this request's instance set (it now contains "first" only)...
    store.get_permitted_maps(_user_permissions())
    # ...then let a concurrent request store another map straight to disk.
    concurrent = MapPage.load()
    concurrent.add_instance(
        (owner, "second"), MapPage(map_config_from_spec(owner, "second", _map("second")))
    )
    MapPage.save_user_instances(concurrent, _user_permissions(), owner)

    if mutate == "save":
        store.save_map(owner, "third", _map("third"), public=False)
    else:
        store.delete_map(owner, "first")

    on_disk = MapPage.load()
    assert on_disk.has_instance((owner, "second")), "the concurrently stored map was lost"


class _RecordingDaemon:
    def __init__(self) -> None:
        self.told: list[tuple[str, str, bool]] = []

    def __call__(self, owner: str, name: str, *, deleted: bool) -> None:
        self.told.append((owner, name, deleted))


def test_deleting_a_map_tells_the_daemon_it_is_gone(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
) -> None:
    daemon = _RecordingDaemon()
    store.save_map(with_admin_login, "map1", _map("map1"), public=False, tell_daemon=daemon)

    store.delete_map(with_admin_login, "map1", tell_daemon=daemon)

    assert daemon.told == [(with_admin_login, "map1", True)]


def test_changing_who_sees_a_map_tells_the_daemon(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
) -> None:
    daemon = _RecordingDaemon()
    store.save_map(with_admin_login, "map1", _map("map1"), public=True, tell_daemon=daemon)

    store.save_map(with_admin_login, "map1", _map("map1"), public=False, tell_daemon=daemon)

    assert daemon.told == [(with_admin_login, "map1", False)]


def test_saving_a_map_seen_by_the_same_users_tells_the_daemon_nothing(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
) -> None:
    daemon = _RecordingDaemon()
    store.save_map(with_admin_login, "map1", _map("map1"), public=True, tell_daemon=daemon)

    store.save_map(
        with_admin_login, "map1", _map("map1", alias="Renamed"), public=True, tell_daemon=daemon
    )

    assert daemon.told == []


def test_creating_a_map_under_a_taken_name_prepares_nothing(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
) -> None:
    prepared: list[str] = []
    store.save_map(with_admin_login, "map1", _map("map1"), public=False)

    created = store.create_map(
        with_admin_login,
        "map1",
        _map("map1"),
        public=False,
        prepare=lambda: prepared.append("map1"),
    )

    assert (created, prepared) == (False, [])


def test_empty_store_has_builtin_maps(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,  # noqa: ARG001
) -> None:
    # The user has saved no maps; only the shipped built-in example maps
    # (owner = builtin) remain in the permitted set.
    permitted = store.get_permitted_maps(_user_permissions())
    assert permitted, "built-in example maps should always be present"
    assert all(page.is_builtin() for page in permitted)


def test_map_config_from_spec_derives_light_fields() -> None:
    owner = UserId("alice")
    map_spec = {
        "alias": "Network overview",
        "connection_id": "cmk_heute",
        "objects": [{"id": "o1"}, {"id": "o2"}, {"id": "o3"}],
        "view": {"type": "geo"},
    }
    cfg = map_config_from_spec(owner, "net", map_spec)
    assert cfg.owner == owner
    assert cfg.name == "net"
    assert cfg.title == "Network overview"
    assert cfg.map_type == "geo"
    assert cfg.connection_id == "cmk_heute"
    assert cfg.object_count == 3
    assert cfg.public is False
    assert cfg.map_spec is map_spec


def test_map_config_from_spec_presentation_counts_elements() -> None:
    map_spec = {"view": {"type": "presentation", "elements": [{"a": 1}, {"a": 2}]}}
    cfg = map_config_from_spec(UserId("bob"), "pres", map_spec)
    assert cfg.object_count == 2
    assert cfg.title == "pres"  # falls back to the name when no alias


def test_rotation_pools_of_keeps_only_pool_names() -> None:
    assert store.rotation_pools_of(["noc", 7]) == ["noc"]
    assert store.rotation_pools_of("noc") == []


def test_delete_map_round_trip(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
) -> None:
    owner = with_admin_login
    store.save_map(owner, "map1", _map("map1"), public=False)
    assert MapPage.load().has_instance((owner, "map1"))

    store.delete_map(owner, "map1")
    assert not MapPage.load().has_instance((owner, "map1"))


def test_map_hidden_from_the_menu_stays_permitted(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
) -> None:
    """Hidden from the Monitor menu means "not linked there", not "not accessible".

    Only the menu goes through ``get_menu_maps``; the maps overview and the
    image usage scan see every permitted map.
    """
    owner = with_admin_login
    store.save_map(owner, "shown", _map("shown"), public=False)
    store.save_map(owner, "hidden", _map("hidden"), public=False, hidden=True)

    assert "hidden" not in {page.name() for page in store.get_menu_maps(_user_permissions())}
    assert "shown" in {page.name() for page in store.get_menu_maps(_user_permissions())}
    assert "hidden" in {page.name() for page in store.get_permitted_maps(_user_permissions())}
    # Still reachable by direct link.
    assert store.get_permitted_map("hidden", _user_permissions()) is not None


def test_created_map_is_readable_through_the_memoized_instances(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
) -> None:
    """The REST create endpoint reads the map back right after creating it.

    Materialize the request-memoized instances *before* creating, the way any
    earlier map read in the same request does, so the read afterwards cannot be
    served by a fresh load from disk.
    """
    owner = with_admin_login
    store.get_permitted_maps(_user_permissions())

    assert store.create_map(owner, "map1", _map("map1"), public=False)

    assert store.get_own_map(owner, "map1") is not None


def test_writing_a_map_touches_only_the_owners_file(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
) -> None:
    """``save_user_instances`` rewrites every file in the set it is handed.

    Given the full instance set it also rewrites every *other* owner's
    ``user_maps.mk`` — which the writer's lock does not cover — and a stray
    ``user_maps.mk`` beside the profile directories, because built-in pagetypes
    carry the empty owner. Only the owner's own file may be written.
    """
    other = UserId("other-user")
    store.save_map(other, "theirs", _map("theirs"), public=False)

    store.save_map(with_admin_login, "mine", _map("mine"), public=False)

    written = {
        str(path.relative_to(cmk.utils.paths.profile_dir))
        for path in cmk.utils.paths.profile_dir.rglob("user_maps.mk")
    }
    assert written == {f"{with_admin_login}/user_maps.mk", f"{other}/user_maps.mk"}


def test_a_builtin_map_the_user_may_not_see_is_not_found_by_name(
    request_context: None,  # noqa: ARG001
    with_user: tuple[UserId, str],
    set_config: SetConfig,
    load_config: Config,
) -> None:
    roles = copy.deepcopy(load_config.roles)
    roles["user"]["permissions"] = {**roles["user"].get("permissions", {}), "map.all_hosts": False}

    with (
        set_config(roles=roles),
        UserContext(with_user[0], UserPermissions.from_config(active_config, all_permissions())),
    ):
        assert store.get_permitted_map("all_hosts", _user_permissions()) is None


def test_a_map_published_under_the_name_of_a_hidden_builtin_is_hidden_too(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
    with_user: tuple[UserId, str],
    set_config: SetConfig,
    load_config: Config,
) -> None:
    roles = copy.deepcopy(load_config.roles)
    roles["user"]["permissions"] = {**roles["user"].get("permissions", {}), "map.all_hosts": False}
    roles["admin"]["permissions"] = {
        **roles["admin"].get("permissions", {}),
        "general.force_map": False,
    }
    store.save_map(with_admin_login, "all_hosts", _map("all_hosts"), public=True)

    with (
        set_config(roles=roles),
        UserContext(with_user[0], UserPermissions.from_config(active_config, all_permissions())),
    ):
        found = store.get_permitted_map("all_hosts", _user_permissions())
        listed = [
            page
            for page in store.get_permitted_maps(_user_permissions())
            if page.name() == "all_hosts"
        ]

    assert (found, listed) == (None, [])


def test_a_map_shared_to_sites_reaches_the_users_of_those_sites(
    request_context: None,  # noqa: ARG001
    with_admin_login: UserId,
    with_user: tuple[UserId, str],
) -> None:
    [site_id] = active_config.sites
    store.save_map(with_admin_login, "local", _map("local"), public=("sites", [site_id]))
    store.save_map(with_admin_login, "remote", _map("remote"), public=("sites", ["remote"]))

    with UserContext(with_user[0], _user_permissions()):
        shared = {
            page.name()
            for page in store.get_permitted_maps(_user_permissions())
            if not page.is_builtin()
        }

    assert shared == {"local"}
