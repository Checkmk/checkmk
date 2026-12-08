#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

import pytest
from bs4 import BeautifulSoup

import cmk.utils.paths
from cmk.ccc.user import UserId
from cmk.gui.config import Config
from cmk.gui.pagetypes import OverridableInstances, PagetypeTopics
from cmk.gui.permissions import all_permissions
from cmk.gui.session_context import UserContext
from cmk.gui.utils.roles import UserPermissions
from cmk.livestatus_client.testing import MockLiveStatusConnection
from tests.testlib.unit.gui.web_test_app import WebTestAppForCMK

_CONTACT_GROUPS_QUERY = "GET contactgroups\nCache: reload\nColumns: name alias\n"


def _add_user_icon(name: str) -> None:
    icon_dir = cmk.utils.paths.local_web_dir / "htdocs/images/icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    (icon_dir / f"{name}.svg").write_text("<svg/>")


def _save_topics(owner: UserId, *names: str, public: bool = False) -> None:
    instances: OverridableInstances[PagetypeTopics] = OverridableInstances()
    for name in names:
        instances.add_page(
            PagetypeTopics.deserialize(
                {
                    "name": name,
                    "title": f"Topic {name}",
                    "description": "",
                    "owner": owner,
                    "public": public,
                    "hidden": False,
                    "icon_name": "my_icon",
                    "sort_index": 99,
                    "max_entries": 10,
                    "hide": False,
                }
            )
        )
    PagetypeTopics.save_user_instances(instances, UserPermissions({}, {}, {}, []), owner=owner)


def _stored_topic_titles(owner: UserId) -> dict[str, str]:
    return {
        page.name(): page.title()
        for page in PagetypeTopics.load().instances()
        if page.owner() == owner
    }


def _form_fields(page: str, form_name: str) -> dict[str, str]:
    """The fields a browser would submit when the form is sent unchanged"""
    form = BeautifulSoup(page, "html.parser").find("form", attrs={"name": form_name})
    assert form is not None
    fields: dict[str, str] = {}
    for field in form.find_all(["input", "select", "textarea"]):
        name = field.get("name")
        if not isinstance(name, str):
            continue
        if field.name == "select":
            option = field.find("option", selected=True) or field.find("option")
            fields[name] = str(option.get("value", "")) if option else ""
        elif field.name == "textarea":
            fields[name] = field.get_text()
        elif field.get("type") not in ("checkbox", "radio") or field.has_attr("checked"):
            fields[name] = str(field.get("value", "on"))
    return fields


def _change_id(
    wsgi_app: WebTestAppForCMK,
    mock_livestatus: MockLiveStatusConnection,
    owner: UserId,
    old_id: str,
    new_id: str,
) -> None:
    mock_livestatus.add_table("contactgroups", [])
    mock_livestatus.expect_query(_CONTACT_GROUPS_QUERY)
    with mock_livestatus():
        edit_page = wsgi_app.get(
            f"/NO_SITE/check_mk/edit_pagetype_topic.py?mode=edit&load_name={old_id}&owner={owner}",
            status=HTTPStatus.OK,
        )
    fields = _form_fields(edit_page.text, "edit") | {"_p_name": new_id, "_save": "Save"}

    mock_livestatus.expect_query(_CONTACT_GROUPS_QUERY)
    with mock_livestatus():
        wsgi_app.post("/NO_SITE/check_mk/edit_pagetype_topic.py", data=fields, status=HTTPStatus.OK)


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_page_renames_it(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_admin: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner = with_admin[0]
    _add_user_icon("my_icon")
    _save_topics(owner, "old_id")

    _change_id(logged_in_admin_wsgi_app, mock_livestatus, owner, "old_id", "new_id")

    assert set(_stored_topic_titles(owner)) == {"new_id"}


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_page_to_one_in_use_keeps_both_pages(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_admin: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner = with_admin[0]
    _add_user_icon("my_icon")
    _save_topics(owner, "test1", "test1b")

    _change_id(logged_in_admin_wsgi_app, mock_livestatus, owner, "test1", "test1b")

    assert _stored_topic_titles(owner) == {"test1": "Topic test1", "test1b": "Topic test1b"}


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_page_to_one_of_another_user_renames_it(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_admin: tuple[UserId, str],
    with_user: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner, other = with_admin[0], with_user[0]
    _add_user_icon("my_icon")
    _save_topics(owner, "test1")
    _save_topics(other, "test1b")

    _change_id(logged_in_admin_wsgi_app, mock_livestatus, owner, "test1", "test1b")

    assert _stored_topic_titles(owner) == {"test1b": "Topic test1"}


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_foreign_page_to_one_its_owner_uses_keeps_both_pages(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_user: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner = with_user[0]
    _add_user_icon("my_icon")
    _save_topics(owner, "test1", "test1b")

    _change_id(logged_in_admin_wsgi_app, mock_livestatus, owner, "test1", "test1b")

    assert _stored_topic_titles(owner) == {"test1": "Topic test1", "test1b": "Topic test1b"}


def _overview_for(
    viewer: UserId, config: Config
) -> tuple[PagetypeTopics | None, list[PagetypeTopics]]:
    """The topic "overview" the viewer gets by name, and the ones listed under that name"""
    user_permissions = UserPermissions.from_config(config, all_permissions())
    # Whether a page is published to the viewer and whether they may see it is
    # read from the logged-in user, which needs the request context.
    with UserContext(viewer, user_permissions):
        instances = PagetypeTopics.load()
        found = instances.find_page("overview", user_permissions)
        listed = [page for page in instances.pages(user_permissions) if page.name() == "overview"]
    return found, listed


def _owners_of_overview_for(viewer: UserId, config: Config) -> tuple[UserId, UserId]:
    """The owners of the topic "overview" the viewer gets by name and in the list"""
    found, listed = _overview_for(viewer, config)
    assert found is not None and len(listed) == 1
    return found.owner(), listed[0].owner()


@pytest.mark.usefixtures("request_context")
def test_a_page_another_user_publishes_does_not_shadow_the_builtin_page(
    load_config: Config,
    with_admin: tuple[UserId, str],
    with_user: tuple[UserId, str],
) -> None:
    _save_topics(with_user[0], "overview", public=True)

    assert _owners_of_overview_for(with_admin[0], load_config) == (
        UserId.builtin(),
        UserId.builtin(),
    )


@pytest.mark.usefixtures("request_context")
def test_a_page_published_by_a_user_who_may_modify_builtin_pages_replaces_the_builtin_page(
    load_config: Config,
    with_admin: tuple[UserId, str],
    with_user: tuple[UserId, str],
) -> None:
    _save_topics(with_admin[0], "overview", public=True)

    assert _owners_of_overview_for(with_user[0], load_config) == (with_admin[0], with_admin[0])


@pytest.mark.usefixtures("request_context")
def test_a_builtin_page_the_role_may_not_see_is_neither_found_nor_listed(
    load_config: Config,
    with_user: tuple[UserId, str],
) -> None:
    load_config.roles["user"]["permissions"]["pagetype_topic.overview"] = False

    assert _overview_for(with_user[0], load_config) == (None, [])
