#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

import cmk.utils.paths
from cmk.ccc import store
from cmk.ccc.site import omd_site
from cmk.ccc.user import UserId
from tests.testlib.unit.rest_api_client import ClientRegistry


def _users_with_published_view(clients: ClientRegistry) -> None:
    clients.User.create(username="leaving", fullname="Leaving", roles=["admin"])
    clients.User.create(username="taking_over", fullname="Taking Over", roles=["admin"])
    store.save_object_to_file(
        cmk.utils.paths.profile_dir / "leaving" / "user_views.mk",
        {"cpu": {"title": "CPU", "public": True, "datasource": "hosts"}},
    )


def _view_names_of(username: str) -> set[str]:
    views = store.load_object_from_file(
        cmk.utils.paths.profile_dir / username / "user_views.mk", default={}, debug=True
    )
    return set(views) if isinstance(views, dict) else set()


def test_deleting_a_user_with_new_owner_hands_over_published_elements(
    clients: ClientRegistry,
) -> None:
    _users_with_published_view(clients)

    clients.User.delete("leaving", new_owner="taking_over")

    assert "cpu" in _view_names_of("taking_over")


def test_deleting_a_user_without_new_owner_hands_over_nothing(clients: ClientRegistry) -> None:
    _users_with_published_view(clients)

    clients.User.delete("leaving")

    clients.User.get("leaving", expect_ok=False).assert_status_code(HTTPStatus.NOT_FOUND)
    assert "cpu" not in _view_names_of("taking_over")


def test_deleting_a_user_rejects_an_unknown_new_owner(clients: ClientRegistry) -> None:
    _users_with_published_view(clients)

    response = clients.User.delete("leaving", new_owner="unknown", expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)
    clients.User.get("leaving")


def test_a_deleted_user_cannot_take_over_its_own_elements(clients: ClientRegistry) -> None:
    _users_with_published_view(clients)

    response = clients.User.delete("leaving", new_owner="leaving", expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)
    clients.User.get("leaving")


def test_deleting_a_user_rejects_a_new_owner_who_may_not_publish_the_elements(
    clients: ClientRegistry,
) -> None:
    _users_with_published_view(clients)
    clients.User.create(username="guest", fullname="Guest", roles=["guest"])

    response = clients.User.delete("leaving", new_owner="guest", expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "guest cannot take over" in response.json["detail"]
    clients.User.get("leaving")


def test_deleting_a_user_hands_over_published_dashboards(clients: ClientRegistry) -> None:
    clients.User.create(username="leaving", fullname="Leaving", roles=["admin"])
    clients.User.create(username="taking_over", fullname="Taking Over", roles=["admin"])
    store.save_object_to_file(
        cmk.utils.paths.profile_dir / "leaving" / "user_dashboards.mk",
        {"board": {"title": "Board", "public": True, "widgets": {}}},
    )

    response = clients.User.bulk_delete({"leaving": "taking_over"})

    assert [item["new_name"] for item in response.json["handed_over"]] == ["board"]


def test_deleting_users_answers_what_was_handed_over(clients: ClientRegistry) -> None:
    _users_with_published_view(clients)

    response = clients.User.bulk_delete({"leaving": "taking_over"})

    assert response.json["handed_over"] == [
        {
            "site_id": omd_site(),
            "owner": "leaving",
            "new_owner": "taking_over",
            "kind": "views",
            "name": "cpu",
            "new_name": "cpu",
            "title": "CPU",
            "roles_to_check_for_instance_permission": [],
        }
    ]


def test_deleting_users_answers_what_is_no_longer_available(clients: ClientRegistry) -> None:
    _users_with_published_view(clients)

    response = clients.User.bulk_delete({"leaving": None})

    assert response.json["orphaned"] == [
        {"owner": "leaving", "kind": "views", "name": "cpu", "title": "CPU"}
    ]


def test_previewing_a_deletion_names_elements_the_new_owner_already_has(
    clients: ClientRegistry,
) -> None:
    _users_with_published_view(clients)
    store.save_object_to_file(
        cmk.utils.paths.profile_dir / "taking_over" / "user_views.mk",
        {"cpu": {"title": "Own", "datasource": "hosts"}},
    )

    response = clients.User.preview_bulk_delete({"leaving": "taking_over"})

    assert [item["new_name"] for item in response.json["planned"]] == ["cpu_1"]
    assert _view_names_of("leaving") == {"cpu"}


def test_a_preview_rejects_a_deleted_user_as_new_owner(clients: ClientRegistry) -> None:
    _users_with_published_view(clients)

    response = clients.User.preview_bulk_delete({"leaving": "leaving"}, expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)


def _write_unreadable_views_of(username: str) -> None:
    path = cmk.utils.paths.profile_dir / username / "user_views.mk"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{")


def test_a_preview_rejects_a_file_of_the_new_owner_it_cannot_read(
    clients: ClientRegistry,
) -> None:
    _users_with_published_view(clients)
    _write_unreadable_views_of("taking_over")

    response = clients.User.preview_bulk_delete({"leaving": "taking_over"}, expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)


def test_a_preview_rejects_a_new_owner_who_may_not_publish_the_elements(
    clients: ClientRegistry,
) -> None:
    _users_with_published_view(clients)
    clients.User.create(username="guest", fullname="Guest", roles=["guest"])

    response = clients.User.preview_bulk_delete({"leaving": "guest"}, expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "guest is not allowed to publish Views" in response.json["detail"]


def test_a_preview_rejects_deleting_the_own_account(
    clients: ClientRegistry, with_automation_user: tuple[UserId, str]
) -> None:
    _users_with_published_view(clients)

    response = clients.User.preview_bulk_delete(
        {with_automation_user[0]: "taking_over"}, expect_ok=False
    )

    response.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "own account" in response.json["detail"]


def test_a_preview_rejects_an_unknown_user(clients: ClientRegistry) -> None:
    _users_with_published_view(clients)

    response = clients.User.preview_bulk_delete({"unknown": "taking_over"}, expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)


def test_deleting_several_users_rejects_a_deleted_user_as_new_owner(
    clients: ClientRegistry,
) -> None:
    _users_with_published_view(clients)

    response = clients.User.bulk_delete({"leaving": "leaving"}, expect_ok=False)

    response.assert_status_code(HTTPStatus.BAD_REQUEST)
    clients.User.get("leaving")
