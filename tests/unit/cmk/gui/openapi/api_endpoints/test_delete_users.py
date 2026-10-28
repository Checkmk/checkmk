#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

import cmk.utils.paths
from cmk.ccc import store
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
